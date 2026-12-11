from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .features import prepare_features
from .operators import apply_operator
from .comparison_signals import COMPARISON_METHODS, apply_comparison_signal, expression_unit


def _evaluate_expression(
    specification: dict[str, Any],
    frame: pd.DataFrame,
    cache: dict[str, pd.Series],
) -> pd.Series:
    key = repr(specification)
    if key in cache:
        return cache[key]
    operator = specification.get("op")
    if operator=="raw":
        field = str(specification["field"])
        if field not in frame:
            raise KeyError(f"required formula field is missing: {field}")
        result = pd.to_numeric(frame[field],errors="coerce").astype(float)
    elif operator=="constant":
        value = specification.get("value")
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not np.isfinite(value):
            raise ValueError("constant requires a finite numeric value")
        result = pd.Series(float(value),index=frame.index,dtype=float)
    else:
        left_spec = specification.get("left")
        if not isinstance(left_spec,dict):
            raise ValueError(f"operator {operator!r} is missing left expression")
        left = _evaluate_expression(left_spec,frame,cache)
        right_spec = specification.get("right")
        right = (
            _evaluate_expression(right_spec,frame,cache)
            if isinstance(right_spec,dict)
            else None
        )
        third_spec = specification.get("third")
        third = (
            _evaluate_expression(third_spec,frame,cache)
            if isinstance(third_spec,dict)
            else None
        )
        result = apply_operator(operator,left,right,specification.get("window"),third=third)
    cache[key] = result
    return result


def _evaluate_gp(specification: dict[str, Any], frame: pd.DataFrame) -> pd.Series:
    def transformed(field: str, operator: str, window: int) -> pd.Series:
        if field not in frame:
            raise KeyError(f"required formula field is missing: {field}")
        values = pd.to_numeric(frame[field],errors="coerce").astype(float)
        return apply_operator(operator,values,window=max(1,int(window)))

    left = transformed(
        str(specification["y"]),
        str(specification["y_transform"]),
        int(specification["y_window"]),
    )
    mode = str(specification["mode"])
    if mode=="identity":
        return left
    right = transformed(
        str(specification["x"]),
        str(specification["x_transform"]),
        int(specification["x_window"]),
    )
    if mode=="if_else":
        field = specification.get("z")
        if field is not None and field not in frame:
            raise KeyError(f"required formula field is missing: {field}")
        third = (
            pd.to_numeric(frame[field],errors="coerce").astype(float)
            if field is not None else pd.Series(0.0,index=frame.index)
        )
        return apply_operator(mode,left,right,third=third)
    mode_window = specification.get("mode_window") or specification["y_window"]
    return apply_operator(mode,left,right,int(mode_window))


def calculate_factor(
    method: str,
    specification: dict[str, Any],
    data: pd.DataFrame,
    postprocess: str = "identity",
) -> pd.Series:
    frame = prepare_features(data)
    if method.upper()=="GP":
        result = _evaluate_gp(specification,frame)
    else:
        result = _evaluate_expression(specification,frame,{})
    if postprocess=="neg":
        result = -result
    elif postprocess not in {"identity","raw"}:
        raise ValueError(f"unsupported postprocess: {postprocess}")
    result.name = "factor_value"
    return result.replace([np.inf,-np.inf],np.nan)


def _compare(
    value: pd.Series | float,
    operator: str,
    threshold: pd.Series | float,
) -> pd.Series | bool:
    if operator == "gt":
        return value > threshold
    if operator == "ge":
        return value >= threshold
    if operator == "lt":
        return value < threshold
    if operator == "le":
        return value <= threshold
    raise ValueError(f"unknown signal comparator: {operator}")


def _llm_qagp_signal(
    values: pd.Series, policy: dict[str, Any], *, data: pd.DataFrame | None = None,
    reference: pd.Series | None = None,
) -> pd.Series:
    """Reproduce the causal signal policies emitted by LLM-QAGP."""
    score = pd.to_numeric(values,errors="coerce").astype(float)
    score = score.replace([np.inf,-np.inf],np.nan)
    policy_type = str(policy.get("policy_type"))
    long = policy.get("long") if isinstance(policy.get("long"),dict) else {}
    short = policy.get("short") if isinstance(policy.get("short"),dict) else {}
    long_enabled = bool(long.get("enabled",True))
    short_enabled = bool(short.get("enabled",True))
    long_operator = str(long.get("operator","gt"))
    short_operator = str(short.get("operator","lt"))
    long_threshold = float(long.get("threshold",0.0))
    short_threshold = float(short.get("threshold",0.0))
    if policy_type in COMPARISON_METHODS:
        unknown = set(policy) - {"policy_type", "long", "short", "window", "min_history",
                                 "reference_expression", "signal_unit", "score_unit", "reference_unit", "exit_thresholds"}
        if unknown or policy.get("exit_thresholds"):
            raise ValueError("unknown or ignored reference comparison policy keys")
        if {long_operator, short_operator} != {"gt", "lt"} or not (long_enabled or short_enabled):
            raise ValueError("reference comparisons require complementary strict gt/lt and an enabled side")
        comparison = {"method": policy_type, "orientation": 1 if long_operator == "gt" else -1}
        if policy_type == "reference_value":
            if policy.get("window") is not None or policy.get("min_history") is not None:
                raise ValueError("reference_value cannot contain an ignored window")
        else:
            window = policy.get("window")
            if isinstance(window, bool) or not isinstance(window, int) or window < 2:
                raise ValueError("comparison history window must be an integer of at least 2")
            comparison.update(history_window=window, min_history=policy.get("min_history", min(window, max(10, window // 2))))
        if policy_type in {"self_quantile", "reference_quantile"}:
            comparison.update(
                up_quantile=long_threshold if long_operator == "gt" else short_threshold,
                down_quantile=short_threshold if short_operator == "lt" else long_threshold,
            )
        elif long_threshold != 0 or short_threshold != 0:
            raise ValueError("value/percentile comparison thresholds must be zero")
        result = _comparison_signal(values, comparison, policy, data, reference)
        if not long_enabled:
            result.loc[result == 1] = 0
        if not short_enabled:
            result.loc[result == -1] = 0
        return result

    if policy_type == "absolute_band":
        transformed = score
        long_boundary: pd.Series | float = long_threshold
        short_boundary: pd.Series | float = short_threshold
    else:
        window = int(policy.get("window"))
        min_periods = min(window,max(10,window//2))
        rolling = score.rolling(window,min_periods=min_periods)
        if policy_type in {"zscore_band","asymmetric_hysteresis"}:
            scale = rolling.std(ddof=0).where(lambda value: value>1e-12)
            transformed = (score-rolling.mean())/scale
            long_boundary = long_threshold
            short_boundary = short_threshold
        elif policy_type == "rolling_quantile_band":
            transformed = score
            long_boundary = rolling.quantile(long_threshold)
            short_boundary = rolling.quantile(short_threshold)
        else:
            raise ValueError(f"unsupported LLM-QAGP signal policy: {policy_type}")

    if policy_type == "asymmetric_hysteresis":
        exits = policy.get("exit_thresholds")
        exits = exits if isinstance(exits,dict) else {}
        long_exit = float(exits["long"])
        short_exit = float(exits["short"])
        output = np.full(len(transformed),np.nan)
        state = 0.0
        for index,value in enumerate(transformed.to_numpy(dtype=float)):
            if not np.isfinite(value):
                continue
            long_entry = long_enabled and bool(
                _compare(value,long_operator,long_threshold)
            )
            short_entry = short_enabled and bool(
                _compare(value,short_operator,short_threshold)
            )
            if state == 0.0:
                state = 1.0 if long_entry else -1.0 if short_entry else 0.0
            elif state == 1.0:
                if short_entry:
                    state = -1.0
                elif bool(_compare(
                    value,
                    "le" if long_operator in {"gt","ge"} else "ge",
                    long_exit,
                )):
                    state = 0.0
            else:
                if long_entry:
                    state = 1.0
                elif bool(_compare(
                    value,
                    "le" if short_operator in {"gt","ge"} else "ge",
                    short_exit,
                )):
                    state = 0.0
            output[index] = state
        return pd.Series(output,index=score.index,name="direction_signal")

    result = pd.Series(0.0,index=score.index,name="direction_signal")
    if long_enabled:
        result.loc[_compare(transformed,long_operator,long_boundary).fillna(False)] = 1.0
    if short_enabled:
        result.loc[_compare(transformed,short_operator,short_boundary).fillna(False)] = -1.0
    result.loc[transformed.isna()] = np.nan
    return result


def _comparison_signal(
    values: pd.Series, comparison: dict[str, Any], stored: dict[str, Any],
    data: pd.DataFrame | None, reference: pd.Series | None,
) -> pd.Series:
    reference_spec = stored.get("reference_expression")
    if comparison["method"] == "self_quantile" and reference_spec is not None:
        raise ValueError("self_quantile cannot contain an ignored reference expression")
    metadata = {} if data is None else data.attrs.get("feature_metadata", {})
    reference_unit = stored.get("reference_unit")
    if reference_spec is not None:
        if not isinstance(reference_spec, dict):
            raise ValueError("reference_expression must be an AST object")
        if data is not None:
            actual_reference = _evaluate_expression(reference_spec, prepare_features(data), {})
            if reference is not None:
                actual = actual_reference.reindex(values.index).replace([np.inf, -np.inf], np.nan)
                supplied = pd.to_numeric(reference.reindex(values.index), errors="coerce").replace([np.inf, -np.inf], np.nan)
                if not ((actual == supplied) | (actual.isna() & supplied.isna())).all():
                    raise ValueError("supplied reference disagrees with the stored expression on data")
            reference = actual_reference
        elif reference is None:
            raise ValueError("reference expression replay requires data")
        if metadata:
            reference_unit = expression_unit(reference_spec, metadata)
    signal_unit = values.attrs.get("unit", stored.get("signal_unit", stored.get("score_unit")))
    return apply_comparison_signal(values, comparison, reference=reference,
                                   left_unit=signal_unit, reference_unit=reference_unit).rename("direction_signal")


def signal_from_value(
    values: pd.Series,
    rule: dict[str, Any],
    *,
    data: pd.DataFrame | None = None,
    reference: pd.Series | None = None,
) -> pd.Series:
    if "policy_type" in rule:
        return _llm_qagp_signal(values,rule,data=data,reference=reference)
    policy = rule.get("threshold_policy", {})
    if policy.get("method") in COMPARISON_METHODS:
        if not rule.get("valid", False):
            return pd.Series(np.nan, index=values.index, name="direction_signal")
        comparison = {key: value for key, value in policy.items()
                      if key not in {"reference_expression", "signal_unit", "reference_unit"}}
        if "orientation" in comparison and "orientation" in rule and comparison["orientation"] != rule["orientation"]:
            raise ValueError("conflicting signal orientations")
        comparison["orientation"] = rule.get("orientation", comparison.get("orientation", 1))
        return _comparison_signal(values, comparison, policy, data, reference)
    numeric = pd.to_numeric(values,errors="coerce").astype(float)
    oriented = numeric*float(rule.get("orientation",1.0))
    lower = float(rule.get("cut_down",0.0))
    upper = float(rule.get("cut_up",0.0))
    signal = pd.Series(
        np.where(oriented<lower,-1.0,np.where(oriented>upper,1.0,0.0)),
        index=numeric.index,
        name="direction_signal",
    )
    signal[numeric.isna()] = np.nan
    return signal
