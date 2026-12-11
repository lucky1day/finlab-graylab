"""SR-only correlation helper.

The shared three-class target, cut-point fitting and evaluation logic is kept
in ``runner.runtime``.  This module only retains the rank-correlation helper
used during the SR raw-feature screen.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def spearman_corr(left: pd.Series, right: pd.Series) -> float:
    frame = pd.concat([left, right], axis=1).replace(
        [np.inf, -np.inf], np.nan
    ).dropna()
    if (
        len(frame) < 3
        or frame.iloc[:, 0].nunique() < 2
        or frame.iloc[:, 1].nunique() < 2
    ):
        return np.nan
    return float(
        frame.iloc[:, 0]
        .rank(method="average")
        .corr(frame.iloc[:, 1].rank(method="average"))
    )


__all__ = ["spearman_corr"]
