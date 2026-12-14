"""超级因子方案的一次性批处理入口（合同见 docs/architecture/SUPER_FACTOR_LAB.md）。

宿主 launchd/systemd 每次触发调用一次 ``run``；Python 不持有时钟。一次运行对每个批次
（cohort）先完成一次超级因子构建，再运行该批次全部已登记方案，只经 ``scheduler.repository``
insert-only 写入 ``t_super_factor_predictions``。

两种批次形态：
- 冻结方案（sf）：一次构建后方案输出全历史，取已发布最新 feature_date 之后的行。
- 按触发日运行（c23、curated）：按平台实盘日期语义为已发布最新 predict_date 之后的每个触发日生成
  Request，以方案的批量 ``backtest`` 接口运行；方案给不出方向的触发日不入库（计入 skipped）。

子命令：
- ``run --date D``：读取 D 当天已发布的 ready snapshot（未就绪则以 75 退出、不写库），补齐新预测。
- ``replay --out DIR``：用当前 ready snapshot 重放接入清单中方案的全历史，只写文件，供两端
  历史验证；不读写超级因子表。
- ``register --cohort C``：把接入清单中该批次的方案登记为 active（上线时执行一次）。
- ``build-xgboost --cmake PATH``：在本机构建并自检确定性 XGBoost 覆盖包（每台主机一次）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from scheduler.blackbox_v2_runner import DEFAULT_RUNTIME_PROFILE, _python_runtime
from scheduler.repository import (
    create_engine_from_env,
    insert_super_factor_predictions,
    read_super_factor_latest_feature_dates,
    read_super_factor_latest_predict_dates,
    read_super_factor_registry,
    sync_super_factor_registry,
)
from shared.blackbox_v2.contracts import load_metadata
from shared.blackbox_v2.requests import build_live_request, resolve_live_context
from shared.calendar_service import get_calendar
from shared.exclusive_file_lock import ExclusiveFileLock, ExclusiveFileLockUnavailable
from shared.input_artifacts import (
    BACKTEST_ARTIFACT_ROOT,
    build_super_factor_label_artifact,
    get_ready_blackbox_snapshot,
    resolve_blackbox_input_cutoffs_bulk,
)
from shared.prediction_context import (
    _weekly_live_context_from_feature_week,
    generation_satisfies_cutoff,
    is_production_aligned_monthly,
    is_weekly_signal_date,
    production_aligned_cutoff_at,
    weekly_signal_date_for_feature,
)

logger = logging.getLogger("super_factor_runner")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = PROJECT_ROOT / "super_factor" / "manifest.json"
# 超级因子构建经确定性数值运行时启动，使 arm64/x86 两端因子逐位一致（见该模块说明）。
PORTABLE_NUMERICS = PROJECT_ROOT / "super_factor" / "portable_numerics.py"
C23_FACTOR_BUILDER = PROJECT_ROOT / "super_factor" / "c23_platform_factors.py"
OVERLAY_BOOT = PROJECT_ROOT / "super_factor" / "overlay_boot.py"
# 确定性 XGBoost：同一补丁源码在两端各自构建，自检摘要必须等于 XGBOOST_GOLDEN（见 xgboost_portable/）。
XGBOOST_SOURCE_DIR = PROJECT_ROOT / "super_factor" / "xgboost_portable"
# 官方源码包属于二进制原件，按发布规则放在 source_evidence/ 并在白名单中逐文件批准。
XGBOOST_SDIST = PROJECT_ROOT / "source_evidence" / "super_factor" / "xgboost-3.1.3.tar.gz"
XGBOOST_SOURCE_FILES = (XGBOOST_SDIST, XGBOOST_SOURCE_DIR / "portable_math.h",
                        XGBOOST_SOURCE_DIR / "build_portable_xgboost.sh", XGBOOST_SOURCE_DIR / "golden_check.py")
XGBOOST_GOLDEN = "3af3f7f2be4260cc8284e55872fc37239b10a3c33d1be9dee8851ccddb1a39be"
XGBOOST_ROOT = BACKTEST_ARTIFACT_ROOT / "super_factor_xgboost"
MANIFEST_SCHEMA_VERSION = "super-factor-manifest-v1"
WORK_ROOT = BACKTEST_ARTIFACT_ROOT / "super_factor"
SHANGHAI = ZoneInfo("Asia/Shanghai")
EXIT_SNAPSHOT_NOT_READY = 75
# sf 冻结方案只在快照出现新日期时才可能产生新行；记录上次成功构建的快照日期，避免空跑 265 因子构建。
SF_LAST_BUILD = WORK_ROOT / "sf_last_build.json"
STEP_TIMEOUT_SEC = 3600
FROZEN_WORKERS = 4
SCHEME_WORKERS = 4
_SUBPROCESS_PYTHON_FLAGS = ("-B", "-E", "-s")
FROZEN_RUNTIME = "super_factor_frozen"
C23_RUNTIME = "super_factor_c23"
CURATED_RUNTIME = "super_factor_curated"
REQUEST_RUNTIMES = (C23_RUNTIME, CURATED_RUNTIME)
REQUEST_FIELDS = (
    "request_id", "predict_date", "feature_date", "target_date",
    "daily_cutoff_key", "weekly_cutoff_key", "monthly_cutoff_key",
)
# 方案对单条 Request 给不出方向时的报错：带 request_id 的逐条剔除；不带 id 的二分隔离。
UNANSWERABLE_WITH_ID = (
    "no valid direction for request: ",
    "missing or premature daily cutoff: ",
    "no eligible signal at supplied feature date and cutoff: ",
)
UNANSWERABLE_WITHOUT_ID = ("model score is nonfinite",)


@dataclass(frozen=True)
class Cohort:
    name: str
    runtime_type: str
    delivery: Path
    schemes: tuple[Mapping[str, Any], ...]
    spec: Mapping[str, Any] = field(default_factory=dict)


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
        if spec["runtime_type"] in REQUEST_RUNTIMES and not spec.get("history_start"):
            raise ValueError(f"super factor cohort {name} needs history_start")
        cohorts[name] = Cohort(name, spec["runtime_type"], delivery, schemes, spec)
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


# ---------- 确定性 XGBoost 覆盖包 ----------


def xgboost_overlay_key() -> str:
    """补丁源码（官方源码包、补丁、构建脚本、自检）的摘要；源码一变即对应新的覆盖包目录。"""
    digest = hashlib.sha256()
    for path in XGBOOST_SOURCE_FILES:
        digest.update(path.name.encode() + b"\0" + bytes.fromhex(_sha256(path)))
    return digest.hexdigest()[:16]


def _xgboost_golden(python: str, overlay: Path, home: Path) -> str:
    completed = subprocess.run(
        [python, *_SUBPROCESS_PYTHON_FLAGS, str(XGBOOST_SOURCE_DIR / "golden_check.py"), str(overlay)],
        env=_subprocess_env(home), capture_output=True, text=True, timeout=600,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"xgboost golden check failed:\n{completed.stderr[-2000:]}")
    return completed.stdout.strip()


def xgboost_overlay(python: str, home: Path) -> Path:
    """返回本机已构建的确定性 XGBoost 覆盖目录；缺失、被改动或自检不符直接失败，不回退官方包。"""
    root = XGBOOST_ROOT / xgboost_overlay_key()
    receipt_path = root / "receipt.json"
    if not receipt_path.is_file():
        raise RuntimeError(
            f"deterministic xgboost overlay is not built: {root}; "
            "run `python -m scheduler.super_factor_runner build-xgboost --cmake PATH` once on this host"
        )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    overlay = root / "overlay"
    libraries = sorted((overlay / "xgboost" / "lib").glob("libxgboost.*"))
    if len(libraries) != 1 or receipt.get("lib_sha256") != _sha256(libraries[0]) or receipt.get("python") != python:
        raise RuntimeError(f"deterministic xgboost overlay does not match its receipt: {root}")
    golden = _xgboost_golden(python, overlay, home)
    if golden != XGBOOST_GOLDEN:
        raise RuntimeError(f"deterministic xgboost golden digest mismatch: {golden}")
    return overlay


def command_build_xgboost(args: argparse.Namespace) -> int:
    python = compute_python()
    key = xgboost_overlay_key()
    final = XGBOOST_ROOT / key
    if final.exists():
        print(json.dumps({"key": key, "status": "exists", "path": str(final)}))
        return 0
    XGBOOST_ROOT.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".build-{key}-", dir=XGBOOST_ROOT))
    try:
        completed = subprocess.run(
            ["bash", str(XGBOOST_SOURCE_DIR / "build_portable_xgboost.sh"),
             str(XGBOOST_SDIST), str(XGBOOST_SOURCE_DIR),
             str(staging / "work"), python, args.cmake],
            capture_output=True, text=True, timeout=STEP_TIMEOUT_SEC,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"xgboost build failed:\n{completed.stdout[-1000:]}\n{completed.stderr[-2000:]}")
        shutil.move(str(staging / "work" / "overlay"), str(staging / "overlay"))
        shutil.rmtree(staging / "work")
        home = staging / "home"
        home.mkdir()
        golden = _xgboost_golden(python, staging / "overlay", home)
        if golden != XGBOOST_GOLDEN:
            raise RuntimeError(f"built xgboost golden digest mismatch: {golden}")
        library, = sorted((staging / "overlay" / "xgboost" / "lib").glob("libxgboost.*"))
        receipt = {"key": key, "python": python, "golden": golden, "lib_sha256": _sha256(library),
                   "built_at": datetime.now(SHANGHAI).isoformat(timespec="seconds")}
        (staging / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        shutil.rmtree(home)
        os.rename(staging, final)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    print(json.dumps({"key": key, "status": "built", "path": str(final)}))
    return 0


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
    """超级因子 predict_date：T+5 = feature_date；周频 = 特征周的信号日；月频对齐生产后 = 当月 15 日。

    周频信号日在对齐生产前是该周周六、之后是周日（见 ``weekly_signal_date_for_feature``）；
    节假日短周的特征日不是周五，仍记为该周信号日，因此不能用"特征日次日"。
    对齐生产前的月频沿用交付历史口径 predict_date = feature_date，已发布历史不改写。
    """
    if task_type == "weekly_point":
        return weekly_signal_date_for_feature(feature_date)
    if task_type == "monthly" and is_production_aligned_monthly(feature_date):
        return f"{feature_date[:7]}-15"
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


COHORT_BUILDERS = {FROZEN_RUNTIME: (build_sf_outputs, sf_prediction_rows)}


# ---------- c23 / curated：按触发日运行 ----------


def is_trigger_day(metadata: Any, calendar: Any, day: str) -> bool:
    """与平台调度一致：日频=交易日，周频=特征周信号日，月频=自然月 15 日。"""
    if metadata.frequency == "daily":
        return bool(calendar.is_trading_day(day))
    if metadata.frequency == "weekly":
        return bool(is_weekly_signal_date(calendar, day))
    if metadata.frequency == "monthly":
        return day[8:10] == "15"
    raise ValueError(f"super factor frequency is unsupported: {metadata.frequency}")


def snapshot_last_day(data_dir: Path) -> str:
    dates = pd.read_csv(Path(data_dir) / "daily_output.csv", usecols=["date"], dtype=str)["date"]
    return str(pd.to_datetime(dates).max().date())


def scheme_metadata(cohort: Cohort, scheme: Mapping[str, Any]) -> Any:
    delivery_id = str(scheme["extra"].get("delivery_scheme_id", scheme["base_scheme_id"]))
    metadata = load_metadata(cohort.delivery / "schemes" / delivery_id / f"{delivery_id}.json")
    if (metadata.scheme_id != delivery_id or metadata.task_type != scheme["task_type"]
            or metadata.horizon != int(scheme["horizon"]) or metadata.target_tenor != scheme["target_tenor"]):
        raise ValueError(f"super factor scheme {scheme['scheme_id']} metadata does not match the manifest")
    return metadata


def plan_trigger_days(
    cohort: Cohort,
    schemes: Sequence[Mapping[str, Any]],
    *,
    starts: Mapping[str, str],
    end: str,
    last_data_day: str,
    calendar: Any,
    generation_id: str | None = None,
) -> list[tuple[Mapping[str, Any], Any, list[tuple[str, str]]]]:
    """每个方案从 starts[scheme_id] 到 end 的触发日及其 feature_date。

    特征日尚未进快照的不排；对齐生产的周收、月中收在快照 generation 晚于该期截止时刻前也不排。
    """
    plans = []
    for scheme in schemes:
        metadata = scheme_metadata(cohort, scheme)
        day = date.fromisoformat(starts[scheme["scheme_id"]])
        items = []
        while day.isoformat() <= end:
            current = day.isoformat()
            day += timedelta(days=1)
            if not is_trigger_day(metadata, calendar, current):
                continue
            feature_date = resolve_live_context(metadata, predict_date=current, calendar=calendar).feature_date
            cutoff_at = production_aligned_cutoff_at(metadata.task_type, current)
            if feature_date <= last_data_day and generation_satisfies_cutoff(generation_id, cutoff_at):
                items.append((current, feature_date))
        plans.append((scheme, metadata, items))
    return plans


def c23_nominal_request(metadata: Any, request: Any, day: str, bridge_days: Sequence[str]) -> Any:
    """c23 周/月频交付以名义决策日（周五 / 15 日）为信号日：节假日时 feature_date 取名义日，daily_cutoff_key 取
    C23 DataBridge 中不晚于名义日的最后一个收盘日；目标日仍用平台语义（与 Actuals 对齐）。"""
    if metadata.frequency not in ("weekly", "monthly"):
        return request
    signal = date.fromisoformat(day)
    nominal = day if metadata.frequency == "monthly" else (signal - timedelta(days=signal.weekday() - 4)).isoformat()
    if request.feature_date == nominal:
        return request
    cutoff = bridge_days[bisect_right(bridge_days, nominal) - 1]
    return replace(
        request, feature_date=nominal, daily_cutoff_key=cutoff,
        request_id=f"{metadata.scheme_id}:{day}:{nominal}:{request.target_date}",
    )


def build_c23_bridge(cohort: Cohort, *, snapshot_data_dir: Path, as_of: str, work: Path, python: str) -> Path:
    """一次 c23 超级因子构建：平台快照 → 1,725 因子与标签（确定性数值运行时）→ 含 C23 列的 DataBridge。"""
    home = work / "home"
    home.mkdir(exist_ok=True)
    _run_step(python, C23_FACTOR_BUILDER,
              [str(cohort.delivery / "因子复现" / "recompute.py"), str(snapshot_data_dir), as_of, str(work / "factors")],
              cwd=work, home=home)
    _run_step(python, cohort.delivery / "工具" / "prepare_bridge.py",
              ["--base-data-dir", str(snapshot_data_dir), "--factor-matrix-dir", str(work / "factors"),
               "--output-dir", str(work / "bridge")],
              cwd=work, home=home)
    return work / "bridge"


def projection_digests(data_dir: Path, projection: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """方案实际读取的快照列（文件 → 列）按原始文本逐列取摘要。"""
    digests = {}
    for filename, columns in sorted(projection.items()):
        frame = pd.read_csv(Path(data_dir) / filename, usecols=list(columns), dtype=str, keep_default_na=False)
        payload = frame[list(columns)].to_csv(index=False, lineterminator="\n").encode("utf-8")
        digests[f"snapshot/{filename}"] = hashlib.sha256(payload).hexdigest()
    return digests


def _scheme_backtest(
    script: Path, requests: Sequence[Any], *, data_dir: Path, work: Path, tag: str, python: str, overlay: Path,
    portable: bool = False,
) -> tuple[pd.DataFrame | None, str]:
    request_path, result_path = work / "requests" / f"{tag}.csv", work / "results" / f"{tag}.csv"
    request_path.parent.mkdir(exist_ok=True)
    result_path.parent.mkdir(exist_ok=True)
    pd.DataFrame([{name: getattr(r, name) for name in REQUEST_FIELDS} for r in requests]).to_csv(request_path, index=False)
    completed = subprocess.run(
        [python, *_SUBPROCESS_PYTHON_FLAGS, str(OVERLAY_BOOT), *(["--portable"] if portable else []),
         str(overlay), str(script), "backtest",
         "--requests", str(request_path), "--data-dir", str(data_dir), "--output", str(result_path)],
        cwd=work, env=_subprocess_env(work / "home"), capture_output=True, text=True, timeout=STEP_TIMEOUT_SEC,
    )
    if completed.returncode == 0:
        return pd.read_csv(result_path, dtype=str), ""
    return None, completed.stderr


def solve_scheme_requests(
    script: Path, requests: Sequence[Any], *, tag: str, **kwargs: Any
) -> tuple[list[pd.DataFrame], list[str]]:
    """运行一个方案的一批 Request；给不出方向的 Request 剔除并返回其 id，其他失败直接抛出。"""
    pending, skipped = list(requests), []
    while pending:
        result, stderr = _scheme_backtest(script, pending, tag=tag, **kwargs)
        if result is not None:
            return [result], skipped
        bad = next((stderr.rsplit(m, 1)[1].split()[0] for m in UNANSWERABLE_WITH_ID if m in stderr), None)
        if bad is not None and any(r.request_id == bad for r in pending):
            skipped.append(bad)
            pending = [r for r in pending if r.request_id != bad]
            continue
        if any(marker in stderr for marker in UNANSWERABLE_WITHOUT_ID):
            if len(pending) == 1:
                return [], skipped + [pending[0].request_id]
            middle = len(pending) // 2
            left = solve_scheme_requests(script, pending[:middle], tag=tag + "a", **kwargs)
            right = solve_scheme_requests(script, pending[middle:], tag=tag + "b", **kwargs)
            return left[0] + right[0], skipped + left[1] + right[1]
        raise RuntimeError(f"super factor scheme {script.stem} failed:\n{stderr[-2000:]}")
    return [], skipped


def request_cohort_rows(
    cohort: Cohort,
    schemes: Sequence[Mapping[str, Any]],
    *,
    starts: Mapping[str, str],
    end: str,
    engine: Any,
    snapshot: Any,
    calendar: Any,
    work: Path,
    python: str,
) -> "CohortResult":
    """按触发日运行一个批次：规划 Request → （c23）一次超级因子构建 → 各方案批量运行 → 平台预测行。"""
    data_dir = Path(snapshot.data_dir)
    last_data_day = snapshot_last_day(data_dir)
    plans = [plan for plan in plan_trigger_days(cohort, schemes, starts=starts, end=end,
                                                 last_data_day=last_data_day, calendar=calendar,
                                                 generation_id=snapshot.generation_id) if plan[2]]
    if not plans:
        return CohortResult([], 0, "", {}, 0)
    home = work / "home"
    home.mkdir(exist_ok=True)
    overlay = xgboost_overlay(python, home)
    bridge_days: list[str] = []
    if cohort.runtime_type == C23_RUNTIME:
        data_dir = build_c23_bridge(cohort, snapshot_data_dir=Path(snapshot.data_dir), as_of=last_data_day,
                                    work=work, python=python)
        bridge_days = sorted(pd.read_csv(data_dir / "daily_output.csv", usecols=["date"], dtype=str)["date"])
        file_digests = model_input_digests(work / "factors")
    else:
        file_digests = projection_digests(data_dir, cohort.spec["input_projection"])
    cutoffs = resolve_blackbox_input_cutoffs_bulk(
        snapshot, feature_dates={feature for _, _, items in plans for _, feature in items}, engine=engine,
    )
    jobs = []
    for scheme, metadata, items in plans:
        requests = []
        for day, feature_date in items:
            request = build_live_request(metadata, predict_date=day, calendar=calendar, cutoffs=cutoffs[feature_date])
            if cohort.runtime_type == C23_RUNTIME:
                request = c23_nominal_request(metadata, request, day, bridge_days)
            requests.append(request)
        jobs.append((scheme, metadata, requests))

    def run_one(job):
        scheme, metadata, requests = job
        script = cohort.delivery / "schemes" / metadata.scheme_id / f"{metadata.scheme_id}.py"
        frames, skipped = solve_scheme_requests(
            script, requests, tag=metadata.scheme_id, data_dir=data_dir, work=work, python=python, overlay=overlay,
            portable=bool(cohort.spec.get("portable_scheme_numerics")),
        )
        return scheme, requests, frames, skipped

    rows: list[dict[str, Any]] = []
    skipped_total = 0
    with ThreadPoolExecutor(max_workers=SCHEME_WORKERS) as pool:
        for scheme, requests, frames, skipped in pool.map(run_one, jobs):
            skipped_total += len(skipped)
            by_id = {r.request_id: r for r in requests if r.request_id not in set(skipped)}
            result = pd.concat(frames) if frames else pd.DataFrame(columns=["request_id"])
            if sorted(result["request_id"]) != sorted(by_id):
                raise RuntimeError(f"super factor scheme {scheme['scheme_id']} results differ from its requests")
            for record in result.itertuples(index=False):
                request = by_id[record.request_id]
                if record.target_date != request.target_date or record.feature_date != request.feature_date:
                    raise RuntimeError(f"super factor scheme {scheme['scheme_id']} echo mismatch {record.request_id}")
                rows.append({
                    "scheme_id": scheme["base_scheme_id"],
                    "target_tenor": scheme["target_tenor"],
                    "horizon": int(scheme["horizon"]),
                    "predict_date": request.predict_date,
                    "feature_date": request.feature_date,
                    "target_date": request.target_date,
                    "predicted_direction": int(record.predicted_direction),
                    "model_version": scheme["extra"].get("algorithm_version"),
                    "extra": {"request_id": request.request_id},
                })
    return CohortResult(rows, 0, combined_input_digest(file_digests), file_digests, skipped_total)


# ---------- 子命令 ----------


def _work_dir(prefix: str) -> Path:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=WORK_ROOT))


def _runner_lock() -> ExclusiveFileLock:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    return ExclusiveFileLock(WORK_ROOT.resolve() / "runner.lock")


def model_input_digests(*roots: Path) -> dict[str, str]:
    """方案实际输入（因子面板与标签）逐文件内容摘要；.gz 按解压后内容计，.npz 按数组内容计（不含压缩包时间戳）。"""
    digests: dict[str, str] = {}
    for root in roots:
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            if path.suffix == ".npz":
                data = _npz_content(path)
            else:
                data = path.read_bytes()
                if path.suffix == ".gz":
                    data = gzip.decompress(data)
            digests[f"{root.name}/{path.relative_to(root).as_posix()}"] = hashlib.sha256(data).hexdigest()
    return digests


def _npz_content(path: Path) -> bytes:
    buffer = io.BytesIO()
    with np.load(path, allow_pickle=False) as archive:
        for name in sorted(archive.files):
            array = archive[name]
            buffer.write(f"{name}\t{array.dtype.str}\t{array.shape}\n".encode())
            buffer.write(np.ascontiguousarray(array).tobytes())
    return buffer.getvalue()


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
    skipped: int = 0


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
                if cohort.runtime_type in REQUEST_RUNTIMES:
                    starts = {scheme["scheme_id"]: cohort.spec["history_start"] for scheme in cohort.schemes}
                    result = request_cohort_rows(
                        cohort, cohort.schemes, starts=starts, end=snapshot.refresh_date, engine=engine,
                        snapshot=snapshot, calendar=calendar, work=work, python=python,
                    )
                else:
                    result = _cohort_rows(
                        cohort, cohort.schemes, engine=engine, snapshot=snapshot,
                        calendar=calendar, work=work, python=python,
                    )
                rows, mismatched = result.rows, result.target_mismatch
            finally:
                if not args.keep_work:
                    shutil.rmtree(work, ignore_errors=True)
            # 早期历史存在同一目标日对应两个特征日的方案输出，排序键带上 feature_date 保证两端文件逐字节可比。
            frame = pd.DataFrame([{k: v for k, v in row.items() if k != "extra"} for row in rows]).sort_values(
                ["scheme_id", "target_tenor", "horizon", "target_date", "feature_date"], kind="mergesort"
            )
            frame.to_csv(out / f"{cohort.name}.csv", index=False)
            summary["cohorts"][cohort.name] = {
                "rows": len(frame),
                "target_mismatch": mismatched,
                "skipped": result.skipped,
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
        latest_feature = read_super_factor_latest_feature_dates(engine)
        latest_predict = read_super_factor_latest_predict_dates(engine)
        for name, schemes in sorted(selected.items()):
            cohort = cohorts[name]
            build_key = None
            if cohort.runtime_type == FROZEN_RUNTIME:
                build_key = _frozen_build_key(schemes, snapshot)
                if _read_frozen_build_key() == build_key:
                    report["cohorts"][name] = {"schemes": len(schemes), "skipped_no_new_data": True,
                                               "inserted": 0, "duplicates": 0}
                    continue
            work = _work_dir(f"run-{name}-")
            try:
                if cohort.runtime_type in REQUEST_RUNTIMES:
                    result = request_cohort_rows(
                        cohort, schemes, starts=_request_starts(schemes, latest_predict, run_date), end=run_date,
                        engine=engine, snapshot=snapshot, calendar=calendar, work=work, python=python,
                    )
                    pending = [
                        {**row, "extra": {**row["extra"],
                                          "source": "live" if row["predict_date"] == run_date else "catchup"}}
                        for row in result.rows
                    ]
                else:
                    result = _cohort_rows(
                        cohort, schemes, engine=engine, snapshot=snapshot,
                        calendar=calendar, work=work, python=python,
                    )
                    pending, held_back = _frozen_pending(
                        result.rows,
                        latest_feature,
                        task_types={
                            (scheme["base_scheme_id"], scheme["target_tenor"], int(scheme["horizon"])):
                                str(scheme["task_type"])
                            for scheme in schemes
                        },
                        generation_id=snapshot.generation_id,
                    )
                    if held_back:
                        # 有暂缓到截止时刻之后的行时不记构建键，截止后的同日快照仍会重建并发布。
                        build_key = None
            finally:
                shutil.rmtree(work, ignore_errors=True)
            for row in pending:
                row["extra"].update(run_date=run_date, data_snapshot_id=snapshot.snapshot_id,
                                    input_digest=result.input_digest)
            insert_result = insert_super_factor_predictions(engine, pending)
            if build_key is not None:
                _write_frozen_build_key(build_key)
            report["cohorts"][name] = {
                "schemes": len(schemes),
                "target_mismatch": result.target_mismatch,
                "skipped": result.skipped,
                "input_digest": result.input_digest,
                "input_file_digests": result.input_file_digests,
                **insert_result,
            }
    print(json.dumps(report, ensure_ascii=False))
    return 0


def _frozen_build_key(schemes: Sequence[Mapping[str, Any]], snapshot: Any) -> dict[str, Any]:
    """冻结方案的输出只取决于快照最新日期、登记方案集合与接入清单；三者不变则不会产生新行。"""
    return {
        "snapshot_last_day": snapshot_last_day(Path(snapshot.data_dir)),
        "scheme_ids": sorted(str(scheme["scheme_id"]) for scheme in schemes),
        "manifest_sha256": _sha256(MANIFEST_PATH),
    }


def _read_frozen_build_key() -> dict[str, Any] | None:
    try:
        return json.loads(SF_LAST_BUILD.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_frozen_build_key(key: Mapping[str, Any]) -> None:
    temporary = SF_LAST_BUILD.with_suffix(".tmp")
    temporary.write_text(json.dumps(key, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, SF_LAST_BUILD)


def _request_starts(
    schemes: Sequence[Mapping[str, Any]], latest_predict: Mapping[tuple[str, str, int], str], run_date: str
) -> dict[str, str]:
    """按触发日运行的方案从已发布最新 predict_date 的次日补起；尚无发布的方案只排当天。"""
    starts = {}
    for scheme in schemes:
        last = latest_predict.get((scheme["base_scheme_id"], scheme["target_tenor"], int(scheme["horizon"])))
        starts[scheme["scheme_id"]] = (date.fromisoformat(last) + timedelta(days=1)).isoformat() if last else run_date
    return starts


def _frozen_pending(
    rows: Sequence[Mapping[str, Any]],
    latest_feature: Mapping[tuple[str, str, int], str],
    *,
    task_types: Mapping[tuple[str, str, int], str] | None = None,
    generation_id: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """冻结方案输出全历史：只取每个方案已发布最新 feature_date 之后的行。

    对齐生产的周收、月中收行在快照 generation 晚于该期截止时刻之前暂缓发布（返回暂缓行数），
    同一目标日只发布 feature_date 最新的一行。
    """
    task_types = task_types or {}
    newest: dict[tuple[str, str, int], str] = {}
    latest_by_target: dict[tuple[str, str, int, str], str] = {}
    for row in rows:
        scope = (row["scheme_id"], row["target_tenor"], row["horizon"])
        newest[scope] = max(newest.get(scope, ""), row["feature_date"])
        target_key = (*scope, row["target_date"])
        latest_by_target[target_key] = max(latest_by_target.get(target_key, ""), row["feature_date"])
    pending = []
    held_back = 0
    for row in rows:
        scope = (row["scheme_id"], row["target_tenor"], row["horizon"])
        if row["feature_date"] <= latest_feature.get(scope, ""):
            continue
        cutoff_at = production_aligned_cutoff_at(task_types.get(scope, ""), row["predict_date"])
        if not generation_satisfies_cutoff(generation_id, cutoff_at):
            held_back += 1
            continue
        if row["feature_date"] != latest_by_target[(*scope, row["target_date"])]:
            continue
        pending.append({**row, "extra": {"source": "live" if row["feature_date"] == newest[scope] else "catchup"}})
    return pending, held_back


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
    build_xgboost = commands.add_parser("build-xgboost", help="在本机构建并自检确定性 XGBoost 覆盖包")
    build_xgboost.add_argument("--cmake", required=True, help="cmake 可执行文件路径")
    args = parser.parse_args(argv)
    try:
        handler = {"run": command_run, "replay": command_replay, "register": command_register,
                   "build-xgboost": command_build_xgboost}[args.command]
        return handler(args)
    except ExclusiveFileLockUnavailable:
        logger.error("another super factor run holds the lock")
        return 73


if __name__ == "__main__":
    sys.exit(main())
