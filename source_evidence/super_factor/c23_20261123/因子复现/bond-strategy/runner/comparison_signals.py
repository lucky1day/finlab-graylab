"""Causal comparisons on an already aligned native decision sequence."""
from __future__ import annotations

from numbers import Integral, Real
from typing import Any

import numpy as np
import pandas as pd


COMPARISON_METHODS = {
    "self_quantile", "reference_value", "reference_quantile", "percentile_pair",
}
PERIODIC_FULL_TRADE = "periodic-full-trade-v1"
_HISTORY_METHODS = COMPARISON_METHODS - {"reference_value"}
_QUANTILE_METHODS = {"self_quantile", "reference_quantile"}


def _history_settings(window: int, min_history: int) -> None:
    if isinstance(window, bool) or not isinstance(window, Integral) or window < 2:
        raise ValueError("history_window must be an integer of at least 2 decision bars")
    if (
        isinstance(min_history, bool)
        or not isinstance(min_history, Integral)
        or not 2 <= min_history <= window
    ):
        raise ValueError("min_history must be an integer in [2, history_window]")


def _quantile_value(q: float) -> None:
    if isinstance(q, bool) or not isinstance(q, Real) or not np.isfinite(q) or not 0 < q < 1:
        raise ValueError("quantiles must be finite numbers in (0, 1)")


def _numeric(values: pd.Series) -> pd.Series:
    if not isinstance(values, pd.Series):
        raise TypeError("comparison inputs must be pandas Series")
    if not values.index.is_unique or not values.index.is_monotonic_increasing:
        raise ValueError("decision index must be unique and increasing")
    return pd.to_numeric(values, errors="coerce").astype(float).replace([np.inf, -np.inf], np.nan)


def historical_quantile(values: pd.Series, window: int, q: float, min_history: int) -> pd.Series:
    """Return a cutoff from preceding decision bars, excluding the current value."""
    _history_settings(window, min_history)
    _quantile_value(q)
    return _numeric(values).shift(1).rolling(window, min_periods=min_history).quantile(q)


def historical_percentile(values: pd.Series, window: int, min_history: int) -> pd.Series:
    """Rank the current value against prior finite values using an empirical midrank."""
    _history_settings(window, min_history)
    numeric = _numeric(values)

    def percentile(sample: np.ndarray) -> float:
        current = sample[-1]
        if not np.isfinite(current):
            return np.nan
        past = sample[:-1]
        past = past[np.isfinite(past)]
        if len(past) < min_history:
            return np.nan
        return float(((past < current).sum() + 0.5 * (past == current).sum()) / len(past))

    # The extra bar is the current value; only sample[:-1] defines its rank.
    return numeric.rolling(window + 1, min_periods=min_history + 1).apply(percentile, raw=True)


def validate_comparison_rule(rule: dict[str, Any]) -> None:
    if not isinstance(rule, dict):
        raise TypeError("comparison rule must be an object")
    method = rule.get("method")
    if not isinstance(method, str) or method not in COMPARISON_METHODS:
        raise ValueError(f"unsupported comparison method: {method}")
    allowed = {"method", "orientation"}
    if method in _HISTORY_METHODS:
        allowed.update({"history_window", "min_history"})
    if method in _QUANTILE_METHODS:
        allowed.update({"down_quantile", "up_quantile"})
    unknown = set(rule) - allowed
    if unknown:
        raise ValueError(f"unknown comparison rule keys: {sorted(unknown)}")
    orientation = rule.get("orientation", 1)
    if isinstance(orientation, bool) or not isinstance(orientation, Real) or orientation not in {-1, 1}:
        raise ValueError("orientation must be +1 or -1")
    if method in _HISTORY_METHODS:
        _history_settings(rule.get("history_window"), rule.get("min_history"))
    if method in _QUANTILE_METHODS:
        lower, upper = rule.get("down_quantile"), rule.get("up_quantile")
        _quantile_value(lower)
        _quantile_value(upper)
        if lower >= upper:
            raise ValueError("down_quantile must be less than up_quantile")


def _require_comparable_units(left_unit: str | None, reference_unit: str | None) -> None:
    def known(unit: str | None) -> str:
        label = unit.strip().casefold() if isinstance(unit, str) else ""
        unknown = {"", "-", "--", "?", "unknown", "none", "null", "nan", "n/a", "na",
                   "undefined", "missing", "pending", "未知", "暂无", "未提供", "不详"}
        if label in unknown or any(token in label for token in ("待核实", "待确认", "未核实", "待释义", "待补", "未知")):
            raise ValueError("raw comparison requires known comparable units")
        return "dimensionless" if label in {"dimensionless", "无量纲", "[0,1]", "[0, 1]"} else label

    if known(left_unit) != known(reference_unit):
        raise ValueError("raw comparison requires identical units; compare historical percentiles for different units")


def apply_comparison_signal(
    left: pd.Series,
    rule: dict[str, Any],
    *,
    reference: pd.Series | None = None,
    left_unit: str | None = None,
    reference_unit: str | None = None,
) -> pd.Series:
    """Return -1/0/+1 with NaN for missing inputs or insufficient prior history.

    Inputs must already represent information available at each decision time.
    Index matching never fills or interpolates observations. Windows count the
    supplied bars, so publication-event series can be ranked before daily expansion.
    """
    validate_comparison_rule(rule)
    numeric = _numeric(left)
    method = rule["method"]
    if method == "self_quantile":
        if reference is not None:
            raise ValueError("self_quantile does not accept an ignored reference")
        comparison = numeric
    else:
        if reference is None:
            raise ValueError(f"{method} requires a reference series")
        comparison = _numeric(reference).reindex(numeric.index)
        if method in {"reference_value", "reference_quantile"}:
            _require_comparable_units(left_unit, reference_unit)

    if method in _QUANTILE_METHODS:
        lower = historical_quantile(comparison, rule["history_window"], rule["down_quantile"], rule["min_history"])
        upper = historical_quantile(comparison, rule["history_window"], rule["up_quantile"], rule["min_history"])
        ready = numeric.notna() & lower.notna() & upper.notna()
        high, low = numeric > upper, numeric < lower
    else:
        if method == "percentile_pair":
            numeric = historical_percentile(numeric, rule["history_window"], rule["min_history"])
            comparison = historical_percentile(comparison, rule["history_window"], rule["min_history"])
        ready = numeric.notna() & comparison.notna()
        high, low = numeric > comparison, numeric < comparison
    result = pd.Series(np.nan, index=left.index, dtype=float, name="direction")
    result.loc[ready] = 0.0
    result.loc[ready & high] = 1.0
    result.loc[ready & low] = -1.0
    return result * float(rule.get("orientation", 1))


def comparison_score(
    left: pd.Series,
    rule: dict[str, Any],
    *,
    reference: pd.Series | None = None,
    left_unit: str | None = None,
    reference_unit: str | None = None,
) -> pd.Series:
    """Return the continuous, direction-aligned quantity behind a comparison."""
    ready = apply_comparison_signal(left, rule, reference=reference,
                                    left_unit=left_unit, reference_unit=reference_unit).notna()
    numeric = _numeric(left)
    comparison = numeric if rule["method"] == "self_quantile" else _numeric(reference).reindex(left.index)
    if rule["method"] in _QUANTILE_METHODS:
        lower = historical_quantile(comparison, rule["history_window"], rule["down_quantile"], rule["min_history"])
        upper = historical_quantile(comparison, rule["history_window"], rule["up_quantile"], rule["min_history"])
        comparison = (lower + upper) / 2
    elif rule["method"] == "percentile_pair":
        numeric = historical_percentile(numeric, rule["history_window"], rule["min_history"])
        comparison = historical_percentile(comparison, rule["history_window"], rule["min_history"])
    return ((numeric - comparison) * rule.get("orientation", 1)).where(ready).rename("decision_score")


def full_trade_positions(
    positions: pd.Series, aligned_margin: pd.Series | None = None, *, direction: int,
) -> pd.Series:
    """Complete binary positions using only the current margin and prior decisions."""
    if direction not in (-1, 1):
        raise ValueError("Frozen position direction must be +1 or -1")
    positions = _numeric(positions)
    if aligned_margin is not None:
        margin = _numeric(aligned_margin).reindex(positions.index)
        neutral = np.sign(margin).mask(margin.eq(0), -direction)
        positions = positions.mask(positions.eq(0), neutral)
    return positions.mask(positions.eq(0)).ffill().fillna(-float(direction))


def expression_unit(specification: dict[str, Any], metadata: dict[str, dict]) -> str | None:
    """Conservatively prove units of common AST operations; unknown stays unknown."""
    op = specification.get("op", "raw")
    if op == "raw":
        unit = metadata.get(str(specification.get("field")), {}).get("unit")
        return "dimensionless" if str(unit).strip().casefold() in {"dimensionless", "无量纲", "[0,1]", "[0, 1]"} else unit
    if op == "constant":
        return "dimensionless"
    if op in {
        "sign", "tanh", "pct", "rank", "historical_percentile", "history_percentile", "zscore", "robust_zscore",
        "autocorr", "range_position", "efficiency_ratio", "variance_ratio", "volatility_ratio",
        "change_asymmetry", "shock_intensity", "signed_run_length", "turning_point_rate",
        "normalized_spread", "tail_imbalance", "rolling_spearman", "gt", "ge", "lt", "le", "logical_and", "logical_or", "logical_not",
    }:
        return "dimensionless"
    left = expression_unit(specification.get("left") or {}, metadata)
    if op in {"identity", "neg", "abs", "positive_part", "negative_part", "lag", "diff",
              "acceleration", "mean", "median", "std", "rolling_sum", "rolling_min",
              "rolling_max", "ema", "decay_linear", "max_drawdown", "regime_gate", "rolling_ols_residual"}:
        return left
    right = expression_unit(specification.get("right") or {}, metadata)
    if op in {"add", "sub", "minimum", "maximum"} and left and left == right:
        return left
    if op == "mul":
        return right if left == "dimensionless" else left if right == "dimensionless" else None
    if op == "div" and right == "dimensionless":
        return left
    if op == "div" and left and left == right:
        try:
            _require_comparable_units(left, right)
        except ValueError:
            return None
        return "dimensionless"
    if op == "if_else":
        third = expression_unit(specification.get("third") or {}, metadata)
        if specification.get("right", {}).get("op") == "constant" and specification["right"].get("value") == 0:
            return third
        if specification.get("third", {}).get("op") == "constant" and specification["third"].get("value") == 0:
            return right
        return right if right and right == third else None
    return None
