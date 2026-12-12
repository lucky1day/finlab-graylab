"""Period labels using complete calendar buckets and strictly preceding signals."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from runner.bond_data import _load_lower_frequency, load_dataset
from runner.research_contract import UNIFIED_RESEARCH_CONTRACT
from runner.field_metadata import load_field_catalog, read_csv_header, semantic_field_label
from runner.frequency_operators import (
    APPROVED_DAILY_SOURCE_FIELDS,
    CAUSAL_CLOSE_POLICY,
    CALENDAR_KINDS,
    LEGACY_CLOSE_POLICY,
    FrequencyFeatureFrame,
    OPERATOR_REGISTRY,
    OPERATOR_REGISTRY_SHA256,
    build_period_features,
)


@dataclass(frozen=True)
class WeeklyDataset:
    features: pd.DataFrame
    targets: pd.DataFrame
    samples: pd.DataFrame
    source_metadata: dict
    baseline: pd.DataFrame | None = None
    frequency_frames: dict[str, FrequencyFeatureFrame] = field(default_factory=dict)
    target_codes: dict[str, str] = field(default_factory=dict)
    trading_dates: pd.DatetimeIndex | None = None
    feature_metadata: dict[str, dict] = field(default_factory=dict)
    mining_input_audit: dict = field(default_factory=dict)


def scheduled_observation_grid(dataset):
    """Retain planned decisions even when a target bucket has no realized value."""
    schedule = pd.DataFrame(dataset.source_metadata.get('scheduled_observations') or [])
    if schedule.empty:
        raise ValueError('Statistical inference requires a planned observation schedule')
    schedule['signal_date'] = pd.to_datetime(schedule['signal_date'], errors='raise')
    if schedule['signal_date'].duplicated().any():
        raise ValueError('Duplicate planned signal date')
    schedule = schedule.set_index('signal_date')
    dates = dataset.targets.index.union(schedule.index).sort_values()
    samples = dataset.samples.reindex(dates).copy()
    for name, fallback in (('target_date', 'realization_date'), ('realization_date', 'target_date'),
                           ('label_available_at', 'realization_date')):
        planned = pd.to_datetime(schedule[name] if name in schedule else schedule[fallback], errors='raise')
        current = pd.to_datetime(samples[name], errors='coerce') if name in samples else pd.Series(pd.NaT, index=dates)
        samples[name] = current.combine_first(planned.reindex(dates))
    return dataset.targets.reindex(dates), samples


def _read_mapping(path: Path) -> pd.DataFrame:
    columns = read_csv_header(path)
    required = {"rdate", "week_id"}
    if not required.issubset(columns):
        raise ValueError("Weekly mapping must contain rdate and week_id")
    selected = ["rdate", "week_id"]
    if "is_trading_day" in columns:
        selected.append("is_trading_day")
    mapping = pd.read_csv(path, usecols=selected).drop_duplicates()
    mapping["rdate"] = pd.to_datetime(mapping["rdate"], errors="raise").dt.normalize()
    if mapping[selected[:2]].isna().any().any():
        raise ValueError("Weekly mapping contains missing dates or week IDs")
    mapping["week_id"] = mapping["week_id"].astype(str)
    if "is_trading_day" in mapping:
        flags = mapping["is_trading_day"].astype(str).str.lower().map(
            {"true": True, "false": False, "1": True, "0": False}
        )
        if flags.isna().any():
            raise ValueError("is_trading_day must contain only boolean or 0/1 values")
        mapping["is_trading_day"] = flags
    mapping = mapping.drop_duplicates().sort_values("rdate")
    if mapping["rdate"].duplicated().any():
        raise ValueError("Weekly mapping contains conflicting values for the same date")
    runs = mapping.loc[mapping.week_id.ne(mapping.week_id.shift()), "week_id"]
    if runs.duplicated().any():
        raise ValueError("Weekly mapping contains noncontiguous week IDs")
    return mapping.set_index("rdate")


def _nominal_week_decision(start: pd.Timestamp) -> pd.Timestamp:
    monday = start.normalize() - pd.Timedelta(days=start.dayofweek)
    return monday - pd.Timedelta(days=3)


def _nominal_month_decision(start: pd.Timestamp) -> pd.Timestamp:
    decision = start.normalize().replace(day=15)
    while decision.dayofweek >= 5:
        decision -= pd.Timedelta(days=1)
    return decision


def _nominal_previous_month_end_decision(start: pd.Timestamp) -> pd.Timestamp:
    decision = start.normalize() - pd.Timedelta(days=1)
    while decision.dayofweek >= 5:
        decision -= pd.Timedelta(days=1)
    return decision


def _frequency_features(config: SimpleNamespace, raw: dict, mapping: pd.DataFrame,
                        daily_features: pd.DataFrame, target_columns: dict[str, str],
                        target_frequency: str, *, calendar_availability_policy: str,
                        calendar_kind: str, policy_declared: bool,
                        week_last_trading_close: bool) -> tuple[pd.DataFrame, dict[str, FrequencyFeatureFrame], dict]:
    """按项目开关复算原生低频帧，并另提供日索引 as-of 展示列。"""
    settings = raw.get("frequency_features", {})
    if not isinstance(settings, dict):
        raise ValueError("frequency_features 必须是对象")
    enabled = settings.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("frequency_features.enabled 必须是布尔值")
    canonical = json.dumps(settings, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    summary = {
        "enabled": enabled,
        "config_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "registry_size": len(OPERATOR_REGISTRY),
        "registry_sha256": OPERATOR_REGISTRY_SHA256,
        "target_frequency": target_frequency,
    }
    if policy_declared:
        summary["calendar_availability_policy"] = calendar_availability_policy
        summary["calendar_kind"] = calendar_kind
    if not enabled:
        return daily_features, {}, summary

    # load_dataset 已将批准日字段按既有发布滞后规则处理，并添加CURVE/FUNDING派生。
    # 过滤此前并入的低频as-of列，避免低频值被冒充日源聚合。
    daily_source = daily_features.loc[:, ~daily_features.columns.astype(str).str.startswith(("W__", "M__", "Q__"))].copy()
    allowlist = config.data.get("daily_feature_allowlist")
    if allowlist is None:
        approved_sources = set(map(str, daily_source.columns))
    else:
        approved_sources = (set(APPROVED_DAILY_SOURCE_FIELDS).intersection(map(str, allowlist))
                            | {str(name) for name in daily_source if str(name).startswith("CURVE__")})
    approved_sources.intersection_update(map(str, daily_source.columns))
    source_fields = settings.get("source_fields")
    if source_fields is None:
        source_fields = [name for name in daily_source.columns if str(name) in approved_sources]
    if not isinstance(source_fields, list) or not source_fields:
        raise ValueError("启用频率聚合时 source_fields 必须是非空列表")
    source_fields = list(dict.fromkeys(map(str, source_fields)))
    unapproved = [name for name in source_fields if name not in approved_sources]
    if unapproved:
        raise ValueError(f"频率聚合源字段超出本次确认的日字段集合: {unapproved}")
    missing = [name for name in source_fields if name not in daily_source]
    if missing:
        raise KeyError(f"频率聚合字段不存在: {missing}")
    operators = settings.get("operators")
    if not isinstance(operators, list) or not operators:
        raise ValueError("启用频率聚合时 operators 必须选择至少一个注册算子")
    operators = list(dict.fromkeys(map(str, operators)))
    frequencies = settings.get("source_frequencies", ["daily"] if target_frequency == "weekly" else ["daily", "weekly"])
    if not isinstance(frequencies, list) or not frequencies:
        raise ValueError("source_frequencies 必须是非空列表")
    frequencies = list(dict.fromkeys(map(str, frequencies)))
    if target_frequency == "weekly" and any(value != "daily" for value in frequencies):
        raise ValueError("周目标只支持日→周聚合")
    if any(value not in {"daily", "weekly"} for value in frequencies):
        raise ValueError("当前仅支持日→周、日→月、周→月")

    maximum = int(settings.get("max_columns", 4000))
    if maximum < 1:
        raise ValueError("frequency_features.max_columns 必须为正数")
    weekly_operators = settings.get("weekly_source_operators", ["level_last"])
    projected_columns = (len(source_fields) * len(operators) if target_frequency == "weekly" or "daily" in frequencies else 0)
    if target_frequency == "monthly" and "weekly" in frequencies:
        if not isinstance(weekly_operators, list) or not weekly_operators:
            raise ValueError("周→月需要非空 weekly_source_operators")
        projected_columns += len(source_fields) * len(weekly_operators) * len(operators)
        projected_columns += len(source_fields) * len(weekly_operators)
    if projected_columns > maximum:
        raise ValueError(f"频率聚合将生成{projected_columns}列，超过max_columns={maximum}")

    daily_requests = [
        {"source": source, "operator": operator}
        for source in source_fields for operator in operators
    ]
    frames: dict[str, FrequencyFeatureFrame] = {}
    if target_frequency == "weekly":
        frames["daily_to_weekly"] = build_period_features(
            daily_source, mapping, target_frequency="weekly", requests=daily_requests,
            target_columns=target_columns,
            calendar_availability_policy=calendar_availability_policy, calendar_kind=calendar_kind,
            week_last_trading_close=week_last_trading_close,
        )
    else:
        if "daily" in frequencies:
            frames["daily_to_monthly"] = build_period_features(
                daily_source, mapping, target_frequency="monthly", requests=daily_requests,
                target_columns=target_columns,
                calendar_availability_policy=calendar_availability_policy, calendar_kind=calendar_kind,
                week_last_trading_close=week_last_trading_close,
            )
        if "weekly" in frequencies:
            weekly_requests = [
                {"source": source, "operator": str(operator)}
                for source in source_fields for operator in weekly_operators
            ]
            weekly_source = build_period_features(
                daily_source, mapping, target_frequency="weekly", requests=weekly_requests,
                target_columns=target_columns,
                calendar_availability_policy=calendar_availability_policy, calendar_kind=calendar_kind,
                week_last_trading_close=week_last_trading_close,
            )
            frames["daily_to_weekly"] = weekly_source
            monthly_weekly_requests = [
                {"source": source, "operator": operator}
                for source in weekly_source.values.columns for operator in operators
            ]
            frames["weekly_to_monthly"] = build_period_features(
                weekly_source, mapping, target_frequency="monthly", requests=monthly_weekly_requests,
                target_columns=target_columns,
                calendar_availability_policy=calendar_availability_policy, calendar_kind=calendar_kind,
                week_last_trading_close=week_last_trading_close,
            )

    data_dir = Path(config.data["data_dir"])
    if not data_dir.is_absolute():
        data_dir = (config.config_path.parent / data_dir).resolve()
    catalog = load_field_catalog(data_dir)
    for frequency in ("weekly", "monthly"):
        if frequency == "monthly" and target_frequency != "monthly":
            continue
        if not config.data.get(f"use_{frequency}", False):
            continue
        values = _load_lower_frequency(config, frequency, daily_features.index)
        values = values.loc[:, values.columns.isin(daily_features.columns)]
        metadata = {
            column: {
                **catalog.get(column, {}),
                "display_name": semantic_field_label(catalog.get(column, {}), column),
                "source_field": column.removeprefix("W__").removeprefix("M__"),
                "source_frequency": frequency,
                "target_frequency": frequency,
                "raw_dependencies": [column.removeprefix("W__").removeprefix("M__")],
                "lineage_status": "known",
                "availability_policy": (("vendor_week_last_trading_close" if week_last_trading_close
                                         else "vendor_week_nominal_friday_close") if frequency == "weekly"
                                        else "configured_month_shift_and_release_lag"),
            }
            for column in values.columns
        }
        frames[f"native_{frequency}"] = FrequencyFeatureFrame(
            values=values, periods=pd.DataFrame(index=values.index), metadata=metadata,
            target_frequency=frequency, source_frequency=frequency,
        )

    generated_columns = sum(len(frame.values.columns) for name, frame in frames.items()
                            if not name.startswith("native_"))
    if generated_columns > maximum:
        raise ValueError(f"频率聚合将生成{generated_columns}列，超过max_columns={maximum}")
    total_columns = sum(len(frame.values.columns) for frame in frames.values())

    expanded = daily_features.copy()
    for name, frame in frames.items():
        if name.startswith("native_"):
            continue  # load_dataset already joined released raw columns to the daily view
        asof = frame.asof_daily(expanded.index)
        expanded = pd.concat([expanded, asof], axis=1)
    frame_summaries = {}
    for name, frame in frames.items():
        lineage_blob = json.dumps(frame.metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        frame_summaries[name] = {
            "column_count": len(frame.values.columns),
            "completed_period_count": len(frame.values),
            "excluded_period_count": len(frame.excluded_periods),
            "column_metadata_sha256": hashlib.sha256(lineage_blob.encode("utf-8")).hexdigest(),
        }
    summary.update({
        "source_fields": source_fields,
        "operators": operators,
        "source_frequencies": frequencies,
        "weekly_source_operators": settings.get("weekly_source_operators", ["level_last"]),
        "max_columns": maximum,
        "paths": frame_summaries,
        "column_count": total_columns,
    })
    return expanded, frames, summary


def load_weekly_dataset(project_path: Path, mapping_path: Path, *, project_config: dict | None = None) -> WeeklyDataset:
    """Keep daily X intact; pair a pre-period signal with its raw target label.

    Close targets select the final trading close in a vendor week or calendar
    days 1–15. Level-target monthly signals precede the first day of that
    calendar month. Monthly change signals use the current month's mid close
    to predict the next month's mid close. Labels become available
    conservatively after the target month's 15th, including holidays.

    An optional authoritative ``is_trading_day`` column permits holiday weeks.
    Without it, missing weekdays are conservatively excluded (never filled).
    The first/last mapped buckets are excluded because their boundaries are not
    proven by a preceding/following bucket in the mapping snapshot.
    """
    project_path, mapping_path = Path(project_path).resolve(), Path(mapping_path).resolve()
    raw = project_config if project_config is not None else json.loads(project_path.read_text())
    policy_declared = "calendar_availability_policy" in raw
    calendar_availability_policy = raw.get("calendar_availability_policy", LEGACY_CLOSE_POLICY)
    calendar_kind = raw.get("calendar_kind", "unknown") if policy_declared else "unknown"
    week_last_trading_close = raw.get("period_contract") in {"periodic-research-v7", UNIFIED_RESEARCH_CONTRACT}
    if (week_last_trading_close and raw.get("data", {}).get("use_monthly")
            and (raw["data"].get("monthly_shift_periods") != 0
                 or raw["data"].get("monthly_release_lag_bdays") != 0)):
        raise ValueError("v7 month_id features must align to month end and forward fill directly")
    if calendar_availability_policy not in {CAUSAL_CLOSE_POLICY, LEGACY_CLOSE_POLICY}:
        raise ValueError(f"Unsupported calendar_availability_policy: {calendar_availability_policy}")
    if calendar_kind not in CALENDAR_KINDS:
        raise ValueError(f"Unsupported calendar_kind: {calendar_kind}")
    config = SimpleNamespace(
        config_path=project_path,
        data={**raw["data"], "weekly_last_trading_close": week_last_trading_close},
        targets=raw["targets"],
        target_tenor=next(iter(raw["targets"])),
        target_kind=raw.get("target_kind", "yield"),
        target_horizon=1,
    )
    definition = raw.get("target_definition", "raw_arithmetic_mean_of_bucket_trading_closes")
    if definition not in {"raw_arithmetic_mean_of_bucket_trading_closes", "weekly_close", "weekly_close_change", "monthly_mid_close", "monthly_mid_close_change"}:
        raise ValueError(f"Unsupported period target definition: {definition}")
    monthly_change = definition == "monthly_mid_close_change"
    monthly = definition in {"monthly_mid_close", "monthly_mid_close_change"}
    natural_month_trigger = bool(raw.get("periods", {}).get("monitor_start"))
    dataset = load_dataset(config, all_targets=True)
    levels = dataset.target_levels.sort_index().copy()
    levels.index = levels.index.normalize()
    if levels.empty or levels.index.has_duplicates:
        raise ValueError("Weekly input needs nonempty unique daily dates")
    mapping = _read_mapping(mapping_path)
    missing = levels.index.difference(mapping.index)
    if len(missing):
        raise ValueError(f"Weekly mapping missing daily dates: {missing[:5].tolist()}")
    if monthly:
        groups = [(str(month), bucket.loc[bucket.index.day <= 15])
                  for month, bucket in mapping.groupby(mapping.index.to_period("M"), sort=False)
                  if (bucket.index.day <= 15).any()]
    else:
        groups = list(mapping.groupby("week_id", sort=False))

    target_frequency = "monthly" if monthly else "weekly"
    feature_frame, frequency_frames, frequency_summary = _frequency_features(
        config, raw, mapping, dataset.features, dataset.target_codes, target_frequency,
        calendar_availability_policy=calendar_availability_policy,
        calendar_kind=calendar_kind,
        policy_declared=policy_declared,
        week_last_trading_close=week_last_trading_close,
    )
    rows, means, excluded = [], [], []
    group_schedule = []
    has_calendar = "is_trading_day" in mapping
    trading_dates = (mapping.index[mapping.is_trading_day] if has_calendar else
                     mapping.index[mapping.index.dayofweek < 5])
    trading_dates = trading_dates.intersection(levels.index)
    signal_calendar = mapping.index[mapping.is_trading_day] if has_calendar else mapping.index[mapping.index.dayofweek < 5]
    conservative_decisions = (calendar_availability_policy == CAUSAL_CLOSE_POLICY
                              and calendar_kind in {"quote_derived", "unknown"})
    for position, (week_id, bucket) in enumerate(groups):
        if monthly:
            start = pd.Period(week_id, freq="M").start_time
            end = start + pd.Timedelta(days=14)
        else:
            start, end = bucket.index.min(), bucket.index.max()
        reason = None
        expected = bucket.index[bucket.is_trading_day] if has_calendar else pd.bdate_range(start, end)
        dates = levels.index.intersection(bucket.index)
        prior = signal_calendar[signal_calendar < start]
        decision = ((start.normalize().replace(day=15) if natural_month_trigger
                     else _nominal_month_decision(start)) if monthly_change and conservative_decisions
                    else _nominal_previous_month_end_decision(start) if monthly and conservative_decisions
                    else _nominal_week_decision(start) if not monthly and conservative_decisions
                    else None)
        # 保留计划信号日和目标实现日，即使该期因数据缺口被排除，覆盖率也不会虚高。
        if monthly_change and week_last_trading_close:
            planned_signal = start.normalize().replace(day=15)
        elif decision is not None:
            planned_signal = decision
        elif monthly_change:
            mid_period_dates = bucket.index[bucket.index.day <= 15]
            planned_signal = (dates[-1] if len(dates) else
                              mid_period_dates[-1] if len(mid_period_dates) else None)
        else:
            planned_signal = prior[-1] if len(prior) else None
        scheduled_target = expected[-1] if len(expected) else None
        group_schedule.append({"period_id": str(week_id), "signal_date": planned_signal,
                               "predict_date": start.normalize().replace(day=15) if monthly_change and week_last_trading_close else None,
                               "trigger_date": start.normalize().replace(day=15) if monthly_change and week_last_trading_close else None,
                               "realization_date": end, "target_date": scheduled_target,
                               "label_available_at": end})
        if decision is not None and levels.index.max() < decision:
            reason = "decision_date_after_source_cutoff"
        if not monthly and conservative_decisions and week_last_trading_close and has_calendar and len(prior):
            nominal_friday = _nominal_week_decision(start)
            if (prior[-1] < nominal_friday
                    and len(levels.index.intersection(mapping.index[
                        (mapping.index > prior[-1]) & (mapping.index <= nominal_friday)
                        & ~mapping["is_trading_day"]
                    ]))):
                reason = "calendar_source_conflict"
        if not monthly and position in {0, len(groups) - 1}:
            reason = "unproven_mapping_boundary"
        elif start < levels.index.min() or end > levels.index.max():
            reason = "incomplete_daily_coverage"
        elif not monthly_change and not len(prior):
            reason = "no_prior_signal"
        elif not monthly_change and calendar_availability_policy == LEGACY_CLOSE_POLICY and (
                prior[-1] not in levels.index or levels.loc[prior[-1]].isna().any()):
            reason = "missing_signal_close"
        elif len((pd.date_range(start, end) if monthly else pd.bdate_range(start, end)).difference(bucket.index)):
            reason = "mapping_gap"
        elif len(expected.difference(levels.index)):
            reason = "missing_trading_dates" if has_calendar else "missing_weekdays_without_calendar"
        elif has_calendar and len(dates.difference(expected)):
            # Daily files may contain non-trading-day observations from other
            # instruments; target means must use the target trading calendar.
            dates = dates.intersection(expected)
        if reason is None and not len(dates):
            reason = "no_trading_observations"
        bucket_levels = levels.loc[dates]
        if reason is None and bucket_levels.isna().any().any():
            reason = "missing_target_closes"
        if reason:
            excluded.append({"week_id": week_id, "reason": reason})
            continue
        if monthly_change:
            signal_close = dates[-1]
            signal = (start.normalize().replace(day=15) if week_last_trading_close
                      else decision if decision is not None else signal_close)
        elif calendar_availability_policy == LEGACY_CLOSE_POLICY or not conservative_decisions:
            signal_close = prior[-1]
            signal = signal_close
        else:
            prior = prior[prior <= decision]
            if not len(prior):
                excluded.append({"week_id": week_id, "reason": "missing_signal_close"})
                continue
            signal_close = prior[-1]
            if signal_close not in levels.index or levels.loc[signal_close].isna().any():
                excluded.append({"week_id": week_id, "reason": "missing_signal_close"})
                continue
            signal = decision
        rows.append({
            "signal_date": signal,
            "signal_close_date": signal_close,
            **({"predict_date": start.normalize().replace(day=15),
                "trigger_date": start.normalize().replace(day=15)}
               if monthly_change and week_last_trading_close else {}),
            "week_id": week_id,
            "period_start": start,
            "period_end": end,
            # Conservative: do not mark a holiday/weekend-ended bucket as
            # available before its full mapped period has elapsed.
            "realization_date": end,
            "label_available_at": end,
            "observation_count": len(dates),
            "target_date": dates[-1] if definition != "raw_arithmetic_mean_of_bucket_trading_closes" else end,
            **{f"{tenor}_count": int(bucket_levels[tenor].count()) for tenor in levels},
        })
        label = bucket_levels.mean(axis=0) if definition == "raw_arithmetic_mean_of_bucket_trading_closes" else bucket_levels.iloc[-1]
        if definition == "weekly_close_change":
            label = levels.loc[signal_close] - label
        means.append(label.to_dict())
    if monthly_change:
        paired_rows, changes = [], []
        for current, following, current_close, following_close in zip(rows, rows[1:], means, means[1:]):
            if pd.Period(following["week_id"], freq="M") != pd.Period(current["week_id"], freq="M") + 1:
                continue
            paired_rows.append({**following, "signal_date": current["signal_date"],
                                "signal_close_date": current["signal_close_date"],
                                **({"predict_date": current["predict_date"],
                                    "trigger_date": current["trigger_date"]}
                                   if week_last_trading_close else {}),
                                "signal_month_id": current["week_id"], "month_id": following["week_id"]})
            changes.append({tenor: current_close[tenor] - following_close[tenor] for tenor in levels})
        rows, means = paired_rows, changes
        scheduled_observations = []
        for previous, following in zip(group_schedule, group_schedule[1:]):
            if pd.Period(following["period_id"], freq="M") != pd.Period(previous["period_id"], freq="M") + 1:
                continue
            scheduled_observations.append({
                "signal_date": previous["signal_date"],
                "predict_date": previous["predict_date"],
                "trigger_date": previous["trigger_date"],
                "realization_date": following["realization_date"],
                "target_date": following["target_date"],
                "label_available_at": following["label_available_at"],
            })
    else:
        scheduled_observations = [
            {"signal_date": item["signal_date"], "realization_date": item["realization_date"],
             "target_date": item["target_date"],
             "label_available_at": item["label_available_at"]}
            for item in group_schedule
        ]
    columns = ["week_id", "period_start", "period_end", "realization_date",
               "label_available_at", "target_date", "observation_count"]
    if rows:
        samples = pd.DataFrame(rows).set_index("signal_date")
    else:
        samples = pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], name="signal_date"))
    if samples.index.has_duplicates:
        raise ValueError("Multiple weekly labels would share a signal date")
    targets = pd.DataFrame(means, index=samples.index, columns=levels.columns, dtype=float)
    feature_metadata = dict(dataset.feature_metadata)
    for frame in frequency_frames.values():
        feature_metadata.update(frame.metadata)
    mining_input_audit = {
        **dataset.mining_input_audit,
        "policy": "periodic_research_inputs_unverified_source_v1",
        "source_pit_certified": False,
        "period_tables_pit_verified": False,
        "reason": "Flat daily/weekly/monthly sources are not independently certified historical vintages",
    }
    data_dir = Path(config.data["data_dir"])
    if not data_dir.is_absolute():
        data_dir = project_path.parent / data_dir
    daily_path = data_dir / config.data.get("daily_file", "daily_output.csv")
    metadata = {
        "target_frequency": "monthly" if monthly else "weekly",
        "target_definition": definition,
        "target_kind": {"weekly_close": "weekly_close_level", "weekly_close_change": "weekly_close_change", "monthly_mid_close": "monthly_mid_close_level", "monthly_mid_close_change": "monthly_mid_close_change"}.get(definition, "weekly_mean_level"),
        "target_units": "percentage_points",
        "target_sign": "signal_close_minus_target_close" if definition in {"weekly_close_change", "monthly_mid_close_change"} else "yield_level",
        "baseline_definition": "zero_change" if definition in {"weekly_close_change", "monthly_mid_close_change"} else "known_signal_close",
        "signal_alignment": "current_month_mid_close_after_close" if monthly_change else "last_daily_close_strictly_before_calendar_month_start" if monthly else "last_daily_close_strictly_before_bucket_start",
        "nontrading_target_policy": "previous_trading_close",
        "label_available_policy": "after_next_month_mid_period_end" if monthly_change else "after_period_end",
        "last_complete_period": samples.period_end.max().isoformat() if len(samples) else None,
        "period_sample_count": len(samples),
        "mapping_path": str(mapping_path),
        "mapping_sha256": hashlib.sha256(mapping_path.read_bytes()).hexdigest(),
        "daily_path": str(daily_path.resolve()),
        "daily_sha256": hashlib.sha256(daily_path.read_bytes()).hexdigest(),
        "mapping_date_count": len(mapping),
        "daily_row_count": len(levels),
        "daily_first_date": levels.index.min().isoformat(),
        "daily_last_date": levels.index.max().isoformat(),
        "weekly_first_signal_date": samples.index.min().isoformat() if len(samples) else None,
        "weekly_last_signal_date": samples.index.max().isoformat() if len(samples) else None,
        "weekly_sample_count": len(samples),
        # 记录研究日历中应有的信号/实现期；挖掘层按数据末日和split统计覆盖率。
        "scheduled_observations": [
            {"signal_date": (pd.Timestamp(item["signal_date"]).isoformat()
                             if item["signal_date"] is not None else None),
             **({"predict_date": pd.Timestamp(item["predict_date"]).isoformat(),
                 "trigger_date": pd.Timestamp(item["trigger_date"]).isoformat()}
                if item.get("predict_date") is not None else {}),
             "realization_date": pd.Timestamp(item["realization_date"]).isoformat(),
             "target_date": (pd.Timestamp(item["target_date"]).isoformat()
                             if item["target_date"] is not None else None),
             "label_available_at": (pd.Timestamp(item["label_available_at"]).isoformat()
                                    if item["label_available_at"] is not None else None)}
            for item in scheduled_observations
        ],
        "has_trading_calendar": has_calendar,
        "excluded_buckets": excluded,
        "target_columns": dict(dataset.target_codes),
        "frequency_features": frequency_summary,
    }
    if raw.get("signal_comparison") is not None:
        metadata["signal_comparison"] = raw["signal_comparison"]
    for frequency in ("weekly", "monthly"):
        if config.data.get(f"use_{frequency}", False):
            path = data_dir / config.data[f"{frequency}_file"]
            metadata[f"{frequency}_path"] = str(path.resolve())
            metadata[f"{frequency}_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if policy_declared:
        metadata["calendar_availability_policy"] = calendar_availability_policy
        metadata["calendar_kind"] = calendar_kind
        metadata["calendar_availability_source"] = "project_config"
        if calendar_availability_policy == CAUSAL_CLOSE_POLICY:
            if conservative_decisions:
                metadata["signal_alignment"] = (
                    "fixed_month_mid_decision_with_actual_signal_close" if monthly_change
                    else "previous_month_nominal_last_weekday_with_actual_signal_close" if monthly
                    else "previous_nominal_friday_with_actual_signal_close"
                )
            else:
                metadata["signal_alignment"] = (
                    "planned_current_month_mid_close" if monthly_change
                    else "planned_previous_month_close_before_target_month" if monthly
                    else "planned_previous_bucket_close"
                )
            metadata["signal_close_date_policy"] = (
                "last_calendar_quote_at_or_before_decision; missing_close_excludes_sample"
                if conservative_decisions else "last_planned_calendar_quote; missing_close_excludes_sample"
            )
    if len(samples):
        close_dates = pd.DatetimeIndex(pd.to_datetime(samples["signal_close_date"]))
        baseline = levels.reindex(close_dates).copy()
        baseline.index = samples.index
    else:
        baseline = levels.iloc[:0].copy()
        baseline.index = samples.index
    return WeeklyDataset(feature_frame, targets, samples, metadata,
                         baseline, frequency_frames,
                         dict(dataset.target_codes), trading_dates,
                         feature_metadata, mining_input_audit)
