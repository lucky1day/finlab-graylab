"""Build a real, versioned five-file DataBridge from the archived factor replay."""
import argparse
import csv
from hashlib import file_digest, sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from normalize_vendor_export import prepare

PACKAGE = Path(__file__).resolve().parents[1]
VERSION = "C23_20261123"
TABLES = {"daily": "date", "weekly": "week_id", "monthly": "month_id"}
GROUPS = [f"{frequency}_{tenor}" for frequency in ("daily", "week", "month")
          for tenor in ("3y", "5y", "10y")]
CLOCKS = ("SIGNAL", "LABEL_SIGNAL", "LABEL_TARGET", "LABEL_AVAILABLE", "LABEL_VALUE")


def factor_code(factor_id):
    return "C23_F_" + sha256(factor_id.encode("utf-8")).hexdigest()[:24]


def clock_columns(group):
    return [f"C23_{group.upper()}_{key}" for key in CLOCKS]


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_snapshot(path):
    names = ("dates", "signal_close_dates", "target_dates", "label_available_at",
             "target", "factor_ids", "matrix")
    with np.load(path, allow_pickle=False) as data:
        return {name: data[name] for name in names}


def date_codes(values):
    return np.char.replace(values.astype(str), "-", "").astype(np.int64)


def group_frame(group, data, daily_keys):
    columns = clock_columns(group)
    scores = data["matrix"]
    source = data["signal_close_dates"]
    if not set(source).issubset(daily_keys) or len(set(source)) != len(source) or np.isinf(scores).any():
        raise ValueError(f"{group} invalid source keys or factor values")
    factor_fields = [factor_code(item) for item in data["factor_ids"]]
    frame = pd.DataFrame(scores, index=source, columns=factor_fields)
    frame[columns[0]] = date_codes(data["dates"])
    matured = np.isfinite(data["target"])
    if np.isinf(data["target"]).any() or any(
        not np.isin(data[field][~matured].astype(str), ["", "NaT"]).all()
        for field in ("target_dates", "label_available_at")
    ):
        raise ValueError(f"{group} invalid or prematurely published target")
    available = data["label_available_at"][matured]
    realized = data["target_dates"][matured]
    if (np.any(data["dates"][matured] >= realized) or np.any(realized > available)):
        raise ValueError(f"{group} inconsistent realized label chronology")
    position = np.searchsorted(daily_keys, available)
    visible = position < len(daily_keys)
    if np.unique(position[visible]).size != visible.sum():
        raise ValueError(f"{group} cannot map label availability to unique daily keys")
    release = pd.DataFrame({
        columns[1]: date_codes(data["dates"][matured][visible]),
        columns[2]: date_codes(realized[visible]),
        columns[3]: date_codes(available[visible]),
        columns[4]: data["target"][matured][visible],
    }, index=daily_keys[position[visible]])
    return pd.concat([frame, release], axis=1).reindex(columns=[*columns, *factor_fields])


def validate_headers(base, schema):
    catalog = pd.read_csv(base / "factor_catalog.csv", dtype=str)
    codes = []
    for frequency, key in TABLES.items():
        name = f"{frequency}_output.csv"
        with (base / name).open(encoding="utf-8-sig", newline="") as stream:
            header = next(csv.reader(stream))
        expected = schema["files"][name]["columns"]
        if header[0] != key or len(set(header)) != len(header):
            raise ValueError(f"invalid header for {name}")
        baseline = set(expected)
        if [field for field in header if field in baseline] != expected:
            raise ValueError(f"baseline fields missing or out of order: {name}")
        actual = catalog.loc[catalog.frequency == frequency, "indicators_code"].tolist()
        if actual != header[1:]:
            raise ValueError(f"catalog order differs from table: {name}")
        codes.extend(actual)
    if catalog.indicators_code.tolist() != codes or len(set(codes)) != len(codes):
        raise ValueError("catalog must match overall daily, weekly, monthly order")


def build(base, inputs, output):
    output.mkdir(parents=True, exist_ok=True)
    schema = json.loads((PACKAGE / "SOP/data_bridge_v1_schema.json").read_text())
    raw = pd.read_csv(base / "daily_output.csv", dtype=str, keep_default_na=False, encoding="utf-8-sig")
    daily_keys = raw.date.to_numpy(dtype=str)
    if (daily_keys[1:] <= daily_keys[:-1]).any():
        raise ValueError("non-increasing daily date key")
    additions = pd.concat([group_frame(group, read_snapshot(inputs / f"{group}.npz"), daily_keys)
                           for group in GROUPS], axis=1).reindex(daily_keys)
    if (not additions.columns.is_unique or set(additions.columns).intersection(raw.columns)):
        raise ValueError("a derived field name collides with another field")
    daily = pd.concat([raw, additions.reset_index(drop=True)], axis=1)
    daily.to_csv(output / "daily_output.csv", index=False, lineterminator="\n")

    catalog = pd.read_csv(base / "factor_catalog.csv", dtype=str, keep_default_na=False)
    derived = pd.DataFrame({"indicators_code": additions.columns, "frequency": "daily", "factor_version": VERSION})
    catalog = pd.concat([catalog[catalog.frequency == "daily"], derived, catalog[catalog.frequency != "daily"]])
    catalog.to_csv(output / "factor_catalog.csv", index=False, lineterminator="\n")
    for name in ("weekly_output.csv", "monthly_output.csv", "api_wind_date.csv"):
        (output / name).write_bytes((base / name).read_bytes())
    validate_headers(output, schema)
    names = ("daily_output.csv", "weekly_output.csv", "monthly_output.csv",
             "api_wind_date.csv", "factor_catalog.csv")
    return {name: digest(output / name) for name in names}



def verify_increment(previous, candidate, matrices):
    """Require every already issued signal and visible label to retain its original inputs."""
    names_by_group = {group: [*clock_columns(group), *(
        factor_code(item) for item in read_snapshot(matrices / f"{group}.npz")["factor_ids"]
    )] for group in GROUPS}
    consumed = ["date", *(column for columns in names_by_group.values() for column in columns)]
    old = pd.read_csv(previous / "daily_output.csv", usecols=consumed, dtype={"date": str},
                      float_precision="round_trip").set_index("date")
    new = pd.read_csv(candidate / "daily_output.csv", usecols=consumed, dtype={"date": str},
                      float_precision="round_trip").set_index("date")
    if not old.index.equals(new.index[:len(old)]):
        raise ValueError("daily data keys changed in the previously published prefix")
    with (previous / "api_wind_date.csv").open(encoding="utf-8-sig", newline="") as stream:
        old_weeks = {row["rdate"]: row["week_id"] for row in csv.DictReader(stream)}
    with (candidate / "api_wind_date.csv").open(encoding="utf-8-sig", newline="") as stream:
        new_weeks = {row["rdate"]: row["week_id"] for row in csv.DictReader(stream)}
    if any(key not in old_weeks or old_weeks[key] != new_weeks.get(key) for key in old.index):
        raise ValueError("weekly mapping changed in the previously published prefix")

    summary = {}
    for group, fields in names_by_group.items():
        before = old[fields]
        after = new[fields]
        old_signal_rows = before.index[before[fields[0]].notna()]
        old_label_rows = before.index[before[fields[1]].notna()]
        if not len(old_signal_rows):
            raise ValueError(f"{group} previous snapshot has no published signals")
        last = old_signal_rows[-1]
        horizon = before.index <= last
        labels = fields[1:5]
        signals = [fields[0], *fields[5:]]
        pd.testing.assert_frame_equal(before.loc[horizon, signals], after.loc[:last, signals],
                                      check_dtype=False, check_exact=True)
        pd.testing.assert_frame_equal(before.loc[horizon, labels], after.loc[:last, labels],
                                      check_dtype=False, check_exact=True)
        pd.testing.assert_frame_equal(before.loc[old_label_rows, labels], after.loc[old_label_rows, labels],
                                      check_dtype=False, check_exact=True)
        added = after.loc[after.index > last, fields[0]].notna().sum()
        labels_added = after[fields[1]].notna().sum() - len(old_label_rows)
        summary[group] = {"verified_existing_signals": len(old_signal_rows),
                          "new_signals": int(added), "newly_available_labels": int(labels_added)}
    return summary

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    files = parser.add_mutually_exclusive_group(required=True)
    files.add_argument("--source-zip", type=Path)
    files.add_argument("--base-data-dir", type=Path)
    parser.add_argument("--factor-matrix-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--previous-data-dir", type=Path, help="Verify append-only changes against a released five-file snapshot")
    args = parser.parse_args()
    destination = args.output_dir.resolve()
    if destination.exists():
        parser.error("--output-dir must name a new directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".bridge-stage-") as stage:
        stage = Path(stage)
        base = args.base_data_dir
        if base is None:
            base = stage / "vendor"
            prepare(args.source_zip, base)
        candidate = stage / "validated"
        hashes = build(base, args.factor_matrix_dir, candidate)
        report = {"input_sha256": hashes}
        if args.previous_data_dir:
            report["increment"] = verify_increment(args.previous_data_dir, candidate, args.factor_matrix_dir)
        candidate.replace(destination)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
