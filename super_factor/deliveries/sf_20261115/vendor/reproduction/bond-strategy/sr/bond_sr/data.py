"""Compatibility surface for the shared bond data implementation."""

from runner.bond_data import (
    BondDataset,
    _map_weekly_available_dates,
    _target_change,
    date_mask,
    eligible_features,
    feature_manifest,
    load_dataset,
    target_realization_dates,
)

__all__ = [
    "BondDataset",
    "_map_weekly_available_dates",
    "_target_change",
    "date_mask",
    "eligible_features",
    "feature_manifest",
    "load_dataset",
    "target_realization_dates",
]
