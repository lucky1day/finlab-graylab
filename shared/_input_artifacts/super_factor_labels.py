"""超级因子冻结方案（sf）训练标签输入：从平台 Actual 事实表只读导出。

输出与交付工具 ``export_labels.py`` 逐字节一致的 ``labels_Tp5.csv``、
``labels_weekly_point.csv``、``labels_monthly.csv`` 和 ``labels_manifest.json``，
供冻结方案的 ``labels_asoflive`` 目录使用。符号约定与平台一致：
actual_direction = sign(target_yield - feature_yield)，+1 = 收益率上行。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

SUPER_FACTOR_LABEL_TENORS = ("1Y", "3Y", "5Y", "7Y", "10Y")
_PERIOD_LABEL_SOURCES = (
    (
        "weekly_point",
        "t_scheme_weekly_actuals",
        "next_week_last_trading_day_vs_current_week_last_trading_day",
        "direction_weekly",
    ),
    (
        "monthly",
        "t_scheme_monthly_actuals",
        "next_month_observation_yield_vs_feature_month_observation_yield",
        "direction_monthly",
    ),
)


class SuperFactorLabelConflict(ValueError):
    """同一 (tenor, feature_date) 出现内容不同的标签。"""


def _dedupe(df: pd.DataFrame, task: str, report: dict, out: Path) -> pd.DataFrame:
    key = ["tenor", "feature_date"]
    cols = key + ["target_date", "feature_yield", "target_yield", "actual_direction"]
    df = df[cols].drop_duplicates()
    conflicts = df[df.duplicated(key, keep=False)]
    report[task] = {"conflicting_keys": int(conflicts[key].drop_duplicates().shape[0])}
    if len(conflicts):
        conflicts.to_csv(out / f"conflicts_{task}.csv", index=False)
        raise SuperFactorLabelConflict(
            f"{task}: conflicting duplicate labels, see conflicts_{task}.csv"
        )
    return df


def build_super_factor_label_artifact(engine: Engine, out_dir: str | Path) -> Path:
    """在新目录中写出 sf 标签文件；目录已存在时拒绝覆盖。"""
    out = Path(out_dir)
    if out.exists():
        raise FileExistsError(f"refusing to overwrite {out}")
    out.mkdir(parents=True)
    report: dict = {}
    with engine.connect() as connection:
        daily = pd.read_sql(
            text("select tenor, trade_date, close_yield from t_scheme_actuals"), connection
        )
        period_frames = {
            task: pd.read_sql(
                text(
                    "select tenor, feature_date, target_date, feature_yield, target_yield, "
                    f"{column} actual_direction from {table} where target_rule = :rule"
                ),
                connection,
                params={"rule": rule},
            )
            for task, table, rule, column in _PERIOD_LABEL_SOURCES
        }

    daily["trade_date"] = pd.to_datetime(daily["trade_date"]).dt.strftime("%Y-%m-%d")
    parts = []
    for tenor, group in daily[daily.tenor.isin(SUPER_FACTOR_LABEL_TENORS)].groupby("tenor"):
        group = group.sort_values("trade_date").reset_index(drop=True)
        yields = group["close_yield"].astype(float)
        parts.append(
            pd.DataFrame(
                {
                    "tenor": tenor,
                    "feature_date": group["trade_date"],
                    "target_date": group["trade_date"].shift(-5),
                    "feature_yield": yields,
                    "target_yield": yields.shift(-5),
                }
            )
        )
    t5 = pd.concat(parts).dropna(subset=["target_date", "target_yield"])
    t5["actual_direction"] = np.sign(t5["target_yield"] - t5["feature_yield"]).astype(int)
    frames = {"T+5": _dedupe(t5, "T+5", report, out)}

    for task, df in period_frames.items():
        for column in ("feature_date", "target_date"):
            df[column] = pd.to_datetime(df[column]).dt.strftime("%Y-%m-%d")
        df = df[df.tenor.isin(SUPER_FACTOR_LABEL_TENORS)]
        frames[task] = _dedupe(df, task, report, out)

    for task, df in frames.items():
        df = df.sort_values(["tenor", "feature_date"])
        df.to_csv(out / f"labels_{task.replace('+', 'p')}.csv", index=False)
        report[task].update(
            {
                "rows": len(df),
                "by_tenor": {
                    tenor: [int(count), str(first), str(last)]
                    for tenor, (count, first, last) in df.groupby("tenor")["feature_date"]
                    .agg(["count", "min", "max"])
                    .iterrows()
                },
            }
        )
    report["sign_convention"] = (
        "actual_direction = sign(target_yield - feature_yield); +1 = yield up"
    )
    (out / "labels_manifest.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    )
    return out
