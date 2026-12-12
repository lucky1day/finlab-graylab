from __future__ import annotations

from dataclasses import replace
import random

import numpy as np

from operators import OPERATOR_REGISTRY

from .genome import FactorGenome, _normalize_signal_thresholds, allowed_windows
from .nsga2 import rank_population


def inner_temporal_masks(
    train_mask: np.ndarray,
    validation_fraction: float,
    minimum_segment_observations: int,
    target_horizon: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Split train chronologically and purge labels crossing the boundary."""
    train_indices = np.flatnonzero(np.asarray(train_mask, dtype=bool))
    validation_size = max(
        int(minimum_segment_observations),
        int(round(len(train_indices) * float(validation_fraction))),
    )
    development_size = len(train_indices) - validation_size
    purged_development_size = development_size - max(0, int(target_horizon))
    if (
        purged_development_size < int(minimum_segment_observations)
        or validation_size >= len(train_indices)
    ):
        return None
    development = np.zeros(len(train_mask), dtype=bool)
    validation = np.zeros(len(train_mask), dtype=bool)
    development[train_indices[:purged_development_size]] = True
    validation[train_indices[development_size:]] = True
    return development, validation


def pareto_improves(
    candidate: tuple[float, ...],
    baseline: tuple[float, ...],
    minimum_improvement: float,
) -> bool:
    candidate_values = np.asarray(candidate, dtype=float)
    baseline_values = np.asarray(baseline, dtype=float)
    if not np.isfinite(candidate_values).all() or not np.isfinite(baseline_values).all():
        return False
    tolerance = 1e-12
    deltas = candidate_values - baseline_values
    required = max(float(minimum_improvement), np.finfo(float).eps)
    return bool(np.all(deltas >= -tolerance) and np.any(deltas >= required))


def candidate_indices(
    objectives: list[tuple[float, ...]],
    count: int,
    rng: random.Random,
) -> list[int]:
    """Use half the budget on leading fronts and half on random exploration."""
    if count <= 0 or not objectives:
        return []
    count = min(int(count), len(objectives))
    ranked = rank_population(objectives)
    leading = [item.index for item in ranked if item.rank in {0, 1}]
    rng.shuffle(leading)
    all_indices = list(range(len(objectives)))
    rng.shuffle(all_indices)
    preferred_count = min(len(leading), (count + 1) // 2)
    selected = leading[:preferred_count]
    selected_set = set(selected)
    for index in all_indices:
        if len(selected) >= count:
            break
        if index not in selected_set:
            selected.append(index)
            selected_set.add(index)
    return sorted(selected)


def local_neighbors(
    genome: FactorGenome,
    count: int,
    rng: random.Random,
    windows: list[int],
    threshold_modes: list[str],
    down_quantiles: list[float],
    up_quantiles: list[float],
    lag_windows: dict[str, list[int]] | None = None,
) -> list[tuple[FactorGenome, str]]:
    """Perturb only acquired numeric traits, never fields or operator structure."""
    operations = ["y_window"]
    if genome.mode != "identity":
        operations.append("x_window")
    if genome.mode != "identity" and OPERATOR_REGISTRY[genome.mode].uses_window:
        operations.append("mode_window")
    if threshold_modes:
        operations.append("threshold_mode")
    if "train_quantile" in threshold_modes and down_quantiles and up_quantiles:
        operations.extend(["down_quantile", "up_quantile"])

    result: list[tuple[FactorGenome, str]] = []
    seen = {genome}
    attempts = max(20, int(count) * 10)
    while len(result) < int(count) and attempts > 0:
        attempts -= 1
        operation = rng.choice(operations)
        child = genome
        if operation == "y_window":
            choices = [value for value in allowed_windows(genome.y_transform, windows, lag_windows) if int(value) != genome.y_window]
            if choices:
                child = replace(genome, y_window=int(rng.choice(choices)))
        elif operation == "x_window":
            choices = [value for value in allowed_windows(genome.x_transform, windows, lag_windows) if int(value) != genome.x_window]
            if choices:
                child = replace(genome, x_window=int(rng.choice(choices)))
        elif operation == "mode_window":
            current = genome.mode_window or genome.y_window
            choices = [value for value in allowed_windows(genome.mode, windows, lag_windows) if int(value) != current]
            if choices:
                child = replace(genome, mode_window=int(rng.choice(choices)))
        elif operation == "threshold_mode":
            choices = [value for value in threshold_modes if value != genome.threshold_mode]
            if choices:
                child = replace(genome, threshold_mode=rng.choice(choices))
        elif operation == "down_quantile":
            child = replace(genome, down_quantile=float(rng.choice(down_quantiles)))
        else:
            child = replace(genome, up_quantile=float(rng.choice(up_quantiles)))
        child = _normalize_signal_thresholds(child, down_quantiles, up_quantiles)
        if child not in seen:
            seen.add(child)
            result.append((child, operation))
    return result
