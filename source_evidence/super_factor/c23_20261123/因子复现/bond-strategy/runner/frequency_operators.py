"""因果周/月频聚合算子与字段血缘。

聚合帧以低频信号日为索引，只含已完成桶。`asof_daily()` 供展示或日索引对齐；
低频因子必须直接消费 `values`，不能在前填后的日行上滚动。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Mapping
import hashlib
import json
import re

import numpy as np
import pandas as pd


Reducer = Callable[[np.ndarray], float]

CAUSAL_CLOSE_POLICY = "causal_close_v1"
LEGACY_CLOSE_POLICY = "legacy_actual_quote_v0"
CALENDAR_KINDS = {"planned", "quote_derived", "unknown"}


@dataclass(frozen=True)
class FrequencyOperatorSpec:
    """一个“桶内统计”算子的完整、可审阅定义。"""

    name: str
    input_transform: str
    reducer: str
    description_zh: str
    output_units: str
    min_samples: int
    function: Reducer
    window_semantics: str = (
        "完整目标桶内的输入观察；差分桶首值引用上一可用输入频率观察，"
        "所有值均截至当前signal_date"
    )


@dataclass(frozen=True)
class FrequencyFeatureFrame:
    """原生频率的聚合因子帧。

    `values` 按桶的可用日期索引；`periods` 保留实际信号收盘日和桶边界。
    `metadata` 按输出列名索引，保留字段血缘及算子单位/样本要求。
    """

    values: pd.DataFrame
    periods: pd.DataFrame
    metadata: dict[str, dict]
    target_frequency: str
    source_frequency: str
    excluded_periods: tuple[dict, ...] = ()
    source_last_date: pd.Timestamp | None = None
    calendar_availability_policy: str = CAUSAL_CLOSE_POLICY
    calendar_kind: str = "unknown"

    def asof_daily(self, index: pd.DatetimeIndex) -> pd.DataFrame:
        """将已发布低频值向后 as-of 到日索引，不在未发布日回填。"""
        daily_index = pd.DatetimeIndex(pd.to_datetime(index)).normalize()
        daily_index = daily_index.drop_duplicates().sort_values()
        result = pd.DataFrame(index=pd.DatetimeIndex(daily_index, name="date"))
        if not len(self.values) or not len(self.values.columns):
            return result
        left = pd.DataFrame({"date": result.index})
        right = self.values.copy()
        right.index = pd.DatetimeIndex(right.index).normalize()
        right.index.name = "available_date"
        right = right.reset_index().sort_values("available_date")
        joined = pd.merge_asof(
            left.sort_values("date"), right,
            left_on="date", right_on="available_date", direction="backward",
            allow_exact_matches=True,
        ).drop(columns="available_date")
        return joined.set_index("date").reindex(result.index)


def _finite(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    return values[np.isfinite(values)]


def _first(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid[0]) if len(valid) else np.nan


def _last(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid[-1]) if len(valid) else np.nan


def _mean(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.mean()) if len(valid) else np.nan


def _median(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(np.median(valid)) if len(valid) else np.nan


def _std(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.std(ddof=0)) if len(valid) else np.nan


def _variance(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.var(ddof=0)) if len(valid) else np.nan


def _quantile(q: float) -> Reducer:
    def reduce(values: np.ndarray) -> float:
        valid = _finite(values)
        return float(np.quantile(valid, q)) if len(valid) else np.nan
    return reduce


def _minimum(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.min()) if len(valid) else np.nan


def _maximum(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.max()) if len(valid) else np.nan


def _range(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.max() - valid.min()) if len(valid) else np.nan


def _iqr(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(np.quantile(valid, .75) - np.quantile(valid, .25)) if len(valid) else np.nan


def _mad(values: np.ndarray) -> float:
    valid = _finite(values)
    if not len(valid):
        return np.nan
    center = float(np.median(valid))
    return float(np.median(np.abs(valid - center)))


def _skewness(values: np.ndarray) -> float:
    valid = _finite(values)
    if len(valid) < 3:
        return np.nan
    centered = valid - valid.mean()
    variance = float(np.mean(centered ** 2))
    if variance <= 1e-24:
        return np.nan
    biased = float(np.mean(centered ** 3) / variance ** 1.5)
    n = len(valid)
    return float(np.sqrt(n * (n - 1)) / (n - 2) * biased)


def _kurtosis(values: np.ndarray) -> float:
    valid = _finite(values)
    if len(valid) < 4:
        return np.nan
    centered = valid - valid.mean()
    variance = float(np.mean(centered ** 2))
    if variance <= 1e-24:
        return np.nan
    biased_excess = float(np.mean(centered ** 4) / variance ** 2 - 3.0)
    n = len(valid)
    return float((n - 1) / ((n - 2) * (n - 3)) * ((n + 1) * biased_excess + 6.0))


def _slope(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    valid = np.isfinite(series)
    if valid.sum() < 2:
        return np.nan
    x = np.flatnonzero(valid).astype(float)
    y = series[valid]
    centered_x = x - x.mean()
    denominator = float(np.dot(centered_x, centered_x))
    if denominator <= 1e-24:
        return np.nan
    return float(np.dot(centered_x, y - y.mean()) / denominator)


def _trend_r2(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    valid = np.isfinite(series)
    if valid.sum() < 2:
        return np.nan
    y = series[valid]
    total = float(np.square(y - y.mean()).sum())
    if total <= 1e-24:
        return np.nan
    x = np.flatnonzero(valid).astype(float)
    slope = _slope(series)
    prediction = y.mean() + slope * (x - x.mean())
    return float(np.clip(1.0 - np.square(y - prediction).sum() / total, 0.0, 1.0))


def _recency_weighted_mean(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    valid = np.isfinite(series)
    if not valid.any():
        return np.nan
    weights = np.flatnonzero(valid).astype(float) + 1.0
    return float(np.dot(series[valid], weights) / weights.sum())


def _autocorrelation_1(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    paired = np.isfinite(series[1:]) & np.isfinite(series[:-1])
    if paired.sum() < 2:
        return np.nan
    left, right = series[:-1][paired], series[1:][paired]
    if np.std(left) <= 1e-12 or np.std(right) <= 1e-12:
        return np.nan
    return float(np.corrcoef(left, right)[0, 1])


def _max_abs_deviation(values: np.ndarray) -> float:
    valid = _finite(values)
    if not len(valid):
        return np.nan
    return float(np.max(np.abs(valid - np.median(valid))))


def _extreme_age(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    valid = np.isfinite(series)
    if not valid.any():
        return np.nan
    center = float(np.median(series[valid]))
    distance = np.where(valid, np.abs(series - center), -np.inf)
    extreme = np.max(distance)
    position = np.flatnonzero(distance == extreme)[-1]
    last_position = np.flatnonzero(valid)[-1]
    return float(last_position - position)


def _mean_reversion_score(values: np.ndarray) -> float:
    valid = _finite(values)
    if len(valid) < 2:
        return np.nan
    scale = float(valid.std(ddof=0))
    if scale <= 1e-12:
        return np.nan
    return float((valid.mean() - valid[-1]) / scale)


def _efficiency(values: np.ndarray, input_transform: str) -> float:
    series = np.asarray(values, dtype=float)
    if input_transform == "change":
        moves = _finite(series)
    else:
        paired = np.isfinite(series[1:]) & np.isfinite(series[:-1])
        moves = series[1:][paired] - series[:-1][paired]
    if len(moves) < 2:
        return np.nan
    denominator = float(np.abs(moves).sum())
    if denominator <= 1e-24:
        return np.nan
    return float(np.clip(abs(float(moves.sum())) / denominator, 0.0, 1.0))


def _cumulative_change(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(valid.sum()) if len(valid) else np.nan


def _total_absolute_change(values: np.ndarray) -> float:
    valid = _finite(values)
    return float(np.abs(valid).sum()) if len(valid) else np.nan


def _up_share(values: np.ndarray) -> float:
    valid = _finite(values)
    valid = valid[valid != 0.0]
    return float(np.mean(valid > 0.0)) if len(valid) else np.nan


def _downside_volatility(values: np.ndarray) -> float:
    valid = _finite(values)
    # RMS of the negative part over all observations; positive/zero moves contribute zero.
    return float(np.sqrt(np.mean(np.square(np.minimum(valid, 0.0))))) if len(valid) else np.nan


def _sign_switch_rate(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    signs = np.sign(series)
    paired = np.isfinite(series[1:]) & np.isfinite(series[:-1]) & (signs[1:] != 0) & (signs[:-1] != 0)
    if not paired.any():
        return np.nan
    return float(np.mean(signs[1:][paired] != signs[:-1][paired]))


def _longest_directional_run(values: np.ndarray) -> float:
    series = np.asarray(values, dtype=float)
    longest = current = 0
    previous = 0.0
    for value in series:
        if not np.isfinite(value):
            current, previous = 0, 0.0
            continue
        sign = float(np.sign(value))
        if sign == 0:
            current, previous = 0, 0.0
        elif sign == previous:
            current += 1
        else:
            current, previous = 1, sign
        longest = max(longest, current)
    return float(longest)


def _range_position(values: np.ndarray) -> float:
    valid = _finite(values)
    if len(valid) < 2:
        return np.nan
    low, high = float(valid.min()), float(valid.max())
    if high - low <= 1e-24:
        return np.nan
    return float((valid[-1] - low) / (high - low))


# 43个有意义的水平值/差分统计项，加7个变化结构统计项，共50项。
_BASE_REDUCERS: tuple[tuple[str, str, str, int, Reducer], ...] = (
    ("first", "桶内首个有效值", "same_as_input", 1, _first),
    ("last", "桶内末个有效值", "same_as_input", 1, _last),
    ("mean", "算术均值", "same_as_input", 2, _mean),
    ("median", "中位数", "same_as_input", 2, _median),
    ("std", "总体标准差", "same_as_input", 2, _std),
    ("variance", "总体方差", "squared_input", 2, _variance),
    ("q10", "10%分位数", "same_as_input", 2, _quantile(.10)),
    ("q25", "25%分位数", "same_as_input", 2, _quantile(.25)),
    ("q75", "75%分位数", "same_as_input", 2, _quantile(.75)),
    ("q90", "90%分位数", "same_as_input", 2, _quantile(.90)),
    ("min", "最小值", "same_as_input", 1, _minimum),
    ("max", "最大值", "same_as_input", 1, _maximum),
    ("range", "极差（最大值减最小值）", "same_as_input", 2, _range),
    ("iqr", "四分位距（Q75减Q25）", "same_as_input", 2, _iqr),
    ("mad", "中位绝对离差", "same_as_input", 2, _mad),
    ("skew", "偏度（小样本修正）", "dimensionless", 3, _skewness),
    ("kurtosis", "超额峰度（小样本修正）", "dimensionless", 4, _kurtosis),
    ("slope", "按桶内观察序号拟合的线性斜率", "input_per_observation", 3, _slope),
    ("trend_r2", "线性趋势拟合决定系数", "dimensionless", 3, _trend_r2),
    ("recency_mean", "线性递增权重均值", "same_as_input", 2, _recency_weighted_mean),
    ("autocorr1", "相邻观察的一阶自相关", "dimensionless", 4, _autocorrelation_1),
    ("max_abs_dev", "相对中位数的最大绝对偏离", "same_as_input", 2, _max_abs_deviation),
    ("extreme_age", "末个有效观察距最大中位偏离的观察数", "observations", 3, _extreme_age),
    ("mean_reversion", "末值相对均值的标准化回归距离", "dimensionless", 3, _mean_reversion_score),
    ("efficiency", "净变动绝对值除以总绝对变动", "dimensionless", 3, _mean_reversion_score),
)


def _efficiency_reducer(transform: str) -> Reducer:
    return lambda values: _efficiency(values, transform)


OPERATOR_REGISTRY: dict[str, FrequencyOperatorSpec] = {}
APPROVED_DAILY_SOURCE_FIELDS = (
    "TB1YWI0C", "TB3YWI0C", "TB5YWI0C", "TB7YWI0C", "TB0YWI0C",
    "TB5YWI0V", "90000007", "DR007IB0", "DR007IBC", "DR007IBH", "DR007IBL",
)
for _transform, _label in (("level", "水平值"), ("change", "相邻交易观察差分")):
    for _name, _description, _units, _minimum, _function in _BASE_REDUCERS:
        if ((_transform == "change" and _name in {"q10", "q25", "q75", "q90", "variance", "extreme_age"})
                or (_transform == "level" and _name == "variance")):
            continue
        _function_for_transform = _efficiency_reducer(_transform) if _name == "efficiency" else _function
        _id = f"{_transform}_{_name}"
        OPERATOR_REGISTRY[_id] = FrequencyOperatorSpec(
            name=_id,
            input_transform=_transform,
            reducer=_name,
            description_zh=f"对{_label}计算{_description}。",
            output_units=_units,
            min_samples=_minimum,
            function=_function_for_transform,
            window_semantics=(
                "当前完整自然桶内全部有效观察；不跨桶"
                if _transform == "level"
                else "当前桶内差分按相邻计划输入观察计算；首个桶内差分引用紧邻桶前的计划观察，缺失端点不跨缺口补差，且不晚于signal_date"
            ),
        )

# 变化结构统计量直接作用于交易变动或水平区间，避免无意义的机械成对扩展。
_SPECIAL_OPERATORS = (
    ("change_cumulative", "change", "cumulative_change", "桶内差分求和，得到累计变动。", "same_as_change", 1, _cumulative_change),
    ("change_total_absolute", "change", "total_absolute_change", "桶内差分绝对值求和，刻画总变动幅度。", "same_as_change", 1, _total_absolute_change),
    ("change_up_share", "change", "up_share", "非零差分中上涨观察所占比例。", "dimensionless", 2, _up_share),
    ("change_downside_vol", "change", "downside_volatility", "负差分平方均值的平方根，刻画下行波动。", "same_as_change", 2, _downside_volatility),
    ("change_sign_switch", "change", "sign_switch_rate", "相邻非零差分方向切换次数除以可比次数。", "dimensionless", 3, _sign_switch_rate),
    ("change_longest_run", "change", "longest_directional_run", "桶内最长连续同方向差分的观察数。", "observations", 2, _longest_directional_run),
    ("level_range_position", "level", "range_position", "末值在桶内最小值与最大值区间中的相对位置。", "dimensionless", 2, _range_position),
)
for _id, _transform, _reducer_name, _description, _units, _minimum, _function in _SPECIAL_OPERATORS:
    OPERATOR_REGISTRY[_id] = FrequencyOperatorSpec(
        name=_id,
        input_transform=_transform,
        reducer=_reducer_name,
        description_zh=_description,
        output_units=_units,
        min_samples=_minimum,
        function=_function,
        window_semantics=(
            "当前完整自然桶内全部有效观察；不跨桶"
            if _transform == "level"
            else "完整自然桶内的相邻有效输入频率差分；桶首差分引用桶前一可用输入频率观察，且不晚于signal_date"
        ),
    )

OPERATOR_REGISTRY_SHA256 = hashlib.sha256(json.dumps(
    [{key: value for key, value in vars(spec).items() if key != "function"}
     for spec in OPERATOR_REGISTRY.values()],
    ensure_ascii=False, sort_keys=True, separators=(",", ":"),
).encode("utf-8")).hexdigest()


def raw_dependencies_for_field(
    field: str,
    *,
    target_columns: Mapping[str, str] | Iterable[str] | None = None,
    metadata: Mapping[str, object] | FrequencyFeatureFrame | None = None,
) -> tuple[str, ...]:
    """按实际构造定义展开原始字段；未知 CURVE/FUNDING/W/M 字段拒绝推测。

    `target_columns` 可传 `BondDataset.target_codes`（期限到 CSV 字段映射），也可传字段名序列。
    """
    field = str(field)
    column_spec: object | None = None
    if isinstance(metadata, FrequencyFeatureFrame):
        column_spec = metadata.metadata.get(field)
    elif isinstance(metadata, Mapping):
        column_spec = metadata.get(field)
        if isinstance(column_spec, Mapping) and "columns" in column_spec and "raw_dependencies" not in column_spec:
            column_spec = column_spec["columns"].get(field)
    if isinstance(column_spec, Mapping):
        if column_spec.get("lineage_status") == "unknown":
            raise ValueError(f"字段血缘未核实: {field}")
        dependencies = column_spec.get("raw_dependencies")
        if dependencies is not None:
            return tuple(dict.fromkeys(map(str, dependencies)))

    if field == "90000007":
        return ("S0059771", "S0059744")

    tenor_fields = {
        "1y": "TB1YWI0C", "3y": "TB3YWI0C", "5y": "TB5YWI0C",
        "7y": "TB7YWI0C", "10y": "TB0YWI0C",
    }
    if isinstance(target_columns, Mapping):
        tenor_fields.update({str(k).lower(): str(v) for k, v in target_columns.items()})
    elif target_columns is not None:
        supplied = set(map(str, target_columns))
        tenor_fields = {tenor: column for tenor, column in tenor_fields.items() if column in supplied}

    curve_dependencies: dict[str, tuple[str, ...]] = {
        "CURVE__level": tuple(tenor_fields[t] for t in ("1y", "3y", "5y", "7y", "10y") if t in tenor_fields),
        "CURVE__slope_10y_1y": tuple(tenor_fields[t] for t in ("10y", "1y") if t in tenor_fields),
        "CURVE__twist_10y_1y_d1": tuple(tenor_fields[t] for t in ("10y", "1y") if t in tenor_fields),
        "CURVE__twist_10y_1y_d5": tuple(tenor_fields[t] for t in ("10y", "1y") if t in tenor_fields),
        "CURVE__slope_10y_3y": tuple(tenor_fields[t] for t in ("10y", "3y") if t in tenor_fields),
        "CURVE__curvature_1_5_10": tuple(tenor_fields[t] for t in ("1y", "5y", "10y") if t in tenor_fields),
        "CURVE__residual_3y_local": tuple(tenor_fields[t] for t in ("1y", "3y", "5y") if t in tenor_fields),
        "CURVE__residual_5y_local": tuple(tenor_fields[t] for t in ("3y", "5y", "7y") if t in tenor_fields),
        "CURVE__residual_7y_local": tuple(tenor_fields[t] for t in ("5y", "7y", "10y") if t in tenor_fields),
        "CURVE__funding_dr007_range": ("DR007IBH", "DR007IBL"),
        "CURVE__funding_dr007_close_location": ("DR007IBC", "DR007IBH", "DR007IBL"),
        "CURVE__funding_dr007_open_gap": ("DR007IB0", "DR007IBC"),
    }
    match = re.fullmatch(r"CURVE__(1y|3y|5y|7y|10y)_d[15]", field)
    if match:
        tenor = match.group(1)
        if tenor not in tenor_fields:
            raise ValueError(f"期限字段映射不足，不能展开血缘: {field}")
        return (tenor_fields[tenor],)
    if field in curve_dependencies:
        dependencies = curve_dependencies[field]
        if not dependencies:
            raise ValueError(f"期限字段映射不足，不能展开血缘: {field}")
        return dependencies
    if field.startswith(("CURVE__", "FUNDING__", "W__", "M__")):
        raise ValueError(f"未知派生或聚合字段，不能推测血缘: {field}")
    return (field,)


def _calendar_frame(calendar: pd.DataFrame) -> pd.DataFrame:
    frame = calendar.copy()
    if "rdate" in frame.columns:
        frame["rdate"] = pd.to_datetime(frame["rdate"], errors="raise").dt.normalize()
        frame = frame.set_index("rdate")
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index, errors="raise")).normalize()
    frame.index.name = "rdate"
    if frame.index.has_duplicates:
        raise ValueError("交易日历包含重复日期")
    if "week_id" not in frame:
        frame["week_id"] = frame.index.to_period("W-SUN").astype(str)
    frame["week_id"] = frame["week_id"].astype(str)
    if "is_trading_day" in frame:
        flags = frame["is_trading_day"]
        if flags.dtype != bool:
            parsed = flags.astype(str).str.lower().map({"true": True, "false": False, "1": True, "0": False})
            if parsed.isna().any():
                raise ValueError("is_trading_day 必须全为布尔或0/1")
            frame["is_trading_day"] = parsed
    return frame.sort_index()


def _weekday_dates(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    return pd.bdate_range(start.normalize(), end.normalize())


def _conservative_calendar(policy: str, calendar_kind: str) -> bool:
    return policy == CAUSAL_CLOSE_POLICY and calendar_kind in {"quote_derived", "unknown"}


def _nominal_month_decision(month: pd.Period) -> pd.Timestamp:
    """月中决策日固定为15日；15日是周末时退至此前最近weekday。"""
    nominal = month.start_time.normalize() + pd.Timedelta(days=14)
    while nominal.dayofweek >= 5:
        nominal -= pd.Timedelta(days=1)
    return nominal


def _weekly_buckets(
    calendar: pd.DataFrame,
    *,
    policy: str,
    calendar_kind: str,
    source_last_date: pd.Timestamp | None,
    observed_source_dates: pd.DatetimeIndex | None = None,
    week_last_trading_close: bool = False,
) -> tuple[list[dict], list[dict]]:
    """按完整周一至周五日历、计划交易日计算完成时点。"""
    complete, excluded = [], []
    for week_id, bucket in calendar.groupby("week_id", sort=True):
        monday = bucket.index.min() - pd.Timedelta(days=bucket.index.min().dayofweek)
        friday = monday + pd.Timedelta(days=4)
        weekdays = _weekday_dates(monday, friday)
        missing_mapping = weekdays.difference(bucket.index)
        if len(missing_mapping):
            excluded.append({"period_id": str(week_id), "reason": "incomplete_week_calendar", "missing_dates": missing_mapping})
            continue
        expected = (pd.DatetimeIndex(bucket.index[bucket["is_trading_day"]])
                    if "is_trading_day" in bucket else weekdays)
        expected = expected[(expected >= monday) & (expected <= friday)]
        if not len(expected):
            excluded.append({"period_id": str(week_id), "reason": "no_planned_trading_days"})
            continue
        signal_close_date = pd.Timestamp(expected[-1])
        decision_date = (signal_close_date if week_last_trading_close
                         or not _conservative_calendar(policy, calendar_kind) else friday)
        if week_last_trading_close and _conservative_calendar(policy, calendar_kind) and signal_close_date < friday:
            # A quote snapshot can identify a short week only after Friday has
            # elapsed. A daily row on a flagged non-trading weekday instead
            # means the target quote was missing, so withhold the weekly value.
            if source_last_date is None or source_last_date < friday:
                excluded.append({"period_id": str(week_id), "reason": "unproven_holiday_week"})
                continue
            if observed_source_dates is not None:
                flagged_closed = bucket.index[
                    (~bucket["is_trading_day"])
                    & (bucket.index > signal_close_date)
                    & (bucket.index <= friday)
                ]
                if len(pd.DatetimeIndex(flagged_closed).intersection(observed_source_dates)):
                    excluded.append({"period_id": str(week_id), "reason": "calendar_source_conflict"})
                    continue
        if source_last_date is not None and decision_date > source_last_date:
            excluded.append({"period_id": str(week_id), "reason": "decision_date_after_source_cutoff",
                             "decision_date": decision_date})
            continue
        available_date = (friday if week_last_trading_close
                          and _conservative_calendar(policy, calendar_kind)
                          and signal_close_date < friday else decision_date)
        complete.append({
            "period_id": str(week_id), "period_start": expected[0],
            "period_end": signal_close_date, "signal_date": decision_date,
            "signal_close_date": signal_close_date, "available_date": available_date,
            "expected_dates": expected, "calendar_start": monday, "calendar_end": friday,
        })
    return complete, excluded


def _monthly_buckets(
    calendar: pd.DataFrame,
    *,
    policy: str,
    calendar_kind: str,
    source_last_date: pd.Timestamp | None,
) -> tuple[list[dict], list[dict]]:
    """使用相邻月中收盘定义 `(上次月中, 本次月中]` 输入区间。"""
    complete, excluded = [], []
    if not len(calendar):
        return complete, excluded
    months = pd.period_range(calendar.index.min().to_period("M"), calendar.index.max().to_period("M"), freq="M")
    midpoints: dict[pd.Period, dict[str, pd.Timestamp]] = {}
    for month in months:
        first = month.start_time.normalize()
        decision_candidate = _nominal_month_decision(month)
        weekday_dates = _weekday_dates(first, decision_candidate)
        missing_mapping = weekday_dates.difference(calendar.index)
        if len(missing_mapping):
            excluded.append({"period_id": str(month), "reason": "incomplete_month_calendar", "missing_dates": missing_mapping})
            continue
        candidates = calendar.loc[(calendar.index >= first) & (calendar.index <= decision_candidate)]
        if "is_trading_day" in candidates:
            candidates = candidates.loc[candidates["is_trading_day"]]
        else:
            candidates = candidates.loc[candidates.index.dayofweek < 5]
        if not len(candidates):
            continue
        signal_close_date = pd.Timestamp(candidates.index.max())
        decision_date = (decision_candidate if _conservative_calendar(policy, calendar_kind)
                         else signal_close_date)
        # A quote snapshot may mark a future Friday/15th as non-trading before
        # that date has actually arrived. Keep its decision on the fixed date.
        if source_last_date is not None and decision_date > source_last_date:
            excluded.append({"period_id": str(month), "reason": "decision_date_after_source_cutoff",
                             "decision_date": decision_date})
            continue
        midpoints[month] = {
            "decision_date": decision_date,
            "signal_close_date": signal_close_date,
        }

    for month, current in midpoints.items():
        previous = midpoints.get(month - 1)
        if previous is None:
            excluded.append({"period_id": str(month), "reason": "no_previous_month_mid"})
            continue
        current_mid = current["signal_close_date"]
        previous_mid = previous["signal_close_date"]
        expected_weekdays = _weekday_dates(previous_mid + pd.Timedelta(days=1), current_mid)
        missing_mapping = expected_weekdays.difference(calendar.index)
        if len(missing_mapping):
            excluded.append({"period_id": str(month), "reason": "incomplete_month_interval_calendar", "missing_dates": missing_mapping})
            continue
        interval = calendar.loc[(calendar.index > previous_mid) & (calendar.index <= current_mid)]
        expected = (pd.DatetimeIndex(interval.index[interval["is_trading_day"]])
                    if "is_trading_day" in interval else
                    pd.DatetimeIndex(interval.index[interval.index.dayofweek < 5]))
        complete.append({
            "period_id": str(month), "period_start": previous_mid,
            "period_end": current_mid, "signal_date": current["decision_date"],
            "signal_close_date": current_mid, "available_date": current["decision_date"],
            "weekly_source_start": previous["decision_date"],
            "weekly_source_end": current["decision_date"],
            "expected_dates": expected,
        })
    return complete, excluded


def _normalise_source(source: pd.DataFrame) -> pd.DataFrame:
    frame = source.copy()
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index, errors="raise")).normalize()
    frame.index.name = "signal_date"
    frame = frame.sort_index()
    if frame.index.has_duplicates:
        raise ValueError("聚合输入必须使用唯一日期")
    return frame.apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _reduce_period(values: np.ndarray, spec: FrequencyOperatorSpec) -> float:
    finite_count = int(np.isfinite(values).sum())
    if finite_count < spec.min_samples:
        return np.nan
    result = float(spec.function(values))
    return result if np.isfinite(result) else np.nan


def build_period_features(
    source: pd.DataFrame | FrequencyFeatureFrame,
    calendar: pd.DataFrame,
    *,
    target_frequency: str,
    requests: Iterable[Mapping[str, str]],
    target_columns: Mapping[str, str] | Iterable[str] | None = None,
    calendar_availability_policy: str | None = None,
    calendar_kind: str | None = None,
    week_last_trading_close: bool = False,
) -> FrequencyFeatureFrame:
    """按已完成自然桶生成周/月聚合列。

    周仅支持日→周；月支持日→月和周→月。日→月数据按实际月中close区间聚合，
    周→月按前后月中decision date之间的周available_date聚合。固定决策日前
    尚未结束的周不纳入；报价快照的未来缺报价标记不会提前决策日。
    """
    if target_frequency not in {"weekly", "monthly"}:
        raise ValueError("target_frequency 只能是 weekly 或 monthly")
    calendar_frame = _calendar_frame(calendar)
    if isinstance(source, FrequencyFeatureFrame):
        if source.target_frequency != "weekly" or target_frequency != "monthly":
            raise ValueError("原生低频输入只支持已完成周→月聚合")
        source_frequency = "weekly"
        source_frame = _normalise_source(source.values)
        source_periods = source.periods.copy()
        source_metadata: Mapping[str, object] = source.metadata
        source_last_date = source.source_last_date
        if calendar_availability_policy is None:
            calendar_availability_policy = source.calendar_availability_policy
        if calendar_kind is None:
            calendar_kind = source.calendar_kind
    else:
        source_frequency = "daily"
        source_frame = _normalise_source(source)
        source_periods = None
        source_metadata = {}
        source_last_date = source_frame.index.max() if len(source_frame.index) else None
    calendar_availability_policy = calendar_availability_policy or CAUSAL_CLOSE_POLICY
    calendar_kind = calendar_kind or "unknown"
    if calendar_kind not in CALENDAR_KINDS:
        raise ValueError(f"未知 calendar_kind: {calendar_kind}")
    if calendar_availability_policy not in {CAUSAL_CLOSE_POLICY, LEGACY_CLOSE_POLICY}:
        raise ValueError(f"未知 calendar_availability_policy: {calendar_availability_policy}")
    if target_frequency == "weekly" and source_frequency != "daily":
        raise ValueError("周聚合仅支持日频输入")

    parsed_requests: list[tuple[str, FrequencyOperatorSpec, str, tuple[str, ...]]] = []
    seen: set[str] = set()
    source_frequency_tag = "D" if source_frequency == "daily" else "W"
    target_tag = "W" if target_frequency == "weekly" else "M"
    for request in requests:
        field, operator_name = str(request["source"]), str(request["operator"])
        if field not in source_frame:
            raise KeyError(f"聚合输入缺少字段: {field}")
        try:
            spec = OPERATOR_REGISTRY[operator_name]
        except KeyError as exc:
            raise ValueError(f"未注册的频率算子: {operator_name}") from exc
        name = f"{target_tag}__{source_frequency_tag}__{field}__{operator_name}"
        if name in seen:
            raise ValueError(f"重复的频率聚合请求: {name}")
        seen.add(name)
        dependencies = raw_dependencies_for_field(
            field, target_columns=target_columns, metadata=source_metadata,
        )
        parsed_requests.append((name, spec, field, dependencies))

    all_weekly, excluded = _weekly_buckets(
        calendar_frame, policy=calendar_availability_policy, calendar_kind=calendar_kind,
        source_last_date=source_last_date,
        observed_source_dates=source_frame.index if source_frequency == "daily" else None,
        week_last_trading_close=week_last_trading_close,
    )
    if target_frequency == "weekly":
        buckets = all_weekly
    else:
        buckets, month_excluded = _monthly_buckets(
            calendar_frame, policy=calendar_availability_policy, calendar_kind=calendar_kind,
            source_last_date=source_last_date,
        )
        excluded.extend(month_excluded)

    # 变换预先按输入频率计算，保留原生交易序列；每个桶随后仅做数组切片和 reducer。
    aligned: dict[tuple[str, str], pd.Series] = {}
    if source_frequency == "daily":
        trading_dates = (calendar_frame.index[calendar_frame["is_trading_day"]]
                         if "is_trading_day" in calendar_frame
                         else calendar_frame.index[calendar_frame.index.dayofweek < 5])
        native = source_frame.reindex(trading_dates)
        for field in dict.fromkeys(request[2] for request in parsed_requests):
            aligned[(field, "level")] = native[field]
            aligned[(field, "change")] = native[field].diff()
    else:
        # `source.values` omits incomplete/missing weekly observations. Insert
        # every complete calendar week before diffing so gaps remain NaN and
        # month-boundary changes cannot jump over a missing prior week.
        weekly_schedule = pd.DatetimeIndex(
            [pd.Timestamp(item["available_date"]) for item in all_weekly], name="available_date"
        )
        for field in dict.fromkeys(request[2] for request in parsed_requests):
            scheduled_levels = source_frame[field].reindex(weekly_schedule)
            aligned[(field, "level")] = scheduled_levels
            aligned[(field, "change")] = scheduled_levels.diff()

    records: list[dict] = []
    output_rows: list[dict[str, float]] = []
    for bucket in buckets:
        expected_dates = pd.DatetimeIndex(bucket["expected_dates"])
        if source_frequency == "daily":
            observed = source_frame.index.intersection(expected_dates)
            if len(expected_dates.difference(source_frame.index)):
                excluded.append({"period_id": bucket["period_id"], "reason": "missing_planned_source_observation"})
                continue
            selected_dates = expected_dates
        else:
            previous_mid = pd.Timestamp(bucket["weekly_source_start"])
            current_mid = pd.Timestamp(bucket["weekly_source_end"])
            if target_frequency != "monthly" or source_periods is None:
                raise ValueError("周频输入缺少可复算的原生周期边界")
            # 用固定 decision/available date 选已完成周，不使用实际 signal_close_date。
            available = pd.to_datetime(source_periods["available_date"])
            complete_mask = (
                source_periods["complete"].astype(bool)
                & (available > previous_mid) & (available <= current_mid)
            )
            source_signals = pd.DatetimeIndex(source_periods.index[complete_mask])
            selected_dates = source_signals.intersection(source_frame.index).sort_values()
            expected_signals = pd.DatetimeIndex([
                pd.Timestamp(item["available_date"]) for item in all_weekly
                if previous_mid < pd.Timestamp(item["available_date"]) <= pd.Timestamp(bucket["signal_date"])
            ])
            if len(expected_signals.difference(selected_dates)):
                excluded.append({"period_id": bucket["period_id"], "reason": "missing_completed_weekly_source_period"})
                continue
            observed = selected_dates
            expected_count = len(expected_signals)

        record = {
            "period_id": bucket["period_id"],
            "period_start": pd.Timestamp(bucket["period_start"]),
            "period_end": pd.Timestamp(bucket["period_end"]),
            "signal_date": pd.Timestamp(bucket["signal_date"]),
            "signal_close_date": pd.Timestamp(bucket["signal_close_date"]),
            "available_date": pd.Timestamp(bucket["available_date"]),
            "expected_source_observations": len(expected_dates) if source_frequency == "daily" else expected_count,
            "observed_source_observations": len(observed),
            "weekly_source_start": bucket.get("weekly_source_start"),
            "weekly_source_end": bucket.get("weekly_source_end"),
            "complete": True,
        }
        values: dict[str, float] = {}
        sample_cache = {
            (field, transform): aligned[(field, transform)].reindex(selected_dates).to_numpy(dtype=float)
            for field in dict.fromkeys(request[2] for request in parsed_requests)
            for transform in ("level", "change")
        }
        for name, spec, field, _ in parsed_requests:
            sample = sample_cache[(field, spec.input_transform)]
            values[name] = _reduce_period(sample, spec)
        records.append(record)
        output_rows.append(values)

    index = pd.DatetimeIndex([row["available_date"] for row in records], name="available_date")
    if index.has_duplicates:
        raise ValueError("多个完成桶对应同一 available_date")
    values_frame = pd.DataFrame(output_rows, index=index, columns=[item[0] for item in parsed_requests], dtype=float)
    periods_frame = pd.DataFrame(records, index=index)
    if not len(periods_frame):
        periods_frame = pd.DataFrame(
            columns=["period_id", "period_start", "period_end", "signal_date", "signal_close_date", "available_date",
                     "weekly_source_start", "weekly_source_end",
                     "expected_source_observations", "observed_source_observations", "complete"],
            index=pd.DatetimeIndex([], name="available_date"),
        )
    metadata: dict[str, dict] = {}
    for name, spec, field, dependencies in parsed_requests:
        window_semantics = (
            f"当前完整自然桶内全部有效{source_frequency}观察；不跨桶"
            if spec.input_transform == "level"
            else f"当前桶内差分按相邻计划{source_frequency}观察计算；首个桶内差分引用紧邻桶前的计划观察，缺失端点不跨缺口补差，且不晚于signal_date"
        )
        metadata[name] = {
            "operator": spec.name,
            "operator_description_zh": spec.description_zh,
            "source_field": field,
            "source_frequency": source_frequency,
            "target_frequency": target_frequency,
            "input_transform": spec.input_transform,
            "reducer": spec.reducer,
            "units": spec.output_units,
            "min_samples": spec.min_samples,
            "window_semantics": window_semantics,
            "raw_dependencies": list(dependencies),
            "lineage_status": "known",
            "availability_policy": (
                calendar_availability_policy if calendar_availability_policy == CAUSAL_CLOSE_POLICY
                else "last_planned_trading_close; available_date <= signal_date"
            ),
            "incomplete_week_policy": "exclude_until_complete_and_available_by_month_mid" if source_frequency == "weekly" else "exclude_incomplete_period",
            "monthly_interval_policy": "(previous_month_mid_close, current_month_mid_close]" if target_frequency == "monthly" else None,
        }
        if calendar_availability_policy == CAUSAL_CLOSE_POLICY:
            metadata[name]["calendar_kind"] = calendar_kind
            metadata[name]["calendar_availability_policy"] = calendar_availability_policy
            if source_frequency == "weekly":
                metadata[name]["weekly_to_monthly_interval_policy"] = (
                    "(previous_month_decision_date, current_month_decision_date] by available_date"
                )
    return FrequencyFeatureFrame(
        values=values_frame,
        periods=periods_frame,
        metadata=metadata,
        target_frequency=target_frequency,
        source_frequency=source_frequency,
        excluded_periods=tuple(excluded),
        source_last_date=source_last_date,
        calendar_availability_policy=calendar_availability_policy,
        calendar_kind=calendar_kind,
    )
