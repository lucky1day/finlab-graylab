"""Calculation functions from the original runner/runtime.py."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from runner.comparison_signals import COMPARISON_METHODS, apply_comparison_signal

def apply_signal_rule(
    signal: pd.Series,
    signal_rule: dict[str, Any],
    *,
    reference: pd.Series | None = None,
    signal_unit: str | None = None,
    reference_unit: str | None = None,
) -> pd.Series:
    """Convert factor values to directions using only information available at each date."""
    prediction = pd.Series(np.nan, index=signal.index, dtype=float, name="direction")
    if not signal_rule.get("valid", False):
        return prediction
    policy = signal_rule.get("threshold_policy", {})
    if policy.get("method") in COMPARISON_METHODS:
        comparison_rule = dict(policy)
        reference_expression = comparison_rule.pop("reference_expression", None)
        if reference_expression is not None and (policy["method"] == "self_quantile" or not isinstance(reference_expression, dict)):
            raise ValueError("reference_expression requires a reference comparison and an AST object")
        signal_unit = signal_unit if signal_unit is not None else comparison_rule.pop("signal_unit", None)
        reference_unit = reference_unit if reference_unit is not None else comparison_rule.pop("reference_unit", None)
        comparison_rule.pop("signal_unit", None)
        comparison_rule.pop("reference_unit", None)
        if "orientation" in comparison_rule and "orientation" in signal_rule:
            if comparison_rule["orientation"] != signal_rule["orientation"]:
                raise ValueError("conflicting signal orientations")
        comparison_rule["orientation"] = signal_rule.get("orientation", comparison_rule.get("orientation", 1))
        return apply_comparison_signal(
            signal, comparison_rule, reference=reference,
            left_unit=signal_unit, reference_unit=reference_unit,
        )
    numeric = pd.to_numeric(signal, errors="coerce").astype(float)
    valid = numeric.notna() & np.isfinite(numeric)
    numeric = numeric * float(signal_rule.get("orientation", 1.0))
    if policy.get("method") == "historical_quantile":
        window = int(policy["history_window"])
        min_history = int(policy["min_history"])
        past = numeric.rolling(window, min_periods=min_history)
        cut_down = past.quantile(float(policy["down_quantile"])).shift(1)
        cut_up = past.quantile(float(policy["up_quantile"])).shift(1)
        ready = valid & cut_down.notna() & cut_up.notna() & (cut_down < cut_up)
        prediction.loc[ready] = 0.0
        prediction.loc[ready & (numeric < cut_down)] = -1.0
        prediction.loc[ready & (numeric > cut_up)] = 1.0
        return prediction
    cut_down = float(signal_rule.get("cut_down", 0.0))
    cut_up = float(signal_rule.get("cut_up", 0.0))
    if not np.isfinite([cut_down, cut_up]).all() or cut_down > cut_up:
        return prediction
    prediction.loc[valid] = 0.0
    prediction.loc[valid & (numeric < cut_down)] = -1.0
    prediction.loc[valid & (numeric > cut_up)] = 1.0
    return prediction
