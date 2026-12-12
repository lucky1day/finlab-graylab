"""Train-only search for periodic targets; operators retain daily semantics."""
from __future__ import annotations

from dataclasses import asdict, replace
import math
import json
import hashlib
import random
from bisect import bisect_left, bisect_right, insort
from collections import deque
from pathlib import Path

import numpy as np
import pandas as pd

from gp.bond_gp.genome import FactorGenome, allowed_windows, crossover, evaluate_genome, mutate, random_genome
from gp.bond_gp.nsga2 import rank_population
from operators import OPERATOR_REGISTRY, configured_unary
from runner.factor_templates import (
    build_template_candidates,
    candidate_within_raw_limit,
    evaluate_native_expression,
    family_for_candidate,
    field_frequency,
    field_source_frequency,
    raw_dependencies_for_candidate,
    stratified_field_cap,
    validate_quarterly_windows,
    validate_conditional_units,
)
from runner.bond_data import (
    OVERLAP_TEST_SPLIT_CONTRACT,
    PERIODIC_RESEARCH_V7,
    resolve_period_end,
)
from runner.candidate_lock import (
    build_candidate_lock,
    candidate_id,
    candidate_set_sha256,
)
from runner.periodic_factor_naming import periodic_factor_presentation
from runner.research_contract import (UNIFIED_RESEARCH_CONTRACT, UNIFIED_SPLIT_CONTRACT,
                                      PERIODIC_SEARCH_CONTRACT, ADMISSION_POLICY_VERSION, gate_failures, policy_for_frequency)
from runner.stability import realized_ic_stability
from runner.factor_statistics import IC_STATISTICS_VERSION, icir_objective
from runner.comparison_signals import apply_comparison_signal, comparison_score
from runner.comparison_context import expr_unit, resolve_comparison
from sr.bond_sr.expressions import Expression, conditional_factory, evaluate, math_factory, pair_factory, ts_factory


K_DAYS_BY_FREQUENCY = {
    'weekly': (5, 10, 20, 40, 60),
    'monthly': (10, 20, 40, 60, 120),
}


def _llm_expression(value: dict, fields: list[str], operators: dict) -> Expression:
    allowed = (set(operators.get('unary', [])) | set(operators.get('lagged', {}))
               | set(operators.get('rolling', [])) | set(operators.get('binary', []))
               | set(operators.get('ternary', [])))
    def validate(node: Expression, depth: int) -> None:
        if depth > 4:
            raise ValueError('Expression exceeds depth limit')
        if node.op == 'raw':
            if node.field not in fields:
                raise ValueError('Unknown input field')
            return
        if node.op == 'constant':
            node.validate()
            return
        if node.op not in allowed:
            raise ValueError('Operator is not allowed')
        spec = OPERATOR_REGISTRY[node.op]
        if (node.left is None or (node.right is not None) != (spec.arity >= 2)
                or (node.third is not None) != (spec.arity == 3)):
            raise ValueError('Operator arity mismatch')
        if spec.uses_window != (node.window is not None) or (node.window is not None and not 1 <= node.window <= 120):
            raise ValueError('Operator window mismatch')
        validate(node.left, depth + 1)
        if node.right is not None:
            validate(node.right, depth + 1)
        if node.third is not None:
            validate(node.third, depth + 1)
    expression = Expression.from_dict(value)
    validate(expression, 1)
    return expression


def _llm_candidates(*, method: str, fields: list[str], operators: dict, target_kind: str,
                    tenor: str, feedback: list[dict], count: int,
                    field_metadata: dict | None = None, signal_comparison: dict | None = None,
                    experiment_seed: int | None = None) -> list[Expression]:
    from runner.codex_llm import codex_request_scope, request_codex_json

    target_description = ('the next-period direction of a Chinese Treasury yield change'
                          if target_kind.endswith('_change') else 'a periodic Chinese Treasury yield target')
    system = (f'Generate research factor expressions for {target_description}. '
              'Use only the supplied fields and operators. Output JSON with a candidates array of expression trees. '
              'Each raw node is {"op":"raw","field":"FIELD"}; operator nodes have op, left, '
              'optional right, third for if_else(condition,left_when_true,right_when_false), '
              'and optional integer window. Constants are {"op":"constant","value":0.5}. '
              'history_percentile compares with strictly prior observations. '
              'Prefer distinct economically plausible hypotheses. '
              'Do not invent fields or use future labels. '
              'Maximum tree depth is 4; window must be an integer from 1 to 120. '
              'Only operators marked uses_window may include a window; every such operator needs one.')
    if experiment_seed is not None:
        system += ('Training feedback uses aligned continuous Spearman IC, action direction accuracy, '
                   'and IC sign stability in fixed complete native decision windows. '
                   'Use all three criteria, favor stable positive IC, and treat an unavailable stability '
                   'estimate as unknown. The experiment_seed and hypothesis_order define this independent search.')
    if signal_comparison:
        system += ('The supplied signal_comparison is frozen for this run. Historical windows count '
                   'native decision observations and exclude the current observation.')
    elif target_kind.endswith('_change'):
        system += ('At each nominal decision date, compare the current factor value with the mean of the '
                   'previous k actual trading-day values (excluding the decision date). '
                   'Only information released by that decision date is available; k and direction are '
                   'selected from training-period data and then frozen for the test period.')
    user = json.dumps({
        'method': method, 'target_kind': target_kind, 'tenor': tenor, 'fields': fields,
        'operators': operators, 'candidate_count': count, 'training_feedback': feedback,
        'operator_contract': [{'name': name, 'arity': OPERATOR_REGISTRY[name].arity,
                               'uses_window': OPERATOR_REGISTRY[name].uses_window}
                              for name in sorted(set(operators.get('unary', [])) | set(operators.get('lagged', {}))
                                  | set(operators.get('rolling', [])) | set(operators.get('binary', []))
                                  | set(operators.get('ternary', [])))],
        'signal_comparison': signal_comparison, 'experiment_seed': experiment_seed,
        'hypothesis_order': random.Random(experiment_seed).sample(
            ['trend', 'mean_reversion', 'curve_shape', 'liquidity', 'relative_rank'], 5),
        'field_catalog': [{'field': name, **{key: (field_metadata or {}).get(name, {}).get(key)
            for key in ('display_name', 'definition', 'unit', 'frequency', 'source_frequency', 'input_availability_mode')}}
            for name in fields],
    }, ensure_ascii=False)
    with codex_request_scope(f'periodic_{method.lower()}_{target_kind}', max_attempts=3):
        for attempt in range(3):
            response = request_codex_json(system, user)
            values = response.get('candidates') if isinstance(response, dict) else None
            expressions = []
            errors = []
            if isinstance(values, list):
                for value in values[:count * 2]:
                    try:
                        expressions.append(_llm_expression(value, fields, operators))
                    except (TypeError, ValueError, KeyError) as exc:
                        errors.append(str(exc))
                        continue
            if expressions:
                return list(dict.fromkeys(expressions))
            user += ('\nThe previous answer contained no valid candidate trees. '
                     'Return a candidates array with the exact permitted fields and operators. '
                     'Validation errors: ' + json.dumps(errors[:8], ensure_ascii=False))
    raise ValueError('Periodic LLM produced no valid expressions after three attempts')


def _expression_paths(expression: Expression, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    paths = [path]
    if expression.left is not None:
        paths.extend(_expression_paths(expression.left, path + ('left',)))
    if expression.right is not None:
        paths.extend(_expression_paths(expression.right, path + ('right',)))
    if expression.third is not None:
        paths.extend(_expression_paths(expression.third, path + ('third',)))
    return paths


def _subtree(expression: Expression, path: tuple[str, ...]) -> Expression:
    for side in path:
        expression = getattr(expression, side)
    return expression


def _replace_subtree(expression: Expression, path: tuple[str, ...], subtree: Expression) -> Expression:
    if not path:
        return subtree
    side = path[0]
    return replace(expression, **{side: _replace_subtree(getattr(expression, side), path[1:], subtree)})


def _evolve_expression(left: Expression, right: Expression, rng: random.Random,
                       fields: list[str], operators: dict) -> Expression:
    # Recombine two scored parents, then mutate one node. Validation bounds the
    # tree and keeps the configured operator/field surface intact.
    crossover_path = rng.choice(_expression_paths(left))
    donor_path = rng.choice(_expression_paths(right))
    child = _replace_subtree(left, crossover_path, _subtree(right, donor_path))
    mutation_path = rng.choice(_expression_paths(child))
    node = _subtree(child, mutation_path)
    choices = [Expression.raw(field) for field in fields if node.op != 'raw' or field != node.field]
    choices.extend(Expression(op, left=node) for op in operators.get('unary', []))
    choices.extend(Expression(op, left=node, window=int(window))
                   for op, windows in operators.get('lagged', {}).items() for window in windows)
    choices.extend(Expression(op, left=node, window=5) for op in operators.get('rolling', []))
    rng.shuffle(choices)
    for replacement in choices:
        candidate = _replace_subtree(child, mutation_path, replacement)
        try:
            _llm_expression(candidate.to_dict(), fields, operators)
        except ValueError:
            continue
        if candidate != left and candidate != right:
            return candidate
    try:
        _llm_expression(child.to_dict(), fields, operators)
    except ValueError:
        return left
    return child


def _expression_formula(expression):
    """Display every parameter, including windows on binary operators."""
    if expression.op == 'raw':
        return str(expression.field)
    if expression.op == 'constant':
        return format(float(expression.value), '.15g')
    arguments = [_expression_formula(expression.left)]
    if expression.right is not None:
        arguments.append(_expression_formula(expression.right))
    if expression.third is not None:
        arguments.append(_expression_formula(expression.third))
    if expression.window is not None:
        arguments.append(str(expression.window))
    return f"{expression.op}({','.join(arguments)})"


def _candidate_fingerprint(candidate):
    return {
        'formula': candidate.formula() if isinstance(candidate, FactorGenome)
        else _expression_formula(candidate),
        'specification': asdict(candidate) if isinstance(candidate, FactorGenome)
        else candidate.to_dict(),
    }


def _candidate_fingerprints(candidates):
    values = [_candidate_fingerprint(candidate) for candidate in candidates]
    unique = {item['formula']: item for item in values}
    return {
        'ordered_candidates': [item['formula'] for item in values],
        'sequence_sha256': candidate_set_sha256(values),
        'set_sha256': candidate_set_sha256([unique[key] for key in sorted(unique)]),
    }


def _sr_pair_anchor_records(records: list[dict], limit: int, metadata: dict | None = None) -> list[dict]:
    """Spread training-ranked SR anchors across families and native/source clocks."""
    remaining = list(records)
    selected = []
    seen_families = set()
    seen_clocks = set()
    while remaining and len(selected) < max(0, limit):
        def clocks(record):
            return {(frequency, field_source_frequency(field, metadata))
                    for field, frequency in record['input_frequencies'].items()}

        index = min(range(len(remaining)), key=lambda position: (
            remaining[position]['template_family'] in seen_families,
            clocks(remaining[position]).issubset(seen_clocks),
            position,
        ))
        record = remaining.pop(index)
        selected.append(record)
        seen_families.add(record['template_family'])
        seen_clocks.update(clocks(record))
    return selected


def _family_matches_target(item, family: str, target_code: str | None) -> bool:
    """受保护的期限关系模板必须包含当前期限的收益率原始字段。"""
    if family not in {"maturity_spread", "maturity_curve_shape"}:
        return True
    if not target_code:
        return False
    dependencies = (item.get("raw_dependencies", ()) if isinstance(item, dict)
                    else getattr(item, "raw_dependencies", ()))
    return target_code in dependencies


def _select_periodic_template_seeds(
    template_candidates,
    count: int,
    *,
    protected_families: tuple[str, ...],
    family_quota: int,
    target_code: str | None,
    seed: int,
) -> tuple[list, dict[str, int]]:
    """先为指定模板家族留种，再用现有候选补满种群预算。

    候选工厂已按字段池和原始字段上限筛选；这里仅选择候选。
    """
    count = max(0, int(count))
    rng = random.Random(f"periodic-gp-template-seeds-v1|{int(seed)}")
    selected = []
    selected_candidates = set()
    selected_by_family = {family: 0 for family in protected_families}
    for family in protected_families:
        if len(selected) >= count:
            break
        eligible = [item for item in template_candidates
                    if item.family == family
                    and item.candidate not in selected_candidates
                    and _family_matches_target(item, family, target_code)]
        rng.shuffle(eligible)
        for item in eligible[:max(0, int(family_quota))]:
            if len(selected) >= count:
                break
            selected.append(item)
            selected_candidates.add(item.candidate)
            selected_by_family[family] += 1
    for item in template_candidates:
        if len(selected) >= count:
            break
        if item.candidate in selected_candidates:
            continue
        selected.append(item)
        selected_candidates.add(item.candidate)
    return selected, selected_by_family


def _expression_raw_fields(expression: Expression) -> list[str]:
    if expression.op == 'raw':
        return [str(expression.field)]
    fields = _expression_raw_fields(expression.left) if expression.left is not None else []
    if expression.right is not None:
        fields.extend(_expression_raw_fields(expression.right))
    if expression.third is not None:
        fields.extend(_expression_raw_fields(expression.third))
    return list(dict.fromkeys(fields))


def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return pd.Timestamp(value).isoformat()
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, np.integer):
        return int(value)
    return value


def _bounds(periods, name, *, latest_available=None):
    if name in periods:
        value = periods[name]
        bounds = (value['start'], value['end']) if isinstance(value, dict) else value
    else:
        bounds = (periods[name + '_start'], periods[name + '_end'])
    start, end = bounds
    end = resolve_period_end(end, latest_available) if latest_available is not None else pd.Timestamp(end)
    return pd.Timestamp(start), end


def _ic(x, y):
    return float(x.corr(y, method='spearman')) if x.nunique() > 1 and y.nunique() > 1 else float('nan')


def _historical_percentile(values: pd.Series, lookback: int, min_history: int) -> pd.Series:
    """Rank each periodic observation against earlier observations only."""
    ordered, history, result = [], deque(), []
    for value in values:
        result.append((bisect_left(ordered, value) + bisect_right(ordered, value)) / (2 * len(ordered))
                      if np.isfinite(value) and len(ordered) >= min_history else np.nan)
        if np.isfinite(value):
            insort(ordered, float(value))
            history.append(float(value))
            if len(history) > lookback:
                ordered.pop(bisect_left(ordered, history.popleft()))
    return pd.Series(result, index=values.index, dtype=float)


def _direction_signal(percentile: pd.Series, direction: int) -> pd.Series:
    # 仅用于读取/复算旧历史百分位载荷；新结果使用 _past_k_mean_signal。
    return pd.Series(np.where(percentile.isna(), np.nan,
                              np.where(percentile > .5, direction,
                                       np.where(percentile < .5, -direction, 0))),
                     index=percentile.index, dtype=float)


def _past_k_mean_values(raw_daily: pd.Series, decision_dates, trading_dates,
                        k_days: int, *, current_values: pd.Series | None = None
                        ) -> tuple[pd.Series, pd.Series]:
    """按决策时点取当前值，并按真实交易日计算严格过去 k 日均值。

    原生周/月因子可在非交易名义决策日发布；调用方应直接按决策日求
    ``current_values``。均值始终只看决策日之前的实际交易日序列。
    """
    k_days = int(k_days)
    if k_days < 1:
        raise ValueError('k_days must be a positive integer')
    daily = raw_daily.copy().astype(float)
    daily.index = pd.DatetimeIndex(pd.to_datetime(daily.index)).normalize()
    trade_index = pd.DatetimeIndex(pd.to_datetime(trading_dates)).normalize()
    trade_index = trade_index.drop_duplicates().sort_values()
    daily = daily[~daily.index.duplicated(keep='last')].sort_index().reindex(trade_index)
    values = daily.to_numpy(dtype=float)
    rolling_mean = pd.Series(values, index=trade_index).rolling(
        k_days, min_periods=k_days
    ).mean().to_numpy(dtype=float)

    decisions = pd.DatetimeIndex(pd.to_datetime(decision_dates)).normalize()
    trade_ns = trade_index.asi8
    decision_ns = decisions.asi8
    left = np.searchsorted(trade_ns, decision_ns, side='left')
    current_position = np.searchsorted(trade_ns, decision_ns, side='right') - 1
    mean_position = left - 1
    past_mean = np.full(len(decisions), np.nan, dtype=float)
    has_mean = mean_position >= 0
    past_mean[has_mean] = rolling_mean[mean_position[has_mean]]
    if current_values is None:
        # 兼容旧调用：将日频值按实际交易日向后对齐至名义决策日。
        current = np.full(len(decisions), np.nan, dtype=float)
        has_current = current_position >= 0
        current[has_current] = values[current_position[has_current]]
    else:
        if isinstance(current_values, pd.Series):
            decision_values = current_values.copy().astype(float)
            decision_values.index = pd.DatetimeIndex(
                pd.to_datetime(decision_values.index)
            ).normalize()
            decision_values = decision_values[~decision_values.index.duplicated(keep='last')]
            current = decision_values.reindex(decisions).to_numpy(dtype=float)
        else:
            current = np.asarray(current_values, dtype=float)
            if current.shape != (len(decisions),):
                raise ValueError('current_values must align with decision_dates')
    return (pd.Series(current, index=pd.DatetimeIndex(decisions, name='signal_date')),
            pd.Series(past_mean, index=pd.DatetimeIndex(decisions, name='signal_date')))


def _past_k_mean_signal(raw_daily: pd.Series, decision_dates, trading_dates,
                        k_days: int, direction: int, *,
                        current_values: pd.Series | None = None) -> pd.Series:
    """高于历史均值沿训练方向，否则（含相等）反向；仅用决策时可见值。"""
    current, past_mean = _past_k_mean_values(
        raw_daily, decision_dates, trading_dates, k_days,
        current_values=current_values,
    )
    available = current.notna() & past_mean.notna()
    result = pd.Series(np.nan, index=current.index, dtype=float)
    result.loc[available & current.gt(past_mean)] = int(direction)
    result.loc[available & current.le(past_mean)] = -int(direction)
    return result


def _k_days_grid(parameters: dict, target_frequency: str) -> tuple[int, ...]:
    expected = K_DAYS_BY_FREQUENCY.get(target_frequency)
    if expected is None:
        raise ValueError(f'No k_days grid for target frequency {target_frequency!r}')
    configured = parameters.get('signal', {}).get('k_days')
    if configured is None:
        return expected
    actual = tuple(int(value) for value in configured)
    if actual != expected:
        raise ValueError(f'signal.k_days for {target_frequency} must be {list(expected)}')
    return expected


def fit_periodic_signal(score, target, *, min_observations, min_coverage,
                        orientation=None, coverage_denominator=None):
    """Fit a periodic score using training labels and available-target coverage.

    The planned observation grid is retained separately for statistical admission.
    A supplied denominator preserves the coverage convention of older contracts.
    """
    target = target.reindex(score.index).replace([np.inf, -np.inf], np.nan)
    pair = pd.concat({'x': score, 'y': target}, axis=1).replace([np.inf, -np.inf], np.nan).dropna()
    denominator = int(target.notna().sum()) if coverage_denominator is None else coverage_denominator
    if (len(pair) < min_observations or not denominator
            or len(pair) / denominator < min_coverage or pair.x.nunique() < 2):
        return None
    ic = _ic(pair.x, pair.y)
    variance = float(pair.x.var(ddof=0))
    if not np.isfinite(ic) or not np.isfinite(variance) or variance <= 0:
        return None
    slope = float(((pair.x - pair.x.mean()) * (pair.y - pair.y.mean())).mean() / variance)
    intercept = float(pair.y.mean() - slope * pair.x.mean())
    if not np.isfinite(slope) or not np.isfinite(intercept):
        return None
    return {'pair': pair, 'ic': ic, 'slope': slope, 'intercept': intercept,
            'direction': orientation if orientation is not None else 1 if ic >= 0 else -1,
            'factor_coverage': len(pair) / denominator, 'available_target_n_obs': int(target.notna().sum())}


def _metrics(x, y, prediction, signal=None):
    columns = {'factor': x, 'y': y, 'prediction': prediction}
    if signal is not None:
        columns['signal'] = signal
    valid = pd.concat(columns, axis=1).replace([np.inf, -np.inf], np.nan).dropna()
    error = valid.prediction - valid.y
    result = {'n_observations': len(valid), 'ic': _ic(valid.factor, valid.y),
              'mae': float(error.abs().mean()), 'rmse': float(np.sqrt((error ** 2).mean()))}
    if signal is not None:
        actions = pd.concat({'signal': signal, 'y': y}, axis=1).replace([np.inf, -np.inf], np.nan).dropna()
        traded = actions[actions.signal.ne(0)]
        longs = int(traded.signal.gt(0).sum())
        shorts = int(traded.signal.lt(0).sum())
        result.update(signal_observations=len(actions), directional_n_obs=len(traded),
                      directional_accuracy=float((np.sign(traded.y) == traded.signal).mean()) if len(traded) else None,
                      trade_rate=len(traded) / len(actions) if len(actions) else None,
                      coverage=len(actions) / len(y) if len(y) else None,
                      direction_balance=2 * min(longs, shorts) / len(traded) if len(traded) else None)
    return result


def _periodic_template_seeds(rng, fields, transforms, windows, modes, count):
    """Spread simple, causal GP seeds across fields without using target values."""
    families = [("unary", op, window) for op, window in (
        ("diff", 5), ("zscore", 20), ("trend_strength", 10),
        ("turning_point_rate", 5), ("change_asymmetry", 20),
    ) if op in transforms]
    families += [("binary", op, window) for op, window in (
        ("relative_spread", 1), ("rolling_residual", 20), ("regime_gate", 1),
    ) if op in modes and len(fields) > 1]
    if not families or not fields:
        return []
    candidates = []
    for offset in range(len(fields) * len(families)):
        kind, op, preferred = families[offset % len(families)]
        field = fields[offset % len(fields)]
        valid = allowed_windows(op, windows)
        if not valid:
            continue
        window = min(valid, key=lambda value: (abs(value - preferred), value))
        if kind == "unary":
            candidate = FactorGenome(field, None, op, "identity", window, 1, "identity")
        else:
            curve = field.startswith("CURVE__")
            alternatives = [other for other in fields if other != field and other.startswith("CURVE__") != curve]
            partner = rng.choice(alternatives or [other for other in fields if other != field])
            candidate = FactorGenome(field, partner, "identity", "identity", 1, 1, op, mode_window=window)
        candidates.append(candidate)
    return list(dict.fromkeys(candidates))[:count]


def _native_frequency_frames(dataset, target_frequency):
    """把 loader 原生帧按值频率归组；不创建或前填任何新聚合列。"""
    raw_frames = getattr(dataset, 'frequency_frames', {}) or {}
    values_by_frequency = {}
    metadata = {}
    has_native = False
    for frame in raw_frames.values():
        frequency = str(frame.target_frequency).lower()
        if frequency not in {'weekly', 'monthly'}:
            continue
        if target_frequency == 'weekly' and frequency != 'weekly':
            continue
        if target_frequency == 'monthly' and frequency not in {'weekly', 'monthly'}:
            continue
        has_native = True
        values_by_frequency.setdefault(frequency, []).append(frame.values)
        metadata.update({column: {**info, '_native_index': frame.values.index}
                         for column, info in frame.metadata.items()})
    frames = {'daily': dataset.features.loc[:, [
        column for column in dataset.features if not str(column).startswith(('W__', 'M__'))
    ]]}
    for frequency, parts in values_by_frequency.items():
        combined = pd.concat(parts, axis=1)
        combined = combined.loc[:, ~combined.columns.duplicated()].sort_index()
        frames[frequency] = combined
    return frames, metadata, has_native


def run_weekly_mining(dataset, *, tenor: str, method: str, parameters: dict,
                      periods: dict, seed: int) -> dict:
    """Search using training labels only, then evaluate frozen factors out of sample.

    A sample belongs to a split only when both signal and label realization dates
    belong to it. Daily features are transformed *before* weekly sampling.
    """
    method = method.upper()
    if method not in {'GP', 'SR', 'QA', 'LLM_QUANT'}:
        raise ValueError('Periodic mining supports GP, SR, QA and LLM_QUANT')
    validation_search = (method in {'GP', 'SR'}
        and parameters.get('periodic_search_contract') == PERIODIC_SEARCH_CONTRACT
        and periods.get('periodic_search_contract') == PERIODIC_SEARCH_CONTRACT)
    icir_search = (periods.get('period_contract') == UNIFIED_RESEARCH_CONTRACT and method in {'GP', 'SR'}
                   and parameters.get('factor_statistics_contract') == IC_STATISTICS_VERSION)
    bounded_search = validation_search or (icir_search and (
        'unique_candidate_budget' in parameters.get('evolution', {})
        or 'max_complexity' in parameters.get('mining', {})))
    if icir_search:
        from runner.weekly_data import scheduled_observation_grid
        targets, samples = scheduled_observation_grid(dataset)
    else:
        targets, samples = dataset.targets, dataset.samples
    change_target = dataset.source_metadata.get('target_kind', '').endswith('_change')
    y = targets[tenor].astype(float).replace([np.inf, -np.inf], np.nan)
    dates = pd.DatetimeIndex(y.index)
    samples = samples.reindex(dates)
    legacy_realization = pd.to_datetime(samples.realization_date, errors='coerce')
    available_at = pd.to_datetime(
        samples.get('label_available_at', legacy_realization), errors='coerce'
    )
    target_realization = pd.to_datetime(
        samples.get('target_date', legacy_realization), errors='coerce'
    )
    periodic_v7 = periods.get('period_contract') == PERIODIC_RESEARCH_V7
    periodic_v8 = periods.get('period_contract') == UNIFIED_RESEARCH_CONTRACT
    frozen_research = periodic_v7 or periodic_v8
    realization = target_realization if frozen_research else legacy_realization
    train_start, train_end = _bounds(periods, 'train')
    latest_input_date = pd.to_datetime(
        dataset.source_metadata.get('daily_last_date'), errors='coerce'
    )
    if pd.isna(latest_input_date):
        latest_input_date = realization.loc[y.notna()].max()
    oos_start, oos_end = _bounds(periods, 'oos', latest_available=latest_input_date)
    if periodic_v7:
        if (periods.get('split_contract') != OVERLAP_TEST_SPLIT_CONTRACT
                or train_start != pd.Timestamp('2023-01-01')
                or train_end != pd.Timestamp('2025-12-31')
                or oos_start != pd.Timestamp('2023-01-01')
                or oos_end != pd.Timestamp('2026-08-18')):
            raise ValueError('periodic-research-v7 requires train 2023–2025 and overlapping test through 2026-08-18')
        from bond_factor_library.periodic_research import FINAL_VERSION, policy_for
        strict_policy = policy_for(
            'monthly_mid_close' if dataset.source_metadata.get('target_frequency') == 'monthly'
            else 'weekly_close', FINAL_VERSION,
        )
    elif periodic_v8:
        strict_policy = policy_for_frequency(dataset.source_metadata.get('target_frequency', 'weekly'))
        strict_policy.update(train_ic_min=strict_policy['ic_min'], test_ic_min=strict_policy['ic_min'])
        if (periods.get('split_contract') != UNIFIED_SPLIT_CONTRACT
                or (train_start != pd.Timestamp('2018-01-01') if validation_search
                    else train_start not in {pd.Timestamp('2022-01-01'), pd.Timestamp('2023-01-01')})
                or train_end != pd.Timestamp('2022-12-31' if validation_search else '2024-12-31')
                or oos_start != pd.Timestamp('2025-01-01')
                or oos_end != pd.Timestamp('2025-12-31')):
            raise ValueError('v8 requires frozen train 2022–2024 (legacy 2023–2024) and annual Test from 2025')
    else:
        strict_policy = None
    has_monitor = (not periodic_v7 and
                   ('monitor' in periods or 'monitor_start' in periods))
    if has_monitor:
        monitor_start, monitor_end = _bounds(periods, 'monitor', latest_available=latest_input_date)
        if not (train_end < oos_start and oos_end < monitor_start):
            raise ValueError('Train, 2025 test and 2026 test periods must be disjoint and ordered')
    elif not periodic_v7 and train_end >= oos_start:
        raise ValueError('Training period must finish before OOS starts')
    period_bounds = [('train', train_start, train_end), ('oos', oos_start, oos_end)]
    if validation_search:
        if not periodic_v8 or not icir_search:
            raise ValueError('Validation search requires the unified rank-IC statistics contract')
        validation_start, validation_end = _bounds(periods, 'validation')
        if (validation_start != pd.Timestamp('2023-01-01') or validation_end != pd.Timestamp('2024-12-31')
                or not train_end < validation_start <= validation_end < oos_start):
            raise ValueError('Validation search requires disjoint train 2018–2022 and validation 2023–2024')
        strict_policy['min_observations']['validation'] = strict_policy['min_observations']['train']
        period_bounds.insert(1, ('validation', validation_start, validation_end))
    if has_monitor:
        period_bounds.append(('monitor_2026', monitor_start, monitor_end))
    if periodic_v8:
        test_start, test_end = _bounds(periods, 'test', latest_available=latest_input_date)
        if test_start not in {train_start, pd.Timestamp('2025-01-01')} or periods.get('test_end') != 'latest':
            raise ValueError('v8 requires pooled Test from 2025 or the frozen legacy full-history diagnostic')
        period_bounds.append(('test', test_start, test_end))
    masks, inference_masks = {}, {}
    for name, start, end in period_bounds:
        by_realization = realization.between(start, end)
        if frozen_research:
            availability_end = min(end, latest_input_date)
            by_realization &= available_at <= availability_end
            if name == 'train':
                by_realization &= available_at <= train_end
        else:
            by_realization &= pd.Series((dates >= start) & (dates <= end), index=dates)
        if periodic_v8 and (name in ({'validation', 'oos', 'monitor_2026'} if validation_search else {'oos', 'monitor_2026'})
                or (name == 'test' and test_start > train_end)):
            fitted_split = 'validation' if validation_search and name != 'validation' else 'train'
            last_train_availability = available_at.loc[masks[fitted_split]].max()
            by_realization &= pd.Series(dates >= last_train_availability, index=dates)
        inference_masks[name] = by_realization.copy()
        masks[name] = by_realization & y.notna()
    scheduled_values = dataset.source_metadata.get('scheduled_observations')
    schedule_available = bool(scheduled_values)
    if scheduled_values:
        scheduled_frame = pd.DataFrame(scheduled_values)
        scheduled_signal = pd.to_datetime(
            scheduled_frame.get('signal_date', pd.Series(index=scheduled_frame.index, dtype=object)),
            errors='coerce',
        )
        scheduled_realization = pd.to_datetime(
            scheduled_frame.get('realization_date', pd.Series(index=scheduled_frame.index, dtype=object)),
            errors='coerce',
        )
        scheduled_target = pd.to_datetime(
            scheduled_frame.get('target_date', scheduled_realization), errors='coerce'
        )
        scheduled_available = pd.to_datetime(
            scheduled_frame.get('label_available_at', scheduled_realization), errors='coerce'
        )
        schedule_usable = scheduled_signal.notna() & scheduled_realization.notna()
        if frozen_research:
            schedule_usable &= scheduled_target.notna() & scheduled_available.notna()
            schedule_usable &= scheduled_signal < scheduled_target
            schedule_usable &= scheduled_target.between(train_start, test_end if periodic_v8 else oos_end)
            schedule_usable &= scheduled_available <= min(test_end if periodic_v8 else oos_end, latest_input_date)
            scheduled_frame = pd.DataFrame({
                'signal_date': scheduled_signal[schedule_usable],
                'target_date': scheduled_target[schedule_usable],
                'label_available_at': scheduled_available[schedule_usable],
            })
        else:
            schedule_usable &= scheduled_signal.between(train_start, latest_input_date)
            schedule_usable &= scheduled_realization.between(train_start, latest_input_date)
            scheduled_frame = pd.DataFrame({
                'signal_date': scheduled_signal[schedule_usable],
                'realization_date': scheduled_realization[schedule_usable],
            })
    else:
        if dataset.source_metadata.get('calendar_availability_policy') == 'causal_close_v1':
            # 因果日历的新结果缺少计划清单时，不能用已实现标签伪造计划分母。
            # 保留候选结果供诊断，但 coverage 为未知，训练/测试全覆盖 gate 会失败。
            scheduled_frame = pd.DataFrame({
                'signal_date': pd.Series(dtype='datetime64[ns]'),
                'realization_date': pd.Series(dtype='datetime64[ns]'),
                'target_date': pd.Series(dtype='datetime64[ns]'),
                'label_available_at': pd.Series(dtype='datetime64[ns]'),
            })
        else:
            # 旧测试夹具或历史载荷没有日历清单时，以已实现标签作为兼容分母。
            scheduled_frame = pd.DataFrame({
                'signal_date': dates[y.notna()],
                'realization_date': realization.loc[y.notna()].to_numpy(),
                'target_date': realization.loc[y.notna()].to_numpy(),
                'label_available_at': available_at.loc[y.notna()].to_numpy(),
            }).dropna()
            schedule_available = True
    split_bounds = {name: (start, end) for name, start, end in period_bounds}
    schedule_counts = {}
    for name, (start, end) in split_bounds.items():
        schedule_date_column = 'target_date' if frozen_research else 'realization_date'
        if schedule_available:
            expected_mask = scheduled_frame[schedule_date_column].between(start, end)
            if frozen_research:
                allowed_available = train_end if name == 'train' else min(end, latest_input_date)
                expected_mask &= scheduled_frame['label_available_at'] <= allowed_available
                if periodic_v8 and (name in ({'validation', 'oos', 'monitor_2026'} if validation_search else {'oos', 'monitor_2026'})
                        or (name == 'test' and test_start > train_end)):
                    fitted_split = 'validation' if validation_search and name != 'validation' else 'train'
                    expected_mask &= scheduled_frame['signal_date'] >= available_at.loc[masks[fitted_split]].max()
            else:
                expected_mask &= scheduled_frame['signal_date'].between(start, end)
            expected = int(expected_mask.sum())
        else:
            expected = None
        observed = int(masks[name].sum())
        schedule_counts[name] = {
            'scheduled_observations': expected,
            'realized_observations': observed,
            'schedule_coverage': observed / expected if expected else None,
        }
    weekly = parameters.get('sampling', parameters.get('weekly', {}))
    minimum = int(weekly.get('min_train_observations', 26))
    minimum_oos = int(weekly.get('min_oos_observations', 8))
    if frozen_research:
        minimum = max(minimum, int(strict_policy['min_observations']['train']))
        if not periodic_v8:
            minimum_oos = max(minimum_oos, int(strict_policy['min_observations']['oos']))
    if minimum < 3 or minimum_oos < 2:
        raise ValueError('Minimum observations must be >=3 train and >=2 OOS')
    if masks['train'].sum() < minimum or masks['oos'].sum() < minimum_oos:
        raise ValueError(f'Insufficient {dataset.source_metadata.get("target_frequency", "weekly")} samples: train={masks["train"].sum()}, oos={masks["oos"].sum()} (require {minimum}/{minimum_oos})')
    if validation_search and masks['validation'].sum() < strict_policy['min_observations']['validation']:
        raise ValueError('Insufficient observations in the independent validation period')
    features = dataset.features.sort_index()
    target_frequency = dataset.source_metadata.get('target_frequency', 'weekly')
    metadata = dict(getattr(dataset, 'feature_metadata', {}) or {})
    native_frames, native_metadata, has_native_frames = _native_frequency_frames(
        dataset, target_frequency
    )
    metadata.update(native_metadata)
    comparison_config = dataset.source_metadata.get('signal_comparison')
    if validation_search and parameters.get('signal_comparison') is not None:
        comparison_config = parameters['signal_comparison']
    if parameters.get('signal', {}).get('method'):
        comparison_config = parameters['signal']
    comparison_rule, reference_expression = (resolve_comparison(comparison_config)
                                             if comparison_config else (None, None))
    if reference_expression is not None:
        missing_reference = reference_expression.required_fields.difference(features.columns)
        if missing_reference:
            raise ValueError(f'Unavailable signal reference fields: {sorted(missing_reference)}')
    target_columns = (getattr(dataset, 'target_codes', None)
                      or dataset.source_metadata.get('target_columns'))
    max_raw_dependencies = int(parameters.get('data', {}).get('max_raw_dependencies', 5))
    if not 1 <= max_raw_dependencies <= 5:
        raise ValueError('data.max_raw_dependencies must be between 1 and 5')
    if method == 'GP':
        template_settings = parameters.get('evolution', {}).get('factor_templates', {})
        templates_enabled = bool(template_settings.get('enabled', False)
                                 or parameters.get('evolution', {}).get('seed_templates', False))
    elif method == 'SR':
        template_settings = parameters.get('mining', {}).get('factor_templates', {})
        templates_enabled = bool(template_settings.get('enabled', False))
    else:
        template_settings, templates_enabled = {}, False
    settings_windows = (parameters.get('evolution', {}).get('windows', []) if method == 'GP'
                       else parameters.get('mining', {}).get('windows', []))
    rng = random.Random(seed)
    train_dates = dates[inference_masks['train'] if icir_search else masks['train']]
    coverage = float(parameters.get('data', {}).get('min_train_coverage', .8))
    # 新日历将决策日与真实报价收盘日分开；只在明确声明因果可用性时
    # backward-asof 到决策日。旧载荷维持原有 exact-index 覆盖率口径。
    causal_close = dataset.source_metadata.get('calendar_availability_policy') == 'causal_close_v1'
    asof_method = 'ffill' if causal_close else None
    sampled_train = features.reindex(train_dates, method=asof_method).replace([np.inf, -np.inf], np.nan)
    if has_native_frames:
        # 展示用 native 列只在原始日索引上 asof，决策日若无行情行会漏掉
        # 刚发布的周/月值；覆盖为 loader 原生可用日期上的 asof 值来筛字段。
        for native_frequency, native_frame in native_frames.items():
            if native_frequency == 'daily':
                continue
            native_train_values = native_frame.reindex(train_dates, method='ffill')
            for column in native_train_values.columns:
                sampled_train[column] = native_train_values[column]
    fields = [c for c in features.select_dtypes(include='number').columns
              if sampled_train[c].notna().mean() >= coverage and sampled_train[c].nunique() > 1]
    native_columns = {column for name, frame in native_frames.items() if name != 'daily'
                      for column in frame.columns}
    if has_native_frames and templates_enabled:
        fields = [field for field in fields
                  if not field.startswith(('W__', 'M__')) or field in native_columns]
    else:
        # 未启用原生模板消费时不让前填的周/月列改变旧字段池。
        fields = [field for field in fields if not field.startswith(('W__', 'M__'))]
    rng.shuffle(fields)
    fields = stratified_field_cap(
        fields, int(parameters.get('data', {}).get('max_raw_features', 60)), metadata=metadata
    )
    if not fields:
        raise ValueError('No usable training features')
    operator_settings = parameters.get('operators', {'unary': ['identity'], 'rolling': ['mean'], 'binary': ['sub']})
    search_end = validation_end if validation_search else train_end
    train_frame = features.loc[:search_end]
    native_train_frames = {name: frame.loc[frame.index <= search_end]
                           for name, frame in native_frames.items()}
    if 'daily' not in native_train_frames:
        daily_columns = [column for column in features if not str(column).startswith(('W__', 'M__'))]
        native_train_frames['daily'] = features.loc[:search_end, daily_columns]
    full_native_frames = dict(native_frames)
    if 'daily' not in full_native_frames:
        daily_columns = [column for column in features if not str(column).startswith(('W__', 'M__'))]
        full_native_frames['daily'] = features.loc[:, daily_columns]
    template_candidates = []
    if templates_enabled:
        template_candidates = build_template_candidates(
            fields, method=method, operators=operator_settings,
            frequency=target_frequency, windows=settings_windows,
            budget=int(template_settings.get('candidate_budget', 180)),
            target_columns=target_columns, metadata=metadata,
            max_raw_dependencies=max_raw_dependencies, seed=seed,
            include_cross_frequency=bool(template_settings.get('include_cross_frequency', True)),
        )
    protected_family_names = ()
    protected_family_quota = 0
    protected_target_code = None
    if (method == 'GP' and change_target and templates_enabled
            and target_frequency in {'weekly', 'monthly'}
            and str(tenor).lower() in {'5y', '10y'}):
        protected_family_names = tuple(dict.fromkeys(
            str(family) for family in template_settings.get('preserve_families', ())
        ))
        protected_family_quota = (
            max(0, int(template_settings.get('preserve_family_quota', 1)))
            if protected_family_names else 0
        )
        if isinstance(target_columns, dict):
            protected_target_code = next((str(code) for label, code in target_columns.items()
                                          if str(label).lower() == str(tenor).lower()), None)
    monthly = dataset.source_metadata.get('target_frequency') == 'monthly'
    k_days_grid = (0,) if comparison_rule else _k_days_grid(parameters, target_frequency)
    configured_trading_dates = getattr(dataset, 'trading_dates', None)
    trading_dates = pd.DatetimeIndex(
        pd.to_datetime(configured_trading_dates)
        if configured_trading_dates is not None else features.index
    ).normalize()
    trading_dates = trading_dates.intersection(features.index.normalize())
    training_trading_dates = trading_dates[trading_dates <= train_end]
    training_daily_index = features.index[features.index <= search_end]
    cache = {}
    native_train_cache = {}
    native_full_cache = {}
    if reference_expression is not None:
        validate_quarterly_windows(Expression.constant(0), metadata, signal_policy=comparison_rule,
                                   reference=reference_expression)
        validate_conditional_units(reference_expression, metadata)
        if len(raw_dependencies_for_candidate(reference_expression, target_columns=target_columns, metadata=metadata)) > max_raw_dependencies:
            raise ValueError('Signal reference exceeds data.max_raw_dependencies')
        reference_full = (evaluate_native_expression(reference_expression, full_native_frames,
                          evaluation_index=dates, metadata=metadata)
                          if has_native_frames else evaluate(reference_expression, features).sort_index().reindex(dates, method='ffill'))
    else:
        reference_full = None
    ranked = {}
    rejected = 0
    raw_dependency_rejected = 0
    ranking_history = []
    final_candidates = {}
    initial_candidate_fingerprint = None
    template_seed_selection = {
        'quota_per_family': protected_family_quota,
        'selected_counts': {family: 0 for family in protected_family_names},
    }
    evaluated_keys, score_fingerprints = set(), set()
    complexity_rejected = 0
    max_complexity = int(parameters.get('mining', {}).get('max_complexity', 5 if monthly else 7))
    unique_budget = int(parameters.get('evolution', {}).get('unique_candidate_budget', 720))
    if bounded_search and (unique_budget < 1 or max_complexity < 1):
        raise ValueError('Search budget and SR complexity cap must be positive')

    def search_identity(candidate):
        return json.dumps({'formula': _candidate_fingerprint(candidate)['formula'],
                           'signal_comparison': comparison_rule}, sort_keys=True)

    def validation_evidence(candidate, daily_values, direction, k_days):
        from bond_factor_library.research_curated import observation_metrics
        history_dates = dates[dates <= validation_end]
        current = (evaluate_native_expression(candidate, native_train_frames,
                       evaluation_index=history_dates, metadata=metadata, cache=native_train_cache)
                   if has_native_frames else daily_values.sort_index().reindex(history_dates, method='ffill'))
        if comparison_rule:
            kwargs = dict(reference=reference_full.reindex(history_dates) if reference_full is not None else None,
                          left_unit=expr_unit(candidate, metadata),
                          reference_unit=expr_unit(reference_expression, metadata) if reference_expression is not None else None)
            score = direction * comparison_score(current, comparison_rule, **kwargs)
            positions = direction * apply_comparison_signal(current, comparison_rule, **kwargs)
        else:
            score = direction * current
            positions = _past_k_mean_signal(daily_values, history_dates,
                trading_dates[trading_dates <= validation_end], k_days, direction, current_values=current)
        validation_dates = dates[inference_masks['validation']]
        values = pd.DataFrame({'score': score.reindex(validation_dates), 'target': y.reindex(validation_dates),
                               'position': positions.reindex(validation_dates),
                               'date': realization.reindex(validation_dates)})
        expected = schedule_counts['validation']['scheduled_observations']
        metrics, _ = observation_metrics(values, expected or 0)
        metrics.update(realized_ic_stability(values.score.where(values.position.notna()), values.target,
            np.ones(len(values), dtype=bool), values.date, window=strict_policy['ic_stability_window']))
        failed = gate_failures(metrics, strict_policy, 'validation')
        metrics.update(passed=not failed, failed_metrics=failed, period_start=validation_start,
                       period_end=validation_end, fit_period='train', selection_role='internal_validation')
        return metrics, values.score.where(values.position.notna())

    def consider(candidate, origin='search'):
        nonlocal rejected, raw_dependency_rejected, complexity_rejected
        if bounded_search and method == 'SR' and candidate.complexity > max_complexity:
            complexity_rejected += 1
            return None
        identity = search_identity(candidate) if bounded_search else None
        if bounded_search and identity in evaluated_keys:
            return ranked.get(identity)
        try:
            validate_conditional_units(candidate, metadata)
            if reference_expression is not None:
                validate_conditional_units(reference_expression, metadata)
            validate_quarterly_windows(candidate, metadata, signal_policy=comparison_rule or {'method': 'past_k_trading_day_mean'},
                                       reference=reference_expression)
        except ValueError:
            rejected += 1
            return None
        if not candidate_within_raw_limit(
            candidate, target_columns=target_columns, metadata=metadata,
            maximum=max_raw_dependencies,
        ):
            raw_dependency_rejected += 1
            return None
        if reference_expression is not None:
            combined_sources = set(raw_dependencies_for_candidate(candidate, target_columns=target_columns, metadata=metadata))
            combined_sources.update(raw_dependencies_for_candidate(reference_expression, target_columns=target_columns, metadata=metadata))
            if len(combined_sources) > max_raw_dependencies:
                raw_dependency_rejected += 1
                return None
        formula = candidate.formula() if isinstance(candidate, FactorGenome) else _expression_formula(candidate)
        specification = asdict(candidate) if isinstance(candidate, FactorGenome) else candidate.to_dict()
        key = identity if bounded_search else json.dumps(specification, sort_keys=True)
        if key in ranked:
            return ranked[key]
        if bounded_search:
            if method == 'GP' and len(evaluated_keys) >= unique_budget:
                return None
            evaluated_keys.add(key)
        # Direction and calibration use Train only; legacy validation is scored separately.
        if has_native_frames:
            raw_daily = evaluate_native_expression(
                candidate, native_train_frames, evaluation_index=training_daily_index,
                metadata=metadata, cache=native_train_cache,
            )
            # 名义决策日可能是非交易日，原生周/月值也可能恰在当日发布。
            # 在该日期重新 backward-asof，不能只从前一真实交易日取当前值。
            raw_decision = evaluate_native_expression(
                candidate, native_train_frames, evaluation_index=train_dates,
                metadata=metadata, cache=native_train_cache,
            )
        else:
            raw_daily = (evaluate_genome(candidate, train_frame, cache) if method == 'GP'
                         else evaluate(candidate, train_frame, cache))
            raw_decision = raw_daily.sort_index().reindex(train_dates, method='ffill')
        search_daily_values = raw_daily
        raw_daily = raw_daily.reindex(training_trading_dates).replace([np.inf, -np.inf], np.nan)
        raw_decision = raw_decision.reindex(train_dates).replace([np.inf, -np.inf], np.nan)
        # New rules use the decision sequence, so weekly/monthly windows count decisions.
        # Include earlier unlabeled decisions as history; they never enter target fitting.
        if comparison_rule:
            history_dates = dates[dates <= train_end]
            if has_native_frames:
                history_raw = evaluate_native_expression(candidate, native_train_frames,
                    evaluation_index=history_dates, metadata=metadata, cache=native_train_cache)
            else:
                history_raw = raw_daily.sort_index().reindex(history_dates, method='ffill')
            comparison_kwargs = dict(reference=reference_full.reindex(history_dates) if reference_full is not None else None,
                                     left_unit=expr_unit(candidate, metadata),
                                     reference_unit=expr_unit(reference_expression, metadata) if reference_expression is not None else None)
            try:
                decision_score = comparison_score(history_raw, comparison_rule, **comparison_kwargs).reindex(train_dates)
            except ValueError:
                rejected += 1
                return None
        current_by_k = {}
        means_by_k = {}
        for k_days in k_days_grid:
            current, past_mean = ((raw_decision, pd.Series(np.nan, index=train_dates)) if comparison_rule else _past_k_mean_values(
                raw_daily, train_dates, training_trading_dates, k_days,
                current_values=raw_decision,
            ))
            current_by_k[k_days], means_by_k[k_days] = current, past_mean
        # current 因子值不依赖 k；只用 train target 计算方向与线性校准。
        current_raw = decision_score if comparison_rule else current_by_k[k_days_grid[0]]
        fitted = fit_periodic_signal(current_raw, y.reindex(train_dates),
            min_observations=minimum, min_coverage=coverage,
            orientation=1 if comparison_rule and 'orientation' in comparison_rule else None,
            coverage_denominator=None if validation_search else len(train_dates))
        if fitted is None:
            rejected += 1
            return None
        pair, ic = fitted['pair'], fitted['ic']
        slope, intercept, direction = fitted['slope'], fitted['intercept'], fitted['direction']
        pair_year = (realization.reindex(pair.index).dt.year if frozen_research
                     else pd.Series(pair.index.year, index=pair.index))
        yearly_ic = {str(year): _ic(direction * pair.loc[pair_year == year, 'x'],
                                    pair.loc[pair_year == year, 'y'])
                     for year in sorted(set(pair_year.dropna().astype(int)))}
        train_years = tuple(range(train_start.year, train_end.year + 1))
        yearly_n_obs = {str(year): int((pair_year == year).sum())
                        for year in train_years}
        min_year_ic = min((yearly_ic.get(str(year)) if np.isfinite(yearly_ic.get(str(year), np.nan))
                           else -1.0 for year in train_years), default=-1.0)
        train_baseline_mae = float(pair.y.abs().mean())
        train_mae_improvement = (1 - float((intercept + slope * pair.x - pair.y).abs().mean())
                                 / train_baseline_mae if train_baseline_mae > 0 else -1.0)
        k_metrics = []
        signals_by_k = {}
        for k_days in k_days_grid:
            signal = (apply_comparison_signal(history_raw, comparison_rule, **comparison_kwargs).reindex(train_dates) * direction
                      if comparison_rule else _past_k_mean_signal(
                raw_daily, train_dates, training_trading_dates, k_days, direction,
                current_values=raw_decision,
            ))
            signals_by_k[k_days] = signal
            actions = pd.concat({'signal': signal, 'y': y.reindex(train_dates)}, axis=1)
            actions = actions.replace([np.inf, -np.inf], np.nan).dropna(subset=['signal', 'y'])
            traded = actions.signal.abs().eq(1)
            accuracy = float((actions.signal[traded] == np.sign(actions.y[traded])).mean()) if traded.any() else 0.0
            traded_actions = actions.loc[traded].copy()
            action_year = (realization.reindex(traded_actions.index).dt.year if frozen_research
                           else pd.Series(traded_actions.index.year, index=traded_actions.index))
            annual_accuracy = {
                int(year): float((part.signal == np.sign(part.y)).mean())
                for year, part in traded_actions.groupby(action_year)
            }
            min_year_accuracy = min(
                (annual_accuracy.get(year, 0.0) for year in train_years), default=0.0
            )
            longs = int(actions.signal.gt(0).sum())
            shorts = int(actions.signal.lt(0).sum())
            balance = 2 * min(longs, shorts) / (longs + shorts) if longs + shorts else 0.0
            trade_rate = float(traded.sum() / len(actions)) if len(actions) else 0.0
            signal_coverage = float(len(actions) / len(train_dates)) if len(train_dates) else 0.0
            schedule_coverage = schedule_counts['train']['schedule_coverage']
            expected_train = schedule_counts['train']['scheduled_observations']
            factor_coverage = (len(actions) / expected_train
                               if expected_train else 0.0)
            aligned_ic = _ic(direction * current_raw.reindex(actions.index), actions.y) if periodic_v8 else direction * ic
            if frozen_research:
                gate_passed = (
                    aligned_ic >= strict_policy['train_ic_min']
                    and accuracy >= strict_policy['directional_accuracy_min']
                    and trade_rate > strict_policy['trade_rate_min']
                    and balance >= strict_policy['direction_balance_min']
                    and len(actions) >= strict_policy['min_observations']['train']
                    and factor_coverage >= strict_policy['coverage_min']
                )
            else:
                gate_passed = (direction * ic >= .08 and accuracy >= .52 and balance >= .20
                               and ((trade_rate > .50 and signal_coverage > .70
                                     and schedule_coverage is not None and schedule_coverage >= .80)
                                    if has_monitor or comparison_rule else
                                    (trade_rate == 1.0 and signal_coverage == 1.0
                                     and schedule_coverage == 1.0)))
            k_metrics.append({
                'k_days': k_days,
                'train_metrics': {
                    'ic': aligned_ic,
                    'directional_accuracy': accuracy,
                    'min_year_directional_accuracy': min_year_accuracy,
                    'yearly_directional_accuracy': {str(year): annual_accuracy.get(year)
                                                    for year in train_years},
                    'signal_coverage': signal_coverage,
                    'coverage': factor_coverage,
                    'n_obs': len(actions),
                    'expected_n_obs': expected_train,
                    'trade_rate': trade_rate,
                    'schedule_coverage': schedule_coverage,
                    'direction_balance': balance,
                },
                'gate_passed': gate_passed,
                'selection_score': min_year_accuracy,
            })
        selected_k = max(k_metrics, key=lambda item: (
            item['gate_passed'],
            item['train_metrics']['min_year_directional_accuracy'],
            item['train_metrics']['directional_accuracy'],
            item['train_metrics']['signal_coverage'],
            item['train_metrics']['direction_balance'],
            -item['k_days'],
        ))
        chosen_metrics = selected_k['train_metrics']
        accuracy = chosen_metrics['directional_accuracy']
        balance = chosen_metrics['direction_balance']
        trade_rate = chosen_metrics['trade_rate']
        signal_coverage = chosen_metrics['signal_coverage']
        factor_coverage = chosen_metrics.get('coverage', signal_coverage)
        effective_train_n = chosen_metrics.get('n_obs')
        expected_train_n = chosen_metrics.get('expected_n_obs')
        train_schedule_coverage = chosen_metrics['schedule_coverage']
        train_passed = selected_k['gate_passed']
        raw_dependencies = raw_dependencies_for_candidate(
            candidate, target_columns=target_columns, metadata=metadata
        )
        if reference_expression is not None:
            raw_dependencies = tuple(dict.fromkeys([*raw_dependencies, *raw_dependencies_for_candidate(
                reference_expression, target_columns=target_columns, metadata=metadata)]))
        input_fields = ([candidate.y] + ([candidate.x] if candidate.x else []) + ([candidate.z] if candidate.z else [])
                        if isinstance(candidate, FactorGenome) else _expression_raw_fields(candidate))
        record = {'candidate': candidate, 'candidate_key': key,
                  'formula': formula, 'ic': chosen_metrics['ic'] / direction if periodic_v8 else ic, 'origin': origin,
                  'direction': direction,
                  'slope': slope, 'intercept': intercept, 'train_values': current_raw,
                  'train_signal': (direction * current_raw).where(signals_by_k[selected_k['k_days']].notna()),
                  'directional_accuracy': accuracy, 'direction_balance': balance,
                  'min_year_directional_accuracy': chosen_metrics['min_year_directional_accuracy'],
                  'yearly_directional_accuracy': chosen_metrics['yearly_directional_accuracy'],
                  'yearly_ic': yearly_ic, 'yearly_n_obs': yearly_n_obs,
                  'min_year_ic': min_year_ic,
                  'train_mae_improvement': train_mae_improvement,
                  'trade_rate': trade_rate, 'signal_coverage': signal_coverage,
                  'coverage': factor_coverage, 'train_n_obs': effective_train_n,
                  'train_expected_n_obs': expected_train_n,
                  'schedule_coverage': train_schedule_coverage,
                  'train_passed': train_passed, 'raw_dependencies': raw_dependencies,
                  'k_days': selected_k['k_days'], 'k_search_train': {
                      'selected_k_days': selected_k['k_days'],
                      'selection_rule': 'gate_then_training_year_accuracy_then_train_accuracy_then_coverage_balance_smallest_k',
                      'candidates': k_metrics,
                  },
                  'train_past_k_mean': means_by_k[selected_k['k_days']],
                  'signal_comparison': comparison_rule,
                  'target_frequency': target_frequency,
                  'template_family': family_for_candidate(candidate, template_candidates),
                  'input_frequencies': {field: field_frequency(field, metadata) for field in input_fields}}
        if periodic_v8:
            record.update(realized_ic_stability(
                direction * current_raw, y.reindex(current_raw.index),
                (inference_masks['train'] if icir_search else masks['train']).reindex(current_raw.index), realization.reindex(current_raw.index),
                window=strict_policy['ic_stability_window']))
        if validation_search:
            validation_metrics, validation_score = validation_evidence(candidate, search_daily_values, direction, selected_k['k_days'])
            record.update(validation_metrics=validation_metrics, validation_passed=validation_metrics['passed'])
        if bounded_search:
            rank_parts = [(direction * current_raw).rank().fillna(-1).to_numpy(dtype=float)]
            if validation_search:
                rank_parts.append(validation_score.rank().fillna(-1).to_numpy(dtype=float))
            record['score_fingerprint'] = hashlib.sha256(np.concatenate(rank_parts).tobytes()).hexdigest()
            score_fingerprints.add(record['score_fingerprint'])
        ranked[key] = record
        return record

    def unique_candidate_records(records):
        return list(dict((record.get('candidate_key', record['formula'])
                          if protected_family_quota else record['formula'], record)
                         for record in records if record is not None).values())

    def ordered_records(records):
        values = unique_candidate_records(records)
        if not values:
            return []
        if periodic_v8:
            objectives = [(r['direction'] * r['ic'], r['directional_accuracy'],
                           (icir_objective(r) if icir_search else
                            r.get('ic_stability') if r.get('ic_stability_evaluable') else -1.),
                           -float(r['candidate'].complexity),
                           *([r['validation_metrics']['ic'] if r['validation_metrics']['ic'] is not None else -1.]
                             if validation_search else [])) for r in values]
        elif periodic_v7:
            objectives = [(r['min_year_directional_accuracy'], r['directional_accuracy'],
                           abs(r['ic']), -float(r['candidate'].complexity)) for r in values]
        else:
            objectives = [(r['min_year_ic'], r['directional_accuracy'],
                           r['train_mae_improvement'],
                           -float(r['candidate'].complexity)) for r in values]
        pareto = rank_population(objectives)
        for item in pareto:
            values[item.index]['pareto_rank'] = item.rank
            values[item.index]['crowding_distance'] = item.crowding_distance
        if validation_search:
            return sorted(values, key=lambda r: (not r['train_passed'], not r['validation_passed'],
                r['pareto_rank'], -r['crowding_distance'] if method == 'GP' else 0.,
                -(r['validation_metrics']['ic'] if r['validation_metrics']['ic'] is not None else -1.),
                -(r['validation_metrics']['directional_accuracy'] or 0.),
                -r['direction'] * r['ic'], -icir_objective(r),
                r['candidate'].complexity, r['formula'], r['candidate_key']))
        if not change_target:
            if protected_family_quota:
                return sorted(values, key=lambda r: (
                    -abs(r['ic']), r['candidate'].complexity, r['formula'], r['candidate_key'],
                ))
            return sorted(values, key=lambda r: (-abs(r['ic']), r['candidate'].complexity, r['formula']))
        if periodic_v8:
            return sorted(values, key=lambda r: (not r['train_passed'],
                r['pareto_rank'],
                -r['directional_accuracy'], -r['direction'] * r['ic'],
                -(icir_objective(r) if icir_search else
                  r.get('ic_stability') if r.get('ic_stability_evaluable') else -1.),
                r['candidate'].complexity, r['formula'], r['candidate_key']))
        if periodic_v7:
            common = (lambda r: (not r['train_passed'],
                                 -r['min_year_directional_accuracy'],
                                 -r['directional_accuracy'], -abs(r['ic']),
                                 r['candidate'].complexity, r['formula']))
            if not protected_family_quota:
                return sorted(values, key=common)
            return sorted(values, key=lambda r: (*common(r), r['candidate_key']))
        if not protected_family_quota:
            return sorted(values, key=lambda r: (not r['train_passed'],
                                                 -r['min_year_ic'],
                                                 -r['directional_accuracy'],
                                                 -r['train_mae_improvement'],
                                                 r['candidate'].complexity, r['formula']))
        return sorted(values, key=lambda r: (not r['train_passed'],
                                             -r['min_year_ic'],
                                             -r['directional_accuracy'],
                                             -r['train_mae_improvement'],
                                             r['candidate'].complexity, r['formula'],
                                             r['candidate_key']))

    def best(count, diversify=False, records=None):
        ordered = ordered_records(ranked.values() if records is None else records)
        selected = []
        selected_formulas = set()
        family_counts = {}
        threshold = .90 if periodic_v8 else float(parameters.get('mining', {}).get('decorrelation_threshold', .98))
        def correlated(record):
            if periodic_v8:
                for other in selected:
                    pair = pd.concat({'left': record['train_signal'], 'right': other['train_signal']}, axis=1).dropna()
                    corr = pair.left.corr(pair.right, method='spearman') if len(pair) >= minimum else float('nan')
                    if not np.isfinite(corr) or abs(corr) >= threshold:
                        return True
            return False
        family_quota = max(1, int(template_settings.get('beam_family_quota', 2)))
        if protected_family_quota:
            for family in protected_family_names:
                eligible = [record for record in ordered
                            if record['template_family'] == family
                            and _family_matches_target(record, family, protected_target_code)]
                for record in eligible[:protected_family_quota]:
                    if record['formula'] in selected_formulas or correlated(record):
                        continue
                    # 每个可用家族保留训练集排名最高的父代；v7其余席位只按公式去重。
                    selected.append(record)
                    selected_formulas.add(record['formula'])
                    family_counts[family] = family_counts.get(family, 0) + 1
                    if len(selected) == count:
                        return selected
        for enforce_family in ((True, False) if templates_enabled else (False,)):
            for record in ordered:
                if record['formula'] in selected_formulas or correlated(record):
                    continue
                if enforce_family and family_counts.get(record['template_family'], 0) >= family_quota:
                    continue
                if diversify and not periodic_v7 and any(abs(record['train_values'].corr(other['train_values'], method='spearman')) >= threshold for other in selected):
                    continue
                selected.append(record)
                selected_formulas.add(record['formula'])
                family = record['template_family']
                family_counts[family] = family_counts.get(family, 0) + 1
                if len(selected) == count:
                    return selected
        return selected

    def archive_record(record):
        archived = {'formula': record['formula'],
                    'rank': record.get('pareto_rank'),
                    'training_rank': record.get('pareto_rank'),
                    'selected_k_days': record['k_days'],
                    'train_metrics': {'abs_ic': abs(record['ic']),
                                      'directional_accuracy': record['directional_accuracy'],
                                      'trade_rate': record['trade_rate'],
                                      'signal_coverage': record['signal_coverage'],
                                      'schedule_coverage': record['schedule_coverage'],
                                      'direction_balance': record['direction_balance']},
                    'raw_dependencies': list(record['raw_dependencies']),
                    'train_passed': record['train_passed']}
        if periodic_v8:
            archived['train_metrics'].update(ic=record['direction'] * record['ic'],
                ic_stability=record.get('ic_stability'), ic_zero_crossings=record.get('ic_zero_crossings'),
                ic_stability_evaluable=record.get('ic_stability_evaluable'),
                ic_valid_windows=record.get('ic_valid_windows'))
            if icir_search:
                archived['train_metrics'].update({key: value for key, value in record.items()
                                                  if key.startswith('block_ic_')})
        if validation_search:
            archived.update(validation_metrics=record['validation_metrics'],
                            validation_passed=record['validation_passed'])
        if bounded_search:
            archived.update(direction=record['direction'],
                            calibration={'slope': record['slope'], 'intercept': record['intercept'], 'fit_period': 'train'},
                            specification=_candidate_fingerprint(record['candidate'])['specification'],
                            complexity=record['candidate'].complexity,
                            score_fingerprint=record['score_fingerprint'])
        if protected_family_quota:
            archived['template_family'] = record['template_family']
        return archived


    def note_generation(name, records, retained_parents=None):
        unique = unique_candidate_records(records)
        ordered = ordered_records(unique)
        for record in unique:
            if record['train_passed']:
                final_candidates.setdefault(record['formula'], record)
                record.setdefault('final_sources', set()).add('train_gate')
        for record in ordered:
            record.setdefault('generation_ranks', {})[name] = record['pareto_rank']
            if record['pareto_rank'] <= 1:
                final_candidates.setdefault(record['formula'], record)
                record.setdefault('final_sources', set()).add('rank01')
        generation_summary = {'generation': name, 'evaluated_count': len(unique),
                                'pareto_pool_count': len(ordered),
                                'train_passed_count': sum(r['train_passed'] for r in unique),
                                'train_passed_factors': [archive_record(r)
                                                         for r in unique if r['train_passed']],
                                'rank0_count': sum(r['pareto_rank'] == 0 for r in ordered),
                                'rank1_count': sum(r['pareto_rank'] == 1 for r in ordered),
                                'rank01': [{**archive_record(r),
                                            'crowding_distance': r['crowding_distance']}
                                           for r in ordered if r['pareto_rank'] <= 1]}
        if bounded_search:
            generation_summary.update(selected_parent_count=len(retained_parents or ()),
                selected_parent_formulas=[record['formula'] for record in (retained_parents or ())],
                unique_evaluated_total=len(evaluated_keys), unique_score_total=len(score_fingerprints))
        if validation_search:
            generation_summary['validation_passed_count'] = sum(record['validation_passed'] for record in unique)
        if protected_family_names:
            generation_summary['selected_parent_count'] = len(retained_parents or ())
            generation_summary['preserved_family_candidate_counts'] = {
                family: sum(record['template_family'] == family
                            and _family_matches_target(record, family, protected_target_code)
                            for record in unique)
                for family in protected_family_names
            }
            parent_counts = {
                family: sum(record['template_family'] == family
                            and _family_matches_target(record, family, protected_target_code)
                            for record in (retained_parents or ()))
                for family in protected_family_names
            }
            generation_summary['preserved_family_parent_counts'] = parent_counts
            generation_summary['missing_preserved_families'] = [
                family for family in protected_family_names if parent_counts[family] < protected_family_quota
            ]
        ranking_history.append(generation_summary)

    if method == 'GP':
        settings = parameters.get('evolution', {})
        population_size = max(4, int(settings.get('population_size', 60)))
        generations = max(2, int(settings.get('generations', 6)))
        count = max(1, int(settings.get('elite_count', 8)))
        if bounded_search:
            configured_parents = int(settings.get('parent_count', max(2, population_size // 3)))
            generation_attempt_limit = int(settings.get('max_generation_attempts', population_size * 20))
            if not 2 <= configured_parents < population_size or generation_attempt_limit < 1:
                raise ValueError('GP parent_count must be in [2, population_size), with positive generation attempts')
            target_population_size = min(population_size, unique_budget)
            termination_reason = 'generation_limit'
        else:
            target_population_size = population_size
        transforms = configured_unary(operator_settings) or ['identity']
        windows = settings.get('windows', [1, 5, 10, 20])
        modes = ['identity'] + operator_settings.get('binary', []) + operator_settings.get('ternary', [])
        args = (fields, transforms, windows, modes)
        population = []
        if templates_enabled:
            raw_seed_limit = min(len(fields), max(1, population_size // 3))
            template_limit = min(len(template_candidates), int(template_settings.get(
                'seed_count', max(1, population_size // 2)
            )), max(0, population_size - raw_seed_limit))
            selected_template_items, selected_family_counts = _select_periodic_template_seeds(
                template_candidates, template_limit,
                protected_families=protected_family_names,
                family_quota=protected_family_quota,
                target_code=protected_target_code,
                seed=seed,
            )
            template_seed_selection['selected_counts'] = selected_family_counts
            template_seed_selection['missing_families'] = [
                family for family in protected_family_names
                if selected_family_counts.get(family, 0) < protected_family_quota
            ]
            template_seeds = [item.candidate for item in selected_template_items]
            population.extend(candidate for candidate in (
                FactorGenome(field, None, 'identity', 'identity', 1, 1, 'identity')
                for field in fields[:raw_seed_limit]
            ) if candidate_within_raw_limit(
                candidate, target_columns=target_columns, metadata=metadata,
                maximum=max_raw_dependencies,
            ))
            population.extend(template_seeds)
            random_count = population_size - len(population)
        else:
            population = [FactorGenome(f, None, 'identity', 'identity', 1, 1, 'identity')
                          for f in fields[:population_size]]
            random_count = population_size - len(population)
            if settings.get('seed_templates'):
                template_rng = random.Random(f'{seed}|{tenor}|periodic-templates-v1')
                legacy_templates = _periodic_template_seeds(
                    template_rng, fields, transforms, windows, modes, random_count // 2,
                )
                population.extend(legacy_templates)
                random_count = population_size - len(population)
        if bounded_search:
            population = list({search_identity(candidate): candidate for candidate in population}.values())[:target_population_size]
        population_ids = {search_identity(candidate) for candidate in population} if bounded_search else set()
        attempts = 0
        while (len(population) < target_population_size
               and attempts < (generation_attempt_limit if bounded_search else population_size * 100)):
            attempts += 1
            candidate = random_genome(rng, *args)
            if candidate_within_raw_limit(candidate, target_columns=target_columns,
                                          metadata=metadata, maximum=max_raw_dependencies):
                if bounded_search and search_identity(candidate) in population_ids:
                    continue
                population.append(candidate)
                if bounded_search:
                    population_ids.add(search_identity(candidate))
        if len(population) < population_size and not bounded_search:
            valid_fields = [field for field in fields if candidate_within_raw_limit(
                FactorGenome(field, None, 'identity', 'identity', 1, 1, 'identity'),
                target_columns=target_columns, metadata=metadata, maximum=max_raw_dependencies,
            )]
            if not valid_fields:
                raise ValueError('No GP field satisfies data.max_raw_dependencies')
            while len(population) < population_size:
                field = rng.choice(valid_fields)
                population.append(FactorGenome(field, None, 'identity', 'identity', 1, 1, 'identity'))
        initial_candidate_fingerprint = _candidate_fingerprints(population)
        for generation in range(generations):
            previous_evaluated, previous_scores = len(evaluated_keys), len(score_fingerprints)
            generation_records = [consider(candidate) for candidate in population]
            protected_parent_slots = len(protected_family_names) * protected_family_quota
            parent_count = configured_parents if bounded_search else min(population_size, count + protected_parent_slots)
            parents = best(parent_count, True, generation_records)
            if not parents:
                raise ValueError('No valid weekly training factors')
            note_generation(generation, generation_records, retained_parents=parents)
            if bounded_search:
                ranking_history[-1].update(population_slots=len(population),
                    population_shortfall=population_size - len(population),
                    unique_population_count=len({search_identity(candidate) for candidate in population}),
                    new_candidate_count=len(evaluated_keys) - previous_evaluated,
                    new_score_count=len(score_fingerprints) - previous_scores)
                if len(evaluated_keys) >= unique_budget:
                    termination_reason = 'unique_budget_exhausted'
                    break
            if generation == generations - 1:
                break
            population = [r['candidate'] for r in parents]
            if bounded_search:
                target_population_size = min(population_size, len(population) + unique_budget - len(evaluated_keys))
                population_ids = {search_identity(candidate) for candidate in population}
            attempts, duplicate_attempts = 0, 0
            while (len(population) < target_population_size
                   and (not bounded_search or attempts < generation_attempt_limit)):
                attempts += 1
                child = rng.choice(parents)['candidate']
                if rng.random() < float(settings.get('crossover_probability', .7)):
                    child = crossover(rng, child, rng.choice(parents)['candidate'], windows)
                if rng.random() < float(settings.get('mutation_probability', .25)):
                    child = mutate(rng, child, *args)
                if not candidate_within_raw_limit(
                    child, target_columns=target_columns, metadata=metadata,
                    maximum=max_raw_dependencies,
                ):
                    child = rng.choice(parents)['candidate']
                # Random immigrants maintain exploration beyond retained elites.
                if rng.random() < .15:
                    immigrant = random_genome(rng, *args)
                    child = immigrant if candidate_within_raw_limit(
                        immigrant, target_columns=target_columns, metadata=metadata,
                        maximum=max_raw_dependencies,
                    ) else rng.choice(parents)['candidate']
                if bounded_search:
                    identity = search_identity(child)
                    if identity in population_ids or identity in evaluated_keys:
                        duplicate_attempts += 1
                        continue
                    population_ids.add(identity)
                population.append(child)
            if bounded_search:
                ranking_history[-1].update(offspring_generation_attempts=attempts,
                    offspring_duplicate_rejections=duplicate_attempts,
                    next_population_shortfall=population_size - len(population))
                if len(population) == len(parents):
                    termination_reason = 'no_new_candidates_within_attempt_limit'
                    break
        search_summary = {'generations': generations, 'population_size': population_size,
                          'template_seed_selection': template_seed_selection}
        if bounded_search:
            search_summary.update(parent_count=configured_parents, unique_candidate_budget=unique_budget,
                unique_evaluated_count=len(evaluated_keys), unique_score_count=len(score_fingerprints),
                actual_generations=len(ranking_history), generation_attempt_limit=generation_attempt_limit,
                termination_reason=termination_reason)
    elif method == 'SR':
        settings = parameters.get('mining', {})
        count = max(1, int(settings.get('top_k', settings.get('beam_width_per_target', 15))))
        width = max(count, int(settings.get('beam_width_per_target', 15)))
        windows = settings.get('windows', [5, 10, 20])
        raw = [Expression.raw(f) for f in fields]
        stage_one = [candidate for item in template_candidates for candidate in [item.candidate]]
        stage_one.extend(math_factory(
            raw, operator_settings.get('unary', []), operator_settings.get('lagged', {})))
        initial_candidate_fingerprint = _candidate_fingerprints(stage_one)
        stage_records = [consider(candidate, 'template' if candidate in {
            item.candidate for item in template_candidates
        } else 'search') for candidate in stage_one]
        note_generation('raw_math', stage_records)
        beam = [r['candidate'] for r in best(width, True)]
        stage_records = [consider(candidate) for candidate in ts_factory(beam, windows, operator_settings.get('rolling', []))]
        note_generation('timeseries', stage_records)
        beam_records = best(width, True)
        beam = [r['candidate'] for r in beam_records]
        anchor_records = _sr_pair_anchor_records(
            beam_records, int(settings.get('max_pair_anchors', 2)), metadata,
        )
        anchors = [r['candidate'] for r in anchor_records]
        stage_records = [consider(candidate) for candidate in pair_factory(beam, anchors, operator_settings.get('binary', []), windows)]
        note_generation('binary', stage_records)
        if operator_settings.get('ternary'):
            stage_records = [consider(candidate) for candidate in conditional_factory(
                beam, anchors, operator_settings['ternary'])]
            note_generation('conditional', stage_records)
        search_summary = {'rounds': 3, 'beam_width': width,
                          'pair_anchors': [r['formula'] for r in anchor_records]}
    else:
        settings = parameters.get('mining', {})
        count = max(1, int(settings.get('top_k', 8)))
        proposed = max(count, int(settings.get('candidates_per_round', 12)))
        rounds = max(1, int(settings.get('rounds', 2))) if periodic_v8 else 2
        generated = 0
        for round_number in range(rounds):
            feedback = [] if round_number == 0 else [
                ({'formula': record['formula'], 'train_abs_ic': abs(record['ic']),
                  'train_directional_accuracy': record['directional_accuracy'],
                  **({'train_aligned_ic': record['direction'] * record['ic'],
                      'train_ic_stability': record.get('ic_stability'),
                      'train_ic_zero_crossings': record.get('ic_zero_crossings'),
                      'train_ic_valid_windows': record.get('ic_valid_windows'),
                      'train_ic_stability_window': strict_policy['ic_stability_window']} if periodic_v8 else {})}
                 if change_target else {'formula': record['formula'], 'train_ic': record['ic']})
                for record in best(min(count, 5))
            ]
            candidates = _llm_candidates(
                method=method, fields=fields, operators=operator_settings,
                target_kind=dataset.source_metadata.get('target_kind', 'weekly_mean_level'),
                tenor=tenor, feedback=feedback, count=proposed,
                field_metadata=metadata, signal_comparison=comparison_config,
                experiment_seed=seed if periodic_v8 else None,
            )
            if round_number == 0:
                initial_candidate_fingerprint = _candidate_fingerprints(candidates)
            generated += len(candidates)
            round_records = []
            for candidate in candidates:
                round_records.append(consider(candidate, 'llm_generated'))
            note_generation(f'llm_{round_number + 1}', round_records)
        evolved = 0
        generations = max(1, int(settings.get('local_gp_generations', 2))) if method == 'LLM_QUANT' else 0
        for generation in range(generations):
            parents = best(min(count, 5), True)
            if not parents:
                raise ValueError('No scored LLM seed for periodic evolution')
            generation_records = []
            for _ in range(proposed):
                child = _evolve_expression(
                    rng.choice(parents)['candidate'], rng.choice(parents)['candidate'],
                    rng, fields, operator_settings,
                )
                evolved += 1
                generation_records.append(consider(child, 'local_gp'))
            note_generation(f'local_gp_{generation + 1}', generation_records)
        search_summary = {'rounds': rounds, 'llm_generated_candidates': generated,
                          'local_gp_generations': generations, 'local_gp_offspring': evolved,
                          'model_feedback': True}

    if change_target and frozen_research:
        # Only train-gate-passing archive entries compete for the finite locked budget.
        # If none pass, freeze an empty lock rather than promoting a failed candidate to test.
        eligible_final = [record for record in final_candidates.values()
                          if record['train_passed'] and (not validation_search or record['validation_passed'])]
        selected = best(count, True, records=eligible_final)
    elif change_target:
        # Final test is reserved for factors that independently passed every
        # training-only full-coverage/full-trade gate. Rank-01 failures stay in
        # generation_history for research review and never enter test evaluation.
        eligible_final = [record for record in final_candidates.values()
                          if record['train_passed']]
        selected = ordered_records(eligible_final)
    else:
        selected = best(count, True)
    if not selected and not change_target:
        raise ValueError('No valid periodic training factors')
    candidate_lock = None
    candidate_lock_digest = None
    def fitted_comparison_spec(record):
        candidate = record['candidate']
        return {**comparison_rule, 'orientation': record['direction'] * comparison_rule.get('orientation', 1),
                'comparison_orientation': comparison_rule.get('orientation', 1),
                'reference_expression': reference_expression.to_dict() if reference_expression else None,
                'signal_unit': expr_unit(candidate, metadata),
                'reference_unit': expr_unit(reference_expression, metadata) if reference_expression else None,
                'history_clock': target_frequency + '_decision',
                'tie_policy': 'neutral', 'warmup_policy': 'unavailable', 'direction_fit_period': 'train'}
    if frozen_research:
        lock_candidates = []
        for rank, record in enumerate(selected, 1):
            candidate = record['candidate']
            formula = record['formula']
            specification = asdict(candidate) if isinstance(candidate, FactorGenome) else candidate.to_dict()
            frozen_calibration = {
                'intercept': record['intercept'],
                'slope': record['slope'],
                'fit_period': 'train',
            }
            lock_candidates.append({
                'candidate_id': candidate_id(
                    formula=formula, specification=specification, tenor=tenor,
                    frequency=target_frequency, method=method,
                ),
                'rank': rank,
                'formula': formula,
                'specification': specification,
                'tenor': str(tenor).lower(),
                'target_frequency': target_frequency,
                'method': method,
                'direction': record['direction'],
                'calibration': frozen_calibration,
                'k_days': record['k_days'],
                'train_metrics': {
                    'directional_accuracy': record['directional_accuracy'],
                    'min_year_directional_accuracy': record['min_year_directional_accuracy'],
                    'directional_factor_ic': record['direction'] * record['ic'],
                    'coverage': record['coverage'],
                    'n_obs': record['train_n_obs'],
                    'expected_n_obs': record['train_expected_n_obs'],
                    'trade_rate': record['trade_rate'],
                    'direction_balance': record['direction_balance'],
                    **({key: value for key, value in record.items() if key.startswith('block_ic_')}
                       if icir_search else {}),
                },
            })
            if validation_search:
                lock_candidates[-1].update(periodic_search_contract=PERIODIC_SEARCH_CONTRACT,
                    search_protocol={'version': PERIODIC_SEARCH_CONTRACT, 'direction_fit_period': 'train',
                        'selection_periods': ['train', 'validation'], 'train_start': train_start, 'train_end': train_end,
                        'validation_start': validation_start, 'validation_end': validation_end},
                    validation_metrics=record['validation_metrics'], validation_passed=record['validation_passed'])
            if comparison_rule:
                lock_candidates[-1]['signal_specs'] = fitted_comparison_spec(record)
        candidate_lock = build_candidate_lock(
            lock_candidates,
            selection_rule=(('train_and_validation_gates_then_five_objective_pareto_'
                             + ('crowding_then_validation_ic' if method == 'GP' else 'validation_ic_then_validation_accuracy')
                             + '; frozen_train_direction; ' if validation_search else
                             'train_gate_then_pareto_aligned_spearman_ic_directional_accuracy_'
                             'bounded_block_icir_nonannualized_negative_complexity; ' if icir_search else
                             'train_gate_then_min_year_directional_accuracy_then_'
                             'directional_accuracy_then_directional_factor_ic; ')
                            + ('train_aligned_score_abs_spearman_lt_0.90; ' if periodic_v8
                             else 'formula_dedup_only; ')
                            + f'top_k={count}'),
        )
        candidate_lock_digest = candidate_lock['sha256']
    baseline_values = None
    if hasattr(dataset, 'baseline') and dataset.baseline is not None:
        baseline_values = dataset.baseline[tenor].reindex(dates)
    is_change = dataset.source_metadata.get('target_kind', '').endswith('_change')
    baseline_prediction = pd.Series(0.0, index=dates) if is_change else baseline_values
    baseline = ({name: _metrics(baseline_prediction[mask], y[mask], baseline_prediction[mask])
                 for name, mask in masks.items()} if baseline_prediction is not None else None)
    if is_change and not frozen_research:
        # 新结果按 v5 的训练/最终测试契约评估；旧冻结结果由旧选择器复核。
        from bond_factor_library.periodic_research import policy_for as v5_policy_for
        strict_policy = v5_policy_for('monthly_mid_close' if monthly else 'weekly_close')
    factors = []
    full_cache = {}
    for rank, record in enumerate(selected, 1):
        candidate = record['candidate']
        if not candidate_within_raw_limit(
            candidate, target_columns=target_columns, metadata=metadata,
            maximum=max_raw_dependencies,
        ):
            raise AssertionError('Final periodic factor exceeds data.max_raw_dependencies')
        if has_native_frames:
            raw_daily = evaluate_native_expression(
                candidate, full_native_frames, evaluation_index=features.index,
                metadata=metadata, cache=native_full_cache,
            )
            # 直接用名义决策日求 native as-of 当前值，允许当天已发布的周/月聚合。
            raw_decision = evaluate_native_expression(
                candidate, full_native_frames, evaluation_index=dates,
                metadata=metadata, cache=native_full_cache,
            )
        else:
            raw_daily = (evaluate_genome(candidate, features, full_cache) if method == 'GP'
                         else evaluate(candidate, features, full_cache))
            raw_decision = raw_daily.sort_index().reindex(dates, method='ffill')
        raw_daily = raw_daily.replace([np.inf, -np.inf], np.nan)
        raw_decision = raw_decision.reindex(dates).replace([np.inf, -np.inf], np.nan)
        direction = record['direction']
        factor_decision = raw_decision.copy()
        if comparison_rule:
            comparison_kwargs = dict(reference=reference_full,
                                     left_unit=expr_unit(candidate, metadata),
                                     reference_unit=expr_unit(reference_expression, metadata) if reference_expression is not None else None)
            raw = comparison_score(raw_decision, comparison_rule, **comparison_kwargs)
            past_k_mean = pd.Series(np.nan, index=dates)
            signal = apply_comparison_signal(raw_decision, comparison_rule, **comparison_kwargs) * direction
        else:
            raw, past_k_mean = _past_k_mean_values(
            raw_daily, dates, trading_dates, record['k_days'],
            current_values=raw_decision,
            )
            signal = _past_k_mean_signal(
            raw_daily, dates, trading_dates, record['k_days'], direction,
            current_values=raw_decision,
            )
        prediction = record['intercept'] + record['slope'] * raw
        metrics = {name: _metrics(direction * raw[mask], y[mask], prediction[mask], signal[mask]) for name, mask in masks.items()}
        for name in masks:
            metrics[name].update(schedule_counts[name])
            metrics[name]['signal_coverage'] = metrics[name]['coverage']
        if frozen_research:
            direction = record['direction']
            for split in masks:
                values = metrics[split]
                expected = schedule_counts[split]['scheduled_observations']
                factor_pair = pd.concat({
                    'factor': raw[masks[split]], 'y': y[masks[split]],
                }, axis=1).replace([np.inf, -np.inf], np.nan).dropna()
                directional_factor_ic = _ic(direction * factor_pair.factor, factor_pair.y)
                # Gate sample counts require a realizable signal as well as factor/y;
                # coverage uses the planned calendar denominator, so missing signals cannot
                # inherit the target calendar's coverage.
                aligned = pd.concat({
                    'factor': (direction * raw)[masks[split]],
                    'y': y[masks[split]],
                    'signal': signal[masks[split]],
                    'prediction': prediction[masks[split]],
                }, axis=1).replace([np.inf, -np.inf], np.nan).dropna()
                effective_n = len(aligned)
                expected_n = int(expected) if expected is not None else 0
                factor_coverage = effective_n / expected_n if expected_n else 0.0
                if periodic_v8:
                    directional_factor_ic = _ic(aligned.factor, aligned.y)
                    traded = aligned.loc[aligned.signal.ne(0)]
                    values.update(directional_accuracy=float((traded.signal == np.sign(traded.y)).mean()) if len(traded) else None,
                                  trade_rate=len(traded) / len(aligned) if len(aligned) else None,
                                  direction_balance=2 * min(int(traded.signal.gt(0).sum()), int(traded.signal.lt(0).sum())) / len(traded) if len(traded) else None,
                                  directional_n_obs=len(traded), signal_observations=len(aligned))
                values.update(
                    ic=directional_factor_ic,
                    ic_kind='spearman_direction_times_factor_vs_y_change',
                    directional_factor_ic=directional_factor_ic,
                    prediction_change_ic=_ic(aligned.prediction, aligned.y),
                    n_observations=effective_n, n_obs=effective_n,
                    expected_n_obs=expected_n,
                    coverage=factor_coverage,
                    signal_coverage=(effective_n / len(y[masks[split]])
                                     if int(masks[split].sum()) else 0.0),
                    schedule_coverage=schedule_counts[split]['schedule_coverage'],
                )
                if periodic_v8:
                    values.update(realized_ic_stability(
                        (direction * raw).where(signal.notna() & prediction.notna()), y,
                        inference_masks[split] if icir_search else masks[split], realization,
                        window=strict_policy['ic_stability_window']))
                    values.update(period_start=split_bounds[split][0], period_end=split_bounds[split][1],
                                  last_realization_date=realization.loc[masks[split]].max())
            train = metrics['train']
            test = metrics['oos']
            train_failed = []
            test_failed = []
            for split, values, failed in (
                ('train', train, train_failed), ('oos', test, test_failed),
            ):
                required_n = strict_policy['min_observations'][split]
                ic_limit = strict_policy['train_ic_min'] if split == 'train' else strict_policy['test_ic_min']
                if values['n_observations'] < required_n:
                    failed.append('n_observations')
                if values['directional_factor_ic'] is None or not np.isfinite(values['directional_factor_ic']) or values['directional_factor_ic'] < ic_limit:
                    failed.append('directional_factor_ic')
                if values['directional_accuracy'] is None or not np.isfinite(values['directional_accuracy']) or values['directional_accuracy'] < strict_policy['directional_accuracy_min']:
                    failed.append('directional_accuracy')
                if values['coverage'] < strict_policy['coverage_min']:
                    failed.append('coverage')
                if values['trade_rate'] is None or not np.isfinite(values['trade_rate']) or values['trade_rate'] <= strict_policy['trade_rate_min']:
                    failed.append('trade_rate')
                if values['direction_balance'] is None or not np.isfinite(values['direction_balance']) or values['direction_balance'] < strict_policy['direction_balance_min']:
                    failed.append('direction_balance')
            train_gate = {
                'passed': not train_failed,
                'failed_metrics': train_failed,
                'metrics': train,
                'policy_version': strict_policy['version'],
                'selection_period': 'train',
            }
            test_gate = {
                'passed': not test_failed,
                'failed_metrics': test_failed,
                'metrics': test,
                'policy_version': strict_policy['version'],
                'scope': 'locked_candidates_only',
                'selection_period': 'test',
                'test_overlaps_train': True,
                'test_independent': False,
            }
        else:
            train_gate = None
            test_gate = None
        if is_change and not frozen_research:
            test = metrics['oos']
            aligned_columns = {'factor': raw[masks['oos']], 'y': y[masks['oos']],
                               'prediction': prediction[masks['oos']],
                               'signal': signal[masks['oos']]}
            if baseline_values is None:
                aligned_columns['baseline_known_close'] = pd.Series(
                    np.nan, index=dates[masks['oos']], dtype=float
                )
            else:
                aligned_columns['baseline_known_close'] = baseline_values[masks['oos']]
            aligned_test = pd.concat(aligned_columns, axis=1).replace(
                [np.inf, -np.inf], np.nan
            ).dropna()
            # v5 的周/月 change 目标均使用 y/prediction；正式变化 IC
            # 是冻结预测与目标的相关性，不是因子 raw IC。
            prediction_change_ic = _ic(aligned_test.prediction, aligned_test.y)
            prediction_mae = (float((aligned_test.prediction - aligned_test.y).abs().mean())
                              if len(aligned_test) else float('nan'))
            baseline_mae = float(aligned_test.y.abs().mean()) if len(aligned_test) else float('nan')
            improvement = (1 - prediction_mae / baseline_mae
                           if np.isfinite(baseline_mae) and baseline_mae > 0 else None)
            # v5 的非零出手率和方向准确率使用冻结的 past-k signal。
            signal_traded = aligned_test.signal.ne(0)
            traded_signals = aligned_test.loc[signal_traded, 'signal']
            traded_targets = aligned_test.loc[signal_traded, 'y']
            v5_trade_rate = float(len(traded_signals) / len(aligned_test)) if len(aligned_test) else None
            v5_directional_accuracy = (
                float((traded_signals * traded_targets > 0).mean())
                if len(traded_signals) else None
            )
            signal_longs = int(traded_signals.gt(0).sum())
            signal_shorts = int(traded_signals.lt(0).sum())
            v5_direction_balance = (
                2 * min(signal_longs, signal_shorts) / len(traded_signals)
                if len(traded_signals) else None
            )
            expected_oos = schedule_counts['oos']['scheduled_observations']
            v5_coverage = (len(aligned_test) / expected_oos
                           if expected_oos else None)
            # 让 v5 passed_only importer 读取的 oos_metrics.ic 精确等于
            # 正式审核使用的 prediction_change_ic，同时保留原始因子 IC 供展示。
            test['display_ic'] = test['ic']
            test['ic'] = prediction_change_ic
            test['directional_accuracy'] = v5_directional_accuracy
            test['direction_balance'] = v5_direction_balance
            test['trade_rate'] = v5_trade_rate
            test['mae'] = prediction_mae
            test['mae_improvement'] = improvement
            test['n_observations'] = len(aligned_test)
            test['coverage'] = v5_coverage
            test['signal_coverage'] = v5_coverage
            checks = {'prediction_change_ic': (prediction_change_ic, strict_policy['test_ic_min'], False),
                      'directional_accuracy': (v5_directional_accuracy, strict_policy['directional_accuracy_min'], False),
                      'mae_improvement': (improvement, strict_policy['mae_improvement_min'], False),
                      'n_observations': (len(aligned_test), strict_policy['min_observations']['oos'], False)}
            failed = [name for name, (value, limit, exclusive) in checks.items()
                      if value is None or not np.isfinite(value) or value < limit or (exclusive and value == limit)]
            # 周/月最终审核要求每个有效预测观测都必须给出方向。
            if test['trade_rate'] != 1.0:
                failed.append('trade_rate')
            if test['coverage'] != 1.0:
                failed.append('coverage')
            if test['signal_coverage'] != 1.0:
                failed.append('signal_coverage')
            if test['schedule_coverage'] != 1.0:
                failed.append('schedule_coverage')
            test_gate = {'passed': not failed, 'failed_metrics': failed,
                         'mae_improvement': improvement,
                         'ic_metric': 'prediction_change_ic',
                         'prediction_change_ic_min': strict_policy['test_ic_min'],
                         'directional_accuracy_min': strict_policy['directional_accuracy_min'],
                         'mae_improvement_min': strict_policy['mae_improvement_min'],
                         'n_observations_min': strict_policy['min_observations']['oos'],
                         'trade_rate_required': 1.0,
                         'signal_coverage_required': 1.0,
                         'schedule_coverage_required': 1.0,
                         'scope': 'test_metrics_only'}
        if is_change and has_monitor and not periodic_v8:
            from bond_factor_library.periodic_research import CURRENT_VERSION, policy_for
            policy = policy_for('monthly_mid_close' if monthly else 'weekly_close', CURRENT_VERSION)
            failed, period_gates = [], {}
            for split in ('train', 'oos', 'monitor_2026'):
                aligned = pd.concat({
                    'factor': raw[masks[split]], 'y': y[masks[split]],
                    'prediction': prediction[masks[split]], 'signal': signal[masks[split]],
                }, axis=1).replace([np.inf, -np.inf], np.nan).dropna()
                n = len(aligned)
                expected = schedule_counts[split]['scheduled_observations']
                change_ic = _ic(aligned.prediction, aligned.y)
                baseline_mae = float(aligned.y.abs().mean()) if n else float('nan')
                mae = float((aligned.prediction - aligned.y).abs().mean()) if n else float('nan')
                improvement = 1 - mae / baseline_mae if baseline_mae > 0 else float('nan')
                traded = aligned.loc[aligned.signal.ne(0)]
                accuracy = float((traded.signal * traded.y > 0).mean()) if len(traded) else float('nan')
                coverage_value = n / expected if expected else 0.0
                metrics[split].update(
                    display_ic=_ic(direction * aligned.factor, aligned.y), ic=change_ic,
                    prediction_change_ic=change_ic, directional_accuracy=accuracy,
                    trade_rate=len(traded) / n if n else 0.0,
                    coverage=coverage_value, signal_coverage=coverage_value,
                    n_observations=n, mae=mae, mae_improvement=improvement,
                )
                reasons = []
                if n < policy['min_observations'][split]:
                    reasons.append('n_observations')
                if coverage_value < policy['coverage_min']:
                    reasons.append('coverage')
                if not np.isfinite(change_ic) or change_ic < policy['prediction_change_ic_min']:
                    reasons.append('prediction_change_ic')
                if not np.isfinite(accuracy) or accuracy < policy['directional_accuracy_min']:
                    reasons.append('directional_accuracy')
                if split == 'oos':
                    if not np.isfinite(improvement) or improvement < policy['mae_improvement_min']:
                        reasons.append('mae_improvement')
                    for label, half in zip(('first_half', 'second_half'),
                                           (aligned.iloc[:n // 2], aligned.iloc[n // 2:])):
                        half_ic = _ic(half.prediction, half.y)
                        metrics[split][label + '_ic'] = half_ic
                        metrics[split][label + '_n_obs'] = len(half)
                        if (len(half) < policy['half_min_observations']
                                or not np.isfinite(half_ic) or half_ic <= 0):
                            reasons.append(label + '_ic')
                period_gates[split] = {'passed': not reasons, 'failed_metrics': reasons}
                failed.extend(f'{split}.{reason}' for reason in reasons)
            test_gate = {'passed': not failed, 'failed_metrics': failed,
                         'periods': period_gates, 'scope': 'train_and_two_frozen_tests',
                         'policy_version': CURRENT_VERSION}
        if periodic_v8:
            period_gates = {name: {'passed': not gate_failures(metrics[name], strict_policy, name),
                                   'failed_metrics': gate_failures(metrics[name], strict_policy, name)}
                            for name in ('oos', 'monitor_2026') if name in metrics}
            test_gate = {'passed': all(gate['passed'] for gate in period_gates.values()),
                         'failed_metrics': [f'{name}.{reason}' for name, gate in period_gates.items()
                                            for reason in gate['failed_metrics']],
                         'periods': period_gates, 'scope': 'annual_test_only',
                         'policy_version': ADMISSION_POLICY_VERSION}
        observations = []
        for split, mask in masks.items():
            for date in dates[inference_masks[split] if icir_search else mask]:
                signal_available = bool(np.isfinite(signal.loc[date]))
                observation = {'signal_date': date, 'realization_date': realization.loc[date],
                               'target_date': target_realization.loc[date],
                               'split': split, 'y': y.loc[date], 'factor': raw.loc[date],
                               'prediction': prediction.loc[date], 'signal': signal.loc[date],
                               'past_k_mean': past_k_mean.loc[date],
                               'signal_available': signal_available}
                if periodic_v8:
                    observation['aligned_score'] = (direction * raw.loc[date]
                        if signal_available and np.isfinite(prediction.loc[date]) else None)
                if comparison_rule:
                    observation['raw_factor'] = factor_decision.loc[date]
                    if reference_full is not None:
                        observation['reference_factor'] = reference_full.loc[date]
                if frozen_research:
                    observation['label_available_at'] = available_at.loc[date]
                if periodic_v7 or has_monitor:
                    available_dates = []
                    for field, frequency in record['input_frequencies'].items():
                        frame = full_native_frames[frequency]
                        if field not in frame:
                            raise ValueError(f'No native {frequency} field for {field}')
                        history = frame.index[frame.index <= date]
                        if len(history):
                            available_dates.append(history[-1])
                    observation['data_available_at'] = max(available_dates) if available_dates else None
                for column in ('week_id', 'month_id', 'bucket_id', 'target_date', 'period_start', 'period_end',
                               'predict_date', 'trigger_date'):
                    if column in samples.columns:
                        observation[column] = samples.loc[date, column]
                if 'signal_close_date' in samples.columns:
                    observation['signal_close_date'] = samples.loc[date, 'signal_close_date']
                if baseline_values is not None:
                    observation['baseline_known_close'] = baseline_values.loc[date]
                    if is_change:
                        observation['baseline_prediction'] = 0.0
                        observation['target_close'] = baseline_values.loc[date] - y.loc[date]
                observations.append(observation)
        locked_candidate = (candidate_lock['candidates'][rank - 1]
                            if frozen_research and candidate_lock is not None else None)
        presentation = periodic_factor_presentation(
            Path(__file__).resolve().parents[1],
            dataset.source_metadata.get('target_frequency', 'weekly'),
            tenor, method, record['formula'], rank)
        factors.append({'rank': rank, **presentation, 'formula': record['formula'], 'specification': asdict(candidate) if method == 'GP' else candidate.to_dict(),
                        **({'periodic_search_contract': PERIODIC_SEARCH_CONTRACT,
                            'search_protocol': locked_candidate['search_protocol'],
                            'validation_metrics': locked_candidate['validation_metrics'],
                            'validation_passed': locked_candidate['validation_passed']} if validation_search else {}),
                        'candidate_id': locked_candidate['candidate_id'] if locked_candidate else None,
                        'candidate_lock_sha256': candidate_lock_digest,
                        'final_candidate': bool(frozen_research),
                        'raw_dependencies': list(record['raw_dependencies']),
                        'input_frequencies': record['input_frequencies'],
                        'target_frequency': record['target_frequency'],
                        'template_family': record['template_family'],
                        'candidate_origin': record['origin'],
                        'direction': direction, 'calibration': {'intercept': record['intercept'], 'slope': record['slope'], 'fit_period': 'train'},
                        'prediction_specs': {'method': 'linear', 'input': 'raw_factor', 'intercept': record['intercept'], 'slope': record['slope'], 'fit_period': 'train'},
                        'signal_specs': (fitted_comparison_spec(record) if comparison_rule else
                                        {'method': 'past_k_trading_day_mean',
                                         'k_days': record['k_days'],
                                         'comparison': 'current_factor_gt_prior_k_mean',
                                         'tie_policy': 'opposite_direction',
                                         'direction_fit_period': 'train',
                                         'k_selection_period': 'train'}),
                        'k_search_train': record['k_search_train'],
                        'train_raw_ic': record['ic'], 'train_passed': record['train_passed'],
                        'final_candidate_sources': sorted(record.get('final_sources', ())),
                        'generation_ranks': record.get('generation_ranks', {}),
                        'pareto_rank': record.get('pareto_rank'), 'crowding_distance': record.get('crowding_distance'),
                        'train_metrics': metrics['train'], 'oos_metrics': metrics['oos'],
                        'monitor_2026_metrics': metrics.get('monitor_2026'),
                        'test_metrics': metrics.get('test'),
                        'metrics': metrics,
                        'test_gate': test_gate, 'observations': observations})
    actual_train_dates = realization.loc[masks['train']]
    actual_test_dates = realization.loc[masks['oos']]
    actual_monitor_dates = realization.loc[masks['monitor_2026']] if has_monitor else None
    configured_oos_end = periods.get('test_end') if periodic_v8 else (periods.get('oos', {}).get('end') if isinstance(periods.get('oos'), dict) else periods.get('oos_end'))
    return _clean({'method': method, 'tenor': tenor, 'seed': seed, 'target_frequency': dataset.source_metadata.get('target_frequency', 'weekly'),
                   **({'periodic_search_contract': PERIODIC_SEARCH_CONTRACT} if validation_search else {}),
                   'period_contract': UNIFIED_RESEARCH_CONTRACT if periodic_v8 else PERIODIC_RESEARCH_V7 if periodic_v7 else None,
                   'split_contract': UNIFIED_SPLIT_CONTRACT if periodic_v8 else OVERLAP_TEST_SPLIT_CONTRACT if periodic_v7 else None,
                   'test_overlaps_train': (test_start <= train_end) if periodic_v8 else True if frozen_research else None,
                   'test_independent': (test_start > train_end) if periodic_v8 else False if frozen_research else None,
                   'candidate_lock': candidate_lock,
                   'target_kind': dataset.source_metadata.get('target_kind', 'weekly_mean_level'), 'factors': factors, 'baseline_metrics': baseline,
                   'search_summary': dict(search_summary, scored_candidates=len(ranked), rejected_candidates=rejected,
                                          **({'evaluated_pool': [archive_record(record) for record in ranked.values()],
                                              'selection_periods': ['train'],
                                              'complexity_rejected_candidates': complexity_rejected,
                                              'max_complexity': max_complexity if method == 'SR' else None}
                                             if bounded_search and not validation_search else {}),
                                          **({'periodic_search_contract': PERIODIC_SEARCH_CONTRACT,
                                              'selection_periods': ['train', 'validation'],
                                              'complexity_rejected_candidates': complexity_rejected,
                                              'max_complexity': max_complexity if method == 'SR' else None,
                                              'evaluated_pool': [archive_record(record) for record in ranked.values()],
                                              'validation_eligible_candidates': sum(record['validation_passed'] for record in ranked.values())}
                                             if validation_search else {}),
                                          raw_dependency_rejected_candidates=raw_dependency_rejected,
                                          max_raw_dependencies=max_raw_dependencies,
                                          factor_templates_enabled=templates_enabled,
                                          native_frequency_frames=has_native_frames,
                                          initial_candidate_fingerprints=initial_candidate_fingerprint,
                                          final_candidate_count=len(selected),
                                          train_eligible_final_candidate_count=(
                                              len(eligible_final)
                                              if frozen_research and change_target else None
                                          ),
                                          test_evaluations_started=bool(selected),
                                          train_gate=({'directional_factor_ic_min': strict_policy['train_ic_min'],
                                                       'directional_accuracy_min': strict_policy['directional_accuracy_min'],
                                                       'coverage_min': strict_policy['coverage_min'],
                                                       'trade_rate_min_exclusive': strict_policy['trade_rate_min'],
                                                       'direction_balance_min': strict_policy['direction_balance_min'],
                                                       'min_observations': strict_policy['min_observations']['train']}
                                                      if frozen_research else
                                                      {'abs_ic_min': .08, 'directional_accuracy_min': .52,
                                                      'trade_rate_min_exclusive': .50 if has_monitor or comparison_rule else 1.0,
                                                      'signal_coverage_min_exclusive': .70 if has_monitor or comparison_rule else 1.0,
                                                      'schedule_coverage_min': .80 if has_monitor or comparison_rule else 1.0,
                                                      'direction_balance_min': .20}),
                                          decorrelation={'metric': 'spearman_train_aligned_score', 'max_abs_correlation': .90, 'insufficient_overlap': 'reject'} if periodic_v8 else None,
                                          method_selection=(('train_validation_nsga2_crowding_parents' if method == 'GP'
                                                             else 'train_validation_pareto_beam') if validation_search else
                                                            {'GP': 'three_metric_nsga2_parents',
                                                              'SR': 'three_metric_pareto_beam',
                                                              'QA': 'three_metric_pareto_feedback',
                                                              'LLM_QUANT': 'three_metric_pareto_feedback_and_local_evolution'}[method]
                                                             if periodic_v8 else None),
                                          ranking_objectives=(['train_aligned_spearman_ic', 'train_directional_accuracy',
                                                               'train_bounded_block_icir_nonannualized' if icir_search else 'train_ic_stability',
                                                               'negative_complexity',
                                                               *(['validation_aligned_spearman_ic'] if validation_search else [])]
                                                              if periodic_v8 else ['minimum_training_year_directional_accuracy',
                                                               'train_directional_accuracy',
                                                               'directional_factor_ic', 'negative_complexity']
                                                              if periodic_v7 else
                                                              ['minimum_training_year_ic', 'train_directional_accuracy',
                                                               'train_mae_improvement', 'negative_complexity']),
                                          generation_history=ranking_history),
                   'data_summary': {'train_observations': int(masks['train'].sum()), 'oos_observations': int(masks['oos'].sum()),
                                    **({'validation_observations': int(masks['validation'].sum()),
                                        'validation_expected_observations': schedule_counts['validation']['scheduled_observations']}
                                       if validation_search else {}),
                                    'monitor_2026_observations': int(masks['monitor_2026'].sum()) if has_monitor else None,
                                    'split': {'train_start': train_start,
                                              'train_end': train_end,
                                              'train_last_realization_date': actual_train_dates.max(),
                                              **({'validation_start': validation_start, 'validation_end': validation_end,
                                                  'validation_last_realization_date': realization.loc[masks['validation']].max()}
                                                 if validation_search else {}),
                                              'test_start': test_start if periodic_v8 else oos_start,
                                              'test_end': test_end if periodic_v8 else oos_end,
                                              'oos_start': oos_start, 'oos_end': oos_end,
                                              'test_last_realization_date': (realization.loc[masks['test']].max() if periodic_v8 else actual_test_dates.max()),
                                              'test_overlaps_train': (test_start <= train_end) if periodic_v8 else True if frozen_research else False,
                                              'test_independent': (test_start > train_end) if periodic_v8 else False if frozen_research else True,
                                              'monitor_start': monitor_start if has_monitor else None,
                                              'monitor_end': monitor_end if has_monitor else None,
                                              'monitor_last_realization_date': actual_monitor_dates.max() if has_monitor else None,
                                              'configured_test_end': configured_oos_end,
                                              'test_end_source': ('latest_input_data_date'
                                                                  if isinstance(configured_oos_end, str)
                                                                  and configured_oos_end.strip().lower() == 'latest'
                                                                  else 'configured')},
                                    'train_expected_observations': schedule_counts['train']['scheduled_observations'],
                                    'oos_expected_observations': schedule_counts['oos']['scheduled_observations'],
                                    'feature_count': len(fields), 'search_fields': list(fields),
                                    'source_metadata': dataset.source_metadata}})
