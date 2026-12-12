"""c23 批次的超级因子构建（平台代码）：完全用平台数据（ready snapshot）重算 1,725 个冻结因子与标签。

用法: python -B -E -s c23_platform_factors.py RECOMPUTE_PY SNAPSHOT_DATA_DIR AS_OF OUT_DIR
运行在 Blackbox Runtime Profile 计算环境；主进程与每个工作进程先安装确定性数值运行时
（portable_numerics），使 arm64/x86 两端因子逐位一致（2026-12-12 两端核验）。

复用交付方 recompute.py 的公式运行时、加载器、标签与信号日程（continuation），只替换数据源：
- 行情、周月表、周历一律取平台快照；交易日标志 = 当日任一目标收益率有有效报价（与超级因子 prepare_inputs 同口径）。
- 不做交付归档的 SHA/历史数组校验（数据源不同，结果必然不同）。
- 冻结观测范围（分数/方向缺失掩码）按日期沿用：每个信号日用不晚于它的最后一个冻结日的掩码，冻结末日之后全部放开。
输出九组 NPZ，字段与交付 recompute.py 一致，可直接交给 prepare_bridge.py。
"""
from __future__ import annotations

import csv
import importlib.util
import json
import shutil
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

import portable_numerics  # 与本文件同目录（super_factor/）


def load_rc(path: str):
    spec = importlib.util.spec_from_file_location("c23_recompute", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stage_platform(rc, snap: Path, stage: Path, as_of: pd.Timestamp) -> None:
    for name in ("daily_output.csv", "weekly_output.csv", "monthly_output.csv", "api_wind_date.csv"):
        shutil.copyfile(snap / name, stage / name)
    for name in rc.DICTIONARY_FILES:
        shutil.copyfile(rc.ROOT / name, stage / name)
    quotes = pd.read_csv(stage / "daily_output.csv", usecols=["date", *rc.QUOTE_FIELDS], parse_dates=["date"])
    if quotes.date.max() > as_of:
        raise ValueError("快照含晚于 as_of 的日行")
    traded = set(quotes.loc[quotes[list(rc.QUOTE_FIELDS)].notna().any(axis=1), "date"])
    cal = pd.read_csv(stage / "api_wind_date.csv", dtype={"week_id": str}, parse_dates=["rdate"])
    cal = cal.dropna(subset=["week_id"]).drop_duplicates("rdate").sort_values("rdate")
    cal["is_trading_day"] = cal.rdate.isin(traded).astype(int)
    cal.to_csv(stage / "weekly_calendar.csv", index=False, date_format="%Y-%m-%d")


def compute_group(rc_path, group, catalog, profiles, stage, out, as_of):
    rc = load_rc(rc_path)
    with np.load(rc.ROOT / "冻结观测范围" / f"{group}.npz", allow_pickle=False) as saved:
        ids, frozen_dates = saved["factor_ids"], saved["dates"]
        score_mask = np.unpackbits(saved["score_mask"], axis=0, count=len(frozen_dates)).astype(bool)
        action_mask = np.unpackbits(saved["action_mask"], axis=0, count=len(frozen_dates)).astype(bool)
    by_id = {row["factor_id"]: row for row in catalog}
    frequency, tenor = group.split("_")
    profile_id, = {row["loader_profile"] for row in catalog}
    profile = profiles[profile_id]
    dataset = rc.load_inputs(profile, stage)
    start = pd.Timestamp(str(frozen_dates[0])) - pd.Timedelta(days=1)
    sig = rc.continuation(dataset, tenor, frequency, start, as_of, stage, profile)
    dates = pd.DatetimeIndex(sig["dates"])
    # 掩码：每个信号日取不晚于它的最后一个冻结日；冻结末日之后全部放开
    pos = np.searchsorted(frozen_dates, sig["dates"], side="right") - 1
    after = sig["dates"] > frozen_dates[-1]
    smask = np.where(after[:, None], True, score_mask[np.clip(pos, 0, None)])
    amask = np.where(after[:, None], True, action_mask[np.clip(pos, 0, None)])
    matrix = np.full((len(dates), len(ids)), np.nan)
    actions = np.full_like(matrix, np.nan)
    for column, identifier in enumerate(ids):
        source = rc.read_source(by_id[identifier])
        values = rc.decision_score(source, dataset).reindex(dates).to_numpy(dtype=float)
        acts = rc.signal(source, dataset).reindex(dates).to_numpy(dtype=float)
        matrix[:, column] = np.where(smask[:, column], values, np.nan)
        actions[:, column] = np.where(amask[:, column], acts, np.nan)
    matrix[~np.isfinite(matrix)] = np.nan
    result = {**sig, "matrix": matrix, "actions": actions, "factor_ids": ids}
    np.savez_compressed(out / f"{group}.npz", **result)
    return group, {"signal_dates": len(dates), "first": str(sig["dates"][0]), "last": str(sig["dates"][-1]),
                   "pending_labels": int((sig["target_dates"] == "").sum()),
                   "finite_score_frac": round(float(np.isfinite(matrix).mean()), 4)}


def main() -> None:
    portable_numerics.install()
    rc_path, snap, as_of, out = sys.argv[1], Path(sys.argv[2]), pd.Timestamp(sys.argv[3]), Path(sys.argv[4])
    rc = load_rc(rc_path)
    out.mkdir(parents=True, exist_ok=False)
    profiles, groups = json.loads((rc.ROOT / "loader_profiles.json").read_text()), defaultdict(list)
    with (rc.ROOT / "factor_catalog.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            groups[f"{row['frequency']}_{row['tenor']}"].append(row)
    with TemporaryDirectory(prefix="c23-platform-") as tmp:
        stage = Path(tmp)
        stage_platform(rc, snap, stage, as_of)
        with ProcessPoolExecutor(max_workers=9, initializer=portable_numerics.install) as pool:
            futures = [pool.submit(compute_group, rc_path, g, groups[g], profiles, stage, out, as_of) for g in groups]
            report = dict(f.result() for f in futures)
        shutil.copyfile(stage / "weekly_calendar.csv", out / "weekly_calendar.csv")
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
