#!/usr/bin/env python3
"""按生产（Mac mini）时点运行周收、月中收：截止时刻强制刷新一次 DataBridge，再执行该 cadence 的实盘批次。

- 周收：周日 23:15 触发，predict_date = 当天（周日）。
- 月中收：16 日 23:15 触发，predict_date = 前一天（15 日）。

截止时刻之前不刷新、不预测；刷新后的 generation 必须在截止时刻之后发布，否则不预测。
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sys
from typing import Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scheduler.deployment_scope import (
    DeploymentScopeError,
    require_deployment_target_for_control_plane,
)
from scheduler.discovery import discover_schemes
from scheduler.one_shot_prediction_runner import candidate_matches_cadence
from scheduler.repository import create_engine_from_env, resolve_database_lifecycle
from shared.calendar_service import get_calendar
from shared.prediction_context import (
    build_monthly_live_context,
    build_weekly_live_context,
    generation_satisfies_cutoff,
    is_weekly_signal_date,
    production_aligned_cutoff_at,
)
from scripts.refresh_data_bridge_current import run_command as refresh_data_bridge
from scripts.run_close_predictions import (
    ASIA_SHANGHAI,
    CONTROL_PLANES,
    CloseJobResult,
    _refresh_clock,
    _runner_for_control_plane,
)

ALIGNED_CADENCES = ("weekly", "monthly")
# 截止时刻对应的代表任务：weekly cadence 含 weekly_point / weekly_average，截止规则相同。
_CUTOFF_TASK_TYPE = {"weekly": "weekly_point", "monthly": "monthly"}


def aligned_predict_date(cadence: str, host_date: str) -> str:
    """宿主日对应的 predict_date：周收同日，月中收为前一天。"""
    if cadence == "weekly":
        return host_date
    if cadence == "monthly":
        return (date.fromisoformat(host_date) - timedelta(days=1)).isoformat()
    raise ValueError(f"unsupported aligned cadence: {cadence}")


def _result(outcome: str, exit_code: int, predict_date: str, **kwargs: object) -> CloseJobResult:
    return CloseJobResult(
        outcome=outcome,
        exit_code=exit_code,
        predict_date=predict_date,
        refresh_required=bool(kwargs.get("refresh_required", False)),
        refresh_status=kwargs.get("refresh_status"),  # type: ignore[arg-type]
        cadences=tuple(kwargs.get("cadences", ())),  # type: ignore[arg-type]
    )


def run_aligned_job(
    *,
    control_plane: str,
    cadence: str,
    host_date: str,
    now: datetime,
    algo_env: str,
    refresh_start: str | None = None,
    refresh_deadline: str | None = None,
) -> CloseJobResult:
    """执行一次对齐生产时点的周收或月中收批次。"""
    if cadence not in ALIGNED_CADENCES:
        raise ValueError(f"unsupported aligned cadence: {cadence}")
    if (refresh_start is None) != (refresh_deadline is None):
        raise ValueError("aligned prediction refresh window requires both start and deadline")
    host_date = date.fromisoformat(host_date).isoformat()
    predict_date = aligned_predict_date(cadence, host_date)
    cutoff_at = production_aligned_cutoff_at(_CUTOFF_TASK_TYPE[cadence], predict_date)
    if cutoff_at is None or (
        cadence == "monthly" and date.fromisoformat(predict_date).day != 15
    ):
        return _result("not_applicable", 0, predict_date)
    if now < cutoff_at:
        return _result("before_cutoff", 2, predict_date)

    try:
        control_plane_identity = CONTROL_PLANES[control_plane]
    except KeyError as exc:
        raise ValueError("invalid aligned prediction control plane") from exc
    try:
        require_deployment_target_for_control_plane(control_plane_identity)
    except DeploymentScopeError as exc:
        raise ValueError("deployment target does not match control plane") from exc

    candidates = [cfg for cfg in discover_schemes() if candidate_matches_cadence(cfg, cadence)]
    engine = create_engine_from_env()
    try:
        effective = resolve_database_lifecycle(engine, candidates)
        active = [cfg for cfg in effective if cfg.status == "active"]
        calendar = get_calendar(engine)
        if not calendar.covers(predict_date):
            raise ValueError("trade calendar does not cover predict_date")
        if cadence == "weekly":
            if not is_weekly_signal_date(calendar, predict_date):
                return _result("not_applicable", 0, predict_date)
            feature_date = build_weekly_live_context(calendar, predict_date).feature_date
        else:
            feature_date = build_monthly_live_context(calendar, predict_date).feature_date
    finally:
        engine.dispose()
    if not active:
        return _result("not_applicable", 0, predict_date)

    refresh_required = any(
        getattr(cfg, "runtime_type", None) == "blackbox_v2"
        and getattr(cfg, "input_source", None) == "data_bridge_current"
        for cfg in active
    )
    refresh_status: str | None = None
    if refresh_required:
        window = (
            {}
            if refresh_start is None
            else {"refresh_start": refresh_start, "refresh_deadline": refresh_deadline}
        )
        # 不复用当天早上的 generation：截止时刻必须重新读取一次上游。
        refresh_code, refresh_payload = refresh_data_bridge(
            "publish",
            refresh_date=host_date,
            expected_feature_date=feature_date,
            **window,
        )
        refresh_status = str(refresh_payload.get("status") or "failed")
        if refresh_code != 0:
            return _result(
                "refresh_failed",
                1 if refresh_code == 1 else 2,
                predict_date,
                refresh_required=True,
                refresh_status=refresh_status,
            )
        state = refresh_payload.get("state")
        generation_id = state.get("generation_id") if isinstance(state, dict) else None
        if not generation_satisfies_cutoff(generation_id, cutoff_at):
            return _result(
                "refresh_before_cutoff",
                2,
                predict_date,
                refresh_required=True,
                refresh_status=refresh_status,
            )

    summary = _runner_for_control_plane(control_plane)(
        cadence,
        predict_date=predict_date,
        algo_env=algo_env,
    )
    payload = summary.to_payload()
    exit_code = int(payload["exit_code"])
    return _result(
        "success" if exit_code == 0 else "partial",
        exit_code,
        predict_date,
        refresh_required=refresh_required,
        refresh_status=refresh_status,
        cadences=(payload,),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-plane", choices=sorted(CONTROL_PLANES), required=True)
    parser.add_argument("--cadence", choices=ALIGNED_CADENCES, required=True)
    parser.add_argument("--algo-env", default=os.getenv("BOND_ALGO_CONDA_ENV", "forecast_env"))
    # DataBridge 默认刷新窗口是早上 06:30–07:00，这里必须显式给出截止时刻的窗口。
    parser.add_argument("--refresh-start", type=_refresh_clock, required=True)
    parser.add_argument("--refresh-deadline", type=_refresh_clock, required=True)
    args = parser.parse_args(argv)
    now = datetime.now(ASIA_SHANGHAI)
    host_date = now.date().isoformat()
    try:
        result = run_aligned_job(
            control_plane=args.control_plane,
            cadence=args.cadence,
            host_date=host_date,
            now=now,
            algo_env=args.algo_env,
            refresh_start=args.refresh_start,
            refresh_deadline=args.refresh_deadline,
        )
    except Exception:
        result = _result("configuration_error", 2, aligned_predict_date(args.cadence, host_date))
    payload = {"event": "aligned_period_prediction_run", **result.payload()}
    payload["cadence"] = args.cadence
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
