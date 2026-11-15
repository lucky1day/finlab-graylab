#!/usr/bin/env python3
"""Blackbox V2 · 7Y daily T+5 · B51 family-0 direction rule."""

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

import numpy as np
import pandas as pd
from scipy.special import ndtr


SCHEME_ID = 'cgb7y_d_t5_f0_w2_a1rng_c0c_v1'
DAILY_FILENAME = "daily_output.csv"
Y1, Y3, Y5, Y7, Y10 = TENORS = ("TB1YWI0C", "TB3YWI0C", "TB5YWI0C", "TB7YWI0C", "TB0YWI0C")
DEV_FIRST = "2016-01-18"
DEV_LAST = "2024-06-21"
FWD_FIRST = "2024-07-01"
MIN_FEATURE_DATE = "2020-04-01"
HOST_FLOOR = 0.35
RNG_THRESHOLD = 0.3422301706128979
NO_SIGNAL_DIRECTION = 0

# Frozen 7Y H1 Ridge A1 score parameters, archived with the 7Y supplement.
MODEL = {'preprocessing': {'mean': [-0.01696165191740415,
                            -0.05167487684729034,
                            -0.07250740375123445,
                            -0.1819940476190479,
                            -0.3694388777555115,
                            -8.018168168168168,
                            7.4319619619619655,
                            0.43682525630422775,
                            2.3175517603369067,
                            0.9668380222384853,
                            0.5132632632632649,
                            -0.01696165191740415,
                            -0.2103013555787315,
                            17.341091445427736,
                            54.623280943025534,
                            9.200327056491586,
                            0.04438319639732537],
                   'std': [2.5976297174485663,
                           4.63719515113009,
                           6.167987013748602,
                           8.98828816289125,
                           13.220115271106161,
                           6.730968837339601,
                           8.834434163065364,
                           0.37167238533430574,
                           1.0645977348553037,
                           0.2698294865853248,
                           0.24095605737010425,
                           2.5976297174485663,
                           14.250884152533004,
                           6.632528989381118,
                           19.113416770172336,
                           5.819393092785204,
                           1.105513653335412],
                   'sig_fill': 1.8603364792695884,
                   'R': [[1.0,
                          0.020636800469146593,
                          0.05383890508209831,
                          0.04662760552449612,
                          -0.0065396887196239135],
                         [0.02063680046914659,
                          1.0,
                          0.020556817978281697,
                          0.05551398906005906,
                          0.04854544284086872],
                         [0.05383890508209831,
                          0.020556817978281697,
                          1.0,
                          0.020028499871518782,
                          0.05542115701378965],
                         [0.04662760552449612,
                          0.05551398906005907,
                          0.020028499871518782,
                          1.0,
                          0.022215551706569924],
                         [-0.0065396887196239135,
                          0.04854544284086872,
                          0.05542115701378965,
                          0.022215551706569924,
                          0.9999999999999998]]},
 'models': [{'coef': [-0.052129801881466084,
                      0.15797161026822648,
                      -0.06836868216241236,
                      -0.24363861849642873,
                      -0.46841597890427294,
                      -0.1596785929222443,
                      0.22675395885060673,
                      0.6568471351133675,
                      -0.18138267371151096,
                      0.059575644312052284,
                      -0.04505307876350268,
                      -0.05212980188146568,
                      0.17110571719221462,
                      -0.2114127314724704,
                      -0.07317318996763916,
                      -0.1525393245909194,
                      0.2645468658018158],
             'intercept': -0.0176817288801584},
            {'coef': [0.035379713826797096,
                      -0.11629554990592329,
                      0.2490914938384562,
                      -0.22638393238922563,
                      -0.2977816234190564,
                      -0.11770138605718963,
                      -0.08574416364872593,
                      0.5173160293102045,
                      -0.24000186994483746,
                      0.06564808491256795,
                      -0.092919784407264,
                      0.03537971382677441,
                      0.1803333309129688,
                      0.05468875292623419,
                      -0.22531607898217168,
                      0.010736461991915129,
                      0.3254433998948554],
             'intercept': -0.026031434184676704},
            {'coef': [0.047636945936960814,
                      -0.011799397952615621,
                      -0.0670894748274033,
                      -0.013909203478787178,
                      -0.33742703117482004,
                      -0.15180520363868796,
                      -0.10967531245052659,
                      0.5481050489975031,
                      -0.1858607770369178,
                      0.013844714272680496,
                      -0.09857645217565922,
                      0.047636945936960357,
                      0.14121502718956078,
                      -0.06941161339675171,
                      -0.14934621751096952,
                      -0.014514792465656672,
                      0.3391094424022385],
             'intercept': -0.024312377210217256},
            {'coef': [-0.07223262516111563,
                      0.36273833811967615,
                      -0.4155732916468367,
                      -0.027783404603193354,
                      -0.26476640546279373,
                      -0.05152605375568007,
                      -0.13995872830004943,
                      0.5391268275930894,
                      -0.21683038320071113,
                      0.027399978944641194,
                      -0.049351139265191864,
                      -0.07223262516110114,
                      0.14865396294577404,
                      0.05707994470681354,
                      -0.19815229359114384,
                      0.18805578318581986,
                      0.20592082160246947],
             'intercept': -0.01817288801571733},
            {'coef': [0.008365521842561872,
                      0.09024484818816643,
                      -0.21968534165308257,
                      0.13266997558900595,
                      0.28586086423486673,
                      -0.3101154357377128,
                      -0.5268636001587217,
                      0.7092407992967418,
                      -0.18218253241716414,
                      -0.024166600544071753,
                      0.11951232001139898,
                      0.008365521842543001,
                      -0.041756489442312326,
                      0.021238956761729794,
                      -0.205524788483167,
                      0.1365105270499306,
                      0.26996403646919287],
             'intercept': -0.028487229862475108}]}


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


def load_daily_data(data_dir: Path, upper: str) -> dict[str, tuple[str, ...]]:
    """Read dates and raw target cells through the latest requested cutoff."""
    values = {}
    with (data_dir / DAILY_FILENAME).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        if not header or header[0] != "date" or len(set(header)) != len(header):
            raise ValueError("daily header must start with date and contain unique columns")
        missing = [key for key in TENORS if key not in header]
        if missing:
            raise ValueError(f"daily data is missing required columns: {missing}")
        columns = [header.index(key) for key in TENORS]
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
            values[day] = tuple(row[i] for i in columns)
            previous = day
    return values


def z(v, minimum, eps=0):
    r = v.rolling(250,min_periods=minimum)
    return (v-r.mean())/(r.std()+eps)


def q_state(d, axis):
    """Frozen A1 probability, G-frame z-score and calendar trailing q33."""
    model = MODEL
    y = d[Y7]
    hi,lo = y.rolling(20).max(),y.rolling(20).min()
    changes = [(y-y.shift(k))*100 for k in (1,3,5,10,20)]
    m1 = changes[0]
    vol20,vol60 = m1.rolling(20,min_periods=15).std(),m1.rolling(60,min_periods=40).std()
    matured = np.sign((y-y.shift(5))*100)
    trail = matured.rolling(20,min_periods=15).apply(lambda a: np.mean(a==-1),raw=True)
    rng = (y.rolling(10).max()-y.rolling(10).min())*100
    features = [*changes,(y-hi)*100,(y-lo)*100,(y-lo)/(hi-lo).replace(0,np.nan),
                vol20,vol20/vol60.where(vol60>0),trail,m1,(y-y.rolling(60).mean())*100,
                (y-d[Y5])*100,(y-d[Y1])*100,rng,z(rng,125)]
    p = model['preprocessing']
    X = np.column_stack(features)[axis]
    X = np.nan_to_num((X-np.array(p['mean']))/(np.array(p['std'])+1e-12),nan=0.)
    mu = np.column_stack([X@np.array(m['coef'])+m['intercept'] for m in model['models']])
    sigma = np.nan_to_num(vol20.iloc[axis].to_numpy(),nan=p['sig_fill'])
    q = ndtr(-mu.sum(axis=1)/np.maximum(sigma*np.sqrt(max(np.sum(p['R']),1e-12)),1e-9))
    qz = z(pd.Series(q),125,1e-12).fillna(0).to_numpy()
    merged = pd.Series(np.nan,index=d.index)
    merged.iloc[axis] = qz
    q33 = merged.rolling(250,min_periods=125).quantile(.33)
    return q,qz,merged,q33


def phase_mask(index):
    return ((index >= DEV_FIRST) & (index <= DEV_LAST)) | (index >= FWD_FIRST)


def host_trace(frame):
    """XSRK ranks on the complete five-tenor observation grid, with frozen floor."""
    complete = frame.dropna(subset=list(TENORS))
    require_finite = np.isfinite(complete.to_numpy()).all()
    if not require_finite:
        raise ValueError("non-finite value in the complete five-tenor grid")
    changes = complete.diff(5).to_numpy()
    # Equal changes keep the source column order: 1Y, 3Y, 5Y, 7Y, 10Y.
    order = np.argsort(changes, axis=1, kind="stable")
    ranks = np.argsort(order, axis=1)[:, TENORS.index(Y7)] + 1
    phase_rows = phase_mask(complete.index)
    scores = ranks[phase_rows]
    score_available = np.isfinite(changes[phase_rows]).all(axis=1)
    phase = np.arange(len(scores))
    golden = np.mod((phase + 1) * ((math.sqrt(5.0) - 1.0) / 2.0), 1.0)
    gate = score_available & (scores >= 4)
    return pd.DataFrame({"host": gate | (golden < HOST_FLOOR),
                         "gate": gate, "phase": phase}, index=complete.index[phase_rows])


def signal_trace(frame):
    host = host_trace(frame)
    axis = np.flatnonzero(phase_mask(frame.index) & np.isfinite(frame[Y7].to_numpy()))
    _, qz, merged, q33 = q_state(frame, axis)
    yield7 = frame[Y7]
    width = (yield7.rolling(10).max() - yield7.rolling(10).min()) * 100.0
    rng = z(width, 125)
    dates = frame.index[axis]
    # The development book aligns absent host rows to its abstention domain.
    active = host["host"].reindex(dates, fill_value=False)
    available = merged.notna() & q33.notna() & rng.notna()
    a1 = (merged < q33).iloc[axis] & ~active
    rng_fire = (rng >= RNG_THRESHOLD).iloc[axis] & ~active
    return pd.DataFrame({"host": active, "A1": a1, "RNG": rng_fire,
                         "qz": qz, "available": available.iloc[axis]}, index=dates)


def direction(host: bool, a1: bool, rng: bool) -> int:
    if host:
        return -1
    if a1 or rng:
        return 1
    return NO_SIGNAL_DIRECTION


def generate_results(
    requests: Sequence[dict[str, str]], daily: dict[str, tuple[str, ...]]
) -> list[dict[str, Any]]:
    results = []
    for request in requests:
        cutoff = request["daily_cutoff_key"]
        if cutoff not in daily:
            raise ValueError(f"daily_cutoff_key not found: {cutoff}")
        if cutoff < MIN_FEATURE_DATE or DEV_LAST < cutoff < FWD_FIRST:
            raise ValueError("feature date is outside the frozen book's deployment axis")
        visible = {day: row for day, row in daily.items() if day <= cutoff}
        frame = pd.DataFrame.from_dict(visible, orient="index", columns=list(TENORS))
        frame = frame.apply(pd.to_numeric, errors="coerce")
        if not np.isfinite(frame.loc[cutoff].to_numpy()).all():
            raise ValueError("cutoff must have finite observations for all five tenors")
        if DEV_FIRST not in frame.index or frame.loc[DEV_FIRST].isna().any():
            raise ValueError("required complete observation at the original phase anchor is missing")
        if cutoff >= FWD_FIRST and FWD_FIRST not in frame.index:
            raise ValueError("the forward phase anchor is missing")
        if not np.isfinite(frame.loc[DEV_FIRST:, Y7].to_numpy()).all():
            raise ValueError("the 7Y observation grid has missing or non-finite values")
        trace = signal_trace(frame).loc[cutoff]
        if not trace["host"] and not trace["available"]:
            raise ValueError("the cutoff does not have finite up-leg features")
        result = {key: request[key] for key in OUTPUT_FIELDS[:-1]}
        result["predicted_direction"] = direction(trace["host"], trace["A1"], trace["RNG"])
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
