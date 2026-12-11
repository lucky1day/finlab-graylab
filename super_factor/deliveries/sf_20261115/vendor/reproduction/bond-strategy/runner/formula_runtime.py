"""Recompute frozen research formulas from prepared, causal input history."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import pprint
from typing import Any

import numpy as np
import pandas as pd

from gp.bond_gp.genome import FactorGenome, evaluate_genome
from llm_quant.signals.model import SignalPolicy
from runner.comparison_signals import (
    COMPARISON_METHODS, _require_comparable_units, apply_comparison_signal, expression_unit,
)
from runner.factor_templates import (
    evaluate_native_expression, model_fields_for_candidate, raw_dependencies_for_candidate,
    validate_conditional_units, validate_quarterly_windows,
)
from runner.runtime import _json_safe, apply_signal_rule
from runner.factor_statistics import IC_STATISTICS_VERSION
from sr.bond_sr.expressions import Expression, evaluate


def frozen_source(payload: dict, item: dict, *, field_metadata: dict | None = None) -> dict:
    """Freeze executable specifications, never historical observation values."""
    individual = item.get("individual", {})
    specification = (item.get("specification") or item.get("expression_specification")
                     or individual.get("expression") or item.get("expression"))
    if not isinstance(specification, dict):
        raise ValueError("Factor has no executable specification")
    method = str(item.get("method", payload.get("method", payload.get("run", {}).get("method", "")))).upper()
    if not method and "rank01_test" in payload:
        method = "LLM_QUANT"
    if not method:
        method = "GP" if "y_transform" in specification else "SR"
    if method in {"QAGP", "LLM_QUANT"}:
        method = "LLM_QUANT"
    frequency = str(item.get("target_frequency", payload.get("target_frequency", "daily"))).lower()
    frequency = {"week": "weekly", "month": "monthly"}.get(frequency, frequency)
    rule = item.get("signal_rule")
    policy = item.get("signal_policy") or individual.get("signal_policy")
    if isinstance(rule, dict) and rule.get("policy_type"):
        policy, rule = rule, None
    metadata = field_metadata or payload.get("field_metadata") or payload.get("metadata", {}).get("comparison_field_metadata", {})
    candidate = FactorGenome(**specification) if "y_transform" in specification else Expression.from_dict(specification)
    required_fields = set(model_fields_for_candidate(candidate))
    reference_policy = policy or item.get("signal_specs") or (rule or {}).get("threshold_policy", {})
    if reference_policy.get("reference_expression") is not None:
        required_fields.update(model_fields_for_candidate(Expression.from_dict(reference_policy["reference_expression"])))
    keys = {"unit", "frequency", "target_frequency", "source_frequency", "native_frequency", "raw_dependencies"}
    source = {
        "schema_version": 1, "method": method, "frequency": frequency,
        "target_tenor": (item.get("target_tenor") or item.get("tenor") or payload.get("tenor")
                         or payload.get("parameters", {}).get("target_tenor")),
        "candidate_id": item.get("candidate_id"), "specification": specification,
        "postprocess": item.get("postprocess", "identity"),
        "direction": item.get("direction", 1),
        "signal_rule": rule, "signal_policy": policy, "signal_specs": item.get("signal_specs"),
        "target_columns": payload.get("project_config", {}).get("targets", {}),
        "max_raw_dependencies": payload.get("parameters", {}).get("data", {}).get("max_raw_dependencies", 5),
        "period_contract": payload.get("period_contract", payload.get("project_config", {}).get("period_contract")),
        "factor_statistics_contract": payload.get("project_config", {}).get("factor_statistics_contract"),
        "periods": payload.get("project_config", {}).get("periods", {}),
        "target_horizon": item.get("target_horizon", payload.get("target_horizon", 5)),
        "field_metadata": {field: {key: value for key, value in info.items() if key in keys}
                           for field, info in metadata.items() if field in required_fields},
    }
    if payload.get("project_config", {}).get("periodic_search_contract") is not None:
        source["periodic_search_contract"] = payload["project_config"]["periodic_search_contract"]
    return _json_safe(source)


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
        if source.get('factor_statistics_contract') == IC_STATISTICS_VERSION:
            from runner.weekly_data import scheduled_observation_grid
            targets, _ = scheduled_observation_grid(dataset)
            dates = pd.DatetimeIndex(targets.index)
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
        if specs["method"] in COMPARISON_METHODS:
            rule = {key: value for key, value in specs.items()
                    if key in {"method", "orientation", "history_window", "min_history", "down_quantile", "up_quantile"}}
            result = apply_comparison_signal(values, rule, reference=reference,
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
    from runner.comparison_signals import comparison_score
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


def validate_source_observations(source: dict, data: Any, observations: dict | list) -> dict:
    """Bind reported labels, scores, clocks and complete rows to source data."""
    from types import SimpleNamespace
    from runner.bond_data import target_realization_dates
    from runner.runtime import unified_split_masks
    dataset = getattr(data, "dataset", data)
    if isinstance(dataset, pd.DataFrame) or not hasattr(dataset, "targets"):
        raise ValueError("Source verification requires the prepared dataset with target labels")
    if source['frequency'] != 'daily' and source.get('factor_statistics_contract') == IC_STATISTICS_VERSION:
        from runner.weekly_data import scheduled_observation_grid
        target_frame, planned_samples = scheduled_observation_grid(dataset)
    else:
        target_frame, planned_samples = dataset.targets, getattr(dataset, 'samples', None)
    targets = target_frame[source["target_tenor"]]
    index = targets.index
    if source["frequency"] == "daily":
        realization = target_realization_dates(index, source["target_horizon"])
        available = realization
        from runner.research_contract import legacy_research_periods
        masks = unified_split_masks(index, SimpleNamespace(
            target_horizon=source["target_horizon"],
            periods=source.get("periods") or legacy_research_periods()))
        expected = {name: int(mask.sum()) for name, mask in masks.items()}
    else:
        from runner.research_contract import (PERIODIC_SEARCH_CONTRACT, periodic_search_periods,
                                              legacy_research_periods, research_windows)
        samples = planned_samples.reindex(index)
        realization = pd.to_datetime(samples["target_date"])
        available = pd.to_datetime(samples["label_available_at"])
        latest = pd.Timestamp(dataset.source_metadata["daily_last_date"])
        marker = source.get("periodic_search_contract")
        if marker is not None and (marker != PERIODIC_SEARCH_CONTRACT
                                   or source.get("periods") != periodic_search_periods()):
            raise ValueError("Frozen periodic search contract is invalid")
        names = ["train", *(["validation"] if marker is not None else []), "oos", "monitor_2026", "test"]
        windows = research_windows({**legacy_research_periods(), **source.get("periods", {})}, latest)
        bounds = {name: windows[name] for name in names}
        train = realization.between(*bounds["train"]) & available.le(pd.Timestamp(bounds["train"][1])) & targets.notna()
        frontier = available.loc[train].max()
        masks = {name: realization.between(start, end) & available.le(min(pd.Timestamp(end), latest))
                 for name, (start, end) in bounds.items()}
        frontiers = {}
        for name in ("validation", "oos", "monitor_2026", "test"):
            if name == "test" and pd.Timestamp(bounds["test"][0]) <= pd.Timestamp(bounds["train"][1]):
                continue
            if name not in masks:
                continue
            if name != "validation" and marker is not None:
                frontier = available.loc[masks['validation'] & targets.notna()].max()
            frontiers[name] = frontier
            masks[name] &= pd.Series(index >= frontier, index=index)
        scheduled = pd.DataFrame(dataset.source_metadata["scheduled_observations"])
        scheduled_dates = pd.to_datetime(scheduled["target_date"])
        scheduled_available = pd.to_datetime(scheduled["label_available_at"])
        scheduled_signals = pd.to_datetime(scheduled["signal_date"])
        expected = {}
        for name, (start, end) in bounds.items():
            mask = scheduled_dates.between(start, end) & scheduled_available.le(min(pd.Timestamp(end), latest))
            if name in frontiers:
                mask &= scheduled_signals.ge(frontiers[name])
            expected[name] = int(mask.sum())
    groups = observations if isinstance(observations, dict) else {
        name: [row for row in observations if row.get("split") == name] for name in masks}
    aligned = decision_score(source, dataset)
    positions = signal(source, dataset)
    rows_verified = 0
    for name, mask in masks.items():
        rows = groups.get(name, groups.get("full_test", []) if name == "test" else [])
        actual_dates = pd.DatetimeIndex([pd.Timestamp(row["signal_date"]) for row in rows])
        required = np.array(mask, dtype=bool, copy=True)
        if source.get("factor_statistics_contract") != IC_STATISTICS_VERSION:
            required &= targets.notna().to_numpy()
        required_dates = index[required]
        if actual_dates.has_duplicates or set(actual_dates) != set(required_dates):
            raise ValueError(f"{name}: planned_observation_dates_mismatch")
        frame = pd.DataFrame(rows, index=actual_dates)
        if not len(frame):
            continue
        reported_date = next((frame[key] for key in ("target_date", "realization_date", "date") if key in frame), None)
        if reported_date is None or not pd.to_datetime(reported_date).eq(realization.reindex(actual_dates)).all():
            raise ValueError(f"{name}: source_realization_mismatch")
        if "label_available_at" in frame:
            if not pd.to_datetime(frame["label_available_at"]).eq(available.reindex(actual_dates)).all():
                raise ValueError(f"{name}: source_label_availability_mismatch")
        elif source["frequency"] != "daily":
            raise ValueError("source_label_availability_missing")
        for label, key, actual in (("target", "y" if "y" in frame else "target", targets),
                                  ("aligned_score", "aligned_score", aligned),
                                  ("position", "predicted" if source["frequency"] == "daily" else "signal", positions)):
            if key not in frame:
                raise ValueError(f"{name}: source_{label}_missing")
            reported = pd.to_numeric(frame[key], errors="raise").to_numpy(dtype=float)
            if not np.isclose(reported, actual.reindex(actual_dates).to_numpy(dtype=float),
                              rtol=1e-10, atol=1e-12, equal_nan=True).all():
                raise ValueError(f"{name}: source_{label}_mismatch")
        rows_verified += len(frame)
    return {"source_verified": True, "target_rows": rows_verified,
            "aligned_score_rows": rows_verified, "expected_n_obs": expected}


def write_formula_module(path: str | Path, source: dict) -> Path:
    path = Path(path)
    frozen = pprint.pformat(_json_safe(source), sort_dicts=True, width=100)
    text = ('"""Frozen research formula. Supply prepared causal features with full warmup history."""\n'
            'from pathlib import Path\nimport sys\n\n'
            'for parent in Path(__file__).resolve().parents:\n'
            '    engine = parent / "bond-strategy"\n'
            '    if (engine / "runner" / "formula_runtime.py").is_file():\n'
            '        sys.path.insert(0, str(engine))\n        break\n\n'
            'from runner.formula_runtime import calculate as _calculate, signal as _signal\n\n'
            f'SOURCE = {frozen}\n\n'
            'def calculate(data):\n    return _calculate(SOURCE, data)\n\n'
            'def signal(data):\n    return _signal(SOURCE, data)\n')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def observation_series(observations: dict | list, *, frequency="daily") -> tuple[pd.Series, pd.Series]:
    rows = ([row for group in observations.values() for row in group]
            if isinstance(observations, dict) else observations)
    records = []
    for row in rows:
        if not row.get("signal_date"):
            continue
        value = row.get("raw_signal", row.get("raw_factor", row.get("factor") if frequency != "daily" else row.get("signal")))
        direction = row.get("predicted", row.get("signal"))
        records.append((pd.Timestamp(row["signal_date"]), value, direction))
    frame = pd.DataFrame(records, columns=["signal_date", "value", "direction"]).set_index("signal_date").sort_index()
    for _, group in frame.groupby(level=0):
        if len(group) > 1 and any(group[column].nunique(dropna=False) > 1 for column in ("value", "direction")):
            raise ValueError("Overlapping observation splits disagree on a signal date")
    frame = frame.loc[~frame.index.duplicated()].astype(float)
    return frame.value, frame.direction


def validate_formula_module(path: str | Path, data: Any, expected_values: pd.Series | None = None,
                            expected_signals: pd.Series | None = None, *, observations: dict | list | None = None) -> dict:
    """Import the written file and compare actual calculate/signal outputs row by row."""
    path = Path(path)
    module_spec = importlib.util.spec_from_file_location("reviewed_formula_" + hashlib.sha256(str(path).encode()).hexdigest(), path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    if observations is not None:
        expected_values, expected_signals = observation_series(observations, frequency=module.SOURCE["frequency"])
    if expected_values is None or expected_signals is None or not len(expected_values) or not len(expected_signals):
        raise ValueError("Executable formula verification requires nonempty observations")
    for actual, expected in ((module.calculate(data), expected_values), (module.signal(data), expected_signals)):
        pd.testing.assert_series_equal(actual.reindex(expected.index), expected.astype(float),
                                       check_names=False, check_index_type=False, check_freq=False,
                                       rtol=1e-10, atol=1e-12)
    evidence = (validate_source_observations(module.SOURCE, data, observations)
                if observations is not None and module.SOURCE.get("period_contract") == "unified-predictive-v8" else {})
    return {"passed": True, "value_rows": len(expected_values), "signal_rows": len(expected_signals), **evidence,
            "python_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "path": str(path.resolve())}
