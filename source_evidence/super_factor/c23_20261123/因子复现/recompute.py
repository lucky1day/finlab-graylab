"""从归档行情重算页面中的全部精选因子、历史标签和单因子补位。"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "bond-strategy"))
from runner.bond_data import load_dataset, target_realization_dates
from runner.formula_runtime import decision_score, signal
from runner.weekly_data import load_weekly_dataset

START = "2016-01-01"
DICTIONARY_FILES = ("indicator_dictionary.csv", "indicator_dictionary_supplement.csv")
QUOTE_FIELDS = ("TB1YWI0C", "TB3YWI0C", "TB5YWI0C", "TB7YWI0C", "TB0YWI0C")
SUPPLEMENT_FIELDS = ("group", "factor_id", "signal_date", "target_date", "action", "source", "prior_signal_date")


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def check_file(path: Path, expected: str):
    if digest(path) != expected:
        raise ValueError(f"SHA-256 不一致：{path}")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def historical_digest(data):
    """Stable checksum of named arrays, normalizing signed zero and missing values."""
    fingerprint = hashlib.sha256()
    for name in sorted(data):
        values = data[name]
        if values.dtype.kind == "f":
            values = values.astype("<f8", copy=True)
            values[values == 0] = 0
            values[np.isnan(values)] = np.nan
        else:
            values = values.astype(values.dtype.newbyteorder("<"), copy=False)
        fingerprint.update(json.dumps([name, values.shape, values.dtype.str]).encode("ascii"))
        fingerprint.update(values.tobytes())
    return fingerprint.hexdigest()


def market_key(value, filename):
    if filename in {"daily_output.csv", "api_wind_date.csv"}:
        return date.fromisoformat(value.replace("/", "-").replace("T", " ").split(" ")[0]).isoformat()
    if len(value) != 6 or not value.isdigit():
        raise ValueError(f"非法期间键：{filename} {value}")
    return value


def market_rows(reader, width, filename):
    previous = ""
    for row in reader:
        if len(row) != width:
            raise ValueError(f"行情列数不符：{filename}")
        key = market_key(row[0], filename)
        if key <= previous:
            raise ValueError(f"行情时间键未严格递增：{filename} {key}")
        previous = key
        yield key, row


def same_value(before, after, numeric):
    if before == after:
        return True
    return bool(numeric and before and after and Decimal(before) == Decimal(after))


def require_market_prefix(previous, newer, filename):
    """Verify full existing rows without imposing CSV quoting or numeric formatting."""
    with (previous / filename).open(encoding="utf-8-sig", newline="") as old_handle, (
            newer / filename).open(encoding="utf-8-sig", newline="") as new_handle:
        old_reader, new_reader = csv.reader(old_handle), csv.reader(new_handle)
        old_fields, new_fields = next(old_reader), next(new_reader)
        if (not old_fields or not new_fields or old_fields[0] != new_fields[0]
                or len(set(new_fields)) != len(new_fields)):
            raise ValueError(f"更新行情表头不兼容：{filename}")
        if filename == "api_wind_date.csv" and new_fields != ["rdate", "week_id"]:
            raise ValueError("供应商日历需有且仅有 rdate 与 week_id")
        columns = [new_fields.index(field) for field in old_fields]
        if columns != sorted(columns):
            raise ValueError(f"更新行情改变已有列顺序：{filename}")
        before = market_rows(old_reader, len(old_fields), filename)
        after = market_rows(new_reader, len(new_fields), filename)
        for old_key, old_row in before:
            new_key, new_row = next(after, (None, None))
            if old_key != new_key:
                raise ValueError(f"更新行情改变已有日期或期间：{filename} {old_key} {new_key}")
            for i, j in enumerate(columns[1:], start=1):
                if not same_value(old_row[i], new_row[j], filename != "api_wind_date.csv"):
                    raise ValueError(f"更新行情改变已有数值：{filename} {old_key} {old_fields[i]}")
        for _, _ in after:
            pass


def stage_market(stage, archive, update, previous, as_of, manifest):
    source = update if update is not None else archive
    for filename in manifest["raw_market_sha256"]:
        if update is not None:
            require_market_prefix(archive, update, filename)
            if previous is not None and previous != archive:
                require_market_prefix(previous, update, filename)
        if update is not None and filename in {"daily_output.csv", "api_wind_date.csv"}:
            with (source / filename).open(encoding="utf-8-sig", newline="") as old_handle, (
                    stage / filename).open("w", encoding="utf-8", newline="") as new_handle:
                reader, writer = csv.reader(old_handle), csv.writer(new_handle)
                fields = next(reader)
                writer.writerow(fields)
                for key, row in market_rows(reader, len(fields), filename):
                    writer.writerow([key, *row[1:]])
        else:
            shutil.copyfile(source / filename, stage / filename)
    for filename in DICTIONARY_FILES:
        shutil.copyfile(ROOT / filename, stage / filename)
    calendar = ROOT / "weekly_calendar.csv"
    if update is None:
        shutil.copyfile(calendar, stage / calendar.name)
        return

    old = pd.read_csv(calendar, dtype={"week_id": str}, parse_dates=["rdate"]).set_index("rdate")
    vendor = pd.read_csv(stage / "api_wind_date.csv", dtype={"week_id": str}, parse_dates=["rdate"]).set_index("rdate")
    if not vendor.week_id.str.fullmatch(r"[0-9]{6}").all():
        raise ValueError("更新日历包含非法供应商周键")
    shared = old.index.intersection(vendor.index)
    np.testing.assert_array_equal(old.loc[shared, "week_id"], vendor.loc[shared, "week_id"])
    quotes = pd.read_csv(stage / "daily_output.csv", usecols=["date", *QUOTE_FIELDS], parse_dates=["date"]).set_index("date")
    latest = quotes.index.max()
    if latest > as_of:
        raise ValueError("更新行情包含晚于 --as-of 的日行")
    missing = quotes.index.difference(vendor.index)
    if len(missing):
        raise ValueError(f"更新供应商日历缺少日行情日期：{missing[0].date()}")
    future = vendor.loc[vendor.index > pd.Timestamp(manifest["archive_cutoff"])].copy()
    finite = np.isfinite(quotes[list(QUOTE_FIELDS)].to_numpy(dtype=float))
    future["is_trading_day"] = future.index.isin(quotes.index[finite.any(axis=1)]).astype(int)
    updated = pd.concat((old.loc[old.index <= pd.Timestamp(manifest["archive_cutoff"])], future))
    updated.to_csv(stage / calendar.name, date_format="%Y-%m-%d")


def read_source(item):
    path = ROOT / item["source_path"]
    check_file(path, item["python_sha256"])
    source, = [ast.literal_eval(node.value) for node in ast.parse(path.read_bytes()).body
               if isinstance(node, ast.Assign)
               and any(isinstance(target, ast.Name) and target.id == "SOURCE" for target in node.targets)]
    if source["candidate_id"] != item["factor_id"].rsplit(":", 1)[-1]:
        raise ValueError(f"因子源码与目录中的 ID 不一致：{item['factor_id']}")
    return source


def load_inputs(profile, stage):
    project = {**profile, "data": {**profile["data"], "data_dir": str(stage)}}
    config_path = stage / "project.json"
    if project.get("target_frequency") in {"weekly", "monthly"}:
        return load_weekly_dataset(config_path, stage / "weekly_calendar.csv", project_config=project)
    return load_dataset(SimpleNamespace(config_path=config_path, **project), for_mining=True)


def labels(dataset, tenor, frequency, dates, cutoff):
    target = dataset.targets[tenor]
    if frequency == "daily":
        closes = pd.Series(dataset.features.index, index=target.index)
        target_dates = target_realization_dates(dataset.features.index, 5)
        available = target_dates
    else:
        closes = dataset.samples["signal_close_date"]
        target_dates = dataset.samples["target_date"]
        available = dataset.samples["label_available_at"]

    frame = pd.DataFrame({"target": target, "target_dates": target_dates,
                          "label_available_at": available, "signal_close_dates": closes}).reindex(dates)
    if frame.isna().any().any() or (frame["label_available_at"] > cutoff).any():
        raise ValueError(f"冻结信号日期缺失行情或已截止：{frequency}_{tenor}")
    return {name: frame[name].dt.strftime("%Y-%m-%d").to_numpy(dtype="U10") for name in
            ("target_dates", "label_available_at", "signal_close_dates")}, frame.target.to_numpy()


def continuation(dataset, tenor, frequency, previous_day, as_of, stage, profile):
    if frequency == "daily":
        current_yield = dataset.target_levels[tenor]
        dates = pd.DatetimeIndex(current_yield.index[current_yield.notna()])
        dates = dates[(dates > previous_day) & (dates <= as_of)]
        target_dates = target_realization_dates(dataset.features.index, 5).reindex(dates)
        signals = pd.DataFrame({"target": dataset.targets[tenor].reindex(dates), "target_dates": target_dates,
                                "label_available_at": target_dates, "signal_close_dates": dates}, index=dates)
    else:
        schedule = dataset.source_metadata["scheduled_observations"]
        nominal = pd.DatetimeIndex([row["signal_date"] for row in schedule]).dropna()
        calendar = pd.read_csv(stage / "weekly_calendar.csv", dtype={"week_id": str},
                               parse_dates=["rdate"]).set_index("rdate").week_id
        if frequency == "month":
            monthly = pd.period_range(previous_day, as_of, freq="M").to_timestamp() + pd.Timedelta(days=14)
            additions = monthly.difference(nominal)
            schedule.extend({"signal_date": day.isoformat(), "realization_date": None, "target_date": None,
                             "label_available_at": None} for day in additions if day <= as_of)
            nominal = nominal.union(monthly)
        dates = nominal[(nominal > previous_day) & (nominal <= as_of)].sort_values()
        quotes = pd.read_csv(stage / "daily_output.csv", usecols=["date", profile["targets"][tenor]],
                             parse_dates=["date"]).set_index("date")[profile["targets"][tenor]]
        closes = pd.Series(dataset.trading_dates, index=dataset.trading_dates).reindex(dates, method="ffill")
        if frequency == "month":
            same_period = closes.dt.to_period("M").eq(dates.to_period("M"))
        else:
            same_period = calendar.reindex(dates).notna() & calendar.reindex(dates).eq(closes.map(calendar))
        observed = closes.map(quotes).notna() & same_period
        dates, closes = dates[observed.to_numpy()], closes.loc[observed]
        actual = dataset.samples.reindex(dates)
        if actual["signal_close_date"].notna().any():
            np.testing.assert_array_equal(actual["signal_close_date"].dropna(),
                                          closes.reindex(actual["signal_close_date"].dropna().index))
        signals = pd.DataFrame({"target": dataset.targets[tenor].reindex(dates),
                                "target_dates": actual["target_date"],
                                "label_available_at": actual["label_available_at"], "signal_close_dates": closes})
        dataset.source_metadata["published_as_of"] = as_of.isoformat()
    realized = signals.target.notna() & signals.label_available_at.notna() & signals.label_available_at.le(as_of)
    target = signals.target.where(realized).to_numpy(dtype=float)
    target_dates = signals.target_dates.where(realized).dt.strftime("%Y-%m-%d").fillna("").to_numpy(dtype="U10")
    available = signals.label_available_at.where(realized).dt.strftime("%Y-%m-%d").fillna("").to_numpy(dtype="U10")
    return {"dates": dates.strftime("%Y-%m-%d").to_numpy(dtype="U10"),
            "signal_close_dates": signals.signal_close_dates.dt.strftime("%Y-%m-%d").to_numpy(dtype="U10"),
            "target_dates": target_dates, "realization_dates": target_dates,
            "label_available_at": available, "target": target, "actual": np.sign(target)}


def supplements(group, data):
    if group.startswith("daily_"):
        return []
    native = data["actions"]
    active = np.isin(native, (-1, 1))
    dates, target_dates = data["dates"], data["target_dates"]
    changes = []
    evaluate = (target_dates >= START) | ((target_dates == "") & (dates >= START))
    for i, column in zip(*np.where(evaluate[:, None] & ~active)):
        day = dates[i]
        prior = np.flatnonzero(active[:i, column])
        if len(prior):
            previous = prior[-1]
            action, source, prior_day = int(native[previous, column]), "previous_published_direction", dates[previous]
        else:
            eligible = (np.isfinite(data["actual"]) & (dates < day)
                        & (target_dates < day) & (data["realization_dates"] < day)
                        & (data["label_available_at"] < day))
            votes = int(data["actual"][eligible].sum())
            action, source = (int(np.sign(votes)), "historical_majority") if votes else (1, "default_long")
            prior_day = ""
        changes.append((group, data["factor_ids"][column], day, target_dates[i], action, source, prior_day))
    return changes


def compare_reference(path, data, expected_sha256, tolerance):
    check_file(path, expected_sha256)
    with np.load(path, allow_pickle=False) as reference:
        if set(data) != set(reference.files):
            raise ValueError(f"复现结果字段和发布快照不一致：{path}")
        expected = reference["matrix"]
        np.testing.assert_allclose(data["matrix"], expected, equal_nan=True,
                                   err_msg=f"{path.stem}: 分数不同", **tolerance)
        other = set(data) - {"matrix"}
        for name in sorted(other):
            actual, original = data[name], reference[name]
            if name == "target":
                np.testing.assert_allclose(actual, original, rtol=0, atol=1e-12)
            else:
                np.testing.assert_array_equal(actual, original, err_msg=f"{path.stem}: {name} 不同")
        valid = np.isfinite(expected)
        max_score = np.max(np.abs(data["matrix"][valid] - expected[valid]), initial=0.0)
        max_target = np.max(np.abs(data["target"] - reference["target"]), initial=0.0)
        return {"maximum_absolute_score_error": float(max_score), "maximum_absolute_target_error": float(max_target)}


def compute_group(group, catalog, profiles, stage, output_dir, reference_dir, manifest, as_of):
    scope = ROOT / "冻结观测范围" / f"{group}.npz"
    check_file(scope, manifest["coverage_sha256"][group])
    with np.load(scope, allow_pickle=False) as saved:
        ids, dates = saved["factor_ids"], saved["dates"]
        score_mask = np.unpackbits(saved["score_mask"], axis=0, count=len(dates)).astype(bool)
        action_mask = np.unpackbits(saved["action_mask"], axis=0, count=len(dates)).astype(bool)
    by_id = {row["factor_id"]: row for row in catalog}
    if len(ids) != len(by_id) or set(ids) != set(by_id):
        raise ValueError(f"冻结日期覆盖范围和因子目录不一致：{group}")
    index = pd.DatetimeIndex(dates)
    frequency, tenor = group.split("_")
    profile_id, = {row["loader_profile"] for row in catalog}
    profile = profiles[profile_id]
    dataset = load_inputs(profile, stage)
    provenance, target = labels(dataset, tenor, frequency, index, pd.Timestamp(manifest["archive_cutoff"]))

    historical_count = len(dates)
    new = continuation(dataset, tenor, frequency, index[-1], as_of, stage, profile) if as_of is not None else None
    new_count = len(new["dates"]) if new is not None else 0
    calculation_dates = index.append(pd.DatetimeIndex(new["dates"])) if new_count else index
    matrix = np.full((historical_count + new_count, len(ids)), np.nan)
    native = np.full_like(matrix, np.nan)
    for column, identifier in enumerate(ids):
        source = read_source(by_id[identifier])
        values = decision_score(source, dataset).reindex(calculation_dates).to_numpy(dtype=float)
        actions = signal(source, dataset).reindex(calculation_dates).to_numpy(dtype=float)
        have_score, have_action = score_mask[:, column], action_mask[:, column]
        historic_scores = values[:historical_count][have_score]
        historic_actions = actions[:historical_count][have_action]
        if not np.isfinite(historic_scores).all() or not np.isin(historic_actions, (-1, 0, 1)).all():
            raise ValueError(f"预期存在的因子分数或原始方向未算出：{identifier}")
        matrix[:historical_count, column][have_score] = historic_scores
        native[:historical_count, column][have_action] = historic_actions
        matrix[historical_count:, column] = values[historical_count:]
        native[historical_count:, column] = actions[historical_count:]

    historic = {**provenance, "dates": dates, "realization_dates": provenance["target_dates"], "target": target,
                "actual": np.sign(target).astype(np.int8), "matrix": matrix[:historical_count],
                "actions": native[:historical_count], "factor_ids": ids}
    validated_sha256 = historical_digest(historic)
    if validated_sha256 != manifest["historical_arrays_sha256"][group]:
        raise ValueError(f"冻结因子矩阵复算结果与原发布不同：{group} {validated_sha256}")
    result = ({**{name: np.concatenate((historic[name], values)) for name, values in new.items()},
               "matrix": matrix, "actions": native, "factor_ids": ids} if new_count else historic)
    historic_changes = supplements(group, historic)
    changes = supplements(group, result) if new_count else historic_changes
    evidence = {"factors": len(ids), "signal_dates": len(result["dates"]), "frozen_signal_dates": historical_count,
                "new_signal_dates": new_count, "pending_label_dates": int((result["target_dates"] == "").sum()),
                "finite_scores": int(np.isfinite(matrix).sum()), "finite_native_actions": int(np.isfinite(native).sum()),
                "supplemented_actions": len(changes), "frozen_arrays_sha256": validated_sha256}
    if reference_dir is not None:
        evidence.update(compare_reference(reference_dir / f"{group}.npz", historic,
                                          manifest["reference_npz_sha256"][group], manifest["score_tolerance"]))
    path = output_dir / f"{group}.npz"
    np.savez_compressed(path, **result)
    evidence["sha256"] = digest(path)
    print(f"{group}: {len(ids)} 因子 / {len(result['dates'])} 日期", flush=True)
    return group, evidence, changes, historic_changes


def write_supplements(path, changes):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(SUPPLEMENT_FIELDS)
        writer.writerows(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-dir", type=Path, required=True, help="20261116data.zip 中原始 CSV 的解压目录")
    parser.add_argument("--output-dir", type=Path, required=True, help="复现结果目录")
    parser.add_argument("--reference-dir", type=Path, help="含有九个原页面 NPZ 文件的目录")
    parser.add_argument("--update-market-dir", type=Path, help="保留原始数据前缀的新一期完整行情目录")
    parser.add_argument("--previous-market-dir", type=Path, help="上一期已验收的完整行情，用于核对继续追加")
    parser.add_argument("--as-of", type=date.fromisoformat, help="更新行情的已发布日期")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers 必须大于 0")
    market, output = args.market_dir.resolve(), args.output_dir.resolve()
    reference = args.reference_dir.resolve() if args.reference_dir else None
    update = args.update_market_dir.resolve() if args.update_market_dir else None
    previous = args.previous_market_dir.resolve() if args.previous_market_dir else None
    if output in (ROOT, market, reference, update, previous):
        parser.error("--output-dir 需为独立结果目录")
    if (update is None) != (args.as_of is None) or previous is not None and update is None:
        parser.error("更新需同时传入 --update-market-dir 与 --as-of")
    as_of = pd.Timestamp(args.as_of) if args.as_of else None

    manifest = read_json(ROOT / "input_manifest.json")
    if as_of is not None and as_of < pd.Timestamp(manifest["archive_cutoff"]):
        parser.error("--as-of 不可早于原归档截止")
    expected_runtime = manifest["reproduction_runtime"]
    runtime = {"python": sys.version.split()[0], "numpy": np.__version__, "pandas": pd.__version__}
    if runtime != expected_runtime:
        raise ValueError(f"请使用归档因子版本 {expected_runtime}，当前运行环境为 {runtime}")
    for filename, expected in manifest["raw_market_sha256"].items():
        check_file(market / filename, expected)
    check_file(ROOT / "weekly_calendar.csv", manifest["weekly_calendar_sha256"])
    for filename, expected in manifest["dictionary_sha256"].items():
        check_file(ROOT / filename, expected)
    check_file(ROOT / "factor_catalog.csv", manifest["catalog_sha256"])
    check_file(ROOT / "loader_profiles.json", manifest["loader_profiles_sha256"])
    profiles, groups = read_json(ROOT / "loader_profiles.json"), defaultdict(list)
    with (ROOT / "factor_catalog.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            groups[f"{row['frequency']}_{row['tenor']}"].append(row)
    if (set(groups) != set(manifest["reference_npz_sha256"])
            or sum(map(len, groups.values())) != manifest["factor_count"]):
        raise ValueError("因子目录总数或分组不一致")

    with TemporaryDirectory(prefix="curated-factor-market-") as temporary:
        stage = Path(temporary)
        stage_market(stage, market, update, previous, as_of, manifest)
        staged_output = stage / "results"
        staged_output.mkdir()
        with ProcessPoolExecutor(max_workers=min(args.workers, len(groups))) as executor:
            futures = [executor.submit(compute_group, group, groups[group], profiles, stage, staged_output,
                                       reference, manifest, as_of) for group in manifest["reference_npz_sha256"]]
            results = [future.result() for future in futures]
        evidence = {group: stats for group, stats, _, _ in results}
        frozen_path = stage / "frozen_supplements.csv"
        write_supplements(frozen_path, [row for _, _, _, rows in results for row in rows])
        check_file(frozen_path, manifest["references"]["supplements"])
        supplement_path = staged_output / "单因子逐期补位.csv"
        write_supplements(supplement_path, [row for _, _, rows, _ in results for row in rows])
        processed_calendar = staged_output / "weekly_calendar.csv"
        shutil.copyfile(stage / "weekly_calendar.csv", processed_calendar)
        report = {**runtime, "raw_market_sha256": manifest["raw_market_sha256"],
                  "active_market_sha256": {name: digest((update or market) / name)
                                           for name in manifest["raw_market_sha256"]},
                  "weekly_calendar_sha256": digest(processed_calendar),
                  "as_of": str(args.as_of) if args.as_of else manifest["archive_cutoff"],
                  "updated": update is not None, "previous_snapshot_prefix_validated": previous is not None,
                  "factor_count": manifest["factor_count"], "reference_compared": reference is not None,
                  "supplement_sha256": digest(supplement_path), "groups": evidence}
        (staged_output / "复现核验.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                                  encoding="utf-8")
        output.mkdir(parents=True, exist_ok=True)
        for artifact in staged_output.iterdir():
            shutil.move(artifact, output / artifact.name)


if __name__ == "__main__":
    main()
