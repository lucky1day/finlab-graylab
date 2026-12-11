"""Compatibility surface for the shared bond data implementation."""

from runner.bond_data import (
    BondDataset,
    _map_weekly_available_dates,
    eligible_fields,
    load_dataset,
    split_masks,
    target_realization_dates,
)

__all__ = [
    "BondDataset",
    "_map_weekly_available_dates",
    "eligible_fields",
    "load_dataset",
    "split_masks",
    "target_realization_dates",
]
