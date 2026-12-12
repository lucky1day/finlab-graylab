"""Recalculate the unchanged 265 formulas from the bundled raw data."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "bond-strategy"))

import pandas as pd

from data_builder import build_dataset
from runner.formula_runtime import decision_score


def load_factor(path):
    spec = importlib.util.spec_from_file_location("frozen_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compute_all():
    paths = sorted((ROOT / "factors").rglob("*.py"))
    if len(paths) != 265:
        raise ValueError(f"Expected 265 original formula files; found {len(paths)}")
    datasets = {}
    results = {}
    inventory = []
    for number, path in enumerate(paths, 1):
        module = load_factor(path)
        source = module.SOURCE
        frequency = source["frequency"]
        if frequency not in datasets:
            datasets[frequency] = build_dataset(frequency)
            results[frequency] = {key: {} for key in ("values", "signals", "scores")}
        data = datasets[frequency]
        value = module.calculate(data)
        position = module.signal(data)
        score = decision_score(source, data)
        if not value.notna().any() or not position.notna().any():
            raise ValueError(f"Empty factor or signal: {path}")
        if not set(position.dropna().unique()).issubset({-1.0, 0.0, 1.0}):
            raise ValueError(f"Invalid action signal: {path}")
        factor_id = path.stem
        for key, series in (("values", value), ("signals", position), ("scores", score)):
            results[frequency][key][factor_id] = series
        inventory.append({
            "factor_id": factor_id,
            "path": path.relative_to(ROOT).as_posix(),
            "candidate_id": source["candidate_id"],
            "frequency": frequency,
            "target_tenor": source["target_tenor"],
            "method": source["method"],
            "value_rows": len(value),
            "finite_values": int(value.notna().sum()),
            "finite_signals": int(position.notna().sum()),
        })
        if number % 25 == 0 or number == len(paths):
            print(f"Recalculated {number}/{len(paths)}", flush=True)
    matrices = {}
    contract = json.loads((ROOT / "docs" / "data_contract.json").read_text(encoding="utf-8"))
    input_fields = [item["field"] for item in contract["fields"]]
    for frequency, outputs in results.items():
        matrices[frequency] = {key: pd.DataFrame(columns).rename_axis("date")
                               for key, columns in outputs.items()}
        data = datasets[frequency]
        matrices[frequency]["features"] = data.features[input_fields].rename_axis("date")
        matrices[frequency]["targets"] = data.targets.rename_axis("date")
        if hasattr(data, "samples"):
            matrices[frequency]["samples"] = data.samples.rename_axis("date")
    return matrices, inventory, datasets


def write_results(output, matrices, inventory, datasets):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for frequency, frames in matrices.items():
        folder = output / frequency
        folder.mkdir(exist_ok=True)
        for name, frame in frames.items():
            frame.to_csv(folder / f"{name}.csv.gz", float_format="%.17g",
                         compression={"method": "gzip", "mtime": 0})
    (output / "factor_inventory.json").write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summaries = {}
    for frequency, data in datasets.items():
        summaries[frequency] = {
            "features_rows": len(data.features),
            "features_start": str(data.features.index.min()),
            "features_end": str(data.features.index.max()),
            "target_rows": len(data.targets),
            "feature_metadata": data.feature_metadata,
            "source_metadata": getattr(data, "source_metadata", {}),
        }
    (output / "input_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results")
    args = parser.parse_args()
    matrices, inventory, datasets = compute_all()
    write_results(args.output, matrices, inventory, datasets)
    print(f"Wrote {len(inventory)} factors to {args.output.resolve()}")


if __name__ == "__main__":
    main()
