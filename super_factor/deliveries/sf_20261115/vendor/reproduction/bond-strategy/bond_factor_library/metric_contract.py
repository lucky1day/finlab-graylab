"""Check persisted metric arithmetic without inventing missing observations."""

from __future__ import annotations

import math
from typing import Any

# Kept here as well as in the research runner so the portable library does not
# need the mining packages merely to validate a published record.
HOLDOUT_SPLIT_CONTRACT = "realization_with_train_availability_v2"


def holdout_consistency_issues(factor: dict[str, Any]) -> list[str]:
    """Legacy T+5 OOS metrics need boundary reassessment before selection."""
    if int(factor.get("target_horizon") or 1) != 5:
        return []
    metrics = factor.get("metrics", {}).get("oos", {})
    return ([] if metrics.get("split_contract") == HOLDOUT_SPLIT_CONTRACT
            else ["holdout_training_labels_not_verified"])


def reassess_oos_from_observations(
    factor: dict[str, Any], target: Any, periods: dict[str, str],
) -> None:
    reassess_period_from_observations(factor, target, periods, "oos")


def reassess_period_from_observations(
    factor: dict[str, Any], target: Any, periods: dict[str, str], period: str,
) -> None:
    """Reevaluate a frozen policy from full saved observations, without mining.

    Target values are indexed by signal date; saved observation dates are label
    realization dates. Missing factor/policy observations remain missing, so
    their absence reduces coverage rather than shrinking the denominator.
    """
    import numpy as np
    import pandas as pd
    from runner.bond_data import date_mask, target_realization_dates
    from .monitoring import _metrics

    horizon = int(factor.get("target_horizon") or 1)
    if period not in {"train", "oos"}:
        raise ValueError("Reassessment supports only train and OOS periods")
    rows = factor.get("observations", {}).get(period, [])
    if not rows or any(not {"date", "signal", "predicted"}.issubset(row) for row in rows):
        raise ValueError("OOS reassessment requires full saved signals and predictions")
    index = pd.DatetimeIndex(target.index)
    realization = target_realization_dates(index, horizon)
    train = date_mask(index, periods["train_start"], periods["train_end"], horizon)
    available = realization.loc[train].max()
    if pd.isna(available):
        raise ValueError("OOS reassessment has no training realization cutoff")
    before = date_mask(index, periods[f"{period}_start"], periods[f"{period}_end"], horizon)
    eligible = date_mask(
        index, periods[f"{period}_start"], periods[f"{period}_end"], horizon,
        fit_mask=train if period == "oos" else None,
    ) & target.notna()
    records = pd.DataFrame({"target": target.loc[eligible].to_numpy()},
                           index=pd.DatetimeIndex(realization.loc[eligible]))
    saved = pd.DataFrame(rows)
    saved.index = pd.to_datetime(saved["date"], errors="raise")
    if saved.index.has_duplicates:
        raise ValueError("OOS reassessment contains duplicate realization dates")
    records["signal"] = pd.to_numeric(saved.signal, errors="coerce").reindex(records.index)
    records["predicted"] = pd.to_numeric(saved.predicted, errors="coerce").reindex(records.index)
    records = records.replace([np.inf, -np.inf], np.nan)
    records["actual"] = np.sign(records.target)
    metrics = _metrics(records)
    metrics["reassessment_source"] = "saved_frozen_signals_and_predictions"
    if period == "oos":
        metrics.update({
            "split_contract": HOLDOUT_SPLIT_CONTRACT,
            "train_labels_available": available.date().isoformat(),
            "boundary_excluded_dates": int((before & (index < available)).sum()),
        })
        factor["oos_reassessed"] = True
    factor.setdefault("metrics", {})[period] = metrics
    kept_dates = set(records.index)
    factor["observations"][period] = [
        row for row in rows if pd.Timestamp(row["date"]) in kept_dates
    ]

def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def metric_consistency_issues(metrics: dict[str, Any]) -> list[str]:
    """Validate evidence that is present; missing legacy counts are not inferred."""
    issues = []
    n = _number(metrics.get("n_obs"))
    actions = _number(metrics.get("directional_n_obs"))
    rate = _number(metrics.get("trade_rate"))
    if n is not None and actions is not None:
        if n < 0 or actions < 0 or actions > n:
            issues.append("invalid_observation_counts")
        elif n > 0 and rate is not None and not math.isclose(rate, actions / n, abs_tol=1e-8):
            issues.append("trade_rate_sample_mismatch")
    counts = [_number(metrics.get(key)) for key in ("long_count", "short_count", "flat_count")]
    if all(value is not None for value in counts):
        long, short, flat = counts
        if n is not None and long + short + flat != n:
            issues.append("signal_count_sample_mismatch")
        if actions is not None and long + short != actions:
            issues.append("directional_count_mismatch")
    total = _number(metrics.get("total_dates"))
    coverage = _number(metrics.get("coverage"))
    if total is not None and total > 0 and n is not None and coverage is not None:
        if not math.isclose(coverage, n / total, abs_tol=1e-8):
            issues.append("coverage_sample_mismatch")
    return issues


def repair_direction_counts(metrics: dict[str, Any]) -> dict[str, Any]:
    """Recover auxiliary counts only from the original evaluation confusion matrix."""
    result = dict(metrics)
    problems = metric_consistency_issues(metrics)
    if not {"signal_count_sample_mismatch", "directional_count_mismatch"}.intersection(problems):
        return result
    matrix = metrics.get("confusion_matrix") or {}
    labels, rows = matrix.get("labels"), matrix.get("values")
    counts = None
    if labels == [-1, 0, 1] and isinstance(rows, list) and len(rows) == 3:
        if all(isinstance(row, list) and len(row) == 3 and all(
            _number(value) is not None and value >= 0 for value in row
        ) for row in rows):
            short, flat, long = [sum(row[column] for row in rows) for column in range(3)]
            if short + flat + long == metrics.get("n_obs") and short + long == metrics.get("directional_n_obs"):
                counts = {"long_count": long, "short_count": short, "flat_count": flat}
    if counts is not None:
        result.update(counts)
        total = counts["long_count"] + counts["short_count"]
        result["direction_balance"] = 2 * min(counts["long_count"], counts["short_count"]) / total if total else None
        result["direction_count_source"] = "evaluation_confusion_matrix"
    else:
        # History-only counts cannot repair or contradict the original sample.
        for key in ("long_count", "short_count", "flat_count", "direction_balance"):
            result.pop(key, None)
        result["direction_count_status"] = "requires_reevaluation"
    return result


def audit_registry_metrics(registry: dict[str, Any]) -> dict[str, Any]:
    """Annotate publication copies; preserve original metrics for reevaluation."""
    affected = []
    auxiliary_periods = 0
    recovered_periods = 0
    for factor in registry.get("factors", []):
        factor["metrics"] = {
            period: repair_direction_counts(metrics) if isinstance(metrics, dict) else metrics
            for period, metrics in factor.get("metrics", {}).items()
        }
        auxiliary_periods += sum(
            metric.get("direction_count_status") == "requires_reevaluation"
            for metric in factor["metrics"].values() if isinstance(metric, dict)
        )
        recovered_periods += sum(
            metric.get("direction_count_source") == "evaluation_confusion_matrix"
            for metric in factor["metrics"].values() if isinstance(metric, dict)
        )
        issues = {
            period: problems
            for period, metrics in factor.get("metrics", {}).items()
            if isinstance(metrics, dict) and (problems := metric_consistency_issues(metrics))
        }
        if problems := holdout_consistency_issues(factor):
            issues.setdefault("oos", []).extend(problems)
        factor["metric_integrity"] = {
            "status": "requires_reevaluation" if issues else "consistent",
            "issues": issues,
        }
        if issues:
            affected.append({"factor_id": factor.get("factor_id"), "issues": issues})
    registry["metric_integrity"] = {
        "status": "requires_reevaluation" if affected else "consistent",
        "affected_factor_count": len(affected),
        "auxiliary_periods_requiring_reevaluation": auxiliary_periods,
        "auxiliary_periods_recovered_from_confusion_matrix": recovered_periods,
        "factors": affected,
        "policy": "Inconsistent metrics are excluded from admission and curated selection; reevaluate frozen policies on a common sample before reinstatement.",
    }
    return registry


def display_registry_metrics(registry: dict[str, Any]) -> dict[str, Any]:
    """Hide unverified period metrics in a shallow publication-only copy."""
    factors = []
    for original in registry.get("factors", []):
        factor = dict(original)
        issues = factor.get("metric_integrity", {}).get("issues", {})
        if issues:
            factor["metrics"] = dict(original.get("metrics", {}))
            for period in issues:
                factor["metrics"][period] = {
                    key: None for key in original["metrics"][period]
                }
            if isinstance(original.get("monthly_metrics"), dict):
                factor["monthly_metrics"] = {
                    period: [] if period in issues else rows
                    for period, rows in original["monthly_metrics"].items()
                }
            if isinstance(original.get("tenor_comparison"), dict):
                factor["tenor_comparison"] = {
                    key: [] if key in issues else value
                    for key, value in original["tenor_comparison"].items()
                }
            factor["quality_status"] = "metric_review"
            factor["quality_label"] = "指标待重评"
            factor["library_status"] = "requires_reevaluation"
        factors.append(factor)
    return {**registry, "factors": factors}
