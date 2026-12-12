from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd


OperatorFunction = Callable[..., pd.Series]


@dataclass(frozen=True)
class OperatorSpec:
    name: str
    category: str
    family: str
    arity: int
    uses_window: bool
    root_only: bool
    function: OperatorFunction


OPERATOR_REGISTRY: dict[str, OperatorSpec] = {}
OPERATOR_FAMILIES = {
    "mapping",
    "time_series",
    "regression",
    "arithmetic",
    "logic",
}


def register_operator(
    name: str,
    category: str,
    arity: int,
    uses_window: bool = False,
    *,
    family: str | None = None,
    root_only: bool = False,
):
    if category not in {"unary", "lagged", "rolling", "binary", "ternary"}:
        raise ValueError(f"Unsupported operator category: {category}")
    if arity not in {1, 2, 3}:
        raise ValueError("Operator arity must be 1, 2 or 3")
    resolved_family = family or (
        "time_series"
        if category in {"lagged", "rolling"}
        else "mapping"
        if category == "unary"
        else "arithmetic"
    )
    if resolved_family not in OPERATOR_FAMILIES:
        raise ValueError(f"Unsupported operator family: {resolved_family}")

    def decorator(function: OperatorFunction) -> OperatorFunction:
        if name in OPERATOR_REGISTRY:
            raise ValueError(f"Duplicate operator registration: {name}")
        OPERATOR_REGISTRY[name] = OperatorSpec(
            name,
            category,
            resolved_family,
            arity,
            uses_window,
            root_only,
            function,
        )
        return function

    return decorator


def _required_window(window: int | None) -> int:
    if window is None or int(window) < 1:
        raise ValueError("This operator requires a positive window")
    return int(window)


def _linear_slope(values: np.ndarray) -> float:
    y = np.asarray(values, dtype=float)
    valid = np.isfinite(y)
    if valid.sum() < 2:
        return np.nan
    x = np.arange(len(y), dtype=float)[valid]
    y = y[valid]
    centered_x = x - x.mean()
    denominator = float(np.dot(centered_x, centered_x))
    if denominator <= 1e-12:
        return np.nan
    return float(np.dot(centered_x, y - y.mean()) / denominator)


def _skewness(values: np.ndarray) -> float:
    sample = np.asarray(values, dtype=float)
    sample = sample[np.isfinite(sample)]
    if len(sample) < 3:
        return np.nan
    centered = sample - sample.mean()
    variance = float(np.mean(centered**2))
    if variance <= 1e-24:
        return np.nan
    biased = float(np.mean(centered**3) / variance**1.5)
    size = len(sample)
    return float(np.sqrt(size * (size - 1)) / (size - 2) * biased)


def _excess_kurtosis(values: np.ndarray) -> float:
    sample = np.asarray(values, dtype=float)
    sample = sample[np.isfinite(sample)]
    if len(sample) < 4:
        return np.nan
    centered = sample - sample.mean()
    variance = float(np.mean(centered**2))
    if variance <= 1e-24:
        return np.nan
    biased_excess = float(np.mean(centered**4) / variance**2 - 3.0)
    size = len(sample)
    return float(
        (size - 1)
        / ((size - 2) * (size - 3))
        * ((size + 1) * biased_excess + 6.0)
    )


def _linear_decay(values: np.ndarray) -> float:
    sample = np.asarray(values, dtype=float)
    weights = np.arange(1.0, len(sample) + 1.0)
    valid = np.isfinite(sample)
    if not valid.any():
        return np.nan
    return float(np.dot(sample[valid], weights[valid]) / weights[valid].sum())


def _binary_sign_entropy(values: np.ndarray) -> float:
    changes = np.asarray(values, dtype=float)
    changes = changes[np.isfinite(changes) & (changes != 0.0)]
    if len(changes) < 2:
        return np.nan
    positive = float(np.mean(changes > 0.0))
    if positive in {0.0, 1.0}:
        return 0.0
    return float(
        -(positive * np.log2(positive) + (1.0 - positive) * np.log2(1.0 - positive))
    )


def _largest_signed_shock(values: np.ndarray) -> float:
    changes = np.asarray(values, dtype=float)
    valid = changes[np.isfinite(changes)]
    if not len(valid):
        return np.nan
    return float(valid[np.argmax(np.abs(valid))])


def _latest_extreme_age(values: np.ndarray, *, find_max: bool) -> float:
    sample = np.asarray(values, dtype=float)
    valid = np.isfinite(sample)
    if not valid.any():
        return np.nan
    valid_positions = np.flatnonzero(valid)
    valid_values = sample[valid]
    extreme = np.nanmax(valid_values) if find_max else np.nanmin(valid_values)
    latest_position = valid_positions[valid_values == extreme][-1]
    return float(len(sample) - 1 - latest_position)


@register_operator("neg", "unary", 1)
def _neg(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return -left


@register_operator("identity", "unary", 1)
def _identity(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left


@register_operator("abs", "unary", 1)
def _abs(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.abs()


@register_operator("signed_log", "unary", 1)
def _signed_log(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return np.sign(left) * np.log1p(left.abs())


@register_operator("signed_sqrt", "unary", 1)
def _signed_sqrt(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return np.sign(left) * np.sqrt(left.abs())


@register_operator("signed_square", "unary", 1)
def _signed_square(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    return np.sign(left) * left.abs().pow(2)


@register_operator("tanh", "unary", 1)
def _tanh(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return pd.Series(np.tanh(left), index=left.index, name=left.name)


@register_operator("sign", "unary", 1)
def _sign(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return np.sign(left)


@register_operator("positive_part", "unary", 1)
def _positive_part(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    return left.clip(lower=0.0)


@register_operator("negative_part", "unary", 1)
def _negative_part(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    return left.clip(upper=0.0)


@register_operator("lag", "lagged", 1, uses_window=True)
def _lag(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.shift(_required_window(window))


@register_operator("diff", "lagged", 1, uses_window=True)
def _diff(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.diff(_required_window(window))


@register_operator("pct", "lagged", 1, uses_window=True)
def _pct(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.pct_change(_required_window(window), fill_method=None)


@register_operator("acceleration", "lagged", 1, uses_window=True)
def _acceleration(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.diff(value).diff(value)


def _min_periods(window: int) -> int:
    return min(window, max(3, window // 2))


@register_operator("mean", "rolling", 1, uses_window=True)
def _mean(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).mean()


@register_operator("median", "rolling", 1, uses_window=True)
def _median(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).median()


@register_operator("std", "rolling", 1, uses_window=True)
def _std(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).std(ddof=0)


@register_operator("rolling_var", "rolling", 1, uses_window=True)
def _rolling_var(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).var(ddof=0)


@register_operator("rolling_sum", "rolling", 1, uses_window=True)
def _rolling_sum(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).sum()


@register_operator("linear_decay", "rolling", 1, uses_window=True)
def _linear_decay_average(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        _linear_decay,
        raw=True,
    )


@register_operator("days_since_max", "rolling", 1, uses_window=True)
def _days_since_max(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        lambda sample: _latest_extreme_age(sample, find_max=True),
        raw=True,
    )


@register_operator("days_since_min", "rolling", 1, uses_window=True)
def _days_since_min(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        lambda sample: _latest_extreme_age(sample, find_max=False),
        raw=True,
    )


@register_operator("rolling_mad", "rolling", 1, uses_window=True)
def _rolling_mad(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        lambda sample: np.nanmedian(
            np.abs(sample - np.nanmedian(sample))
        ),
        raw=True,
    )


@register_operator("rolling_iqr", "rolling", 1, uses_window=True)
def _rolling_iqr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    return rolling.quantile(0.75) - rolling.quantile(0.25)


@register_operator("tail_imbalance", "rolling", 1, uses_window=True)
def _tail_imbalance(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Quantile tail asymmetry: (Q90 + Q10 - 2 * Q50) / (Q90 - Q10)."""
    value = max(3, _required_window(window))
    rolling = left.rolling(value, min_periods=_min_periods(value))
    lower, middle, upper = rolling.quantile(0.1), rolling.quantile(0.5), rolling.quantile(0.9)
    width = upper - lower
    return ((upper + lower - 2.0 * middle) / width.where(width > 1e-12)).mask(width <= 1e-12, 0.0)


@register_operator("max_drawdown", "rolling", 1, uses_window=True)
def _max_drawdown(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Largest preceding-peak to later-trough fall, in input units, within a window."""
    value = max(3, _required_window(window))

    def drawdown(sample: np.ndarray) -> float:
        valid = sample[np.isfinite(sample)]
        return float(np.max(np.maximum.accumulate(valid) - valid)) if len(valid) else np.nan

    return left.rolling(value, min_periods=_min_periods(value)).apply(drawdown, raw=True)


@register_operator("rolling_skew", "rolling", 1, uses_window=True)
def _rolling_skew(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    return left.rolling(
        value,
        min_periods=max(3, _min_periods(value)),
    ).apply(_skewness, raw=True)


@register_operator("rolling_kurt", "rolling", 1, uses_window=True)
def _rolling_kurt(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(4, _required_window(window))
    return left.rolling(
        value,
        min_periods=max(4, _min_periods(value)),
    ).apply(_excess_kurtosis, raw=True)


@register_operator("volatility_change", "rolling", 1, uses_window=True)
def _volatility_change(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    volatility = left.rolling(value, min_periods=_min_periods(value)).std(ddof=0)
    return volatility.diff(value)


@register_operator("change_volatility", "rolling", 1, uses_window=True)
def _change_volatility(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Realized volatility of one-step changes rather than levels."""
    value = max(2, _required_window(window))
    return left.diff().rolling(
        value,
        min_periods=_min_periods(value),
    ).std(ddof=0)


@register_operator("change_asymmetry", "rolling", 1, uses_window=True)
def _change_asymmetry(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Compare the RMS magnitude of positive and negative one-step changes."""
    value = max(3, _required_window(window))
    min_periods = _min_periods(value)
    changes = left.diff()
    positive_rms = changes.clip(lower=0.0).pow(2).rolling(
        value,
        min_periods=min_periods,
    ).mean().pow(0.5)
    negative_rms = changes.clip(upper=0.0).abs().pow(2).rolling(
        value,
        min_periods=min_periods,
    ).mean().pow(0.5)
    scale = positive_rms + negative_rms
    return (positive_rms - negative_rms) / scale.where(scale > 1e-12)


@register_operator("shock_intensity", "rolling", 1, uses_window=True)
def _shock_intensity(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Share of recent change energy concentrated in the largest shock."""
    value = max(2, _required_window(window))
    min_periods = _min_periods(value)
    absolute_changes = left.diff().abs()
    largest = absolute_changes.rolling(value, min_periods=min_periods).max()
    energy = absolute_changes.pow(2).rolling(
        value,
        min_periods=min_periods,
    ).sum().pow(0.5)
    return largest / energy.where(energy > 1e-12)


@register_operator("zscore", "rolling", 1, uses_window=True)
def _zscore(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    mean = rolling.mean()
    std = rolling.std(ddof=0)
    return (left - mean) / std.where(std > 1e-12)


@register_operator("rank", "rolling", 1, uses_window=True)
def _rank(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).rank(method="average", pct=True)


@register_operator("history_percentile", "rolling", 1, uses_window=True)
def _history_percentile(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Rank the current observation against finite, strictly preceding values."""
    value = _required_window(window)
    if value < 2:
        raise ValueError("history_percentile requires a window of at least 2")
    samples = left.to_numpy(dtype=float)
    result = np.full(len(samples), np.nan)
    for index, current in enumerate(samples):
        if not np.isfinite(current):
            continue
        history = samples[max(0, index - value):index]
        history = history[np.isfinite(history)]
        if len(history) >= _min_periods(value):
            result[index] = (np.sum(history < current) + 0.5 * np.sum(history == current)) / len(history)
    return pd.Series(result, index=left.index, name=left.name)


@register_operator("ema", "rolling", 1, uses_window=True)
def _ema(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.ewm(span=value, min_periods=_min_periods(value), adjust=False).mean()


@register_operator("ewm_std", "rolling", 1, uses_window=True)
def _ewm_std(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.ewm(
        span=value,
        min_periods=_min_periods(value),
        adjust=False,
    ).std(bias=False)


@register_operator("ema_deviation", "rolling", 1, uses_window=True)
def _ema_deviation(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    average = left.ewm(
        span=value,
        min_periods=_min_periods(value),
        adjust=False,
    ).mean()
    return left - average


@register_operator("slope", "rolling", 1, uses_window=True)
def _slope(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        _linear_slope,
        raw=True,
    )


@register_operator("trend_strength", "rolling", 1, uses_window=True)
def _trend_strength(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    min_periods = _min_periods(value)
    slope = left.rolling(value, min_periods=min_periods).apply(
        _linear_slope,
        raw=True,
    )
    noise = left.diff().rolling(value, min_periods=min_periods).std(ddof=0)
    strength = slope / noise.where(noise > 1e-12)
    return strength.mask((noise <= 1e-12) & (slope.abs() <= 1e-12), 0.0)


@register_operator("efficiency_ratio", "rolling", 1, uses_window=True)
def _efficiency_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Kaufman path efficiency: net displacement divided by path length."""
    value = max(2, _required_window(window))
    displacement = left.diff(value).abs()
    path_length = left.diff().abs().rolling(value, min_periods=value).sum()
    return displacement / path_length.where(path_length > 1e-12)


@register_operator("signed_run_length", "rolling", 1, uses_window=True)
def _signed_run_length(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Signed length of the current same-direction change run, capped by window."""
    value = _required_window(window)
    direction = pd.Series(np.sign(left.diff()), index=left.index, dtype=float)
    group = (direction.ne(direction.shift()) | direction.isna()).cumsum()
    run = direction.groupby(group).cumcount().add(1).clip(upper=value)
    result = direction * run / float(value)
    result = result.mask(direction == 0.0, 0.0)
    return result.where(direction.notna())


@register_operator("turning_point_rate", "rolling", 1, uses_window=True)
def _turning_point_rate(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Fraction of valid consecutive changes whose directions reverse."""
    value = max(3, _required_window(window))
    direction = pd.Series(np.sign(left.diff()), index=left.index, dtype=float)
    previous = direction.shift(1)
    valid = direction.notna() & previous.notna()
    turns = (direction * previous < 0.0).astype(float).where(valid)
    return turns.rolling(value, min_periods=_min_periods(value)).mean()


@register_operator("sign_entropy", "rolling", 1, uses_window=True)
def _sign_entropy(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Balance of recent nonzero up/down changes, independent of their order."""
    value = max(3, _required_window(window))
    return left.diff().rolling(value, min_periods=_min_periods(value)).apply(
        _binary_sign_entropy, raw=True
    )


@register_operator("shock_reversal_ratio", "rolling", 1, uses_window=True)
def _shock_reversal_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Current change against the largest shock in the preceding window."""
    value = max(3, _required_window(window))
    change = left.diff()
    past_shock = change.shift(1).rolling(
        value, min_periods=_min_periods(value)
    ).apply(_largest_signed_shock, raw=True)
    return -change / past_shock.where(past_shock.abs() > 1e-12)


@register_operator("mean_reversion", "rolling", 1, uses_window=True)
def _mean_reversion(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling_mean = left.rolling(value, min_periods=_min_periods(value)).mean()
    return left - rolling_mean


@register_operator("range_position", "rolling", 1, uses_window=True)
def _range_position(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    low = rolling.min()
    width = rolling.max() - low
    return (left - low) / width.where(width > 1e-12) - 0.5


@register_operator("robust_zscore", "rolling", 1, uses_window=True)
def _robust_zscore(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    median = rolling.median()
    interquartile_range = rolling.quantile(0.75) - rolling.quantile(0.25)
    robust_scale = 0.7413 * interquartile_range
    return (left - median) / robust_scale.where(robust_scale > 1e-12)


@register_operator("volatility_ratio", "rolling", 1, uses_window=True)
def _volatility_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    changes = left.diff()
    short_volatility = changes.rolling(
        value,
        min_periods=_min_periods(value),
    ).std(ddof=0)
    long_window = 2 * value
    long_volatility = changes.rolling(
        long_window,
        min_periods=_min_periods(long_window),
    ).std(ddof=0)
    return short_volatility / long_volatility.where(long_volatility > 1e-12)


@register_operator("autocorr", "rolling", 1, uses_window=True)
def _autocorr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    return left.rolling(value, min_periods=_min_periods(value)).corr(left.shift(1))


@register_operator("variance_ratio", "rolling", 1, uses_window=True)
def _variance_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Multi-step variance relative to scaled one-step variance."""
    horizon = max(2, _required_window(window))
    estimation_window = 2 * horizon
    min_periods = horizon
    one_step_variance = left.diff().rolling(
        estimation_window,
        min_periods=min_periods,
    ).var(ddof=0)
    horizon_variance = left.diff(horizon).rolling(
        estimation_window,
        min_periods=min_periods,
    ).var(ddof=0)
    denominator = horizon * one_step_variance
    return horizon_variance / denominator.where(denominator > 1e-12)


@register_operator("rolling_min", "rolling", 1, uses_window=True)
def _rolling_min(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).min()


@register_operator("rolling_max", "rolling", 1, uses_window=True)
def _rolling_max(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).max()


@register_operator("add", "binary", 2)
def _add(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left + right


@register_operator("sub", "binary", 2)
def _sub(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left - right


@register_operator("mul", "binary", 2)
def _mul(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left * right


@register_operator("div", "binary", 2)
def _div(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left / right.where(right.abs() > 1e-12)


@register_operator("relative_spread", "binary", 2)
def _relative_spread(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    scale = left.abs() + right.abs()
    return (left - right) / scale.where(scale > 1e-12)


@register_operator("minimum", "binary", 2)
def _minimum(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return pd.concat([left, right], axis=1).min(axis=1)


@register_operator("maximum", "binary", 2)
def _maximum(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return pd.concat([left, right], axis=1).max(axis=1)


@register_operator("normalized_spread", "binary", 2, uses_window=True)
def _normalized_spread(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    spread = left - right
    scale = spread.rolling(value, min_periods=_min_periods(value)).std(ddof=0)
    return spread / scale.where(scale > 1e-12)


def _finite_condition(values: pd.Series) -> pd.Series:
    return (values > 0.0).astype(float).where(np.isfinite(values))


@register_operator("gt", "binary", 2, family="logic")
def _gt(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left > right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("ge", "binary", 2, family="logic")
def _ge(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left >= right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("lt", "binary", 2, family="logic")
def _lt(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left < right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("le", "binary", 2, family="logic")
def _le(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left <= right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("logical_and", "binary", 2, family="logic")
def _logical_and(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    left_state, right_state = _finite_condition(left), _finite_condition(right)
    result = pd.Series(np.nan, index=left.index, name=left.name)
    return result.mask((left_state == 0.0) | (right_state == 0.0), 0.0).mask(
        (left_state == 1.0) & (right_state == 1.0), 1.0
    )


@register_operator("logical_or", "binary", 2, family="logic")
def _logical_or(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    left_state, right_state = _finite_condition(left), _finite_condition(right)
    result = pd.Series(np.nan, index=left.index, name=left.name)
    return result.mask((left_state == 1.0) | (right_state == 1.0), 1.0).mask(
        (left_state == 0.0) & (right_state == 0.0), 0.0
    )


@register_operator("logical_not", "unary", 1, family="logic")
def _logical_not(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return 1.0 - _finite_condition(left)


@register_operator("if_else", "ternary", 3, family="logic")
def _if_else(
    condition: pd.Series,
    when_true: pd.Series,
    window: int | None,
    when_false: pd.Series,
) -> pd.Series:
    state = _finite_condition(condition)
    selected = when_true.where(state == 1.0, when_false)
    return selected.where(state.notna() & np.isfinite(selected))


@register_operator(
    "signed_compare",
    "binary",
    2,
    family="logic",
    root_only=True,
)
def _signed_compare(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    result = np.sign(left - right).astype(float)
    return result.where(left.notna() & right.notna())


@register_operator(
    "cross_signal",
    "binary",
    2,
    family="logic",
    root_only=True,
)
def _cross_signal(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    previous_left = left.shift(1)
    previous_right = right.shift(1)
    valid = (
        left.notna()
        & right.notna()
        & previous_left.notna()
        & previous_right.notna()
    )
    crossed_above = (left > right) & (previous_left <= previous_right)
    crossed_below = (left < right) & (previous_left >= previous_right)
    result = pd.Series(0.0, index=left.index, name=left.name)
    result = result.mask(crossed_above, 1.0).mask(crossed_below, -1.0)
    return result.where(valid)


@register_operator(
    "regime_gate",
    "binary",
    2,
    family="logic",
    root_only=True,
)
def _regime_gate(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    result = left.where(right > 0.0, 0.0)
    return result.where(left.notna() & right.notna())


@register_operator(
    "rolling_corr",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_corr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    valid = left.notna() & right.notna()
    left_pair = left.where(valid)
    right_pair = right.where(valid)
    rolling = left_pair.rolling(value, min_periods=_min_periods(value))
    correlation = rolling.corr(right_pair)
    enough = valid.rolling(value, min_periods=_min_periods(value)).sum() >= _min_periods(value)
    flat = (rolling.std(ddof=0) <= 1e-12) | (
        right_pair.rolling(value, min_periods=_min_periods(value)).std(ddof=0) <= 1e-12
    )
    return correlation.mask(enough & flat, 0.0)


@register_operator(
    "rolling_change_corr",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_change_corr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Rolling Pearson correlation of one-step changes, not levels."""
    value = max(3, _required_window(window))
    return left.diff().rolling(
        value,
        min_periods=_min_periods(value),
    ).corr(right.diff())


@register_operator("rolling_spearman", "binary", 2, uses_window=True, family="regression")
def _rolling_spearman(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Rank paired finite observations separately inside each shared trailing window."""
    value = max(3, _required_window(window))
    paired = pd.concat([left, right], axis=1).to_numpy(dtype=float)
    result = np.full(len(paired), np.nan)
    for index in range(len(paired)):
        sample = paired[max(0, index - value + 1):index + 1]
        sample = sample[np.isfinite(sample).all(axis=1)]
        if len(sample) < _min_periods(value):
            continue
        ranks = []
        for column in sample.T:
            _, inverse, counts = np.unique(column, return_inverse=True, return_counts=True)
            midranks = counts.cumsum() - 0.5 * (counts - 1)
            ranked = midranks[inverse]
            ranks.append(ranked - ranked.mean())
        denominator = np.linalg.norm(ranks[0]) * np.linalg.norm(ranks[1])
        result[index] = float(np.dot(*ranks) / denominator) if denominator > 1e-12 else 0.0
    return pd.Series(result, index=left.index, name=left.name)


@register_operator(
    "rolling_lagged_change_corr",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_lagged_change_corr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Correlation of left changes with one-day-lagged right changes."""
    value = max(3, _required_window(window))
    return left.diff().rolling(
        value,
        min_periods=_min_periods(value),
    ).corr(right.diff().shift(1))


@register_operator(
    "rolling_directional_agreement",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_directional_agreement(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Average signed agreement of paired one-step change directions."""
    value = max(3, _required_window(window))
    left_change = left.diff()
    right_change = right.diff()
    agreement = pd.Series(
        np.sign(left_change) * np.sign(right_change),
        index=left.index,
        dtype=float,
    ).where(left_change.notna() & right_change.notna())
    return agreement.rolling(value, min_periods=_min_periods(value)).mean()


@register_operator(
    "rolling_cov",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_cov(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    return left.rolling(value, min_periods=_min_periods(value)).cov(right)


@register_operator(
    "rolling_change_beta",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_change_beta(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Rolling sensitivity of left changes to right changes."""
    value = max(3, _required_window(window))
    min_periods = _min_periods(value)
    left_change = left.diff()
    right_change = right.diff()
    covariance = left_change.rolling(value, min_periods=min_periods).cov(right_change)
    variance = right_change.rolling(value, min_periods=min_periods).var(ddof=1)
    return covariance / variance.where(variance > 1e-12)


@register_operator(
    "rolling_tracking_error",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_tracking_error(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Volatility of the difference between paired one-step changes."""
    value = max(2, _required_window(window))
    active_change = left.diff() - right.diff()
    return active_change.rolling(
        value,
        min_periods=_min_periods(value),
    ).std(ddof=0)


@register_operator(
    "rolling_residual",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_residual(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(5, _required_window(window))
    min_periods = max(5, value // 2)
    covariance = left.rolling(value, min_periods=min_periods).cov(right)
    variance = right.rolling(value, min_periods=min_periods).var(ddof=0)
    beta = covariance / variance.where(variance > 1e-12)
    return left - beta * right


def _rolling_ols_terms(
    left: pd.Series,
    right: pd.Series,
    window: int | None,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    value = max(5, _required_window(window))
    min_periods = max(5, value // 2)
    rolling_left = left.rolling(value, min_periods=min_periods)
    rolling_right = right.rolling(value, min_periods=min_periods)
    covariance = rolling_left.cov(right)
    variance = rolling_right.var(ddof=1)
    beta = covariance / variance.where(variance > 1e-12)
    alpha = rolling_left.mean() - beta * rolling_right.mean()
    correlation = rolling_left.corr(right)
    return alpha, beta, correlation


@register_operator(
    "rolling_beta",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_beta(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    _, beta, _ = _rolling_ols_terms(left, right, window)
    return beta


@register_operator(
    "rolling_alpha",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_alpha(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    alpha, _, _ = _rolling_ols_terms(left, right, window)
    return alpha


@register_operator(
    "rolling_r2",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_r2(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    _, _, correlation = _rolling_ols_terms(left, right, window)
    return correlation.pow(2)


@register_operator(
    "rolling_ols_residual",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_ols_residual(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    alpha, beta, _ = _rolling_ols_terms(left, right, window)
    return left - alpha - beta * right


def apply_operator(
    name: str,
    left: pd.Series,
    right: pd.Series | None = None,
    window: int | None = None,
    *,
    third: pd.Series | None = None,
) -> pd.Series:
    try:
        spec = OPERATOR_REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"Unknown operator: {name}") from exc
    if spec.arity >= 2 and right is None:
        raise ValueError(f"Binary operator requires a right operand: {name}")
    if spec.arity == 3:
        if third is None:
            raise ValueError(f"Ternary operator requires a third operand: {name}")
        return spec.function(left, right, window, third).replace([np.inf, -np.inf], np.nan)
    if third is not None:
        raise ValueError(f"Operator does not accept a third operand: {name}")
    return spec.function(left, right, window).replace([np.inf, -np.inf], np.nan)


def validate_operator_config(settings: dict) -> None:
    required = {"unary", "lagged", "rolling", "binary"}
    missing = required.difference(settings)
    if missing:
        raise ValueError(f"Operator config is missing categories: {sorted(missing)}")
    configured = {
        "unary": list(settings.get("unary", [])),
        "lagged": list(settings.get("lagged", {}).keys()),
        "rolling": list(settings.get("rolling", [])),
        "binary": list(settings.get("binary", [])),
        "ternary": list(settings.get("ternary", [])),
    }
    for category, names in configured.items():
        if len(names) != len(set(names)):
            raise ValueError(f"Operator config contains duplicates in {category!r}")
        for name in names:
            spec = OPERATOR_REGISTRY.get(name)
            if spec is None:
                raise ValueError(f"Operator is not registered: {name}")
            if spec.category != category:
                raise ValueError(f"Operator {name!r} belongs to {spec.category!r}, not {category!r}")
    for name, windows in settings.get("lagged", {}).items():
        if not windows or any(int(window) < 1 for window in windows):
            raise ValueError(f"Lagged operator {name!r} requires positive windows")


def configured_unary(settings: dict) -> list[str]:
    return list(
        dict.fromkeys(
            [
                *settings.get("unary", []),
                *settings.get("lagged", {}).keys(),
                *settings.get("rolling", []),
            ]
        )
    )


def registry_metadata() -> list[dict]:
    return [
        {
            "name": spec.name,
            "category": spec.category,
            "family": spec.family,
            "arity": spec.arity,
            "uses_window": spec.uses_window,
            "root_only": spec.root_only,
        }
        for spec in OPERATOR_REGISTRY.values()
    ]


def operator_capabilities() -> dict[str, dict[str, str | bool]]:
    return {
        "mapping": {"supported": True, "input_shape": "Series"},
        "time_series": {"supported": True, "input_shape": "Series"},
        "regression": {"supported": True, "input_shape": "paired Series"},
        "logic": {
            "supported": True,
            "input_shape": "Series, paired Series or condition plus two branches",
            "reason": "条件比较保留缺失；if_else 仅采用被选分支，逻辑组合采用三值逻辑。",
        },
        "cross_section": {
            "supported": False,
            "input_shape": "DataFrame required",
            "reason": "当前国债任务按单期限、日期序列运行，没有同日资产截面。",
        },
    }
