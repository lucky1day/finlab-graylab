#!/usr/bin/env python3
"""Blackbox V2 · 5Y daily T+5 SREV R50 · original down-or-abstain actions."""

from __future__ import annotations

import argparse
import csv
from datetime import date
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Sequence


SCHEME_ID = 'cgb5y_d_t5_srev_pathq50_v1'
DAILY_FILENAME = "daily_output.csv"
TARGET_COLUMN = "TB5YWI0C"
HORIZON = 5
# Frozen 5Y calibration from an2_srev5y_params.json and the 5Y replay protocol.
CALIBRATION = {'m10': (-0.3413353115727002, 10.652634948802687), 'dist_hi20': (-9.821544715447153, 8.863586400211645), 'pos20': (0.435534983914568, 0.35727578320853853)}
THRESHOLD = -0.2542777270801816
FLOOR = 0.35
MIN_FEATURE_DATE = "2020-04-01"
MIN_FEATURE_PHASE = 1021
DEV_LAST = "2024-06-21"
FWD_FIRST = "2024-07-01"
FWD_PHASE = 2045

REQUEST_FIELDS = (
    "request_id",
    "predict_date",
    "feature_date",
    "target_date",
    "daily_cutoff_key",
    "weekly_cutoff_key",
    "monthly_cutoff_key",
)
OUTPUT_FIELDS = (
    "request_id",
    "predict_date",
    "feature_date",
    "target_date",
    "predicted_direction",
)
_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SIX_DIGIT_PATTERN = re.compile(r"[0-9]{6}")


def _strict_date(value: str, field_name: str) -> date:
    if _DATE_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{field_name} must use strict YYYY-MM-DD format")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} is not a valid date") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{field_name} must use strict YYYY-MM-DD format")
    return parsed


def validate_request(request: Any) -> dict[str, str]:
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object or CSV record")
    if set(request) != set(REQUEST_FIELDS) or len(request) != len(REQUEST_FIELDS):
        raise ValueError("request fields must exactly match the seven-field contract")
    if any(not isinstance(request[field], str) for field in REQUEST_FIELDS):
        raise ValueError("all request values must be strings")
    if not request["request_id"].strip():
        raise ValueError("request_id must not be blank")
    predict_date = _strict_date(request["predict_date"], "predict_date")
    feature_date = _strict_date(request["feature_date"], "feature_date")
    target_date = _strict_date(request["target_date"], "target_date")
    cutoff = _strict_date(request["daily_cutoff_key"], "daily_cutoff_key")
    if cutoff != feature_date:
        raise ValueError("daily_cutoff_key must equal feature_date")
    if not (
        feature_date <= predict_date <= target_date
        and feature_date < target_date
    ):
        raise ValueError(
            "dates must satisfy feature_date <= predict_date <= target_date "
            "and feature_date < target_date"
        )
    for field in ("weekly_cutoff_key", "monthly_cutoff_key"):
        if _SIX_DIGIT_PATTERN.fullmatch(request[field]) is None:
            raise ValueError(f"{field} must be a six-digit string")
    return dict(request)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"JSON constant {value} is not allowed")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_request_json(path: Path) -> dict[str, str]:
    try:
        request = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid request JSON: {exc}") from exc
    return validate_request(request)


def load_requests_csv(path: Path) -> list[dict[str, str]]:
    try:
        handle = path.open("r", encoding="utf-8-sig", newline="")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read requests CSV: {exc}") from exc
    with handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise ValueError("requests CSV is empty") from exc
        if len(header) != len(set(header)):
            raise ValueError("requests CSV contains duplicate headers")
        if set(header) != set(REQUEST_FIELDS) or len(header) != len(REQUEST_FIELDS):
            raise ValueError("requests CSV header must exactly match the contract")
        requests: list[dict[str, str]] = []
        for row_number, row in enumerate(reader, start=2):
            if len(row) != len(header):
                raise ValueError(
                    f"requests CSV row {row_number} has missing or extra cells"
                )
            requests.append(validate_request(dict(zip(header, row))))
    if not requests:
        raise ValueError("requests CSV must contain at least one request")
    request_ids = [request["request_id"] for request in requests]
    if len(request_ids) != len(set(request_ids)):
        raise ValueError("request_id values must be unique within a batch")
    return requests


def load_daily_data(data_dir: Path, upper: str) -> dict[str, str]:
    """Read dates and raw target cells through the latest requested cutoff."""
    values = {}
    with (data_dir / DAILY_FILENAME).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        if not header or header[0] != "date" or len(set(header)) != len(header):
            raise ValueError("daily header must start with date and contain unique columns")
        if TARGET_COLUMN not in header:
            raise ValueError(f"daily data is missing {TARGET_COLUMN}")
        column = header.index(TARGET_COLUMN)
        previous = ""
        for row in reader:
            if not row:
                raise ValueError("empty daily row")
            raw_day = row[0].replace("/", "-").removesuffix(" 00:00:00").removesuffix(" 00:00")
            day = _strict_date(raw_day, "daily date").isoformat()
            if day > upper:
                break
            if day <= previous:
                raise ValueError("daily dates must be unique and strictly ascending")
            if len(row) != len(header):
                raise ValueError(f"malformed daily row at {day}")
            values[day] = row[column]
            previous = day
    return values


def predict_score(daily: dict[str, str], cutoff: str) -> tuple[float, int]:
    """Use the observed 5Y path and a continuous forward trading-day phase."""
    if cutoff not in daily:
        raise ValueError(f"daily_cutoff_key not found: {cutoff}")
    if cutoff < MIN_FEATURE_DATE:
        raise ValueError("feature date predates the frozen calibration boundary")
    if DEV_LAST < cutoff < FWD_FIRST:
        raise ValueError("feature date is outside the frozen 5Y request grid")

    # Count every observed trading day from the forward anchor, including
    # the five April observations whose T+5 targets fell after April 30.
    visible = {day: value for day, value in daily.items() if day <= cutoff}
    dates = list(visible)
    if cutoff >= FWD_FIRST:
        anchor, base = FWD_FIRST, FWD_PHASE
    else:
        anchor, base = MIN_FEATURE_DATE, MIN_FEATURE_PHASE
    if anchor not in visible:
        raise ValueError(f"daily data is missing the original phase anchor {anchor}")
    phase = len(dates) - 1 - dates.index(anchor) + base

    window = dates[-20:]
    try:
        y = [float(visible[day]) for day in window]
    except ValueError as exc:
        raise ValueError("missing or invalid 5Y yield in the 20-observation window") from exc
    if len(y) != 20 or not all(math.isfinite(value) for value in y):
        raise ValueError("the feature window needs 20 finite 5Y yields")

    low, high = min(y), max(y)
    if high == low:
        # Undefined range position leaves the main gate off. The frozen floor
        # still applies to this fully observed window.
        return math.nan, phase
    features = {
        "m10": (y[-1] - y[-11]) * 100.0,
        "dist_hi20": (y[-1] - high) * 100.0,
        "pos20": (y[-1] - low) / (high - low),
    }
    score = 0.0
    for key, value in features.items():
        mean, std = CALIBRATION[key]
        score += (value - mean) / (std + 1e-12)
    return score, phase


def direction_from_score(score: float, phase: int) -> int:
    golden_u = ((phase + 1) * ((math.sqrt(5.0) - 1.0) / 2.0)) % 1.0
    return -1 if score > THRESHOLD or golden_u < FLOOR else 0


def generate_results(
    requests: Sequence[dict[str, str]], daily: dict[str, str]
) -> list[dict[str, Any]]:
    results = []
    for request in requests:
        score, phase = predict_score(daily, request["daily_cutoff_key"])
        result = {key: request[key] for key in OUTPUT_FIELDS[:-1]}
        result["predicted_direction"] = direction_from_score(score, phase)
        results.append(result)
    return results


def validate_output_path(output: Path, data_dir: Path) -> Path:
    if os.path.lexists(output):
        raise ValueError("output path already exists")
    if not output.parent.is_dir():
        raise ValueError("output parent must be an existing directory")
    resolved_output = output.parent.resolve() / output.name
    resolved_data_dir = data_dir.resolve()
    if resolved_output == resolved_data_dir or resolved_data_dir in resolved_output.parents:
        raise ValueError("output path must not be inside data-dir")
    return output


def atomic_write_text(output: Path, content: str) -> None:
    descriptor: int | None = None
    temporary_name: str | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
        )
        handle = os.fdopen(descriptor, "w", encoding="utf-8", newline="")
        descriptor = None
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if os.path.lexists(output):
            raise FileExistsError("output path appeared before atomic replacement")
        os.replace(temporary_name, output)
        temporary_name = None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary_name is not None:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass


def _serialize_json(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n"


def _serialize_csv(results: Sequence[dict[str, Any]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(OUTPUT_FIELDS)
    for result in results:
        writer.writerow([result[field] for field in OUTPUT_FIELDS])
    return buffer.getvalue()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    predict_parser = subparsers.add_parser("predict")
    predict_parser.add_argument("--request", type=Path, required=True)
    predict_parser.add_argument("--data-dir", type=Path, required=True)
    predict_parser.add_argument("--output", type=Path, required=True)
    backtest_parser = subparsers.add_parser("backtest")
    backtest_parser.add_argument("--requests", type=Path, required=True)
    backtest_parser.add_argument("--data-dir", type=Path, required=True)
    backtest_parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output = validate_output_path(args.output, args.data_dir)
        requests = (
            [load_request_json(args.request)]
            if args.command == "predict"
            else load_requests_csv(args.requests)
        )
        daily = load_daily_data(args.data_dir, max(r["daily_cutoff_key"] for r in requests))
        results = generate_results(requests, daily)
        content = (
            _serialize_json(results[0])
            if args.command == "predict"
            else _serialize_csv(results)
        )
        atomic_write_text(output, content)
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
