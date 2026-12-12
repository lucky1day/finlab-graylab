from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import numpy as np
import pandas as pd
import yaml

from bond_factor_library import curated as daily_curated_policy
from runner.comparison_signals import COMPARISON_METHODS, apply_comparison_signal, comparison_score, validate_comparison_rule
from runner.factor_statistics import IC_STATISTICS_VERSION
from runner.stability import realized_ic_stability


ROOT = Path(__file__).resolve().parents[1]
PROJECT_CONFIG_PATH = ROOT / "config" / "project.json"
PARAMETER_PATHS = {
    "GP": ROOT / "config" / "GP_parameter.yaml",
    "SR": ROOT / "config" / "SR_parameter.yaml",
    "QA": ROOT / "config" / "QA_parameter.yaml",
}
RESULT_DIRS = {
    "GP": ROOT / "results" / "gp",
    "SR": ROOT / "results" / "sr",
    "QA": ROOT / "results" / "quantaalpha",
}
LOG_DIRS = {
    "GP": ROOT / "logs" / "gp",
    "SR": ROOT / "logs" / "sr",
    "QA": ROOT / "logs" / "quantaalpha",
}
CLASS_LABELS = (-1, 0, 1)
TASK_NAME = "t1_bond_price_direction_proxy_zero_sign_3class"
PUBLIC_METRICS = (
    "ic",
    "auc",
    "directional_accuracy",
    "trade_rate",
)
SEARCH_TRAIN_GATE = {
    "ic_min": 0.08,
    "directional_accuracy_min": 0.52,
    "trade_rate_min_exclusive": 0.50,
    "coverage_min_exclusive": 0.70,
    "direction_balance_min": 0.20,
}
CURATED_TEST_GATE = {**SEARCH_TRAIN_GATE, "directional_accuracy_min": 0.55}
UNIFIED_PREDICTIVE_CONTRACT = "unified-predictive-v8"
UNIFIED_GATE = {**SEARCH_TRAIN_GATE, "directional_accuracy_min": 0.52}
DAILY_T5_CONTRACT = "daily-t5-three-period-v1"
DAILY_T5_GATE = {
    "ic_min": daily_curated_policy.IC_MIN,
    "directional_accuracy_min": daily_curated_policy.DIRECTIONAL_ACCURACY_MIN,
    "trade_rate_min_exclusive": daily_curated_policy.TRADE_RATE_MIN,
    "coverage_min_exclusive": daily_curated_policy.COVERAGE_MIN,
    "direction_balance_min": daily_curated_policy.DIRECTION_BALANCE_MIN,
}
DAILY_T5_PERIODS = {
    "train": ("2023-01-01", "2024-12-31"),
    "oos": ("2025-01-01", "2025-12-31"),
    "monitor_2026": ("2026-01-01", "latest"),
}
DAILY_V7_GATE = {
    "ic_min": 0.10,
    "directional_accuracy_min": 0.55,
    "coverage_min": 0.80,
    "trade_rate_min_exclusive": 0.50,
    "direction_balance_min": 0.20,
    "min_observations": 100,
}
MetricEvaluator = Callable[
    [pd.Series, pd.Series, dict[str, Any], pd.Series | None],
    dict[str, Any],
]

_PARAMETER_SECTIONS = {
    "GP": {"target_tenor", "data", "evolution", "operators"},
    "SR": {"target_tenor", "data", "mining", "operators"},
    "QA": {
        "data",
        "direction_count",
        "factors_per_direction",
        "evolution_rounds",
        "max_expression_depth",
    },
}
_PARAMETER_DATA_KEYS = {
    "GP": {
        "use_weekly",
        "use_monthly",
        "min_train_coverage",
        "max_raw_features",
        "max_raw_dependencies",
    },
    "SR": {
        "use_weekly",
        "use_monthly",
        "min_train_coverage",
        "max_raw_features",
        "max_raw_dependencies",
    },
    "QA": {
        "use_weekly",
        "use_monthly",
        "min_train_coverage",
        "max_raw_features",
        "max_raw_dependencies",
    },
}
_PARAMETER_DATA_REQUIRED_KEYS = {
    method: set(keys).difference({"max_raw_dependencies"})
    for method, keys in _PARAMETER_DATA_KEYS.items()
}


def _paired(signal: pd.Series, target: pd.Series) -> pd.DataFrame:
    return (
        pd.concat({"signal": signal, "target": target}, axis=1)
        .replace([np.inf, -np.inf], np.nan)
        .dropna()
    )


def _pearson(left: pd.Series, right: pd.Series) -> float:
    if len(left) < 3 or left.nunique() < 2 or right.nunique() < 2:
        return np.nan
    return float(left.corr(right))


def _binary_auc(signal: pd.Series, target: pd.Series) -> float:
    """Return ROC AUC for up versus down targets, excluding flat targets."""
    frame = _paired(signal, target)
    frame = frame.loc[frame["target"] != 0]
    if frame.empty:
        return np.nan
    positive = frame["target"] > 0
    positive_count = int(positive.sum())
    negative_count = int((~positive).sum())
    if positive_count == 0 or negative_count == 0:
        return np.nan
    ranks = frame["signal"].rank(method="average")
    rank_sum = float(ranks.loc[positive].sum())
    return float(
        (
            rank_sum
            - positive_count * (positive_count + 1) / 2
        )
        / (positive_count * negative_count)
    )


def task_name_for_horizon(target_horizon: object = 1) -> str:
    from runner.bond_data import normalize_target_horizon

    horizon = normalize_target_horizon(target_horizon)
    return f"t{horizon}_bond_price_direction_proxy_zero_sign_3class"


def project_with_target_horizon(
    project: dict[str, Any],
    target_horizon: object,
) -> dict[str, Any]:
    """Return a project snapshot whose task metadata matches its horizon."""
    from runner.bond_data import horizon_tag, normalize_target_horizon

    horizon = normalize_target_horizon(target_horizon)
    result = copy.deepcopy(project)
    result["target_horizon"] = horizon
    classification = result.setdefault("classification", {})
    classification["task"] = task_name_for_horizon(horizon)
    tag = horizon_tag(horizon)
    classification["direction_classes"] = {
        "-1": f"{tag} bond price direction is down",
        "0": f"{tag} bond price direction is exactly flat",
        "1": f"{tag} bond price direction is up",
    }
    return result


def validate_classification_config(
    config: dict[str, Any],
    target_horizon: object = 1,
) -> None:
    """Validate the fixed zero-sign direction task."""
    required = {"task", "direction_classes", "bond_action_map"}
    missing = required.difference(config)
    if missing:
        raise ValueError(f"classification is missing keys: {sorted(missing)}")
    expected_task = task_name_for_horizon(target_horizon)
    if str(config["task"]) != expected_task:
        raise ValueError(f"classification.task must be {expected_task}")
    expected = {"-1", "0", "1"}
    if set(map(str, config["direction_classes"])) != expected:
        raise ValueError("classification.direction_classes must define -1, 0 and 1")
    if set(map(str, config["bond_action_map"])) != expected:
        raise ValueError("classification.bond_action_map must define -1, 0 and 1")


def build_direction_target(target: pd.Series) -> pd.Series:
    """Map the configured-horizon bond-price direction proxy to down, flat, or up."""
    numeric = pd.to_numeric(target, errors="coerce").astype(float)
    valid = numeric.notna() & np.isfinite(numeric)
    labels = pd.Series(np.nan, index=target.index, dtype=float, name="direction")
    labels.loc[valid] = np.sign(numeric.loc[valid])
    return labels


def apply_signal_rule(
    signal: pd.Series,
    signal_rule: dict[str, Any],
    *,
    reference: pd.Series | None = None,
    signal_unit: str | None = None,
    reference_unit: str | None = None,
) -> pd.Series:
    """Convert factor values to directions using only information available at each date."""
    prediction = pd.Series(np.nan, index=signal.index, dtype=float, name="direction")
    if not signal_rule.get("valid", False):
        return prediction
    policy = signal_rule.get("threshold_policy", {})
    if policy.get("method") in COMPARISON_METHODS:
        comparison_rule = dict(policy)
        reference_expression = comparison_rule.pop("reference_expression", None)
        if reference_expression is not None and (policy["method"] == "self_quantile" or not isinstance(reference_expression, dict)):
            raise ValueError("reference_expression requires a reference comparison and an AST object")
        signal_unit = signal_unit if signal_unit is not None else comparison_rule.pop("signal_unit", None)
        reference_unit = reference_unit if reference_unit is not None else comparison_rule.pop("reference_unit", None)
        comparison_rule.pop("signal_unit", None)
        comparison_rule.pop("reference_unit", None)
        if "orientation" in comparison_rule and "orientation" in signal_rule:
            if comparison_rule["orientation"] != signal_rule["orientation"]:
                raise ValueError("conflicting signal orientations")
        comparison_rule["orientation"] = signal_rule.get("orientation", comparison_rule.get("orientation", 1))
        return apply_comparison_signal(
            signal, comparison_rule, reference=reference,
            left_unit=signal_unit, reference_unit=reference_unit,
        )
    numeric = pd.to_numeric(signal, errors="coerce").astype(float)
    valid = numeric.notna() & np.isfinite(numeric)
    numeric = numeric * float(signal_rule.get("orientation", 1.0))
    if policy.get("method") == "historical_quantile":
        window = int(policy["history_window"])
        min_history = int(policy["min_history"])
        past = numeric.rolling(window, min_periods=min_history)
        cut_down = past.quantile(float(policy["down_quantile"])).shift(1)
        cut_up = past.quantile(float(policy["up_quantile"])).shift(1)
        ready = valid & cut_down.notna() & cut_up.notna() & (cut_down < cut_up)
        prediction.loc[ready] = 0.0
        prediction.loc[ready & (numeric < cut_down)] = -1.0
        prediction.loc[ready & (numeric > cut_up)] = 1.0
        return prediction
    cut_down = float(signal_rule.get("cut_down", 0.0))
    cut_up = float(signal_rule.get("cut_up", 0.0))
    if not np.isfinite([cut_down, cut_up]).all() or cut_down > cut_up:
        return prediction
    prediction.loc[valid] = 0.0
    prediction.loc[valid & (numeric < cut_down)] = -1.0
    prediction.loc[valid & (numeric > cut_up)] = 1.0
    return prediction


def _direction_diagnostics(
    actual: np.ndarray,
    predicted: np.ndarray,
) -> dict[str, Any]:
    labels = np.asarray(CLASS_LABELS, dtype=int)
    actual = np.asarray(actual, dtype=int)
    predicted = np.asarray(predicted, dtype=int)
    matrix = np.zeros((len(labels), len(labels)), dtype=int)
    for row, actual_label in enumerate(labels):
        for column, predicted_label in enumerate(labels):
            matrix[row, column] = int(
                np.sum((actual == actual_label) & (predicted == predicted_label))
            )

    total = int(matrix.sum())
    support = {str(int(label)): int(matrix[i, :].sum()) for i, label in enumerate(labels)}
    prediction_distribution = {
        str(int(label)): (
            float(matrix[:, i].sum() / total) if total else np.nan
        )
        for i, label in enumerate(labels)
    }
    return {
        "class_support": support,
        "prediction_distribution": prediction_distribution,
        "confusion_matrix": {
            "labels": list(CLASS_LABELS),
            "values": matrix.tolist(),
        },
    }


def _candidate_passes_gate(metrics: dict[str, Any], gate: dict[str, float]) -> bool:
    try:
        ic = float(metrics["ic"])
        accuracy = float(metrics["directional_accuracy"])
        trade_rate = float(metrics["trade_rate"])
        coverage = float(metrics["coverage"])
        balance = float(metrics["direction_balance"])
    except (KeyError, TypeError, ValueError):
        return False
    return bool(
        np.isfinite([ic, accuracy, trade_rate, coverage, balance]).all()
        and ic >= gate["ic_min"]
        and accuracy >= gate["directional_accuracy_min"]
        and trade_rate > gate["trade_rate_min_exclusive"]
        and coverage > gate["coverage_min_exclusive"]
        and balance >= gate["direction_balance_min"]
    )


def train_candidate_passes(metrics: dict[str, Any]) -> bool:
    """Training search gate, applied without Test observations."""
    if not isinstance(metrics, dict):
        return False
    try:
        oriented = {**metrics, "ic": abs(float(metrics["ic"]))}
    except (KeyError, TypeError, ValueError):
        return False
    return _candidate_passes_gate(oriented, SEARCH_TRAIN_GATE)


def test_candidate_passes(metrics: dict[str, Any]) -> bool:
    """Post-selection Test gate with the 55% direction accuracy threshold."""
    return _candidate_passes_gate(metrics, CURATED_TEST_GATE)


def unified_gate_failures(metrics: dict[str, Any], *, min_observations: int = 0) -> list[str]:
    """Ordinary admission uses only the three annual Test thresholds.

    ``min_observations`` remains accepted for callers with frozen configurations;
    sample sufficiency for statistical selection is handled separately.
    """
    failures = []
    for name, minimum in (("aligned_ic", .08), ("directional_accuracy", .52), ("trade_rate", .50)):
        value = metrics.get(name)
        if (isinstance(value, bool) or not isinstance(value, (int, float, np.number))
                or not np.isfinite(value)
                or (value < minimum if name == "directional_accuracy" else value <= minimum)):
            failures.append(name)
    return failures


def unified_candidate_passes(metrics: dict[str, Any], *, min_observations: int = 0) -> bool:
    return isinstance(metrics, dict) and not unified_gate_failures(metrics, min_observations=min_observations)


def train_score_available(score: pd.Series, *, minimum: int = 3) -> bool:
    valid = pd.to_numeric(score, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
    return len(valid) >= minimum and valid.nunique() >= 2


def train_correlation_rejects(left: pd.Series, right: pd.Series, threshold: float = .90,
                             *, minimum: int = 3) -> bool:
    """Require a finite, sufficiently overlapping train correlation below the ceiling."""
    pair = _paired(left, right)
    if (len(pair) < minimum or pair["signal"].nunique() < 2 or pair["target"].nunique() < 2):
        return True
    correlation = float(pair["signal"].corr(pair["target"], method="spearman"))
    return not np.isfinite(correlation) or abs(correlation) >= threshold


def unified_split_masks(index: pd.DatetimeIndex, config: object) -> dict[str, pd.Series]:
    """Use explicit frozen boundaries and assign labels by realization date.

    Legacy full-history Test may overlap Train. New post-2024 Test also waits
    until all labels used to fit the frozen factor have become available.
    """
    from runner.bond_data import date_mask
    from runner.research_contract import legacy_research_periods, research_periods
    raw = getattr(config, "raw", {})
    frozen = raw.get("periods") if isinstance(raw, dict) else None
    if frozen is None and not hasattr(config, "raw"):
        frozen = getattr(config, "periods", None)
    if frozen is None:
        frozen = {}
    elif not isinstance(frozen, dict):
        frozen = vars(frozen)
    defaults = (research_periods() if not frozen or frozen.get("train_start") == "2022-01-01"
                else legacy_research_periods())
    periods = {**defaults, **frozen}
    horizon = getattr(config, "target_horizon", 5)
    train = date_mask(index, periods["train_start"], periods["train_end"], horizon)
    test_fit = train if pd.Timestamp(periods["test_start"]) > pd.Timestamp(periods["train_end"]) else None
    return {"train": train,
            "oos": date_mask(index, periods["oos_start"], periods["oos_end"], horizon, fit_mask=train),
            "monitor_2026": date_mask(index, periods["monitor_start"], periods["monitor_end"], horizon, fit_mask=train),
            "test": date_mask(index, periods["test_start"], periods["test_end"], horizon, fit_mask=test_fit)}


def daily_t5_gate_failures(metrics: dict[str, Any]) -> list[str]:
    """Use exactly the daily curated-library thresholds for each review period."""
    checks = (
        ("ic", DAILY_T5_GATE["ic_min"], True),
        ("directional_accuracy", DAILY_T5_GATE["directional_accuracy_min"], True),
        ("coverage", DAILY_T5_GATE["coverage_min_exclusive"], False),
        ("trade_rate", DAILY_T5_GATE["trade_rate_min_exclusive"], False),
        ("direction_balance", DAILY_T5_GATE["direction_balance_min"], True),
    )
    failures = []
    for name, minimum, inclusive in checks:
        try:
            value = float(metrics[name])
        except (KeyError, TypeError, ValueError, OverflowError):
            failures.append(name)
            continue
        if not np.isfinite(value) or (value < minimum if inclusive else value <= minimum):
            failures.append(name)
    return failures


def daily_t5_candidate_passes(metrics: dict[str, Any]) -> bool:
    return not daily_t5_gate_failures(metrics)


def daily_t5_split_masks(index: pd.DatetimeIndex, config: object) -> dict[str, pd.Series]:
    """Freeze 2023–2024 training, then review the curated library's three periods."""
    from runner.bond_data import date_mask

    raw = getattr(config, "raw", config)
    periods = raw.get("periods") or {}
    expected = {
        "train_start": DAILY_T5_PERIODS["train"][0],
        "train_end": DAILY_T5_PERIODS["train"][1],
        "oos_start": DAILY_T5_PERIODS["oos"][0],
        "oos_end": DAILY_T5_PERIODS["oos"][1],
    }
    if raw.get("target_horizon") != 5 or any(periods.get(k) != v for k, v in expected.items()):
        raise ValueError("daily T+5 requires train 2023–2024 and curated review in 2025/2026")
    train = date_mask(index, *DAILY_T5_PERIODS["train"], target_horizon=5)
    return {
        "train": train,
        **{name: date_mask(index, start, end, target_horizon=5, fit_mask=train)
           for name, (start, end) in DAILY_T5_PERIODS.items() if name != "train"},
    }


def daily_v7_gate_failures(metrics: dict[str, Any]) -> list[str]:
    """Strict v7 daily gate used only for final train freeze and overlapping test."""
    if not isinstance(metrics, dict):
        return ["metrics"]
    failures = []
    try:
        effective = int(metrics["directional_n_obs"])
    except (KeyError, TypeError, ValueError, OverflowError):
        effective = 0
    if effective < DAILY_V7_GATE["min_observations"]:
        failures.append("directional_n_obs")
    checks = (
        ("ic", DAILY_V7_GATE["ic_min"], True),
        ("directional_accuracy", DAILY_V7_GATE["directional_accuracy_min"], True),
        ("coverage", DAILY_V7_GATE["coverage_min"], True),
        ("trade_rate", DAILY_V7_GATE["trade_rate_min_exclusive"], False),
        ("direction_balance", DAILY_V7_GATE["direction_balance_min"], True),
    )
    for name, minimum, inclusive in checks:
        try:
            value = float(metrics[name])
        except (KeyError, TypeError, ValueError, OverflowError):
            failures.append(name)
            continue
        if not np.isfinite(value) or (value < minimum if inclusive else value <= minimum):
            failures.append(name)
    return failures


def daily_v7_candidate_passes(metrics: dict[str, Any]) -> bool:
    """Use the curated daily v7 policy without changing legacy search gates."""
    return not daily_v7_gate_failures(metrics)


def _invalid_signal_rule(
    reason: str,
    n_obs: int,
    class_support: dict[str, int] | None = None,
    target_horizon: int = 1,
) -> dict[str, Any]:
    return {
        "valid": False,
        "task": task_name_for_horizon(target_horizon),
        "fit_period": "not_applicable",
        "fit_method": "fixed_zero_sign",
        "orientation": 1.0,
        "cut_down": 0.0,
        "cut_up": 0.0,
        "direction_to_bond_action": {
            "-1": {"action_signal": -1, "action": "SELL_OR_REDUCE_DURATION"},
            "0": {"action_signal": 0, "action": "FLAT"},
            "1": {"action_signal": 1, "action": "BUY_OR_ADD_DURATION"},
        },
        "fit_n_obs": int(n_obs),
        "fit_class_support": class_support or {},
        "fit_score": np.nan,
        "fit_metrics": {},
        "invalid_reason": reason,
    }


def fit_signal_rule(
    signal: pd.Series,
    target: pd.Series,
    target_horizon: int = 1,
    threshold_policy: dict[str, Any] | None = None,
    *,
    reference: pd.Series | None = None,
    signal_unit: str | None = None,
    reference_unit: str | None = None,
    orientation_metric: str = "pearson",
) -> dict[str, Any]:
    """Fit direction on train data; historical cutoffs use only preceding signals."""
    if orientation_metric not in {"pearson", "spearman"}:
        raise ValueError("orientation_metric must be pearson or spearman")
    frame = _paired(signal, target)
    classes = build_direction_target(frame["target"])
    frame = frame.assign(actual=classes).dropna()
    support = {
        str(label): int((frame["actual"] == label).sum()) for label in CLASS_LABELS
    }
    if frame.empty:
        return _invalid_signal_rule(
            "no_paired_training_observations",
            len(frame),
            support,
            target_horizon,
        )
    policy = dict(threshold_policy or {})
    method = str(policy.get("method", "fixed_zero"))
    if method in COMPARISON_METHODS:
        comparison_rule = dict(policy)
        reference_expression = comparison_rule.pop("reference_expression", None)
        signal_unit = signal_unit if signal_unit is not None else comparison_rule.pop("signal_unit", None)
        reference_unit = reference_unit if reference_unit is not None else comparison_rule.pop("reference_unit", None)
        comparison_rule.pop("signal_unit", None)
        comparison_rule.pop("reference_unit", None)
        if reference_expression is not None:
            if method == "self_quantile" or not isinstance(reference_expression, dict):
                raise ValueError("reference_expression requires a reference comparison and an AST object")
        validate_comparison_rule(comparison_rule)
        comparison_rule["orientation"] = 1
        aligned = comparison_score(signal, comparison_rule, reference=reference,
                                   left_unit=signal_unit, reference_unit=reference_unit)
        fitting = _paired(aligned, target)
        fitting_classes = build_direction_target(fitting["target"])
        fitting_support = {str(label): int((fitting_classes == label).sum()) for label in CLASS_LABELS}
        correlation = _pearson(
            fitting["signal"].rank() if orientation_metric == "spearman" else fitting["signal"],
            fitting["target"].rank() if orientation_metric == "spearman" else fitting["target"],
        )
        if not np.isfinite(correlation):
            return _invalid_signal_rule("undefined_training_comparison_ic", len(fitting), fitting_support, target_horizon)
        orientation = float(policy.get("orientation", -1 if correlation < 0 else 1))
        fitted = _invalid_signal_rule("", len(fitting), fitting_support, target_horizon)
        fitted.update({
            "valid": True, "fit_period": "train_orientation_past_inputs_only",
            "fit_method": f"{method}_comparison", "orientation": orientation,
            "cut_down": policy.get("down_quantile", 0.0),
            "cut_up": policy.get("up_quantile", 0.0),
            "threshold_policy": {key: value for key, value in policy.items() if key != "orientation"},
            "invalid_reason": None,
        })
        if method in {"reference_value", "reference_quantile"}:
            fitted["threshold_policy"].update(signal_unit=signal_unit, reference_unit=reference_unit)
        return fitted
    if method == "fixed_zero":
        cut_down = 0.0
        cut_up = 0.0
        fit_method = "fixed_zero_sign"
        fit_period = "not_applicable"
        down_quantile = None
        up_quantile = None
    elif method == "train_quantile":
        down_quantile = float(policy.get("down_quantile", np.nan))
        up_quantile = float(policy.get("up_quantile", np.nan))
        if not 0.0 < down_quantile < up_quantile < 1.0:
            return _invalid_signal_rule(
                "invalid_train_quantile_thresholds",
                len(frame),
                support,
                target_horizon,
            )
        cut_down = float(frame["signal"].quantile(down_quantile))
        cut_up = float(frame["signal"].quantile(up_quantile))
        fit_method = "train_quantile_band"
        fit_period = "train"
        if not np.isfinite([cut_down, cut_up]).all() or cut_down >= cut_up:
            return _invalid_signal_rule(
                "degenerate_train_quantile_thresholds",
                len(frame),
                support,
                target_horizon,
            )
    elif method == "historical_quantile":
        down_quantile = float(policy.get("down_quantile", np.nan))
        up_quantile = float(policy.get("up_quantile", np.nan))
        history_window = int(policy.get("history_window", 252))
        min_history = int(policy.get("min_history", 60))
        if (
            not 0.0 < down_quantile < up_quantile < 1.0
            or history_window < 2
            or not 2 <= min_history < history_window
        ):
            return _invalid_signal_rule(
                "invalid_historical_quantile_policy",
                len(frame),
                support,
                target_horizon,
            )
        correlation = _pearson(
            frame["signal"].rank() if orientation_metric == "spearman" else frame["signal"],
            frame["target"].rank() if orientation_metric == "spearman" else frame["target"],
        )
        if not np.isfinite(correlation):
            return _invalid_signal_rule(
                "undefined_training_ic",
                len(frame),
                support,
                target_horizon,
            )
        orientation = -1.0 if correlation < 0.0 else 1.0
        cut_down = down_quantile
        cut_up = up_quantile
        fit_method = "historical_quantile_band"
        fit_period = "past_signals_only"
    else:
        return _invalid_signal_rule(
            f"unsupported_threshold_method:{method}",
            len(frame),
            support,
            target_horizon,
        )
    return {
        "valid": True,
        "task": task_name_for_horizon(target_horizon),
        "fit_period": fit_period,
        "fit_method": fit_method,
        "orientation": orientation if method == "historical_quantile" else 1.0,
        "cut_down": cut_down,
        "cut_up": cut_up,
        "threshold_policy": {
            "method": method,
            "down_quantile": down_quantile,
            "up_quantile": up_quantile,
            **(
                {"history_window": history_window, "min_history": min_history}
                if method == "historical_quantile"
                else {}
            ),
        },
        "direction_to_bond_action": {
            "-1": {"action_signal": -1, "action": "SELL_OR_REDUCE_DURATION"},
            "0": {"action_signal": 0, "action": "FLAT"},
            "1": {"action_signal": 1, "action": "BUY_OR_ADD_DURATION"},
        },
        "fit_n_obs": int(len(frame)),
        "fit_class_support": support,
        "fit_score": np.nan,
        "fit_metrics": {},
        "invalid_reason": None,
    }


def evaluate_signal_rule(
    signal: pd.Series,
    target: pd.Series,
    signal_rule: dict[str, Any],
    realization_dates: pd.Series | None = None,
    *,
    include_stability: bool = True,
    reference: pd.Series | None = None,
    signal_unit: str | None = None,
    reference_unit: str | None = None,
    history_signal: pd.Series | None = None,
) -> dict[str, Any]:
    """Evaluate IC, binary direction AUC, and non-flat prediction accuracy."""
    valid_target = pd.to_numeric(target, errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    ).notna()
    frame = _paired(signal, target)
    if frame.empty or not signal_rule.get("valid", False):
        result = {name: np.nan for name in PUBLIC_METRICS}
        result.update(
            coverage=float(len(frame) / valid_target.sum()) if valid_target.sum() else np.nan,
            n_obs=int(len(frame)),
            directional_n_obs=0,
            target_flat_rate=np.nan,
            class_support={str(label): 0 for label in CLASS_LABELS},
            prediction_distribution={str(label): np.nan for label in CLASS_LABELS},
            direction_balance=np.nan,
            aligned_ic=np.nan,
            aligned_ic_kind="spearman_continuous_train_oriented_score",
            confusion_matrix={"labels": list(CLASS_LABELS), "values": [[0] * 3 for _ in range(3)]},
        )
        return result

    context = _signal_history(signal, history_signal)
    metric_signal = frame["signal"]
    policy = signal_rule.get("threshold_policy", {})
    if policy.get("method") in COMPARISON_METHODS:
        comparison_rule = {key: value for key, value in policy.items() if key not in {"reference_expression", "signal_unit", "reference_unit"}}
        signal_unit = signal_unit if signal_unit is not None else policy.get("signal_unit")
        reference_unit = reference_unit if reference_unit is not None else policy.get("reference_unit")
        comparison_rule["orientation"] = signal_rule.get("orientation", comparison_rule.get("orientation", 1))
        metric_signal = comparison_score(context, comparison_rule, reference=reference,
                                         left_unit=signal_unit, reference_unit=reference_unit).reindex(frame.index)
        metric_pair = _paired(metric_signal, frame["target"])
        ic = _pearson(metric_pair["signal"], metric_pair["target"])
        auc = _binary_auc(metric_pair["signal"], metric_pair["target"])
    else:
        ic = _pearson(metric_signal, frame["target"])
        auc = _binary_auc(metric_signal, frame["target"])

    actual = build_direction_target(frame["target"])
    predicted = apply_signal_rule(context, signal_rule, reference=reference,
                                  signal_unit=signal_unit, reference_unit=reference_unit).loc[frame.index]
    classified = pd.concat(
        {"actual": actual, "predicted": predicted}, axis=1
    ).dropna()
    diagnostics = _direction_diagnostics(
        classified["actual"].astype(int).to_numpy(),
        classified["predicted"].astype(int).to_numpy(),
    )
    directional = classified.loc[classified["predicted"] != 0]
    directional_accuracy = (
        float((directional["actual"] == directional["predicted"]).mean())
        if len(directional)
        else np.nan
    )
    down_count = int((classified["predicted"] == -1).sum())
    up_count = int((classified["predicted"] == 1).sum())
    direction_balance = (
        float(2 * min(down_count, up_count) / (down_count + up_count))
        if down_count + up_count
        else np.nan
    )
    result = {
        "ic": ic,
        "auc": auc,
        "directional_accuracy": directional_accuracy,
        "direction_balance": direction_balance,
        "trade_rate": float(len(directional) / len(classified))
        if len(classified)
        else np.nan,
        "coverage": (
            float(len(classified) / int(valid_target.sum())) if valid_target.sum() else np.nan
        ),
        "n_obs": int(len(classified)),
        "directional_n_obs": int(len(directional)),
        "target_flat_rate": (
            float(np.mean(classified["actual"].to_numpy() == 0))
            if len(classified)
            else np.nan
        ),
        "class_support": diagnostics["class_support"],
        "prediction_distribution": diagnostics["prediction_distribution"],
        "confusion_matrix": diagnostics["confusion_matrix"],
    }
    aligned_signal = (metric_signal if policy.get("method") in COMPARISON_METHODS
                      else metric_signal * float(signal_rule.get("orientation", 1.0)))
    joint = _paired(aligned_signal.reindex(classified.index), frame["target"].reindex(classified.index))
    result["aligned_ic"] = (float(joint["signal"].corr(joint["target"], method="spearman"))
                            if len(joint) >= 3 and joint["signal"].nunique() >= 2
                            and joint["target"].nunique() >= 2 else np.nan)
    result["aligned_ic_kind"] = "spearman_continuous_train_oriented_score"
    result["aligned_ic_sample_contract"] = "joint_continuous_score_prediction_target_v1"
    if include_stability and realization_dates is not None:
        stability_signal = aligned_signal.reindex(target.index).where(predicted.reindex(target.index).notna())
        result.update(realized_ic_stability(
            stability_signal, target, np.ones(len(target), dtype=bool),
            realization_dates.reindex(target.index), window=60,
        ))
    if include_stability and realization_dates is not None:
        realized = pd.to_datetime(realization_dates, errors="coerce").reindex(classified.index)
        by_year = classified.copy()
        by_year["realization_year"] = realized.dt.year
        yearly = {}
        target_realized = pd.to_datetime(
            realization_dates.reindex(target.index).loc[valid_target], errors="coerce"
        )
        expected_years = sorted(set(target_realized.dropna().dt.year.astype(int)))
        for year in expected_years:
            part = by_year.loc[by_year["realization_year"] == year]
            traded_part = part.loc[part["predicted"] != 0]
            yearly[str(year)] = (
                float((traded_part["actual"] == traded_part["predicted"]).mean())
                if len(traded_part) else None
            )
        result["yearly_directional_accuracy"] = yearly
        result["min_year_directional_accuracy"] = min(
            (value if value is not None else 0.0 for value in yearly.values()),
            default=0.0,
        )
    return result


def build_daily_observations(
    signal: pd.Series,
    target: pd.Series,
    signal_rule: dict[str, Any],
    realization_dates: pd.Series,
    *,
    reference: pd.Series | None = None,
    signal_unit: str | None = None,
    reference_unit: str | None = None,
    history_signal: pd.Series | None = None,
    include_unavailable: bool = False,
    retain_missing_targets: bool = False,
) -> list[dict[str, Any]]:
    """Build auditable daily prediction records keyed by target-realization date."""
    context = _signal_history(signal, history_signal)
    predictions = apply_signal_rule(context, signal_rule,
                                    reference=reference, signal_unit=signal_unit,
                                    reference_unit=reference_unit).reindex(signal.index)
    policy = signal_rule.get("threshold_policy", {})
    is_comparison = policy.get("method") in COMPARISON_METHODS
    observed_signal = signal
    if is_comparison and signal_rule.get("valid", False):
        comparison_rule = {key: value for key, value in policy.items()
                           if key not in {"reference_expression", "signal_unit", "reference_unit"}}
        comparison_rule["orientation"] = signal_rule.get("orientation", comparison_rule.get("orientation", 1))
        observed_signal = comparison_score(
            context, comparison_rule, reference=reference,
            left_unit=signal_unit if signal_unit is not None else policy.get("signal_unit"),
            reference_unit=reference_unit if reference_unit is not None else policy.get("reference_unit"),
        ).reindex(signal.index)
    frame = pd.concat(
        {
            "signal": observed_signal,
            **({"raw_signal": signal} if is_comparison else {}),
            "target": target,
            "signal_date": pd.Series(signal.index, index=signal.index),
            "date": realization_dates,
            "predicted": predictions,
        },
        axis=1,
    ).replace([np.inf, -np.inf], np.nan)
    frame = frame.dropna(subset=(["signal_date", "date"] if retain_missing_targets
                                else ["target", "signal_date", "date"]) if include_unavailable else None)
    if frame.empty or not signal_rule.get("valid", False):
        return []
    frame["actual"] = build_direction_target(frame["target"])
    if not retain_missing_targets:
        frame = frame.dropna(subset=["actual"] if include_unavailable else None)
    return [
        {
            "date": pd.Timestamp(row.date).date().isoformat(),
            "realization_date": pd.Timestamp(row.date).date().isoformat(),
            "target_date": pd.Timestamp(row.date).date().isoformat(),
            "signal_date": pd.Timestamp(row.signal_date).date().isoformat(),
            "signal": float(row.signal) if pd.notna(row.signal) else None,
            "aligned_score": ((float(row.signal) if is_comparison else float(row.signal) * float(signal_rule.get("orientation", 1.0)))
                              if pd.notna(row.signal) and pd.notna(row.predicted) else None),
            **({"raw_signal": float(row.raw_signal) if pd.notna(row.raw_signal) else None} if is_comparison else {}),
            "target": float(row.target) if pd.notna(row.target) else None,
            "predicted": int(row.predicted) if pd.notna(row.predicted) else None,
            "actual": int(row.actual) if pd.notna(row.actual) else None,
            "acted": bool(pd.notna(row.predicted) and row.predicted != 0),
            "correct": bool(pd.notna(row.predicted) and row.predicted != 0 and row.predicted == row.actual),
        }
        for row in frame.itertuples(index=False)
    ]


def signal_variants(
    signal: pd.Series,
    formula: str,
    selection_ic: float,
) -> list[dict[str, Any]]:
    """Add a negated candidate only when the method's selection split has negative IC."""
    variants = [
        {
            "postprocess": "identity",
            "signal": signal,
            "formula": formula,
            "complexity_delta": 0,
        }
    ]
    if np.isfinite(selection_ic) and selection_ic < 0:
        variants.append(
            {
                "postprocess": "neg",
                "signal": -signal,
                "formula": f"neg({formula})",
                "complexity_delta": 1,
            }
        )
    return variants


def evaluate_public_metrics(
    signal: pd.Series,
    target: pd.Series,
    signal_rule: dict[str, Any],
    realization_dates: pd.Series | None = None,
    *,
    reference: pd.Series | None = None,
    signal_unit: str | None = None,
    reference_unit: str | None = None,
    history_signal: pd.Series | None = None,
) -> dict[str, Any]:
    """Calculate the shared Result metrics for GP and SR."""
    return evaluate_signal_rule(
        signal,
        target,
        signal_rule,
        realization_dates=realization_dates,
        include_stability=True,
        reference=reference,
        signal_unit=signal_unit,
        reference_unit=reference_unit,
        history_signal=history_signal,
    )


def _signal_history(signal: pd.Series, history_signal: pd.Series | None) -> pd.Series:
    if history_signal is None:
        return signal
    if not history_signal.index.is_unique or not history_signal.index.is_monotonic_increasing:
        raise ValueError("history_signal index must be unique and increasing")
    if not signal.index.isin(history_signal.index).all():
        raise ValueError("history_signal must contain all evaluation dates")
    actual = pd.to_numeric(signal, errors="coerce").replace([np.inf, -np.inf], np.nan)
    expected = pd.to_numeric(history_signal.reindex(signal.index), errors="coerce").replace([np.inf, -np.inf], np.nan)
    if not ((actual == expected) | (actual.isna() & expected.isna())).all():
        raise ValueError("history_signal disagrees with evaluated signal values")
    return history_signal


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(
        _json_safe(value),
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        delete=False,
        suffix=".tmp",
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _git_value(*args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
        )
        return completed.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def _load_json(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    value = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Project JSON root must be a mapping")
    return _json_safe(value)


def _load_yaml(path: Path) -> tuple[dict[str, Any], str]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    text = resolved.read_text(encoding="utf-8")
    value = yaml.safe_load(text)
    if not isinstance(value, dict):
        raise ValueError("Parameter YAML root must be a mapping")
    return _json_safe(value), hashlib.sha256(text.encode("utf-8")).hexdigest()


def parameter_fingerprint(parameters: dict[str, Any]) -> str:
    """Hash parameter values, independent of YAML formatting and key order."""
    canonical = json.dumps(
        _json_safe(parameters),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_parameter_surface(method: str, parameters: dict[str, Any]) -> None:
    required = _PARAMETER_SECTIONS[method]
    optional = {"random_seed", "target_tenor"} if method == "QA" else {"factor_statistics_contract"}
    missing = required.difference(parameters)
    extra = set(parameters).difference(required | optional)
    if missing or extra:
        raise ValueError(
            f"{method} parameter YAML sections mismatch; "
            f"missing={sorted(missing)}, extra={sorted(extra)}"
        )
    if ("factor_statistics_contract" in parameters
            and parameters["factor_statistics_contract"] != IC_STATISTICS_VERSION):
        raise ValueError(f"factor_statistics_contract must be {IC_STATISTICS_VERSION!r}")
    data = parameters.get("data")
    if not isinstance(data, dict):
        raise ValueError("Parameter section data must be a mapping")
    allowed_data = _PARAMETER_DATA_KEYS[method]
    missing_data = _PARAMETER_DATA_REQUIRED_KEYS[method].difference(data)
    extra_data = set(data).difference(allowed_data)
    if missing_data or extra_data:
        raise ValueError(
            "Parameter YAML data section may contain only experimental switches; "
            f"missing={sorted(missing_data)}, extra={sorted(extra_data)}"
        )
    if "max_raw_dependencies" in data and not 1 <= int(data["max_raw_dependencies"]) <= 5:
        raise ValueError("data.max_raw_dependencies must be between 1 and 5")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_current_parameters(method: str) -> dict[str, Any]:
    method = method.upper()
    if method not in PARAMETER_PATHS:
        raise ValueError("method must be GP, SR or QA")
    parameters, _ = _load_yaml(PARAMETER_PATHS[method])
    validate_parameter_surface(method, parameters)
    return parameters


def load_run_configuration(
    method: str,
    *,
    parameter_path: str | Path | None = None,
    project_config_path: str | Path | None = None,
    target_horizon: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, str]:
    method = method.upper()
    if method not in PARAMETER_PATHS:
        raise ValueError("method must be GP, SR or QA")
    resolved_project_path = Path(project_config_path or PROJECT_CONFIG_PATH).resolve()
    resolved_parameter_path = Path(parameter_path or PARAMETER_PATHS[method]).resolve()
    project = _load_json(resolved_project_path)
    project = project_with_target_horizon(
        project,
        project.get("target_horizon", 1)
        if target_horizon is None
        else target_horizon,
    )
    parameters, yaml_hash = _load_yaml(resolved_parameter_path)
    validate_parameter_surface(method, parameters)
    resolved = _deep_merge(project, parameters)
    return project, parameters, resolved, yaml_hash, parameter_fingerprint(parameters)


def _configure_logger(run_id: str, path: Path) -> logging.Logger:
    logger = logging.getLogger(f"bond_factor_platform.{run_id}")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def _close_logger(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        handler.flush()
        handler.close()
        logger.removeHandler(handler)


def _refresh_factor_panel(logger: logging.Logger) -> None:
    """Refresh the local research panel without changing experiment status."""
    try:
        from dashboard.build_dashboard import build_factor_panel

        summary = build_factor_panel(root=ROOT)
        logger.info(
            "Factor panel refreshed records=%s unique_formulas=%s path=%s",
            summary["factor_record_count"],
            summary["unique_formula_count"],
            summary["path"],
        )
    except Exception:
        logger.exception("Factor panel refresh failed")


def _build_miner(
    method: str,
    raw: dict[str, Any],
    project_config_path: str | Path,
):
    if method == "GP":
        from gp.bond_gp.config import validate_config
        from gp.bond_gp.evolution import BondGPMiner

        return BondGPMiner(validate_config(raw, project_config_path))
    if method == "SR":
        from sr.bond_sr.config import validate_config
        from sr.bond_sr.miner import SRMiner

        return SRMiner(validate_config(raw, project_config_path))
    raise ValueError(f"Unsupported method: {method}")


def _new_run_id(method: str, started: datetime) -> str:
    timestamp = started.strftime("%Y%m%d_%H%M%S_%f")
    return f"{method}_{timestamp}_{uuid4().hex[:6]}"


def run_experiment(
    method: str,
    *,
    parameter_path: str | Path | None = None,
    project_config_path: str | Path | None = None,
    result_dir: str | Path | None = None,
    refresh_panel: bool = True,
    target_horizon: int | None = None,
    factor_library_suffix: str | None = None,
) -> dict[str, Any]:
    """Run one GP/SR experiment from an immutable parameter snapshot."""
    method = method.upper()
    if method not in {"GP", "SR"}:
        raise ValueError("method must be GP or SR")
    resolved_parameter_path = Path(
        parameter_path or PARAMETER_PATHS[method]
    ).resolve()
    resolved_project_path = Path(
        project_config_path or PROJECT_CONFIG_PATH
    ).resolve()

    started = datetime.now().astimezone()
    run_id = _new_run_id(method, started)
    log_path = LOG_DIRS[method] / f"{run_id}.log"
    result_path = Path(result_dir).resolve() / f"{run_id}.json" if result_dir else RESULT_DIRS[method] / f"{run_id}.json"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.parent.mkdir(parents=True, exist_ok=True)

    logger = _configure_logger(run_id, log_path)
    started_clock = time.perf_counter()
    project: dict[str, Any] = {}
    parameters: dict[str, Any] = {}
    resolved: dict[str, Any] = {}
    parameter_yaml_hash: str | None = None
    parameter_hash: str | None = None
    evaluate_oos = False
    base_run = {
        "project_name": "国债因子挖掘平台",
        "method": method,
        "run_mode": "direct_mining",
        "run_id": run_id,
        "status": "running",
        "started_at": started.isoformat(),
        "finished_at": None,
        "duration_seconds": None,
        "git_branch": _git_value("branch", "--show-current"),
        "git_commit": _git_value("rev-parse", "HEAD"),
        "command": subprocess.list2cmdline(sys.argv),
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "numpy_version": np.__version__,
        "pandas_version": pd.__version__,
        "project_config_path": str(resolved_project_path),
        "parameter_path": str(resolved_parameter_path),
        "parameter_yaml_sha256": None,
        "parameter_sha256": None,
        "evaluate_oos": None,
        "factor_library_suffix": factor_library_suffix,
        "population_seed": None,
        "population_namespace": None,
        "initial_pool_seed": None,
        "initial_pool_namespace": None,
    }

    logger.info("Run started run_id=%s method=%s", run_id, method)
    logger.info("Parameter path=%s", resolved_parameter_path)
    logger.info("Git branch=%s commit=%s", base_run["git_branch"], base_run["git_commit"])
    try:
        project, parameters, resolved, parameter_yaml_hash, parameter_hash = (
            load_run_configuration(
                method,
                parameter_path=resolved_parameter_path,
                project_config_path=resolved_project_path,
                target_horizon=target_horizon,
            )
        )
        base_run["project_name"] = str(project["project_name"])
        base_run["target_horizon"] = int(project["target_horizon"])
        base_run["horizon_tag"] = f"T+{project['target_horizon']}"
        evaluate_oos = bool(project.get("experiment", {}).get("evaluate_oos", True))
        base_run["parameter_yaml_sha256"] = parameter_yaml_hash
        base_run["parameter_sha256"] = parameter_hash
        base_run["evaluate_oos"] = evaluate_oos
        if method == "GP":
            base_run["population_seed"] = int(
                parameters.get("evolution", {}).get("random_seed", 42)
            )
            if factor_library_suffix:
                base_run["population_namespace"] = (
                    f"gp-population-v1|{factor_library_suffix}|"
                    f"{parameters.get('target_tenor')}|T+{project['target_horizon']}"
                )
        elif method == "SR" and "random_seed" in parameters.get("mining", {}):
            base_run["initial_pool_seed"] = int(parameters["mining"]["random_seed"])
            if factor_library_suffix:
                base_run["initial_pool_namespace"] = (
                    f"sr-initial-pool-v1|{factor_library_suffix}|"
                    f"{parameters.get('target_tenor')}|T+{project['target_horizon']}"
                )
        logger.info(
            "Parameters loaded hash=%s target=%s evaluate_oos=%s",
            parameter_hash,
            parameters.get("target_tenor"),
            evaluate_oos,
        )

        miner = _build_miner(method, resolved, resolved_project_path)
        mined = miner.run(
            evaluate_oos=evaluate_oos,
            metric_evaluator=evaluate_public_metrics,
            logger=logger,
        )
        invalid_rules = [
            factor.get("factor_name", f"factor_{position}")
            for position, factor in enumerate(mined["factors"], start=1)
            if not isinstance(factor.get("signal_rule"), dict)
            or not factor["signal_rule"].get("valid", False)
        ]
        if invalid_rules:
            raise ValueError(
                "schema 5.0 factors require a valid out-of-sample signal rule; "
                f"invalid={invalid_rules}"
            )
        finished = datetime.now().astimezone()
        base_run.update(
            status="completed",
            finished_at=finished.isoformat(),
            duration_seconds=round(time.perf_counter() - started_clock, 6),
        )
        payload = {
            "schema_version": "5.0",
            "task": project["classification"]["task"],
            "target_horizon": int(project["target_horizon"]),
            "horizon_tag": f"T+{project['target_horizon']}",
            "run": base_run,
            "parameters": parameters,
            "project_config": project,
            "period_contract": mined.get("period_contract"),
            "split_contract": mined.get("split_contract"),
            "test_overlaps_train": mined.get("test_overlaps_train"),
            "test_independent": mined.get("test_independent"),
            "candidate_lock": mined.get("candidate_lock"),
            "data_summary": mined["data_summary"],
            "summary": {
                "generated_factor_count": len(mined["factors"]),
                "public_metrics": list(PUBLIC_METRICS),
                "factor_level_metrics": ["complexity"],
                "signal_rule_required": True,
            },
            "factors": mined["factors"],
            "error": None,
        }
        _write_json(result_path, payload)
        logger.info(
            "Run completed factors=%s duration_seconds=%s result=%s",
            len(mined["factors"]),
            base_run["duration_seconds"],
            result_path,
        )
        status = "completed"
    except Exception as exc:
        finished = datetime.now().astimezone()
        base_run.update(
            status="failed",
            finished_at=finished.isoformat(),
            duration_seconds=round(time.perf_counter() - started_clock, 6),
            parameter_yaml_sha256=parameter_yaml_hash,
            parameter_sha256=parameter_hash,
            evaluate_oos=evaluate_oos,
        )
        payload = {
            "schema_version": "5.0",
            "task": (
                project.get("classification", {}).get(
                    "task", task_name_for_horizon(
                        project.get("target_horizon", target_horizon or 1)
                    )
                )
            ),
            "target_horizon": int(
                project.get("target_horizon", target_horizon or 1)
            ),
            "horizon_tag": f"T+{int(project.get('target_horizon', target_horizon or 1))}",
            "run": base_run,
            "parameters": parameters,
            "project_config": project,
            "data_summary": {},
            "summary": {
                "generated_factor_count": 0,
                "public_metrics": list(PUBLIC_METRICS),
                "factor_level_metrics": ["complexity"],
                "signal_rule_required": True,
            },
            "factors": [],
            "error": {"type": type(exc).__name__, "message": str(exc)},
        }
        _write_json(result_path, payload)
        logger.exception("Run failed")
        status = "failed"
    finally:
        if refresh_panel:
            _refresh_factor_panel(logger)
        _close_logger(logger)

    return {
        "status": status,
        "method": method,
        "run_id": run_id,
        "log": str(log_path),
        "result": str(result_path),
    }
