from __future__ import annotations

import math
from collections import Counter
from typing import Any

from .metric_contract import holdout_consistency_issues, metric_consistency_issues


IC_MIN = 0.08
DIRECTIONAL_ACCURACY_MIN = 0.52
TRADE_RATE_MIN = 0.50
COVERAGE_MIN = 0.70
DIRECTION_BALANCE_MIN = 0.20
PERIODS = (
    ("train", "2023–2024"),
    ("oos", "2025"),
    ("monitor_2026", "2026"),
)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _direction_balance(metrics: dict[str, Any]) -> float | None:
    balance = _finite_number(metrics.get("direction_balance"))
    if balance is not None:
        return balance

    long_count = _finite_number(metrics.get("long_count"))
    short_count = _finite_number(metrics.get("short_count"))
    if long_count is None or short_count is None:
        distribution = metrics.get("prediction_distribution")
        distribution = distribution if isinstance(distribution, dict) else {}
        long_count = _finite_number(distribution.get("1"))
        short_count = _finite_number(distribution.get("-1"))
    if long_count is None or short_count is None or long_count + short_count <= 0:
        return None
    return 2 * min(long_count, short_count) / (long_count + short_count)


def _monitor_metrics_with_direction_counts(
    monitor_snapshot: dict[str, Any],
) -> dict[str, Any]:
    raw = monitor_snapshot.get("metrics_ytd")
    metrics = dict(raw) if isinstance(raw, dict) else {}
    if _direction_balance(metrics) is not None:
        return metrics

    daily = monitor_snapshot.get("daily")
    if not isinstance(daily, list):
        return metrics
    predictions = [
        prediction
        for item in daily
        if isinstance(item, dict)
        and (prediction := _finite_number(item.get("predicted"))) is not None
    ]
    if not predictions:
        return metrics
    long_count = sum(prediction > 0 for prediction in predictions)
    short_count = sum(prediction < 0 for prediction in predictions)
    flat_count = sum(prediction == 0 for prediction in predictions)
    directional_count = long_count + short_count
    metrics.update({
        "long_count": long_count,
        "short_count": short_count,
        "flat_count": flat_count,
        "direction_balance": (
            2 * min(long_count, short_count) / directional_count
            if directional_count else None
        ),
    })
    return metrics


def _monitor_export_payload(
    monitor_snapshot: dict[str, Any],
    monitor: dict[str, Any],
) -> dict[str, Any]:
    daily_signals = monitor_snapshot.get("daily_signals")
    daily_signals = daily_signals if isinstance(daily_signals, list) else []
    factor_rows = [
        row
        for row in daily_signals
        if isinstance(row, dict)
        and bool(row.get("factor_available"))
        and _finite_number(row.get("factor_value")) is not None
    ]
    signal_rows = [
        row
        for row in daily_signals
        if isinstance(row, dict)
        and bool(row.get("signal_available"))
        and _finite_number(row.get("predicted")) is not None
    ]
    latest_factor = factor_rows[-1] if factor_rows else {}
    latest_signal = signal_rows[-1] if signal_rows else {}
    data_end = str(
        monitor.get("data_as_of")
        or (
            monitor.get("source", {}).get("data_cutoff")
            if isinstance(monitor.get("source"), dict)
            else ""
        )
        or ""
    )
    latest_position = _finite_number(latest_signal.get("predicted"))
    position = int(latest_position) if latest_position is not None else None
    position_labels = {
        1: "做多债券价格/看收益率下行",
        0: "空仓",
        -1: "做空债券价格/看收益率上行",
    }
    factor_date = str(
        latest_factor.get("factor_date") or latest_factor.get("signal_date") or ""
    )
    signal_date = str(
        latest_signal.get("signal_date") or latest_signal.get("factor_date") or ""
    )
    factor_on_data_end = bool(data_end and factor_date == data_end)
    signal_on_data_end = bool(data_end and signal_date == data_end)
    if not factor_on_data_end:
        availability_note = (
            "数据末日因子值不可用；检查公式滚动窗口是否因缺失或零方差返回空值"
        )
    elif not signal_on_data_end:
        availability_note = (
            "数据末日因子值可用，但信号不可用；检查信号窗口的有效样本或标准差"
        )
    else:
        availability_note = "数据末日因子值和交易信号均可用"
    return {
        "data_end_date": data_end,
        "latest_factor_date": factor_date,
        "latest_factor_value": _finite_number(latest_factor.get("factor_value")),
        "factor_on_data_end": factor_on_data_end,
        "latest_signal_date": signal_date,
        "last_valid_target_position": position,
        "signal_on_data_end": signal_on_data_end,
        "signal_asof_target_position": position if signal_on_data_end else None,
        "signal_asof_label": position_labels.get(position, "不可用"),
        "availability_note": availability_note,
        "monitor_as_of": (
            monitor_snapshot.get("as_of")
            or monitor.get("evaluation_as_of")
            or monitor.get("as_of")
        ),
    }


def evaluate_factor(
    factor: dict[str, Any],
    monitor_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one formally admitted factor against the three-period gate."""

    factor_metrics = factor.get("metrics")
    factor_metrics = factor_metrics if isinstance(factor_metrics, dict) else {}
    checks: dict[str, dict[str, Any]] = {}
    missing = False
    passed = True

    for period, label in PERIODS:
        raw = (
            monitor_metrics
            if period == "monitor_2026" and monitor_metrics is not None
            else factor_metrics.get(period)
        )
        raw = raw if isinstance(raw, dict) else {}
        ic = _finite_number(raw.get("ic"))
        accuracy = _finite_number(raw.get("directional_accuracy"))
        trade_rate = _finite_number(raw.get("trade_rate"))
        coverage = _finite_number(raw.get("coverage"))
        direction_balance = _direction_balance(raw)
        available = all(
            value is not None
            for value in (ic, accuracy, trade_rate, coverage, direction_balance)
        )
        consistency_issues = metric_consistency_issues(raw)
        if period == "oos":
            consistency_issues += holdout_consistency_issues(factor)
        period_passed = (
            not consistency_issues
            and available
            and ic >= IC_MIN
            and accuracy >= DIRECTIONAL_ACCURACY_MIN
            and trade_rate > TRADE_RATE_MIN
            and coverage > COVERAGE_MIN
            and direction_balance >= DIRECTION_BALANCE_MIN
        )
        failed_metrics = ["metric_consistency"] if consistency_issues else []
        if ic is not None and ic < IC_MIN:
            failed_metrics.append("ic")
        if accuracy is not None and accuracy < DIRECTIONAL_ACCURACY_MIN:
            failed_metrics.append("directional_accuracy")
        if trade_rate is not None and trade_rate <= TRADE_RATE_MIN:
            failed_metrics.append("trade_rate")
        if coverage is not None and coverage <= COVERAGE_MIN:
            failed_metrics.append("coverage")
        if (
            direction_balance is not None
            and direction_balance < DIRECTION_BALANCE_MIN
        ):
            failed_metrics.append("direction_balance")
        checks[period] = {
            "label": label,
            "ic": ic,
            "directional_accuracy": accuracy,
            "trade_rate": trade_rate,
            "coverage": coverage,
            "direction_balance": direction_balance,
            "n_obs": int(raw.get("n_obs") or 0),
            "available": available,
            "passed": period_passed,
            "failed_metrics": failed_metrics,
        }
        missing = missing or not available
        passed = passed and period_passed

    status = "selected" if passed else "pending" if missing else "rejected"
    return {"status": status, "passed": passed, "periods": checks}


def build_curated_registry(
    registry: dict[str, Any],
    monitor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the compact, automatically refreshed three-period curated library."""

    monitor_supplied = monitor is not None
    monitor = monitor if isinstance(monitor, dict) else {}
    monitor_source = (
        monitor.get("source") if isinstance(monitor.get("source"), dict) else {}
    )
    monitor_by_id = {
        str(item.get("factor_id")): item
        for item in monitor.get("factors", [])
        if isinstance(item, dict) and item.get("factor_id")
    }
    factors = [
        factor
        for factor in registry.get("factors", [])
        if isinstance(factor, dict) and factor.get("library_status") == "active"
    ]
    evaluations = []
    period_pass_counts: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    selected = []

    for factor in factors:
        factor_id = str(factor.get("factor_id") or "")
        monitor_snapshot = monitor_by_id.get(factor_id, {})
        monitor_metrics = _monitor_metrics_with_direction_counts(monitor_snapshot)
        evaluation = evaluate_factor(factor, monitor_metrics)
        evaluations.append(evaluation)
        status_counts[evaluation["status"]] += 1
        for period, check in evaluation["periods"].items():
            if check["passed"]:
                period_pass_counts[period] += 1
        if not evaluation["passed"]:
            continue
        factor_metrics = factor.get("metrics")
        factor_metrics = factor_metrics if isinstance(factor_metrics, dict) else {}
        monitor_daily_signals = monitor_snapshot.get("daily_signals")
        monitor_daily_signals = (
            monitor_daily_signals if isinstance(monitor_daily_signals, list) else []
        )
        monitor_daily = monitor_snapshot.get("daily")
        monitor_daily = monitor_daily if isinstance(monitor_daily, list) else []
        selected.append({
            key: factor.get(key)
            for key in (
                "factor_id",
                "record_id",
                "factor_name",
                "legacy_factor_names",
                "original_factor_name",
                "method",
                "target_tenor",
                "target_horizon",
                "horizon_tag",
                "category",
                "construction",
                "formula",
                "formula_display",
                "economic_explanation",
                "started_at",
                "signal_rule",
                "required_fields",
            )
        } | {
            "curated_evaluation": evaluation,
            "export_metrics": {
                "train": dict(factor_metrics.get("train", {})),
                "oos": dict(factor_metrics.get("oos", {})),
                "monitor_2026": dict(monitor_metrics),
            },
            "monitor_export": _monitor_export_payload(
                monitor_snapshot,
                monitor,
            ),
            "monitor_daily_signals": [
                dict(item)
                for item in monitor_daily_signals
                if isinstance(item, dict)
            ],
            "monitor_bridge_values": [
                {
                    "signal_date": (
                        item.get("factor_date") or item.get("signal_date")
                    ),
                    "factor_value": item.get("signal"),
                }
                for item in monitor_daily
                if isinstance(item, dict)
                and str(item.get("factor_date") or item.get("signal_date") or "")
                < f"{int(monitor.get('year') or 2026):04d}-01-01"
            ],
            "monitor_freshness": {
                "factor_as_of": monitor_snapshot.get("factor_as_of"),
                "signal_as_of": monitor_snapshot.get("signal_as_of"),
                "realization_as_of": (
                    monitor_snapshot.get("realization_as_of")
                    or monitor_snapshot.get("as_of")
                ),
                "status": monitor_snapshot.get("freshness_status") or "unknown",
                "reasons": monitor_snapshot.get("freshness_reasons") or [],
                "factor_lag_trading_days": monitor_snapshot.get(
                    "factor_lag_trading_days"
                ),
                "signal_lag_trading_days": monitor_snapshot.get(
                    "signal_lag_trading_days"
                ),
            },
        })

    selected.sort(
        key=lambda factor: (
            -min(
                float(item["ic"])
                for item in factor["curated_evaluation"]["periods"].values()
            ),
            -min(
                float(item["directional_accuracy"])
                for item in factor["curated_evaluation"]["periods"].values()
            ),
            str(factor.get("factor_id") or ""),
        )
    )
    for rank, factor in enumerate(selected, start=1):
        factor["curated_rank"] = rank

    return {
        "schema_version": "curated-bond-factor-library-1.2",
        "generated_at": registry.get("generated_at"),
        "source_registry_generated_at": registry.get("generated_at"),
        "monitor_as_of": (
            monitor.get("as_of")
            if monitor_supplied
            else registry.get("monitoring", {}).get("as_of")
        ),
        "monitor_data_as_of": (
            monitor.get("data_as_of")
            or monitor_source.get("data_cutoff")
            or (
                registry.get("monitoring", {}).get("data_as_of")
                if not monitor_supplied
                else None
            )
        ),
        "monitor_evaluation_as_of": (
            monitor.get("evaluation_as_of")
            or monitor.get("as_of")
            or (
                registry.get("monitoring", {}).get("as_of")
                if not monitor_supplied
                else None
            )
        ),
        "thresholds": {
            "ic_min": IC_MIN,
            "directional_accuracy_min": DIRECTIONAL_ACCURACY_MIN,
            "trade_rate_min": TRADE_RATE_MIN,
            "coverage_min": COVERAGE_MIN,
            "direction_balance_min": DIRECTION_BALANCE_MIN,
            "comparisons": {
                "ic": "greater_than_or_equal",
                "directional_accuracy": "greater_than_or_equal",
                "trade_rate": "greater_than",
                "coverage": "greater_than",
                "direction_balance": "greater_than_or_equal",
            },
        },
        "periods": {key: label for key, label in PERIODS},
        "summary": {
            "formal_factor_count": len(factors),
            "selected_count": status_counts["selected"],
            "rejected_count": status_counts["rejected"],
            "pending_count": status_counts["pending"],
            "period_pass_counts": {
                period: period_pass_counts[period] for period, _ in PERIODS
            },
        },
        "factors": selected,
    }
