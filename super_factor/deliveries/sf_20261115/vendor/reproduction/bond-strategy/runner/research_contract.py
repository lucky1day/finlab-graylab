"""Versioned, train-frozen contract shared by the research entry points."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import yaml

from runner.factor_statistics import (BLOCK_BOOTSTRAP_VERSION, IC_STATISTICS_VERSION,
                                      MIN_BLOCK_COVERAGE, MIN_INFERENCE_BLOCKS)

UNIFIED_RESEARCH_CONTRACT = "unified-predictive-v8"
UNIFIED_SPLIT_CONTRACT = "realization_with_train_availability_v2"
PERIODIC_SEARCH_CONTRACT = "periodic-validation-v1"
ADMISSION_POLICY_VERSION = "test-annual-admission-v4"
TENORS = ("3y", "5y", "10y")
PERIOD_LABELS = {"train": "2022–2024", "oos": "2025", "monitor_2026": "2026"}


def statistics_policy_for_frequency(frequency: str) -> dict:
    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("Unsupported research frequency")
    return {"version": IC_STATISTICS_VERSION, "admission_policy_version": ADMISSION_POLICY_VERSION,
            "block_ic_ir_min": .5, "positive_block_ratio_min": .75,
            "valid_blocks_min": 4 if frequency == "monthly" else MIN_INFERENCE_BLOCKS,
            "block_coverage_min": MIN_BLOCK_COVERAGE, "hac_t_min": 0., "p_approx_max": .05,
            "hac_lags": {"daily": 10, "weekly": 3, "monthly": 1}[frequency],
            "hac_t_comparison": "strict_greater_than_bootstrap_critical_t_95",
            "bootstrap_method_version": BLOCK_BOOTSTRAP_VERSION,
            "bootstrap_block_length": {"daily": 10, "weekly": 4, "monthly": 2}[frequency],
            "bootstrap_sensitivity_block_length": {"daily": 20, "weekly": 8, "monthly": 3}[frequency],
            "bootstrap_replicates": 9999,
            "bootstrap_sensitivity_role": "diagnostic_only",
            "min_test_observations": {"daily": 100, "weekly": 40, "monthly": 18}[frequency],
            "inference_role": "pooled_test", "inference_period": "test",
            "p_reference": "paired_circular_block_bootstrap_t_approximation",
            "block_statistics_role": "diagnostic_only",
            "multiplicity_role": "diagnostic_only",
            "family_scope": "frozen_srgp_candidates_within_frequency_tenor"}


def statistics_gate_failures(metrics: dict, policy: dict) -> list[str]:
    import math
    failed = []
    def finite(value):
        return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    n, t = metrics.get("n_obs"), metrics.get("rank_regression_hac_t")
    critical = metrics.get("rank_block_bootstrap_critical_t_95")
    if not finite(n) or n < policy["min_test_observations"]:
        failed.append("n_obs")
    if not finite(t) or t <= 0:
        failed.append("rank_regression_hac_t")
    if not finite(critical) or critical < 0 or (finite(t) and t <= critical):
        failed.append("rank_block_bootstrap_critical_t_95")
    value = metrics.get("rank_block_bootstrap_p_approx")
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 0 <= value <= policy["p_approx_max"]):
        failed.append("rank_block_bootstrap_p_approx")
    return failed


def legacy_research_periods() -> dict:
    """Original frozen v8 periods; never reinterpret existing source artifacts."""
    return {"train_start": "2023-01-01", "train_end": "2024-12-31",
            "validation_start": "2024-01-01", "validation_end": "2024-12-31",
            "oos_start": "2025-01-01", "oos_end": "2025-12-31",
            "monitor_start": "2026-01-01", "monitor_end": "latest",
            "test_start": "2023-01-01", "test_end": "latest"}


def research_periods() -> dict:
    """New searches fit only 2022–2024; all post-2024 labels belong to Test."""
    return {**legacy_research_periods(), "train_start": "2022-01-01",
            "test_start": "2025-01-01"}


def periodic_search_periods() -> dict:
    """Legacy disjoint search/validation periods retained for frozen replay only."""
    return {**legacy_research_periods(), "train_start": "2018-01-01", "train_end": "2022-12-31",
            "validation_start": "2023-01-01", "validation_end": "2024-12-31",
            "test_start": "2018-01-01"}


def research_windows(periods: dict, cutoff: str) -> dict[str, tuple[str, str]]:
    """Resolve frozen period boundaries against the latest realized observation."""
    return {name: (periods[f"{prefix}_start"],
                   cutoff if periods[f"{prefix}_end"] == "latest" else periods[f"{prefix}_end"])
            for name, prefix in (("train", "train"), ("validation", "validation"),
                                 ("oos", "oos"), ("monitor_2026", "monitor"), ("test", "test"))}


def policy_for_frequency(frequency: str) -> dict:
    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("Unsupported research frequency")
    minimum = {"daily": (100, 100, 60), "weekly": (80, 40, 20),
               "monthly": (18, 10, 6)}[frequency]
    return {"version": UNIFIED_RESEARCH_CONTRACT, "admission_policy_version": ADMISSION_POLICY_VERSION,
            "ordinary_admission_role": "annual_test_only", "ic_min": .08,
            "directional_accuracy_min": .52,
            "coverage_min": .70 if frequency == "daily" else .80,
            "coverage_inclusive": frequency != "daily",
            "trade_rate_min": .50, "direction_balance_min": .20,
            "max_abs_train_aligned_score_correlation": .90,
            "min_observations": dict(zip(PERIOD_LABELS, minimum)),
            "ic_stability_window": {"daily": 60, "weekly": 13, "monthly": 6}[frequency],
            "test_role": "pooled_post_training_test",
            "non_admission_compatibility_keys": ["coverage_min", "coverage_inclusive", "direction_balance_min",
                "max_abs_train_aligned_score_correlation", "min_observations"],
            "selection_period": "train",
            "curated_periods": {"test": "2025–latest"}, "ordinary_periods": "each_test_calendar_year"}


def gate_failures(metrics: dict, policy: dict, period: str) -> list[str]:
    import math
    failed = []
    for name, minimum in (("ic", policy["ic_min"]),
                          ("directional_accuracy", policy["directional_accuracy_min"]),
                          ("trade_rate", policy["trade_rate_min"])):
        value = metrics.get(name)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or (value < minimum if name == "directional_accuracy" else value <= minimum)):
            failed.append(name)
    return failed



def build_periodic_research_config(frequency: str, method: str, tenor: str, root: Path) -> tuple[dict, dict, Path]:
    """Return isolated project/parameter copies for the four research methods."""
    if frequency not in {"weekly", "monthly"} or tenor not in TENORS:
        raise ValueError("Periodic research needs weekly/monthly and 3y/5y/10y")
    method = method.upper()
    service_name = "weekly_close_service.yaml" if frequency == "weekly" else "monthly_mid_close_service.yaml"
    service = yaml.safe_load((root / "config" / service_name).read_text(encoding="utf-8"))
    if method not in service["parameters"]:
        raise ValueError("Unsupported periodic research method")
    project_path = root / "config" / service["project"]
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project.update(period_contract=UNIFIED_RESEARCH_CONTRACT, split_contract=UNIFIED_SPLIT_CONTRACT,
                   test_overlaps_train=False, test_independent=True,
                   admission_policy_version=ADMISSION_POLICY_VERSION, periods=research_periods())
    project["targets"] = {name: project["targets"][name] for name in TENORS}
    project["data"]["data_dir"] = str(root / "data")
    parameters = deepcopy(service["parameters"][method])
    parameters["target_tenor"] = tenor
    if method in {"GP", "SR"}:
        settings = parameters.setdefault("evolution" if method == "GP" else "mining", {})
        if frequency == "monthly":
            settings["windows"] = list(dict.fromkeys([*settings.get("windows", []), 60, 120, 240]))
        if method == "SR":
            settings["max_complexity"] = 7 if frequency == "weekly" else 5
        else:
            settings.update(unique_candidate_budget=720, parent_count=40, max_generation_attempts=2400)
    parameters.setdefault("data", {})["max_raw_dependencies"] = 5
    policy = policy_for_frequency(frequency)
    parameters.setdefault("sampling", {}).update(min_train_observations=policy["min_observations"]["train"],
        min_oos_observations=2)
    parameters.setdefault("mining", {})["decorrelation_threshold"] = .90
    return project, parameters, project_path
