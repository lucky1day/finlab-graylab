"""Shared rank-IC diagnostics for factor search and frozen-candidate screening."""
from __future__ import annotations

import hashlib
import json
import warnings

import numpy as np
from scipy import stats


IC_STATISTICS_VERSION = "rank-ic-inference-v1"
MIN_INFERENCE_BLOCKS = 6
MIN_BLOCK_COVERAGE = .8


def summarize_ic_windows(values) -> dict:
    """Describe complete-block ICs; the naive test assumes independent blocks."""
    finite = np.asarray([value for value in values if value is not None], dtype=float)
    finite = finite[np.isfinite(finite)]
    count = len(finite)
    mean = float(finite.mean()) if count else None
    spread = (0.0 if np.ptp(finite) == 0 else float(finite.std(ddof=1))) if count >= 2 else None
    evaluable = spread is not None and np.isfinite(spread) and spread > 0
    ir = mean / spread if evaluable else None
    t = ir * np.sqrt(count) if evaluable else None
    return {
        "block_ic_mean": mean,
        "block_ic_std": spread,
        "block_ic_ir_nonannualized": float(ir) if ir is not None else None,
        "block_ic_t_naive": float(t) if t is not None else None,
        "block_ic_p_naive": float(2 * stats.t.sf(abs(t), df=count - 1)) if t is not None else None,
        "block_ic_valid_blocks": count,
        "block_ic_statistics_evaluable": bool(evaluable),
        "block_ic_inference_kind": "student_t_independent_blocks",
    }


def _paired_arrays(x, y):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if x.ndim != 1 or y.ndim != 1 or x.shape != y.shape:
        raise ValueError("Rank-IC inputs must be one-dimensional arrays of equal length")
    return x, y


def _rank_ic(x, y):
    finite = np.isfinite(x) & np.isfinite(y)
    if finite.sum() < 3 or np.unique(x[finite]).size < 2 or np.unique(y[finite]).size < 2:
        return None
    return float(stats.spearmanr(x[finite], y[finite]).statistic)


def rank_hac(x, y, lags) -> dict:
    """Regress standardized ranks with Bartlett HAC on the original row grid.

    Missing pairs contribute zero scores at their scheduled positions. The
    covariance uses n/(n-2) scaling; P values use an asymptotic normal reference,
    not an exact finite-sample t distribution. Lag units are input observations.
    """
    x, y = _paired_arrays(x, y)
    if int(lags) != lags or lags < 0:
        raise ValueError("HAC lags must be a nonnegative integer")
    lags = int(lags)
    finite = np.isfinite(x) & np.isfinite(y)
    n = int(finite.sum())
    result = {"t": None, "p_approx": 1.0, "rows": n, "lags": lags,
              "reference_distribution": "asymptotic_normal"}
    if n < 4 or _rank_ic(x, y) is None:
        return result
    ranks = np.column_stack([stats.rankdata(x[finite]), stats.rankdata(y[finite])])
    ranks = (ranks - ranks.mean(axis=0)) / ranks.std(axis=0, ddof=0)
    design = np.column_stack([np.ones(n), ranks[:, 0]])
    inverse = np.linalg.inv(design.T @ design)
    beta = inverse @ design.T @ ranks[:, 1]
    residual = ranks[:, 1] - design @ beta
    scores = np.zeros((len(x), 2))
    scores[finite] = design * residual[:, None]
    meat = scores.T @ scores
    for lag in range(1, min(lags, len(x) - 1) + 1):
        cross = scores[lag:].T @ scores[:-lag]
        meat += (1 - lag / (lags + 1)) * (cross + cross.T)
    variance = float((inverse @ meat @ inverse)[1, 1]) * n / (n - 2)
    if not np.isfinite(variance) or variance <= np.finfo(float).eps:
        return result
    t = float(beta[1] / np.sqrt(variance))
    return {**result, "t": t, "p_approx": float(2 * stats.norm.sf(abs(t)))}


def block_mean_hac(values) -> dict:
    """Approximate inference for mean block IC; lags count complete IC blocks."""
    values = np.asarray(values, dtype=float)
    finite = np.isfinite(values)
    count = int(finite.sum())
    lags = min(int(4 * (count / 100) ** (2 / 9)), max(count - 2, 0))
    result = {"block_ic_mean_hac_t": None, "block_ic_mean_hac_p_approx": None,
              "block_ic_mean_hac_lags": lags,
              "block_ic_mean_hac_reference": "asymptotic_normal",
              "block_ic_mean_hac_status": "insufficient_blocks"}
    if count < MIN_INFERENCE_BLOCKS:
        return result
    if np.ptp(values[finite]) == 0:
        return {**result, "block_ic_mean_hac_status": "degenerate_variance"}
    mean = float(values[finite].mean())
    residual = np.zeros(len(values))
    residual[finite] = values[finite] - mean
    meat = float(residual @ residual)
    for lag in range(1, min(lags, len(values) - 1) + 1):
        meat += 2 * (1 - lag / (lags + 1)) * float(residual[lag:] @ residual[:-lag])
    variance = meat / (count * (count - 1))
    if not np.isfinite(variance) or variance <= 0:
        return {**result, "block_ic_mean_hac_status": "degenerate_variance"}
    t = mean / np.sqrt(variance)
    return {**result, "block_ic_mean_hac_t": float(t),
            "block_ic_mean_hac_p_approx": float(2 * stats.norm.sf(abs(t))),
            "block_ic_mean_hac_status": "approximate"}


def adjust_pvalues(pvalues, method):
    """BH/BY adjustment of the full family, retaining untestable candidates as 1."""
    values = np.asarray(pvalues, dtype=float)
    if (method not in {"bh", "by"} or values.ndim != 1 or not np.isfinite(values).all()
            or ((values < 0) | (values > 1)).any()):
        raise ValueError("Invalid multiple-comparison inputs")
    if not len(values):
        return values
    order = np.argsort(values, kind="stable")
    count = len(values)
    factor = np.sum(1 / np.arange(1, count + 1)) if method == "by" else 1.0
    adjusted = values[order] * count * factor / np.arange(1, count + 1)
    adjusted = np.minimum.accumulate(adjusted[::-1])[::-1]
    result = np.empty(count)
    result[order] = np.minimum(adjusted, 1)
    return result


def block_metrics(x, y, window, *, min_coverage=MIN_BLOCK_COVERAGE) -> dict:
    """Compute Spearman IC in complete, fixed blocks without compressing gaps."""
    x, y = _paired_arrays(x, y)
    if int(window) != window or window < 3:
        raise ValueError("IC block window must be an integer of at least 3 observations")
    if not np.isfinite(min_coverage) or not 0 <= min_coverage <= 1:
        raise ValueError("IC block coverage must lie between zero and one")
    window = int(window)
    values = []
    for start in range(0, len(x) - window + 1, window):
        a, b = x[start:start + window], y[start:start + window]
        coverage = float((np.isfinite(a) & np.isfinite(b)).mean())
        values.append(_rank_ic(a, b) if coverage >= min_coverage else None)
    summary = summarize_ic_windows(values)
    known = [value for value in values if value is not None]
    return {
        "block_ic_values": values,
        "complete_blocks": len(values),
        "valid_blocks": len(known),
        "positive_block_ratio": float(np.mean(np.asarray(known) > 0)) if known else None,
        **summary,
    }


def icir_objective(metrics) -> float:
    """Bound ICIR for search; an unevaluable sequence receives the worst score."""
    ir = metrics.get("block_ic_ir_nonannualized")
    if not metrics.get("block_ic_statistics_evaluable") or ir is None or not np.isfinite(ir):
        return -1.0
    return float(np.tanh(ir))


BLOCK_BOOTSTRAP_VERSION = "paired-circular-rank-hac-bootstrap-t-v1"


def _rank_hac_batch(x, y, lags):
    """Vectorized standardized-rank slopes and HAC SEs on uncompressed rows."""
    finite = np.isfinite(x) & np.isfinite(y)
    n = finite.sum(axis=1)
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)
        ranks_x = stats.rankdata(np.where(finite, x, np.nan), axis=1, nan_policy="omit")
        ranks_y = stats.rankdata(np.where(finite, y, np.nan), axis=1, nan_policy="omit")
        spread_x, spread_y = np.nanstd(ranks_x, axis=1), np.nanstd(ranks_y, axis=1)
        zx = (ranks_x - np.nanmean(ranks_x, axis=1)[:, None]) / spread_x[:, None]
        zy = (ranks_y - np.nanmean(ranks_y, axis=1)[:, None]) / spread_y[:, None]
        beta = np.nansum(zx * zy, axis=1) / n
        scores = np.where(finite, zx * (zy - beta[:, None] * zx), 0.)
        meat = np.sum(scores * scores, axis=1)
        for lag in range(1, min(lags, x.shape[1] - 1) + 1):
            meat += 2 * (1 - lag / (lags + 1)) * np.sum(scores[:, lag:] * scores[:, :-lag], axis=1)
        variance = meat / (n * (n - 2))
        se = np.sqrt(variance)
    defined = ((n >= 4) & (spread_x > 0) & (spread_y > 0) & np.isfinite(beta)
               & np.isfinite(se) & (variance > np.finfo(float).eps))
    return beta, se, defined


def paired_block_bootstrap_t(x, y, *, frequency, lags, block_length,
                             replicates=9999, batch_size=256) -> dict:
    """Approximate paired circular moving-block bootstrap-t on one frozen Test pair.

    Supply one factor and its own tenor's aligned target on the original planned
    grid. Encode unavailable scores/positions as NaN; never drop missing rows.
    The caller supplies only Test, with direction and formula already frozen.
    Each replicate resamples paired rows and re-ranks both variables. The moving
    missingness mask requires joint stationarity/weak dependence; it does not
    condition on the original mask. There is no exact small-sample guarantee.

    The fixed two-sided P threshold is .05. With k=(B+1)//20, the critical value
    is the k-th largest absolute centered bootstrap t (undefined copies are
    +inf). Strict |observed t| > critical is equivalent to the plus-one P<=.05,
    including ties. Positive-direction admission remains the caller's decision.
    """
    x, y = _paired_arrays(x, y)
    if not isinstance(frequency, str) or frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("Unsupported bootstrap frequency")
    for name, value, minimum in (("lags", lags, 0), ("block_length", block_length, 1),
                                 ("replicates", replicates, 1), ("batch_size", batch_size, 1)):
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or value < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}")
    lags, block_length = int(lags), int(block_length)
    replicates, batch_size = int(replicates), int(batch_size)
    grid_rows = len(x)
    if grid_rows and block_length > grid_rows:
        raise ValueError("block_length must not exceed the original observation grid")
    # Canonicalize all missing representations without changing their positions.
    x = np.where(np.isfinite(x), x, np.nan).astype("<f8", copy=False)
    y = np.where(np.isfinite(y), y, np.nan).astype("<f8", copy=False)
    digest = hashlib.sha256(np.asarray([grid_rows], dtype="<i8").tobytes())
    digest.update(x.tobytes())
    digest.update(y.tobytes())
    input_sha256 = digest.hexdigest()
    seed_parameters = {"method_version": BLOCK_BOOTSTRAP_VERSION, "frequency": frequency,
                       "lags": lags, "block_length": block_length, "replicates": replicates,
                       "input_sha256": input_sha256}
    seed_bytes = json.dumps(seed_parameters, sort_keys=True, separators=(",", ":")).encode()
    seed = int.from_bytes(hashlib.sha256(seed_bytes).digest()[:8], "big")
    observed = rank_hac(x, y, lags)
    tail_boundary = (replicates + 1) // 20
    result = {**seed_parameters, "seed": seed, "grid_rows": grid_rows, "n_valid": observed["rows"],
              "hac_lags": lags, "beta": None, "t_observed": observed["t"], "se_hac": None,
              "p_boot_approx": 1., "p_threshold": .05, "critical_abs_t_95": None,
              "critical_tail_boundary": tail_boundary, "t_comparison": "strict_greater_than",
              "valid_replicates": 0, "undefined_replicates": 0, "extreme_replicates": 0,
              "replicates_evaluated": 0, "valid_replicate_fraction": 0.,
              "status": "observed_statistic_undefined", "approximate": True,
              "approximation_caveat": "Requires joint stationarity, weak dependence and bootstrap-compatible "
                  "moving missingness; not conditional on the fixed mask, not exact at small n, "
                  "and does not correct prior search or Test selection."}
    if observed["t"] is None:
        return result
    beta, se, defined = _rank_hac_batch(x[None, :], y[None, :], lags)
    if not defined[0]:
        return result
    result.update(beta=float(beta[0]), se_hac=float(se[0]))
    if not tail_boundary:
        return {**result, "status": "insufficient_mc_resolution"}
    rng = np.random.default_rng(seed)
    n_blocks = (grid_rows + block_length - 1) // block_length
    offsets = np.arange(block_length)
    absolute_t = np.full(replicates, np.inf)
    valid_count = 0
    for start in range(0, replicates, batch_size):
        count = min(batch_size, replicates - start)
        starts = rng.integers(0, grid_rows, size=(count, n_blocks))
        sample = ((starts[:, :, None] + offsets) % grid_rows).reshape(count, -1)[:, :grid_rows]
        beta_star, se_star, valid = _rank_hac_batch(x[sample], y[sample], lags)
        centered = np.full(count, np.inf)
        centered[valid] = np.abs((beta_star[valid] - beta[0]) / se_star[valid])
        valid &= np.isfinite(centered)
        centered[~valid] = np.inf
        absolute_t[start:start + count] = centered
        valid_count += int(valid.sum())
    extreme_count = int(np.count_nonzero(absolute_t >= abs(observed["t"])))
    critical = float(np.partition(absolute_t, replicates - tail_boundary)[replicates - tail_boundary])
    result.update(valid_replicates=valid_count, undefined_replicates=replicates - valid_count,
                  extreme_replicates=extreme_count, replicates_evaluated=replicates,
                  valid_replicate_fraction=valid_count / replicates)
    if not np.isfinite(critical):
        return {**result, "status": "nonfinite_critical_value"}
    return {**result, "p_boot_approx": (1 + extreme_count) / (replicates + 1),
            "critical_abs_t_95": critical, "status": "approximate"}
