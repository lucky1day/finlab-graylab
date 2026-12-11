"""Compute all 265 frozen super factors on a given input dir.

Usage: python compute_factors.py INPUT_DIR OUTPUT_DIR

Outputs (gzip CSV, index = date):
  daily_resolution_values.csv.gz   all 265 continuous values on the daily input axis
                                   (weekly/monthly formulas are evaluated on daily
                                   features before sampling, so this is their exact
                                   pre-sampling series)
  native/{daily,weekly,monthly}/{values,signals,scores}.csv.gz
                                   the package's own outputs on each factor's native clock,
                                   with signals/scores CONVERTED TO THE GRAY-LAB SIGN
                                   (+1 / high score = yield up). values are unchanged
                                   (a raw continuous value carries no direction).
  inventory.json                   includes orientation_graylab: sign(corr) the factor's
                                   continuous value is expected to have with the yield change
Formula files and engine are used unchanged from vendor/reproduction.
"""
from __future__ import annotations

SIGN_CONVENTION = {
    "convention": "graylab",
    "meaning": "+1 / higher score = yield up (bond price down); matches t_scheme_* actual_direction",
    "conversion": "signals and scores = -1 * package output; values unchanged",
    "orientation_graylab": "-1 * selected signal rule orientation (signal_policy > signal_specs > signal_rule)",
}


def package_orientation(source) -> int:
    rule = source.get("signal_policy") or source.get("signal_specs") or source.get("signal_rule") or {}
    value = rule.get("orientation")
    if value not in (1, -1, 1.0, -1.0):
        raise ValueError(f"unexpected orientation {value!r} for {source.get('candidate_id')}")
    return int(value)


import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "vendor" / "reproduction"
sys.path.insert(0, str(PKG))
sys.path.insert(0, str(PKG / "bond-strategy"))

import pandas as pd  # noqa: E402

from data_builder import build_dataset  # noqa: E402
from reproduce import load_factor  # noqa: E402
from runner import formula_runtime as fr  # noqa: E402
from runner.formula_runtime import decision_score  # noqa: E402


def daily_resolution(source, data):
    context, candidate, _ = fr._validated(source, data)
    if context[4]:
        raise ValueError("native periodic frames are not expected for this package")
    return fr._postprocess(fr._values(candidate, context, daily=True), source)


def write(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.rename_axis("date").to_csv(path, float_format="%.17g", compression={"method": "gzip", "mtime": 0})


def main() -> None:
    input_dir, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    if out.exists():
        raise SystemExit(f"refusing to overwrite {out}")
    paths = sorted((PKG / "factors").rglob("*.py"))
    if len(paths) != 265:
        raise SystemExit(f"expected 265 formulas, found {len(paths)}")
    datasets, native, daily_cols, inventory = {}, {}, {}, []
    for number, path in enumerate(paths, 1):
        module = load_factor(path)
        source = module.SOURCE
        freq = source["frequency"]
        if freq not in datasets:
            datasets[freq] = build_dataset(freq, input_dir)
            native[freq] = {"values": {}, "signals": {}, "scores": {}}
        data = datasets[freq]
        fid = path.stem
        native[freq]["values"][fid] = module.calculate(data)
        native[freq]["signals"][fid] = -module.signal(data)
        native[freq]["scores"][fid] = -decision_score(source, data)
        daily_cols[fid] = daily_resolution(source, data)
        inventory.append({
            "factor_id": fid,
            "path": path.relative_to(PKG).as_posix(),
            "frequency": freq,
            "target_tenor": source["target_tenor"],
            "method": source["method"],
            "candidate_id": source["candidate_id"],
            "orientation_package": package_orientation(source),
            "orientation_graylab": -package_orientation(source),
        })
        if number % 25 == 0 or number == len(paths):
            print(f"computed {number}/{len(paths)}", flush=True)
    write(pd.DataFrame(daily_cols), out / "daily_resolution_values.csv.gz")
    for freq, kinds in native.items():
        for kind, cols in kinds.items():
            write(pd.DataFrame(cols), out / "native" / freq / f"{kind}.csv.gz")
        if hasattr(datasets[freq], "samples"):
            write(datasets[freq].samples, out / "native" / freq / "samples.csv.gz")
    (out / "inventory.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n")
    (out / "SIGN_CONVENTION.json").write_text(json.dumps(SIGN_CONVENTION, ensure_ascii=False, indent=2) + "\n")
    print(f"wrote {len(inventory)} factors to {out}")


if __name__ == "__main__":
    main()
