from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Protocol

import numpy as np
import pandas as pd

from runner.frequency_operators import raw_dependencies_for_field
from runner.field_metadata import (
    load_field_catalog, periodic_source_fields, read_csv_header, semantic_field_label,
)


HOLDOUT_SPLIT_CONTRACT = "realization_with_train_availability_v2"
OVERLAP_TEST_SPLIT_CONTRACT = "realization_date_overlap_v1"
PERIODIC_RESEARCH_V7 = "periodic-research-v7"


class BondDataConfig(Protocol):
    config_path: Path
    data: dict
    targets: dict[str, str]
    target_tenor: str
    target_kind: str
    target_horizon: int


@dataclass(frozen=True)
class BondDataset:
    features: pd.DataFrame
    target_levels: pd.DataFrame
    targets: pd.DataFrame
    target_codes: dict[str, str]
    target_horizon: int = 1
    feature_metadata: dict[str, dict] = field(default_factory=dict)
    mining_input_audit: dict = field(default_factory=dict)


def _resolve_path(config: BondDataConfig, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (config.config_path.parent / path).resolve()


def _read_csv(config: BondDataConfig, basename: str) -> pd.DataFrame:
    path = _resolve_path(config, str(config.data["data_dir"])) / basename
    if not path.is_file():
        raise FileNotFoundError(path)
    read_csv_header(path)
    return pd.read_csv(path, low_memory=False)


def _known_field_descriptions(config: BondDataConfig, catalog: dict | None = None) -> dict[str, str]:
    """Match model field IDs exactly, accepting dictionary descriptions only."""
    if catalog is None:
        catalog = load_field_catalog(_resolve_path(config, str(config.data["data_dir"])))
    known = {model_field: label for model_field, row in catalog.items()
             if (label := semantic_field_label(row, model_field))}
    if not known:
        raise ValueError("data.require_known_fields needs dictionary fields with verified descriptions")
    target_unit = "价格" if config.target_kind.lower() == "price" else "收益率"
    known.update({
        str(column): f"{str(tenor).upper()}国债{target_unit}收盘值"
        for tenor, column in config.targets.items()
    })
    return known


def _numeric_frame(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _load_daily(config: BondDataConfig) -> pd.DataFrame:
    raw = _read_csv(config, config.data.get("daily_file", "daily_output.csv"))
    dates = pd.to_datetime(raw.pop(raw.columns[0]), errors="raise")
    frame = _numeric_frame(raw)
    allowlist = config.data.get("daily_feature_allowlist")
    if allowlist is not None:
        if not isinstance(allowlist, list) or not allowlist:
            raise ValueError("data.daily_feature_allowlist must be a non-empty list")
        requested = list(dict.fromkeys(str(field) for field in allowlist))
        missing = [field for field in requested if field not in frame]
        if missing:
            raise KeyError(
                "Daily feature allowlist contains fields missing from the source: "
                f"{missing}"
            )
        frame = frame.loc[:, requested]
    frame.index = pd.DatetimeIndex(dates, name="date")
    frame = frame.sort_index()
    if frame.index.has_duplicates:
        raise ValueError("Daily data contains duplicate dates")
    return frame


def _monthly_available_dates(values: pd.Series, release_lag: int = 0) -> pd.DatetimeIndex:
    text = values.astype(str).str.replace(r"\.0$", "", regex=True)
    dates = pd.PeriodIndex(text, freq="M").to_timestamp(how="end").normalize()
    return dates + pd.offsets.BDay(int(release_lag))


def _map_weekly_available_dates(
    week_ids: pd.Series,
    date_map: pd.DataFrame,
    daily_index: pd.DatetimeIndex,
    release_lag: int,
    *,
    week_last_trading_close: bool = False,
) -> pd.DatetimeIndex:
    """Map vendor weeks by the selected frozen or last-trading-close contract."""
    required = {"rdate", "week_id"}
    if not required.issubset(date_map.columns):
        raise ValueError(f"Weekly date map must contain {sorted(required)}")
    columns = ["rdate", "week_id"] + (["is_trading_day"] if "is_trading_day" in date_map else [])
    mapping = date_map.loc[:, columns].copy()
    mapping["rdate"] = pd.to_datetime(mapping["rdate"], errors="raise").dt.normalize()
    mapping["week_id"] = pd.to_numeric(mapping["week_id"], errors="raise").astype(int)
    if mapping["rdate"].duplicated().any():
        raise ValueError("Weekly date map contains duplicate rdate values")
    week_start = mapping.groupby("week_id")["rdate"].min()
    nominal_friday = week_start - pd.to_timedelta(week_start.dt.dayofweek, unit="D") + pd.Timedelta(days=4)
    if "is_trading_day" in mapping:
        trading = mapping["is_trading_day"].astype(str).str.lower().map(
            {"1": True, "0": False, "true": True, "false": False})
        if trading.isna().any():
            raise ValueError("Weekly date map has invalid is_trading_day values")
        last_trading_by_week = mapping.loc[trading].groupby("week_id")["rdate"].max()
        if week_last_trading_close:
            # Quote-derived flags can mistake a missing Friday quote for a
            # holiday. Require a completed week and no contradictory daily row.
            normalized_daily = pd.DatetimeIndex(daily_index).normalize()
            cutoff = normalized_daily.max()
            false_weekdays = mapping.loc[~trading & mapping.rdate.dt.dayofweek.lt(5)]
            conflicting_weeks = set(false_weekdays.loc[
                false_weekdays.rdate.isin(normalized_daily), "week_id"
            ])
            completed = last_trading_by_week[
                (nominal_friday.reindex(last_trading_by_week.index) <= cutoff)
                & ~last_trading_by_week.index.isin(conflicting_weeks)
            ]
            # A quote-derived Thursday close is only known to be the week's
            # last close once the nominal Friday has passed.
            published = pd.concat([
                completed,
                nominal_friday.reindex(completed.index),
            ], axis=1).max(axis=1)
        else:
            # Historical frozen contracts used the nominal Friday close.
            published = pd.concat([
                last_trading_by_week,
                nominal_friday.reindex(last_trading_by_week.index),
            ], axis=1).max(axis=1)
        requested = pd.to_numeric(week_ids, errors="raise").astype(int)
        available = published.reindex(requested.to_numpy()).to_numpy()
        return pd.DatetimeIndex(available) + pd.offsets.BDay(int(release_lag))

    normalized_daily = pd.DatetimeIndex(daily_index).normalize()
    daily_week_ids = mapping.set_index("rdate")["week_id"].reindex(normalized_daily)
    if daily_week_ids.isna().any():
        missing = normalized_daily[daily_week_ids.isna()][:5]
        raise ValueError(f"Weekly date map is missing daily dates: {missing.tolist()}")
    last_daily_by_week = pd.Series(
        normalized_daily,
        index=daily_week_ids.astype(int).to_numpy(),
    ).groupby(level=0).max()
    # A vendor row for the still open final week must not be exposed on the
    # latest observed daily date.  Historical holiday weeks are complete once
    # a later mapped week has begun, even when Friday had no quote.
    last_weekday = mapping.loc[mapping.rdate.dt.dayofweek < 5].groupby("week_id")["rdate"].max()
    week_order = mapping.groupby("week_id", sort=False)["rdate"].min().sort_values()
    next_week_start = week_order.shift(-1)
    cutoff = normalized_daily.max()
    complete = (last_daily_by_week >= last_weekday.reindex(last_daily_by_week.index))
    complete |= cutoff >= next_week_start.reindex(last_daily_by_week.index)
    last_daily_by_week = last_daily_by_week[complete.fillna(False)]
    published = pd.concat([
        last_daily_by_week,
        nominal_friday.reindex(last_daily_by_week.index),
    ], axis=1).max(axis=1)
    requested = pd.to_numeric(week_ids, errors="raise").astype(int)
    available = published.reindex(requested.to_numpy()).to_numpy()
    return pd.DatetimeIndex(available) + pd.offsets.BDay(int(release_lag))


def _load_lower_frequency(
    config: BondDataConfig,
    frequency: str,
    daily_index: pd.DatetimeIndex,
) -> pd.DataFrame:
    raw = _read_csv(config, config.data[f"{frequency}_file"])
    period_values = raw.pop(raw.columns[0])
    if frequency == "weekly":
        dates = _map_weekly_available_dates(
            period_values,
            _read_csv(config, config.data.get("weekly_date_map_file", "api_wind_date.csv")),
            daily_index,
            int(config.data.get("weekly_release_lag_bdays", 0)),
            week_last_trading_close=bool(config.data.get("weekly_last_trading_close", False)),
        )
    elif frequency == "monthly":
        shift_periods = int(config.data.get("monthly_shift_periods", 1))
        if shift_periods < 0:
            raise ValueError("monthly_shift_periods must be non-negative")
        order = np.argsort(pd.PeriodIndex(
            period_values.astype(str).str.replace(r"\.0$", "", regex=True),
            freq="M",
        ))
        period_values = period_values.iloc[order].reset_index(drop=True)
        raw = raw.iloc[order].reset_index(drop=True)
        raw = raw.shift(shift_periods)
        dates = _monthly_available_dates(
            period_values,
            int(config.data.get("monthly_release_lag_bdays", 0)),
        )
    else:
        raise ValueError(f"Unsupported frequency: {frequency}")

    valid = ~dates.isna()
    frame = _numeric_frame(raw.loc[valid].reset_index(drop=True))
    frame.index = pd.DatetimeIndex(dates[valid], name="available_date")
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    # 周表和月表的不同字段可能在不同期次更新；每个字段只沿自身
    # 已发布的历史值前填。这保留了发布时点约束，也不会用未来值回填。
    frame = frame.ffill()
    return frame.add_prefix("W__" if frequency == "weekly" else "M__")


def _asof_join(daily: pd.DataFrame, lower: pd.DataFrame) -> pd.DataFrame:
    """Forward-fill released low-frequency rows without backfilling pre-release dates."""
    joined = pd.merge_asof(
        daily.reset_index().sort_values("date"),
        lower.reset_index().sort_values("available_date"),
        left_on="date",
        right_on="available_date",
        direction="backward",
        allow_exact_matches=True,
    ).drop(columns="available_date")
    return joined.set_index("date")


def _lag_foreign_closes(frame: pd.DataFrame, config: BondDataConfig) -> pd.DataFrame:
    patterns = [
        re.compile(pattern, re.IGNORECASE)
        for pattern in config.data.get("foreign_feature_patterns", [])
    ]
    lag = int(config.data.get("foreign_market_lag_bdays", 1))
    columns = [column for column in frame if any(p.search(column) for p in patterns)]
    result = frame.copy()
    if columns and lag > 0:
        result.loc[:, columns] = result.loc[:, columns].shift(lag)
    return result


def _curve_features(levels: pd.DataFrame) -> pd.DataFrame:
    result = pd.DataFrame(index=levels.index)
    ordered = [name for name in ("1y", "3y", "5y", "7y", "10y") if name in levels]
    result["CURVE__level"] = levels[ordered].mean(axis=1)
    if {"1y", "10y"}.issubset(levels):
        slope = levels["10y"] - levels["1y"]
        result["CURVE__slope_10y_1y"] = slope
        result["CURVE__twist_10y_1y_d1"] = slope.diff()
        result["CURVE__twist_10y_1y_d5"] = slope.diff(5)
    if {"3y", "10y"}.issubset(levels):
        result["CURVE__slope_10y_3y"] = levels["10y"] - levels["3y"]
    if {"1y", "5y", "10y"}.issubset(levels):
        result["CURVE__curvature_1_5_10"] = 2 * levels["5y"] - levels["1y"] - levels["10y"]
    if {"1y", "3y", "5y"}.issubset(levels):
        result["CURVE__residual_3y_local"] = levels["3y"] - 0.5 * (
            levels["1y"] + levels["5y"]
        )
    if {"3y", "5y", "7y"}.issubset(levels):
        result["CURVE__residual_5y_local"] = levels["5y"] - 0.5 * (
            levels["3y"] + levels["7y"]
        )
    if {"5y", "7y", "10y"}.issubset(levels):
        interpolated_7y = 0.6 * levels["5y"] + 0.4 * levels["10y"]
        result["CURVE__residual_7y_local"] = levels["7y"] - interpolated_7y
    for tenor in ordered:
        result[f"CURVE__{tenor}_d1"] = levels[tenor].diff()
        result[f"CURVE__{tenor}_d5"] = levels[tenor].diff(5)
    return result


def _funding_features(frame: pd.DataFrame) -> pd.DataFrame:
    result = pd.DataFrame(index=frame.index)
    high = frame.get("DR007IBH")
    low = frame.get("DR007IBL")
    close = frame.get("DR007IBC")
    open_ = frame.get("DR007IB0")
    if high is not None and low is not None:
        daily_range = high - low
        result["CURVE__funding_dr007_range"] = daily_range
        if close is not None:
            result["CURVE__funding_dr007_close_location"] = (
                (close - low) / daily_range.where(daily_range.abs() > 1e-12) - 0.5
            )
    if open_ is not None and close is not None:
        result["CURVE__funding_dr007_open_gap"] = open_ - close.shift(1)
    return result


def normalize_target_horizon(value: object = 1) -> int:
    """Return the supported trading-day forecast horizon."""
    horizon = int(value)
    if horizon not in {1, 5}:
        raise ValueError("target_horizon must be 1 or 5 trading days")
    return horizon


def horizon_tag(value: object = 1) -> str:
    return f"T+{normalize_target_horizon(value)}"


def _target_change(
    levels: pd.DataFrame,
    target_kind: str,
    target_horizon: int = 1,
) -> pd.DataFrame:
    horizon = normalize_target_horizon(target_horizon)
    if target_kind.lower() == "price":
        return np.log(levels.shift(-horizon) / levels)
    if target_kind.lower() == "yield":
        return levels - levels.shift(-horizon)
    raise ValueError("target_kind must be 'price' or 'yield'")


def load_dataset(
    config: BondDataConfig, *, all_targets: bool = False, for_mining: bool = False,
) -> BondDataset:
    """Load historical values; new daily mining requires defined, available inputs.

    Period tables have no observation release timestamps or historical vintages.
    Nominal period ends and configured lags cannot certify them as point-in-time.
    Frozen replay keeps its original values; new mining excludes those inputs.
    """
    require_known = for_mining or bool(config.data.get("require_known_fields", False))
    catalog = load_field_catalog(_resolve_path(config, str(config.data["data_dir"])))
    descriptions = _known_field_descriptions(config, catalog) if require_known else {}
    frame = _load_daily(config)
    if require_known:
        frame = frame.loc[:, [column for column in frame if column in descriptions]]
    for frequency in ("weekly", "monthly"):
        if config.data.get(f"use_{frequency}", False):
            lower = _load_lower_frequency(config, frequency, frame.index)
            if require_known:
                lower = lower.loc[:, [column for column in lower if column in descriptions]]
            frame = _asof_join(frame, lower)
    missing = [code for code in config.targets.values() if code not in frame]
    if missing:
        raise KeyError(f"Target columns missing from daily data: {missing}")
    levels = frame[list(config.targets.values())].rename(
        columns={code: tenor for tenor, code in config.targets.items()}
    )
    features = pd.concat(
        [
            _lag_foreign_closes(frame, config),
            _curve_features(levels),
            _funding_features(frame),
        ],
        axis=1,
    ).loc[:, lambda value: ~value.columns.duplicated()]
    targets = _target_change(
        levels,
        config.target_kind,
        getattr(config, "target_horizon", 1),
    )
    if not all_targets:
        targets = targets[[config.target_tenor]]
    metadata = {}
    for column in features if require_known else ():
        source_frequency = ("weekly" if column.startswith("W__")
                            else "monthly" if column.startswith("M__") else "daily")
        source_field = column[3:] if column.startswith(("W__", "M__")) else column
        dependencies = ([config.targets[tenor] for tenor in
                         ("1y", "3y", "5y", "7y", "10y") if tenor in levels]
                        if column == "CURVE__level" else
                        raw_dependencies_for_field(source_field, target_columns=config.targets))
        metadata[column] = {
            **catalog.get(column, {}),
            "source_field": source_field,
            "source_frequency": source_frequency,
            "source_group": (f"{source_frequency}_native" if source_frequency != "daily"
                             else "daily"),
            "frequency": "daily",
            "target_frequency": "daily",
            "raw_dependencies": list(dependencies),
            "lineage_status": "known",
            "metadata_status": ("framework_defined" if column.startswith("CURVE__")
                                or column in config.targets.values() else
                                "dictionary_defined" if column in descriptions else
                                "metadata_missing"),
            **({"dictionary_display_name": catalog[column].get("display_name", "")}
               if column in catalog else {}),
            **({"display_name": descriptions[column]} if column in descriptions else {}),
        }
    mining_input_audit = {}
    if for_mining:
        blocked_sources = periodic_source_fields(catalog)
        blocked_sources.update(column for column, info in metadata.items()
                               if info["source_frequency"] in {"weekly", "monthly"})
        # Derived curve/funding features must not keep a blocked source alive.
        while True:
            dependent = {column for column, info in metadata.items()
                         if blocked_sources.intersection(info["raw_dependencies"])}
            if dependent <= blocked_sources:
                break
            blocked_sources.update(dependent)
        invalid_targets = sorted(blocked_sources.intersection(config.targets.values()))
        if invalid_targets:
            raise ValueError(f"Daily mining targets have unverified periodic availability: {invalid_targets}")
        ordered_excluded = [column for column in features if column in blocked_sources]
        features = features.drop(columns=ordered_excluded)
        metadata = {column: info for column, info in metadata.items() if column in features}
        mining_input_audit = {
            "policy": "defined_daily_inputs_exclude_unverified_period_tables_v1",
            "low_frequency_pit_verified": False,
            "excluded_low_frequency_fields": ordered_excluded,
            "reason": "Period tables lack per-observation release times and historical vintages",
        }
    return BondDataset(
        features,
        levels,
        targets,
        dict(config.targets),
        normalize_target_horizon(getattr(config, "target_horizon", 1)),
        metadata,
        mining_input_audit,
    )


def target_realization_dates(
    index: pd.DatetimeIndex,
    target_horizon: int = 1,
) -> pd.Series:
    horizon = normalize_target_horizon(target_horizon)
    return pd.Series(index, index=index).shift(-horizon)


def resolve_period_end(value: object, latest_available: object) -> pd.Timestamp:
    """把 latest 解析为当前输入中确实有标签的最后实现日期。"""
    if isinstance(value, str) and value.strip().lower() == "latest":
        resolved = pd.to_datetime(latest_available, errors="coerce")
        if pd.isna(resolved):
            raise ValueError("Cannot resolve period end 'latest': no realized observations")
        return pd.Timestamp(resolved)
    return pd.Timestamp(value)


def date_mask(
    index: pd.DatetimeIndex,
    start: str,
    end: str,
    target_horizon: int = 1,
    *,
    fit_mask: pd.Series | np.ndarray | None = None,
) -> pd.Series:
    """Assign by realization date, optionally waiting for all fit labels.

    A signal at the last training realization close is usable after that close;
    earlier signals cannot use a factor selected from the complete train set.
    """
    dates = target_realization_dates(index, target_horizon)
    end_date = resolve_period_end(end, dates.max())
    mask = pd.Series(
        (dates >= pd.Timestamp(start)) & (dates <= end_date),
        index=index,
    ).fillna(False)
    if fit_mask is not None:
        available = dates.loc[np.asarray(fit_mask, dtype=bool)].max()
        mask &= index >= available
    return mask


def split_masks(index: pd.DatetimeIndex, config: BondDataConfig) -> dict[str, np.ndarray]:
    periods = config.periods
    horizon = getattr(config, "target_horizon", 1)
    train = date_mask(index, periods.train_start, periods.train_end, horizon)
    overlap_test = period_contract(config) == PERIODIC_RESEARCH_V7
    return {
        "train": train.to_numpy(),
        "oos": date_mask(
            index, periods.oos_start, periods.oos_end, horizon,
            fit_mask=None if overlap_test else train,
        ).to_numpy(),
    }


def period_contract(config: object) -> str | None:
    """Read the frozen period contract from a daily or periodic config object."""
    raw = getattr(config, "raw", None)
    if not isinstance(raw, dict):
        raw = getattr(config, "project_config", None)
    if not isinstance(raw, dict):
        raw = {}
    value = raw.get("period_contract")
    return str(value) if value is not None else None


def split_contract(config: object) -> str:
    return (OVERLAP_TEST_SPLIT_CONTRACT
            if period_contract(config) == PERIODIC_RESEARCH_V7
            else HOLDOUT_SPLIT_CONTRACT)


def eligible_features(
    frame: pd.DataFrame,
    train_mask: pd.Series | np.ndarray,
    excluded: Iterable[str] = (),
    min_coverage: float = 0.9,
) -> list[str]:
    train = frame.loc[np.asarray(train_mask, dtype=bool)]
    excluded_set = set(excluded)
    return [
        column
        for column in frame
        if column not in excluded_set
        and train[column].notna().mean() >= min_coverage
        and train[column].nunique(dropna=True) >= 5
    ]


def eligible_fields(dataset: BondDataset, train_mask: np.ndarray, config: BondDataConfig) -> list[str]:
    candidates = eligible_features(
        dataset.features,
        train_mask,
        min_coverage=float(config.data.get("min_train_coverage", 0.9)),
    )
    train = dataset.features.loc[train_mask]
    scores = {
        column: max(
            (
                abs(float(correlation))
                for target in dataset.targets
                if pd.notna(
                    correlation := train[column].rank().corr(
                        dataset.targets.loc[train_mask, target].rank()
                    )
                )
            ),
            default=0.0,
        )
        for column in candidates
    }
    mandatory = [
        column
        for column in candidates
        if column.startswith(("CURVE__", "DR007"))
    ]
    top = sorted(candidates, key=lambda column: (-scores[column], column))[
        : int(config.data.get("max_raw_features", 80))
    ]
    return list(dict.fromkeys([*mandatory, *top]))


def feature_manifest(dataset: BondDataset) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "field": column,
                "frequency": (
                    "monthly"
                    if column.startswith("M__")
                    else "weekly"
                    if column.startswith("W__")
                    else "daily"
                ),
                "coverage": float(dataset.features[column].notna().mean()),
                "first_valid": dataset.features[column].first_valid_index(),
                "last_valid": dataset.features[column].last_valid_index(),
                "n_unique": int(dataset.features[column].nunique(dropna=True)),
            }
            for column in dataset.features
        ]
    )
