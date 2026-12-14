"""周收、月中收对齐生产时点：数据截止时刻、refresh_date 与对齐入口的合同。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from shared import prediction_context as ctx

SH = ZoneInfo("Asia/Shanghai")


def test_data_refresh_date_moves_only_aligned_mid_month_to_the_16th() -> None:
    assert ctx.data_refresh_date_for("monthly", "2026-12-15") == "2026-12-16"
    assert ctx.data_refresh_date_for("monthly", "2026-11-15") == "2026-11-15"
    assert ctx.data_refresh_date_for("monthly_average", "2026-12-31") == "2026-12-31"
    assert ctx.data_refresh_date_for("weekly_point", "2026-12-20") == "2026-12-20"
    assert ctx.data_refresh_date_for("T+5", "2026-12-15") == "2026-12-15"


def test_cutoff_is_2315_of_the_data_refresh_date() -> None:
    assert ctx.production_aligned_cutoff_at("weekly_point", "2026-12-20") == datetime(2026, 12, 20, 23, 15, tzinfo=SH)
    assert ctx.production_aligned_cutoff_at("weekly_average", "2026-12-20") == datetime(2026, 12, 20, 23, 15, tzinfo=SH)
    assert ctx.production_aligned_cutoff_at("monthly", "2026-12-15") == datetime(2026, 12, 16, 23, 15, tzinfo=SH)
    assert ctx.production_aligned_cutoff_at("weekly_point", "2026-12-12") is None  # 切换前的周六信号
    assert ctx.production_aligned_cutoff_at("monthly", "2026-11-15") is None
    assert ctx.production_aligned_cutoff_at("T+5", "2026-12-20") is None


def test_generation_cutoff_check_fails_closed() -> None:
    cutoff = datetime(2026, 12, 20, 23, 15, tzinfo=SH)
    assert ctx.generation_satisfies_cutoff("full-20261220-231610-e7aa9e9ea340", cutoff)
    assert not ctx.generation_satisfies_cutoff("full-20261220-063114-e7aa9e9ea340", cutoff)
    assert not ctx.generation_satisfies_cutoff("snapshot-1ca9", cutoff)
    assert not ctx.generation_satisfies_cutoff(None, cutoff)
    assert ctx.generation_satisfies_cutoff(None, None)


def _cfg(task_type: str, frequency: str) -> SimpleNamespace:
    return SimpleNamespace(
        scheme_id=f"s_{task_type}", task_type=task_type, frequency=frequency, status="active",
        runtime_type="blackbox_v2", input_source="data_bridge_current",
    )


class _Calendar:
    def covers(self, value: str) -> bool:
        return True

    def previous_trading_day(self, value: str) -> str:
        current = date.fromisoformat(value) - timedelta(days=1)
        while current.weekday() >= 5:
            current -= timedelta(days=1)
        return current.isoformat()

    def is_trading_day(self, value: str) -> bool:
        return date.fromisoformat(value).weekday() < 5


def _run(cadence: str, host_date: str, now: datetime, *, generation_id: str = "full-20261220-231610-ab12"):
    from scripts import run_aligned_period_predictions as job

    runner = MagicMock(return_value=SimpleNamespace(to_payload=lambda: {"cadence": cadence, "exit_code": 0}))
    refresh = MagicMock(return_value=(0, {"status": "ok", "state": {"generation_id": generation_id}}))
    with (
        patch.object(job, "require_deployment_target_for_control_plane"),
        patch.object(job, "discover_schemes", return_value=[_cfg("weekly_point", "weekly"), _cfg("monthly", "monthly")]),
        patch.object(job, "create_engine_from_env", return_value=MagicMock()),
        patch.object(job, "resolve_database_lifecycle", side_effect=lambda engine, configs: configs),
        patch.object(job, "get_calendar", return_value=_Calendar()),
        patch.object(job, "build_weekly_live_context", return_value=SimpleNamespace(feature_date="2026-12-18")),
        patch.object(job, "refresh_data_bridge", refresh),
        patch.object(job, "_runner_for_control_plane", return_value=runner),
    ):
        result = job.run_aligned_job(
            control_plane="launchd", cadence=cadence, host_date=host_date, now=now, algo_env="forecast_env",
            refresh_start="23:15", refresh_deadline="23:55",
        )
    return result, refresh, runner


def test_weekly_job_refuses_before_cutoff_without_side_effects() -> None:
    result, refresh, runner = _run("weekly", "2026-12-20", datetime(2026, 12, 20, 23, 14, tzinfo=SH))
    assert (result.outcome, result.exit_code) == ("before_cutoff", 2)
    refresh.assert_not_called()
    runner.assert_not_called()


def test_weekly_job_forces_refresh_then_runs_sunday_batch() -> None:
    result, refresh, runner = _run("weekly", "2026-12-20", datetime(2026, 12, 20, 23, 15, tzinfo=SH))
    assert (result.outcome, result.predict_date) == ("success", "2026-12-20")
    assert refresh.call_args.kwargs["refresh_date"] == "2026-12-20"
    assert refresh.call_args.kwargs["expected_feature_date"] == "2026-12-18"
    assert runner.call_args.args == ("weekly",)
    assert runner.call_args.kwargs["predict_date"] == "2026-12-20"


def test_weekly_job_is_not_applicable_on_pre_cutover_sunday() -> None:
    result, refresh, runner = _run("weekly", "2026-12-13", datetime(2026, 12, 13, 23, 15, tzinfo=SH))
    assert result.outcome == "not_applicable"
    refresh.assert_not_called()
    runner.assert_not_called()


def test_job_rejects_generation_published_before_cutoff() -> None:
    result, _, runner = _run(
        "weekly", "2026-12-20", datetime(2026, 12, 20, 23, 15, tzinfo=SH),
        generation_id="full-20261220-063114-ab12",
    )
    assert result.outcome == "refresh_before_cutoff"
    runner.assert_not_called()


def test_mid_month_job_runs_on_16th_with_predict_date_15th() -> None:
    result, refresh, runner = _run(
        "monthly", "2026-12-16", datetime(2026, 12, 16, 23, 16, tzinfo=SH),
        generation_id="full-20261216-231600-ab12",
    )
    assert (result.outcome, result.predict_date) == ("success", "2026-12-15")
    assert refresh.call_args.kwargs["refresh_date"] == "2026-12-16"
    assert refresh.call_args.kwargs["expected_feature_date"] == "2026-12-15"
    assert runner.call_args.kwargs["predict_date"] == "2026-12-15"


@pytest.mark.parametrize("host_date", ["2026-12-15", "2026-12-17"])
def test_mid_month_job_only_on_the_16th(host_date: str) -> None:
    result, refresh, runner = _run("monthly", host_date, datetime.fromisoformat(f"{host_date}T23:30:00+08:00"))
    assert result.outcome == "not_applicable"
    refresh.assert_not_called()
    runner.assert_not_called()
