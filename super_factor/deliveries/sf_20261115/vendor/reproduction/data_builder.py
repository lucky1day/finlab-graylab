"""Build the three frozen input datasets from this package's CSV snapshots."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "bond-strategy"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))


def build_dataset(frequency: str, data_dir: str | Path | None = None):
    """Return BondDataset (daily) or WeeklyDataset (weekly/monthly).

    Input history is never trimmed. For weekly/monthly formulas the daily
    features and planned decision dates must travel together in the dataset;
    passing just a resampled DataFrame changes the frozen formula semantics.
    """
    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("frequency must be daily, weekly, or monthly")
    config_path = ROOT / "config" / f"{frequency}_input.json"
    project = json.loads(config_path.read_text(encoding="utf-8"))
    location = Path(data_dir).resolve() if data_dir is not None else ROOT / "data"
    project["data"]["data_dir"] = str(location)
    if frequency == "daily":
        from runner.bond_data import load_dataset

        config = SimpleNamespace(
            config_path=config_path,
            data=project["data"],
            targets=project["targets"],
            target_tenor="3y",
            target_kind=project["target_kind"],
            target_horizon=project["target_horizon"],
        )
        return load_dataset(config, all_targets=True, for_mining=True)

    from runner.weekly_data import load_weekly_dataset

    return load_weekly_dataset(
        config_path,
        location / project["data"].get("weekly_date_map_file", "weekly_calendar.csv"),
        project_config=project,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frequency", choices=("daily", "weekly", "monthly"))
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    dataset = build_dataset(args.frequency, args.data_dir)
    print(json.dumps({
        "frequency": args.frequency,
        "dataset_type": type(dataset).__name__,
        "feature_rows": len(dataset.features),
        "feature_columns": len(dataset.features.columns),
        "first_input_date": dataset.features.index.min().isoformat(),
        "last_input_date": dataset.features.index.max().isoformat(),
        "target_rows": len(dataset.targets),
        "target_columns": list(dataset.targets.columns),
        "first_decision_date": dataset.targets.index.min().isoformat(),
        "last_decision_date": dataset.targets.index.max().isoformat(),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
