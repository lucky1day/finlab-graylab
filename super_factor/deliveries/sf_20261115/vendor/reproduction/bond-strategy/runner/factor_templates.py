"""有边界的、可解释的国债因子模板工厂。

模板只按字段、家族和少量频率窗口展开，不把字段全量两两组合。GP 模板只编译
成现有两字段 genome 可表达的形状；SR 可用同一形状构造 Expression。模板分组
信息供 beam 做家族配额，raw lineage 则在候选入评估前统一校验。
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Iterable, Mapping

import pandas as pd

from operators import OPERATOR_REGISTRY, apply_operator


MAX_RAW_DEPENDENCIES = 5


@dataclass(frozen=True)
class TemplateCandidate:
    """一个有限模板实例及其审计字段。"""

    family: str
    candidate: Any
    raw_dependencies: tuple[str, ...]
    frequency: str


# 每族仅列经济含义清楚、当前算子注册表中能验证的结构。窗口由 period profile
# 和运行配置取交集，表内不展开任何字段笛卡尔积。
_SINGLE_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("level_and_smoothing", ("identity", "mean", "ema")),
    ("change_and_acceleration", ("diff", "pct", "acceleration")),
    ("standardized_trend", ("zscore", "robust_zscore", "trend_strength", "slope")),
    ("volatility", ("std", "volatility_change", "change_volatility", "volatility_ratio")),
    ("shock_and_asymmetry", ("shock_intensity", "change_asymmetry", "turning_point_rate", "sign_entropy")),
    ("persistence_and_efficiency", ("efficiency_ratio", "signed_run_length", "variance_ratio")),
    ("mean_reversion", ("mean_reversion", "range_position", "ema_deviation")),
    ("historical_position", ("history_percentile",)),
    ("tail_and_path_risk", ("tail_imbalance", "max_drawdown")),
)

_PAIR_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("maturity_spread", ("sub", "relative_spread", "normalized_spread")),
    ("maturity_curve_shape", ("rolling_residual", "rolling_beta", "rolling_alpha")),
    ("cross_series_dependence", ("rolling_corr", "rolling_spearman", "rolling_change_corr", "rolling_directional_agreement")),
    ("lead_lag_relationship", ("rolling_lagged_change_corr",)),
    ("cross_series_risk", ("rolling_tracking_error", "rolling_change_beta", "rolling_r2")),
    ("interaction_and_regime", ("mul", "regime_gate", "cross_signal", "signed_compare")),
    ("cross_frequency_relationship", ("sub", "normalized_spread", "rolling_corr")),
    ("relative_percentile", ("sub", "signed_compare")),
    ("percentile_vs_state", ("sub", "signed_compare")),
)


def period_window_profile(frequency: str) -> dict[str, tuple[int, ...]]:
    """返回以输入观测为单位的默认窗口：日、周、月各用各自的步长。"""
    name = str(frequency).lower()
    if name in {"daily", "day", "d"}:
        return {"lagged": (1, 5, 10, 20), "rolling": (5, 10, 20, 60)}
    if name in {"weekly", "week", "w"}:
        return {"lagged": (1, 2, 4, 8, 13), "rolling": (3, 4, 8, 13, 26)}
    if name in {"monthly", "month", "m"}:
        return {"lagged": (1, 2, 3, 6, 12), "rolling": (3, 6, 12, 18)}
    raise ValueError(f"Unsupported factor-template frequency: {frequency}")


def field_frequency(field: str, metadata: dict | None = None) -> str:
    """读取已知输入频率；无来源 metadata 时仅识别项目约定的 W__/M__ 前缀。"""
    columns = getattr(metadata, "metadata", metadata)
    info = columns.get(field, {}) if isinstance(columns, dict) else {}
    value = (info.get("frequency", info.get("target_frequency"))
             if isinstance(info, dict) else None)
    if value:
        return str(value).lower()
    if field.startswith("M__"):
        return "monthly"
    if field.startswith("W__"):
        return "weekly"
    return "daily"


def field_source_frequency(field: str, metadata: dict | None = None) -> str:
    """区分聚合值的来源频率与其输出频率，供跨来源家族识别。"""
    columns = getattr(metadata, "metadata", metadata)
    info = columns.get(field, {}) if isinstance(columns, dict) else {}
    source = info.get("source_frequency") if isinstance(info, dict) else None
    if source:
        return str(source).lower()
    if field.startswith(("W__D__", "M__D__")):
        return "daily"
    if field.startswith("M__W__"):
        return "weekly"
    if field.startswith("W__"):
        return "weekly"
    if field.startswith("M__"):
        return "monthly"
    return "daily"


def field_source_group(field: str, metadata: dict | None = None) -> str:
    """分组用于字段预算；来源频率映射不参与任何目标值筛选。"""
    columns = getattr(metadata, "metadata", metadata)
    info = columns.get(field, {}) if isinstance(columns, dict) else {}
    group = info.get("source_group") if isinstance(info, dict) else None
    if group:
        return str(group)
    if field.startswith("W__D__"):
        return "weekly_from_daily"
    if field.startswith("M__D__"):
        return "monthly_from_daily"
    if field.startswith("M__W__"):
        return "monthly_from_weekly"
    if field.startswith("W__"):
        return "weekly_native"
    if field.startswith("M__"):
        return "monthly_native"
    return "daily"


def stratified_field_cap(
    fields: Iterable[str],
    limit: int,
    *,
    metadata: dict | None = None,
) -> list[str]:
    """按来源频率轮流保留字段，尊重总预算且不扩充字段池。"""
    ordered = list(dict.fromkeys(str(field) for field in fields))
    cap = max(0, int(limit))
    if len(ordered) <= cap:
        return ordered
    groups = {
        "daily": [], "weekly_from_daily": [], "monthly_from_daily": [],
        "monthly_from_weekly": [], "weekly_native": [], "monthly_native": [],
    }
    for field in ordered:
        groups.setdefault(field_source_group(field, metadata), []).append(field)
    names = list(groups)
    output = []
    position = 0
    while len(output) < cap:
        advanced = False
        for name in names:
            if position < len(groups[name]):
                output.append(groups[name][position])
                advanced = True
                if len(output) == cap:
                    break
        if not advanced:
            break
        position += 1
    return output


def raw_dependencies_for_field(
    field: str,
    *,
    target_columns: Iterable[str] | Mapping[str, str] | None = None,
    metadata: dict | None = None,
) -> tuple[str, ...]:
    """展开单个模型字段的底层原始依赖。

    频率聚合字段优先使用其数据生产方写入的 `raw_dependencies`。CURVE 派生字段
    通过 frequency_operators 的中央 lineage helper 展开，目标列映射用于期限曲线。
    """
    columns = getattr(metadata, "metadata", metadata)
    info = columns.get(field, {}) if isinstance(columns, dict) else {}
    if isinstance(info, dict) and info.get("raw_dependencies") is not None:
        return tuple(dict.fromkeys(str(value) for value in info["raw_dependencies"]))
    try:
        from runner.frequency_operators import raw_dependencies_for_field as resolve
    except ImportError:
        resolve = None
    if resolve is not None:
        values = resolve(field, target_columns=target_columns, metadata=metadata)
        return tuple(dict.fromkeys(str(value) for value in values))
    if field.startswith("CURVE__"):
        raise RuntimeError(
            "CURVE lineage requires runner.frequency_operators.raw_dependencies_for_field"
        )
    return (str(field),)


def model_fields_for_candidate(candidate: Any) -> tuple[str, ...]:
    """Read the model's leaf fields before resolving source lineage or caches."""
    FactorGenome, Expression = _candidate_types()
    if isinstance(candidate, FactorGenome):
        fields = [candidate.y]
        if candidate.x is not None:
            fields.append(candidate.x)
        if candidate.z is not None:
            fields.append(candidate.z)
    else:
        fields = []

        def visit(node: Expression | None) -> None:
            if node is None:
                return
            if node.op == "raw":
                fields.append(str(node.field))
                return
            visit(node.left)
            visit(node.right)
            visit(node.third)

        visit(candidate)
    return tuple(dict.fromkeys(fields))


def raw_dependencies_for_candidate(
    candidate: Any,
    *,
    target_columns: Iterable[str] | Mapping[str, str] | None = None,
    metadata: dict | None = None,
) -> tuple[str, ...]:
    """按 AST 的叶字段并集展开来源依赖，而非按表面字段数计数。"""
    dependencies = []
    for field in model_fields_for_candidate(candidate):
        dependencies.extend(raw_dependencies_for_field(
            field, target_columns=target_columns, metadata=metadata
        ))
    return tuple(dict.fromkeys(dependencies))


def validate_quarterly_windows(candidate: Any, metadata: dict | None = None,
                               *, signal_policy: dict | None = None,
                               reference: Any = None) -> None:
    """Do not count a held quarterly state as fresh daily/weekly/monthly history."""
    FactorGenome, Expression = _candidate_types()
    quarterly = {field for field, info in (metadata or {}).items()
                 if info.get('native_frequency') == 'quarterly' or info.get('source_frequency') == 'quarterly'}
    if not quarterly:
        return
    if isinstance(candidate, dict):
        candidate = Expression.from_dict(candidate)
    if isinstance(reference, dict):
        reference = Expression.from_dict(reference)

    def pure_quarterly(node):
        fields = set(model_fields_for_candidate(node))
        return bool(fields) and fields <= quarterly

    for expression in (candidate, reference):
        if expression is None:
            continue
        if isinstance(expression, dict):
            expression = Expression.from_dict(expression)
        if isinstance(expression, FactorGenome):
            for field, operator in ((expression.y, expression.y_transform), (expression.x, expression.x_transform)):
                if field in quarterly and OPERATOR_REGISTRY[operator].uses_window:
                    raise ValueError('Quarterly history requires distinct statistical periods; use the supplied event percentile as a condition')
            if OPERATOR_REGISTRY[expression.mode].uses_window and pure_quarterly(expression):
                raise ValueError('Quarterly mode window cannot count repeated held states')
        else:
            for _, node in expression.walk():
                if node.window is not None and pure_quarterly(node):
                    raise ValueError('Quarterly history requires distinct statistical periods; use the supplied event percentile as a condition')
    method = (signal_policy or {}).get('method', (signal_policy or {}).get('policy_type'))
    if method in {'self_quantile', 'historical_quantile', 'past_k_trading_day_mean', 'rolling_quantile_band', 'zscore_band', 'asymmetric_hysteresis', 'percentile_pair'} and pure_quarterly(candidate):
        raise ValueError('Quarterly signal history cannot count repeated decisions; compare the event percentile with a fixed threshold')
    if method in {'reference_quantile', 'percentile_pair'} and reference is not None and pure_quarterly(reference):
        raise ValueError('Quarterly reference history cannot count repeated decisions; compare its precomputed event percentile directly')


def validate_conditional_units(candidate: Any, metadata: dict | None = None) -> None:
    """Validate new comparisons and both possible outputs, before any cache lookup."""
    from runner.comparison_context import _expression_spec
    from runner.comparison_signals import _require_comparable_units, expression_unit

    specification = _expression_spec(candidate)

    def visit(node):
        for child in ('left', 'right', 'third'):
            if node.get(child) is not None:
                visit(node[child])
        if node['op'] in {'gt', 'ge', 'lt', 'le'}:
            left, right = node['left'], node['right']
            if left['op'] != 'constant' and right['op'] != 'constant':
                _require_comparable_units(expression_unit(left, metadata or {}), expression_unit(right, metadata or {}))
        if node['op'] == 'if_else':
            right, third = node['right'], node['third']
            neutral = lambda branch: branch['op'] == 'constant' and branch['value'] == 0
            if not neutral(right) and not neutral(third):
                _require_comparable_units(expression_unit(right, metadata or {}), expression_unit(third, metadata or {}))

    visit(specification)


def candidate_within_raw_limit(
    candidate: Any,
    *,
    target_columns: Iterable[str] | Mapping[str, str] | None = None,
    metadata: dict | None = None,
    maximum: int = MAX_RAW_DEPENDENCIES,
) -> bool:
    try:
        return len(raw_dependencies_for_candidate(
            candidate, target_columns=target_columns, metadata=metadata
        )) <= int(maximum)
    except (ValueError, RuntimeError):
        # 未能证明 lineage 的候选直接淘汰；显式导出依赖时仍由上层看到错误。
        return False


def _candidate_types():
    """避免导入包时触发 GP/SR 的 eager miner import 循环。"""
    from gp.bond_gp.genome import FactorGenome
    from sr.bond_sr.expressions import Expression
    return FactorGenome, Expression


def _interleave_candidate_fields(
    candidates: list[TemplateCandidate], metadata: dict | None,
) -> list[TemplateCandidate]:
    """先轮换字段组合，再让同一字段下的多个算子进入模板预算。"""
    FactorGenome, Expression = _candidate_types()
    grouped: dict[tuple[str, ...], list[TemplateCandidate]] = {}
    for item in candidates:
        candidate = item.candidate
        if isinstance(candidate, FactorGenome):
            fields = list(model_fields_for_candidate(candidate))
        else:
            fields = []
            def visit(node: Expression | None):
                if node is None:
                    return
                if node.op == "raw":
                    fields.append(str(node.field))
                    return
                visit(node.left)
                visit(node.right)
                visit(node.third)
            visit(candidate)
        signature = tuple(sorted(set(fields)))
        grouped.setdefault(signature, []).append(item)
    keys = sorted(grouped, key=lambda fields: (
        tuple(sorted(field_source_group(field, metadata) for field in fields)), fields
    ))
    output = []
    positions = {key: 0 for key in keys}
    while True:
        added = False
        for key in keys:
            position = positions[key]
            if position < len(grouped[key]):
                output.append(grouped[key][position])
                positions[key] += 1
                added = True
        if not added:
            return output


def _operator_windows(
    operator: str,
    *,
    operators: dict,
    windows: Iterable[int],
    frequency: str,
) -> tuple[int | None, ...]:
    spec = OPERATOR_REGISTRY.get(operator)
    if spec is None:
        return ()
    if not spec.uses_window:
        return (None,)
    configured: Iterable[int] | None = None
    if spec.category == "lagged":
        configured = operators.get("lagged", {}).get(operator)
    if spec.category == "rolling":
        configured = operators.get("rolling_windows", {}).get(operator)
    profile = period_window_profile(frequency)
    defaults = profile["lagged" if spec.category == "lagged" else "rolling"]
    allowed = list(dict.fromkeys(int(value) for value in (configured or windows or defaults)))
    if not allowed:
        allowed = list(defaults)
    if spec.category == "rolling":
        allowed = [value for value in allowed if value >= 3]
    return tuple(value for value in allowed if value > 0)


def _single_candidate(field: str, operator: str, window: int | None, method: str):
    FactorGenome, Expression = _candidate_types()
    spec = OPERATOR_REGISTRY[operator]
    uses_window = spec.uses_window
    actual_window = int(window) if window is not None else 1
    if method == "GP":
        return FactorGenome(
            y=field, x=None, y_transform=operator, x_transform="identity",
            y_window=actual_window, x_window=1, mode="identity",
        )
    left = Expression.raw(field)
    return Expression(operator, left=left, window=actual_window if uses_window else None) if operator != "identity" else left


def _pair_candidate(
    left_field: str,
    right_field: str,
    left_transform: str,
    right_transform: str,
    operator: str,
    transform_window: int | None,
    mode_window: int | None,
    method: str,
    right_transform_window: int | None = None,
):
    FactorGenome, Expression = _candidate_types()
    spec = OPERATOR_REGISTRY[operator]
    left_spec, right_spec = OPERATOR_REGISTRY[left_transform], OPERATOR_REGISTRY[right_transform]
    lw = int(transform_window) if transform_window is not None else 1
    rw = int(right_transform_window if right_transform_window is not None else transform_window or 1)
    if method == "GP":
        return FactorGenome(
            y=left_field, x=right_field, y_transform=left_transform,
            x_transform=right_transform, y_window=lw, x_window=rw,
            mode=operator, mode_window=int(mode_window) if mode_window is not None else 1,
        )

    def unary(field: str, op: str, uses: bool, window: int) -> Expression:
        leaf = Expression.raw(field)
        return Expression(op, left=leaf, window=window if uses else None) if op != "identity" else leaf

    left = unary(left_field, left_transform, left_spec.uses_window, lw)
    right = unary(right_field, right_transform, right_spec.uses_window, rw)
    return Expression(
        operator, left=left, right=right,
        window=int(mode_window) if spec.uses_window and mode_window is not None else None,
    )


def build_template_candidates(
    fields: Iterable[str],
    *,
    method: str,
    operators: dict,
    frequency: str,
    windows: Iterable[int] = (),
    budget: int = 180,
    target_columns: Iterable[str] | Mapping[str, str] | None = None,
    metadata: dict | None = None,
    max_raw_dependencies: int = MAX_RAW_DEPENDENCIES,
    seed: int = 0,
    include_cross_frequency: bool = True,
) -> list[TemplateCandidate]:
    """按家族轮转展开候选，避免字段与窗口的笛卡尔积。"""
    method = method.upper()
    if method not in {"GP", "SR"}:
        raise ValueError("Template factory supports GP and SR genomes")
    field_list = list(dict.fromkeys(str(field) for field in fields))
    if not field_list or int(budget) <= 0:
        return []
    # 固定种子仅打散字段次序，频率/方法/配置变化时仍有可重现的独立候选池。
    import random
    rng = random.Random(f"factor-templates-v1|{int(seed)}|{frequency}|{method}")
    ordered_fields = list(field_list)
    rng.shuffle(ordered_fields)
    configured_windows = list(dict.fromkeys(int(value) for value in windows if int(value) > 0))

    def windows_for(native_frequency: str) -> tuple[int, ...]:
        native_profile = period_window_profile(native_frequency)
        if str(native_frequency).lower() == str(frequency).lower() and configured_windows:
            return tuple(configured_windows)
        return tuple(dict.fromkeys((*native_profile["lagged"], *native_profile["rolling"])))

    family_candidates: list[list[TemplateCandidate]] = []

    unary_allowed = set(operators.get("unary", ()))
    lagged_allowed = set(operators.get("lagged", {}))
    rolling_allowed = set(operators.get("rolling", ()))
    allowed_transforms = unary_allowed | lagged_allowed | rolling_allowed

    for family, operations in _SINGLE_FAMILIES:
        group = []
        for field in ordered_fields:
            field_freq = field_frequency(field, metadata)
            field_windows = windows_for(field_freq)
            for op in operations:
                if op not in allowed_transforms or op not in OPERATOR_REGISTRY:
                    continue
                spec = OPERATOR_REGISTRY[op]
                op_windows = _operator_windows(
                    op, operators=operators, windows=field_windows, frequency=field_freq
                )
                for window in op_windows:
                    candidate = _single_candidate(field, op, window, method)
                    if candidate_within_raw_limit(
                        candidate, target_columns=target_columns, metadata=metadata,
                        maximum=max_raw_dependencies,
                    ):
                        deps = raw_dependencies_for_candidate(
                            candidate, target_columns=target_columns, metadata=metadata
                        )
                        group.append(TemplateCandidate(family, candidate, deps, field_freq))
        if group:
            family_candidates.append(_interleave_candidate_fields(group, metadata))

    eligible_fields = [field for field in ordered_fields if candidate_within_raw_limit(
        _single_candidate(field, "identity", None, method),
        target_columns=target_columns, metadata=metadata, maximum=max_raw_dependencies,
    )]
    pair_fields = list(eligible_fields)
    rng.shuffle(pair_fields)
    # Several coprime ring strides expose different field relationships while
    # keeping the pair count linear in the field budget.
    pairs: list[tuple[str, str]] = []
    if len(pair_fields) > 1:
        hops = (1, 3, 7) if len(pair_fields) > 7 else (1,)
        pairs = [(pair_fields[index], pair_fields[(index + hop) % len(pair_fields)])
                 for hop in hops for index in range(len(pair_fields))]
        curve_fields = [field for field in pair_fields if field.startswith("CURVE__")]
        for index, field in enumerate(curve_fields):
            others = [item for item in curve_fields if item != field]
            if others:
                pairs.append((field, others[index % len(others)]))
    pairs = list(dict.fromkeys(pair for pair in pairs if pair[0] != pair[1]))
    target_codes = (set(target_columns.values()) if isinstance(target_columns, Mapping)
                    else set(target_columns or ()))

    def is_yield_curve_field(field: str) -> bool:
        if field in target_codes:
            return True
        if not field.startswith("CURVE__") or field.startswith("CURVE__funding_"):
            return False
        deps = set(raw_dependencies_for_field(field, target_columns=target_columns, metadata=metadata))
        return not target_codes or bool(deps) and deps.issubset(target_codes)

    curve_fields = [field for field in pair_fields if is_yield_curve_field(field)]
    curve_by_frequency: dict[str, list[str]] = {}
    for field in curve_fields:
        curve_by_frequency.setdefault(field_frequency(field, metadata), []).append(field)
    maturity_pairs = []
    if isinstance(target_columns, Mapping):
        def tenor_rank(item):
            match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*y\s*", str(item[0]).lower())
            return float(match.group(1)) if match else float("inf")
        ordered_anchors = [str(code) for _tenor, code in sorted(
            target_columns.items(), key=tenor_rank
        ) if str(code) in pair_fields]
        maturity_pairs.extend(zip(ordered_anchors, ordered_anchors[1:]))
    for freq_fields in curve_by_frequency.values():
        if len(freq_fields) > 1:
            maturity_pairs.extend((freq_fields[index], freq_fields[index + 1])
                                  for index in range(len(freq_fields) - 1))
    cross_frequency_pairs = []
    lineaged_fields: dict[tuple[str, ...], list[str]] = {}
    for field in pair_fields:
        deps = raw_dependencies_for_field(field, target_columns=target_columns, metadata=metadata)
        source_key = tuple(sorted(deps))
        if source_key:
            lineaged_fields.setdefault(source_key, []).append(field)
    for source_key, lineage_fields in sorted(lineaged_fields.items()):
        representatives: dict[tuple[str, str], list[str]] = {}
        for field in sorted(lineage_fields):
            clock = (field_frequency(field, metadata), field_source_frequency(field, metadata))
            representatives.setdefault(clock, []).append(field)
        preferred = ('level_last', 'change_last', 'level_slope', 'level_std')
        for clock, candidates in representatives.items():
            chosen = []
            for operator in preferred:
                match = next((field for field in candidates
                              if (metadata or {}).get(field, {}).get('operator') == operator), None)
                if match is not None:
                    chosen.append(match)
            representatives[clock] = list(dict.fromkeys([*chosen, *candidates]))[:4]
        clocks = sorted(representatives)
        for index, left_clock in enumerate(clocks):
            for right_clock in clocks[index + 1:]:
                if left_clock != right_clock:
                    left_fields, right_fields = representatives[left_clock], representatives[right_clock]
                    for offset in range(max(len(left_fields), len(right_fields))):
                        cross_frequency_pairs.append((left_fields[offset % len(left_fields)],
                                                      right_fields[offset % len(right_fields)]))
    maturity_pairs = list(dict.fromkeys(pair for pair in maturity_pairs if pair[0] != pair[1]))
    cross_frequency_pairs = list(dict.fromkeys(cross_frequency_pairs))
    binary_allowed = set(operators.get("binary", ()))
    for family, operations in _PAIR_FAMILIES:
        if family == "cross_frequency_relationship" and not include_cross_frequency:
            continue
        group = []
        compatible_pairs = []
        for left, right in pairs:
            left_frequency = field_frequency(left, metadata)
            right_frequency = field_frequency(right, metadata)
            if family == "maturity_spread" and (left, right) not in maturity_pairs and (right, left) not in maturity_pairs:
                continue
            if family == "maturity_curve_shape" and not (is_yield_curve_field(left) and is_yield_curve_field(right)):
                continue
            if family == "cross_frequency_relationship":
                if field_source_frequency(left, metadata) == field_source_frequency(right, metadata):
                    continue
                if (left, right) not in cross_frequency_pairs and (right, left) not in cross_frequency_pairs:
                    continue
            elif family not in {"maturity_spread", "maturity_curve_shape"} and left_frequency != right_frequency:
                continue
            compatible_pairs.append((left, right, left_frequency, right_frequency))
        if family == "maturity_spread":
            compatible_pairs = [(left, right, field_frequency(left, metadata), field_frequency(right, metadata))
                                for left, right in maturity_pairs]
        elif family == "maturity_curve_shape":
            compatible_pairs = [(left, right, field_frequency(left, metadata), field_frequency(right, metadata))
                                for left, right in maturity_pairs]
        elif family == "cross_frequency_relationship":
            compatible_pairs = [(left, right, field_frequency(left, metadata), field_frequency(right, metadata))
                                for left, right in cross_frequency_pairs]
        for pair_index, (left, right, left_frequency, right_frequency) in enumerate(compatible_pairs):
            pair_frequency = max((left_frequency, right_frequency),
                                 key=lambda item: {"daily": 0, "weekly": 1, "monthly": 2}.get(item, 0))
            for op_index, op in enumerate(operations):
                if op not in binary_allowed or op not in OPERATOR_REGISTRY:
                    continue
                spec = OPERATOR_REGISTRY[op]
                op_windows = _operator_windows(
                    op, operators=operators, windows=windows_for(pair_frequency) if spec.uses_window else (1,),
                    frequency=pair_frequency,
                )
                if not spec.uses_window:
                    op_windows = (None,)
                transform_ops = ["identity"]
                right_transform, right_window = "identity", None
                if family in {"relative_percentile", "percentile_vs_state"}:
                    if "history_percentile" not in allowed_transforms:
                        continue
                    transform_ops = ["history_percentile"]
                    if family == "relative_percentile":
                        right_transform = "history_percentile"
                        right_windows = _operator_windows(
                            right_transform, operators=operators,
                            windows=windows_for(right_frequency), frequency=right_frequency,
                        )
                        if not right_windows:
                            continue
                        right_window = right_windows[(pair_index + op_index) % len(right_windows)]
                    else:
                        from runner.comparison_signals import expression_unit
                        if expression_unit({"op": "raw", "field": right}, metadata or {}) != "dimensionless":
                            continue
                if family in {"interaction_and_regime", "cross_frequency_relationship"}:
                    transform_ops = ["identity", *[value for value in ("diff", "zscore", "trend_strength")
                                                     if value in allowed_transforms]]
                # 依家族/输入序号轮换窗口和变换，不跨所有参数求积。
                transform_op = transform_ops[(pair_index + op_index) % len(transform_ops)]
                transform_window_pool = windows_for(left_frequency) or (1,)
                transform_window = transform_window_pool[(pair_index + op_index) % len(transform_window_pool)]
                transform_spec = OPERATOR_REGISTRY[transform_op]
                if not transform_spec.uses_window:
                    transform_window_value = None
                else:
                    valid = _operator_windows(transform_op, operators=operators,
                                             windows=windows_for(left_frequency),
                                             frequency=left_frequency)
                    if not valid:
                        continue
                    transform_window = valid[(pair_index + op_index) % len(valid)]
                    transform_window_value = transform_window
                for mode_window in op_windows[:1]:
                    candidate = _pair_candidate(
                        left, right, transform_op, right_transform, op,
                        transform_window_value, mode_window, method,
                        right_transform_window=right_window,
                    )
                    if candidate_within_raw_limit(
                        candidate, target_columns=target_columns, metadata=metadata,
                        maximum=max_raw_dependencies,
                    ):
                        deps = raw_dependencies_for_candidate(
                            candidate, target_columns=target_columns, metadata=metadata
                        )
                        group.append(TemplateCandidate(family, candidate, deps, pair_frequency))
        if group:
            family_candidates.append(_interleave_candidate_fields(group, metadata))

    # 每轮从每一家族取一个，达到预算即停；先保证多家族覆盖，再补高容量家族。
    output: list[TemplateCandidate] = []
    positions = [0] * len(family_candidates)
    seen = set()
    while len(output) < int(budget):
        advanced = False
        for index, group in enumerate(family_candidates):
            while positions[index] < len(group):
                item = group[positions[index]]
                positions[index] += 1
                signature = item.candidate
                if signature in seen:
                    continue
                seen.add(signature)
                output.append(item)
                advanced = True
                break
            if len(output) >= int(budget):
                break
        if not advanced:
            break
    return output


def family_for_candidate(candidate: FactorGenome | Expression, templates: Iterable[TemplateCandidate]) -> str:
    """取候选模板家族；派生表达式继承其左侧分支家族，便于 SR beam 分组。"""
    FactorGenome, Expression = _candidate_types()
    by_candidate = {item.candidate: item.family for item in templates}
    if candidate in by_candidate:
        return by_candidate[candidate]
    if isinstance(candidate, Expression) and candidate.left is not None:
        return family_for_candidate(candidate.left, templates)
    if isinstance(candidate, FactorGenome):
        if candidate.mode != "identity":
            return "interaction_and_regime"
        if candidate.y_transform == "identity":
            return "level_and_smoothing"
        for family, operations in _SINGLE_FAMILIES:
            if candidate.y_transform in operations:
                return family
    return "other"


def evaluate_native_expression(
    candidate: Any,
    frames_by_frequency: Mapping[str, Any],
    *,
    evaluation_index,
    metadata: dict | None = None,
    cache: dict | None = None,
):
    """在各字段原生时钟上计算分支，再按可用时间向后对齐。

    `frames_by_frequency` 的值可以是 DataFrame 或 FrequencyFeatureFrame；后者只读
    `.values` 原生行。混频二元算子使用较低频分支的 index，分支值仅 backward-asof。
    条件与比较表达式可响应非交易日状态发布；其父级滚动算子仍按市场分支的
    原生观测计数，不把状态发布时承接的行情当成一个新增日频样本。
    """
    FactorGenome, Expression = _candidate_types()
    if isinstance(candidate, FactorGenome):
        def wrap(field: str, operator: str, window: int):
            node = Expression.raw(field)
            spec = OPERATOR_REGISTRY[operator]
            return (Expression(operator, left=node, window=window if spec.uses_window else None)
                    if operator != "identity" else node)
        left = wrap(candidate.y, candidate.y_transform, candidate.y_window)
        if candidate.mode == "identity":
            expression = left
        else:
            right = wrap(candidate.x, candidate.x_transform, candidate.x_window)
            mode = OPERATOR_REGISTRY[candidate.mode]
            expression = Expression(
                candidate.mode, left=left, right=right,
                window=(candidate.mode_window or candidate.y_window) if mode.uses_window else None,
                third=(Expression.raw(candidate.z) if candidate.z is not None else Expression.constant(0.0))
                if mode.arity == 3 else None,
            )
    else:
        expression = candidate

    aliases = {"d": "daily", "day": "daily", "w": "weekly", "week": "weekly",
               "m": "monthly", "month": "monthly"}
    rank = {"daily": 0, "weekly": 1, "monthly": 2}
    normalized_frames = {}
    for key, value in frames_by_frequency.items():
        if isinstance(value, pd.DataFrame):
            frame = value
        else:
            frame = getattr(value, "values", None)
        if not isinstance(frame, pd.DataFrame):
            raise TypeError("native frequency frames must expose a pandas DataFrame values")
        normalized_frames[aliases.get(str(key).lower(), str(key).lower())] = frame
    result_cache = cache if cache is not None else {}

    def statistical_clock(node, frequency, fallback):
        conditional_ops = {"if_else", "gt", "ge", "lt", "le", "logical_and", "logical_or"}
        nodes = [child for _, child in node.walk()]
        if not any(child.op in conditional_ops for child in nodes):
            return fallback
        clock = pd.DatetimeIndex([])
        for child in nodes:
            if child.op != "raw" or aliases.get(field_frequency(child.field, metadata), field_frequency(child.field, metadata)) != frequency:
                continue
            info = (metadata or {}).get(child.field, {})
            if info.get("source_frequency", info.get("native_frequency")) == "quarterly":
                continue
            frame = normalized_frames[frequency]
            clock = clock.union(pd.DatetimeIndex(info.get("_native_index", frame.index)))
        return clock.intersection(fallback) if len(clock) else fallback

    def evaluate_node(node: Expression):
        if node in result_cache:
            return result_cache[node]
        if node.op == "raw":
            field = str(node.field)
            frequency = field_frequency(field, metadata)
            frequency = aliases.get(frequency, frequency)
            frame = normalized_frames.get(frequency)
            if frame is None or field not in frame:
                raise KeyError(f"No native {frequency} values for {field}")
            info = (metadata or {}).get(field, {})
            native_index = info.get("_native_index", frame.index)
            result = (frame[field].reindex(native_index).astype(float), frequency)
        elif node.op == "constant":
            node.validate()
            result = (float(node.value), None)
        else:
            left_values, left_frequency = evaluate_node(node.left)
            if node.right is None:
                if left_frequency is None:
                    clock = pd.DatetimeIndex([])
                    for frame in normalized_frames.values():
                        clock = clock.union(frame.index)
                    left_values = pd.Series(left_values, index=clock, dtype=float)
                    left_frequency = "daily"
                if OPERATOR_REGISTRY[node.op].uses_window:
                    clock = statistical_clock(node, left_frequency, left_values.index)
                    left_values = left_values.sort_index().reindex(clock, method="ffill")
                value = apply_operator(node.op, left_values, window=node.window)
                result = (value, left_frequency)
            else:
                right_values, right_frequency = evaluate_node(node.right)
                branches = [(left_values, left_frequency), (right_values, right_frequency)]
                if node.third is not None:
                    branches.append(evaluate_node(node.third))
                observed = [(value, frequency) for value, frequency in branches if frequency is not None]
                if not observed:
                    clock = pd.DatetimeIndex([])
                    for frame in normalized_frames.values():
                        clock = clock.union(frame.index)
                    result_frequency = "daily"
                elif node.third is not None or node.op in {"gt", "ge", "lt", "le", "logical_and", "logical_or"}:
                    # Conditions react when either an available state or a fast branch updates.
                    # Constant thresholds contribute no observations to the history clock.
                    result_frequency = min((frequency for _, frequency in observed), key=rank.get)
                    clock = observed[0][0].index
                    for value, _ in observed[1:]:
                        clock = clock.union(value.index)
                else:
                    result_frequency = max((frequency for _, frequency in observed), key=rank.get)
                    clock = observed[0][0].index
                    for value, frequency in observed[1:]:
                        if frequency == result_frequency:
                            clock = value.index if observed[0][1] != frequency else clock.union(value.index)
                if OPERATOR_REGISTRY[node.op].uses_window:
                    clock = statistical_clock(node, result_frequency, clock)
                # Series.reindex(method="ffill") 只从已观测日期向后承接，首笔发布前仍缺失。
                aligned = [(value.sort_index().reindex(clock, method="ffill")
                            if frequency is not None else pd.Series(value, index=clock, dtype=float))
                           for value, frequency in branches]
                value = apply_operator(
                    node.op, aligned[0], aligned[1], window=node.window,
                    third=aligned[2] if len(aligned) == 3 else None,
                )
                result = (value, result_frequency)
        result_cache[node] = result
        return result

    values, _frequency = evaluate_node(expression)
    if _frequency is None:
        return pd.Series(values, index=evaluation_index, dtype=float)
    return values.sort_index().reindex(evaluation_index, method="ffill")


def grouped_beam(
    records: Iterable,
    *,
    width: int,
    family_of: Callable,
    quota_per_family: int = 2,
) -> list:
    """先按家族配额选，再用剩余宽度补分，避免单一家族垄断 beam。"""
    ordered = list(records)
    selected = []
    counts: dict[str, int] = {}
    selected_ids = set()
    for item in ordered:
        family = str(family_of(item))
        if counts.get(family, 0) >= max(1, int(quota_per_family)):
            continue
        selected.append(item)
        selected_ids.add(id(item))
        counts[family] = counts.get(family, 0) + 1
        if len(selected) >= int(width):
            return selected
    for item in ordered:
        if id(item) in selected_ids:
            continue
        selected.append(item)
        if len(selected) >= int(width):
            break
    return selected
