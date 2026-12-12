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
class SRConfig:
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
    def mining(self) -> dict[str, Any]:
        return self.raw["mining"]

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


def validate_config(raw: dict[str, Any], path: str | Path) -> SRConfig:
    config_path = Path(path).resolve()
    required = {
        "project_name",
        "experiment",
        "data",
        "targets",
        "target_tenor",
        "target_kind",
        "classification",
        "periods",
        "mining",
        "operators",
    }
    missing = required.difference(raw)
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

    settings = raw["mining"]
    required_settings = {
        "windows",
        "beam_width_per_target",
        "max_pair_anchors",
        "decorrelation_threshold",
    }
    missing_settings = required_settings.difference(settings)
    if missing_settings:
        raise ValueError(f"mining is missing parameters: {sorted(missing_settings)}")
    if "random_seed" in settings and int(settings["random_seed"]) < 0:
        raise ValueError("mining.random_seed must be non-negative")
    templates = settings.get("factor_templates", {})
    if not isinstance(templates, dict):
        raise ValueError("mining.factor_templates must be a mapping")
    template_keys = {"enabled", "candidate_budget", "beam_family_quota", "include_cross_frequency"}
    if set(templates).difference(template_keys):
        raise ValueError("mining.factor_templates contains unsupported settings")
    if "enabled" in templates and not isinstance(templates["enabled"], bool):
        raise ValueError("mining.factor_templates.enabled must be boolean")
    if "include_cross_frequency" in templates and not isinstance(templates["include_cross_frequency"], bool):
        raise ValueError("mining.factor_templates.include_cross_frequency must be boolean")
    for name in ("candidate_budget", "beam_family_quota"):
        if name in templates and int(templates[name]) < 1:
            raise ValueError(f"mining.factor_templates.{name} must be positive")
    if not settings["windows"] or any(int(window) < 1 for window in settings["windows"]):
        raise ValueError("mining.windows must contain positive integers")
    for name in (
        "beam_width_per_target",
        "max_pair_anchors",
    ):
        if int(settings[name]) < 1:
            raise ValueError(f"mining.{name} must be positive")
    for name in ("decorrelation_threshold",):
        if not 0 <= float(settings[name]) <= 1:
            raise ValueError(f"mining.{name} must be in [0, 1]")
    threshold_policy = settings.get("signal_thresholds", {})
    if threshold_policy:
        method = threshold_policy.get("method")
        if method != "historical_quantile":
            raise ValueError("SR signal_thresholds.method must be historical_quantile")
        down = float(threshold_policy.get("down_quantile", 0.3))
        up = float(threshold_policy.get("up_quantile", 0.7))
        window = int(threshold_policy.get("history_window", 252))
        minimum = int(threshold_policy.get("min_history", 60))
        if not 0.0 < down < up < 1.0 or window < 2 or not 2 <= minimum < window:
            raise ValueError("Invalid SR historical quantile policy")

    from operators import validate_operator_config

    validate_operator_config(raw["operators"])
    return SRConfig(raw=raw, config_path=config_path)
