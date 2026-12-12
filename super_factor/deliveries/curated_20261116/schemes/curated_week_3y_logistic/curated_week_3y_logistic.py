"""Self-contained curated-factor rolling model, Blackbox V2 Contract 1.0."""
from __future__ import annotations
import os
for _thread_variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ[_thread_variable] = "1"

"""Blackbox V2 Contract 1.0; embedded verbatim in each delivered strategy.

Only request files and declared DataBridge columns are read.  A model returns
Prediction; scores and probabilities remain internal and never enter Result.
"""

import argparse
import contextlib
import csv
import datetime as dt
import json
import math
import numbers
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import NamedTuple

import numpy as np
import pandas as pd


REQUEST_FIELDS = (
    "request_id", "predict_date", "feature_date", "target_date",
    "daily_cutoff_key", "weekly_cutoff_key", "monthly_cutoff_key",
)
RESULT_FIELDS = (
    "request_id", "predict_date", "feature_date", "target_date", "predicted_direction",
)
TABLES = {
    "daily": ("daily_output.csv", "date", "daily_cutoff_key"),
    "weekly": ("weekly_output.csv", "week_id", "weekly_cutoff_key"),
    "monthly": ("monthly_output.csv", "month_id", "monthly_cutoff_key"),
}
MAX_OUTPUT_BYTES = 50 * 1024 * 1024


class Prediction(NamedTuple):
    direction: int
    score: float | None = None
    probability: float | None = None


def _date_ok(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        return False
    try:
        return dt.date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _key_ok(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{6}", value) is not None


def _fields_ok(fields, expected, what):
    if len(fields) != len(expected) or len(set(fields)) != len(fields) or set(fields) != set(expected):
        raise ValueError(f"{what} must contain exactly the required fields")


def _request(row):
    if not isinstance(row, dict):
        raise ValueError("request must be an object")
    _fields_ok(list(row), REQUEST_FIELDS, "request")
    if any(not isinstance(row[key], str) for key in REQUEST_FIELDS):
        raise ValueError("all request fields must be strings")
    if not row["request_id"].strip():
        raise ValueError("request_id must be nonempty")
    for key in ("predict_date", "feature_date", "target_date", "daily_cutoff_key"):
        if not _date_ok(row[key]):
            raise ValueError(f"invalid {key}")
    for key in ("weekly_cutoff_key", "monthly_cutoff_key"):
        if not _key_ok(row[key]):
            raise ValueError(f"invalid {key}")
    feature, predict, target = row["feature_date"], row["predict_date"], row["target_date"]
    if not (feature <= predict <= target and feature < target):
        raise ValueError("request dates are out of order")
    return {key: row[key] for key in REQUEST_FIELDS}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _load_requests(path, mode):
    with Path(path).open("r", encoding="utf-8", newline="") as stream:
        if mode == "predict":
            return [_request(json.load(stream, object_pairs_hook=_unique_pairs))]
        reader = csv.reader(stream, strict=True)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise ValueError("empty request CSV") from exc
        _fields_ok(header, REQUEST_FIELDS, "request CSV header")
        rows, ids = [], set()
        for values in reader:
            if len(values) != len(header):
                raise ValueError("incomplete request CSV row")
            row = _request(dict(zip(header, values)))
            if row["request_id"] in ids:
                raise ValueError("duplicate request_id")
            ids.add(row["request_id"])
            rows.append(row)
        if not rows:
            raise ValueError("empty request batch")
        return rows


def _read_columns(path, required=None, exact_header=None):
    """Parse CSV structure but retain only named columns; extra values are ignored."""
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise ValueError(f"empty input: {Path(path).name}") from exc
        if not header or any(not name for name in header) or len(set(header)) != len(header):
            raise ValueError(f"invalid or duplicate headers: {Path(path).name}")
        if exact_header is not None and header != list(exact_header):
            raise ValueError(f"invalid header: {Path(path).name}")
        columns = header if required is None else list(required)
        if any(column not in header for column in columns):
            raise ValueError(f"missing consumed column: {Path(path).name}")
        indexes = [header.index(column) for column in columns]
        values = {column: [] for column in columns}
        for row in reader:
            if len(row) != len(header):
                raise ValueError(f"incomplete input CSV row: {Path(path).name}")
            for column, index in zip(columns, indexes):
                values[column].append(row[index])
        if not values[columns[0]]:
            raise ValueError(f"empty input table: {Path(path).name}")
    return header, pd.DataFrame(values)


def _load_catalog(data_dir):
    columns = ["indicators_code", "frequency", "factor_version"]
    _, catalog = _read_columns(Path(data_dir) / "factor_catalog.csv", exact_header=columns)
    if (catalog == "").any().any() or catalog["indicators_code"].duplicated().any():
        raise ValueError("invalid factor catalog rows")
    if not catalog["frequency"].isin(TABLES).all():
        raise ValueError("invalid factor catalog frequency")
    return catalog


def select_catalog_columns(data_dir, frequency, versions):
    """Select factor column names using platform catalog frequency and version."""
    if frequency not in TABLES or not isinstance(versions, (list, tuple, set)) or not versions:
        raise ValueError("invalid factor catalog selection")
    catalog = _load_catalog(data_dir)
    selected = catalog.loc[
        (catalog["frequency"] == frequency) & catalog["factor_version"].isin(versions),
        "indicators_code",
    ].tolist()
    if not selected:
        raise ValueError("no matching catalog columns")
    return selected


def _load_tables(data_dir, consumed_columns):
    if not isinstance(consumed_columns, dict) or not consumed_columns:
        raise ValueError("at least one consumed table must be declared")
    if set(consumed_columns) - set(TABLES):
        raise ValueError("unknown consumed frequency")
    catalog = _load_catalog(data_dir)
    tables, positions = {}, {}
    for frequency, requested in consumed_columns.items():
        filename, key, _ = TABLES[frequency]
        if not isinstance(requested, (list, tuple)) or any(not isinstance(column, str) or not column for column in requested):
            raise ValueError(f"invalid columns for {frequency}")
        if key in requested or len(set(requested)) != len(requested):
            raise ValueError(f"duplicate columns for {frequency}")
        declared = set(catalog.loc[catalog["frequency"] == frequency, "indicators_code"])
        if any(column not in declared for column in requested):
            raise ValueError(f"consumed column absent from {frequency} catalog")
        header, frame = _read_columns(Path(data_dir) / filename, required=[key, *requested])
        if header[0] != key:
            raise ValueError(f"incorrect time-key column: {filename}")
        keys = frame[key].tolist()
        validator = _date_ok if frequency == "daily" else _key_ok
        if any(not validator(value) for value in keys) or len(set(keys)) != len(keys):
            raise ValueError(f"invalid or duplicate time key: {filename}")
        for column in requested:
            values = pd.to_numeric(frame[column].replace("", np.nan), errors="raise")
            if not np.isfinite(values.dropna().to_numpy(dtype=float)).all():
                raise ValueError(f"non-finite value in {filename}: {column}")
            frame[column] = values
        tables[frequency] = frame
        positions[frequency] = {value: index for index, value in enumerate(keys)}
    return tables, positions


def _load_calendar(data_dir):
    _, calendar = _read_columns(Path(data_dir) / "api_wind_date.csv", exact_header=["rdate", "week_id"])
    dates = calendar["rdate"].tolist()
    weeks = calendar["week_id"].tolist()
    if any(not _date_ok(value) for value in dates) or len(set(dates)) != len(dates):
        raise ValueError("invalid or duplicate calendar date")
    if any(not _key_ok(value) for value in weeks):
        raise ValueError("invalid calendar week key")
    return calendar, dict(zip(dates, weeks))


def _validate_cutoffs(row, tables, positions, calendar):
    if calendar is not None and calendar[1].get(row["daily_cutoff_key"]) != row["weekly_cutoff_key"]:
        raise ValueError("daily cutoff does not map to weekly cutoff")
    for frequency in tables:
        if row[TABLES[frequency][2]] not in positions[frequency]:
            raise ValueError(f"cutoff absent in {frequency}")


def _cutoff_frames(row, tables, positions, calendar):
    _validate_cutoffs(row, tables, positions, calendar)
    result = {}
    for frequency, frame in tables.items():
        cutoff = row[TABLES[frequency][2]]
        result[frequency] = frame.iloc[:positions[frequency][cutoff] + 1].copy(deep=True)
    if calendar is not None:
        result["calendar"] = calendar[0].loc[
            calendar[0]["rdate"] <= row["daily_cutoff_key"]
        ].copy(deep=True)
    return result


def _prediction(value):
    if not isinstance(value, Prediction):
        raise ValueError("strategy must return Prediction")
    if isinstance(value.direction, bool) or not isinstance(value.direction, numbers.Integral) or value.direction not in (-1, 0, 1):
        raise ValueError("invalid predicted direction")
    for name, number in (("score", value.score), ("probability", value.probability)):
        if number is not None and (isinstance(number, bool) or not isinstance(number, numbers.Real) or not math.isfinite(number)):
            raise ValueError(f"invalid internal {name}")
    if value.probability is not None and not 0 <= value.probability <= 1:
        raise ValueError("invalid probability")
    return Prediction(int(value.direction), value.score, value.probability)


def _result(row, prediction):
    return {**{field: row[field] for field in RESULT_FIELDS[:-1]}, "predicted_direction": prediction.direction}


def _compute(rows, tables, positions, calendar, predict_one, predict_batch):
    # All cutoffs are checked before running either the batch or independent path.
    for row in rows:
        _validate_cutoffs(row, tables, positions, calendar)

    def independent(row):
        return _prediction(predict_one(dict(row), _cutoff_frames(row, tables, positions, calendar)))

    if predict_batch is None:
        predictions = [independent(row) for row in rows]
    else:
        batch_rows = [dict(row) for row in rows]
        batch_tables = {frequency: frame.copy(deep=True) for frequency, frame in tables.items()}
        if calendar is not None:
            batch_tables["calendar"] = calendar[0].copy(deep=True)
        predictions = list(predict_batch(batch_rows, batch_tables))
        if batch_rows != rows:
            raise ValueError("batch predictor changed request fields or order")
        if len(predictions) != len(rows):
            raise ValueError("batch prediction count mismatch")
        predictions = [_prediction(value) for value in predictions]
        for index in sorted({0, len(rows) // 2, len(rows) - 1}):
            expected = independent(rows[index])
            if predictions[index] != expected or _result(batch_rows[index], predictions[index]) != _result(rows[index], expected):
                raise ValueError(f"batch and independent predictions differ at row {index}")
    return [_result(row, prediction) for row, prediction in zip(rows, predictions)]


def _write_atomic(output, mode, results):
    output, temporary = Path(output), None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            if mode == "predict":
                json.dump(results[0], stream, ensure_ascii=False, allow_nan=False)
                stream.write("\n")
            else:
                writer = csv.DictWriter(stream, fieldnames=RESULT_FIELDS, lineterminator="\n")
                writer.writeheader()
                writer.writerows(results)
            stream.flush()
            os.fsync(stream.fileno())
        if os.path.getsize(temporary) > MAX_OUTPUT_BYTES:
            raise ValueError("output exceeds 50 MiB")
        os.replace(temporary, output)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def _output_path(argv):
    # Recover the designated output even when argparse rejects another argument.
    result = None
    for index, token in enumerate(argv):
        if token == "--output" and index + 1 < len(argv) and not argv[index + 1].startswith("--"):
            result = Path(argv[index + 1])
        elif token.startswith("--output="):
            result = Path(token.split("=", 1)[1])
    return result


def run_cli(predict_one, consumed_columns, predict_batch=None, require_week_mapping=False, argv=None):
    """Return an exit code; the strategy entry point calls sys.exit(run_cli(...))."""
    argv = list(sys.argv[1:] if argv is None else argv)
    output = _output_path(argv)
    sys.stdout.flush()
    original_stdout = os.dup(1)
    try:
        os.dup2(2, 1)
        with contextlib.redirect_stdout(sys.stderr):
            parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
            commands = parser.add_subparsers(dest="mode", required=True)
            for mode in ("predict", "backtest"):
                command = commands.add_parser(mode, add_help=False, allow_abbrev=False)
                command.add_argument("--request" if mode == "predict" else "--requests", required=True)
                command.add_argument("--data-dir", required=True)
                command.add_argument("--output", required=True)
            try:
                args = parser.parse_args(argv)
                request_path = Path(args.request if args.mode == "predict" else args.requests)
                rows = _load_requests(request_path, args.mode)
                data_dir = Path(args.data_dir)
                columns = consumed_columns(data_dir) if callable(consumed_columns) else consumed_columns
                tables, positions = _load_tables(data_dir, columns)
                calendar = _load_calendar(data_dir) if require_week_mapping else None
                results = _compute(rows, tables, positions, calendar, predict_one,
                                   predict_batch if args.mode == "backtest" else None)
                _write_atomic(args.output, args.mode, results)
                return 0
            except (Exception, SystemExit, KeyboardInterrupt) as exc:
                if output is not None:
                    try:
                        output.unlink(missing_ok=True)
                    except OSError as cleanup_error:
                        print(f"error: output cleanup failed: {cleanup_error}", file=sys.stderr)
                print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
                return 1
    finally:
        sys.stdout.flush()
        os.dup2(original_stdout, 1)
        os.close(original_stdout)



from typing import Callable

import numpy as np
import pandas as pd


OperatorFunction = Callable[..., pd.Series]


class OperatorSpec:
    __slots__ = ("name", "category", "family", "arity", "uses_window", "root_only", "function")

    def __init__(self, name, category, family, arity, uses_window, root_only, function):
        self.name = name
        self.category = category
        self.family = family
        self.arity = arity
        self.uses_window = uses_window
        self.root_only = root_only
        self.function = function


OPERATOR_REGISTRY: dict[str, OperatorSpec] = {}
OPERATOR_FAMILIES = {
    "mapping",
    "time_series",
    "regression",
    "arithmetic",
    "logic",
}


def register_operator(
    name: str,
    category: str,
    arity: int,
    uses_window: bool = False,
    *,
    family: str | None = None,
    root_only: bool = False,
):
    if category not in {"unary", "lagged", "rolling", "binary", "ternary"}:
        raise ValueError(f"Unsupported operator category: {category}")
    if arity not in {1, 2, 3}:
        raise ValueError("Operator arity must be 1, 2 or 3")
    resolved_family = family or (
        "time_series"
        if category in {"lagged", "rolling"}
        else "mapping"
        if category == "unary"
        else "arithmetic"
    )
    if resolved_family not in OPERATOR_FAMILIES:
        raise ValueError(f"Unsupported operator family: {resolved_family}")

    def decorator(function: OperatorFunction) -> OperatorFunction:
        if name in OPERATOR_REGISTRY:
            raise ValueError(f"Duplicate operator registration: {name}")
        OPERATOR_REGISTRY[name] = OperatorSpec(
            name,
            category,
            resolved_family,
            arity,
            uses_window,
            root_only,
            function,
        )
        return function

    return decorator


def _required_window(window: int | None) -> int:
    if window is None or int(window) < 1:
        raise ValueError("This operator requires a positive window")
    return int(window)


def _linear_slope(values: np.ndarray) -> float:
    y = np.asarray(values, dtype=float)
    valid = np.isfinite(y)
    if valid.sum() < 2:
        return np.nan
    x = np.arange(len(y), dtype=float)[valid]
    y = y[valid]
    centered_x = x - x.mean()
    denominator = float(np.dot(centered_x, centered_x))
    if denominator <= 1e-12:
        return np.nan
    centered_y = y - y.mean()
    if len(values) == 5 and valid.all():
        # Preserve the original OpenBLAS accumulation order: a one-ULP
        # difference before a rolling rank can change a tied observation.
        terms = centered_x * centered_y
        return float(((terms[0] + (terms[1] + terms[3])) + terms[4]) / denominator)
    return float(np.dot(centered_x, centered_y) / denominator)


def _skewness(values: np.ndarray) -> float:
    sample = np.asarray(values, dtype=float)
    sample = sample[np.isfinite(sample)]
    if len(sample) < 3:
        return np.nan
    centered = sample - sample.mean()
    variance = float(np.mean(centered**2))
    if variance <= 1e-24:
        return np.nan
    biased = float(np.mean(centered**3) / variance**1.5)
    size = len(sample)
    return float(np.sqrt(size * (size - 1)) / (size - 2) * biased)


def _excess_kurtosis(values: np.ndarray) -> float:
    sample = np.asarray(values, dtype=float)
    sample = sample[np.isfinite(sample)]
    if len(sample) < 4:
        return np.nan
    centered = sample - sample.mean()
    variance = float(np.mean(centered**2))
    if variance <= 1e-24:
        return np.nan
    biased_excess = float(np.mean(centered**4) / variance**2 - 3.0)
    size = len(sample)
    return float(
        (size - 1)
        / ((size - 2) * (size - 3))
        * ((size + 1) * biased_excess + 6.0)
    )


def _linear_decay(values: np.ndarray) -> float:
    sample = np.asarray(values, dtype=float)
    weights = np.arange(1.0, len(sample) + 1.0)
    valid = np.isfinite(sample)
    if not valid.any():
        return np.nan
    return float(np.dot(sample[valid], weights[valid]) / weights[valid].sum())


def _binary_sign_entropy(values: np.ndarray) -> float:
    changes = np.asarray(values, dtype=float)
    changes = changes[np.isfinite(changes) & (changes != 0.0)]
    if len(changes) < 2:
        return np.nan
    positive = float(np.mean(changes > 0.0))
    if positive in {0.0, 1.0}:
        return 0.0
    return float(
        -(positive * np.log2(positive) + (1.0 - positive) * np.log2(1.0 - positive))
    )


def _largest_signed_shock(values: np.ndarray) -> float:
    changes = np.asarray(values, dtype=float)
    valid = changes[np.isfinite(changes)]
    if not len(valid):
        return np.nan
    return float(valid[np.argmax(np.abs(valid))])


def _latest_extreme_age(values: np.ndarray, *, find_max: bool) -> float:
    sample = np.asarray(values, dtype=float)
    valid = np.isfinite(sample)
    if not valid.any():
        return np.nan
    valid_positions = np.flatnonzero(valid)
    valid_values = sample[valid]
    extreme = np.nanmax(valid_values) if find_max else np.nanmin(valid_values)
    latest_position = valid_positions[valid_values == extreme][-1]
    return float(len(sample) - 1 - latest_position)


@register_operator("neg", "unary", 1)
def _neg(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return -left


@register_operator("identity", "unary", 1)
def _identity(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left


@register_operator("abs", "unary", 1)
def _abs(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.abs()


@register_operator("signed_log", "unary", 1)
def _signed_log(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return np.sign(left) * np.log1p(left.abs())


@register_operator("signed_sqrt", "unary", 1)
def _signed_sqrt(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return np.sign(left) * np.sqrt(left.abs())


@register_operator("signed_square", "unary", 1)
def _signed_square(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    return np.sign(left) * left.abs().pow(2)


@register_operator("tanh", "unary", 1)
def _tanh(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return pd.Series(np.tanh(left), index=left.index, name=left.name)


@register_operator("sign", "unary", 1)
def _sign(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return np.sign(left)


@register_operator("positive_part", "unary", 1)
def _positive_part(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    return left.clip(lower=0.0)


@register_operator("negative_part", "unary", 1)
def _negative_part(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    return left.clip(upper=0.0)


@register_operator("lag", "lagged", 1, uses_window=True)
def _lag(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.shift(_required_window(window))


@register_operator("diff", "lagged", 1, uses_window=True)
def _diff(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.diff(_required_window(window))


@register_operator("pct", "lagged", 1, uses_window=True)
def _pct(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left.pct_change(_required_window(window), fill_method=None)


@register_operator("acceleration", "lagged", 1, uses_window=True)
def _acceleration(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.diff(value).diff(value)


def _min_periods(window: int) -> int:
    return min(window, max(3, window // 2))


@register_operator("mean", "rolling", 1, uses_window=True)
def _mean(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).mean()


@register_operator("median", "rolling", 1, uses_window=True)
def _median(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).median()


@register_operator("std", "rolling", 1, uses_window=True)
def _std(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).std(ddof=0)


@register_operator("rolling_var", "rolling", 1, uses_window=True)
def _rolling_var(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).var(ddof=0)


@register_operator("rolling_sum", "rolling", 1, uses_window=True)
def _rolling_sum(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).sum()


@register_operator("linear_decay", "rolling", 1, uses_window=True)
def _linear_decay_average(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        _linear_decay,
        raw=True,
    )


@register_operator("days_since_max", "rolling", 1, uses_window=True)
def _days_since_max(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        lambda sample: _latest_extreme_age(sample, find_max=True),
        raw=True,
    )


@register_operator("days_since_min", "rolling", 1, uses_window=True)
def _days_since_min(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        lambda sample: _latest_extreme_age(sample, find_max=False),
        raw=True,
    )


@register_operator("rolling_mad", "rolling", 1, uses_window=True)
def _rolling_mad(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        lambda sample: np.nanmedian(
            np.abs(sample - np.nanmedian(sample))
        ),
        raw=True,
    )


@register_operator("rolling_iqr", "rolling", 1, uses_window=True)
def _rolling_iqr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    return rolling.quantile(0.75) - rolling.quantile(0.25)


@register_operator("tail_imbalance", "rolling", 1, uses_window=True)
def _tail_imbalance(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Quantile tail asymmetry: (Q90 + Q10 - 2 * Q50) / (Q90 - Q10)."""
    value = max(3, _required_window(window))
    rolling = left.rolling(value, min_periods=_min_periods(value))
    lower, middle, upper = rolling.quantile(0.1), rolling.quantile(0.5), rolling.quantile(0.9)
    width = upper - lower
    return ((upper + lower - 2.0 * middle) / width.where(width > 1e-12)).mask(width <= 1e-12, 0.0)


@register_operator("max_drawdown", "rolling", 1, uses_window=True)
def _max_drawdown(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Largest preceding-peak to later-trough fall, in input units, within a window."""
    value = max(3, _required_window(window))

    def drawdown(sample: np.ndarray) -> float:
        valid = sample[np.isfinite(sample)]
        return float(np.max(np.maximum.accumulate(valid) - valid)) if len(valid) else np.nan

    return left.rolling(value, min_periods=_min_periods(value)).apply(drawdown, raw=True)


@register_operator("rolling_skew", "rolling", 1, uses_window=True)
def _rolling_skew(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    return left.rolling(
        value,
        min_periods=max(3, _min_periods(value)),
    ).apply(_skewness, raw=True)


@register_operator("rolling_kurt", "rolling", 1, uses_window=True)
def _rolling_kurt(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(4, _required_window(window))
    return left.rolling(
        value,
        min_periods=max(4, _min_periods(value)),
    ).apply(_excess_kurtosis, raw=True)


@register_operator("volatility_change", "rolling", 1, uses_window=True)
def _volatility_change(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    volatility = left.rolling(value, min_periods=_min_periods(value)).std(ddof=0)
    return volatility.diff(value)


@register_operator("change_volatility", "rolling", 1, uses_window=True)
def _change_volatility(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Realized volatility of one-step changes rather than levels."""
    value = max(2, _required_window(window))
    return left.diff().rolling(
        value,
        min_periods=_min_periods(value),
    ).std(ddof=0)


@register_operator("change_asymmetry", "rolling", 1, uses_window=True)
def _change_asymmetry(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Compare the RMS magnitude of positive and negative one-step changes."""
    value = max(3, _required_window(window))
    min_periods = _min_periods(value)
    changes = left.diff()
    positive_rms = changes.clip(lower=0.0).pow(2).rolling(
        value,
        min_periods=min_periods,
    ).mean().pow(0.5)
    negative_rms = changes.clip(upper=0.0).abs().pow(2).rolling(
        value,
        min_periods=min_periods,
    ).mean().pow(0.5)
    scale = positive_rms + negative_rms
    return (positive_rms - negative_rms) / scale.where(scale > 1e-12)


@register_operator("shock_intensity", "rolling", 1, uses_window=True)
def _shock_intensity(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Share of recent change energy concentrated in the largest shock."""
    value = max(2, _required_window(window))
    min_periods = _min_periods(value)
    absolute_changes = left.diff().abs()
    largest = absolute_changes.rolling(value, min_periods=min_periods).max()
    energy = absolute_changes.pow(2).rolling(
        value,
        min_periods=min_periods,
    ).sum().pow(0.5)
    return largest / energy.where(energy > 1e-12)


@register_operator("zscore", "rolling", 1, uses_window=True)
def _zscore(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    mean = rolling.mean()
    std = rolling.std(ddof=0)
    return (left - mean) / std.where(std > 1e-12)


@register_operator("rank", "rolling", 1, uses_window=True)
def _rank(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).rank(method="average", pct=True)


@register_operator("history_percentile", "rolling", 1, uses_window=True)
def _history_percentile(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Rank the current observation against finite, strictly preceding values."""
    value = _required_window(window)
    if value < 2:
        raise ValueError("history_percentile requires a window of at least 2")
    samples = left.to_numpy(dtype=float)
    result = np.full(len(samples), np.nan)
    for index, current in enumerate(samples):
        if not np.isfinite(current):
            continue
        history = samples[max(0, index - value):index]
        history = history[np.isfinite(history)]
        if len(history) >= _min_periods(value):
            result[index] = (np.sum(history < current) + 0.5 * np.sum(history == current)) / len(history)
    return pd.Series(result, index=left.index, name=left.name)


@register_operator("ema", "rolling", 1, uses_window=True)
def _ema(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.ewm(span=value, min_periods=_min_periods(value), adjust=False).mean()


@register_operator("ewm_std", "rolling", 1, uses_window=True)
def _ewm_std(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    return left.ewm(
        span=value,
        min_periods=_min_periods(value),
        adjust=False,
    ).std(bias=False)


@register_operator("ema_deviation", "rolling", 1, uses_window=True)
def _ema_deviation(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    average = left.ewm(
        span=value,
        min_periods=_min_periods(value),
        adjust=False,
    ).mean()
    return left - average


@register_operator("slope", "rolling", 1, uses_window=True)
def _slope(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).apply(
        _linear_slope,
        raw=True,
    )


@register_operator("trend_strength", "rolling", 1, uses_window=True)
def _trend_strength(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    min_periods = _min_periods(value)
    slope = left.rolling(value, min_periods=min_periods).apply(
        _linear_slope,
        raw=True,
    )
    noise = left.diff().rolling(value, min_periods=min_periods).std(ddof=0)
    strength = slope / noise.where(noise > 1e-12)
    return strength.mask((noise <= 1e-12) & (slope.abs() <= 1e-12), 0.0)


@register_operator("efficiency_ratio", "rolling", 1, uses_window=True)
def _efficiency_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Kaufman path efficiency: net displacement divided by path length."""
    value = max(2, _required_window(window))
    displacement = left.diff(value).abs()
    path_length = left.diff().abs().rolling(value, min_periods=value).sum()
    return displacement / path_length.where(path_length > 1e-12)


@register_operator("signed_run_length", "rolling", 1, uses_window=True)
def _signed_run_length(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Signed length of the current same-direction change run, capped by window."""
    value = _required_window(window)
    direction = pd.Series(np.sign(left.diff()), index=left.index, dtype=float)
    group = (direction.ne(direction.shift()) | direction.isna()).cumsum()
    run = direction.groupby(group).cumcount().add(1).clip(upper=value)
    result = direction * run / float(value)
    result = result.mask(direction == 0.0, 0.0)
    return result.where(direction.notna())


@register_operator("turning_point_rate", "rolling", 1, uses_window=True)
def _turning_point_rate(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Fraction of valid consecutive changes whose directions reverse."""
    value = max(3, _required_window(window))
    direction = pd.Series(np.sign(left.diff()), index=left.index, dtype=float)
    previous = direction.shift(1)
    valid = direction.notna() & previous.notna()
    turns = (direction * previous < 0.0).astype(float).where(valid)
    return turns.rolling(value, min_periods=_min_periods(value)).mean()


@register_operator("sign_entropy", "rolling", 1, uses_window=True)
def _sign_entropy(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Balance of recent nonzero up/down changes, independent of their order."""
    value = max(3, _required_window(window))
    return left.diff().rolling(value, min_periods=_min_periods(value)).apply(
        _binary_sign_entropy, raw=True
    )


@register_operator("shock_reversal_ratio", "rolling", 1, uses_window=True)
def _shock_reversal_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Current change against the largest shock in the preceding window."""
    value = max(3, _required_window(window))
    change = left.diff()
    past_shock = change.shift(1).rolling(
        value, min_periods=_min_periods(value)
    ).apply(_largest_signed_shock, raw=True)
    return -change / past_shock.where(past_shock.abs() > 1e-12)


@register_operator("mean_reversion", "rolling", 1, uses_window=True)
def _mean_reversion(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling_mean = left.rolling(value, min_periods=_min_periods(value)).mean()
    return left - rolling_mean


@register_operator("range_position", "rolling", 1, uses_window=True)
def _range_position(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    low = rolling.min()
    width = rolling.max() - low
    return (left - low) / width.where(width > 1e-12) - 0.5


@register_operator("robust_zscore", "rolling", 1, uses_window=True)
def _robust_zscore(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = _required_window(window)
    rolling = left.rolling(value, min_periods=_min_periods(value))
    median = rolling.median()
    interquartile_range = rolling.quantile(0.75) - rolling.quantile(0.25)
    robust_scale = 0.7413 * interquartile_range
    return (left - median) / robust_scale.where(robust_scale > 1e-12)


@register_operator("volatility_ratio", "rolling", 1, uses_window=True)
def _volatility_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    changes = left.diff()
    short_volatility = changes.rolling(
        value,
        min_periods=_min_periods(value),
    ).std(ddof=0)
    long_window = 2 * value
    long_volatility = changes.rolling(
        long_window,
        min_periods=_min_periods(long_window),
    ).std(ddof=0)
    return short_volatility / long_volatility.where(long_volatility > 1e-12)


@register_operator("autocorr", "rolling", 1, uses_window=True)
def _autocorr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    return left.rolling(value, min_periods=_min_periods(value)).corr(left.shift(1))


@register_operator("variance_ratio", "rolling", 1, uses_window=True)
def _variance_ratio(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Multi-step variance relative to scaled one-step variance."""
    horizon = max(2, _required_window(window))
    estimation_window = 2 * horizon
    min_periods = horizon
    one_step_variance = left.diff().rolling(
        estimation_window,
        min_periods=min_periods,
    ).var(ddof=0)
    horizon_variance = left.diff(horizon).rolling(
        estimation_window,
        min_periods=min_periods,
    ).var(ddof=0)
    denominator = horizon * one_step_variance
    return horizon_variance / denominator.where(denominator > 1e-12)


@register_operator("rolling_min", "rolling", 1, uses_window=True)
def _rolling_min(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).min()


@register_operator("rolling_max", "rolling", 1, uses_window=True)
def _rolling_max(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    value = _required_window(window)
    return left.rolling(value, min_periods=_min_periods(value)).max()


@register_operator("add", "binary", 2)
def _add(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left + right


@register_operator("sub", "binary", 2)
def _sub(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left - right


@register_operator("mul", "binary", 2)
def _mul(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left * right


@register_operator("div", "binary", 2)
def _div(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return left / right.where(right.abs() > 1e-12)


@register_operator("relative_spread", "binary", 2)
def _relative_spread(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    scale = left.abs() + right.abs()
    return (left - right) / scale.where(scale > 1e-12)


@register_operator("minimum", "binary", 2)
def _minimum(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return pd.concat([left, right], axis=1).min(axis=1)


@register_operator("maximum", "binary", 2)
def _maximum(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return pd.concat([left, right], axis=1).max(axis=1)


@register_operator("normalized_spread", "binary", 2, uses_window=True)
def _normalized_spread(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    spread = left - right
    scale = spread.rolling(value, min_periods=_min_periods(value)).std(ddof=0)
    return spread / scale.where(scale > 1e-12)


def _finite_condition(values: pd.Series) -> pd.Series:
    return (values > 0.0).astype(float).where(np.isfinite(values))


@register_operator("gt", "binary", 2, family="logic")
def _gt(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left > right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("ge", "binary", 2, family="logic")
def _ge(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left >= right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("lt", "binary", 2, family="logic")
def _lt(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left < right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("le", "binary", 2, family="logic")
def _le(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return (left <= right).astype(float).where(np.isfinite(left) & np.isfinite(right))


@register_operator("logical_and", "binary", 2, family="logic")
def _logical_and(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    left_state, right_state = _finite_condition(left), _finite_condition(right)
    result = pd.Series(np.nan, index=left.index, name=left.name)
    return result.mask((left_state == 0.0) | (right_state == 0.0), 0.0).mask(
        (left_state == 1.0) & (right_state == 1.0), 1.0
    )


@register_operator("logical_or", "binary", 2, family="logic")
def _logical_or(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    left_state, right_state = _finite_condition(left), _finite_condition(right)
    result = pd.Series(np.nan, index=left.index, name=left.name)
    return result.mask((left_state == 1.0) | (right_state == 1.0), 1.0).mask(
        (left_state == 0.0) & (right_state == 0.0), 0.0
    )


@register_operator("logical_not", "unary", 1, family="logic")
def _logical_not(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    return 1.0 - _finite_condition(left)


@register_operator("if_else", "ternary", 3, family="logic")
def _if_else(
    condition: pd.Series,
    when_true: pd.Series,
    window: int | None,
    when_false: pd.Series,
) -> pd.Series:
    state = _finite_condition(condition)
    selected = when_true.where(state == 1.0, when_false)
    return selected.where(state.notna() & np.isfinite(selected))


@register_operator(
    "signed_compare",
    "binary",
    2,
    family="logic",
    root_only=True,
)
def _signed_compare(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    result = np.sign(left - right).astype(float)
    return result.where(left.notna() & right.notna())


@register_operator(
    "cross_signal",
    "binary",
    2,
    family="logic",
    root_only=True,
)
def _cross_signal(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    previous_left = left.shift(1)
    previous_right = right.shift(1)
    valid = (
        left.notna()
        & right.notna()
        & previous_left.notna()
        & previous_right.notna()
    )
    crossed_above = (left > right) & (previous_left <= previous_right)
    crossed_below = (left < right) & (previous_left >= previous_right)
    result = pd.Series(0.0, index=left.index, name=left.name)
    result = result.mask(crossed_above, 1.0).mask(crossed_below, -1.0)
    return result.where(valid)


@register_operator(
    "regime_gate",
    "binary",
    2,
    family="logic",
    root_only=True,
)
def _regime_gate(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    result = left.where(right > 0.0, 0.0)
    return result.where(left.notna() & right.notna())


@register_operator(
    "rolling_corr",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_corr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    valid = left.notna() & right.notna()
    left_pair = left.where(valid)
    right_pair = right.where(valid)
    rolling = left_pair.rolling(value, min_periods=_min_periods(value))
    correlation = rolling.corr(right_pair)
    enough = valid.rolling(value, min_periods=_min_periods(value)).sum() >= _min_periods(value)
    flat = (rolling.std(ddof=0) <= 1e-12) | (
        right_pair.rolling(value, min_periods=_min_periods(value)).std(ddof=0) <= 1e-12
    )
    return correlation.mask(enough & flat, 0.0)


@register_operator(
    "rolling_change_corr",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_change_corr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Rolling Pearson correlation of one-step changes, not levels."""
    value = max(3, _required_window(window))
    return left.diff().rolling(
        value,
        min_periods=_min_periods(value),
    ).corr(right.diff())


@register_operator("rolling_spearman", "binary", 2, uses_window=True, family="regression")
def _rolling_spearman(left: pd.Series, right: pd.Series | None, window: int | None) -> pd.Series:
    """Rank paired finite observations separately inside each shared trailing window."""
    value = max(3, _required_window(window))
    paired = pd.concat([left, right], axis=1).to_numpy(dtype=float)
    result = np.full(len(paired), np.nan)
    for index in range(len(paired)):
        sample = paired[max(0, index - value + 1):index + 1]
        sample = sample[np.isfinite(sample).all(axis=1)]
        if len(sample) < _min_periods(value):
            continue
        ranks = []
        for column in sample.T:
            _, inverse, counts = np.unique(column, return_inverse=True, return_counts=True)
            midranks = counts.cumsum() - 0.5 * (counts - 1)
            ranked = midranks[inverse]
            ranks.append(ranked - ranked.mean())
        denominator = np.linalg.norm(ranks[0]) * np.linalg.norm(ranks[1])
        result[index] = float(np.dot(*ranks) / denominator) if denominator > 1e-12 else 0.0
    return pd.Series(result, index=left.index, name=left.name)


@register_operator(
    "rolling_lagged_change_corr",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_lagged_change_corr(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Correlation of left changes with one-day-lagged right changes."""
    value = max(3, _required_window(window))
    return left.diff().rolling(
        value,
        min_periods=_min_periods(value),
    ).corr(right.diff().shift(1))


@register_operator(
    "rolling_directional_agreement",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_directional_agreement(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Average signed agreement of paired one-step change directions."""
    value = max(3, _required_window(window))
    left_change = left.diff()
    right_change = right.diff()
    agreement = pd.Series(
        np.sign(left_change) * np.sign(right_change),
        index=left.index,
        dtype=float,
    ).where(left_change.notna() & right_change.notna())
    return agreement.rolling(value, min_periods=_min_periods(value)).mean()


@register_operator(
    "rolling_cov",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_cov(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(3, _required_window(window))
    return left.rolling(value, min_periods=_min_periods(value)).cov(right)


@register_operator(
    "rolling_change_beta",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_change_beta(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Rolling sensitivity of left changes to right changes."""
    value = max(3, _required_window(window))
    min_periods = _min_periods(value)
    left_change = left.diff()
    right_change = right.diff()
    covariance = left_change.rolling(value, min_periods=min_periods).cov(right_change)
    variance = right_change.rolling(value, min_periods=min_periods).var(ddof=1)
    return covariance / variance.where(variance > 1e-12)


@register_operator(
    "rolling_tracking_error",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_tracking_error(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    """Volatility of the difference between paired one-step changes."""
    value = max(2, _required_window(window))
    active_change = left.diff() - right.diff()
    return active_change.rolling(
        value,
        min_periods=_min_periods(value),
    ).std(ddof=0)


@register_operator(
    "rolling_residual",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_residual(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    value = max(5, _required_window(window))
    min_periods = max(5, value // 2)
    covariance = left.rolling(value, min_periods=min_periods).cov(right)
    variance = right.rolling(value, min_periods=min_periods).var(ddof=0)
    beta = covariance / variance.where(variance > 1e-12)
    return left - beta * right


def _rolling_ols_terms(
    left: pd.Series,
    right: pd.Series,
    window: int | None,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    value = max(5, _required_window(window))
    min_periods = max(5, value // 2)
    rolling_left = left.rolling(value, min_periods=min_periods)
    rolling_right = right.rolling(value, min_periods=min_periods)
    covariance = rolling_left.cov(right)
    variance = rolling_right.var(ddof=1)
    beta = covariance / variance.where(variance > 1e-12)
    alpha = rolling_left.mean() - beta * rolling_right.mean()
    correlation = rolling_left.corr(right)
    return alpha, beta, correlation


@register_operator(
    "rolling_beta",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_beta(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    _, beta, _ = _rolling_ols_terms(left, right, window)
    return beta


@register_operator(
    "rolling_alpha",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_alpha(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    alpha, _, _ = _rolling_ols_terms(left, right, window)
    return alpha


@register_operator(
    "rolling_r2",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_r2(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    _, _, correlation = _rolling_ols_terms(left, right, window)
    return correlation.pow(2)


@register_operator(
    "rolling_ols_residual",
    "binary",
    2,
    uses_window=True,
    family="regression",
)
def _rolling_ols_residual(
    left: pd.Series,
    right: pd.Series | None,
    window: int | None,
) -> pd.Series:
    alpha, beta, _ = _rolling_ols_terms(left, right, window)
    return left - alpha - beta * right


def apply_operator(
    name: str,
    left: pd.Series,
    right: pd.Series | None = None,
    window: int | None = None,
    *,
    third: pd.Series | None = None,
) -> pd.Series:
    try:
        spec = OPERATOR_REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"Unknown operator: {name}") from exc
    if spec.arity >= 2 and right is None:
        raise ValueError(f"Binary operator requires a right operand: {name}")
    if spec.arity == 3:
        if third is None:
            raise ValueError(f"Ternary operator requires a third operand: {name}")
        return spec.function(left, right, window, third).replace([np.inf, -np.inf], np.nan)
    if third is not None:
        raise ValueError(f"Operator does not accept a third operand: {name}")
    return spec.function(left, right, window).replace([np.inf, -np.inf], np.nan)


# The following uses only DataBridge daily columns and embedded specifications.
# Operators above retain the original framework's numerical definitions.
FACTOR_RAW_FIELDS = (
    "TB1YWI0C", "TB3YWI0C", "TB5YWI0C", "TB7YWI0C", "TB0YWI0C",
    "TB5YWI0V", "90000007", "DR007IB0", "DR007IBC", "DR007IBH", "DR007IBL",
)


def prepare_factor_features(daily):
    """Prepare the frozen causal inputs. Keep the full preceding daily history.

    Values are in the source CSV units. No filling or scaling is performed.
    CURVE__level is the mean of 3Y, 5Y and 10Y only, matching the frozen config.
    """
    missing = sorted(set(FACTOR_RAW_FIELDS) - set(daily.columns))
    if missing:
        raise ValueError(f"Missing factor input columns: {missing}")
    frame = daily.loc[:, FACTOR_RAW_FIELDS].apply(pd.to_numeric, errors="raise").astype(float)
    if not isinstance(frame.index, pd.DatetimeIndex) or not frame.index.is_unique or not frame.index.is_monotonic_increasing:
        raise ValueError("Daily feature index must have unique, increasing dates")
    if np.isinf(frame.to_numpy()).any():
        raise ValueError("Infinite input value")
    # Original configs had target columns 3Y/5Y/10Y only: CURVE__level is their mean.
    levels = frame[["TB3YWI0C", "TB5YWI0C", "TB0YWI0C"]]
    frame["CURVE__level"] = levels.mean(axis=1)
    frame["CURVE__slope_10y_3y"] = frame["TB0YWI0C"] - frame["TB3YWI0C"]
    for tenor, field in (("3y", "TB3YWI0C"), ("5y", "TB5YWI0C"), ("10y", "TB0YWI0C")):
        for lag in (1, 5):
            frame[f"CURVE__{tenor}_d{lag}"] = frame[field].diff(lag)
    width = frame["DR007IBH"] - frame["DR007IBL"]
    frame["CURVE__funding_dr007_range"] = width
    frame["CURVE__funding_dr007_close_location"] = (
        (frame["DR007IBC"] - frame["DR007IBL"]) / width.where(width.abs() > 1e-12) - 0.5
    )
    frame["CURVE__funding_dr007_open_gap"] = frame["DR007IB0"] - frame["DR007IBC"].shift(1)
    return frame


def _expression_key(spec):
    if spec is None:
        return None
    return (spec["op"], spec.get("field"), spec.get("window"), spec.get("value"),
            _expression_key(spec.get("left")), _expression_key(spec.get("right")),
            _expression_key(spec.get("third")))


def _evaluate_factor_expression(spec, features, cache):
    key = _expression_key(spec)
    if key in cache:
        return cache[key]
    op = spec["op"]
    if op == "raw":
        value = features[spec["field"]].astype(float)
    elif op == "constant":
        value = pd.Series(float(spec["value"]), index=features.index, dtype=float)
    else:
        left = _evaluate_factor_expression(spec["left"], features, cache)
        right = _evaluate_factor_expression(spec["right"], features, cache) if spec.get("right") is not None else None
        third = _evaluate_factor_expression(spec["third"], features, cache) if spec.get("third") is not None else None
        value = apply_operator(op, left, right, spec.get("window"), third=third)
    cache[key] = value
    return value


def _evaluate_factor_genome(spec, features, cache):
    def transformed(field, op, window):
        key = ("gp_transform", field, op, int(window))
        if key not in cache:
            cache[key] = apply_operator(op, features[field], window=max(1, int(window)))
        return cache[key]
    left = transformed(spec["y"], spec["y_transform"], spec["y_window"])
    if spec["mode"] == "identity":
        return left
    right = transformed(spec["x"], spec["x_transform"], spec["x_window"])
    if spec["mode"] == "if_else":
        third = features[spec["z"]] if spec.get("z") else pd.Series(0., index=features.index)
        return apply_operator(spec["mode"], left, right, third=third)
    return apply_operator(spec["mode"], left, right, spec.get("mode_window") or spec["y_window"])


def calculate_factor_values(features, sources, factor_ids):
    """Calculate each original factor on the daily clock, before quantiles.

    This can be shared across requests because every operator uses only the
    current and preceding daily observations. Request-specific clock selection
    and label availability must be handled separately by the caller.
    """
    if len(sources) != len(factor_ids) or len(set(factor_ids)) != len(factor_ids):
        raise ValueError("Factor specifications and unique IDs must match")
    if not isinstance(features.index, pd.DatetimeIndex) or not features.index.is_unique or not features.index.is_monotonic_increasing:
        raise ValueError("Feature dates must be unique and increasing")
    cache = {}
    columns = {}
    for identity, source in zip(factor_ids, sources):
        spec = source["specification"]
        raw = (_evaluate_factor_genome(spec, features, cache) if "y_transform" in spec
               else _evaluate_factor_expression(spec, features, cache))
        raw = raw.astype(float).replace([np.inf, -np.inf], np.nan)
        if source.get("postprocess") == "neg":
            raw = -raw
        elif source.get("postprocess") not in ("identity", "raw"):
            raise ValueError("Unsupported factor postprocess")
        columns[identity] = raw
    return pd.DataFrame(columns, index=features.index)


def score_factor_values(values, sources, factor_ids, decision_dates=None):
    """Score raw factors on one increasing, caller-supplied causal clock.

    For a weekly request, the caller must supply the valid historical sample
    decisions known by that request's cutoff plus its current decision date.
    Backward reindexing cannot see later daily observations, even when the raw
    matrix is shared with requests having later cutoffs.
    """
    if len(sources) != len(factor_ids) or len(set(factor_ids)) != len(factor_ids):
        raise ValueError("Factor specifications and unique IDs must match")
    if list(values.columns) != list(factor_ids):
        raise ValueError("Factor-value columns differ from the requested IDs")
    if not isinstance(values.index, pd.DatetimeIndex) or not values.index.is_unique or not values.index.is_monotonic_increasing:
        raise ValueError("Factor-value dates must be unique and increasing")
    dates = values.index if decision_dates is None else pd.DatetimeIndex(decision_dates)
    if dates.hasnans or not dates.is_unique or not dates.is_monotonic_increasing:
        raise ValueError("Decision dates must be unique and increasing")
    if len(dates) and (not len(values) or dates[-1] > values.index[-1]):
        raise ValueError("Decision date exceeds available factor values")
    sampled = values if decision_dates is None else values.reindex(dates, method="ffill")
    columns = {}
    for identity, source in zip(factor_ids, sources):
        raw = sampled[identity]
        policy = (source.get("signal_policy") or source.get("signal_specs")
                  or (source.get("signal_rule") or {}).get("threshold_policy") or {})
        if policy.get("method") != "self_quantile":
            raise ValueError("Unsupported factor comparison policy")
        lagged = raw.shift(1).rolling(int(policy["history_window"]), min_periods=int(policy["min_history"]))
        lower = lagged.quantile(float(policy["down_quantile"]))
        upper = lagged.quantile(float(policy["up_quantile"]))
        orientation = (source.get("signal_rule") or {}).get("orientation", policy.get("orientation", 1))
        columns[identity] = ((raw - (lower + upper) / 2) * orientation).where(raw.notna() & lower.notna() & upper.notna())
    return pd.DataFrame(columns, index=dates)


def calculate_factor_scores(features, sources, factor_ids, decision_dates=None):
    """Compatibility helper: compute raw values and score one decision clock."""
    if decision_dates is None and any(source["frequency"] != "daily" for source in sources):
        raise ValueError("Weekly/monthly factors require the complete historical decision_dates")
    return score_factor_values(calculate_factor_values(features, sources, factor_ids),
                               sources, factor_ids, decision_dates)


"""In-memory replay of the four frozen 2026-11-13 rolling model rules.

The caller must provide the complete decision-date sequence and preserve the
original per-factor score-availability mask in ``matrix``.  Earlier raw rows may
be retained for factor warm-up; model fitting keeps the original 2022 floor.
There is no filesystem, saved estimator, or request-order state in this module.
"""

import hashlib

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression, LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBClassifier

MODELS = ("xgb", "logistic", "ols", "ridge")
POLICY = {
    "daily": {"lookback_years": 2, "minimum_fit": 100, "minimum_cv_fit": 100, "minimum_validation": 20, "folds": 3},
    "week": {"lookback_years": 3, "minimum_fit": 40, "minimum_cv_fit": 26, "minimum_validation": 6, "folds": 3},
    "month": {"lookback_years": 4, "minimum_fit": 18, "minimum_cv_fit": 12, "minimum_validation": 4, "folds": 2},
}
GRID = {
    "xgb": [{"max_depth": depth, "n_estimators": rounds}
            for depth in (1, 2) for rounds in (50, 150)],
    "logistic": [{"C": value} for value in (.001, .01, .1, 1.)],
    "ols": [{}],
    "ridge": [{"alpha": value} for value in (1000., 100., 10., 1., .1)],
}
# These are the first original decisions with a 2025 target in the frozen data.
# The date clock is independent of future target/realization availability.
DECISION_START = {
    "daily": np.datetime64("2024-12-31", "D"),
    "week": np.datetime64("2025-01-03", "D"),
    "month": np.datetime64("2024-12-15", "D"),
}
MODEL_HISTORY_START = np.datetime64("2022-01-01", "D")


def available_rows(data, asof, years):
    lower = np.datetime64((pd.Timestamp(asof) - pd.DateOffset(years=years)).date())
    eligible = ((data["dates"] >= lower) & (data["dates"] >= MODEL_HISTORY_START)
                & (data["dates"] < asof)
                & ~np.isnat(data["realization_dates"]) & ~np.isnat(data["label_available_at"])
                & (data["realization_dates"] < asof) & (data["label_available_at"] < asof)
                & (data["coverage"] >= .8) & np.isfinite(data["actual"]))
    return np.flatnonzero(eligible)


def validation_folds(data, history, frequency):
    policy = POLICY[frequency]
    folds = []
    for validation in np.array_split(history[len(history) // 2:], policy["folds"]):
        if len(validation) < policy["minimum_validation"]:
            continue
        frontier = data["dates"][validation[0]]
        fitting = history[(data["dates"][history] < frontier)
                          & (data["realization_dates"][history] < frontier)
                          & (data["label_available_at"][history] < frontier)]
        nonflat = fitting[data["actual"][fitting] != 0]
        if len(fitting) >= policy["minimum_cv_fit"] and len(np.unique(data["actual"][nonflat])) == 2:
            folds.append((fitting, validation))
    if not folds:
        raise ValueError(f"Insufficient past-only validation evidence: {frequency}, n={len(history)}")
    return folds


def fit_model(values, actual, name, parameters, seed):
    keep = actual != 0
    x, y = values[keep], actual[keep]
    if len(np.unique(y)) != 2:
        raise ValueError("Both nonflat directions required for training")
    finite = np.isfinite(x)
    # Selection is based exclusively on this fitting window, never future rows.
    active = np.flatnonzero((finite.sum(axis=0) >= 4)
                           & (np.nanstd(np.where(finite, x, np.nan), axis=0) > 0))
    if not len(active):
        raise ValueError("No nonconstant observed training features")
    preprocessing = make_pipeline(SimpleImputer(strategy="median"), StandardScaler())
    transformed = preprocessing.fit_transform(x[:, active])
    if name == "xgb":
        estimator = XGBClassifier(**parameters, learning_rate=.05, min_child_weight=3,
            reg_lambda=10., reg_alpha=.1, subsample=.8, colsample_bytree=.8,
            tree_method="hist", max_bin=64, objective="binary:logistic",
            eval_metric="logloss", random_state=seed, n_jobs=1, verbosity=0)
        estimator.fit(transformed, (y == 1).astype(int))
    elif name == "logistic":
        estimator = LogisticRegression(**parameters, solver="lbfgs", max_iter=4000,
                                       tol=1e-5, random_state=seed)
        estimator.fit(transformed, (y == 1).astype(int))
        if estimator.n_iter_.max() >= estimator.max_iter:
            raise ValueError("Logistic regression did not converge")
    elif name == "ols":
        estimator = LinearRegression().fit(transformed, y)
    elif name == "ridge":
        estimator = Ridge(**parameters, solver="svd").fit(transformed, y)
    else:
        raise ValueError(name)
    return {"preprocessing": preprocessing, "active_columns": active, "estimator": estimator,
            "name": name, "parameters": parameters, "fit_nonflat_rows": len(y),
            "fit_active_features": len(active),
            "ols_design_rank": int(estimator.rank_) + 1 if name == "ols" else None,
            "ols_coefficients_unique": bool(estimator.rank_ == len(active)) if name == "ols" else None}


def predict(bundle, values):
    transformed = bundle["preprocessing"].transform(values[:, bundle["active_columns"]])
    if bundle["name"] in {"xgb", "logistic"}:
        probability = bundle["estimator"].predict_proba(transformed)[:, 1]
        return np.where(probability >= .5, 1, -1), probability
    score = bundle["estimator"].predict(transformed)
    return np.where(score >= 0, 1, -1), score


def fit_evidence(data, fitting):
    return {"training_rows": len(fitting), "nonflat_training_rows": int((data["actual"][fitting] != 0).sum()),
            "first_training_signal": str(data["dates"][fitting].min()),
            "last_training_signal": str(data["dates"][fitting].max()),
            "last_training_realization": str(data["realization_dates"][fitting].max()),
            "last_training_label_available": str(data["label_available_at"][fitting].max())}


def tune(data, history, frequency, name, seed):
    if name == "ols":
        return {}, [], []
    folds = validation_folds(data, history, frequency)
    evidence = [{**fit_evidence(data, fitting), "first_validation_signal": str(data["dates"][validation[0]]),
                 "last_validation_signal": str(data["dates"][validation[-1]]),
                 "last_validation_label_available": str(data["label_available_at"][validation].max()),
                 "validation_rows": len(validation)} for fitting, validation in folds]
    trials = []
    for parameters in GRID[name]:
        results = []
        for fitting, validation in folds:
            bundle = fit_model(data["matrix"][fitting], data["actual"][fitting], name, parameters, seed)
            action, _ = predict(bundle, data["matrix"][validation])
            results.append({"correct": int((action == data["actual"][validation]).sum()), "rows": len(validation)})
        score = sum(row["correct"] for row in results) / sum(row["rows"] for row in results)
        trials.append({"parameters": parameters, "directional_accuracy": score, "fold_results": results})
    best = max(trials, key=lambda row: row["directional_accuracy"])
    return best["parameters"], trials, evidence


def fit_predict(data, prediction_indices, group, model_name):
    """Fit the original monthly rolling models and predict requested row indices.

    ``data`` must include matrix, dates, realization_dates, label_available_at,
    and actual (or target, whose sign supplies actual).  Dates are day-resolution
    arrays; unknown future realization/availability dates may be NaT and future
    labels may be NaN.  All decision rows, including a month's earlier rows,
    must remain in data even for a single-date request.  The caller applies the
    frozen historical factor availability mask before passing matrix.

    Return action and score arrays in exactly the requested order (duplicates
    included), plus audits sorted by each required model's canonical month.
    Actions retain the original +1 = yield decline/bond proxy up convention.
    """
    frequency = group.split("_")[0]
    if frequency not in POLICY or model_name not in MODELS:
        raise ValueError(f"Unknown model group/name: {group}/{model_name}")
    values = np.asarray(data["matrix"], dtype=float)
    dates = np.asarray(data["dates"], dtype="datetime64[D]")
    if values.ndim != 2 or values.shape[0] != len(dates) or not values.shape[1]:
        raise ValueError("Matrix must have one nonempty feature row per decision date")
    if np.isnat(dates).any() or not np.all(np.diff(dates).astype(int) > 0):
        raise ValueError("Nonunique, missing, or unordered decision dates")
    actual = np.asarray(data["actual"] if "actual" in data else np.sign(data["target"]), dtype=float)
    prepared = {"matrix": values, "dates": dates, "actual": actual,
                "realization_dates": np.asarray(data["realization_dates"], dtype="datetime64[D]"),
                "label_available_at": np.asarray(data["label_available_at"], dtype="datetime64[D]"),
                "coverage": np.isfinite(values).mean(axis=1)}
    if any(prepared[key].shape != dates.shape for key in ("actual", "realization_dates", "label_available_at")):
        raise ValueError("Labels and label dates must match the decision-date shape")
    requested = np.asarray(prediction_indices, dtype=np.int64)
    if requested.ndim != 1 or (requested < 0).any() or (requested >= len(dates)).any():
        raise ValueError("Prediction indices must be a one-dimensional in-range sequence")
    if (dates[requested] < DECISION_START[frequency]).any():
        raise ValueError("Requested prediction precedes the frozen evaluation decision clock")
    actions = np.full(len(requested), np.nan)
    scores = np.full(len(requested), np.nan)
    audits = []
    if not len(requested):
        return actions, scores, audits
    seed = int.from_bytes(hashlib.sha256(f"20261113:{group}:{model_name}".encode()).digest()[:4], "big")
    policy = POLICY[frequency]
    months = dates.astype("datetime64[M]")
    evaluation = np.flatnonzero(dates >= DECISION_START[frequency])
    # Canonical blocks come from the complete decision sequence, never from
    # requested rows.  One fitting operation per required month is reused for
    # every requested row in that block, independently of request order.
    for month in np.unique(months[requested]):
        block = evaluation[months[evaluation] == month]
        asof = dates[block[0]]
        history = available_rows(prepared, asof, policy["lookback_years"])
        if len(history) < policy["minimum_fit"]:
            raise ValueError(f"Insufficient rolling fitting observations: {group}/{asof}")
        parameters, trials, folds = tune(prepared, history, frequency, model_name, seed)
        bundle = fit_model(values[history], actual[history], model_name, parameters, seed)
        usable = block[prepared["coverage"][block] >= .8]
        positions = np.flatnonzero((months[requested] == month) & (prepared["coverage"][requested] >= .8))
        # A one-row prediction kernel makes scores identical when a caller
        # truncates data inside a month or requests a different batch shape.
        # Fitting and CV retain the original prediction kernel unchanged.
        for row in np.unique(requested[positions]):
            action, score = predict(bundle, values[row:row + 1])
            matching = positions[requested[positions] == row]
            actions[matching], scores[matching] = action[0], score[0]
        audits.append({"asof": str(asof), **fit_evidence(prepared, history), "parameters": parameters,
                       "cv_folds": folds, "cv_trials": trials, "prediction_rows": len(usable),
                       "first_prediction_signal": str(dates[block].min()),
                       "last_prediction_signal": str(dates[block].max()),
                       "active_features": bundle["fit_active_features"],
                       "ols_design_rank": bundle["ols_design_rank"],
                       "ols_coefficients_unique": bundle["ols_coefficients_unique"],
                       "seed": seed, "group": group, "model": model_name})
    return actions, scores, audits


"""Decision clocks, original targets, and request-independent model inputs.

Only observed daily values are used. Calendar week IDs are opaque vendor keys.
The original target is a bond-price direction proxy: current minus later yield.
The external Blackbox Result reverses that sign to report yield direction.
"""

TARGET_COLUMNS = {"3y": "TB3YWI0C", "5y": "TB5YWI0C", "10y": "TB0YWI0C"}
QUOTE_COLUMNS = ["TB1YWI0C", "TB3YWI0C", "TB5YWI0C", "TB7YWI0C", "TB0YWI0C"]


def _observed_daily(frames):
    daily = frames["daily"].copy()
    daily.index = pd.DatetimeIndex(pd.to_datetime(daily.pop("date"), format="%Y-%m-%d", errors="raise"))
    if daily.empty or not daily.index.is_unique or not daily.index.is_monotonic_increasing:
        raise ValueError("daily dates must be unique and increasing")
    return daily.astype(float)


def _calendar_frame(frames, daily):
    calendar = frames["calendar"].copy()
    calendar.index = pd.DatetimeIndex(pd.to_datetime(calendar.pop("rdate"), format="%Y-%m-%d", errors="raise"))
    calendar = calendar.loc[calendar.index <= daily.index[-1]]
    if not calendar.index.is_unique or not calendar.index.is_monotonic_increasing:
        raise ValueError("calendar dates must be unique and increasing")
    if len(daily.index.difference(calendar.index)):
        raise ValueError("calendar does not cover daily observations")
    runs = calendar.week_id[calendar.week_id.ne(calendar.week_id.shift())]
    if runs.duplicated().any():
        raise ValueError("noncontiguous vendor week IDs")
    return calendar


def _period_history(daily, calendar, frequency):
    trading = daily[QUOTE_COLUMNS].notna().any(axis=1).reindex(calendar.index, fill_value=False)
    trading_dates = calendar.index[trading]
    levels = daily[list(TARGET_COLUMNS.values())]
    rows = []
    decisions = []
    if frequency == "week":
        groups = list(calendar.groupby("week_id", sort=False))
        for number, (_, bucket) in enumerate(groups):
            if number == 0:
                continue
            start, end = bucket.index[0], bucket.index[-1]
            decision = start - pd.Timedelta(days=start.dayofweek + 3)
            prior = trading_dates[(trading_dates < start) & (trading_dates <= decision)]
            days = bucket.index[trading.reindex(bucket.index).to_numpy()]
            if not len(prior):
                continue
            close = prior[-1]
            if close < decision:
                conflict = daily.index[(daily.index > close) & (daily.index <= decision)]
                if len(conflict.difference(trading_dates)):
                    continue
            # The first day of this bucket establishes the preceding decision.
            decisions.append(decision)
            if number == len(groups) - 1 or not len(days):
                continue
            if len(pd.bdate_range(start, end).difference(bucket.index)):
                continue
            if levels.reindex(days).isna().any().any() or levels.loc[close].isna().any():
                continue
            rows.append((decision, days[-1], end, close, days[-1]))
    else:
        months = []
        for month, bucket in calendar.groupby(calendar.index.to_period("M"), sort=False):
            start = month.start_time
            end = start + pd.Timedelta(days=14)
            bucket = bucket.loc[bucket.index.day <= 15]
            decision = end
            if start < daily.index[0] or end > daily.index[-1]:
                continue
            if len(pd.date_range(start, end).difference(bucket.index)):
                continue
            days = bucket.index[trading.reindex(bucket.index).to_numpy()]
            if not len(days) or levels.reindex(days).isna().any().any():
                continue
            decisions.append(decision)
            months.append((month, decision, days[-1]))
        for current, following in zip(months, months[1:]):
            if following[0] == current[0] + 1:
                rows.append((current[1], following[2], following[1], current[2], following[2]))
    return rows, pd.DatetimeIndex(sorted(set(decisions)))


def _model_data(daily, frames, requested_dates):
    features = prepare_factor_features(daily)
    if FREQUENCY == "daily":
        decisions = daily.index
        future = pd.Series(decisions, index=decisions).shift(-5)
        target_dates = pd.to_datetime(future)
        available = target_dates.copy()
        target = daily[TARGET_COLUMNS[TENOR]] - daily[TARGET_COLUMNS[TENOR]].shift(-5)
    else:
        calendar = _calendar_frame(frames, daily)
        rows, decisions = _period_history(daily, calendar, FREQUENCY)
        # A request supplies its observation date; it does not supply a target
        # label. Permit the currently observed period before its next label exists.
        last = daily.index[-1]
        if FREQUENCY == "month":
            pending = last.replace(day=15)
            close = daily.index[daily.index <= pending]
            if len(close) and pending <= max(requested_dates) and (pending - close[-1]).days <= 7:
                decisions = decisions.union(pd.DatetimeIndex([pending]))
        else:
            pending = last + pd.Timedelta(days=4-last.dayofweek)
            if pending <= max(requested_dates) and (pending-last).days <= 7:
                decisions = decisions.union(pd.DatetimeIndex([pending]))
        target_dates = pd.Series(pd.NaT, index=decisions, dtype="datetime64[ns]")
        available = target_dates.copy()
        target = pd.Series(np.nan, index=decisions)
        column = TARGET_COLUMNS[TENOR]
        for signal, realized, known, first, second in rows:
            if signal in decisions:
                target_dates.loc[signal] = realized
                available.loc[signal] = known
                target.loc[signal] = daily.loc[first, column] - daily.loc[second, column]
    raw_values = calculate_factor_values(features, FACTOR_SOURCES, FACTOR_IDS)
    if len(decisions) and decisions[-1] > raw_values.index[-1]:
        # Original period decisions can fall on a weekend/holiday. Carry the
        # already computed daily factor, without adding an operator input bar.
        last_values = raw_values.iloc[[-1]].copy()
        last_values.index = pd.DatetimeIndex([decisions[-1]])
        raw_values = pd.concat([raw_values, last_values])
    scores = score_factor_values(raw_values, FACTOR_SOURCES, FACTOR_IDS,
                                 None if FREQUENCY == "daily" else decisions)
    scores = scores.reindex(decisions)
    # Keep the old unavailable cells unavailable. This constant holds dates and
    # availability only, never a historical factor value, label or model.
    original_dates = pd.DatetimeIndex(pd.to_datetime(FACTOR_AVAILABILITY["dates"]))
    old_rows = scores.index <= original_dates[-1]
    positions = original_dates.get_indexer(scores.index[old_rows])
    for column, ranges in enumerate(FACTOR_AVAILABILITY["finite_index_ranges_inclusive"]):
        allowed = np.zeros(len(original_dates), dtype=bool)
        for left, right in ranges:
            allowed[left:right+1] = True
        # Dates absent from the frozen matrix were never observed there: calculate
        # them normally, as the stated policy requires.  Only cells of dates that
        # are in the frozen matrix keep their original availability.
        keep = np.ones(len(positions), dtype=bool)
        matched = positions >= 0
        keep[matched] = allowed[positions[matched]]
        invalid_dates = scores.index[old_rows][~keep]
        scores.loc[invalid_dates, FACTOR_IDS[column]] = np.nan
    dates = decisions.to_numpy(dtype="datetime64[D]")
    realized = target_dates.reindex(decisions).to_numpy(dtype="datetime64[D]")
    known = available.reindex(decisions).to_numpy(dtype="datetime64[D]")
    values = target.reindex(decisions).to_numpy(dtype=float)
    data = {"matrix": scores.to_numpy(dtype=float), "dates": dates,
            "target": values, "actual": np.sign(values),
            "target_dates": realized, "realization_dates": realized.copy(),
            "label_available_at": known}
    return data


def _consumed_columns(data_dir):
    catalog = pd.read_csv(Path(data_dir)/"factor_catalog.csv", dtype=str, keep_default_na=False)
    selected = set(catalog.loc[(catalog.frequency == "daily") &
                              (catalog.factor_version == "V1.0"), "indicators_code"])
    if not set(FACTOR_RAW_FIELDS).issubset(selected):
        raise ValueError("required V1.0 daily fields missing from catalog")
    return {"daily": list(FACTOR_RAW_FIELDS)}


def _nominal_trigger(value):
    """Map a platform feature_date to this strategy's nominal trigger.

    The platform supplies the last trading day of the week (weekly) or the last
    trading day on or before the 15th (monthly).  The original decision clock is
    the week's nominal Friday and the 15th itself.  The mapping is idempotent and
    uses only the date, never later observations.
    """
    day = pd.Timestamp(value)
    if FREQUENCY == "month":
        if day.day > 15:
            raise ValueError("monthly feature_date must fall on or before the 15th")
        return day.replace(day=15).strftime("%Y-%m-%d")
    if day.dayofweek > 4:
        raise ValueError("weekly feature_date must fall on a weekday")
    return (day + pd.Timedelta(days=4 - day.dayofweek)).strftime("%Y-%m-%d")


def _predict_many(rows, frames):
    daily = _observed_daily(frames)
    if FREQUENCY != "daily":
        rows = [dict(row, feature_date=_nominal_trigger(row["feature_date"])) for row in rows]
    # Period triggers may follow their supplied last observation (e.g. a
    # weekend 15th). Such requests must not inspect later rows even to decide
    # whether that earlier cutoff was sufficient. Group equal prefixes and use
    # the very same algorithm on that prefix; ordinary observed-date requests
    # retain shared factor computation and one fit per month.
    if FREQUENCY != "daily":
        separate = {}
        ordinary = []
        for position, row in enumerate(rows):
            cutoff = row["daily_cutoff_key"]
            if row["feature_date"] > cutoff and daily.index[-1] > pd.Timestamp(cutoff):
                separate.setdefault(cutoff, []).append(position)
            else:
                ordinary.append(position)
        if separate:
            results = [None] * len(rows)
            if ordinary:
                values = _predict_many([rows[i] for i in ordinary], frames)
                for index, value in zip(ordinary, values):
                    results[index] = value
            for cutoff, positions in separate.items():
                prefix = {key: value.copy() for key, value in frames.items()}
                locations = np.flatnonzero(prefix["daily"].date.to_numpy() == cutoff)
                if len(locations) != 1:
                    raise ValueError("daily cutoff missing or duplicated")
                prefix["daily"] = prefix["daily"].iloc[:int(locations[0])+1].copy()
                prefix["calendar"] = prefix["calendar"].loc[prefix["calendar"].rdate <= cutoff].copy()
                values = _predict_many([rows[i] for i in positions], prefix)
                for index, value in zip(positions, values):
                    results[index] = value
            return results
    requested = pd.DatetimeIndex(pd.to_datetime([row["feature_date"] for row in rows]))
    data = _model_data(daily, frames, requested)
    indices = np.searchsorted(data["dates"], requested.to_numpy(dtype="datetime64[D]"))
    if (indices >= len(data["dates"])).any() or not np.array_equal(data["dates"][indices], requested.to_numpy(dtype="datetime64[D]")):
        raise ValueError("feature_date is not an original strategy decision point")
    # All daily operators are causal. No request may select a score based on
    # observations later than its own supplied daily prefix.
    for row, index in zip(rows, indices):
        cutoff = pd.Timestamp(row["daily_cutoff_key"])
        feature = pd.Timestamp(row["feature_date"])
        if FREQUENCY == "daily" and feature > cutoff:
            raise ValueError("daily feature date exceeds cutoff")
        if FREQUENCY != "daily" and cutoff < feature:
            later = daily.index[(daily.index > cutoff) & (daily.index <= feature)]
            if len(later):
                raise ValueError("period feature date uses values beyond its supplied cutoff")
        if FREQUENCY != "daily" and cutoff > feature:
            # A later data snapshot cannot change the score at this observation.
            # Model fitting is separately constrained by the original asof.
            pass
    action, score, _ = fit_predict(data, indices, GROUP, MODEL_NAME)
    predictions = []
    for direction, value in zip(action, score):
        value = float(value)
        if not np.isfinite(value):
            raise ValueError("model score is nonfinite")
        predictions.append(Prediction(-int(direction), value,
                                     value if MODEL_NAME in {"xgb", "logistic"} else None))
    return predictions


def predict_one(row, frames):
    return _predict_many([row], frames)[0]


def predict_batch(rows, frames):
    return _predict_many(rows, frames)


FACTOR_DATA = json.loads('{"factor_ids":["week/gp/3y/v8_20261018T001219_acfe4a2f_week_gp_3y:783190b9a3db2fe57a494c4625a52495b8b613937fb9235eb42f605b10eab707","week/gp/3y/v8_20261018T090005_4dd52608_week_gp_3y:6ee820e6d7582997dbb0cee6dff3ccc910a3f2863f0b0039c6abc54578ab04a8","week/gp/3y/v8_20261020T090005_6d8d0e5d_week_gp_3y:606c94a470dd11d9f5ecfd22f3536da134cb037f3aaf9052bc5daa9a6c4f78d8","week/gp/3y/v8_20261020T180005_a5e9b633_week_gp_3y:c13993c28c5e9d58263b12073d8b3c40b7656c5ecdb72b769dd16dc386a8c4aa","week/gp/3y/v8_20261021T030006_c285ccf4_week_gp_3y:a3e6c5109cb263335bc22f79f11b2eacf9cccf2012f83ecc6544e29279c603f0","week/gp/3y/v8_20261023T210005_61f98956_week_gp_3y:0330d824b79d21337b6d21830ab7646a40e1964d1f31d8fa5f541071b3208dee","week/gp/3y/v8_20261023T210005_61f98956_week_gp_3y:488a84bb035bffb42657c2c2e13a9a4ab4e4acdf8b843394f442882242a30025","week/gp/3y/v8_20261024T000000_a3b50cc4_week_gp_3y:51b0b4522cc551225e880b41ac91937bad4050de53ea8513ab1f782e99c2a635","week/gp/3y/v8_20261024T000000_a3b50cc4_week_gp_3y:a08bc4c519dadf4ba38f35145c8478468472546175ded37fcd1351e938203ff4","week/gp/3y/v8_20261026T090005_0ca72163_week_gp_3y:1f7316d9adec271f2f4a0663afafa5c969015256b77603b7b7f4b15eedefde5f","week/gp/3y/v8_20261028T000005_a984a612_week_gp_3y:7bd9dc739a2942d2d573449e7d207457ccd5131751469bc98c8030bfaabd98cc","week/gp/3y/v8_20261028T150004_7b6bcf22_week_gp_3y:d998533cd0292ec83558b3060ebca7dd1174c0cf9836787d31c7cb2b84e10717","week/gp/3y/v8_20261028T210005_57149ac1_week_gp_3y:3ac1c59d6f720e017e405b0d3f0ebc2ff4d0b421be7ab013a3fa9f3423ceb85f","week/gp/3y/v8_20261029T090004_aca1ad0e_week_gp_3y:28e4bd576e425456fa1df44ea60fc7544023491d7e6cfb60d894c543cb288b57","week/gp/3y/v8_20261029T090004_aca1ad0e_week_gp_3y:cf1c0308d518061c31f76a5d9fecc3a1020e750480d96008bc39a3f39bce71b8","week/gp/3y/v8_20261111T180004_c3c03adb_week_gp_3y:bcbc420b3629eca5248898ff5fc7942cd05d56146a6c794d1e2d626b979858dd","week/gp/3y/v8_20261112T180004_e782e7c6_week_gp_3y:b6d61420a25dc447786ba460d2caafc9e5fd08b459b77dec0ec231e4d803caaf","week/sr/3y/v8_20261019T091755_fae948b6_week_sr_3y:ea99d00ab418d01b184e160d8a0ae0f49d0f51a44e18a23b35010bbc7b00dee8","week/sr/3y/v8_20261024T000000_a3b50cc4_week_sr_3y:3bac347924bbec594c082af8b16bfea30913b0dd454da8162c628e9c237d0661","week/sr/3y/v8_20261026T000000_9a222af4_week_sr_3y:85bbb4793970c5b4d66931ed78a63fb3cb8a2eb2cc145c83cf6ddd78df02e87e","week/sr/3y/v8_20261111T172042_ab22f7cc_week_sr_3y:24d4c48d91b78e83bb84bfce31671094fba5f46f59cdc9d44cccc4015667ad95","week/sr/3y/v8_20261111T180004_c3c03adb_week_sr_3y:2e1c28de98a344a6bb70a8dbe1bc6254a74acc49779de0bebed6a25d75538814","week/sr/3y/v8_20261112T090000_974cb7f3_week_sr_3y:ba9dc359cdc64235ba0c0d9a9e371b7c7f5d23b9e633ad9f0fd5c237654a0645","week/sr/3y/v8_20261112T150004_ab055fd4_week_sr_3y:fb4176fc55293fd7f42e00734ac323b9d5efe4bf8ce5bc399ebd5f8f9e07eef6","week/sr/3y/v8_20261113T060006_84d367f7_week_sr_3y:e4d4a0bdc5fb18efc7c4d00d9990be4cc2fb0e500937c486149f5c34be3ce9e0"],"sources":[{"candidate_id":"783190b9a3db2fe57a494c4625a52495b8b613937fb9235eb42f605b10eab707","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_alpha","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__3y_d5","x_transform":"identity","x_window":1,"y":"90000007","y_transform":"std","y_window":4,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"6ee820e6d7582997dbb0cee6dff3ccc910a3f2863f0b0039c6abc54578ab04a8","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"identity","mode_window":null,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":null,"x_transform":"identity","x_window":1,"y":"90000007","y_transform":"std","y_window":5,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"606c94a470dd11d9f5ecfd22f3536da134cb037f3aaf9052bc5daa9a6c4f78d8","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_alpha","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__5y_d5","x_transform":"identity","x_window":1,"y":"90000007","y_transform":"std","y_window":4,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"c13993c28c5e9d58263b12073d8b3c40b7656c5ecdb72b769dd16dc386a8c4aa","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_residual","mode_window":26,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"TB3YWI0C","x_transform":"median","x_window":4,"y":"90000007","y_transform":"max_drawdown","y_window":26,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"a3e6c5109cb263335bc22f79f11b2eacf9cccf2012f83ecc6544e29279c603f0","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_tracking_error","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__10y_d5","x_transform":"slope","x_window":3,"y":"90000007","y_transform":"diff","y_window":1,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"0330d824b79d21337b6d21830ab7646a40e1964d1f31d8fa5f541071b3208dee","direction":1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"normalized_spread","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__10y_d1","x_transform":"identity","x_window":1,"y":"DR007IBH","y_transform":"median","y_window":8,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"488a84bb035bffb42657c2c2e13a9a4ab4e4acdf8b843394f442882242a30025","direction":1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"normalized_spread","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"90000007","x_transform":"median","x_window":8,"y":"DR007IBH","y_transform":"median","y_window":8,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"51b0b4522cc551225e880b41ac91937bad4050de53ea8513ab1f782e99c2a635","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_tracking_error","mode_window":8,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__slope_10y_3y","x_transform":"median","x_window":4,"y":"DR007IBH","y_transform":"std","y_window":26,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"a08bc4c519dadf4ba38f35145c8478468472546175ded37fcd1351e938203ff4","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_tracking_error","mode_window":8,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__slope_10y_3y","x_transform":"identity","x_window":1,"y":"DR007IBH","y_transform":"std","y_window":26,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"1f7316d9adec271f2f4a0663afafa5c969015256b77603b7b7f4b15eedefde5f","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_tracking_error","mode_window":8,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"TB7YWI0C","x_transform":"max_drawdown","x_window":3,"y":"DR007IBH","y_transform":"volatility_change","y_window":26,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"7bd9dc739a2942d2d573449e7d207457ccd5131751469bc98c8030bfaabd98cc","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"minimum","mode_window":1,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"TB5YWI0C","x_transform":"max_drawdown","x_window":8,"y":"90000007","y_transform":"std","y_window":8,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"d998533cd0292ec83558b3060ebca7dd1174c0cf9836787d31c7cb2b84e10717","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_tracking_error","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"DR007IB0","x_transform":"slope","x_window":8,"y":"90000007","y_transform":"std","y_window":3,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"3ac1c59d6f720e017e405b0d3f0ebc2ff4d0b421be7ab013a3fa9f3423ceb85f","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_tracking_error","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"90000007","x_transform":"mean_reversion","x_window":3,"y":"90000007","y_transform":"change_volatility","y_window":4,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"28e4bd576e425456fa1df44ea60fc7544023491d7e6cfb60d894c543cb288b57","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_alpha","mode_window":26,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"TB5YWI0C","x_transform":"identity","x_window":1,"y":"90000007","y_transform":"std","y_window":26,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"cf1c0308d518061c31f76a5d9fecc3a1020e750480d96008bc39a3f39bce71b8","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"rolling_alpha","mode_window":3,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"TB5YWI0C","x_transform":"mean_reversion","x_window":3,"y":"90000007","y_transform":"std","y_window":4,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"bcbc420b3629eca5248898ff5fc7942cd05d56146a6c794d1e2d626b979858dd","direction":1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periodic_search_contract":"periodic-validation-v1","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2018-01-01","train_end":"2022-12-31","train_start":"2018-01-01","validation_end":"2024-12-31","validation_start":"2023-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"sub","mode_window":1,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":"CURVE__3y_d1","x_transform":"robust_zscore","x_window":8,"y":"CURVE__3y_d1","y_transform":"abs","y_window":1,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"b6d61420a25dc447786ba460d2caafc9e5fd08b459b77dec0ec231e4d803caaf","direction":-1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"GP","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2025-01-01","train_end":"2024-12-31","train_start":"2022-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"down_quantile":0.0,"mode":"identity","mode_window":null,"threshold_mode":"fixed_zero","up_quantile":0.0,"x":null,"x_transform":"identity","x_window":1,"y":"CURVE__3y_d1","y_transform":"zscore","y_window":5,"z":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"ea99d00ab418d01b184e160d8a0ae0f49d0f51a44e18a23b35010bbc7b00dee8","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":null,"left":{"field":"CURVE__5y_d1","left":null,"op":"raw","right":null,"window":null},"op":"rolling_lagged_change_corr","right":{"field":"CURVE__10y_d1","left":null,"op":"raw","right":null,"window":null},"window":1},"op":"mean","right":null,"window":13},"op":"normalized_spread","right":{"field":null,"left":{"field":null,"left":{"field":"90000007","left":null,"op":"raw","right":null,"window":null},"op":"history_percentile","right":null,"window":5},"op":"shock_reversal_ratio","right":null,"window":8},"window":3},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"3bac347924bbec594c082af8b16bfea30913b0dd454da8162c628e9c237d0661","direction":1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":null,"left":{"field":null,"left":{"field":"CURVE__funding_dr007_range","left":null,"op":"raw","right":null,"window":null},"op":"zscore","right":null,"window":60},"op":"mul","right":{"field":"CURVE__10y_d5","left":null,"op":"raw","right":null,"window":null},"window":null},"op":"mean_reversion","right":null,"window":4},"op":"normalized_spread","right":{"field":null,"left":{"field":null,"left":{"field":"CURVE__5y_d1","left":null,"op":"raw","right":null,"window":null},"op":"rolling_lagged_change_corr","right":{"field":"CURVE__10y_d1","left":null,"op":"raw","right":null,"window":null},"window":1},"op":"ema","right":null,"window":26},"window":4},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"85bbb4793970c5b4d66931ed78a63fb3cb8a2eb2cc145c83cf6ddd78df02e87e","direction":-1,"field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2023-01-01","train_end":"2024-12-31","train_start":"2023-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":"CURVE__5y_d1","left":null,"op":"raw","right":null,"window":null},"op":"rolling_lagged_change_corr","right":{"field":"CURVE__10y_d1","left":null,"op":"raw","right":null,"window":null},"window":1},"op":"ema","right":null,"window":8},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"24d4c48d91b78e83bb84bfce31671094fba5f46f59cdc9d44cccc4015667ad95","direction":1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periodic_search_contract":"periodic-validation-v1","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2018-01-01","train_end":"2022-12-31","train_start":"2018-01-01","validation_end":"2024-12-31","validation_start":"2023-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":null,"left":{"field":"TB0YWI0C","left":null,"op":"raw","right":null,"window":null},"op":"zscore","right":null,"window":5},"op":"max_drawdown","right":null,"window":4},"op":"normalized_spread","right":{"field":null,"left":{"field":null,"left":{"field":"CURVE__5y_d1","left":null,"op":"raw","right":null,"window":null},"op":"history_percentile","right":null,"window":5},"op":"mean","right":null,"window":13},"window":4},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"2e1c28de98a344a6bb70a8dbe1bc6254a74acc49779de0bebed6a25d75538814","direction":1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periodic_search_contract":"periodic-validation-v1","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2018-01-01","train_end":"2022-12-31","train_start":"2018-01-01","validation_end":"2024-12-31","validation_start":"2023-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":null,"left":{"field":"TB0YWI0C","left":null,"op":"raw","right":null,"window":null},"op":"zscore","right":null,"window":5},"op":"max_drawdown","right":null,"window":4},"op":"normalized_spread","right":{"field":null,"left":{"field":null,"left":{"field":"CURVE__5y_d1","left":null,"op":"raw","right":null,"window":null},"op":"history_percentile","right":null,"window":5},"op":"mean","right":null,"window":13},"window":3},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"ba9dc359cdc64235ba0c0d9a9e371b7c7f5d23b9e633ad9f0fd5c237654a0645","direction":-1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periodic_search_contract":"periodic-validation-v1","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2018-01-01","train_end":"2022-12-31","train_start":"2018-01-01","validation_end":"2024-12-31","validation_start":"2023-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":"TB5YWI0C","left":null,"op":"raw","right":null,"window":null},"op":"diff","right":null,"window":1},"op":"normalized_spread","right":{"field":null,"left":{"field":null,"left":{"field":"CURVE__10y_d5","left":null,"op":"raw","right":null,"window":null},"op":"rolling_corr","right":{"field":"TB0YWI0C","left":null,"op":"raw","right":null,"window":null},"window":1},"op":"mean","right":null,"window":26},"window":4},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"fb4176fc55293fd7f42e00734ac323b9d5efe4bf8ce5bc399ebd5f8f9e07eef6","direction":-1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2025-01-01","train_end":"2024-12-31","train_start":"2022-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":"dimensionless","tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":"CURVE__3y_d1","left":null,"op":"raw","right":null,"window":null},"op":"zscore","right":null,"window":5},"op":"normalized_spread","right":{"field":null,"left":{"field":"CURVE__funding_dr007_open_gap","left":null,"op":"raw","right":null,"window":null},"op":"mean_reversion","right":null,"window":26},"window":8},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"},{"candidate_id":"e4d4a0bdc5fb18efc7c4d00d9990be4cc2fb0e500937c486149f5c34be3ce9e0","direction":-1,"factor_statistics_contract":"rank-ic-inference-v1","field_metadata":{},"frequency":"weekly","max_raw_dependencies":5,"method":"SR","period_contract":"unified-predictive-v8","periods":{"monitor_end":"latest","monitor_start":"2026-01-01","oos_end":"2025-12-31","oos_start":"2025-01-01","test_end":"latest","test_start":"2025-01-01","train_end":"2024-12-31","train_start":"2022-01-01","validation_end":"2024-12-31","validation_start":"2024-01-01"},"postprocess":"identity","schema_version":1,"signal_policy":null,"signal_rule":null,"signal_specs":{"comparison_orientation":1,"direction_fit_period":"train","down_quantile":0.3,"history_clock":"weekly_decision","history_window":52,"method":"self_quantile","min_history":13,"orientation":-1,"reference_expression":null,"reference_unit":null,"signal_unit":null,"tie_policy":"neutral","up_quantile":0.7,"warmup_policy":"unavailable"},"specification":{"field":null,"left":{"field":null,"left":{"field":"CURVE__3y_d1","left":null,"op":"raw","right":null,"window":null},"op":"zscore","right":null,"window":5},"op":"minimum","right":{"field":null,"left":{"field":"TB1YWI0C","left":null,"op":"raw","right":null,"window":null},"op":"std","right":null,"window":5},"window":null},"target_columns":{"10y":"TB0YWI0C","3y":"TB3YWI0C","5y":"TB5YWI0C"},"target_horizon":5,"target_tenor":"3y"}],"original_availability":{"dates":["2022-01-07","2022-01-14","2022-01-21","2022-01-28","2022-02-11","2022-02-18","2022-02-25","2022-03-04","2022-03-11","2022-03-18","2022-03-25","2022-04-01","2022-04-08","2022-04-15","2022-04-22","2022-04-29","2022-05-06","2022-05-13","2022-05-20","2022-05-27","2022-06-03","2022-06-10","2022-06-17","2022-06-24","2022-07-01","2022-07-08","2022-07-15","2022-07-22","2022-07-29","2022-08-05","2022-08-12","2022-08-19","2022-08-26","2022-09-02","2022-09-09","2022-09-16","2022-09-23","2022-09-30","2022-10-14","2022-10-21","2022-10-28","2022-11-04","2022-11-11","2022-11-18","2022-11-25","2022-12-02","2022-12-09","2022-12-16","2022-12-23","2022-12-30","2023-01-06","2023-01-13","2023-01-20","2023-02-03","2023-02-10","2023-02-17","2023-02-24","2023-03-03","2023-03-10","2023-03-17","2023-03-24","2023-03-31","2023-04-07","2023-04-14","2023-04-21","2023-04-28","2023-05-05","2023-05-12","2023-05-19","2023-05-26","2023-06-02","2023-06-09","2023-06-16","2023-06-23","2023-06-30","2023-07-07","2023-07-14","2023-07-21","2023-07-28","2023-08-04","2023-08-11","2023-08-18","2023-08-25","2023-09-01","2023-09-08","2023-09-15","2023-09-22","2023-09-29","2023-10-13","2023-10-20","2023-10-27","2023-11-03","2023-11-10","2023-11-17","2023-11-24","2023-12-01","2023-12-08","2023-12-15","2023-12-22","2023-12-29","2024-01-05","2024-01-12","2024-01-19","2024-01-26","2024-02-02","2024-02-09","2024-02-23","2024-03-01","2024-03-08","2024-03-15","2024-03-22","2024-03-29","2024-04-05","2024-04-12","2024-04-19","2024-04-26","2024-05-03","2024-05-10","2024-05-17","2024-05-24","2024-05-31","2024-06-07","2024-06-14","2024-06-21","2024-06-28","2024-07-05","2024-07-12","2024-07-19","2024-07-26","2024-08-02","2024-08-09","2024-08-16","2024-08-23","2024-08-30","2024-09-06","2024-09-13","2024-09-20","2024-09-27","2024-10-04","2024-10-11","2024-10-18","2024-10-25","2024-11-01","2024-11-08","2024-11-15","2024-11-22","2024-11-29","2024-12-06","2024-12-13","2024-12-20","2025-01-03","2025-01-10","2025-01-17","2025-01-24","2025-01-31","2025-02-07","2025-02-14","2025-02-21","2025-02-28","2025-03-07","2025-03-14","2025-03-21","2025-03-28","2025-04-04","2025-04-11","2025-04-18","2025-04-25","2025-05-02","2025-05-09","2025-05-16","2025-05-23","2025-05-30","2025-06-06","2025-06-13","2025-06-20","2025-06-27","2025-07-04","2025-07-11","2025-07-18","2025-07-25","2025-08-01","2025-08-08","2025-08-15","2025-08-22","2025-08-29","2025-09-05","2025-09-12","2025-09-19","2025-09-26","2025-10-03","2025-10-10","2025-10-17","2025-10-24","2025-10-31","2025-11-07","2025-11-14","2025-11-21","2025-11-28","2025-12-05","2025-12-12","2025-12-19","2026-01-02","2026-01-09","2026-01-16","2026-01-23","2026-01-30","2026-02-06","2026-02-13","2026-02-27","2026-03-06","2026-03-13","2026-03-20","2026-03-27","2026-04-03","2026-04-10","2026-04-17","2026-04-24","2026-05-01","2026-05-08","2026-05-15","2026-05-22","2026-05-29","2026-06-05","2026-06-12","2026-06-19","2026-06-26","2026-07-03","2026-07-10","2026-07-17","2026-07-24","2026-07-31","2026-08-07"],"finite_index_ranges_inclusive":[[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,106],[108,172],[174,189],[191,221],[223,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[49,231]],[[0,47],[49,231]],[[0,231]],[[49,191],[193,231]],[[49,231]],[[49,231]],[[0,47],[49,231]],[[0,47],[49,231]],[[0,47],[49,231]],[[0,231]],[[0,231]]],"policy":"On dates in this frozen matrix, preserve unavailable cells as NaN. For new dates, calculate normally. Missing original observations are not synthetic training data."}}')
FACTOR_IDS = FACTOR_DATA['factor_ids']
FACTOR_SOURCES = FACTOR_DATA['sources']
FACTOR_AVAILABILITY = FACTOR_DATA['original_availability']
FACTOR_RAW_FIELDS = ['TB1YWI0C', 'TB3YWI0C', 'TB5YWI0C', 'TB7YWI0C', 'TB0YWI0C', 'TB5YWI0V', '90000007', 'DR007IB0', 'DR007IBC', 'DR007IBH', 'DR007IBL']
GROUP = 'week_3y'
FREQUENCY = 'week'
TENOR = '3y'
MODEL_NAME = 'logistic'

if __name__ == '__main__':
    raise SystemExit(run_cli(predict_one, _consumed_columns, predict_batch, require_week_mapping=(FREQUENCY != 'daily')))
