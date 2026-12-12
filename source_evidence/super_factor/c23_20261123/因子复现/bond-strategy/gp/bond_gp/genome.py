from __future__ import annotations

from dataclasses import dataclass, replace
import random

import pandas as pd

from operators import OPERATOR_REGISTRY, apply_operator


@dataclass(frozen=True)
class FactorGenome:
    y: str
    x: str | None
    y_transform: str
    x_transform: str
    y_window: int
    x_window: int
    mode: str
    threshold_mode: str = "fixed_zero"
    down_quantile: float = 0.0
    up_quantile: float = 0.0
    mode_window: int | None = None
    z: str | None = None

    @property
    def complexity(self) -> int:
        return 1 + int(self.y_transform != "identity") + int(self.x is not None) + int(self.x_transform != "identity") + int(self.mode != "identity") + int(self.mode == "if_else")

    def formula(self) -> str:
        left = f"{self.y_transform}({self.y},{self.y_window})"
        if self.mode == "identity":
            return left
        right = f"{self.x_transform}({self.x},{self.x_window})"
        if self.mode == "if_else":
            return f"if_else({left},{right},{self.z or '0'})"
        suffix = f",{self.mode_window or self.y_window}" if OPERATOR_REGISTRY[self.mode].uses_window else ""
        return f"{self.mode}({left},{right}{suffix})"

    def threshold_policy(self) -> dict[str, float | str]:
        return {
            "method": self.threshold_mode,
            "down_quantile": self.down_quantile,
            "up_quantile": self.up_quantile,
        }


def _normalize_signal_thresholds(
    genome: FactorGenome,
    down_quantiles: list[float] | None = None,
    up_quantiles: list[float] | None = None,
) -> FactorGenome:
    if genome.threshold_mode == "fixed_zero":
        return replace(genome, down_quantile=0.0, up_quantile=0.0)
    if genome.threshold_mode not in {"train_quantile", "historical_quantile"}:
        raise ValueError(f"Unsupported GP threshold mode: {genome.threshold_mode}")
    if 0.0 < genome.down_quantile < genome.up_quantile < 1.0:
        return genome
    valid_pairs = [
        (float(down), float(up))
        for down in (down_quantiles or [])
        for up in (up_quantiles or [])
        if 0.0 < float(down) < float(up) < 1.0
    ]
    if not valid_pairs:
        raise ValueError("quantile mode requires at least one valid threshold pair")
    down, up = valid_pairs[0]
    return replace(genome, down_quantile=down, up_quantile=up)


def allowed_windows(
    operator: str,
    windows: list[int],
    lag_windows: dict[str, list[int]] | None = None,
) -> list[int]:
    spec = OPERATOR_REGISTRY.get(operator)
    if operator == "identity" or spec is None or not spec.uses_window:
        return [1]
    if spec.category == "lagged":
        return [int(value) for value in (lag_windows or {}).get(operator, windows)]
    return [int(value) for value in windows if int(value) >= 3]


def _repair_windows(
    rng: random.Random,
    genome: FactorGenome,
    windows: list[int],
    lag_windows: dict[str, list[int]] | None,
) -> FactorGenome:
    y_choices = allowed_windows(genome.y_transform, windows, lag_windows)
    x_choices = allowed_windows(genome.x_transform, windows, lag_windows)
    mode_choices = allowed_windows(genome.mode, windows, lag_windows)
    if not y_choices or not x_choices or not mode_choices:
        raise ValueError("GP operator has no valid configured window")
    return replace(
        genome,
        y_window=genome.y_window if genome.y_window in y_choices else rng.choice(y_choices),
        x_window=genome.x_window if genome.x_window in x_choices else rng.choice(x_choices),
        mode_window=(
            genome.mode_window
            if genome.mode_window in mode_choices
            else rng.choice(mode_choices)
        ),
    )


def transform(series: pd.Series, name: str, window: int) -> pd.Series:
    return apply_operator(name, series, window=max(1, int(window)))


def evaluate_genome(
    genome: FactorGenome,
    features: pd.DataFrame,
    transform_cache: dict[tuple[str, str, int], pd.Series] | None = None,
) -> pd.Series:
    cache = transform_cache if transform_cache is not None else {}

    def transformed(field: str, name: str, window: int) -> pd.Series:
        key = (field, name, int(window))
        if key not in cache:
            cache[key] = transform(features[field], name, window)
        return cache[key]

    y = transformed(genome.y, genome.y_transform, genome.y_window)
    if genome.mode == "identity":
        return y
    x = transformed(genome.x, genome.x_transform, genome.x_window)
    if genome.mode == "if_else":
        third = features[genome.z].astype(float) if genome.z is not None else pd.Series(0.0, index=features.index)
        return apply_operator(genome.mode, y, x, third=third)
    return apply_operator(genome.mode, y, x, genome.mode_window or genome.y_window)


def random_genome(
    rng: random.Random,
    fields: list[str],
    transforms: list[str],
    windows: list[int],
    modes: list[str],
    threshold_modes: list[str] | None = None,
    down_quantiles: list[float] | None = None,
    up_quantiles: list[float] | None = None,
    lag_windows: dict[str, list[int]] | None = None,
) -> FactorGenome:
    mode = rng.choice(modes)
    threshold_mode = rng.choice(threshold_modes or ["fixed_zero"])
    y = rng.choice(fields)
    x = None if mode == "identity" else rng.choice(fields)
    if x == y and len(fields) > 1:
        x = rng.choice([field for field in fields if field != y])
    y_transform = rng.choice(transforms)
    x_transform = "identity" if x is None else rng.choice(transforms)
    genome = FactorGenome(
        y=y,
        x=x,
        y_transform=y_transform,
        x_transform=x_transform,
        y_window=rng.choice(allowed_windows(y_transform, windows, lag_windows)),
        x_window=rng.choice(allowed_windows(x_transform, windows, lag_windows)),
        mode=mode,
        mode_window=rng.choice(allowed_windows(mode, windows, lag_windows)),
        threshold_mode=threshold_mode,
        down_quantile=(
            rng.choice(down_quantiles) if threshold_mode != "fixed_zero" else 0.0
        ),
        up_quantile=(
            rng.choice(up_quantiles) if threshold_mode != "fixed_zero" else 0.0
        ),
        z=rng.choice(fields) if mode == "if_else" else None,
    )
    return _normalize_signal_thresholds(genome, down_quantiles, up_quantiles)


def crossover(
    rng: random.Random,
    left: FactorGenome,
    right: FactorGenome,
    windows: list[int] | None = None,
    lag_windows: dict[str, list[int]] | None = None,
) -> FactorGenome:
    values = {
        field: rng.choice((getattr(left, field), getattr(right, field)))
        for field in FactorGenome.__dataclass_fields__
    }
    if values["mode"] == "identity":
        values.update(x=None, x_transform="identity", x_window=1, z=None)
    elif values["x"] is None:
        values["x"] = right.x or left.x or values["y"]
    if values["mode"] != "if_else":
        values["z"] = None
    child = FactorGenome(**values)
    if windows is not None:
        child = _repair_windows(rng, child, windows, lag_windows)
    return _normalize_signal_thresholds(
        child,
        sorted({left.down_quantile, right.down_quantile}),
        sorted({left.up_quantile, right.up_quantile}),
    )


def mutate(
    rng: random.Random,
    genome: FactorGenome,
    fields: list[str],
    transforms: list[str],
    windows: list[int],
    modes: list[str],
    threshold_modes: list[str] | None = None,
    down_quantiles: list[float] | None = None,
    up_quantiles: list[float] | None = None,
    lag_windows: dict[str, list[int]] | None = None,
) -> FactorGenome:
    attributes = ["y", "x", "y_transform", "x_transform", "y_window", "x_window", "mode", "mode_window"]
    if genome.mode == "if_else":
        attributes.append("z")
    if threshold_modes and len(threshold_modes) > 1:
        attributes.append("threshold_mode")
    if (
        threshold_modes
        and {"train_quantile", "historical_quantile"}.intersection(threshold_modes)
        and down_quantiles
        and up_quantiles
    ):
        attributes.extend(["down_quantile", "up_quantile"])
    attribute = rng.choice(attributes)
    if attribute in {"y", "x", "z"}:
        value = rng.choice(fields)
    elif attribute in {"y_transform", "x_transform"}:
        value = rng.choice(transforms)
    elif attribute == "y_window":
        value = rng.choice(allowed_windows(genome.y_transform, windows, lag_windows))
    elif attribute == "x_window":
        value = rng.choice(allowed_windows(genome.x_transform, windows, lag_windows))
    elif attribute == "mode_window":
        value = rng.choice(allowed_windows(genome.mode, windows, lag_windows))
    elif attribute == "mode":
        value = rng.choice(modes)
    elif attribute == "threshold_mode":
        value = rng.choice(threshold_modes)
    elif attribute == "down_quantile":
        value = rng.choice(down_quantiles)
    else:
        value = rng.choice(up_quantiles)
    child = replace(genome, **{attribute: value})
    if child.mode == "identity":
        child = replace(child, x=None, x_transform="identity", x_window=1, z=None)
    elif child.x is None:
        x_transform = rng.choice(transforms)
        child = replace(child, x=rng.choice(fields), x_transform=x_transform)
    if child.mode != "if_else":
        child = replace(child, z=None)
    elif genome.mode != "if_else" and child.z is None:
        child = replace(child, z=rng.choice(fields))
    child = _repair_windows(rng, child, windows, lag_windows)
    return _normalize_signal_thresholds(child, down_quantiles, up_quantiles)
