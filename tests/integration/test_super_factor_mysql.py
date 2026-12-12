"""超级因子写入在真实 MySQL 上的事务合同：JSON 列、业务键锁与冲突整批回滚。"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from scheduler.repository import insert_super_factor_predictions, sync_super_factor_registry

pytestmark = pytest.mark.mysql_integration

REGISTRY_ROW = {
    "scheme_id": "sf_it__h5__5Y", "base_scheme_id": "sf_it", "name": "超级因子集成测试", "owner": "lw",
    "description": "", "horizon": 5, "task_type": "T+5", "runtime_type": "super_factor_frozen",
    "frequency": "daily", "target_tenor": "5Y", "deployed_at": "2026-11-16", "research_round": "v1",
    "extra": {"frozen_scheme_id": "sf_It"},
}


def _row(target_date: str, direction: int = 1) -> dict:
    return {
        "scheme_id": "sf_it", "target_tenor": "5Y", "horizon": 5, "predict_date": "2026-12-01",
        "feature_date": "2026-12-01", "target_date": target_date, "predicted_direction": direction,
        "model_version": "sf_It", "extra": {"source": "live", "run_date": "2026-12-01"},
    }


def test_super_factor_insert_only_is_atomic_on_mysql(mysql_test_engine) -> None:
    engine = mysql_test_engine
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM t_super_factor_predictions WHERE scheme_id = 'sf_it'"))
        connection.execute(text("DELETE FROM t_super_factor_registry WHERE scheme_id = 'sf_it__h5__5Y'"))
    try:
        assert sync_super_factor_registry(engine, [REGISTRY_ROW])["inserted"] == 1
        assert insert_super_factor_predictions(engine, [_row("2026-12-08")]) == {"inserted": 1, "duplicates": 0}
        with pytest.raises(ValueError, match="different content"):
            insert_super_factor_predictions(engine, [_row("2026-12-09"), _row("2026-12-08", direction=-1)])
        with engine.connect() as connection:
            rows = connection.execute(text(
                "SELECT target_date, predicted_direction, JSON_UNQUOTE(JSON_EXTRACT(extra, '$.source')) AS source, "
                "result_segment FROM t_super_factor_predictions WHERE scheme_id = 'sf_it'"
            )).mappings().all()
        assert [(str(r["target_date"]), r["predicted_direction"], r["source"], r["result_segment"]) for r in rows] == [
            ("2026-12-08", 1, "live", "live"),
        ]
    finally:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM t_super_factor_predictions WHERE scheme_id = 'sf_it'"))
            connection.execute(text("DELETE FROM t_super_factor_registry WHERE scheme_id = 'sf_it__h5__5Y'"))
