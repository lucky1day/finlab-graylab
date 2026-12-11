from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


SUPPORTED_TENORS = ("1y", "3y", "5y", "7y", "10y")


@dataclass(frozen=True)
class Periods:
    train_start: str
    train_end: str
    validation_start: str
    validation_end: str
    oos_start: str
    oos_end: str
    monitor_start: str = "2026-01-01"
    monitor_end: str = "latest"
    test_start: str = "2023-01-01"
    test_end: str = "latest"


@dataclass(frozen=True)
class GPConfig:
    raw: dict[str, Any]
    config_path: Path

    @property
    def data(self) -> dict[str, Any]:
        return self.raw["data"]

    @property
    def targets(self) -> dict[str, str]:
        return self.raw["targets"]

    @property
    def target_tenor(self) -> str:
        return str(self.raw["target_tenor"]).lower()

    @property
    def selected_target(self) -> dict[str, str]:
        return {self.target_tenor: self.targets[self.target_tenor]}

    @property
    def periods(self) -> Periods:
        return Periods(**self.raw["periods"])

    @property
    def evolution(self) -> dict[str, Any]:
        return self.raw["evolution"]

    @property
    def operators(self) -> dict[str, Any]:
        return self.raw["operators"]

    @property
    def target_kind(self) -> str:
        return str(self.raw.get("target_kind", "yield"))

    @property
    def target_horizon(self) -> int:
        return int(self.raw.get("target_horizon", 1))

    @property
    def classification(self) -> dict[str, Any]:
        return self.raw["classification"]


def validate_config(raw: dict[str, Any], path: str | Path) -> GPConfig:
    config_path = Path(path).resolve()
    missing = {
        "project_name",
        "experiment",
        "data",
        "targets",
        "target_tenor",
        "target_kind",
        "classification",
        "periods",
        "evolution",
        "operators",
    }.difference(raw)
    if missing:
        raise ValueError(f"Missing config sections: {sorted(missing)}")
    if "data_dir" not in raw["data"]:
        raise ValueError("data.data_dir is required and is resolved relative to the config file")
    required_tenors = ("3y", "5y", "10y") if raw.get("period_contract") == "unified-predictive-v8" else SUPPORTED_TENORS
    missing_tenors = set(required_tenors).difference(raw["targets"])
    if missing_tenors:
        raise ValueError(f"targets is missing tenor mappings: {sorted(missing_tenors)}")
    target_tenor = str(raw["target_tenor"]).lower()
    if target_tenor not in raw["targets"]:
        raise ValueError(f"target_tenor must be one of {sorted(raw['targets'])}")
    if str(raw["target_kind"]).lower() not in {"yield", "price"}:
        raise ValueError("target_kind must be 'yield' or 'price'")
    if str(raw["target_kind"]).lower() != "yield":
        raise ValueError(
            "the bond-price direction proxy currently requires target_kind='yield'"
        )
    from runner.runtime import validate_classification_config

    from runner.bond_data import normalize_target_horizon

    normalize_target_horizon(raw.get("target_horizon", 1))
    validate_classification_config(
        raw["classification"], raw.get("target_horizon", 1)
    )
    if float(raw["data"].get("min_train_coverage", 0)) <= 0 or float(
        raw["data"].get("min_train_coverage", 0)
    ) > 1:
        raise ValueError("data.min_train_coverage must be in (0, 1]")
    if int(raw["data"].get("max_raw_features", 0)) < 1:
        raise ValueError("data.max_raw_features must be positive")
    max_raw_dependencies = int(raw["data"].get("max_raw_dependencies", 5))
    if not 1 <= max_raw_dependencies <= 5:
        raise ValueError("data.max_raw_dependencies must be between 1 and 5")
    settings = raw["evolution"]
    templates = settings.get("factor_templates", {})
    if not isinstance(templates, dict):
        raise ValueError("evolution.factor_templates must be a mapping")
    template_keys = {"enabled", "candidate_budget", "seed_count", "beam_family_quota", "include_cross_frequency"}
    if set(templates).difference(template_keys):
        raise ValueError("evolution.factor_templates contains unsupported settings")
    if "enabled" in templates and not isinstance(templates["enabled"], bool):
        raise ValueError("evolution.factor_templates.enabled must be boolean")
    if "include_cross_frequency" in templates and not isinstance(templates["include_cross_frequency"], bool):
        raise ValueError("evolution.factor_templates.include_cross_frequency must be boolean")
    for name in ("candidate_budget", "seed_count", "beam_family_quota"):
        if name in templates and int(templates[name]) < 1:
            raise ValueError(f"evolution.factor_templates.{name} must be positive")

    required_settings = {
        "population_size",
        "generations",
        "crossover_probability",
        "mutation_probability",
        "elite_count",
        "windows",
        "random_seed",
    }
    missing_settings = required_settings.difference(settings)
    if missing_settings:
        raise ValueError(f"evolution is missing parameters: {sorted(missing_settings)}")
    if int(settings["population_size"]) < 2 or int(settings["generations"]) < 1:
        raise ValueError("population_size must be at least 2 and generations must be positive")
    if not 1 <= int(settings["elite_count"]) <= int(settings["population_size"]):
        raise ValueError("elite_count must be between 1 and population_size")
    for name in ("crossover_probability", "mutation_probability"):
        if not 0 <= float(settings[name]) <= 1:
            raise ValueError(f"evolution.{name} must be in [0, 1]")
    if not settings["windows"] or any(int(window) < 1 for window in settings["windows"]):
        raise ValueError("evolution.windows must contain positive integers")
    if not 0.0 <= float(settings.get("selection_decorrelation_threshold", 0.95)) <= 1.0:
        raise ValueError("evolution.selection_decorrelation_threshold must be in [0, 1]")

    threshold_settings = settings.get("signal_thresholds", {})
    threshold_modes = list(threshold_settings.get("modes", ["fixed_zero"]))
    if not threshold_modes or not set(threshold_modes).issubset(
        {"fixed_zero", "train_quantile", "historical_quantile"}
    ):
        raise ValueError(
            "evolution.signal_thresholds.modes contains an unsupported mode"
        )
    if {"train_quantile", "historical_quantile"}.intersection(threshold_modes):
        down_quantiles = [
            float(value) for value in threshold_settings.get("down_quantiles", [])
        ]
        up_quantiles = [
            float(value) for value in threshold_settings.get("up_quantiles", [])
        ]
        if not down_quantiles or not up_quantiles:
            raise ValueError(
                "quantile mode requires down_quantiles and up_quantiles"
            )
        if any(not 0.0 < value < 1.0 for value in [*down_quantiles, *up_quantiles]):
            raise ValueError("GP signal threshold quantiles must be in (0, 1)")
        if not any(down < up for down in down_quantiles for up in up_quantiles):
            raise ValueError("GP signal thresholds require at least one down < up pair")
    if "historical_quantile" in threshold_modes:
        history_window = int(threshold_settings.get("history_window", 252))
        min_history = int(threshold_settings.get("min_history", 60))
        if history_window < 2 or not 2 <= min_history < history_window:
            raise ValueError("historical quantile history window must exceed min_history >= 2")

    lamarck = settings.get("lamarck", {})
    if bool(lamarck.get("enabled", False)):
        if not 0.0 < float(lamarck.get("candidate_fraction", 0.0)) <= 1.0:
            raise ValueError("evolution.lamarck.candidate_fraction must be in (0, 1]")
        for name in ("max_candidates", "neighbors_per_candidate", "minimum_segment_observations"):
            if int(lamarck.get(name, 0)) <= 0:
                raise ValueError(f"evolution.lamarck.{name} must be positive")
        if not 0.0 < float(lamarck.get("validation_fraction", 0.0)) < 0.5:
            raise ValueError("evolution.lamarck.validation_fraction must be in (0, 0.5)")
        if float(lamarck.get("minimum_objective_improvement", -1.0)) < 0.0:
            raise ValueError(
                "evolution.lamarck.minimum_objective_improvement must be non-negative"
            )
    from operators import OPERATOR_REGISTRY, validate_operator_config

    validate_operator_config(raw["operators"])
    rolling_modes = any(
        OPERATOR_REGISTRY[name].uses_window for name in raw["operators"]["binary"]
    )
    if (raw["operators"]["rolling"] or rolling_modes) and not any(
        int(window) >= 3 for window in settings["windows"]
    ):
        raise ValueError("GP rolling operators require an evolution window of at least 3")
    return GPConfig(raw=raw, config_path=config_path)
