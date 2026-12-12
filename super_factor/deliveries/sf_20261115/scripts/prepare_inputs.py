"""Stage a platform DataBridge snapshot as an input dir for the 265-factor engine.

Usage: python prepare_inputs.py SNAPSHOT_DATA_DIR OUT_DIR

Copies daily/weekly/monthly_output.csv + api_wind_date.csv from the immutable
platform snapshot, copies the package's indicator dictionaries, and derives
weekly_calendar.csv with the package's documented rule
(is_trading_day = at least one finite target quote on that date).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pandas as pd

PKG_DATA = Path(__file__).resolve().parents[1] / "vendor" / "reproduction" / "data"
TARGETS = ["TB1YWI0C", "TB3YWI0C", "TB5YWI0C", "TB7YWI0C", "TB0YWI0C"]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    snap, out = Path(sys.argv[1]), Path(sys.argv[2])
    if out.exists():
        raise SystemExit(f"refusing to overwrite {out}")
    out.mkdir(parents=True)
    for name in ("daily_output.csv", "weekly_output.csv", "monthly_output.csv", "api_wind_date.csv"):
        shutil.copy2(snap / name, out / name)
    for name in ("indicator_dictionary.csv", "indicator_dictionary_supplement.csv"):
        shutil.copy2(PKG_DATA / name, out / name)

    daily = pd.read_csv(out / "daily_output.csv", usecols=["date"] + TARGETS)
    daily["date"] = pd.to_datetime(daily["date"]).dt.strftime("%Y-%m-%d")
    quoted = set(daily.loc[daily[TARGETS].apply(pd.to_numeric, errors="coerce").notna().any(axis=1), "date"])
    cal = pd.read_csv(out / "api_wind_date.csv", dtype={"week_id": str})
    cal["rdate"] = pd.to_datetime(cal["rdate"]).dt.strftime("%Y-%m-%d")
    cal = cal.dropna(subset=["week_id"]).drop_duplicates("rdate").sort_values("rdate")
    cal["is_trading_day"] = cal["rdate"].isin(quoted).astype(int)
    cal[["rdate", "week_id", "is_trading_day"]].to_csv(out / "weekly_calendar.csv", index=False)

    manifest = {
        "source_snapshot_dir": str(snap),
        "files": {p.name: sha(p) for p in sorted(out.glob("*.csv"))},
        "daily_last_date": max(daily["date"]),
        "weekly_calendar_rule": "at_least_one_finite_target_quote_in_daily_output",
    }
    (out / "inputs_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(manifest, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
