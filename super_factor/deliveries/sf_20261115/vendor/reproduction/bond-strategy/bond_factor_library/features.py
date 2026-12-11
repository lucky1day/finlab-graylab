from __future__ import annotations

import pandas as pd


TARGET_FIELDS = {
    "1y": "TB1YWI0C",
    "3y": "TB3YWI0C",
    "5y": "TB5YWI0C",
    "7y": "TB7YWI0C",
    "10y": "TB0YWI0C",
}


def prepare_features(data: pd.DataFrame) -> pd.DataFrame:
    frame = data.copy()
    if not isinstance(frame.index,pd.DatetimeIndex):
        raise TypeError("data index must be pandas.DatetimeIndex")
    if not frame.index.is_monotonic_increasing:
        frame = frame.sort_index()
    if frame.index.has_duplicates:
        raise ValueError("data index must not contain duplicate dates")

    levels = {
        tenor: pd.to_numeric(frame[field],errors="coerce")
        for tenor, field in TARGET_FIELDS.items()
        if field in frame
    }
    if levels:
        level_frame = pd.DataFrame(levels,index=frame.index)
        frame["CURVE__level"] = level_frame.mean(axis=1)
        for tenor, values in levels.items():
            frame[f"CURVE__{tenor}_d1"] = values.diff()
            frame[f"CURVE__{tenor}_d5"] = values.diff(5)
    if {"1y","10y"}.issubset(levels):
        slope = levels["10y"]-levels["1y"]
        frame["CURVE__slope_10y_1y"] = slope
        frame["CURVE__twist_10y_1y_d1"] = slope.diff()
        frame["CURVE__twist_10y_1y_d5"] = slope.diff(5)
    if {"3y","10y"}.issubset(levels):
        frame["CURVE__slope_10y_3y"] = levels["10y"]-levels["3y"]
    if {"1y","5y","10y"}.issubset(levels):
        frame["CURVE__curvature_1_5_10"] = (
            2*levels["5y"]-levels["1y"]-levels["10y"]
        )
    if {"1y","3y","5y"}.issubset(levels):
        frame["CURVE__residual_3y_local"] = (
            levels["3y"]-0.5*(levels["1y"]+levels["5y"])
        )
    if {"3y","5y","7y"}.issubset(levels):
        frame["CURVE__residual_5y_local"] = (
            levels["5y"]-0.5*(levels["3y"]+levels["7y"])
        )
    if {"5y","7y","10y"}.issubset(levels):
        frame["CURVE__residual_7y_local"] = (
            levels["7y"]-(0.6*levels["5y"]+0.4*levels["10y"])
        )

    high = frame.get("DR007IBH")
    low = frame.get("DR007IBL")
    close = frame.get("DR007IBC")
    open_ = frame.get("DR007IB0")
    if high is not None and low is not None:
        daily_range = high-low
        frame["CURVE__funding_dr007_range"] = daily_range
        if close is not None:
            frame["CURVE__funding_dr007_close_location"] = (
                (close-low)/daily_range.where(daily_range.abs()>1e-12)-0.5
            )
    if open_ is not None and close is not None:
        frame["CURVE__funding_dr007_open_gap"] = open_-close.shift(1)
    return frame

