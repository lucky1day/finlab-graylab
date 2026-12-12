from __future__ import annotations

import hashlib
import json
import copy
from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd

from runner.comparison_signals import (
    COMPARISON_METHODS,
    apply_comparison_signal,
    comparison_score,
    validate_comparison_rule,
)


COMPARATORS = {"gt", "ge", "lt", "le"}
COMPARISON_POLICY_TYPES = set(COMPARISON_METHODS)
REFERENCE_POLICY_TYPES = COMPARISON_POLICY_TYPES - {"self_quantile"}
POLICY_TYPES = {"absolute_band", "zscore_band", "rolling_quantile_band", "asymmetric_hysteresis"} | COMPARISON_POLICY_TYPES


def _compare(value: pd.Series | float, operator: str, threshold: pd.Series | float):
    if operator == "gt":
        return value > threshold
    if operator == "ge":
        return value >= threshold
    if operator == "lt":
        return value < threshold
    if operator == "le":
        return value <= threshold
    raise ValueError(f"unknown comparator: {operator}")


@dataclass(frozen=True)
class SignalPolicy:
    policy_type: str
    long_operator: str
    long_threshold: float
    short_operator: str
    short_threshold: float
    long_enabled: bool = True
    short_enabled: bool = True
    window: int | None = None
    long_exit_threshold: float | None = None
    short_exit_threshold: float | None = None
    min_history: int | None = None
    reference_expression: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.reference_expression is not None:
            if self.policy_type not in REFERENCE_POLICY_TYPES:
                raise ValueError("reference_expression is only supported by reference comparison policies")
            if not isinstance(self.reference_expression, Mapping):
                raise TypeError("reference_expression must be an AST object")

    @property
    def reference_ast(self):
        if self.reference_expression is None:
            return None
        from llm_quant.expression.model import Expression

        def check_windows(node: Mapping[str, Any]) -> None:
            window = node.get("window")
            if window is not None and (isinstance(window, bool) or not isinstance(window, int) or window < 1):
                raise ValueError("reference expression windows must be positive integers")
            for key in ("left", "right", "third"):
                if isinstance(node.get(key), Mapping):
                    check_windows(node[key])

        check_windows(self.reference_expression)
        return Expression.from_dict(dict(self.reference_expression))

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "SignalPolicy":
        if not isinstance(value, dict):
            raise TypeError("signal_policy must be an object")
        unknown = set(value) - {"policy_type", "long", "short", "window", "exit_thresholds", "min_history", "reference_expression"}
        if unknown:
            raise ValueError(f"unknown signal policy keys: {sorted(unknown)}")
        long = value.get("long", {})
        short = value.get("short", {})
        exits = value.get("exit_thresholds", {})
        if not isinstance(long, dict) or not isinstance(short, dict) or not isinstance(exits, dict):
            raise TypeError("long, short and exit_thresholds must be objects")
        if set(long) - {"enabled", "operator", "threshold"} or set(short) - {"enabled", "operator", "threshold"}:
            raise ValueError("unknown long/short signal keys")
        if set(exits) - {"long", "short"}:
            raise ValueError("unknown exit threshold keys")
        return cls(
            policy_type=str(value["policy_type"]),
            long_operator=str(long.get("operator", "gt")),
            long_threshold=float(long.get("threshold", 0.0)),
            short_operator=str(short.get("operator", "lt")),
            short_threshold=float(short.get("threshold", 0.0)),
            long_enabled=bool(long.get("enabled", True)),
            short_enabled=bool(short.get("enabled", True)),
            window=(
                value.get("window") if str(value["policy_type"]) in COMPARISON_POLICY_TYPES
                else None if value.get("window") is None else int(value["window"])
            ),
            long_exit_threshold=None if exits.get("long") is None else float(exits["long"]),
            short_exit_threshold=None if exits.get("short") is None else float(exits["short"]),
            min_history=value.get("min_history"),
            reference_expression=copy.deepcopy(value.get("reference_expression")),
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "policy_type": self.policy_type,
            "long": {"enabled": self.long_enabled, "operator": self.long_operator, "threshold": self.long_threshold},
            "short": {"enabled": self.short_enabled, "operator": self.short_operator, "threshold": self.short_threshold},
        }
        if self.policy_type in COMPARISON_POLICY_TYPES:
            result["long"]["threshold"] = float(self.long_threshold)
            result["short"]["threshold"] = float(self.short_threshold)
        if self.window is not None:
            result["window"] = self.window
        if self.min_history is not None:
            result["min_history"] = self.min_history
        if self.reference_expression is not None:
            result["reference_expression"] = copy.deepcopy(dict(self.reference_expression))
        if self.long_exit_threshold is not None or self.short_exit_threshold is not None:
            result["exit_thresholds"] = {"long": self.long_exit_threshold, "short": self.short_exit_threshold}
        return result

    def validate(self, allowed_types: set[str], allowed_windows: set[int]) -> None:
        if self.policy_type not in POLICY_TYPES or self.policy_type not in allowed_types:
            raise ValueError(f"unsupported signal policy: {self.policy_type}")
        if self.long_operator not in COMPARATORS or self.short_operator not in COMPARATORS:
            raise ValueError("invalid signal comparator")
        if not self.long_enabled and not self.short_enabled:
            raise ValueError("at least one side must be enabled")
        thresholds = [self.long_threshold, self.short_threshold]
        thresholds.extend(value for value in (self.long_exit_threshold, self.short_exit_threshold) if value is not None)
        if not all(np.isfinite(value) for value in thresholds):
            raise ValueError("signal thresholds must be finite")
        if self.policy_type in COMPARISON_POLICY_TYPES:
            if self.policy_type != "reference_value" and self.window not in allowed_windows:
                raise ValueError(f"invalid signal window: {self.window}")
            self._comparison_rule()
            return
        if self.min_history is not None:
            raise ValueError("min_history is only supported by explicit comparison policies")
        if self.policy_type in {"zscore_band", "rolling_quantile_band", "asymmetric_hysteresis"} and self.window not in allowed_windows:
            raise ValueError(f"invalid signal window: {self.window}")
        if self.policy_type == "absolute_band" and self.window is not None:
            raise ValueError("absolute_band cannot contain an ignored window")
        if self.policy_type == "rolling_quantile_band":
            for value in (self.long_threshold, self.short_threshold):
                if not 0.0 < value < 1.0:
                    raise ValueError("quantile thresholds must be in (0, 1)")
        if self.policy_type == "asymmetric_hysteresis":
            if self.long_exit_threshold is None or self.short_exit_threshold is None:
                raise ValueError("hysteresis requires both exit thresholds")
        self._validate_non_overlap()

    def _comparison_rule(self) -> dict[str, Any]:
        if {self.long_operator, self.short_operator} != {"gt", "lt"}:
            raise ValueError("comparison policies require complementary strict gt/lt operators")
        if not self.long_enabled and not self.short_enabled:
            raise ValueError("at least one side must be enabled")
        if self.long_exit_threshold is not None or self.short_exit_threshold is not None:
            raise ValueError("comparison policies do not accept ignored exit thresholds")
        result: dict[str, Any] = {
            "method": self.policy_type,
            "orientation": 1 if self.long_operator == "gt" else -1,
        }
        if self.policy_type == "reference_value":
            if self.window is not None or self.min_history is not None:
                raise ValueError("reference_value does not accept an ignored history window")
        else:
            if self.window is None:
                raise ValueError("comparison history window is required")
            result["history_window"] = self.window
            result["min_history"] = self.min_history if self.min_history is not None else min(self.window, max(10, self.window // 2))
        if self.policy_type in {"self_quantile", "reference_quantile"}:
            self._validate_non_overlap()
            result["up_quantile"] = self.long_threshold if self.long_operator == "gt" else self.short_threshold
            result["down_quantile"] = self.short_threshold if self.short_operator == "lt" else self.long_threshold
        elif self.long_threshold != 0 or self.short_threshold != 0:
            raise ValueError("value/percentile comparisons require zero difference thresholds")
        validate_comparison_rule(result)
        return result

    def _validate_non_overlap(self) -> None:
        if not self.long_enabled or not self.short_enabled:
            return
        long_high = self.long_operator in {"gt", "ge"}
        short_high = self.short_operator in {"gt", "ge"}
        if long_high == short_high:
            raise ValueError("long and short entry conditions point in the same direction")
        low = self.short_threshold if long_high else self.long_threshold
        high = self.long_threshold if long_high else self.short_threshold
        if low >= high:
            raise ValueError("long/short entry regions overlap")

    def _transformed(self, score: pd.Series) -> tuple[pd.Series, pd.Series | float, pd.Series | float]:
        if self.policy_type == "absolute_band":
            return score, self.long_threshold, self.short_threshold
        if self.window is None:
            raise ValueError("signal window is required")
        min_periods = min(self.window, max(10, self.window // 2))
        rolling = score.shift(1).rolling(self.window, min_periods=min_periods)
        if self.policy_type in {"zscore_band", "asymmetric_hysteresis"}:
            scale = rolling.std(ddof=0).where(lambda value: value > 1e-12)
            transformed = (score - rolling.mean()) / scale
            return transformed, self.long_threshold, self.short_threshold
        return score, rolling.quantile(self.long_threshold), rolling.quantile(self.short_threshold)

    def generate(
        self,
        score: pd.Series,
        *,
        reference: pd.Series | None = None,
        score_unit: str | None = None,
        reference_unit: str | None = None,
    ) -> pd.Series:
        if self.policy_type in COMPARISON_POLICY_TYPES:
            result = apply_comparison_signal(
                score, self._comparison_rule(), reference=reference,
                left_unit=score_unit, reference_unit=reference_unit,
            ).rename("target_position")
            if not self.long_enabled:
                result.loc[result == 1] = 0.0
            if not self.short_enabled:
                result.loc[result == -1] = 0.0
            return result
        score = score.astype(float).replace([np.inf, -np.inf], np.nan)
        transformed, long_threshold, short_threshold = self._transformed(score)
        if self.policy_type == "asymmetric_hysteresis":
            return self._generate_hysteresis(transformed)
        result = pd.Series(0.0, index=score.index, name="target_position")
        if self.long_enabled:
            result.loc[_compare(transformed, self.long_operator, long_threshold).fillna(False)] = 1.0
        if self.short_enabled:
            result.loc[_compare(transformed, self.short_operator, short_threshold).fillna(False)] = -1.0
        result.loc[transformed.isna()] = np.nan
        return result

    def decision_score(
        self,
        score: pd.Series,
        *,
        reference: pd.Series | None = None,
        score_unit: str | None = None,
        reference_unit: str | None = None,
    ) -> pd.Series:
        """Return a causal score whose high value consistently means bond-price up."""
        if self.policy_type in COMPARISON_POLICY_TYPES:
            rule = self._comparison_rule()
            return comparison_score(score, rule, reference=reference,
                                    left_unit=score_unit, reference_unit=reference_unit)
        score = score.astype(float).replace([np.inf, -np.inf], np.nan)
        transformed, _, _ = self._transformed(score)
        if self.long_enabled:
            high_means_up = self.long_operator in {"gt", "ge"}
        else:
            # A high-score short condition means high values predict price down.
            high_means_up = self.short_operator in {"lt", "le"}
        aligned = transformed if high_means_up else -transformed
        return aligned.rename("decision_score")

    def _generate_hysteresis(self, score: pd.Series) -> pd.Series:
        values = np.full(len(score), np.nan)
        state = 0.0
        for index, value in enumerate(score.to_numpy(dtype=float)):
            if not np.isfinite(value):
                continue
            long_entry = self.long_enabled and bool(_compare(value, self.long_operator, self.long_threshold))
            short_entry = self.short_enabled and bool(_compare(value, self.short_operator, self.short_threshold))
            if state == 0.0:
                state = 1.0 if long_entry else -1.0 if short_entry else 0.0
            elif state == 1.0:
                if short_entry:
                    state = -1.0
                elif bool(_compare(value, "le" if self.long_operator in {"gt", "ge"} else "ge", self.long_exit_threshold)):
                    state = 0.0
            else:
                if long_entry:
                    state = 1.0
                elif bool(_compare(value, "le" if self.short_operator in {"gt", "ge"} else "ge", self.short_exit_threshold)):
                    state = 0.0
            values[index] = state
        return pd.Series(values, index=score.index, name="target_position")

    @property
    def digest(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
