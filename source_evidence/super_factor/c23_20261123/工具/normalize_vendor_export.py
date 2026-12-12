"""Convert the user's real export to DataBridge v1 without changing business values."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import zipfile

import pandas as pd


def prepare(source, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source) as archive:
        dictionary = pd.read_csv(io.BytesIO(archive.read("api_wind_indicators_all.csv")),
                                 dtype=str, keep_default_na=False)
        if dictionary.indicators_code.duplicated().any():
            raise ValueError("duplicate dictionary code")
        dictionary = dictionary.set_index("indicators_code")
        catalog = []
        for frequency, key in [("daily", "date"), ("weekly", "week_id"), ("monthly", "month_id")]:
            name = f"{frequency}_output.csv"
            frame = pd.read_csv(io.BytesIO(archive.read(name)), dtype=str, keep_default_na=False)
            if frame.columns[0] != key or not frame.columns.is_unique or frame[key].duplicated().any():
                raise ValueError(f"invalid keys: {name}")
            if frequency == "daily":
                frame[key] = pd.to_datetime(frame[key], format="mixed", errors="raise").dt.strftime("%Y-%m-%d")
            if frame[key].duplicated().any():
                raise ValueError(f"duplicate normalized keys: {name}")
            if frequency == "monthly":
                # The supplied November export omits these Contract 1.0
                # baseline fields. Represent their unavailable values as empty
                # cells; none is consumed by any of the 36 delivered schemes.
                for column in ["M0041340", "M0041341", "M0041342"]:
                    if column not in frame:
                        frame[column] = ""
            for column in frame.columns[1:]:
                row = dictionary.loc[column]
                if row.frequency != {"daily": "日", "weekly": "周", "monthly": "月"}[frequency]:
                    raise ValueError(f"frequency mismatch: {column}")
                if not row.factor_version:
                    raise ValueError(f"missing factor_version: {column}")
                catalog.append([column, frequency, row.factor_version])
            frame.to_csv(destination / name, index=False, encoding="utf-8", lineterminator="\n")
        codes = [row[0] for row in catalog]
        if len(codes) != len(set(codes)):
            raise ValueError("catalog codes must be globally unique")
        with (destination / "factor_catalog.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(["indicators_code", "frequency", "factor_version"])
            writer.writerows(catalog)
        calendar = pd.read_csv(io.BytesIO(archive.read("api_wind_date.csv")), dtype=str, keep_default_na=False)
        if calendar.columns.tolist() != ["rdate", "week_id"] or calendar.rdate.duplicated().any():
            raise ValueError("invalid real calendar")
        calendar.to_csv(destination / "api_wind_date.csv", index=False, encoding="utf-8", lineterminator="\n")
    names = ["daily_output.csv", "weekly_output.csv", "monthly_output.csv", "api_wind_date.csv", "factor_catalog.csv"]
    return {name: hashlib.sha256((destination / name).read_bytes()).hexdigest() for name in names}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-zip", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.source_zip, args.output_dir), indent=2))
