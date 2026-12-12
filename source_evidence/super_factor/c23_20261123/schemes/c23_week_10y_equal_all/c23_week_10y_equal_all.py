"""Blackbox V2 / Contract 1.0. Selected Treasury factors, 2026-11-23."""
from __future__ import annotations

import os

for thread_env in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
                   "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[thread_env] = "1"


FREQUENCY = 'week'
METHOD = 'equal'
TIER = 'all'
FIRST_SIGNAL = '2016-01-22'
BRIDGE_VERSION = 'C23_20261123'
CLOCK_COLUMNS = ['C23_WEEK_10Y_SIGNAL', 'C23_WEEK_10Y_LABEL_SIGNAL', 'C23_WEEK_10Y_LABEL_TARGET', 'C23_WEEK_10Y_LABEL_AVAILABLE', 'C23_WEEK_10Y_LABEL_VALUE']
FACTOR_COLUMNS = ['C23_F_c8a3e6ce9285871033d9e63a', 'C23_F_fd12f84eb6dafe80d0bf49b9', 'C23_F_bca5c6aa18ccb0267b1d7ad9', 'C23_F_aead167296b3ca2834e68916', 'C23_F_03eebf26bb1779ea8d3eeb3a', 'C23_F_2edb70882bfa606cc473ca07', 'C23_F_2c676a9fb148d94e0fb4ac0f', 'C23_F_05313c35c0d060708dd31591', 'C23_F_7db911b3a7096f6542cc32de', 'C23_F_13933d0b869406927c72d94c', 'C23_F_d652505de594ef0ddb1c370e', 'C23_F_945856c4006f24183d2e6878', 'C23_F_172f8095316c1805e880f9ed', 'C23_F_08f28567c68ccae19c34cda3', 'C23_F_1b67e1de6e2ae28db051bcf2', 'C23_F_fc86b77c559d6f2d761de528', 'C23_F_57c2b7fc689ef1dbd81e875c', 'C23_F_db3aefea03b793ca3033e0f8', 'C23_F_ee624f579f46840fbb62d28d', 'C23_F_1004343df7761d37ff825bf2', 'C23_F_f488eea1c1e4d9cd45d0c1ab', 'C23_F_3c7e664653b5d11bed53de36', 'C23_F_4a62774a989b4b8d2c6e6172', 'C23_F_72e59e5c5fd759eaa85bb143', 'C23_F_1ca17b8ee35e0c173e572835', 'C23_F_896e6556bdfd98bf250687eb', 'C23_F_d81cf4df676bada1ad8022b5', 'C23_F_4aacedc2863de4b840d8c803']
FACTOR_IDS = ['week/gp/10y/acceptance_final_v3:7418021c32cbe69fea1425b56d8457cf61795bdd080d07325d9bfb9959b64d66', 'week/gp/10y/v8_20261020T030004_36f0c3a1_week_gp_10y:b9c02211f350b6e30234d679429b542feaa703343c9597d15f03ad86e67af1ed', 'week/gp/10y/v8_20261112T150004_ab055fd4_week_gp_10y:f9986ca86e48b1a9cab6930307e745e59d7eb09b08c8dbb6a2a56a9e7923133b', 'week/gp/10y/v8_20261114T090005_0d42123d_week_gp_10y:4087888626ed286ea55ac04cdb0822dd27853c3c9b2584325d1fe0ba87d66cd2', 'week/gp/10y/v8_20261115T060005_9cae9d98_week_gp_10y:7b50da006bb704b470051a45a56dbb9feccc0c3b7b429602b9169cb4b45a30b2', 'week/gp/10y/v8_20261118T120003_185b87ad_week_gp_10y:d613fafcf85e3460de028aa15a545db4c785eadb3e4e8ce3cc0b54893bc238da', 'week/gp/10y/v8_20261119T060005_c2c20141_week_gp_10y:6f3eebef6865debe9d24620705806f522770fb6943db97cb963dcecbe50e9c31', 'week/gp/10y/v8_20261121T210001_f3d7e7c3_week_gp_10y:583fa64b743926e5e849d6b4af2f67754492e56c359780a966785ff8627ec065', 'week/gp/10y/v8_20261122T000005_398421b1_week_gp_10y:96a6a3ec2863585d64405a660a6f761e8ce87e2ec8730a6305d375f05bb75f72', 'week/gp/10y/v8_20261122T120003_babfcd20_week_gp_10y:619af40c22ea94ca308ec27b1582eb45680f5d1b6e5d8ffaf69239dc0412e364', 'week/sr/10y/v8_20261112T150004_ab055fd4_week_sr_10y:d72806994036ef143cadbb46236b0201c74a2bcefa8dcf6279290661b7bc0636', 'week/sr/10y/v8_20261113T030005_2aee0151_week_sr_10y:d211bc2d6d39f080366674fe9998cfbdf74b3927a436b1f2fcbcece5fa7d2d62', 'week/sr/10y/v8_20261113T210004_8fab5001_week_sr_10y:a055b25ba20da672bb3e6a4de50f4e6c3efb6b8d2553924607ea855bac2d32d5', 'week/sr/10y/v8_20261114T030005_d457f0a2_week_sr_10y:d4ccedc843e1133edb04cbd18c2f4fa5f699643071864a33c0cb2d99ff2d0d5a', 'week/sr/10y/v8_20261115T000000_76faf2b9_week_sr_10y:e9d83747f3e3561f4aabf1bd82c3a3fae978252a3e1f456d972aa37eafa255c8', 'week/sr/10y/v8_20261115T090004_ed710660_week_sr_10y:9fe87fe3c2adeb430671d7101f3bfc5881d04612a7713135f4ee1a8f7af0ea62', 'week/sr/10y/v8_20261115T090004_ed710660_week_sr_10y:de017e7f657c864acd5e7f04a2ff11245be77692e0e01a4b5d6976d04022121a', 'week/sr/10y/v8_20261117T000000_693fad87_week_sr_10y:dd9865c7b3c96386d39d967fd9457781bd056f65123e5ee4dddb9d77d92d4255', 'week/sr/10y/v8_20261117T030002_34d94c0b_week_sr_10y:6d88b0f60dbbcf1afa36d18ee8dea1bcf784e14924bf12944f6f49ec2e42a261', 'week/sr/10y/v8_20261117T060004_40537a08_week_sr_10y:cd42daf36d848759a14d0f0e1131271469ba7ae7bb887e7fb7be4c9585fe2cf4', 'week/sr/10y/v8_20261118T090005_d41b57c6_week_sr_10y:520fada937460d3bf489054e9fc0c5518b748a12fbd24e84535f381b2067fef0', 'week/sr/10y/v8_20261120T120005_1a1c918d_week_sr_10y:08fe2a48ac0577209ba531a06575b528243aeb317e211bcd443d3fd213e2c8b8', 'week/sr/10y/v8_20261121T180005_98d6c18f_week_sr_10y:c25bfaf6ff2ddac1c5bbbfb3d0eafc243545a83bcf3a2deb8d41c54d2f80f07a', 'week/sr/10y/v8_20261121T200438_7f822876_week_sr_10y:1d79d70c228551bf5824f0d52000235341f709a9ecd67b970a724416ed680561', 'week/sr/10y/v8_20261121T210001_f3d7e7c3_week_sr_10y:4990da03e92104dd408e9eaa33da9bf1db34eff6e0caf2f36ac4c846873524c7', 'week/sr/10y/v8_20261122T030005_de1e85a3_week_sr_10y:8606933d22d981ea68d904c0fb812e533780fcd7077a399d7766156f72be0cf2', 'week/sr/10y/v8_20261122T090005_9cc395a7_week_sr_10y:7c697590f02cae4f3d9b8868fe4faeb2824a132938c31fcb6779bfb876e72c49', 'week/sr/10y/v8_20261122T120003_babfcd20_week_sr_10y:e3c36e960f2ca543493f8f4ae709fe57eabb1908857431ba0a512f256f47813f']

# Blackbox V2 / Contract 1.0 request validation and result writing.
import argparse
import csv
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import tempfile


REQUEST_FIELDS = (
    "request_id", "predict_date", "feature_date", "target_date",
    "daily_cutoff_key", "weekly_cutoff_key", "monthly_cutoff_key",
)
RESULT_FIELDS = (
    "request_id", "predict_date", "feature_date", "target_date", "predicted_direction",
)
MAX_OUTPUT_BYTES = 50 * 1024 * 1024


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


def _option_path(argv, flag):
    # Recover the designated output even when argparse rejects another argument.
    result = None
    for index, token in enumerate(argv):
        if token == flag and index + 1 < len(argv) and not argv[index + 1].startswith("--"):
            result = Path(argv[index + 1])
        elif token.startswith(flag + "="):
            result = Path(token.split("=", 1)[1])
    return result


# Rolling models and periodic execution rules from the published 2026-11-23 replay.
import numpy as np
import pandas as pd
from scipy.stats import rankdata


POLICY = {"daily": (2, 60), "week": (3, 20), "month": (4, 10)}
MODEL_TIERS = (1, 3, 10, 30)
COHORT_COVERAGE = 0.8
RANK_COVERAGE = 0.6
RIDGE_PARAMETERS = {"alpha": 20., "solver": "cholesky"}
XGB_PARAMETERS = {"n_estimators": 64, "max_depth": 2, "learning_rate": .05,
                  "min_child_weight": 2, "reg_lambda": 8., "subsample": .9,
                  "colsample_bytree": .8, "max_bin": 64, "tree_method": "hist",
                  "objective": "binary:logistic", "eval_metric": "logloss",
                  "random_state": 20261122, "n_jobs": 1, "verbosity": 0}


def fit_ranks(values, target, factor_ids, minimum):
    """Return eligible columns ordered by absolute, pairwise-complete Spearman IC."""
    observed = np.isfinite(values)
    min_observed = max(minimum, int(np.ceil(RANK_COVERAGE * observed.any(axis=1).sum())))
    columns = np.flatnonzero(observed.sum(axis=0) >= min_observed)
    if not len(columns):
        return columns, np.empty(0, dtype=float)
    mask = observed[:, columns]
    ranks = rankdata(values[:, columns], axis=0, nan_policy="omit")
    response = rankdata(np.where(mask, target[:, None], np.nan), axis=0, nan_policy="omit")
    center = (mask.sum(axis=0) + 1) / 2
    x = np.where(mask, ranks - center, 0.)
    y = np.where(mask, response - center, 0.)
    denominator = np.sqrt(np.sum(x ** 2, axis=0) * np.sum(y ** 2, axis=0))
    stable = denominator > 0
    columns = columns[stable]
    ic = np.sum(x[:, stable] * y[:, stable], axis=0) / denominator[stable]
    order = np.lexsort((factor_ids[columns], -np.abs(ic)))
    return columns[order], ic[order]


def transform_ranks(history, current, ic):
    """Map both samples to signed, tie-aware historical percentiles in [-1, 1]."""
    joined = np.vstack((history, current))
    result = np.full(joined.shape, np.nan)
    for index, polarity in enumerate(np.where(ic < 0, -1., 1.)):
        observed_history = np.isfinite(history[:, index])
        reference = np.sort(history[observed_history, index] * polarity)
        observed = np.isfinite(joined[:, index])
        current_values = joined[observed, index] * polarity
        left = np.searchsorted(reference, current_values, side="left")
        right = np.searchsorted(reference, current_values, side="right")
        result[observed, index] = (left + right) / len(reference) - 1
    return result[:len(history)], result[len(history):]


def cohort_score(method, fitted, current, labels, ic, minimum):
    required = int(np.ceil(COHORT_COVERAGE * current.shape[1]))
    usable = np.isfinite(current).sum(axis=1) >= required
    result = np.full(len(current), np.nan)
    if not usable.any():
        return result

    values = np.ascontiguousarray(current[usable])
    if method == "equal":
        result[usable] = np.nanmean(values, axis=1)
    elif method == "fusion":
        weights = np.abs(ic)
        # Row-wise reductions use the same summation order for one row or a batch.
        weight_sum = np.sum(np.isfinite(values) * weights, axis=1)
        result[usable] = np.divide(
            np.sum(np.nan_to_num(values) * weights, axis=1), weight_sum,
            out=np.nanmean(values, axis=1), where=weight_sum > 0,
        )
    else:
        fit = np.isfinite(fitted).sum(axis=1) >= required
        labels = labels[fit]
        support = np.bincount((labels > 0).astype(int), minlength=2)
        if len(labels) < minimum or support.min() < 2:
            return result
        fitted = fitted[fit]
        if method == "ridge":
            from sklearn.linear_model import Ridge

            ridge = Ridge(**RIDGE_PARAMETERS).fit(np.nan_to_num(fitted), labels)
            result[usable] = np.sum(np.nan_to_num(values) * ridge.coef_, axis=1) + ridge.intercept_
        elif method == "xgb":
            from xgboost import XGBClassifier

            xgb = XGBClassifier(**XGB_PARAMETERS).fit(fitted, (labels > 0).astype(int))
            result[usable] = xgb.predict_proba(values)[:, 1] - 0.5
        else:
            raise ValueError(f"Unknown model: {method}")
    return result


def direction_for(score):
    if not np.isfinite(score):
        return None
    return 0 if abs(score) <= 1e-12 else int(np.sign(score))


def window_scores(data, block, method, tier, frequency, factor_ids, refit_index):
    dates, matrix = data["dates"], data["matrix"]
    years, minimum = POLICY[frequency]
    asof = dates[refit_index]
    lower = np.datetime64((pd.Timestamp(asof) - pd.DateOffset(years=years)).date())
    eligible = (
        (dates >= lower) & (dates < asof)
        & (data["target_dates"] < asof) & (data["label_available_at"] < asof)
        & np.isfinite(data["target"]) & (data["actual"] != 0)
    )
    if "release_rows" in data:
        eligible &= data["release_rows"] <= data["cutoff_dates"][refit_index]
    training = np.flatnonzero(eligible)
    labels = data["actual"][training]
    majority = float(labels.mean()) if len(labels) else np.nan
    if method == "majority":
        return np.full(len(block), majority), majority

    columns, ic = fit_ranks(matrix[training], data["target"][training], factor_ids, minimum)
    requested = len(columns) if tier == "all" else int(tier.removeprefix("top"))
    used = requested if requested <= len(columns) else 0
    scores = np.full(len(block), np.nan)
    if frequency == "daily" and not used:
        return scores, majority

    smaller_cohorts = (
        [size for size in MODEL_TIERS if size < len(factor_ids) and size <= len(columns)]
        + [len(columns)]
    )
    sizes = [used] if used else []
    if frequency != "daily":
        sizes.extend(sorted({size for size in smaller_cohorts if 0 < size < requested}, reverse=True))
    if not sizes:
        return scores, majority

    columns, ic = columns[:sizes[0]], ic[:sizes[0]]
    history, current = transform_ranks(matrix[np.ix_(training, columns)], matrix[np.ix_(block, columns)], ic)
    for size in sizes:
        remaining = (
            np.ones(len(scores), dtype=bool) if frequency == "daily"
            else ~np.isfinite(scores) | (np.abs(scores) <= 1e-12)
        )
        if not remaining.any():
            break
        candidates = cohort_score(method, history[:, :size], current[remaining, :size], labels, ic[:size], minimum)
        if frequency == "daily" or size == used:
            scores[remaining] = candidates
        else:
            scores[remaining] = np.where(
                np.isfinite(candidates) & (np.abs(candidates) > 1e-12), candidates, scores[remaining]
            )
    return scores, majority


def model_rows(data, indexes, method, tier, frequency, factor_ids):
    """Return internal score and bond-side direction for each requested row of a clipped input."""
    required = set(indexes)
    if method == "long":
        return {index: (1., 1) for index in required}

    dates = data["dates"]
    months = dates.astype("datetime64[M]")
    if frequency == "daily":
        rows = np.asarray(sorted(required), dtype=np.intp)
    else:
        # Replay prior decisions on the canonical signal grid, independent of request order.
        rows = np.flatnonzero(data["evaluation"][:max(required) + 1])
    results = {}
    previous = None
    for month in np.unique(months[rows]):
        block = rows[months[rows] == month]
        refit_index = np.searchsorted(months, month)
        scores, majority = window_scores(data, block, method, tier, frequency, factor_ids, refit_index)
        for index, score in zip(block, scores):
            direction = direction_for(score)
            score = float(score) if np.isfinite(score) else None
            if frequency != "daily":
                if not direction:
                    direction, score = previous or direction_for(majority) or 1, None
                previous = direction
            if index in required:
                results[index] = score, direction
    return results


# Adapter for DataBridge daily factor snapshots and the vendor calendar.
import numpy as np
import pandas as pd


def table_header(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        fields = next(csv.reader(stream, strict=True), [])
    if not fields or "" in fields or len(fields) != len(set(fields)):
        raise ValueError(f"invalid or duplicate header in {path.name}")
    return fields


def select_columns(data_dir):
    path = data_dir / "factor_catalog.csv"
    fields = ["indicators_code", "frequency", "factor_version"]
    if table_header(path) != fields:
        raise ValueError("invalid factor catalog header")
    catalog = pd.read_csv(path, dtype=str, keep_default_na=False)
    if (catalog.empty or (catalog == "").any().any() or catalog.indicators_code.duplicated().any()
            or not catalog.frequency.isin(["daily", "weekly", "monthly"]).all()):
        raise ValueError("invalid factor catalog rows")
    available = catalog.loc[(catalog.frequency == "daily") & (catalog.factor_version == BRIDGE_VERSION),
                            "indicators_code"]
    required = list(CLOCK_COLUMNS[:1] if METHOD == "long" else CLOCK_COLUMNS)
    if METHOD not in ("long", "majority"):
        required.extend(FACTOR_COLUMNS)
    missing = set(required).difference(available)
    if missing:
        raise ValueError(f"missing consumed factor/catalog fields: {sorted(missing)[:5]}")
    return required


def read_calendar(data_dir):
    path = data_dir / "api_wind_date.csv"
    if table_header(path) != ["rdate", "week_id"]:
        raise ValueError("invalid platform calendar header")
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    if (frame.empty or frame.rdate.duplicated().any()
            or not all(map(_date_ok, frame.rdate)) or not all(map(_key_ok, frame.week_id))):
        raise ValueError("invalid platform calendar rows")
    return dict(zip(frame.rdate, frame.week_id))


def read_input(rows, data_dir):
    required = select_columns(data_dir)
    path = data_dir / "daily_output.csv"
    header = table_header(path)
    if header[0] != "date" or not set(required).issubset(header):
        raise ValueError("missing consumed daily input columns or invalid date header")
    keys = pd.read_csv(path, usecols=["date"], dtype=str, keep_default_na=False)["date"].tolist()
    if (not keys or not all(map(_date_ok, keys))
            or any(previous >= current for previous, current in zip(keys, keys[1:]))):
        raise ValueError("daily keys must be unique, valid and increasing")
    positions = {date: index for index, date in enumerate(keys)}
    calendar = read_calendar(data_dir) if FREQUENCY != "daily" else None
    cutoffs = []
    for request in rows:
        cutoff = request["daily_cutoff_key"]
        if cutoff not in positions or cutoff > request["feature_date"]:
            raise ValueError(f"missing or premature daily cutoff: {request['request_id']}")
        if calendar is not None and calendar.get(cutoff) != request["weekly_cutoff_key"]:
            raise ValueError(f"daily cutoff does not map to weekly cutoff: {request['request_id']}")
        cutoffs.append(positions[cutoff])

    values = pd.read_csv(path, usecols=required, nrows=max(cutoffs) + 1, dtype=float,
                         keep_default_na=False, na_values=[""], float_precision="round_trip")
    if len(values) != max(cutoffs) + 1 or np.isinf(values.to_numpy()).any():
        raise ValueError("invalid business values in daily input")
    return values, np.asarray(keys[:len(values)], dtype="datetime64[D]"), cutoffs


def dates_from_codes(codes):
    if ((codes < 10101) | (codes > 99991231) | (codes != np.floor(codes))).any():
        raise ValueError("invalid numeric date code")
    strings = [f"{int(code):08d}" for code in codes]
    return np.asarray([dt.date(int(item[:4]), int(item[4:6]), int(item[6:])).isoformat()
                       for item in strings], dtype="datetime64[D]")


def prefix_data(frame, physical_dates):
    signal_rows = np.flatnonzero(frame[CLOCK_COLUMNS[0]].notna().to_numpy())
    dates = dates_from_codes(frame[CLOCK_COLUMNS[0]].to_numpy()[signal_rows])
    if (np.any(dates < physical_dates[signal_rows]) or np.any(dates[1:] <= dates[:-1])):
        raise ValueError("invalid group signal clock")

    matrix = np.empty((len(dates), 0))
    if METHOD not in ("long", "majority"):
        factor_cells = frame.loc[:, list(FACTOR_COLUMNS)].to_numpy()
        if np.isfinite(factor_cells).any(axis=1).sum() != np.isfinite(factor_cells[signal_rows]).any(axis=1).sum():
            raise ValueError("factor value exists without a signal")
        matrix = factor_cells[signal_rows]

    targets = np.full(len(dates), np.nan)
    target_dates = np.full(len(dates), np.datetime64("NaT", "D"))
    label_available_at = target_dates.copy()
    release_rows = target_dates.copy()
    if METHOD != "long":
        labels = frame.loc[:, list(CLOCK_COLUMNS[1:])].to_numpy()
        populated = np.isfinite(labels)
        complete = populated.all(axis=1)
        if np.any(populated.any(axis=1) != complete):
            raise ValueError("incomplete released label")
        released = labels[complete]
        source_dates, realized, available = [dates_from_codes(released[:, index]) for index in range(3)]
        indexes = np.searchsorted(dates, source_dates)
        if (np.unique(indexes).size != len(indexes) or np.any(indexes == len(dates))
                or np.any(dates[indexes] != source_dates) or np.any(source_dates >= realized)
                or np.any(realized > available) or np.any(available > physical_dates[complete])):
            raise ValueError("invalid label chronology or unknown label origin")
        targets[indexes], target_dates[indexes], label_available_at[indexes] = released[:, 3], realized, available
        release_rows[indexes] = physical_dates[complete]

    return signal_rows, {"dates": dates, "matrix": matrix, "target": targets,
                         "target_dates": target_dates, "label_available_at": label_available_at,
                         "release_rows": release_rows, "cutoff_dates": physical_dates[signal_rows],
                         "actual": np.sign(targets), "evaluation": dates >= np.datetime64(FIRST_SIGNAL)}


def predictions_for(rows, values, physical_dates, cutoffs):
    signal_rows, data = prefix_data(values, physical_dates)
    lookup = {row: index for index, row in enumerate(signal_rows)}
    indexes = []
    for row, cutoff in zip(rows, cutoffs):
        index = lookup.get(cutoff)
        if (index is None or not data["evaluation"][index]
                or str(data["dates"][index]) != row["feature_date"]):
            raise ValueError(f"no eligible signal at supplied feature date and cutoff: {row['request_id']}")
        indexes.append(index)
    model = model_rows(data, indexes, METHOD, TIER, FREQUENCY, np.asarray(FACTOR_IDS))
    result = []
    for row, index in zip(rows, indexes):
        score, action = model[index]
        if action not in (-1, 0, 1) or (score is not None and not np.isfinite(score)):
            raise ValueError(f"no valid direction for request: {row['request_id']}")
        direction = -int(action)
        result.append(({**{field: row[field] for field in RESULT_FIELDS[:-1]},
                        "predicted_direction": direction}, score))
    return result


def run():
    argv = sys.argv[1:]
    output = _option_path(argv, "--output")
    data_dir = _option_path(argv, "--data-dir")
    request_paths = [_option_path(argv, flag) for flag in ("--request", "--requests")]
    if output is not None:
        resolved = output.resolve()
        if ((data_dir is not None and resolved.is_relative_to(data_dir.resolve()))
                or any(path is not None and resolved == path.resolve() for path in request_paths)):
            print("error: output path overlaps a read-only input", file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("predict", "backtest"):
        command = modes.add_parser(mode, add_help=False, allow_abbrev=False)
        command.add_argument("--request" if mode == "predict" else "--requests", required=True, type=Path)
        command.add_argument("--data-dir", required=True, type=Path)
        command.add_argument("--output", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        request_path = args.request if args.mode == "predict" else args.requests
        rows = _load_requests(request_path, args.mode)
        values, dates, cutoffs = read_input(rows, args.data_dir)
        predictions = predictions_for(rows, values, dates, cutoffs)
        if args.mode == "backtest":
            samples = sorted({0, len(rows) // 2, len(rows) - 1})
            for index in samples:
                end = cutoffs[index] + 1
                independent, = predictions_for(
                    [rows[index]], values.iloc[:end].copy(), dates[:end].copy(), [cutoffs[index]]
                )
                if independent != predictions[index]:
                    raise ValueError(f"independent cutoff check failed: {rows[index]['request_id']}")
            print("self-check: " + json.dumps([rows[index]["request_id"] for index in samples]), file=sys.stderr)
        _write_atomic(args.output, args.mode, [row for row, _ in predictions])
        return 0
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        if output is not None:
            try:
                output.unlink(missing_ok=True)
            except OSError as cleanup_error:
                print(f"error removing output: {cleanup_error}", file=sys.stderr)
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
