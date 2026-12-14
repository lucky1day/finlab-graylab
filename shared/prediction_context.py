from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re
from typing import Any
from zoneinfo import ZoneInfo

from shared.period_average_buckets import bucket_for_anchor, target_pointer
from shared.task_specs import WEEKLY_TASK_TYPES


# 周收、月中收与生产（Mac mini）对齐的时点：周收周日 23:15、月中收 16 日 23:15（predict_date 记 15 日）。
# 按特征期生效：特征周起点不早于下列日期的周、不早于下列月份的月中收按新时点运行，此前已发布的历史保持原口径。
PRODUCTION_ALIGNED_WEEKLY_FROM_FEATURE_DATE = "2026-12-14"
PRODUCTION_ALIGNED_MONTHLY_FROM_MONTH = "2026-12"
PRODUCTION_DATA_CUTOFF_CLOCK = time(23, 15)
SHANGHAI = ZoneInfo("Asia/Shanghai")
_GENERATION_ID_PATTERN = re.compile(r"full-(\d{8}-\d{6})-[0-9a-f]+")

WEEKLY_TARGET_RULE = "next_week_last_trading_day_vs_current_week_last_trading_day"
WEEKLY_AVERAGE_TARGET_RULE = "next_week_average_yield_vs_current_week_average_yield"
MONTHLY_TARGET_RULE = "next_month_observation_yield_vs_feature_month_observation_yield"
LIVE_PREDICTION_PHASES = frozenset({"gap_fill", "scheduled_live"})


@dataclass(frozen=True)
class DailyLiveContext:
    feature_date: str
    target_date: str


@dataclass(frozen=True)
class WeeklyLiveContext:
    feature_date: str
    feature_week_id: int
    target_week_id: int
    target_date: str
    target_rule: str = WEEKLY_TARGET_RULE


@dataclass(frozen=True)
class MonthlyLiveContext:
    trigger_date: str
    scheduled_trigger_date: str
    db_rdate: str
    feature_date: str
    feature_month_id: str
    target_month_id: str
    target_date: str
    target_rule: str = MONTHLY_TARGET_RULE


@dataclass(frozen=True)
class PeriodAverageLiveContext:
    """周期均值 live Request 的锚点与目标周期指针。"""

    feature_date: str
    target_date: str


def build_daily_live_context(calendar: Any, predict_date: str, *, horizon: int) -> DailyLiveContext:
    """实盘日频语义：predict_date=T+1，feature_date=T，target_date=T+horizon。"""
    feature_date = calendar.previous_trading_day(predict_date)
    target_date = calendar.nth_trading_day_after(feature_date, int(horizon))
    return DailyLiveContext(feature_date=str(feature_date), target_date=str(target_date))


def weekly_signal_date_for_feature(feature_date: str) -> str:
    """特征周的信号日：对齐生产前为该周周六，对齐生产后为该周周日。

    按特征周切换而不是按触发日切换，切换周不会同时出现周六、周日两个信号日，
    已发布历史的 predict_date 也保持原口径。
    """
    feature = date.fromisoformat(str(feature_date)[:10])
    weekday = 6 if feature.isoformat() >= PRODUCTION_ALIGNED_WEEKLY_FROM_FEATURE_DATE else 5
    return (feature + timedelta(days=weekday - feature.weekday())).isoformat()


def is_weekly_signal_date(calendar: Any, predict_date: str) -> bool:
    """触发日是否真的关闭了一个新的 feature 周。

    周频由特征周的信号日触发（见 ``weekly_signal_date_for_feature``）。整周无交易日时
    （春节、国庆长假），相邻两个信号日的 ``previous_trading_day`` 相同，会推导出同一
    ``feature_date`` / ``target_date``——也就是同一业务键。``t_scheme_predictions``
    的唯一键正是该业务键，因此只有第一个信号日是真实信号日；把后一个也算成到期会
    产生永远补不上的缺口。

    判据：触发日之前最近的交易日必须落在刚结束的这一周内，且触发日正是该特征周的信号日。
    """
    day = date.fromisoformat(str(predict_date)[:10])
    if day.weekday() not in (5, 6):
        return False
    try:
        feature_date = str(calendar.previous_trading_day(day.isoformat()))[:10]
    except ValueError:
        return False
    return (
        date.fromisoformat(feature_date) > day - timedelta(days=7)
        and weekly_signal_date_for_feature(feature_date) == day.isoformat()
    )


def is_production_aligned_monthly(predict_date: str) -> bool:
    """月中收该期是否按生产时点（16 日 23:15 截止、predict_date 记 15 日）运行。"""
    return str(predict_date)[:7] >= PRODUCTION_ALIGNED_MONTHLY_FROM_MONTH


def data_refresh_date_for(task_type: str, predict_date: str) -> str:
    """该期实盘读取的 DataBridge refresh_date（数据截止时刻所在的宿主日）。

    对齐生产后的月中收在次日（16 日）23:15 截止，其余任务都在 predict_date 当天。
    """
    normalized = str(predict_date)[:10]
    if task_type == "monthly" and is_production_aligned_monthly(normalized):
        return (date.fromisoformat(normalized) + timedelta(days=1)).isoformat()
    return normalized


def production_aligned_cutoff_at(task_type: str, predict_date: str) -> datetime | None:
    """对齐生产的周收、月中收该期最早可读数据的时刻；其他任务或切换前的期返回 None。"""
    normalized = str(predict_date)[:10]
    if task_type in WEEKLY_TASK_TYPES:
        day = date.fromisoformat(normalized)
        if day.weekday() != 6:
            return None
    elif task_type == "monthly":
        if not is_production_aligned_monthly(normalized):
            return None
    else:
        return None
    return datetime.combine(
        date.fromisoformat(data_refresh_date_for(task_type, normalized)),
        PRODUCTION_DATA_CUTOFF_CLOCK,
        tzinfo=SHANGHAI,
    )


def generation_published_at(generation_id: str | None) -> datetime | None:
    """从 DataBridge generation_id（``full-YYYYMMDD-HHMMSS-<digest>``）解析发布时刻；无法解析返回 None。"""
    match = _GENERATION_ID_PATTERN.fullmatch(str(generation_id or ""))
    if match is None:
        return None
    return datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=SHANGHAI)


def generation_satisfies_cutoff(generation_id: str | None, cutoff_at: datetime | None) -> bool:
    """generation 是否在该期数据截止时刻之后发布；无截止要求时恒为真，无法解析时 fail-closed。"""
    if cutoff_at is None:
        return True
    published = generation_published_at(generation_id)
    return published is not None and published >= cutoff_at


def build_weekly_live_context(calendar: Any, predict_date: str) -> WeeklyLiveContext:
    """实盘周频语义：用 predict_date 前一交易日定位 feature week，再取下一实际周 target。"""
    feature_date = calendar.previous_trading_day(predict_date)
    feature_week_id = calendar.week_id_for_date(feature_date)
    if feature_week_id is None:
        raise ValueError(f"无法从 DB 日历解析 feature_date={feature_date} 的 week_id")
    try:
        return _weekly_live_context_from_feature_week(calendar, str(feature_date), int(feature_week_id))
    except ValueError:
        fallback = _fallback_weekly_live_context_from_predict_week(
            calendar,
            predict_date,
            primary_feature_week_id=int(feature_week_id),
        )
        if fallback is not None:
            return fallback
        raise


def _weekly_live_context_from_feature_week(
    calendar: Any,
    feature_date: str,
    feature_week_id: int,
) -> WeeklyLiveContext:
    target_week_id = next_calendar_week_id(calendar, int(feature_week_id))
    target_date = calendar.week_id_to_last_trading_day(target_week_id)
    return WeeklyLiveContext(
        feature_date=str(feature_date),
        feature_week_id=int(feature_week_id),
        target_week_id=int(target_week_id),
        target_date=str(target_date),
    )


def _fallback_weekly_live_context_from_predict_week(
    calendar: Any,
    predict_date: str,
    *,
    primary_feature_week_id: int,
) -> WeeklyLiveContext | None:
    """源周历提前切周时，回退到触发日所在源周的完整输入周。"""
    predict_week_id = calendar.week_id_for_date(str(predict_date)[:10])
    if predict_week_id is None or int(predict_week_id) == int(primary_feature_week_id):
        return None
    try:
        feature_date = str(calendar.week_id_to_last_trading_day(int(predict_week_id)))[:10]
    except ValueError:
        return None
    if feature_date >= str(predict_date)[:10]:
        return None
    try:
        return _weekly_live_context_from_feature_week(calendar, feature_date, int(predict_week_id))
    except ValueError:
        return None


def build_monthly_live_context(calendar: Any, predict_date: str) -> MonthlyLiveContext:
    """月频 source 语义：自然月 15 日触发，输入截止到 15 日及以前最近交易日。"""
    scheduled = date.fromisoformat(str(predict_date)[:10])
    trigger = date(scheduled.year, scheduled.month, 15)
    if scheduled != trigger:
        raise ValueError(
            f"monthly predict_date must be natural month 15 {trigger.isoformat()}, got {scheduled.isoformat()}"
        )
    _require_anchor_coverage(calendar, trigger, label="feature")
    feature_date = _last_trading_day_on_or_before(calendar, trigger)
    target_anchor = _add_month(trigger)
    _require_anchor_coverage(calendar, target_anchor, label="target")
    target_date = _last_trading_day_on_or_before(calendar, target_anchor)
    # 日历未覆盖某个锚点时 previous_trading_day 会静默回退到日历末端，产出
    # target_month_id 与 target_date 不属同一月的组合。月频语义要求两个日期都
    # 落在各自声明的月内，这里对该不变量 fail-closed。
    _require_anchor_month(feature_date, trigger, label="feature")
    _require_anchor_month(target_date, target_anchor, label="target")
    return MonthlyLiveContext(
        trigger_date=trigger.isoformat(),
        scheduled_trigger_date=trigger.isoformat(),
        db_rdate=trigger.isoformat(),
        feature_date=feature_date,
        feature_month_id=trigger.strftime("%Y-%m"),
        target_month_id=target_anchor.strftime("%Y-%m"),
        target_date=target_date,
    )


def build_period_average_live_context(
    calendar: Any,
    predict_date: str,
    *,
    task_type: str,
) -> PeriodAverageLiveContext:
    """周期均值实盘语义：锚点日收盘发信号，目标日为后一自然日指针。"""
    try:
        rows = calendar.period_calendar_rows()
    except AttributeError as exc:
        raise ValueError("calendar does not expose period calendar rows") from exc
    bucket = bucket_for_anchor(task_type, predict_date, rows)
    feature_date = bucket.anchor_date
    return PeriodAverageLiveContext(
        feature_date=feature_date,
        target_date=target_pointer(feature_date),
    )


def next_calendar_week_id(calendar: Any, feature_week_id: int) -> int:
    """从 DB 日历读取 feature_week_id 后的下一实际 week_id。"""
    feature_date = calendar.week_id_to_last_trading_day(int(feature_week_id))
    for day in calendar.next_trading_days(feature_date, 15):
        next_week = calendar.week_id_for_date(day)
        if next_week is not None and int(next_week) != int(feature_week_id):
            return int(next_week)
    raise ValueError(f"无法在 DB 日历中找到 week_id={feature_week_id} 的下一周")


def _require_anchor_month(resolved: str, anchor: date, *, label: str) -> None:
    month_id = anchor.strftime("%Y-%m")
    if not resolved.startswith(month_id):
        raise ValueError(
            f"monthly {label} anchor {anchor.isoformat()} resolved to {resolved}, "
            f"outside month {month_id}; trade calendar does not cover it"
        )


def _require_anchor_coverage(calendar: Any, anchor: date, *, label: str) -> None:
    if not calendar.covers(anchor.isoformat()):
        raise ValueError(
            f"monthly {label} anchor {anchor.isoformat()} is not covered by "
            "trade calendar"
        )


def _last_trading_day_on_or_before(calendar: Any, value: date) -> str:
    day = value.isoformat()
    if calendar.is_trading_day(day):
        return day
    return str(calendar.previous_trading_day(day))[:10]


def _add_month(value: date) -> date:
    if value.month == 12:
        return date(value.year + 1, 1, value.day)
    return date(value.year, value.month + 1, value.day)
