"""超级因子方案合同：登记身份不可漂移、预测 insert-only、接入清单字节校验与日期口径。"""

from __future__ import annotations

import gzip
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, text

from scheduler import super_factor_runner as runner
from scheduler.repository import (
    insert_super_factor_predictions,
    read_super_factor_latest_feature_dates,
    sync_super_factor_registry,
)


def _engine():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(text(
            """CREATE TABLE t_super_factor_registry (
                id INTEGER PRIMARY KEY, scheme_id TEXT UNIQUE, base_scheme_id TEXT, name TEXT,
                owner TEXT, description TEXT, horizon INTEGER, task_type TEXT, runtime_type TEXT,
                frequency TEXT, target_tenor TEXT, status TEXT, deployed_at DATE,
                research_round TEXT, extra TEXT
            )"""
        ))
        connection.execute(text(
            """CREATE TABLE t_super_factor_predictions (
                id INTEGER PRIMARY KEY, scheme_id TEXT, target_tenor TEXT, horizon INTEGER,
                predict_date DATE, feature_date DATE, target_date DATE,
                predicted_direction INTEGER, model_version TEXT, extra TEXT,
                UNIQUE (scheme_id, target_tenor, horizon, target_date)
            )"""
        ))
    return engine


REGISTRY_ROW = {
    "scheme_id": "sf_demo__h5__5Y",
    "base_scheme_id": "sf_demo",
    "name": "超级因子示例",
    "owner": "lw",
    "description": "",
    "horizon": 5,
    "task_type": "T+5",
    "runtime_type": "super_factor_frozen",
    "frequency": "daily",
    "target_tenor": "5Y",
    "deployed_at": "2026-11-16",
    "research_round": "v1",
    "extra": {"frozen_scheme_id": "sf_Demo"},
}


def _prediction(target_date: str, direction: int = 1, **overrides):
    row = {
        "scheme_id": "sf_demo", "target_tenor": "5Y", "horizon": 5,
        "predict_date": "2026-12-01", "feature_date": "2026-12-01",
        "target_date": target_date, "predicted_direction": direction,
        "model_version": "sf_Demo", "extra": {"source": "live"},
    }
    row.update(overrides)
    return row


def _count(engine) -> int:
    with engine.connect() as connection:
        return connection.execute(text("SELECT COUNT(*) FROM t_super_factor_predictions")).scalar()


def test_registry_sync_is_idempotent_and_rejects_identity_drift() -> None:
    engine = _engine()
    assert sync_super_factor_registry(engine, [REGISTRY_ROW]) == {"inserted": 1, "unchanged": 0}
    # 展示字段变化不回写；身份字段变化必须失败。
    renamed = {**REGISTRY_ROW, "name": "改名"}
    assert sync_super_factor_registry(engine, [renamed]) == {"inserted": 0, "unchanged": 1}
    with pytest.raises(ValueError, match="identity drift"):
        sync_super_factor_registry(engine, [{**REGISTRY_ROW, "horizon": 1}])
    with pytest.raises(ValueError, match="runtime_type"):
        sync_super_factor_registry(engine, [{**REGISTRY_ROW, "runtime_type": "blackbox_v2"}])


def test_predictions_are_insert_only_within_registered_scope() -> None:
    engine = _engine()
    sync_super_factor_registry(engine, [REGISTRY_ROW])

    assert insert_super_factor_predictions(engine, [_prediction("2026-12-08")]) == {
        "inserted": 1, "duplicates": 0,
    }
    # 完全相同的重复被跳过；新键照常写入。
    assert insert_super_factor_predictions(
        engine, [_prediction("2026-12-08"), _prediction("2026-12-09", feature_date="2026-12-02", predict_date="2026-12-02")]
    ) == {"inserted": 1, "duplicates": 1}
    # 同键不同方向：整批失败，不写入同批的新键。
    with pytest.raises(ValueError, match="different content"):
        insert_super_factor_predictions(
            engine, [_prediction("2026-12-08", direction=-1), _prediction("2026-12-10", feature_date="2026-12-03", predict_date="2026-12-03")]
        )
    assert _count(engine) == 2
    # 未登记范围拒绝。
    with pytest.raises(ValueError, match="outside active registry"):
        insert_super_factor_predictions(engine, [_prediction("2026-12-11", target_tenor="10Y")])
    assert read_super_factor_latest_feature_dates(engine) == {("sf_demo", "5Y", 5): "2026-12-02"}


def test_manifest_matches_delivery_bytes() -> None:
    cohorts = runner.load_manifest()
    assert cohorts["sf"].runtime_type == "super_factor_frozen"
    assert len(cohorts["sf"].schemes) == 15
    for scheme in cohorts["sf"].schemes:
        assert (cohorts["sf"].delivery / "frozen" / scheme["extra"]["frozen_scheme_id"]).is_dir()


def test_manifest_rejects_modified_delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    shutil.copytree(runner.PROJECT_ROOT / "super_factor", project / "super_factor")
    shutil.copytree(runner.PROJECT_ROOT / "source_evidence" / "super_factor", project / "source_evidence" / "super_factor")
    monkeypatch.setattr(runner, "PROJECT_ROOT", project)
    manifest = project / "super_factor" / "manifest.json"
    delivery = project / json.loads(manifest.read_text())["cohorts"]["sf"]["delivery"]
    target = next((delivery / "frozen").glob("*/run_frozen.py"))
    target.write_text(target.read_text() + "\n# tampered\n")
    with pytest.raises(ValueError, match="delivery file changed"):
        runner.load_manifest(manifest)


@pytest.mark.parametrize(
    ("task_type", "feature_date", "predict_date"),
    [
        ("T+5", "2026-12-01", "2026-12-01"),
        ("monthly", "2026-11-13", "2026-11-13"),
        ("weekly_point", "2026-12-04", "2026-12-05"),  # 周五 → 周六
        ("weekly_point", "2025-09-30", "2025-10-04"),  # 节前短周周二 → 该周周六
        ("weekly_point", "2026-12-18", "2026-12-20"),  # 对齐生产后：周五 → 该周周日
        ("weekly_point", "2026-12-16", "2026-12-20"),  # 对齐生产后的短周 → 该周周日
        ("monthly", "2026-12-15", "2026-12-15"),
        ("monthly", "2027-05-14", "2027-05-15"),  # 对齐生产后：15 日逢周六 → 记 15 日
    ],
)
def test_sf_predict_date_follows_delivered_history(task_type, feature_date, predict_date) -> None:
    assert runner.sf_predict_date(task_type, feature_date) == predict_date


def test_input_digest_is_content_based_and_detects_changes(tmp_path: Path) -> None:
    def make(root: Path, value: str, level: int) -> Path:
        (root / "factors" / "native").mkdir(parents=True)
        (root / "labels").mkdir()
        (root / "factors" / "native" / "values.csv.gz").write_bytes(
            gzip.compress(f"date,f1\n2026-12-01,{value}\n".encode(), compresslevel=level, mtime=0)
        )
        (root / "labels" / "labels_Tp5.csv").write_text("tenor,feature_date\n5Y,2026-12-01\n")
        return root

    first = make(tmp_path / "a", "0.5", 9)
    second = make(tmp_path / "b", "0.5", 1)  # 压缩字节不同、内容相同
    third = make(tmp_path / "c", "0.50000000000000011", 9)
    digest = lambda root: runner.combined_input_digest(runner.model_input_digests(root / "factors", root / "labels"))
    assert digest(first) == digest(second)
    assert digest(first) != digest(third)
    assert set(runner.model_input_digests(first / "factors", first / "labels")) == {
        "factors/native/values.csv.gz", "labels/labels_Tp5.csv",
    }


# ---------- c23 / curated：按触发日运行 ----------


def test_request_cohorts_match_delivery_metadata() -> None:
    cohorts = runner.load_manifest()
    assert {name: len(c.schemes) for name, c in cohorts.items()} == {"sf": 15, "c23": 23, "curated": 36}
    for name in ("c23", "curated"):
        assert cohorts[name].runtime_type in runner.REQUEST_RUNTIMES
        for scheme in cohorts[name].schemes:
            assert scheme["owner"] == "jj"
            metadata = runner.scheme_metadata(cohorts[name], scheme)
            assert (cohorts[name].delivery / "schemes" / metadata.scheme_id / f"{metadata.scheme_id}.py").is_file()


@dataclass(frozen=True)
class _Request:
    request_id: str
    predict_date: str = "2026-12-12"
    feature_date: str = "2026-12-11"
    target_date: str = "2026-12-18"
    daily_cutoff_key: str = "2026-12-11"
    weekly_cutoff_key: str = "202650"
    monthly_cutoff_key: str = "202612"


def test_c23_weekly_request_uses_nominal_friday_on_holiday_weeks() -> None:
    weekly = SimpleNamespace(frequency="weekly", scheme_id="c23_week_5y_equal_all")
    holiday = _Request("x", predict_date="2026-10-03", feature_date="2026-09-30", target_date="2026-10-16",
                       daily_cutoff_key="2026-09-30")
    adjusted = runner.c23_nominal_request(weekly, holiday, "2026-10-03", ["2026-09-29", "2026-09-30", "2026-10-08"])
    assert (adjusted.feature_date, adjusted.daily_cutoff_key) == ("2026-10-02", "2026-09-30")
    assert adjusted.request_id == "c23_week_5y_equal_all:2026-10-03:2026-10-02:2026-10-16"
    normal = _Request("y", predict_date="2026-12-12", feature_date="2026-12-11")
    assert runner.c23_nominal_request(weekly, normal, "2026-12-12", ["2026-12-11"]) is normal
    daily = SimpleNamespace(frequency="daily", scheme_id="c23_daily_5y_equal_all")
    assert runner.c23_nominal_request(daily, holiday, "2026-10-03", ["2026-09-30"]) is holiday


def test_unanswerable_requests_are_skipped_and_other_failures_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = [_Request(f"r{i}") for i in range(7)]

    def fake(script, batch, **_kwargs):
        ids = [r.request_id for r in batch]
        if "r1" in ids:
            return None, "error: no valid direction for request: r1\n"
        if "r4" in ids:
            return None, "ValueError: model score is nonfinite\n"
        return pd.DataFrame({"request_id": ids}), ""

    monkeypatch.setattr(runner, "_scheme_backtest", fake)
    frames, skipped = runner.solve_scheme_requests(Path("s.py"), requests, tag="s")
    assert sorted(skipped) == ["r1", "r4"]
    assert sorted(pd.concat(frames)["request_id"]) == ["r0", "r2", "r3", "r5", "r6"]
    monkeypatch.setattr(runner, "_scheme_backtest", lambda *_a, **_k: (None, "Traceback: KeyError 'x'"))
    with pytest.raises(RuntimeError, match="failed"):
        runner.solve_scheme_requests(Path("s.py"), requests, tag="s")


def test_request_starts_resume_after_latest_published_predict_date() -> None:
    schemes = [
        {"scheme_id": "a__h5__5Y", "base_scheme_id": "a", "target_tenor": "5Y", "horizon": 5},
        {"scheme_id": "b__h1__3Y", "base_scheme_id": "b", "target_tenor": "3Y", "horizon": 1},
    ]
    starts = runner._request_starts(schemes, {("a", "5Y", 5): "2026-12-11"}, "2026-12-14")
    assert starts == {"a__h5__5Y": "2026-12-12", "b__h1__3Y": "2026-12-14"}


def test_npz_and_projection_digests_are_content_based(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        np.savez_compressed(tmp_path / name / "g.npz", matrix=np.arange(6.0).reshape(2, 3), dates=np.array(["2026-12-11"]))
    first = runner.model_input_digests(tmp_path / "a")
    assert first == {"a/g.npz": runner.model_input_digests(tmp_path / "b")["b/g.npz"]}
    (tmp_path / "snap").mkdir()
    (tmp_path / "snap" / "daily_output.csv").write_text("date,TB1YWI0C,OTHER\n2026-12-11,1.2,9\n")
    projection = {"daily_output.csv": ["date", "TB1YWI0C"]}
    before = runner.projection_digests(tmp_path / "snap", projection)
    (tmp_path / "snap" / "daily_output.csv").write_text("date,TB1YWI0C,OTHER\n2026-12-11,1.2,8\n")
    assert runner.projection_digests(tmp_path / "snap", projection) == before  # 方案不读的列变化不影响
    (tmp_path / "snap" / "daily_output.csv").write_text("date,TB1YWI0C,OTHER\n2026-12-11,1.21,8\n")
    assert runner.projection_digests(tmp_path / "snap", projection) != before


def test_xgboost_overlay_fails_closed_when_not_built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "XGBOOST_ROOT", tmp_path)
    assert len(runner.xgboost_overlay_key()) == 16
    with pytest.raises(RuntimeError, match="build-xgboost"):
        runner.xgboost_overlay("/usr/bin/python3", tmp_path)


def test_frozen_build_key_skips_only_when_snapshot_schemes_and_manifest_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "SF_LAST_BUILD", tmp_path / "sf_last_build.json")
    data = tmp_path / "snap"
    data.mkdir()
    (data / "daily_output.csv").write_text("date,x\n2026-12-10,1\n2026-12-11,2\n")
    snapshot = SimpleNamespace(data_dir=data)
    schemes = [{"scheme_id": "sf_b__h5__5Y"}, {"scheme_id": "sf_a__h1__3Y"}]
    key = runner._frozen_build_key(schemes, snapshot)
    assert key["snapshot_last_day"] == "2026-12-11" and key["scheme_ids"] == ["sf_a__h1__3Y", "sf_b__h5__5Y"]
    assert runner._read_frozen_build_key() is None  # 首次运行没有记录，必须构建
    runner._write_frozen_build_key(key)
    assert runner._read_frozen_build_key() == runner._frozen_build_key(list(reversed(schemes)), snapshot)
    (data / "daily_output.csv").write_text("date,x\n2026-12-11,2\n2026-12-14,3\n")
    assert runner._read_frozen_build_key() != runner._frozen_build_key(schemes, snapshot)  # 快照出现新日期
    assert runner._read_frozen_build_key() != runner._frozen_build_key(schemes[:1], snapshot)  # 登记集合变化


def test_two_end_comparison_reports_row_and_digest_differences() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "compare_super_factor_ends", runner.PROJECT_ROOT / "scripts" / "compare_super_factor_ends.py")
    compare_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare_module)
    row = lambda sid, target, direction, digest="d1": [sid, "5Y", 5, target, "2026-12-11", "2026-12-10", direction, digest, "2026-12-12"]  # noqa: E731
    mac = {"rows": [row("sf_a", "2026-12-17", 1), row("c23_b", "2026-12-17", -1), row("c23_b", "2026-12-18", 1)]}
    same = compare_module.compare(mac, {"rows": [list(r) for r in mac["rows"]]})
    assert (same["differ_count"], same["only_mac3_count"], same["only_ecs_count"], same["digest_mismatch_cohorts"]) == (0, 0, 0, [])
    ecs = {"rows": [row("sf_a", "2026-12-17", -1), row("c23_b", "2026-12-17", -1, "d2")]}
    result = compare_module.compare(mac, ecs)
    assert result["differ_count"] == 1 and result["only_mac3_count"] == 1
    assert result["digest_mismatch_cohorts"] == ["c23"]


def _sf_row(feature_date: str, predict_date: str, target_date: str, scheme: str = "sf_w") -> dict:
    return {
        "scheme_id": scheme, "target_tenor": "3Y", "horizon": 1, "predict_date": predict_date,
        "feature_date": feature_date, "target_date": target_date, "predicted_direction": 1, "model_version": scheme,
    }


def test_frozen_pending_holds_aligned_periods_until_cutoff_and_keeps_latest_feature() -> None:
    rows = [
        _sf_row("2026-12-11", "2026-12-12", "2026-12-18"),  # 切换前，周六信号，不受截止时刻约束
        _sf_row("2026-12-17", "2026-12-20", "2026-12-25"),  # 同一目标日的较早特征行
        _sf_row("2026-12-18", "2026-12-20", "2026-12-25"),
    ]
    scope = {("sf_w", "3Y", 1): "weekly_point"}
    latest = {("sf_w", "3Y", 1): "2026-12-04"}

    early, held = runner._frozen_pending(rows, latest, task_types=scope, generation_id="full-20261220-063100-ab12")
    assert [row["feature_date"] for row in early] == ["2026-12-11"]
    assert held == 2

    late, held = runner._frozen_pending(rows, latest, task_types=scope, generation_id="full-20261220-231610-ab12")
    assert [row["feature_date"] for row in late] == ["2026-12-11", "2026-12-18"]
    assert held == 0

    unparseable, held = runner._frozen_pending(rows[1:], latest, task_types=scope, generation_id=None)
    assert unparseable == [] and held == 2


def test_c23_weekly_nominal_friday_for_sunday_signal() -> None:
    weekly = SimpleNamespace(frequency="weekly", scheme_id="c23_w")
    short_week = _Request("x", predict_date="2026-12-20", feature_date="2026-12-16", target_date="2026-12-25",
                          daily_cutoff_key="2026-12-16")
    adjusted = runner.c23_nominal_request(weekly, short_week, "2026-12-20", ["2026-12-15", "2026-12-16"])
    assert (adjusted.feature_date, adjusted.daily_cutoff_key) == ("2026-12-18", "2026-12-16")
    normal = _Request("y", predict_date="2026-12-20", feature_date="2026-12-18", target_date="2026-12-25")
    assert runner.c23_nominal_request(weekly, normal, "2026-12-20", ["2026-12-18"]) is normal
