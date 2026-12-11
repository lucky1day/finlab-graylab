"""超级因子方案合同：登记身份不可漂移、预测 insert-only、接入清单字节校验与日期口径。"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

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
