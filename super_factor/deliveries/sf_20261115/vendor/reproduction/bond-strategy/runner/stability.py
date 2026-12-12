from __future__ import annotations

import numpy as np
import pandas as pd

from runner.factor_statistics import MIN_BLOCK_COVERAGE, summarize_ic_windows


def realized_ic_stability(
    signal: pd.Series,
    target: pd.Series,
    mask: np.ndarray | pd.Series,
    realization_dates: pd.Series,
    *,
    window: int = 60,
) -> dict:
    """Count sign reversals of continuous aligned Spearman IC in fixed blocks.

    Blocks contain scheduled observations, rather than only successful factor
    values, so missing data cannot move a candidate's block boundaries. Complete
    blocks start at the beginning of the split; appending new observations never
    changes earlier blocks. Invalid blocks break adjacency. Exact zeros are
    neutral: positive, zero, negative counts as one crossing. A diagnostic needs
    two valid complete blocks and a nonzero transition to assess sign stability.
    """
    if window < 3:
        raise ValueError("IC stability window must be at least 3 observations")
    if not (len(signal) == len(target) == len(realization_dates) == len(mask)):
        raise ValueError("IC stability inputs and mask must have equal length")
    if not (signal.index.equals(target.index) and signal.index.equals(realization_dates.index)):
        raise ValueError("IC stability inputs must have identical indices")
    frame = pd.concat({"signal": signal, "target": target,
                       "date": pd.to_datetime(realization_dates, errors="coerce")}, axis=1)
    frame = frame.loc[np.asarray(mask, dtype=bool)].dropna(subset=["date"])
    frame = frame.reset_index(drop=True)
    frame = frame.sort_values("date", kind="stable")
    count = len(frame) // window
    values = [_finite_correlation(block.signal, block.target)
              for start in range(0, count * window, window)
              for block in [frame.iloc[start:start + window]]]
    valid = [value for value in values if value is not None]
    inference_values = [value if np.isfinite(block[['signal', 'target']].to_numpy(dtype=float)).all(axis=1).mean() >= MIN_BLOCK_COVERAGE else None
                        for value, start in zip(values, range(0, count * window, window))
                        for block in [frame.iloc[start:start + window]]]
    crossings = transitions = 0
    previous = None
    for value in values:
        if value is None:
            previous = None
        elif value != 0:
            sign = 1 if value > 0 else -1
            if previous is not None:
                transitions += 1
                crossings += int(sign != previous)
            previous = sign
    evaluable = len(valid) >= 2 and transitions > 0
    rate = crossings / transitions if evaluable else None
    return {
        "ic_zero_crossings": crossings,
        "ic_zero_crossing_rate": rate,
        "ic_positive_window_ratio": sum(value > 0 for value in valid) / len(valid) if valid else None,
        "ic_valid_windows": len(valid), "ic_complete_windows": count,
        "ic_stability": 1.0 - rate if rate is not None else None,
        "ic_stability_window": int(window), "ic_stability_evaluable": evaluable,
        "ic_sign_transitions": transitions, "ic_window_values": values,
        **summarize_ic_windows(inference_values),
    }


def _finite_correlation(
    signal: pd.Series,
    target: pd.Series,
) -> float | None:
    pair = pd.concat({"signal": signal, "target": target}, axis=1)
    pair = pair.replace([np.inf, -np.inf], np.nan).dropna()
    if (
        len(pair) < 3
        or pair["signal"].nunique() < 2
        or pair["target"].nunique() < 2
    ):
        return None
    value = float(pair["signal"].corr(pair["target"], method="spearman"))
    return value if np.isfinite(value) else None


def realized_ic_decay(
    signal: pd.Series,
    target: pd.Series,
    mask: np.ndarray | pd.Series,
    realization_dates: pd.Series,
    *,
    window: int = 60,
) -> dict[str, float | int | None]:
    """Measure downside IC changes across adjacent realized-label windows.

    Rows are ordered by target realization date, not factor observation date. The
    caller-provided mask must therefore be realization-date based. This keeps
    targets that have not yet realized at the evaluation boundary out of every
    window. GP and QAGP deliberately share this Spearman-only definition.

    Complete non-overlapping windows are anchored at the evaluation boundary.
    For adjacent window IC values ``previous`` and ``current``, only a decline is
    charged. The maximized objective is the negative mean decline, so zero is
    best and increasingly negative values indicate less stable IC:

        -mean(max(previous_ic - current_ic, 0))

    A sample shorter than two complete windows receives a neutral value when its
    available IC is valid. This keeps small diagnostic splits usable; production
    train periods are expected to contain multiple complete windows.
    """
    if window < 3:
        raise ValueError("IC decay window must be at least 3 observations")
    if len(signal) != len(target) or len(signal) != len(realization_dates):
        raise ValueError("signal, target and realization_dates must have equal length")

    selected = np.asarray(mask, dtype=bool)
    if len(selected) != len(signal):
        raise ValueError("IC decay mask length must match the input series")

    frame = pd.concat(
        {
            "signal": pd.to_numeric(signal, errors="coerce"),
            "target": pd.to_numeric(target, errors="coerce"),
            "realization_date": pd.to_datetime(realization_dates, errors="coerce"),
        },
        axis=1,
    ).loc[selected]
    frame = frame.dropna(subset=["realization_date"]).sort_values(
        "realization_date", kind="stable"
    )
    complete_window_count = len(frame) // window
    if complete_window_count < 2:
        recent = frame.iloc[-window:]
        recent_ic = _finite_correlation(recent["signal"], recent["target"])
        return {
            "ic_decay": 0.0 if recent_ic is not None else None,
            "ic_recent_60d": recent_ic,
            "ic_prior": None,
            "ic_60d_median": recent_ic,
            "ic_60d_q25": recent_ic,
            "ic_decay_window": int(window),
            "ic_decay_complete_windows": int(complete_window_count),
            "ic_decay_valid_windows": int(recent_ic is not None),
            "ic_decay_transitions": 0,
            "ic_decay_recent_rows": int(len(recent)),
            "ic_decay_prior_rows": 0,
        }

    complete = frame.iloc[-complete_window_count * window :]
    window_ics = [
        _finite_correlation(block["signal"], block["target"])
        for start in range(0, len(complete), window)
        for block in [complete.iloc[start : start + window]]
    ]
    valid_ics = [value for value in window_ics if value is not None]
    declines = [
        max(previous - current, 0.0)
        for previous, current in zip(window_ics, window_ics[1:])
        if previous is not None and current is not None
    ]
    decay = -float(np.mean(declines)) if declines else None
    recent_ic = window_ics[-1]
    prior_ics = [value for value in window_ics[:-1] if value is not None]
    prior_ic = float(np.median(prior_ics)) if prior_ics else None
    return {
        "ic_decay": decay,
        "ic_recent_60d": recent_ic,
        "ic_prior": prior_ic,
        "ic_60d_median": float(np.median(valid_ics)) if valid_ics else None,
        "ic_60d_q25": float(np.quantile(valid_ics, 0.25)) if valid_ics else None,
        "ic_decay_window": int(window),
        "ic_decay_complete_windows": int(complete_window_count),
        "ic_decay_valid_windows": int(len(valid_ics)),
        "ic_decay_transitions": int(len(declines)),
        "ic_decay_recent_rows": int(window),
        "ic_decay_prior_rows": int((complete_window_count - 1) * window),
    }
