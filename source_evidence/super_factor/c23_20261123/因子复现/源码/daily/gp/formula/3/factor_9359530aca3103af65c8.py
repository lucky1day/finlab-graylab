"""Frozen research formula. Supply prepared causal features with full warmup history."""
from pathlib import Path
import sys

for parent in Path(__file__).resolve().parents:
    engine = parent / "bond-strategy"
    if (engine / "runner" / "formula_runtime.py").is_file():
        sys.path.insert(0, str(engine))
        break

from runner.formula_runtime import calculate as _calculate, signal as _signal

SOURCE = {'candidate_id': '38e37db1e6c5825c05d3ae82d9bf75d9eca891da9886d61dbf91d0c0aed0c62e',
 'direction': 1,
 'factor_statistics_contract': 'rank-ic-inference-v1',
 'field_metadata': {'CURVE__funding_dr007_open_gap': {'frequency': 'daily',
                                                      'raw_dependencies': ['DR007IB0', 'DR007IBC'],
                                                      'source_frequency': 'daily',
                                                      'target_frequency': 'daily'},
                    'CURVE__funding_dr007_range': {'frequency': 'daily',
                                                   'raw_dependencies': ['DR007IBH', 'DR007IBL'],
                                                   'source_frequency': 'daily',
                                                   'target_frequency': 'daily'}},
 'frequency': 'daily',
 'max_raw_dependencies': 5,
 'method': 'GP',
 'period_contract': 'unified-predictive-v8',
 'periods': {'monitor_end': 'latest',
             'monitor_start': '2026-01-01',
             'oos_end': '2025-12-31',
             'oos_start': '2025-01-01',
             'test_end': 'latest',
             'test_start': '2023-01-01',
             'train_end': '2024-12-31',
             'train_start': '2023-01-01',
             'validation_end': '2024-12-31',
             'validation_start': '2024-01-01'},
 'postprocess': 'identity',
 'schema_version': 1,
 'signal_policy': None,
 'signal_rule': {'cut_down': 0.3,
                 'cut_up': 0.7,
                 'direction_to_bond_action': {'-1': {'action': 'SELL_OR_REDUCE_DURATION',
                                                     'action_signal': -1},
                                              '0': {'action': 'FLAT', 'action_signal': 0},
                                              '1': {'action': 'BUY_OR_ADD_DURATION',
                                                    'action_signal': 1}},
                 'fit_class_support': {'-1': 174, '0': 10, '1': 298},
                 'fit_method': 'self_quantile_comparison',
                 'fit_metrics': {},
                 'fit_n_obs': 482,
                 'fit_period': 'train_orientation_past_inputs_only',
                 'fit_score': None,
                 'invalid_reason': None,
                 'orientation': -1.0,
                 'task': 't5_bond_price_direction_proxy_zero_sign_3class',
                 'threshold_policy': {'down_quantile': 0.3,
                                      'history_window': 252,
                                      'method': 'self_quantile',
                                      'min_history': 60,
                                      'reference_unit': None,
                                      'signal_unit': None,
                                      'up_quantile': 0.7},
                 'valid': True},
 'signal_specs': None,
 'specification': {'down_quantile': 0.0,
                   'mode': 'rolling_change_corr',
                   'mode_window': 5,
                   'threshold_mode': 'fixed_zero',
                   'up_quantile': 0.0,
                   'x': 'CURVE__funding_dr007_range',
                   'x_transform': 'rank',
                   'x_window': 10,
                   'y': 'CURVE__funding_dr007_open_gap',
                   'y_transform': 'mean',
                   'y_window': 5,
                   'z': None},
 'target_columns': {'10y': 'TB0YWI0C', '3y': 'TB3YWI0C', '5y': 'TB5YWI0C'},
 'target_horizon': 5,
 'target_tenor': '3y'}

def calculate(data):
    return _calculate(SOURCE, data)

def signal(data):
    return _signal(SOURCE, data)
