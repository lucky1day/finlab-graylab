"""Frozen research formula. Supply prepared causal features with full warmup history."""
from pathlib import Path
import sys

for parent in Path(__file__).resolve().parents:
    engine = parent / "bond-strategy"
    if (engine / "runner" / "formula_runtime.py").is_file():
        sys.path.insert(0, str(engine))
        break

from runner.formula_runtime import calculate as _calculate, signal as _signal

SOURCE = {'candidate_id': '50b5743290c73f55fc6d10bf3526f3071c667ee5b6e36ed67bff86fb36ade07e',
 'direction': -1,
 'factor_statistics_contract': 'rank-ic-inference-v1',
 'field_metadata': {},
 'frequency': 'weekly',
 'max_raw_dependencies': 5,
 'method': 'SR',
 'period_contract': 'unified-predictive-v8',
 'periodic_search_contract': 'periodic-validation-v1',
 'periods': {'monitor_end': 'latest',
             'monitor_start': '2026-01-01',
             'oos_end': '2025-12-31',
             'oos_start': '2025-01-01',
             'test_end': 'latest',
             'test_start': '2018-01-01',
             'train_end': '2022-12-31',
             'train_start': '2018-01-01',
             'validation_end': '2024-12-31',
             'validation_start': '2023-01-01'},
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
                   'op': 'minimum',
                   'right': {'field': None,
                             'left': {'field': None,
                                      'left': {'field': 'CURVE__3y_d1',
                                               'left': None,
                                               'op': 'raw',
                                               'right': None,
                                               'window': None},
                                      'op': 'sub',
                                      'right': {'field': 'TB0YWI0C',
                                                'left': None,
                                                'op': 'raw',
                                                'right': None,
                                                'window': None},
                                      'window': None},
                             'op': 'tail_imbalance',
                             'right': None,
                             'window': 26},
                   'window': None},
 'target_columns': {'10y': 'TB0YWI0C', '3y': 'TB3YWI0C', '5y': 'TB5YWI0C'},
 'target_horizon': 5,
 'target_tenor': '5y'}

def calculate(data):
    return _calculate(SOURCE, data)

def signal(data):
    return _signal(SOURCE, data)
