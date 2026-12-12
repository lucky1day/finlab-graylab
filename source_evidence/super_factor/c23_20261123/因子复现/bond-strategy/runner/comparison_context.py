"""Bind explicit signal comparisons to the current model data and field contract."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from runner.comparison_signals import _require_comparable_units, comparison_score, expression_unit, validate_comparison_rule


def resolve_comparison(policy: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    from sr.bond_sr.expressions import Expression

    if not isinstance(policy, dict):
        raise TypeError('signal_comparison must be an object')
    rule = dict(policy)
    reference_spec = rule.pop('reference_expression', None)
    validate_comparison_rule(rule)
    if rule['method'] == 'self_quantile':
        if reference_spec is not None:
            raise ValueError('self_quantile does not accept reference_expression')
        return rule, None
    if not isinstance(reference_spec, dict):
        raise ValueError(f"{rule['method']} requires reference_expression as a validated AST")
    return rule, Expression.from_dict(reference_spec)


def _expression_spec(expression: Any) -> dict[str, Any]:
    if isinstance(expression, dict):
        return expression
    if hasattr(expression, 'to_dict'):
        return expression.to_dict()
    if hasattr(expression, 'y_transform'):
        def transformed(field, operator, window):
            leaf = {'op': 'raw', 'field': field}
            if operator == 'identity':
                return leaf
            from operators import OPERATOR_REGISTRY
            result = {'op': operator, 'left': leaf}
            if OPERATOR_REGISTRY[operator].uses_window:
                result['window'] = window
            return result
        left = transformed(expression.y, expression.y_transform, expression.y_window)
        if expression.mode == 'identity':
            return left
        result = {'op': expression.mode, 'left': left,
                  'right': transformed(expression.x, expression.x_transform, expression.x_window)}
        if expression.mode == 'if_else':
            result['third'] = ({'op': 'raw', 'field': expression.z} if expression.z is not None
                               else {'op': 'constant', 'value': 0.0})
        return result
    raise TypeError('comparison expression must be an AST or FactorGenome')


def expr_unit(expression: Any, metadata: dict[str, dict]) -> str | None:
    return expression_unit(_expression_spec(expression), metadata)


def configured_comparison(config: Any) -> dict[str, Any] | None:
    project = getattr(config, 'project_config', None)
    raw = project if isinstance(project, dict) else getattr(config, 'raw', {})
    policy = raw.get('signal_comparison')
    if policy is not None:
        resolve_comparison(policy)
    return policy


@dataclass
class ComparisonContext:
    policy: dict[str, Any]
    reference_expression: Any
    reference: pd.Series | None
    metadata: dict[str, dict]
    reference_dependencies: tuple[str, ...]

    @classmethod
    def from_config(cls, config: Any, dataset: Any) -> 'ComparisonContext | None':
        policy = configured_comparison(config)
        if policy is None:
            return None
        from runner.factor_templates import raw_dependencies_for_candidate, validate_conditional_units, validate_quarterly_windows
        from sr.bond_sr.expressions import Expression, evaluate

        rule, expression = resolve_comparison(policy)
        metadata = getattr(dataset, 'feature_metadata', {}) or {}
        reference = None
        dependencies = ()
        if expression is not None:
            expression.validate(set(dataset.features))
            validate_conditional_units(expression, metadata)
            validate_quarterly_windows(expression, metadata)
            validate_quarterly_windows(Expression.constant(0.0), metadata,
                                       signal_policy=rule, reference=expression)
            dependencies = raw_dependencies_for_candidate(expression,
                target_columns=getattr(dataset, 'target_codes', None), metadata=metadata)
            maximum = min(5, int((getattr(config, 'data', {}) or {}).get('max_raw_dependencies', 5)))
            if len(dependencies) > maximum:
                raise ValueError('Reference expression exceeds data.max_raw_dependencies')
            reference = evaluate(expression, dataset.features)
        return cls(rule, expression, reference, metadata, dependencies)

    def kwargs(self, expression: Any) -> dict[str, Any]:
        from runner.factor_templates import validate_conditional_units, validate_quarterly_windows
        validate_conditional_units(expression, self.metadata)
        validate_quarterly_windows(expression, self.metadata, signal_policy=self.policy,
                                   reference=self.reference_expression)
        signal_unit = expr_unit(expression, self.metadata)
        reference_unit = expr_unit(self.reference_expression, self.metadata) if self.reference_expression is not None else None
        if (self.reference_expression is not None and self.reference_expression.op == 'constant'
                and self.reference_expression.value == 0.0):
            reference_unit = signal_unit
        return {'reference': self.reference, 'signal_unit': signal_unit, 'reference_unit': reference_unit}

    def valid_candidate(self, expression: Any) -> bool:
        try:
            units = self.kwargs(expression)
        except ValueError:
            return False
        if self.policy['method'] in {'reference_value', 'reference_quantile'}:
            try:
                _require_comparable_units(units['signal_unit'], units['reference_unit'])
            except ValueError:
                return False
        return True

    def threshold_policy(self, expression: Any) -> dict[str, Any]:
        result = dict(self.policy)
        if self.reference_expression is not None:
            result['reference_expression'] = self.reference_expression.to_dict()
        units = self.kwargs(expression)
        result.update(signal_unit=units['signal_unit'], reference_unit=units['reference_unit'])
        return result

    def score(self, signal: pd.Series, expression: Any, orientation: float = 1.0) -> pd.Series:
        units = self.kwargs(expression)
        return comparison_score(signal, {**self.policy, 'orientation': orientation},
                                reference=self.reference, left_unit=units['signal_unit'],
                                reference_unit=units['reference_unit'])
