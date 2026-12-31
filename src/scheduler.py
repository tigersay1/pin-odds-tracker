from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable, List, Optional, Tuple, Union

from .config import AppConfig, UTC, is_in_report_window, parse_iso_utc


def is_night_stats_only(
    dt_msk: datetime, night_start_hour: int = 3, day_start_hour: int = 9
) -> bool:
    """Return True during overnight stats-only hours [night_start_hour, day_start_hour)."""
    return is_in_report_window(dt_msk, night_start_hour, day_start_hour)


def compute_poll_interval_minutes(
    dt_msk: datetime,
    upcoming_start_times_utc: List[str],
    config: AppConfig,
) -> int:
    """
    Adaptive polling cadence:
    - Night mode (03:00..08:59 MSK): strictly hourly (poll_interval_default_min) for stats only.
    - Daytime/evening:
        * soonest upcoming event <= 60 min away -> poll_interval_1h_min (15 min)
        * soonest upcoming event <= 180 min away -> poll_interval_3h_min (30 min)
        * otherwise -> poll_interval_default_min (60 min)
    """
    if is_night_stats_only(dt_msk, config.night_start_hour_msk, config.poll_start_hour_msk):
        return config.poll_interval_default_min

    now_utc_dt = dt_msk.astimezone(UTC)
    min_delta_min: Optional[float] = None
    for iso_ts in upcoming_start_times_utc:
        try:
            start_dt = parse_iso_utc(iso_ts)
        except Exception:
            continue
        delta_min = (start_dt - now_utc_dt).total_seconds() / 60.0
        if delta_min <= 0:
            continue
        if min_delta_min is None or delta_min < min_delta_min:
            min_delta_min = delta_min

    if min_delta_min is not None:
        if min_delta_min <= 60.0:
            return config.poll_interval_1h_min
        if min_delta_min <= 180.0:
            return config.poll_interval_3h_min

    return config.poll_interval_default_min


def should_poll_now(
    dt_msk: datetime,
    last_poll_utc: Optional[str],
    upcoming_start_times_utc: List[str],
    config: AppConfig,
) -> Tuple[bool, int]:
    """Return (should_poll, active_interval_minutes) with cron-jitter tolerance."""
    interval_min = compute_poll_interval_minutes(dt_msk, upcoming_start_times_utc, config)
    if not last_poll_utc:
        return True, interval_min
    try:
        last_dt = parse_iso_utc(last_poll_utc)
    except Exception:
        return True, interval_min
    elapsed_min = (dt_msk.astimezone(UTC) - last_dt).total_seconds() / 60.0
    tolerance = 2.0 if interval_min <= 20 else 3.0
    return (elapsed_min >= max(1.0, interval_min - tolerance)), interval_min


def should_send_hourly_report_now(
    dt_msk: datetime,
    config: AppConfig,
    has_slot: Union[bool, Callable[[str], bool]],
) -> Tuple[bool, str]:
    """
    Return (should_send, slot_key) for the hourly chart report (19:55..02:55 MSK).
    Accepts either a bool (current slot sent?) or a callable `has_slot(slot_key)`.
    When a callable is passed, also catches up the previous hour's missed report
    during minutes :00..:25 (for GitHub Actions cron jitter).
    """
    curr_slot = dt_msk.strftime("%Y-%m-%d_%H")
    check_fn: Callable[[str], bool] = (
        has_slot if callable(has_slot) else (lambda sk: bool(has_slot) if sk == curr_slot else True)
    )

    if is_in_report_window(dt_msk, config.report_start_hour_msk, config.report_end_hour_msk):
        if dt_msk.minute >= max(0, config.report_start_minute_msk - 2):
            if not check_fn(curr_slot):
                return True, curr_slot

    if callable(has_slot) and dt_msk.minute <= 25:
        prev_dt = dt_msk - timedelta(hours=1)
        if is_in_report_window(prev_dt, config.report_start_hour_msk, config.report_end_hour_msk):
            prev_slot = prev_dt.strftime("%Y-%m-%d_%H")
            if not check_fn(prev_slot):
                return True, prev_slot

    return False, curr_slot


def should_send_daily_stats_now(
    dt_msk: datetime,
    config: AppConfig,
    slot_already_sent: bool,
) -> Tuple[bool, str]:
    """
    Return (should_send, slot_key) for the morning hypothesis stats email at 09:55 MSK,
    with a catch-up window through 11:59 MSK in case the PC was asleep at 09:55.
    """
    slot_key = "stats_" + dt_msk.strftime("%Y-%m-%d")
    if slot_already_sent:
        return False, slot_key
    target_h = config.daily_stats_hour_msk
    target_m = config.daily_stats_minute_msk
    in_primary = dt_msk.hour == target_h and dt_msk.minute >= max(0, target_m - 2)
    in_catchup = target_h < dt_msk.hour < target_h + 3
    return (in_primary or in_catchup), slot_key
