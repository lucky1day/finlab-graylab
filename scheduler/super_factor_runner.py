"""超级因子方案的一次性批处理入口（合同见 docs/architecture/SUPER_FACTOR_LAB.md）。

宿主 launchd/systemd 每次触发调用一次 ``run``；Python 不持有时钟。一次运行对每个批次
（cohort）先完成一次超级因子构建，再运行该批次全部已登记方案，只经 ``scheduler.repository``
insert-only 写入 ``t_super_factor_predictions``。

子命令：
- ``run --date D``：读取 D 当天已发布的 ready snapshot（未就绪则以 75 退出、不写库），
  补齐每个方案自上次已发布 feature_date 之后的预测。
- ``replay --out DIR``：用当前 ready snapshot 重放接入清单中方案的全历史，只写文件，供两端
  历史验证；不读写超级因子表。
- ``register --cohort C``：把接入清单中该批次的方案登记为 active（上线时执行一次）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import pandas as pd

from scheduler.blackbox_v2_runner import DEFAULT_RUNTIME_PROFILE, _python_runtime
from scheduler.repository import (
    create_engine_from_env,
    insert_super_factor_predictions,
    read_super_factor_latest_feature_dates,
    read_super_factor_registry,
    sync_super_factor_registry,
)
from shared.calendar_service import get_calendar
from shared.exclusive_file_lock import ExclusiveFileLock, ExclusiveFileLockUnavailable
from shared.input_artifacts import (
    BACKTEST_ARTIFACT_ROOT,
    build_super_factor_label_artifact,
    get_ready_blackbox_snapshot,
)
from shared.prediction_context import _weekly_live_context_from_feature_week

logger = logging.getLogger("super_factor_runner")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = PROJECT_ROOT / "super_factor" / "manifest.json"
# 超级因子构建经确定性数值运行时启动，使 arm64/x86 两端因子逐位一致（见该模块说明）。
PORTABLE_NUMERICS = PROJECT_ROOT / "super_factor" / "portable_numerics.py"
MANIFEST_SCHEMA_VERSION = "super-factor-manifest-v1"
WORK_ROOT = BACKTEST_ARTIFACT_ROOT / "super_factor"
SHANGHAI = ZoneInfo("Asia/Shanghai")
EXIT_SNAPSHOT_NOT_READY = 75
STEP_TIMEOUT_SEC = 3600
FROZEN_WORKERS = 4
_SUBPROCESS_PYTHON_FLAGS = ("-B", "-E", "-s")


@dataclass(frozen=True)
class Cohort:
    name: str
    runtime_type: str
    delivery: Path
    schemes: tuple[Mapping[str, Any], ...]


# ---------- 接入清单 ----------


def load_manifest(path: Path = MANIFEST_PATH) -> dict[str, Cohort]:
    """读取接入清单并校验交付文件字节与清单记录一致。"""
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise ValueError(f"super factor manifest schema_version is invalid: {path}")
    schemes_by_cohort: dict[str, list[Mapping[str, Any]]] = {}
    seen: set[str] = set()
    for scheme in document["schemes"]:
        if scheme["scheme_id"] in seen:
            raise ValueError(f"super factor manifest repeats scheme {scheme['scheme_id']}")
        seen.add(scheme["scheme_id"])
        schemes_by_cohort.setdefault(scheme["cohort"], []).append(scheme)
    cohorts: dict[str, Cohort] = {}
    for name, spec in document["cohorts"].items():
        delivery = PROJECT_ROOT / spec["delivery"]
        _verify_delivery(delivery, spec["delivery_sha256sums"])
        schemes = tuple(schemes_by_cohort.pop(name, ()))
        for scheme in schemes:
            if scheme["runtime_type"] != spec["runtime_type"]:
                raise ValueError(f"super factor scheme {scheme['scheme_id']} runtime_type mismatch")
        cohorts[name] = Cohort(name, spec["runtime_type"], delivery, schemes)
    if schemes_by_cohort:
        raise ValueError(f"super factor manifest has schemes without cohort: {sorted(schemes_by_cohort)}")
    return cohorts


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_delivery(delivery: Path, expected_sums_sha256: str) -> None:
    sums = delivery / "SHA256SUMS"
    if _sha256(sums) != expected_sums_sha256:
        raise ValueError(f"super factor delivery checksum list changed: {sums}")
    listed = set()
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split(None, 1)
        relative = relative.removeprefix("./")
        listed.add(relative)
        if _sha256(delivery / relative) != digest:
            raise ValueError(f"super factor delivery file changed: {delivery / relative}")
    actual = {
        path.relative_to(delivery).as_posix()
        for path in delivery.rglob("*")
        if path.is_file() and path.name != "SHA256SUMS" and "__pycache__" not in path.parts
    }
    if actual != listed:
        raise ValueError(
            f"super factor delivery files differ from SHA256SUMS: {sorted(actual ^ listed)[:5]}"
        )


# ---------- 计算环境 ----------


def compute_python() -> str:
    """计算只用 Blackbox Runtime Profile 指定的 conda 环境。"""
    return str(_python_runtime(DEFAULT_RUNTIME_PROFILE).executable)


def _subprocess_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "TMPDIR": str(home),
        "LANG": "C.UTF-8",
        "TZ": "Asia/Shanghai",
        "PYTHONNOUSERSITE": "1",
    }


def _run_step(
    python: str, script: Path, args: Sequence[str], *, cwd: Path, home: Path, portable: bool = False
) -> None:
    launcher = [str(PORTABLE_NUMERICS)] if portable else []
    completed = subprocess.run(
        [python, *_SUBPROCESS_PYTHON_FLAGS, *launcher, str(script), *args],
        cwd=cwd,
        env=_subprocess_env(home),
        capture_output=True,
        text=True,
        timeout=STEP_TIMEOUT_SEC,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"super factor step failed: {script.name} rc={completed.returncode}\n"
            f"{completed.stderr[-2000:]}"
        )


# ---------- sf：265 因子构建 + 冻结方案 ----------


def build_sf_outputs(
    cohort: Cohort,
    *,
    snapshot_data_dir: Path,
    labels_dir: Path,
    work: Path,
    python: str,
) -> dict[str, pd.DataFrame]:
    """一次因子构建，运行该批次全部冻结方案，返回 frozen_scheme_id → 原样输出。"""
    scripts = cohort.delivery / "scripts"
    home = work / "home"
    home.mkdir()
    _run_step(python, scripts / "prepare_inputs.py", [str(snapshot_data_dir), str(work / "inputs")],
              cwd=work, home=home, portable=True)
    _run_step(python, scripts / "compute_factors.py", [str(work / "inputs"), str(work / "factors")],
              cwd=work, home=home, portable=True)
    data = work / "frozen_data"
    shutil.copytree(work / "factors", data / "factors_graysign_asoflive")
    shutil.copytree(labels_dir, data / "labels_asoflive")
    out = work / "frozen_out"
    out.mkdir()
    frozen_ids = sorted({str(scheme["extra"]["frozen_scheme_id"]) for scheme in cohort.schemes})

    def run_one(frozen_id: str) -> None:
        code = cohort.delivery / "frozen" / frozen_id
        _run_step(
            python,
            code / "run_frozen.py",
            ["--data-dir", str(data), "--out", str(out / f"{frozen_id}.csv")],
            cwd=code,
            home=home,
        )

    with ThreadPoolExecutor(max_workers=FROZEN_WORKERS) as pool:
        list(pool.map(run_one, frozen_ids))
    return {
        frozen_id: pd.read_csv(out / f"{frozen_id}.csv", dtype={"feature_date": str, "target_date": str})
        for frozen_id in frozen_ids
    }


def sf_target_date(calendar: Any, task_type: str, feature_date: str) -> str:
    """按平台同任务日历语义推导目标日。"""
    if task_type == "T+5":
        return str(calendar.nth_trading_day_after(feature_date, 5))[:10]
    if task_type == "weekly_point":
        return _weekly_live_context_from_feature_week(
            calendar, feature_date, int(calendar.week_id_for_date(feature_date))
        ).target_date
    if task_type == "monthly":
        feature = date.fromisoformat(feature_date)
        anchor = date(feature.year + (feature.month == 12), feature.month % 12 + 1, 15).isoformat()
        return anchor if calendar.is_trading_day(anchor) else str(calendar.previous_trading_day(anchor))[:10]
    raise ValueError(f"super factor sf task_type is unsupported: {task_type}")


def sf_predict_date(task_type: str, feature_date: str) -> str:
    """沿用超级因子交付历史口径：T+5/月频 = feature_date，周频 = 特征周的周六。

    节假日短周的特征日不是周五，交付历史仍记为该周周六，因此不能用"特征日次日"。
    """
    if task_type == "weekly_point":
        feature = date.fromisoformat(feature_date)
        return (feature + timedelta(days=5 - feature.weekday())).isoformat()
    return feature_date


def sf_prediction_rows(
    schemes: Sequence[Mapping[str, Any]],
    outputs: Mapping[str, pd.DataFrame],
    calendar: Any,
) -> tuple[list[dict[str, Any]], int]:
    """把冻结方案输出转成平台预测行（全历史），返回行与目标日不一致计数。"""
    rows: list[dict[str, Any]] = []
    mismatched = 0
    for scheme in schemes:
        frozen_id = str(scheme["extra"]["frozen_scheme_id"])
        for record in outputs[frozen_id].itertuples(index=False):
            feature_date = str(record.feature_date)[:10]
            try:
                platform_target = sf_target_date(calendar, scheme["task_type"], feature_date)
            except (TypeError, ValueError):
                platform_target = None
            model_target = record.target_date if isinstance(record.target_date, str) else None
            target = model_target or platform_target
            if target is None:
                continue
            if model_target and platform_target and model_target != platform_target:
                mismatched += 1
            rows.append(
                {
                    "scheme_id": scheme["base_scheme_id"],
                    "target_tenor": scheme["target_tenor"],
                    "horizon": int(scheme["horizon"]),
                    "predict_date": sf_predict_date(scheme["task_type"], feature_date),
                    "feature_date": feature_date,
                    "target_date": target[:10],
                    "predicted_direction": int(record.predicted_direction),
                    "model_version": frozen_id,
                }
            )
    return rows, mismatched


COHORT_BUILDERS = {"super_factor_frozen": (build_sf_outputs, sf_prediction_rows)}


# ---------- 子命令 ----------


def _work_dir(prefix: str) -> Path:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=WORK_ROOT))


def _runner_lock() -> ExclusiveFileLock:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    return ExclusiveFileLock(WORK_ROOT.resolve() / "runner.lock")


def model_input_digests(*roots: Path) -> dict[str, str]:
    """方案实际输入（因子面板与标签）逐文件内容摘要；.gz 按解压后内容计，与压缩库版本无关。"""
    digests: dict[str, str] = {}
    for root in roots:
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            data = path.read_bytes()
            if path.suffix == ".gz":
                data = gzip.decompress(data)
            digests[f"{root.name}/{path.relative_to(root).as_posix()}"] = hashlib.sha256(data).hexdigest()
    return digests


def combined_input_digest(digests: Mapping[str, str]) -> str:
    """把逐文件摘要合成一个批次级摘要；两端相同即 sf 实际用到的输入相同。"""
    payload = "\n".join(f"{name}\t{digest}" for name, digest in sorted(digests.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CohortResult:
    rows: list[dict[str, Any]]
    target_mismatch: int
    input_digest: str
    input_file_digests: dict[str, str]


def _cohort_rows(
    cohort: Cohort,
    schemes: Sequence[Mapping[str, Any]],
    *,
    engine: Any,
    snapshot: Any,
    calendar: Any,
    work: Path,
    python: str,
) -> CohortResult:
    build, convert = COHORT_BUILDERS[cohort.runtime_type]
    labels = build_super_factor_label_artifact(engine, work / "labels")
    outputs = build(cohort, snapshot_data_dir=Path(snapshot.data_dir), labels_dir=labels, work=work, python=python)
    file_digests = model_input_digests(work / "factors", labels)
    rows, mismatched = convert(schemes, outputs, calendar)
    return CohortResult(rows, mismatched, combined_input_digest(file_digests), file_digests)


def command_replay(args: argparse.Namespace) -> int:
    cohorts = load_manifest()
    selected = [cohorts[name] for name in (args.cohort or sorted(cohorts))]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    engine = create_engine_from_env()
    snapshot = get_ready_blackbox_snapshot(snapshot_date=args.snapshot_date or "", require_fresh=False)
    calendar = get_calendar(engine)
    python = compute_python()
    summary: dict[str, Any] = {
        "snapshot_id": snapshot.snapshot_id,
        "generation_id": snapshot.generation_id,
        "refresh_date": snapshot.refresh_date,
        "business_digest": snapshot.business_digest,
        "manifest_sha256": _sha256(MANIFEST_PATH),
        "python": python,
        "cohorts": {},
    }
    with _runner_lock() as _lock:
        for cohort in selected:
            work = _work_dir(f"replay-{cohort.name}-")
            try:
                result = _cohort_rows(
                    cohort, cohort.schemes, engine=engine, snapshot=snapshot,
                    calendar=calendar, work=work, python=python,
                )
                rows, mismatched = result.rows, result.target_mismatch
            finally:
                if not args.keep_work:
                    shutil.rmtree(work, ignore_errors=True)
            # 早期历史存在同一目标日对应两个特征日的方案输出，排序键带上 feature_date 保证两端文件逐字节可比。
            frame = pd.DataFrame(rows).sort_values(
                ["scheme_id", "target_tenor", "horizon", "target_date", "feature_date"], kind="mergesort"
            )
            frame.to_csv(out / f"{cohort.name}.csv", index=False)
            summary["cohorts"][cohort.name] = {
                "rows": len(frame),
                "target_mismatch": mismatched,
                "input_digest": result.input_digest,
                "input_file_digests": result.input_file_digests,
            }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def command_register(args: argparse.Namespace) -> int:
    cohort = load_manifest()[args.cohort]
    registry_rows = [
        {key: value for key, value in scheme.items() if key != "cohort"} for scheme in cohort.schemes
    ]
    result = sync_super_factor_registry(create_engine_from_env(), registry_rows)
    print(json.dumps({"cohort": cohort.name, **result}, ensure_ascii=False))
    return 0


def command_run(args: argparse.Namespace) -> int:
    run_date = args.date or datetime.now(SHANGHAI).date().isoformat()
    engine = create_engine_from_env()
    try:
        snapshot = get_ready_blackbox_snapshot(snapshot_date=run_date, require_fresh=True)
    except ValueError as exc:
        logger.warning("super factor run skipped, snapshot not ready for %s: %s", run_date, exc)
        return EXIT_SNAPSHOT_NOT_READY
    cohorts = load_manifest()
    manifest_by_id = {
        scheme["scheme_id"]: (cohort, scheme) for cohort in cohorts.values() for scheme in cohort.schemes
    }
    registered = read_super_factor_registry(engine)
    unknown = sorted(row["scheme_id"] for row in registered if row["scheme_id"] not in manifest_by_id)
    if unknown:
        raise ValueError(f"active super factor schemes are missing from the manifest: {unknown}")
    selected: dict[str, list[Mapping[str, Any]]] = {}
    for row in registered:
        cohort, scheme = manifest_by_id[row["scheme_id"]]
        selected.setdefault(cohort.name, []).append(scheme)
    calendar = get_calendar(engine)
    python = compute_python()
    report: dict[str, Any] = {"run_date": run_date, "snapshot_id": snapshot.snapshot_id, "cohorts": {}}
    with _runner_lock() as _lock:
        latest = read_super_factor_latest_feature_dates(engine)
        for name, schemes in sorted(selected.items()):
            work = _work_dir(f"run-{name}-")
            try:
                result = _cohort_rows(
                    cohorts[name], schemes, engine=engine, snapshot=snapshot,
                    calendar=calendar, work=work, python=python,
                )
                rows, mismatched = result.rows, result.target_mismatch
            finally:
                shutil.rmtree(work, ignore_errors=True)
            newest = {}
            for row in rows:
                scope = (row["scheme_id"], row["target_tenor"], row["horizon"])
                newest[scope] = max(newest.get(scope, ""), row["feature_date"])
            pending = []
            for row in rows:
                scope = (row["scheme_id"], row["target_tenor"], row["horizon"])
                if row["feature_date"] <= latest.get(scope, ""):
                    continue
                pending.append(
                    {
                        **row,
                        "extra": {
                            "source": "live" if row["feature_date"] == newest[scope] else "catchup",
                            "run_date": run_date,
                            "data_snapshot_id": snapshot.snapshot_id,
                            "input_digest": result.input_digest,
                        },
                    }
                )
            insert_result = insert_super_factor_predictions(engine, pending)
            report["cohorts"][name] = {
                "schemes": len(schemes),
                "target_mismatch": mismatched,
                "input_digest": result.input_digest,
                "input_file_digests": result.input_file_digests,
                **insert_result,
            }
    print(json.dumps(report, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="python -m scheduler.super_factor_runner")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="宿主定时触发：补齐已登记方案的新预测")
    run.add_argument("--date", help="快照日期（默认上海时区今天）")
    replay = commands.add_parser("replay", help="用当前 ready snapshot 重放全历史，只写文件")
    replay.add_argument("--out", required=True)
    replay.add_argument("--cohort", action="append")
    replay.add_argument("--snapshot-date", help="仅用于记录；重放不要求快照新鲜")
    replay.add_argument("--keep-work", action="store_true")
    register = commands.add_parser("register", help="上线时登记一个批次")
    register.add_argument("--cohort", required=True)
    args = parser.parse_args(argv)
    try:
        handler = {"run": command_run, "replay": command_replay, "register": command_register}[args.command]
        return handler(args)
    except ExclusiveFileLockUnavailable:
        logger.error("another super factor run holds the lock")
        return 73


if __name__ == "__main__":
    sys.exit(main())
