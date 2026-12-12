"""Frozen research formula. Supply prepared causal features with full warmup history."""
from pathlib import Path
import sys

for parent in Path(__file__).resolve().parents:
    engine = parent / "bond-strategy"
    if (engine / "runner" / "formula_runtime.py").is_file():
        sys.path.insert(0, str(engine))
        break

from runner.formula_runtime import calculate as _calculate, signal as _signal

SOURCE = {'candidate_id': '88e4154b292f8e998d428c15d6e3d71f63f17e040c29cba83f400a4f251c960c',
 'direction': -1,
 'factor_statistics_contract': 'rank-ic-inference-v1',
 'field_metadata': {},
 'frequency': 'weekly',
 'max_raw_dependencies': 5,
 'method': 'SR',
 'period_contract': 'unified-predictive-v8',
 'periods': {'monitor_end': 'latest',
             'monitor_start': '2026-01-01',
             'oos_end': '2025-12-31',
             'oos_start': '2025-01-01',
             'test_end': 'latest',
             'test_start': '2025-01-01',
             'train_end': '2024-12-31',
             'train_start': '2022-01-01',
             'validation_end': '2024-12-31',
             'validation_start': '2024-01-01'},
 'postprocess': 'identity',
 'schema_version': 1,
 'signal_policy': None,
 'signal_rule': None,
 'signal_specs': {'comparison_orientation': 1,
                  'direction_fit_period': 'train',
                  'down_quantile': 0.3,
                  'history_clock': 'weekly_decision',
                  'history_window': 52,
                  'method': 'self_quantile',
                  'min_history': 13,
                  'neutral_policy': 'signed_comparison_margin',
                  'orientation': -1,
                  'participation': 'periodic-full-trade-v1',
                  'reference_expression': None,
                  'reference_unit': None,
                  'signal_unit': 'dimensionless',
                  'tie_policy': 'opposite_direction',
                  'up_quantile': 0.7,
                  'warmup_policy': 'carry_prior_else_opposite_direction'},
 'specification': {'field': None,
                   'left': {'field': None,
                            'left': {'field': 'CURVE__3y_d1',
                                     'left': None,
                                     'op': 'raw',
                                     'right': None,
                                     'window': None},
                            'op': 'zscore',
                            'right': None,
                            'window': 5},
                   'op': 'normalized_spread',
                   'right': {'field': None,
                             'left': {'field': None,
                                      'left': {'field': 'TB5YWI0V',
                                               'left': None,
                                               'op': 'raw',
                                               'right': None,
                                               'window': None},
                                      'op': 'rolling_lagged_change_corr',
                                      'right': {'field': 'CURVE__10y_d1',
                                                'left': None,
                                                'op': 'raw',
                                                'right': None,
                                                'window': None},
                                      'window': 1},
                             'op': 'mean',
                             'right': None,
                             'window': 8},
                   'window': 8},
 'target_columns': {'10y': 'TB0YWI0C', '3y': 'TB3YWI0C', '5y': 'TB5YWI0C'},
 'target_horizon': 5,
 'target_tenor': '5y'}

def calculate(data):
    return _calculate(SOURCE, data)

def signal(data):
    return _signal(SOURCE, data)
