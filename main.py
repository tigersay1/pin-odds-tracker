from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.chainlink import fetch_active_matchups, summarize_upcoming_sports
from src.charts import build_text_summary, generate_report_charts, save_report_artifacts
from src.config import (
    AppConfig,
    load_config,
    load_pinnfeed_key,
    now_msk,
    now_utc,
    parse_iso_utc,
    to_iso_utc,
)
from src.db import Database
from src.mailer import (
    build_email_subject,
    build_html_report,
    build_stats_email_subject,
    build_stats_html_report,
    format_sport_forecast_text,
    generate_inline_cids,
    send_email_report,
    send_stats_email,
    send_test_email,
)
from src.matcher import match_chainlink_to_pinnfeed
from src.metrics import EventMovement, compute_event_movement, sort_movements
from src.pinnfeed import PinnFeedClient, PinnFeedError, extract_full_game_market
from src.results import resolve_pending_events
from src.scheduler import (
    should_poll_now,
    should_send_daily_stats_now,
    should_send_hourly_report_now,
)
from src.stats import has_meaningful_move, run_stats_from_db

logger = logging.getLogger("odds_tracker")


def _setup_logging(verbose: bool = False, log_file: Optional[Path] = None) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    if sys.stderr is not None:
        stream_h = logging.StreamHandler(sys.stderr)
        stream_h.setFormatter(fmt)
        root.addHandler(stream_h)

    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            file_h = RotatingFileHandler(
                str(log_file), maxBytes=2_000_000, backupCount=3, encoding="utf-8"
            )
            file_h.setFormatter(fmt)
            root.addHandler(file_h)
        except Exception:
            pass


def _make_pinnfeed(config: AppConfig) -> PinnFeedClient:
    key = load_pinnfeed_key(config)
    return PinnFeedClient(key)


def cmd_status(config: AppConfig) -> int:
    pf = _make_pinnfeed(config)
    account = pf.get_account()
    sports = pf.get_sports()
    in_plan = [s for s in sports if s.get("inPlan")]

    print("=== PinnFeed Account ===")
    print("Plan: {}".format(account.get("plan")))
    limits = account.get("limits") or {}
    usage = account.get("usage") or {}
    print("Rate limit: {} req/s, {} req/day, delay {}s".format(
        limits.get("ratePerSec"), limits.get("perDay"), limits.get("delayedSeconds")
    ))
    print("Main markets only: {}, History: {}, WS: {}".format(
        limits.get("mainMarketsOnly"), limits.get("history"), limits.get("wsConnections")
    ))
    print("Usage today: {} / {}".format(usage.get("restRequestsToday"), limits.get("perDay")))
    if pf.last_remaining is not None:
        print("Remaining quota (header): {}".format(pf.last_remaining))
    print("In-plan sports:")
    for s in in_plan:
        print("  - {} (id={}, prematch={}, live={})".format(
            s.get("slug"), s.get("id"), s.get("prematch"), s.get("live")
        ))

    with Database(config.db_file) as db:
        summary = db.get_db_summary()
        print("\n=== Local Database ({}) ===".format(config.db_file))
        print("Events: {} total | {} matched | {} completed".format(
            summary["total_events"], summary["matched_events"], summary["completed_events"]
        ))
        print("Snapshots: {} | Polls: {} | Reports: {}".format(
            summary["total_snapshots"], summary["total_polls"], summary["total_reports"]
        ))
        if summary["last_poll"]:
            lp = summary["last_poll"]
            print("Last poll: {} | sports={} | active={} | matched={} | saved={}".format(
                lp["polled_at_utc"], lp["sports_queried"], lp["chainlink_active_count"],
                lp["matched_count"], lp["snapshots_saved"]
            ))

    if config.email_configured:
        print(
            "\nEmail configured: YES (host={}:{}, to={})".format(
                config.smtp_host, config.smtp_port, config.email_to
            )
        )
    else:
        print("\nEmail configured: NO (set SMTP settings in config.json or env)")
    return 0


def cmd_poll(config: AppConfig) -> int:
    polled_utc = to_iso_utc(now_utc())
    pf = _make_pinnfeed(config)
    with Database(config.db_file) as db:
        try:
            cl_events = fetch_active_matchups(
                window_hours=config.chainlink_window_hours,
                apply_board_filter=config.apply_chainlink_board_filter,
            )
            logger.info("Chainlink active matchups in window: %d", len(cl_events))
            for ev in cl_events:
                db.upsert_event(ev, seen_utc=polled_utc)

            in_plan_sports = pf.get_in_plan_sports()
            logger.info("PinnFeed in-plan sports: %s", ", ".join(in_plan_sports))

            cl_sports_present = sorted({ev["pinnfeed_sport"] for ev in cl_events if ev.get("pinnfeed_sport")})
            sports_to_fetch = [s for s in in_plan_sports if s in cl_sports_present]
            if not sports_to_fetch:
                logger.warning(
                    "No overlap between Chainlink sports (%s) and PinnFeed in-plan sports (%s).",
                    ", ".join(cl_sports_present) or "none",
                    ", ".join(in_plan_sports) or "none",
                )

            pinn_by_sport: Dict[str, List[Dict[str, Any]]] = {}
            pinn_as_of_by_sport: Dict[str, Optional[str]] = {}
            pinn_by_id: Dict[int, Dict[str, Any]] = {}
            for sport in sports_to_fetch:
                try:
                    data = pf.get_prematch_odds(sport)
                    evs = data["events"]
                    pinn_by_sport[sport] = evs
                    pinn_as_of_by_sport[sport] = data["asOf"]
                    for pe in evs:
                        pinn_by_id[int(pe["id"])] = pe
                    logger.info("Fetched %d PinnFeed prematch events for %s", len(evs), sport)
                except PinnFeedError as exc:
                    logger.error("PinnFeed error for %s: %s", sport, exc)

            # Collect all upcoming Chainlink events in fetched sports (both newly seen and previously stored)
            db_events_by_id: Dict[str, Dict[str, Any]] = {}
            for ev in cl_events:
                if ev.get("pinnfeed_sport") in sports_to_fetch:
                    db_events_by_id[ev["chainlink_id"]] = ev
            # Ensure we read back persisted fields (e.g., pinnfeed_event_id, pinnfeed_swapped)
            matched_count = 0
            snapshots_saved = 0
            for cl_id in list(db_events_by_id.keys()):
                row = db.conn.execute(
                    "SELECT * FROM events WHERE chainlink_id = ?", (cl_id,)
                ).fetchone()
                if row is None:
                    continue
                ev_row = dict(row)
                sport = ev_row["pinnfeed_sport"]

                pf_event: Optional[Dict[str, Any]] = None
                swapped = bool(ev_row.get("pinnfeed_swapped"))

                if ev_row.get("pinnfeed_event_id") is not None:
                    pf_event = pinn_by_id.get(int(ev_row["pinnfeed_event_id"]))

                if pf_event is None and ev_row.get("pinnfeed_event_id") is None:
                    match = match_chainlink_to_pinnfeed(ev_row, pinn_by_sport)
                    if match is not None:
                        pf_event, swapped, confidence = match
                        db.update_event_match(
                            cl_id,
                            int(pf_event["id"]),
                            str(pf_event.get("home") or ""),
                            str(pf_event.get("away") or ""),
                            swapped,
                            confidence,
                        )
                        logger.info(
                            "Matched [%s] %s <-> %s @ %s (swapped=%s, conf=%.2f)",
                            ev_row["league"],
                            ev_row["title"],
                            pf_event.get("away"),
                            pf_event.get("home"),
                            swapped,
                            confidence,
                        )

                if pf_event is None:
                    continue
                matched_count += 1

                mkt = extract_full_game_market(pf_event, ev_row["market_type"])
                if mkt is None:
                    logger.debug("No full-game %s market for %s", ev_row["market_type"], cl_id)
                    continue

                if swapped:
                    home_dec, away_dec = mkt["away_decimal"], mkt["home_decimal"]
                    home_fp, away_fp = mkt["away_fair_prob"], mkt["home_fair_prob"]
                    raw_line = mkt["pinnacle_line"]
                    pin_line = (
                        (0.0 if abs(raw_line) < 1e-9 else -raw_line)
                        if raw_line is not None
                        else None
                    )
                else:
                    home_dec, away_dec = mkt["home_decimal"], mkt["away_decimal"]
                    home_fp, away_fp = mkt["home_fair_prob"], mkt["away_fair_prob"]
                    pin_line = mkt["pinnacle_line"]

                cl_spread = ev_row.get("chainlink_spread")
                line_diff = (
                    (pin_line - float(cl_spread))
                    if (mkt["market_type"] == "spread" and pin_line is not None and cl_spread is not None)
                    else None
                )

                db.insert_snapshot(
                    {
                        "chainlink_id": cl_id,
                        "captured_at_utc": polled_utc,
                        "pinnfeed_as_of": pinn_as_of_by_sport.get(sport),
                        "market_type": mkt["market_type"],
                        "pinnacle_line": pin_line,
                        "chainlink_line": cl_spread,
                        "line_diff_from_chainlink": line_diff,
                        "home_decimal": home_dec,
                        "away_decimal": away_dec,
                        "draw_decimal": mkt["draw_decimal"],
                        "home_fair_prob": home_fp,
                        "away_fair_prob": away_fp,
                        "draw_fair_prob": mkt["draw_fair_prob"],
                        "margin": mkt["margin"],
                        "max_stake": mkt["max_stake"],
                        "market_updated_at": mkt["market_updated_at"],
                    }
                )
                snapshots_saved += 1

            db.log_poll(
                sports_queried=",".join(sports_to_fetch),
                chainlink_active_count=len(cl_events),
                matched_count=matched_count,
                snapshots_saved=snapshots_saved,
                pinnfeed_remaining=pf.last_remaining,
                polled_at_utc=polled_utc,
            )
            print(
                "Poll done: chainlink_active={}, sports_fetched=[{}], matched={}, snapshots_saved={}, remaining_quota={}".format(
                    len(cl_events),
                    ", ".join(sports_to_fetch),
                    matched_count,
                    snapshots_saved,
                    pf.last_remaining,
                )
            )
            return 0
        except Exception as exc:
            db.log_poll(
                sports_queried="",
                chainlink_active_count=0,
                matched_count=0,
                snapshots_saved=0,
                pinnfeed_remaining=pf.last_remaining,
                error=str(exc),
                polled_at_utc=polled_utc,
            )
            raise


def cmd_report(
    config: AppConfig,
    force: bool = False,
    no_email: bool = False,
    slot_key: Optional[str] = None,
) -> int:
    dt_msk = now_msk()
    report_slot = dt_msk.strftime("%Y-%m-%d_%H:%M")
    slot_hour_key = slot_key or dt_msk.strftime("%Y-%m-%d_%H")

    with Database(config.db_file) as db:
        if not force and db.has_report_slot(slot_hour_key):
            logger.info("Report slot %s already sent; skipping.", slot_hour_key)
            return 0

        try:
            fresh_cl = fetch_active_matchups(
                window_hours=config.chainlink_window_hours,
                apply_board_filter=config.apply_chainlink_board_filter,
            )
            seen_utc = to_iso_utc(now_utc())
            for ev in fresh_cl:
                db.upsert_event(ev, seen_utc=seen_utc)
            logger.info("Refreshed %d Chainlink events before report.", len(fresh_cl))
        except Exception as exc:
            logger.warning("Could not refresh Chainlink spreads before report: %s", exc)

        events = db.get_upcoming_matched_events()
        unmatched = db.get_unmatched_upcoming_events()
        movements: List[EventMovement] = []
        for ev in events:
            snaps = db.get_event_snapshots(ev["chainlink_id"])
            m = compute_event_movement(ev, snaps)
            if m is not None:
                movements.append(m)
        movements = sort_movements(movements)

        if not movements and not force:
            logger.info("No upcoming matched events to report; skipping.")
            return 0

        in_plan_sports: List[str] = []
        try:
            pf = _make_pinnfeed(config)
            in_plan_sports = pf.get_in_plan_sports()
        except Exception as exc:
            logger.warning("Could not fetch PinnFeed in-plan sports for header: %s", exc)

        report_dir = config.reports_path / report_slot.replace(":", "-")
        chart_paths = generate_report_charts(
            movements,
            report_dir,
            charts_per_sheet=config.charts_per_sheet,
            generated_at_msk=dt_msk,
        )
        unmatched_cnt = len(unmatched) if config.include_unmatched_in_summary else 0
        summary_text = build_text_summary(
            movements,
            dt_msk,
            in_plan_sports,
            unmatched_count=unmatched_cnt,
        )
        save_report_artifacts(movements, report_dir, summary_text, dt_msk)

        local_html = build_html_report(
            movements,
            dt_msk,
            in_plan_sports,
            chart_paths,
            inline_cids=None,
            unmatched_count=unmatched_cnt,
        )
        (report_dir / "report.html").write_text(local_html, encoding="utf-8")

        email_sent = False
        if not no_email and config.email_configured:
            cids = generate_inline_cids(len(chart_paths))
            email_html = build_html_report(
                movements,
                dt_msk,
                in_plan_sports,
                chart_paths,
                inline_cids=cids,
                unmatched_count=unmatched_cnt,
            )
            subject = build_email_subject(movements, dt_msk)
            send_email_report(
                config,
                subject=subject,
                summary_text=summary_text,
                html_body=email_html,
                chart_paths=chart_paths,
                inline_cids=cids,
            )
            email_sent = True
            logger.info("Sent email report to %s (%d chart sheets).", config.email_to, len(chart_paths))
        elif not no_email:
            logger.warning("SMTP settings not configured; report saved locally only.")

        db.log_report(
            report_slot=slot_hour_key,
            events_count=len(movements),
            email_sent=email_sent,
            report_dir=str(report_dir),
        )
        print(
            "Report generated: dir={}, events={}, sheets={}, email_sent={}".format(
                report_dir, len(movements), len(chart_paths), email_sent
            )
        )
        return 0


def cmd_resolve(config: AppConfig) -> int:
    with Database(config.db_file) as db:
        res = resolve_pending_events(db)
    print(
        "Resolve done: checked={}, resolved={}, skipped={}, errors={}".format(
            res["checked"], res["resolved"], res["skipped"], res["errors"]
        )
    )
    return 0


def cmd_stats(config: AppConfig, min_drop: float = 0.05) -> int:
    with Database(config.db_file) as db:
        _, table = run_stats_from_db(db, min_drop=min_drop)
    print(table)
    return 0


def cmd_test_email(config: AppConfig) -> int:
    if not config.email_configured:
        print("Error: smtp_host, smtp_user, smtp_password, and email_to must be set in config.json or env.")
        return 1
    send_test_email(config)
    print("Test email sent successfully to {}.".format(config.email_to))
    return 0


def cmd_stats_email(config: AppConfig, force: bool = False, no_email: bool = False) -> int:
    dt_msk = now_msk()
    slot_key = "stats_" + dt_msk.strftime("%Y-%m-%d")

    with Database(config.db_file) as db:
        if not force and db.has_report_slot(slot_key):
            logger.info("Daily stats slot %s already sent; skipping.", slot_key)
            return 0

        res = resolve_pending_events(db)
        resolved_now = int(res["resolved"])
        buckets, stats_table = run_stats_from_db(db, min_drop=config.daily_stats_min_drop)
        total_completed = buckets[0].total if buckets else 0

        since_iso = to_iso_utc(now_utc() - timedelta(hours=30))
        recent_pairs = db.get_recent_completed_events_with_snapshots(since_iso, min_snapshots=2)
        recent_movements: List[EventMovement] = []
        for ev, snaps in recent_pairs:
            m = compute_event_movement(ev, snaps)
            if m is not None:
                recent_movements.append(m)
        recent_movements = sorted(
            sort_movements(recent_movements),
            key=lambda m: 0 if has_meaningful_move(m) else 1,
        )
        fallback_in_plan = db.get_last_in_plan_sports()

    sport_forecast: List[Dict[str, Any]] = []
    cutoff_msk: Optional[datetime] = None
    try:
        cl_events = fetch_active_matchups(
            window_hours=config.chainlink_window_hours,
            apply_board_filter=config.apply_chainlink_board_filter,
        )
        sport_forecast, cutoff_msk = summarize_upcoming_sports(
            cl_events, dt_msk, cutoff_hour_msk=config.night_start_hour_msk
        )
    except Exception as exc:
        logger.warning("Could not fetch Chainlink sport forecast for stats email: %s", exc)

    in_plan_sports = fallback_in_plan
    try:
        pf = _make_pinnfeed(config)
        in_plan_sports = pf.get_in_plan_sports()
    except Exception as exc:
        logger.warning("Could not fetch PinnFeed in-plan sports for stats email: %s", exc)

    forecast_text = format_sport_forecast_text(
        sport_forecast, cutoff_msk, in_plan_sports, generated_at_msk=dt_msk
    )
    forecast_block = (forecast_text + "\n\n") if forecast_text else ""

    subject = build_stats_email_subject(dt_msk, total_completed)
    plain_text = (
        "Утренняя статистика гипотезы Pinnacle / Chainlink — {}\n"
        "Всего завершённых матчей с движением (>= 2 замеров): {} | Подтянуто сейчас: {}\n\n"
        "{}{}\n"
    ).format(
        dt_msk.strftime("%d.%m.%Y %H:%M МСК"),
        total_completed,
        resolved_now,
        forecast_block,
        stats_table,
    )
    html_body = build_stats_html_report(
        buckets,
        recent_movements,
        dt_msk,
        total_completed=total_completed,
        resolved_now=resolved_now,
        sport_forecast=sport_forecast,
        cutoff_msk=cutoff_msk,
        in_plan_sports=in_plan_sports,
    )

    stats_dir = config.reports_path / slot_key
    stats_dir.mkdir(parents=True, exist_ok=True)
    (stats_dir / "stats.txt").write_text(plain_text, encoding="utf-8")
    (stats_dir / "stats_report.html").write_text(html_body, encoding="utf-8")

    email_sent = False
    if not no_email and config.email_configured:
        send_stats_email(config, subject=subject, plain_text=plain_text, html_body=html_body)
        email_sent = True
        logger.info("Sent daily stats email to %s (%d completed).", config.email_to, total_completed)
    elif not no_email:
        logger.warning("SMTP settings not configured; stats report saved locally only.")

    with Database(config.db_file) as db:
        db.log_report(
            report_slot=slot_key,
            events_count=total_completed,
            email_sent=email_sent,
            report_dir=str(stats_dir),
        )
    print(
        "Stats report generated: dir={}, completed={}, resolved_now={}, email_sent={}".format(
            stats_dir, total_completed, resolved_now, email_sent
        )
    )
    return 0


def cmd_tick(config: AppConfig) -> int:
    """Single stateless scheduler step (for GitHub Actions / cron-job.org or local scheduler)."""
    dt_msk = now_msk()
    now_iso = to_iso_utc(now_utc())

    with Database(config.db_file) as db:
        last_poll_iso = db.get_last_poll_time()
        last_sports = db.get_last_in_plan_sports()
        upcoming_starts = db.get_upcoming_start_times(now_iso=now_iso, sports=last_sports or None)
        last_resolve_iso = db.get_last_resolve_time()
        report_due, report_slot_key = should_send_hourly_report_now(
            dt_msk, config, db.has_report_slot
        )
        stats_slot_key = "stats_" + dt_msk.strftime("%Y-%m-%d")
        stats_sent = db.has_report_slot(stats_slot_key)

    poll_due, active_interval = should_poll_now(dt_msk, last_poll_iso, upcoming_starts, config)
    stats_due, _ = should_send_daily_stats_now(dt_msk, config, stats_sent)

    did_poll = False
    if report_due:
        poll_age_min = 9999.0
        if last_poll_iso:
            poll_age_min = (now_utc() - parse_iso_utc(last_poll_iso)).total_seconds() / 60.0
        if poll_age_min >= 10.0:
            logger.info("Tick: running pre-report poll (age=%.1fm)", poll_age_min)
            cmd_poll(config)
            did_poll = True
        logger.info("Tick: sending hourly report for slot %s MSK", report_slot_key)
        cmd_report(config, force=False, no_email=False, slot_key=report_slot_key)

    if poll_due and not did_poll:
        logger.info("Tick: running scheduled poll (interval=%dm)", active_interval)
        cmd_poll(config)
        did_poll = True

    did_resolve = False
    if stats_due:
        logger.info("Tick: sending daily morning stats email for %s", stats_slot_key)
        cmd_stats_email(config, force=False, no_email=False)
        did_resolve = True

    if not did_resolve:
        resolve_age_hours = 9999.0
        if last_resolve_iso:
            resolve_age_hours = (now_utc() - parse_iso_utc(last_resolve_iso)).total_seconds() / 3600.0
        if resolve_age_hours >= 6.0:
            logger.info("Tick: running periodic result resolution (age=%.1fh)", resolve_age_hours)
            cmd_resolve(config)

    logger.info(
        "Tick done: interval=%dm report_due=%s poll_due=%s stats_due=%s",
        active_interval,
        report_due,
        poll_due,
        stats_due,
    )
    return 0


def cmd_run(config: AppConfig) -> int:
    logger.info(
        "Starting continuous loop (adaptive %d/%d/%dm poll, night %02d:00-%02d:00 hourly only, "
        "reports %02d:%02d..%02d:%02d MSK, daily stats %02d:%02d MSK)",
        config.poll_interval_1h_min,
        config.poll_interval_3h_min,
        config.poll_interval_default_min,
        config.night_start_hour_msk,
        config.poll_start_hour_msk,
        config.report_start_hour_msk,
        config.report_start_minute_msk,
        config.report_end_hour_msk - 1 if config.report_end_hour_msk > 0 else 23,
        config.report_start_minute_msk,
        config.daily_stats_hour_msk,
        config.daily_stats_minute_msk,
    )
    while True:
        try:
            cmd_tick(config)
        except KeyboardInterrupt:
            logger.info("Stopping loop.")
            return 0
        except Exception as exc:
            logger.exception("Loop iteration error: %s", exc)
        time.sleep(30)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Chainlink + PinnFeed odds drop tracker")
    p.add_argument("--config", default="config.json", help="Path to config JSON file")
    p.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Check PinnFeed account quota, in-plan sports, and DB state")
    sub.add_parser("poll", help="Fetch Chainlink events and PinnFeed odds, save snapshots")

    p_rep = sub.add_parser("report", help="Generate PNG/HTML report and optionally send via email")
    p_rep.add_argument("--force", action="store_true", help="Ignore duplicate-slot check and empty warning")
    p_rep.add_argument("--no-email", action="store_true", help="Save report locally without sending email")

    sub.add_parser("resolve", help="Fetch final scores from ESPN for finished events")

    p_stats = sub.add_parser("stats", help="Evaluate hypothesis statistics on completed events")
    p_stats.add_argument("--min-drop", type=float, default=0.05, help="Custom decimal drop threshold")

    p_se = sub.add_parser("stats-email", help="Resolve finished games and send daily hypothesis stats email")
    p_se.add_argument("--force", action="store_true", help="Ignore daily duplicate-slot check")
    p_se.add_argument("--no-email", action="store_true", help="Save HTML stats report locally without sending email")

    sub.add_parser("tick", help="Run one adaptive scheduler tick (for Windows Task Scheduler)")
    sub.add_parser("test-email", help="Send a test email using configured SMTP settings")
    sub.add_parser("run", help="Run continuous adaptive polling and reporting daemon")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(args.config)
    _setup_logging(args.verbose, log_file=config.resolve_path(config.log_file))

    if args.command == "status":
        return cmd_status(config)
    if args.command == "poll":
        return cmd_poll(config)
    if args.command == "report":
        return cmd_report(config, force=args.force, no_email=args.no_email)
    if args.command == "resolve":
        return cmd_resolve(config)
    if args.command == "stats":
        return cmd_stats(config, min_drop=args.min_drop)
    if args.command == "stats-email":
        return cmd_stats_email(config, force=args.force, no_email=args.no_email)
    if args.command == "tick":
        return cmd_tick(config)
    if args.command == "test-email":
        return cmd_test_email(config)
    if args.command == "run":
        return cmd_run(config)
    parser.error("Unknown command: {}".format(args.command))
    return 2


if __name__ == "__main__":
    sys.exit(main())
