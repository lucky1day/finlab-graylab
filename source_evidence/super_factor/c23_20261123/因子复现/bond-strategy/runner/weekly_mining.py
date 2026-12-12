"""Calculation functions from the original runner/weekly_mining.py."""
from __future__ import annotations

import numpy as np
import pandas as pd

def _past_k_mean_values(raw_daily: pd.Series, decision_dates, trading_dates,
                        k_days: int, *, current_values: pd.Series | None = None
                        ) -> tuple[pd.Series, pd.Series]:
    """按决策时点取当前值，并按真实交易日计算严格过去 k 日均值。

    原生周/月因子可在非交易名义决策日发布；调用方应直接按决策日求
    ``current_values``。均值始终只看决策日之前的实际交易日序列。
    """
    k_days = int(k_days)
    if k_days < 1:
        raise ValueError('k_days must be a positive integer')
    daily = raw_daily.copy().astype(float)
    daily.index = pd.DatetimeIndex(pd.to_datetime(daily.index)).normalize()
    trade_index = pd.DatetimeIndex(pd.to_datetime(trading_dates)).normalize()
    trade_index = trade_index.drop_duplicates().sort_values()
    daily = daily[~daily.index.duplicated(keep='last')].sort_index().reindex(trade_index)
    values = daily.to_numpy(dtype=float)
    rolling_mean = pd.Series(values, index=trade_index).rolling(
        k_days, min_periods=k_days
    ).mean().to_numpy(dtype=float)

    decisions = pd.DatetimeIndex(pd.to_datetime(decision_dates)).normalize()
    trade_ns = trade_index.asi8
    decision_ns = decisions.asi8
    left = np.searchsorted(trade_ns, decision_ns, side='left')
    current_position = np.searchsorted(trade_ns, decision_ns, side='right') - 1
    mean_position = left - 1
    past_mean = np.full(len(decisions), np.nan, dtype=float)
    has_mean = mean_position >= 0
    past_mean[has_mean] = rolling_mean[mean_position[has_mean]]
    if current_values is None:
        # 兼容旧调用：将日频值按实际交易日向后对齐至名义决策日。
        current = np.full(len(decisions), np.nan, dtype=float)
        has_current = current_position >= 0
        current[has_current] = values[current_position[has_current]]
    else:
        if isinstance(current_values, pd.Series):
            decision_values = current_values.copy().astype(float)
            decision_values.index = pd.DatetimeIndex(
                pd.to_datetime(decision_values.index)
            ).normalize()
            decision_values = decision_values[~decision_values.index.duplicated(keep='last')]
            current = decision_values.reindex(decisions).to_numpy(dtype=float)
        else:
            current = np.asarray(current_values, dtype=float)
            if current.shape != (len(decisions),):
                raise ValueError('current_values must align with decision_dates')
    return (pd.Series(current, index=pd.DatetimeIndex(decisions, name='signal_date')),
            pd.Series(past_mean, index=pd.DatetimeIndex(decisions, name='signal_date')))


def _past_k_mean_signal(raw_daily: pd.Series, decision_dates, trading_dates,
                        k_days: int, direction: int, *,
                        current_values: pd.Series | None = None) -> pd.Series:
    """高于历史均值沿训练方向，否则（含相等）反向；仅用决策时可见值。"""
    current, past_mean = _past_k_mean_values(
        raw_daily, decision_dates, trading_dates, k_days,
        current_values=current_values,
    )
    available = current.notna() & past_mean.notna()
    result = pd.Series(np.nan, index=current.index, dtype=float)
    result.loc[available & current.gt(past_mean)] = int(direction)
    result.loc[available & current.le(past_mean)] = -int(direction)
    return result


def _native_frequency_frames(dataset, target_frequency):
    """把 loader 原生帧按值频率归组；不创建或前填任何新聚合列。"""
    raw_frames = getattr(dataset, 'frequency_frames', {}) or {}
    values_by_frequency = {}
    metadata = {}
    has_native = False
    for frame in raw_frames.values():
        frequency = str(frame.target_frequency).lower()
        if frequency not in {'weekly', 'monthly'}:
            continue
        if target_frequency == 'weekly' and frequency != 'weekly':
            continue
        if target_frequency == 'monthly' and frequency not in {'weekly', 'monthly'}:
            continue
        has_native = True
        values_by_frequency.setdefault(frequency, []).append(frame.values)
        metadata.update({column: {**info, '_native_index': frame.values.index}
                         for column, info in frame.metadata.items()})
    frames = {'daily': dataset.features.loc[:, [
        column for column in dataset.features if not str(column).startswith(('W__', 'M__'))
    ]]}
    for frequency, parts in values_by_frequency.items():
        combined = pd.concat(parts, axis=1)
        combined = combined.loc[:, ~combined.columns.duplicated()].sort_index()
        frames[frequency] = combined
    return frames, metadata, has_native
