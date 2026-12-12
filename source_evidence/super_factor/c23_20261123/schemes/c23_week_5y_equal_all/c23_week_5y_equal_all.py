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
CLOCK_COLUMNS = ['C23_WEEK_5Y_SIGNAL', 'C23_WEEK_5Y_LABEL_SIGNAL', 'C23_WEEK_5Y_LABEL_TARGET', 'C23_WEEK_5Y_LABEL_AVAILABLE', 'C23_WEEK_5Y_LABEL_VALUE']
FACTOR_COLUMNS = ['C23_F_b7cfd8c95f9c423cc5c576cb', 'C23_F_1783f682e64dea41dc0e9a13', 'C23_F_fdbb1246973972c43467d340', 'C23_F_44807edc14af7d34d6faa1b7', 'C23_F_5993c04f5ab080733f57903d', 'C23_F_2efe1868c5620c4c133e5f15', 'C23_F_44015e59e57c21fdf45d128c', 'C23_F_de01dd2e6ea2df9aeadfcb16', 'C23_F_d6fb834209b2ed44df641039', 'C23_F_b26c917588161f96f539c482', 'C23_F_6c51ff012d53f1981cd19e7d', 'C23_F_ca5144aafd8315a2ad27c172', 'C23_F_c6fd97396b393131ef7248d7', 'C23_F_20d2279c5987f7a63e2ca72f', 'C23_F_e762efe2728e22a8d1e29ad0', 'C23_F_c274538cdedc19a3d734a343', 'C23_F_6b1c491b4881bf74e5754c6d', 'C23_F_b3a2437f1640e46757430b7a', 'C23_F_2d4ccf74171987f7449fb282', 'C23_F_e6ffcd0eceb6452304a46177', 'C23_F_65feb06b2e5f0a1586f706e9', 'C23_F_284b473175c473c4404bd7ed', 'C23_F_1eb215e69a685f617bec90e9', 'C23_F_6f8d458de32519d5163ca4d0', 'C23_F_10f8d20fa671064a62c9d313', 'C23_F_9324ce029bee4e4459fe382c', 'C23_F_dc42a8bcabf7909f74f457bc', 'C23_F_f1f98644631ac59cb0641fb7', 'C23_F_2198347166b2f2818f1e5db7', 'C23_F_a32e4d1d2d2e65ec3ba7feb7', 'C23_F_8787bdec798c687384269927', 'C23_F_9facdbc17123d37dddafaf98', 'C23_F_a4096b883d98cc54f35e7993', 'C23_F_b92af5c05f6f4c88577e208d', 'C23_F_2f74733021e38fd0cb04d939', 'C23_F_36651fbd37ec7c66e21d188c', 'C23_F_092c5e7fb87426ffed7021c4', 'C23_F_99e74ebde4d341d10ffc67b4', 'C23_F_17ed5fbefeb33ea163c41f5e']
FACTOR_IDS = ['week/gp/5y/v8_20261019T060005_e57895d8_week_gp_5y:508d0d0ece6c6e8b3a4600c6e519d3a65430fa6a6cceed6d4cc29409bc262e60', 'week/gp/5y/v8_20261112T060004_c7f1552d_week_gp_5y:00ce128344dd7b6ae962fe640985a18c94f91bce210351fe387fbe97a507230b', 'week/gp/5y/v8_20261116T120005_21415076_week_gp_5y:7aa4d628f7edfbe16e4c148746a9f919583921979914adb1ed287272b73fb055', 'week/gp/5y/v8_20261116T150004_ca56aaa6_week_gp_5y:1839695addd06c75d44d2306eac811e593c50d020596c4967f7b0650df13a500', 'week/gp/5y/v8_20261116T150004_ca56aaa6_week_gp_5y:8a65950fcde686bc35761f8e86fa31030234816d4f00e1b237eeb0380f1d1faa', 'week/gp/5y/v8_20261120T180004_5fb52f36_week_gp_5y:0e55ce4eb00d9f961a5eaf645cd821987f10b49c1eb5bbfd9150b751f801e305', 'week/gp/5y/v8_20261121T200438_7f822876_week_gp_5y:7303cc14c3d2a79de32e0935895697dd640dc84160ee38f313f38107a8d232c2', 'week/gp/5y/v8_20261121T200438_7f822876_week_gp_5y:b1573f49a8afcf4265cb1f50988d618329dece473e789749c487a5f1b11973fd', 'week/gp/5y/v8_20261121T210001_f3d7e7c3_week_gp_5y:a7257fd39e5698b5200718edb8dc391edb07f47073eae27f241c595be572a08a', 'week/gp/5y/v8_20261122T060005_e781a684_week_gp_5y:88b5741d3c698bfb3974a0dc34a34894199f9274cda42e313ca712d43fa0d65e', 'week/gp/5y/v8_20261122T060005_e781a684_week_gp_5y:9c1e1310c4637e69aeb6f459ab92d14fa45973122c37117f71206d0c669a4f6c', 'week/gp/5y/v8_20261122T090005_9cc395a7_week_gp_5y:fcaa3513fc9c25b09d53ea6797c4abd2207018a4b9b5a464ad049011f1b78805', 'week/sr/5y/v8_20261018T001219_acfe4a2f_week_sr_5y:4267ff33a2885742e367bd5e7caa7068787017b2504fc4b19daf612f2caf6c66', 'week/sr/5y/v8_20261018T150005_045de777_week_sr_5y:a72c59e8f0ac071871cc7d3731b1b7902818f87df1f408ed90bbdf6b4a8eee0c', 'week/sr/5y/v8_20261020T210005_4fbde9ce_week_sr_5y:5955675984600782b844cbfb4830a346688bb908ffe5e7c3db47d24a440db29e', 'week/sr/5y/v8_20261111T172042_ab22f7cc_week_sr_5y:607f80cea9d36649ea8a91b72ed8952d740804110a76956bac48356a5c5f704c', 'week/sr/5y/v8_20261111T172042_ab22f7cc_week_sr_5y:aa5eaf3a4adedab20879cf1f8f5074a7f8f3ee7865ae05c3e194d66520cde53d', 'week/sr/5y/v8_20261111T210005_6f3c7319_week_sr_5y:50b5743290c73f55fc6d10bf3526f3071c667ee5b6e36ed67bff86fb36ade07e', 'week/sr/5y/v8_20261112T090000_974cb7f3_week_sr_5y:9cfd9cdc78a1fc24ec3df5bf18cfadf9eb078bdd4fea9b433e27f83e1b6b1f9a', 'week/sr/5y/v8_20261112T090000_974cb7f3_week_sr_5y:fa9ba009709350643e6e6ff8d88c58e3186fa53ba622c260ecd67162ed2e9ff8', 'week/sr/5y/v8_20261112T150004_ab055fd4_week_sr_5y:29d7c37654f55a0ef08993faac5332f8413a4934d7ffe2971476a334b9de7215', 'week/sr/5y/v8_20261112T150004_ab055fd4_week_sr_5y:ed3029520e833c7342e88d080f69fd177c155604e17f7ef1522f614cd9e92d95', 'week/sr/5y/v8_20261112T180004_e782e7c6_week_sr_5y:5025046651a65532f7c74d0699e61f766297c114bc8415f7f83a482bcb27c44f', 'week/sr/5y/v8_20261113T030005_2aee0151_week_sr_5y:ec2057cd991b0be8ebc314dd7fdba1c0ceb6f9d150b6b530f5306904e8574bdb', 'week/sr/5y/v8_20261113T060006_84d367f7_week_sr_5y:0263ed974fcb7e6af331de9837e0d9f97921142c2988f5016dba81cb47ae75f0', 'week/sr/5y/v8_20261113T060006_84d367f7_week_sr_5y:b4d0ae6456bf0268c47e002362cf9897199abd626a3a11e8e40c46308ed443cc', 'week/sr/5y/v8_20261113T120005_ee65e797_week_sr_5y:9aa5109f0275fddd06e8268926c837cf5793c235a3bb602055f75ff71133c2af', 'week/sr/5y/v8_20261113T210004_8fab5001_week_sr_5y:902cb5deea78413b0b1a07807ae2978b0ce2cd765516db2e928af2658a43135e', 'week/sr/5y/v8_20261113T210004_8fab5001_week_sr_5y:bf509508fe178cd53c8311e16a86c7f88c3f0781a6a41727bac5a32c166b3b32', 'week/sr/5y/v8_20261115T030004_0a657e5f_week_sr_5y:88e4154b292f8e998d428c15d6e3d71f63f17e040c29cba83f400a4f251c960c', 'week/sr/5y/v8_20261116T180005_ace65759_week_sr_5y:43ed907aa0c99a9f343c2512262f5fbd45aefdf710fa91dfae9b6e7346dc2fe4', 'week/sr/5y/v8_20261121T150005_f645f58a_week_sr_5y:04fb252473bd30cd8c5090352f6b73c9485c0320a2b15e1bfc4a2287f8d524b7', 'week/sr/5y/v8_20261121T200438_7f822876_week_sr_5y:bca7291be6ea31c811d274ba717bc564465a1e3f8db342152f7d5c927769c295', 'week/sr/5y/v8_20261121T200438_7f822876_week_sr_5y:efb1b770b1e4be2d62e47922a1c0211f129b7aa6d54fffca6ceff29e1a6a5721', 'week/sr/5y/v8_20261122T000005_398421b1_week_sr_5y:1691d24986b8e2e52898ec9e04e5d12569773a84967c4f99bcef364e671ecbca', 'week/sr/5y/v8_20261122T000005_398421b1_week_sr_5y:33662f68f93c55d29f9ff52a9f5446033cf28b23e868538dcc7f17bca535d8fd', 'week/sr/5y/v8_20261122T030005_de1e85a3_week_sr_5y:a3470310b342bf4f054f431b5d7bf600d68e452fc6747a0e4f4896f97247a61b', 'week/sr/5y/v8_20261122T060005_e781a684_week_sr_5y:177e775fbade3af826922689937ba9104d6c9f31a247211222788df853f03a56', 'week/sr/5y/v8_20261122T120003_babfcd20_week_sr_5y:838c733b0cbc444cd0de283296e182e09a2bf6e4abe0ddc06b121ed6d31c155d']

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
