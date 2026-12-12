"""Recompute frozen research formulas from prepared, causal input history."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from gp.bond_gp.genome import FactorGenome, evaluate_genome
from llm_quant.signals.model import SignalPolicy
from runner.comparison_signals import (
    COMPARISON_METHODS, PERIODIC_FULL_TRADE, _require_comparable_units, apply_comparison_signal,
    comparison_score, expression_unit, full_trade_positions,
)
from runner.factor_templates import (
    evaluate_native_expression, model_fields_for_candidate, raw_dependencies_for_candidate,
    validate_conditional_units, validate_quarterly_windows,
)
from runner.runtime import apply_signal_rule
from runner.factor_statistics import IC_STATISTICS_VERSION
from sr.bond_sr.expressions import Expression, evaluate


def _uses_periodic_full_trade(source: dict) -> bool:
    return (source["frequency"] in {"weekly", "monthly"}
            and (source.get("signal_specs") or {}).get("participation") == PERIODIC_FULL_TRADE)


def _planned_periodic_grid(source: dict) -> bool:
    return source["frequency"] != "daily" and (
        source.get("factor_statistics_contract") == IC_STATISTICS_VERSION
        or _uses_periodic_full_trade(source)
    )


def _context(source: dict, data: Any):
    dataset = getattr(data, "dataset", data)
    features = dataset if isinstance(dataset, pd.DataFrame) else dataset.features
    if (not isinstance(features.index, pd.DatetimeIndex) or not features.index.is_unique
            or not features.index.is_monotonic_increasing):
        raise ValueError("Prepared features require a unique, increasing DatetimeIndex")
    actual_metadata = (features.attrs.get("feature_metadata", {}) if isinstance(dataset, pd.DataFrame)
                       else getattr(dataset, "feature_metadata", {})) or {}
    frozen = source.get("field_metadata", {})
    metadata = {field: dict(info) for field, info in frozen.items()}
    for field, info in actual_metadata.items():
        old_unit, new_unit = frozen.get(field, {}).get("unit"), info.get("unit")
        if old_unit is not None and new_unit is not None and old_unit != new_unit:
            _require_comparable_units(old_unit, new_unit)
        metadata[field] = {**metadata.get(field, {}), **info}
    frequency = source["frequency"]
    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("Unsupported formula frequency")
    if frequency != "daily" and isinstance(dataset, pd.DataFrame):
        raise ValueError("Periodic formulas require a dataset with native frames and decision dates")
    frames, native = {}, False
    if frequency != "daily" and not isinstance(dataset, pd.DataFrame):
        from runner.weekly_mining import _native_frequency_frames
        frames, native_metadata, native = _native_frequency_frames(dataset, frequency)
        metadata.update(native_metadata)
        if _planned_periodic_grid(source):
            from runner.weekly_data import scheduled_observation_grid
            targets, _ = scheduled_observation_grid(dataset)
            dates = pd.DatetimeIndex(targets.index)
            if _uses_periodic_full_trade(source):
                cutoff = pd.Timestamp(dataset.source_metadata.get("published_as_of")
                                      or dataset.source_metadata.get("daily_last_date") or features.index.max())
                dates = dates[dates <= cutoff]
        else:
            dates = pd.DatetimeIndex(dataset.targets.index)
    else:
        dates = features.index
    target_columns = getattr(dataset, "target_codes", None) or source.get("target_columns")
    return dataset, features, metadata, frames, native, dates, target_columns


def _candidate(source: dict):
    spec = source["specification"]
    return FactorGenome(**spec) if "y_transform" in spec else Expression.from_dict(spec)


def _policy_and_reference(source: dict):
    policy = (source.get("signal_policy") or source.get("signal_specs")
              or (source.get("signal_rule") or {}).get("threshold_policy", {}))
    reference = policy.get("reference_expression")
    return policy, Expression.from_dict(reference) if reference is not None else None


def _validated(source: dict, data: Any):
    context = _context(source, data)
    _, features, metadata, _, _, _, target_columns = context
    candidate = _candidate(source)
    policy, reference = _policy_and_reference(source)
    dependencies = set()
    for expression in (candidate, reference):
        if expression is None:
            continue
        if isinstance(expression, Expression):
            expression.validate(set(features))
        validate_conditional_units(expression, metadata)
        dependencies.update(raw_dependencies_for_candidate(expression, target_columns=target_columns, metadata=metadata))
    if len(dependencies) > min(5, int(source.get("max_raw_dependencies", 5))):
        raise ValueError("Formula and reference exceed the combined raw dependency limit")
    validate_quarterly_windows(candidate, metadata, signal_policy=policy, reference=reference)
    return context, candidate, reference


def _values(candidate, context, *, daily=False):
    _, features, metadata, frames, native, dates, _ = context
    index = features.index if daily else dates
    if native:
        result = evaluate_native_expression(candidate, frames, evaluation_index=index, metadata=metadata)
    else:
        result = (evaluate_genome(candidate, features) if isinstance(candidate, FactorGenome)
                  else evaluate(candidate, features))
        if not result.index.equals(index):
            result = result.sort_index().reindex(index, method="ffill")
    return result.astype(float).replace([np.inf, -np.inf], np.nan)


def _postprocess(values, source):
    postprocess = source.get("postprocess", "identity")
    if postprocess == "neg":
        return -values
    if postprocess not in {"identity", "raw"}:
        raise ValueError(f"Unsupported formula postprocess: {postprocess}")
    return values


def calculate(source: dict, data: Any) -> pd.Series:
    """Return raw factor values at decision dates, preserving unavailable warmup."""
    context, candidate, _ = _validated(source, data)
    return _postprocess(_values(candidate, context), source).rename("factor_value")


def signal(source: dict, data: Any) -> pd.Series:
    """Use frozen direction and policy; retain all supplied history before sampling."""
    context, candidate, reference_expression = _validated(source, data)
    dataset, features, metadata, _, _, dates, _ = context
    values = _postprocess(_values(candidate, context), source)
    reference = _values(reference_expression, context) if reference_expression is not None else None
    from runner.comparison_context import _expression_spec
    signal_unit = expression_unit(_expression_spec(candidate), metadata)
    reference_unit = expression_unit(reference_expression.to_dict(), metadata) if reference_expression is not None else None
    if reference_expression is not None and reference_expression.op == "constant" and reference_expression.value == 0:
        reference_unit = signal_unit
    if source.get("signal_policy"):
        policy = SignalPolicy.from_dict(source["signal_policy"])
        result = policy.generate(values, reference=reference, score_unit=signal_unit, reference_unit=reference_unit)
    elif source.get("signal_specs"):
        specs = source["signal_specs"]
        full_trade = _uses_periodic_full_trade(source)
        margin = None
        if specs["method"] in COMPARISON_METHODS:
            rule = {key: value for key, value in specs.items()
                    if key in {"method", "orientation", "history_window", "min_history", "down_quantile", "up_quantile"}}
            result = apply_comparison_signal(values, rule, reference=reference,
                                             left_unit=signal_unit, reference_unit=reference_unit)
            if full_trade:
                margin = comparison_score(values, rule, reference=reference,
                                          left_unit=signal_unit, reference_unit=reference_unit)
        elif specs["method"] == "past_k_trading_day_mean":
            from runner.weekly_mining import _past_k_mean_signal
            trading_dates = getattr(dataset, "trading_dates", None)
            if trading_dates is None:
                trading_dates = features.index
            daily_values = _postprocess(_values(candidate, context, daily=True), source)
            result = _past_k_mean_signal(daily_values, dates, trading_dates,
                                        specs["k_days"], source["direction"], current_values=values)
        else:
            raise ValueError("Unsupported periodic signal method")
        if full_trade:
            result = full_trade_positions(result, margin, direction=source["direction"])
    elif source.get("signal_rule"):
        result = apply_signal_rule(values, source["signal_rule"], reference=reference,
                                   signal_unit=signal_unit, reference_unit=reference_unit)
    else:
        raise ValueError("Formula has no frozen signal policy")
    return result.rename("direction_signal")


def decision_score(source: dict, data: Any) -> pd.Series:
    """Reproduce the continuous, train-oriented score used by IC."""
    context, candidate, reference_expression = _validated(source, data)
    dataset, features, metadata, _, _, dates, _ = context
    values = _postprocess(_values(candidate, context), source)
    reference = _values(reference_expression, context) if reference_expression is not None else None
    from runner.comparison_context import _expression_spec
    unit = expression_unit(_expression_spec(candidate), metadata)
    reference_unit = expression_unit(reference_expression.to_dict(), metadata) if reference_expression is not None else None
    if reference_expression is not None and reference_expression.op == "constant" and reference_expression.value == 0:
        reference_unit = unit
    policy, _ = _policy_and_reference(source)
    if source.get("signal_policy"):
        score = SignalPolicy.from_dict(policy).decision_score(values, reference=reference,
                                 score_unit=unit, reference_unit=reference_unit)
    elif policy.get("method") in COMPARISON_METHODS:
        rule = {key: value for key, value in policy.items()
                if key in {"method", "orientation", "history_window", "min_history", "down_quantile", "up_quantile"}}
        if source.get("signal_rule"):
            rule["orientation"] = source["signal_rule"].get("orientation", rule.get("orientation", 1))
        score = comparison_score(values, rule, reference=reference, left_unit=unit, reference_unit=reference_unit)
    elif policy.get("method") == "past_k_trading_day_mean":
        from runner.weekly_mining import _past_k_mean_values
        trading = getattr(dataset, "trading_dates", None)
        if trading is None:
            trading = features.index
        raw, _ = _past_k_mean_values(_postprocess(_values(candidate, context, daily=True), source),
                                    dates, trading, policy["k_days"], current_values=values)
        score = source["direction"] * raw
    else:
        score = values * (source.get("signal_rule") or {}).get("orientation", 1)
    return score.where(signal(source, data).notna()).rename("aligned_score")
