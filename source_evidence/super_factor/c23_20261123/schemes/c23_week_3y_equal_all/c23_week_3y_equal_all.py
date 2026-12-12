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
CLOCK_COLUMNS = ['C23_WEEK_3Y_SIGNAL', 'C23_WEEK_3Y_LABEL_SIGNAL', 'C23_WEEK_3Y_LABEL_TARGET', 'C23_WEEK_3Y_LABEL_AVAILABLE', 'C23_WEEK_3Y_LABEL_VALUE']
FACTOR_COLUMNS = ['C23_F_96f83d95236234bc685a93fb', 'C23_F_45436f7c5f6dbaddeb2bb3ea', 'C23_F_7318a7cd7dabee714031488d', 'C23_F_dd78bce3ff504abbdd5f3574', 'C23_F_e06799c1fac057cc5ea7ae31', 'C23_F_819b999ac514ddf8aeba929f', 'C23_F_cf551a11051c89769b0a1fe9', 'C23_F_c0e3f88bf805846ac5880a6f', 'C23_F_a7292fbb4fa71bde33c3c05b', 'C23_F_d83310f6c3dd1e78daac1c44', 'C23_F_5d7149a5d9db5aaaa32ce1f0', 'C23_F_6a0a2f9fe60b48ab4d553231', 'C23_F_bbe7ac81c0abb93bdc0b2d49', 'C23_F_c8b5e7ace24f425d9c41ff16', 'C23_F_22a0a991022347a13e3e3f83', 'C23_F_4695f687af42a6ef256ded6f', 'C23_F_f4e8d040c415987d9dea3dd4', 'C23_F_0eb1d6cb8c2323dc23267142', 'C23_F_0ea44ea3d92179b2a32c8c78', 'C23_F_b694e2b2a8e8979236b9bc0e', 'C23_F_42ce07688d085e87d10a48e3', 'C23_F_44ab5d9f69757f649f69919a', 'C23_F_4942a80c68147f2dd0f6cac9']
FACTOR_IDS = ['week/gp/3y/v8_20261018T001219_acfe4a2f_week_gp_3y:783190b9a3db2fe57a494c4625a52495b8b613937fb9235eb42f605b10eab707', 'week/gp/3y/v8_20261018T090005_4dd52608_week_gp_3y:6ee820e6d7582997dbb0cee6dff3ccc910a3f2863f0b0039c6abc54578ab04a8', 'week/gp/3y/v8_20261020T090005_6d8d0e5d_week_gp_3y:606c94a470dd11d9f5ecfd22f3536da134cb037f3aaf9052bc5daa9a6c4f78d8', 'week/gp/3y/v8_20261021T030006_c285ccf4_week_gp_3y:a3e6c5109cb263335bc22f79f11b2eacf9cccf2012f83ecc6544e29279c603f0', 'week/gp/3y/v8_20261023T210005_61f98956_week_gp_3y:488a84bb035bffb42657c2c2e13a9a4ab4e4acdf8b843394f442882242a30025', 'week/gp/3y/v8_20261024T000000_a3b50cc4_week_gp_3y:a08bc4c519dadf4ba38f35145c8478468472546175ded37fcd1351e938203ff4', 'week/gp/3y/v8_20261026T090005_0ca72163_week_gp_3y:1f7316d9adec271f2f4a0663afafa5c969015256b77603b7b7f4b15eedefde5f', 'week/gp/3y/v8_20261028T150004_7b6bcf22_week_gp_3y:d998533cd0292ec83558b3060ebca7dd1174c0cf9836787d31c7cb2b84e10717', 'week/gp/3y/v8_20261028T210005_57149ac1_week_gp_3y:3ac1c59d6f720e017e405b0d3f0ebc2ff4d0b421be7ab013a3fa9f3423ceb85f', 'week/gp/3y/v8_20261029T090004_aca1ad0e_week_gp_3y:cf1c0308d518061c31f76a5d9fecc3a1020e750480d96008bc39a3f39bce71b8', 'week/gp/3y/v8_20261111T180004_c3c03adb_week_gp_3y:bcbc420b3629eca5248898ff5fc7942cd05d56146a6c794d1e2d626b979858dd', 'week/gp/3y/v8_20261117T030002_34d94c0b_week_gp_3y:bfc1e42824b4a8674e7c89fd19729b73fc7c1b12141e7f34751bf13e1aaa8957', 'week/gp/3y/v8_20261119T030005_cf6d9c34_week_gp_3y:0471e16481a6c08c4e5fc62cac845f05c446e802a42642e2fa28758057f31fd4', 'week/gp/3y/v8_20261121T030005_fff45fbc_week_gp_3y:d39de3dda2584e92e5776bb49a8195a1808f8d9947f4a8457f957d26fba2adc4', 'week/gp/3y/v8_20261122T120003_babfcd20_week_gp_3y:ca2a0fed6acb03564cfc8b09c830d21b4b982efc75b569bbd3b9fb0272482703', 'week/sr/3y/v8_20261024T000000_a3b50cc4_week_sr_3y:3bac347924bbec594c082af8b16bfea30913b0dd454da8162c628e9c237d0661', 'week/sr/3y/v8_20261111T172042_ab22f7cc_week_sr_3y:24d4c48d91b78e83bb84bfce31671094fba5f46f59cdc9d44cccc4015667ad95', 'week/sr/3y/v8_20261112T090000_974cb7f3_week_sr_3y:ba9dc359cdc64235ba0c0d9a9e371b7c7f5d23b9e633ad9f0fd5c237654a0645', 'week/sr/3y/v8_20261112T150004_ab055fd4_week_sr_3y:fb4176fc55293fd7f42e00734ac323b9d5efe4bf8ce5bc399ebd5f8f9e07eef6', 'week/sr/3y/v8_20261113T060006_84d367f7_week_sr_3y:4b1e9ba7402028ad74f393eee766b6b38f6c6f5b1e56538dfb008a6de42c1576', 'week/sr/3y/v8_20261113T060006_84d367f7_week_sr_3y:e4d4a0bdc5fb18efc7c4d00d9990be4cc2fb0e500937c486149f5c34be3ce9e0', 'week/sr/3y/v8_20261113T150005_7ff2e83c_week_sr_3y:4759675ca5a7a48d490df750946cdd07cdbc3ec981f3142930518e25e30c75a0', 'week/sr/3y/v8_20261121T210001_f3d7e7c3_week_sr_3y:579f402a601837b6b1af9bb511041a662dcc6d1adfa16d4da03458e3eff47f1d']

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
