from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

MSK = timezone(timedelta(hours=3))
UTC = timezone.utc

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def now_utc() -> datetime:
    return datetime.now(UTC)


def now_msk() -> datetime:
    return datetime.now(MSK)


def to_iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def is_in_report_window(dt_msk: datetime, start_hour: int, end_hour: int) -> bool:
    """Return True if dt_msk.hour falls inside [start_hour, end_hour), wrapping past midnight."""
    hour = dt_msk.hour
    if start_hour == end_hour:
        return True
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


@dataclass
class AppConfig:
    pinnfeed_key_file: str = "key.txt"
    db_path: str = "data/odds_tracker.db"
    reports_dir: str = "reports"
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_use_ssl: bool = True
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = ""
    email_to: str = ""
    poll_start_hour_msk: int = 9
    night_start_hour_msk: int = 3
    poll_interval_default_min: int = 60
    poll_interval_3h_min: int = 30
    poll_interval_1h_min: int = 15
    report_start_hour_msk: int = 19
    report_start_minute_msk: int = 55
    report_end_hour_msk: int = 3
    daily_stats_hour_msk: int = 9
    daily_stats_minute_msk: int = 55
    daily_stats_min_drop: float = 0.05
    log_file: str = "data/tracker.log"
    chainlink_window_hours: int = 36
    apply_chainlink_board_filter: bool = True
    charts_per_sheet: int = 4
    include_unmatched_in_summary: bool = False
    base_dir: Path = PROJECT_ROOT

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (self.base_dir / p)

    @property
    def db_file(self) -> Path:
        return self.resolve_path(self.db_path)

    @property
    def reports_path(self) -> Path:
        return self.resolve_path(self.reports_dir)

    @property
    def key_file(self) -> Path:
        return self.resolve_path(self.pinnfeed_key_file)

    @property
    def email_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password and self.email_to)


def load_config(config_path: str = "config.json") -> AppConfig:
    path = Path(config_path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    data: Dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)

    env_smtp_host = os.environ.get("SMTP_HOST", "").strip()
    env_smtp_port = os.environ.get("SMTP_PORT", "").strip()
    env_smtp_user = os.environ.get("SMTP_USER", "").strip()
    env_smtp_password = os.environ.get("SMTP_PASSWORD", "").strip()
    env_email_from = os.environ.get("EMAIL_FROM", "").strip()
    env_email_to = os.environ.get("EMAIL_TO", "").strip()

    smtp_port = int(env_smtp_port) if env_smtp_port else int(data.get("smtp_port", 465))
    smtp_user = env_smtp_user or str(data.get("smtp_user", "")).strip()
    email_from = env_email_from or str(data.get("email_from", "")).strip() or smtp_user

    return AppConfig(
        pinnfeed_key_file=str(data.get("pinnfeed_key_file", "key.txt")),
        db_path=str(data.get("db_path", "data/odds_tracker.db")),
        reports_dir=str(data.get("reports_dir", "reports")),
        smtp_host=env_smtp_host or str(data.get("smtp_host", "")).strip(),
        smtp_port=smtp_port,
        smtp_use_ssl=bool(data.get("smtp_use_ssl", smtp_port == 465)),
        smtp_user=smtp_user,
        smtp_password=env_smtp_password or str(data.get("smtp_password", "")).strip(),
        email_from=email_from,
        email_to=env_email_to or str(data.get("email_to", "")).strip(),
        poll_start_hour_msk=int(data.get("poll_start_hour_msk", 9)),
        night_start_hour_msk=int(data.get("night_start_hour_msk", 3)),
        poll_interval_default_min=max(5, int(data.get("poll_interval_default_min", 60))),
        poll_interval_3h_min=max(5, int(data.get("poll_interval_3h_min", 30))),
        poll_interval_1h_min=max(5, int(data.get("poll_interval_1h_min", 15))),
        report_start_hour_msk=int(data.get("report_start_hour_msk", 19)),
        report_start_minute_msk=int(data.get("report_start_minute_msk", 55)),
        report_end_hour_msk=int(data.get("report_end_hour_msk", 3)),
        daily_stats_hour_msk=int(data.get("daily_stats_hour_msk", 9)),
        daily_stats_minute_msk=int(data.get("daily_stats_minute_msk", 55)),
        daily_stats_min_drop=float(data.get("daily_stats_min_drop", 0.05)),
        log_file=str(data.get("log_file", "data/tracker.log")),
        chainlink_window_hours=int(data.get("chainlink_window_hours", 36)),
        apply_chainlink_board_filter=bool(data.get("apply_chainlink_board_filter", True)),
        charts_per_sheet=max(1, int(data.get("charts_per_sheet", 4))),
        include_unmatched_in_summary=bool(data.get("include_unmatched_in_summary", False)),
        base_dir=path.parent.resolve(),
    )


def load_pinnfeed_key(config: AppConfig) -> str:
    env_key = os.environ.get("PINNFEED_KEY", "").strip()
    if env_key:
        return env_key
    key_path = config.key_file
    if not key_path.exists():
        raise FileNotFoundError(
            "PinnFeed API key file not found at {}. Set PINNFEED_KEY env var or create key.txt.".format(
                key_path
            )
        )
    key = key_path.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError("PinnFeed API key file {} is empty.".format(key_path))
    return key
