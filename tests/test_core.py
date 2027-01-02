from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from unittest.mock import MagicMock, patch

from PIL import Image

from src.chainlink import parse_matchup, summarize_upcoming_sports
from src.charts import build_text_summary, generate_report_charts
from src.config import MSK, AppConfig, is_in_report_window
from src.db import Database
from src.mailer import (
    build_email_subject,
    build_html_report,
    build_stats_email_subject,
    build_stats_html_report,
    generate_inline_cids,
    send_email_report,
    send_stats_email,
)
from src.matcher import match_chainlink_to_pinnfeed
from src.metrics import compute_event_movement, format_market_tag, sort_movements
from src.pinnfeed import extract_full_game_market
from src.results import compute_winner_side
from src.scheduler import (
    compute_poll_interval_minutes,
    is_night_stats_only,
    should_poll_now,
    should_send_daily_stats_now,
    should_send_hourly_report_now,
)
from src.stats import compute_hypothesis_report, format_stats_table, has_meaningful_move


class TestConfigHelpers(unittest.TestCase):
    def test_report_window_wrap_midnight(self) -> None:
        self.assertFalse(is_in_report_window(datetime(2026, 12, 31, 18, 55, tzinfo=MSK), 19, 5))
        self.assertTrue(is_in_report_window(datetime(2026, 12, 31, 19, 55, tzinfo=MSK), 19, 5))
        self.assertTrue(is_in_report_window(datetime(2026, 12, 31, 23, 55, tzinfo=MSK), 19, 5))
        self.assertTrue(is_in_report_window(datetime(2027, 1, 1, 0, 55, tzinfo=MSK), 19, 5))
        self.assertTrue(is_in_report_window(datetime(2027, 1, 1, 4, 55, tzinfo=MSK), 19, 5))
        self.assertFalse(is_in_report_window(datetime(2027, 1, 1, 5, 55, tzinfo=MSK), 19, 5))


class TestMatcher(unittest.TestCase):
    def test_nba_and_college_and_epl_matching(self) -> None:
        pinn_by_sport = {
            "basketball": [
                {
                    "id": 1001,
                    "sport": "basketball",
                    "home": "Charlotte Hornets",
                    "away": "San Antonio Spurs",
                    "startTime": "2026-12-31T23:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                },
                {
                    "id": 1002,
                    "sport": "basketball",
                    "home": "Appalachian State Mountaineers",
                    "away": "Troy Trojans",
                    "startTime": "2026-12-31T18:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                },
            ],
            "soccer": [
                {
                    "id": 2001,
                    "sport": "soccer",
                    "home": "Brighton & Hove Albion",
                    "away": "Manchester United",
                    "startTime": "2027-01-01T15:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                }
            ],
            "hockey": [
                {
                    "id": 3001,
                    "sport": "hockey",
                    "home": "Ottawa Senators",
                    "away": "Pittsburgh Penguins",
                    "startTime": "2026-12-31T19:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                }
            ],
        }

        nba_cl = {
            "pinnfeed_sport": "basketball",
            "title": "San Antonio Spurs @ Charlotte Hornets - ATS",
            "away_short": "Spurs",
            "away_team": "Spurs",
            "home_short": "Hornets",
            "home_team": "Hornets",
            "start_time_utc": "2026-12-31T23:00:00Z",
        }
        res = match_chainlink_to_pinnfeed(nba_cl, pinn_by_sport)
        self.assertIsNotNone(res)
        self.assertEqual(res[0]["id"], 1001)
        self.assertFalse(res[1])

        mbb_cl = {
            "pinnfeed_sport": "basketball",
            "title": "Troy Trojans @ App State Mountaineers - ATS",
            "away_short": "Troy",
            "away_team": "Trojans",
            "home_short": "App State",
            "home_team": "Mountaineers",
            "start_time_utc": "2026-12-31T18:00:00Z",
        }
        res_mbb = match_chainlink_to_pinnfeed(mbb_cl, pinn_by_sport)
        self.assertIsNotNone(res_mbb)
        self.assertEqual(res_mbb[0]["id"], 1002)
        self.assertFalse(res_mbb[1])

        epl_cl = {
            "pinnfeed_sport": "soccer",
            "title": "Manchester United @ Brighton & Hove Albion",
            "away_short": "Man Utd",
            "away_team": "Manchester United",
            "home_short": "Brighton",
            "home_team": "Brighton & Hove Albion",
            "start_time_utc": "2027-01-01T15:00:00Z",
        }
        res_epl = match_chainlink_to_pinnfeed(epl_cl, pinn_by_sport)
        self.assertIsNotNone(res_epl)
        self.assertEqual(res_epl[0]["id"], 2001)

        nhl_swapped = {
            "pinnfeed_sport": "hockey",
            "title": "Senators @ Penguins",
            "away_short": "Senators",
            "away_team": "Senators",
            "home_short": "Penguins",
            "home_team": "Penguins",
            "start_time_utc": "2026-12-31T19:00:00Z",
        }
        res_nhl = match_chainlink_to_pinnfeed(nhl_swapped, pinn_by_sport)
        self.assertIsNotNone(res_nhl)
        self.assertEqual(res_nhl[0]["id"], 3001)
        self.assertTrue(res_nhl[1])

    def test_rejects_wrong_time_and_unrelated_teams(self) -> None:
        pinn_by_sport = {
            "hockey": [
                {
                    "id": 3001,
                    "sport": "hockey",
                    "home": "Ottawa Senators",
                    "away": "Pittsburgh Penguins",
                    "startTime": "2027-01-02T19:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                }
            ]
        }
        far_cl = {
            "pinnfeed_sport": "hockey",
            "title": "Penguins @ Senators",
            "away_short": "Penguins",
            "away_team": "Penguins",
            "home_short": "Senators",
            "home_team": "Senators",
            "start_time_utc": "2026-12-31T19:00:00Z",
        }
        self.assertIsNone(match_chainlink_to_pinnfeed(far_cl, pinn_by_sport))

        diff_teams = {
            "pinnfeed_sport": "hockey",
            "title": "Hurricanes @ Red Wings",
            "away_short": "Hurricanes",
            "away_team": "Hurricanes",
            "home_short": "Red Wings",
            "home_team": "Red Wings",
            "start_time_utc": "2027-01-02T19:00:00Z",
        }
        self.assertIsNone(match_chainlink_to_pinnfeed(diff_teams, pinn_by_sport))


class TestPinnFeedExtractor(unittest.TestCase):
    def test_extracts_period_0_main_only(self) -> None:
        ev = {
            "id": 123,
            "units": "Regular",
            "special": None,
            "live": False,
            "markets": [
                {
                    "type": "moneyline",
                    "period": 1,
                    "main": True,
                    "live": False,
                    "outcomes": [
                        {"name": "home", "decimal": 2.5, "fairProb": 0.39},
                        {"name": "away", "decimal": 1.6, "fairProb": 0.61},
                    ],
                },
                {
                    "type": "moneyline",
                    "period": 0,
                    "main": True,
                    "live": False,
                    "margin": 0.03,
                    "maxStake": 5000,
                    "outcomes": [
                        {"name": "home", "decimal": 1.85, "fairProb": 0.52},
                        {"name": "away", "decimal": 2.02, "fairProb": 0.48},
                    ],
                },
            ],
        }
        mkt = extract_full_game_market(ev, "moneyline")
        self.assertIsNotNone(mkt)
        self.assertAlmostEqual(mkt["home_decimal"], 1.85)
        self.assertAlmostEqual(mkt["away_decimal"], 2.02)


class TestMetricsAndCharts(unittest.TestCase):
    def test_sorting_and_chart_generation(self) -> None:
        ev_ml_big = {
            "chainlink_id": "1",
            "league": "NHL",
            "pinnfeed_sport": "hockey",
            "market_type": "moneyline",
            "away_short": "Penguins",
            "home_short": "Senators",
            "title": "Penguins @ Senators",
            "chainlink_spread": None,
            "start_time_utc": "2026-12-31T22:00:00Z",
            "start_time_ms": 1798754400000,
        }
        snaps_ml_big = [
            {"captured_at_utc": "2026-12-31T10:00:00Z", "market_type": "moneyline", "home_decimal": 2.20, "away_decimal": 1.72, "home_fair_prob": 0.44, "away_fair_prob": 0.56},
            {"captured_at_utc": "2026-12-31T14:00:00Z", "market_type": "moneyline", "home_decimal": 1.92, "away_decimal": 1.95, "home_fair_prob": 0.505, "away_fair_prob": 0.495},
        ]

        ev_ml_small = {
            "chainlink_id": "2",
            "league": "NHL",
            "pinnfeed_sport": "hockey",
            "market_type": "moneyline",
            "away_short": "Hurricanes",
            "home_short": "Red Wings",
            "title": "Hurricanes @ Red Wings",
            "chainlink_spread": None,
            "start_time_utc": "2026-12-31T22:00:00Z",
            "start_time_ms": 1798754400000,
        }
        snaps_ml_small = [
            {"captured_at_utc": "2026-12-31T10:00:00Z", "market_type": "moneyline", "home_decimal": 2.40, "away_decimal": 1.62, "home_fair_prob": 0.40, "away_fair_prob": 0.60},
            {"captured_at_utc": "2026-12-31T14:00:00Z", "market_type": "moneyline", "home_decimal": 2.34, "away_decimal": 1.65, "home_fair_prob": 0.41, "away_fair_prob": 0.59},
        ]

        ev_spread_shift = {
            "chainlink_id": "3",
            "league": "MBB",
            "pinnfeed_sport": "basketball",
            "market_type": "spread",
            "away_short": "Troy",
            "home_short": "App State",
            "title": "Troy Trojans @ App State Mountaineers - ATS",
            "chainlink_spread": -7.5,
            "start_time_utc": "2026-12-31T21:00:00Z",
            "start_time_ms": 1798750800000,
        }
        snaps_spread_shift = [
            {"captured_at_utc": "2026-12-31T10:00:00Z", "market_type": "spread", "pinnacle_line": -7.5, "home_decimal": 1.91, "away_decimal": 1.95, "home_fair_prob": 0.505, "away_fair_prob": 0.495},
            {"captured_at_utc": "2026-12-31T12:00:00Z", "market_type": "spread", "pinnacle_line": -8.0, "home_decimal": 1.93, "away_decimal": 1.93, "home_fair_prob": 0.50, "away_fair_prob": 0.50},
            {"captured_at_utc": "2026-12-31T14:00:00Z", "market_type": "spread", "pinnacle_line": -8.5, "home_decimal": 1.92, "away_decimal": 1.94, "home_fair_prob": 0.502, "away_fair_prob": 0.498},
        ]

        ev_single = {
            "chainlink_id": "4",
            "league": "NBA",
            "pinnfeed_sport": "basketball",
            "market_type": "spread",
            "away_short": "Spurs",
            "home_short": "Hornets",
            "title": "San Antonio Spurs @ Charlotte Hornets - ATS",
            "chainlink_spread": 9.5,
            "start_time_utc": "2026-12-31T23:00:00Z",
            "start_time_ms": 1798758000000,
        }
        snaps_single = [
            {"captured_at_utc": "2026-12-31T14:00:00Z", "market_type": "spread", "pinnacle_line": 9.5, "home_decimal": 1.90, "away_decimal": 1.96, "home_fair_prob": 0.508, "away_fair_prob": 0.492},
        ]

        m_list = sort_movements(
            [
                compute_event_movement(ev_ml_small, snaps_ml_small),
                compute_event_movement(ev_ml_big, snaps_ml_big),
                compute_event_movement(ev_spread_shift, snaps_spread_shift),
                compute_event_movement(ev_single, snaps_single),
            ]
        )
        # Spread shift (-7.5 -> -8.5) gets boosted above ML drop (0.28), then ML big, ML small, single
        self.assertEqual([m.chainlink_id for m in m_list], ["3", "1", "2", "4"])
        self.assertTrue(m_list[0].spread_shifted)
        self.assertEqual(m_list[0].shift_side, "home")
        self.assertAlmostEqual(m_list[1].best_dec_drop, 0.28, places=4)

        with tempfile.TemporaryDirectory() as tmp:
            paths = generate_report_charts(m_list, Path(tmp), charts_per_sheet=4, generated_at_msk=datetime.now(MSK))
            self.assertEqual(len(paths), 1)
            self.assertTrue(paths[0].exists())
            raw = paths[0].read_bytes()
            self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            with Image.open(str(paths[0])) as img:
                self.assertGreater(img.width, 1000)
                self.assertGreater(img.height, 800)

            summary = build_text_summary(m_list, datetime.now(MSK), ["basketball", "hockey"])
            self.assertIn("ФОРА", summary)
            self.assertIn("Senators", summary)


class TestResultsStatsAndDb(unittest.TestCase):
    def test_winner_side_logic(self) -> None:
        self.assertEqual(compute_winner_side("moneyline", 3, 1), "home")
        self.assertEqual(compute_winner_side("moneyline", 1, 2), "away")
        self.assertEqual(compute_winner_side("moneyline", 2, 2), "draw")
        # Spread home -7.5: home wins by 8 -> cover; wins by 7 -> away
        self.assertEqual(compute_winner_side("spread", 80, 72, -7.5), "home")
        self.assertEqual(compute_winner_side("spread", 79, 72, -7.5), "away")
        self.assertEqual(compute_winner_side("spread", 77, 70, -7.0), "push")

    def test_stats_and_db_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            with Database(db_path) as db:
                for i in range(6):
                    cid = "ev{}".format(i)
                    db.upsert_event(
                        {
                            "chainlink_id": cid,
                            "game_id": cid,
                            "league": "NHL",
                            "pinnfeed_sport": "hockey",
                            "market_type": "moneyline",
                            "title": "A @ B",
                            "away_team": "A",
                            "away_short": "A",
                            "home_team": "B",
                            "home_short": "B",
                            "chainlink_spread": None,
                            "start_time_utc": "2026-12-30T20:00:00Z",
                            "start_time_ms": 1798660800000,
                            "status": "STATUS_SCHEDULED",
                        }
                    )
                    db.update_event_match(cid, 900 + i, "B", "A", False, 1.0)
                    db.insert_snapshot(
                        {
                            "chainlink_id": cid,
                            "captured_at_utc": "2026-12-30T12:00:00Z",
                            "market_type": "moneyline",
                            "home_decimal": 2.15,
                            "away_decimal": 1.75,
                            "home_fair_prob": 0.45,
                            "away_fair_prob": 0.55,
                        }
                    )
                    db.insert_snapshot(
                        {
                            "chainlink_id": cid,
                            "captured_at_utc": "2026-12-30T18:00:00Z",
                            "market_type": "moneyline",
                            "home_decimal": 1.95,
                            "away_decimal": 1.92,
                            "home_fair_prob": 0.50,
                            "away_fair_prob": 0.50,
                        }
                    )
                    db.update_event_result(cid, 3 if i < 4 else 1, 1 if i < 4 else 3, "home" if i < 4 else "away")

                pairs = db.get_completed_events_with_snapshots(min_snapshots=2)
                self.assertEqual(len(pairs), 6)
                movs = [compute_event_movement(ev, sn) for ev, sn in pairs]
                buckets = compute_hypothesis_report(movs, min_drop=0.10)
                b_all = buckets[0]
                self.assertEqual(b_all.wins, 4)
                self.assertEqual(b_all.losses, 2)
                self.assertAlmostEqual(b_all.actual_winrate, 4 / 6.0, places=4)
                self.assertIsNotNone(b_all.p_value_one_sided)
                table = format_stats_table(buckets)
                self.assertIn("drop >= 0.10", table)

                # Report slot guard
                self.assertFalse(db.has_report_slot("2026-12-31_19"))
                db.log_report("2026-12-31_19", 6, False, tmp)
                self.assertTrue(db.has_report_slot("2026-12-31_19"))

    def test_chainlink_spread_updates_and_chart_step_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cl_spread.db"
            with Database(db_path) as db:
                base_ev = {
                    "chainlink_id": "ts1",
                    "game_id": "ts1",
                    "league": "MBB",
                    "pinnfeed_sport": "basketball",
                    "market_type": "spread",
                    "title": "Team A @ Team B - ATS",
                    "away_team": "Team A",
                    "away_short": "A",
                    "home_team": "Team B",
                    "home_short": "B",
                    "chainlink_spread": -8.5,
                    "start_time_utc": "2027-01-01T20:00:00Z",
                    "start_time_ms": 1798833600000,
                    "status": "STATUS_SCHEDULED",
                }
                db.upsert_event(base_ev)
                db.insert_snapshot(
                    {
                        "chainlink_id": "ts1",
                        "captured_at_utc": "2027-01-01T10:00:00Z",
                        "market_type": "spread",
                        "pinnacle_line": -8.5,
                        "chainlink_line": -8.5,
                        "home_decimal": 1.91,
                        "away_decimal": 1.95,
                        "home_fair_prob": 0.505,
                        "away_fair_prob": 0.495,
                    }
                )
                # Site updates spread from -8.5 to -9.5
                updated_ev = dict(base_ev, chainlink_spread=-9.5)
                db.upsert_event(updated_ev)
                db.insert_snapshot(
                    {
                        "chainlink_id": "ts1",
                        "captured_at_utc": "2027-01-01T12:00:00Z",
                        "market_type": "spread",
                        "pinnacle_line": -9.5,
                        "chainlink_line": -9.5,
                        "home_decimal": 1.92,
                        "away_decimal": 1.94,
                        "home_fair_prob": 0.502,
                        "away_fair_prob": 0.498,
                    }
                )

                ev_row = dict(
                    db.conn.execute("SELECT * FROM events WHERE chainlink_id = 'ts1'").fetchone()
                )
                self.assertAlmostEqual(ev_row["chainlink_spread"], -9.5)
                self.assertAlmostEqual(ev_row["initial_chainlink_spread"], -8.5)
                snaps = db.get_event_snapshots("ts1")
                self.assertEqual([s["chainlink_line"] for s in snaps], [-8.5, -9.5])

                mov = compute_event_movement(ev_row, snaps)
                self.assertIsNotNone(mov)
                self.assertTrue(mov.chainlink_spread_shifted)
                self.assertAlmostEqual(mov.initial_chainlink_spread, -8.5)
                self.assertAlmostEqual(mov.chainlink_spread, -9.5)
                self.assertIn("-8.5→-9.5", mov.headline)

                # Chart renders cleanly with both Pinnacle and Chainlink step lines
                paths = generate_report_charts(
                    [mov], Path(tmp), charts_per_sheet=4, generated_at_msk=datetime.now(MSK)
                )
                self.assertEqual(len(paths), 1)
                self.assertTrue(paths[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))


class TestMailer(unittest.TestCase):
    def test_html_report_and_inline_email_and_password_masking(self) -> None:
        ev = {
            "chainlink_id": "m1",
            "league": "NBA",
            "pinnfeed_sport": "basketball",
            "market_type": "spread",
            "away_short": "Spurs",
            "home_short": "Hornets",
            "title": "Spurs @ Hornets - ATS",
            "chainlink_spread": 9.5,
            "start_time_utc": "2026-12-31T23:00:00Z",
            "start_time_ms": 1798758000000,
        }
        snaps = [
            {"captured_at_utc": "2026-12-31T10:00:00Z", "market_type": "spread", "pinnacle_line": 9.5, "home_decimal": 1.95, "away_decimal": 1.91, "home_fair_prob": 0.495, "away_fair_prob": 0.505},
            {"captured_at_utc": "2026-12-31T12:00:00Z", "market_type": "spread", "pinnacle_line": 8.5, "home_decimal": 1.92, "away_decimal": 1.94, "home_fair_prob": 0.502, "away_fair_prob": 0.498},
        ]
        mov = compute_event_movement(ev, snaps)
        self.assertIsNotNone(mov)
        now = datetime(2026, 12, 31, 19, 55, tzinfo=MSK)

        with tempfile.TemporaryDirectory() as tmp:
            paths = generate_report_charts([mov], Path(tmp), charts_per_sheet=4, generated_at_msk=now)
            local_html = build_html_report([mov], now, ["basketball"], paths, inline_cids=None)
            self.assertIn("Движение линии Pinnacle", local_html)
            self.assertIn("Hornets", local_html)
            self.assertIn('src="sheet_01.png"', local_html)

            cids = generate_inline_cids(len(paths))
            email_html = build_html_report([mov], now, ["basketball"], paths, inline_cids=cids)
            self.assertIn("cid:", email_html)
            subj = build_email_subject([mov], now)
            self.assertIn("Pinnacle", subj)

            cfg = AppConfig(
                smtp_host="smtp.example.com",
                smtp_port=465,
                smtp_use_ssl=True,
                smtp_user="sender@example.com",
                smtp_password="SUPER_SECRET_SMTP_PASS",
                email_from="sender@example.com",
                email_to="dest@example.com",
            )
            mock_smtp = MagicMock()
            mock_ctx = MagicMock()
            mock_ctx.__enter__.return_value = mock_smtp
            with patch("src.mailer.smtplib.SMTP_SSL", return_value=mock_ctx):
                send_email_report(cfg, subj, "summary", email_html, paths, cids)
            mock_smtp.login.assert_called_once_with("sender@example.com", "SUPER_SECRET_SMTP_PASS")
            sent_msg = mock_smtp.send_message.call_args[0][0]
            self.assertTrue(sent_msg.is_multipart())
            raw_msg = sent_msg.as_string()
            self.assertIn("image/png", raw_msg)
            self.assertIn("text/html", raw_msg)

            # Password masking on SMTP error
            with patch("src.mailer.smtplib.SMTP_SSL", side_effect=RuntimeError("AUTH failed SUPER_SECRET_SMTP_PASS")):
                with self.assertRaises(RuntimeError) as ctx:
                    send_email_report(cfg, subj, "summary", email_html, paths, cids)
            self.assertNotIn("SUPER_SECRET_SMTP_PASS", str(ctx.exception))
            self.assertIn("<REDACTED>", str(ctx.exception))


class TestScheduler(unittest.TestCase):
    def test_adaptive_intervals_and_night_mode(self) -> None:
        cfg = AppConfig()
        # 20:00 MSK = 17:00 UTC
        dt_evening = datetime(2026, 12, 31, 20, 0, tzinfo=MSK)
        self.assertEqual(
            compute_poll_interval_minutes(dt_evening, ["2026-12-31T22:00:00Z"], cfg), 60
        )  # 5h away -> 60m
        self.assertEqual(
            compute_poll_interval_minutes(dt_evening, ["2026-12-31T19:30:00Z"], cfg), 30
        )  # 2.5h away -> 30m
        self.assertEqual(
            compute_poll_interval_minutes(dt_evening, ["2026-12-31T17:45:00Z"], cfg), 15
        )  # 45m away -> 15m

        # 03:20 MSK = 00:20 UTC -> night stats-only mode ALWAYS 60m
        dt_night = datetime(2027, 1, 1, 3, 20, tzinfo=MSK)
        self.assertTrue(is_night_stats_only(dt_night, 3, 9))
        self.assertEqual(
            compute_poll_interval_minutes(dt_night, ["2027-01-01T00:40:00Z"], cfg), 60
        )  # even 20m away -> still 60m at night!

        # 08:55 MSK still night; 09:00 MSK resumes adaptive
        self.assertTrue(is_night_stats_only(datetime(2027, 1, 1, 8, 55, tzinfo=MSK), 3, 9))
        self.assertFalse(is_night_stats_only(datetime(2027, 1, 1, 9, 0, tzinfo=MSK), 3, 9))

        # should_poll_now drift tolerance (14.2m elapsed >= 15 - 1 -> True)
        due, interval = should_poll_now(
            dt_evening, "2026-12-31T16:45:48Z", ["2026-12-31T17:45:00Z"], cfg
        )
        self.assertEqual(interval, 15)
        self.assertTrue(due)
        due_no, _ = should_poll_now(
            dt_evening, "2026-12-31T16:50:00Z", ["2026-12-31T17:45:00Z"], cfg
        )
        self.assertFalse(due_no)

    def test_report_and_daily_stats_windows(self) -> None:
        cfg = AppConfig()
        # Hourly chart reports: 19:55..02:55 MSK, stopping at 03:00
        self.assertTrue(should_send_hourly_report_now(datetime(2026, 12, 31, 19, 55, tzinfo=MSK), cfg, False)[0])
        self.assertFalse(should_send_hourly_report_now(datetime(2026, 12, 31, 19, 50, tzinfo=MSK), cfg, False)[0])
        self.assertFalse(should_send_hourly_report_now(datetime(2026, 12, 31, 19, 55, tzinfo=MSK), cfg, True)[0])
        self.assertTrue(should_send_hourly_report_now(datetime(2027, 1, 1, 0, 56, tzinfo=MSK), cfg, False)[0])
        self.assertTrue(should_send_hourly_report_now(datetime(2027, 1, 1, 2, 55, tzinfo=MSK), cfg, False)[0])
        self.assertFalse(should_send_hourly_report_now(datetime(2027, 1, 1, 3, 55, tzinfo=MSK), cfg, False)[0])
        self.assertFalse(should_send_hourly_report_now(datetime(2026, 12, 31, 18, 55, tzinfo=MSK), cfg, False)[0])

        # Daily morning stats email: 09:55 MSK (+ catch-up up to 11:59)
        self.assertFalse(should_send_daily_stats_now(datetime(2027, 1, 1, 9, 50, tzinfo=MSK), cfg, False)[0])
        self.assertTrue(should_send_daily_stats_now(datetime(2027, 1, 1, 9, 55, tzinfo=MSK), cfg, False)[0])
        self.assertTrue(should_send_daily_stats_now(datetime(2027, 1, 1, 10, 15, tzinfo=MSK), cfg, False)[0])
        self.assertFalse(should_send_daily_stats_now(datetime(2027, 1, 1, 9, 55, tzinfo=MSK), cfg, True)[0])
        self.assertFalse(should_send_daily_stats_now(datetime(2027, 1, 1, 12, 5, tzinfo=MSK), cfg, False)[0])

    def test_hourly_report_cron_jitter_catchup_and_wal_checkpoint(self) -> None:
        cfg = AppConfig()
        sent = set()
        has_slot = lambda sk: sk in sent

        # Delayed cron at 20:07 catches missed 19:55 slot
        due, sk = should_send_hourly_report_now(datetime(2026, 12, 31, 20, 7, tzinfo=MSK), cfg, has_slot)
        self.assertTrue(due)
        self.assertEqual(sk, "2026-12-31_19")
        sent.add(sk)
        # Re-check same minute: no double send
        due2, _ = should_send_hourly_report_now(datetime(2026, 12, 31, 20, 7, tzinfo=MSK), cfg, has_slot)
        self.assertFalse(due2)

        # Delayed cron at 03:08 catches missed 02:55 slot
        due3, sk3 = should_send_hourly_report_now(datetime(2027, 1, 1, 3, 8, tzinfo=MSK), cfg, has_slot)
        self.assertTrue(due3)
        self.assertEqual(sk3, "2027-01-01_02")

        # 04:08 MSK does NOT send because 03:55 is outside report window
        due4, _ = should_send_hourly_report_now(datetime(2027, 1, 1, 4, 8, tzinfo=MSK), cfg, has_slot)
        self.assertFalse(due4)

        # Verify Database.close() checkpoints WAL cleanly into single .db file
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "wal_test.db"
            db = Database(db_path)
            db.log_report("2026-12-31_19", 3, email_sent=True, report_dir=tmp)
            db.close()
            self.assertTrue(db_path.exists())
            wal_file = Path(str(db_path) + "-wal")
            self.assertTrue(not wal_file.exists() or wal_file.stat().st_size == 0)

    def test_stats_email_html_and_send(self) -> None:
        ev = {
            "chainlink_id": "s1",
            "league": "NBA",
            "pinnfeed_sport": "basketball",
            "market_type": "moneyline",
            "away_short": "Heat",
            "home_short": "Thunder",
            "title": "Heat @ Thunder",
            "chainlink_spread": None,
            "start_time_utc": "2026-12-31T01:00:00Z",
            "start_time_ms": 1798678800000,
            "home_score": 110,
            "away_score": 102,
            "winner_side": "home",
        }
        snaps = [
            {"captured_at_utc": "2026-12-30T18:00:00Z", "market_type": "moneyline", "home_decimal": 1.80, "away_decimal": 2.08, "home_fair_prob": 0.54, "away_fair_prob": 0.46},
            {"captured_at_utc": "2026-12-30T23:00:00Z", "market_type": "moneyline", "home_decimal": 1.65, "away_decimal": 2.30, "home_fair_prob": 0.59, "away_fair_prob": 0.41},
        ]
        mov = compute_event_movement(ev, snaps)
        buckets = compute_hypothesis_report([mov], min_drop=0.05)
        now = datetime(2027, 1, 1, 9, 55, tzinfo=MSK)
        subj = build_stats_email_subject(now, 1)
        self.assertIn("01.01.2027", subj)
        html_body = build_stats_html_report(buckets, [mov], now, total_completed=1, resolved_now=1)
        self.assertIn("Утренняя статистика гипотезы", html_body)
        self.assertIn("последние 30 ч", html_body)
        self.assertIn("Thunder", html_body)
        self.assertIn("WIN", html_body)

        # Zero-movement event excluded from stats 'all (moved)' and rendered with '—' at bottom
        ev_flat = dict(ev, chainlink_id="s_flat", home_short="FlatHome", away_short="FlatAway", winner_side="home")
        snaps_flat = [
            {"captured_at_utc": "2026-12-30T18:00:00Z", "market_type": "moneyline", "home_decimal": 1.90, "away_decimal": 1.95, "home_fair_prob": 0.506, "away_fair_prob": 0.494},
            {"captured_at_utc": "2026-12-30T23:00:00Z", "market_type": "moneyline", "home_decimal": 1.90, "away_decimal": 1.95, "home_fair_prob": 0.506, "away_fair_prob": 0.494},
        ]
        mov_flat = compute_event_movement(ev_flat, snaps_flat)
        self.assertFalse(has_meaningful_move(mov_flat))
        self.assertTrue(has_meaningful_move(mov))

        buckets_mixed = compute_hypothesis_report([mov_flat, mov], min_drop=0.05)
        self.assertEqual(buckets_mixed[0].label, "all (moved)")
        self.assertEqual(buckets_mixed[0].total, 1)

        ordered = sorted(sort_movements([mov_flat, mov]), key=lambda m: 0 if has_meaningful_move(m) else 1)
        self.assertEqual([m.chainlink_id for m in ordered], ["s1", "s_flat"])
        html_mixed = build_stats_html_report(buckets_mixed, ordered, now, total_completed=1, resolved_now=2)
        self.assertLess(html_mixed.index("Thunder"), html_mixed.index("FlatHome"))
        # Ensure flat row shows '—' instead of FlatHome in the side column
        self.assertIn(">FlatAway @ FlatHome</td>", html_mixed)
        flat_slice = html_mixed[html_mixed.index("FlatAway @ FlatHome"):html_mixed.index("</tr>", html_mixed.index("FlatAway @ FlatHome"))]
        self.assertNotIn("WIN", flat_slice)
        self.assertNotIn("LOSS", flat_slice)

        cfg = AppConfig(
            smtp_host="smtp.example.com",
            smtp_port=465,
            smtp_use_ssl=True,
            smtp_user="sender@example.com",
            smtp_password="PASS",
            email_from="sender@example.com",
            email_to="dest@example.com",
        )
        mock_smtp = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_smtp
        with patch("src.mailer.smtplib.SMTP_SSL", return_value=mock_ctx):
            send_stats_email(cfg, subj, "plain", html_body)
        mock_smtp.send_message.assert_called_once()

    def test_sport_forecast_next_24h(self) -> None:
        matchups = [
            {"pinnfeed_sport": "basketball", "league": "NBA", "start_time_utc": "2027-01-01T21:00:00Z"},  # 00:00 MSK (02.01)
            {"pinnfeed_sport": "basketball", "league": "MBB", "start_time_utc": "2027-01-01T18:00:00Z"},  # 21:00 MSK (01.01)
            {"pinnfeed_sport": "basketball", "league": "MBB", "start_time_utc": "2027-01-01T19:00:00Z"},  # 22:00 MSK (01.01)
            {"pinnfeed_sport": "hockey", "league": "NHL", "start_time_utc": "2027-01-01T20:00:00Z"},      # 23:00 MSK (01.01)
            {"pinnfeed_sport": "hockey", "league": "NHL", "start_time_utc": "2027-01-02T01:00:00Z"},      # 04:00 MSK (02.01) -> after 03:00, inside 24h!
            {"pinnfeed_sport": "hockey", "league": "NHL", "start_time_utc": "2027-01-02T03:00:00Z"},      # 06:00 MSK (02.01) -> after 03:00, inside 24h!
            {"pinnfeed_sport": "american-football", "league": "CFB", "start_time_utc": "2027-01-01T22:00:00Z"},  # 01:00 MSK (02.01)
            {"pinnfeed_sport": "american-football", "league": "CFB", "start_time_utc": "2027-01-01T23:00:00Z"},  # 02:00 MSK (02.01)
            {"pinnfeed_sport": "soccer", "league": "EPL", "start_time_utc": "2027-01-01T06:00:00Z"},      # 09:00 MSK -> already started
            {"pinnfeed_sport": "baseball", "league": "MLB", "start_time_utc": "2027-01-02T12:00:00Z"},    # 15:00 MSK (02.01) -> > 24h away, excluded
        ]
        dt_morning = datetime(2027, 1, 1, 9, 55, tzinfo=MSK)
        rows, cutoff = summarize_upcoming_sports(matchups, dt_morning, cutoff_hour_msk=3)
        self.assertEqual(cutoff, datetime(2027, 1, 2, 3, 0, tzinfo=MSK))
        # Ranked primarily by count_next_24h: basketball(3), hockey(3, 1 before 03:00), american-football(2)
        self.assertEqual([r["sport"] for r in rows], ["basketball", "hockey", "american-football"])
        self.assertEqual(rows[0]["count_next_24h"], 3)
        self.assertEqual(rows[0]["count_before_cutoff"], 3)
        self.assertEqual(rows[0]["leagues_24h"], {"NBA": 1, "MBB": 2})
        self.assertEqual(rows[1]["count_next_24h"], 3)
        self.assertEqual(rows[1]["count_before_cutoff"], 1)
        self.assertEqual(rows[2]["count_next_24h"], 2)
        self.assertEqual(rows[2]["count_before_cutoff"], 2)

        # Late night at 01:30 MSK -> cutoff is SAME day 03:00 MSK
        dt_late = datetime(2027, 1, 2, 1, 30, tzinfo=MSK)
        rows_late, cutoff_late = summarize_upcoming_sports(matchups, dt_late, cutoff_hour_msk=3)
        self.assertEqual(cutoff_late, datetime(2027, 1, 2, 3, 0, tzinfo=MSK))
        self.assertEqual(rows_late[0]["sport"], "hockey")
        self.assertEqual(rows_late[0]["count_before_cutoff"], 0)
        self.assertEqual(rows_late[0]["count_next_24h"], 2)

        # Verify HTML block highlights Top-2 by 24h count and shows current PinnFeed status
        html_body = build_stats_html_report(
            [], [], dt_morning, total_completed=0, resolved_now=0,
            sport_forecast=rows, cutoff_msk=cutoff, in_plan_sports=["basketball", "american-football"],
        )
        self.assertIn("на ближайшие 24 ч", html_body)
        self.assertIn("Рекомендуется выбрать в PinnFeed (за 24 ч)", html_body)
        self.assertIn("basketball, hockey", html_body)
        self.assertIn("✅ Включён", html_body)

        html_ok = build_stats_html_report(
            [], [], dt_morning, total_completed=0, resolved_now=0,
            sport_forecast=rows, cutoff_msk=cutoff, in_plan_sports=["basketball", "hockey"],
        )
        self.assertIn("уже включены в PinnFeed", html_ok)


class TestSoccerDnbAndSpreads(unittest.TestCase):
    def test_parse_soccer_dnb_and_score_spread_inference(self) -> None:
        base_ms = 1798902000000
        dnb_raw = {
            "id": "soc1",
            "gameId": "soc1",
            "league": "EPL",
            "type": "SCORE",
            "title": "Fulham @ Nottingham Forest",
            "startTime": base_ms,
            "status": "STATUS_SCHEDULED",
            "awayTeam": {"name": "Fulham", "shortName": "Fulham"},
            "homeTeam": {"name": "Nottingham Forest", "shortName": "Nottm Forest"},
            "metadata": {"spread": -0.5},
        }
        ev_dnb = parse_matchup(dnb_raw)
        self.assertEqual(ev_dnb["market_type"], "dnb")
        self.assertEqual(ev_dnb["chainlink_spread"], 0.0)
        self.assertEqual(format_market_tag(ev_dnb["market_type"], ev_dnb["chainlink_spread"]), "Фора 0")

        liv_raw = {
            "id": "soc2",
            "gameId": "soc2",
            "league": "EPL",
            "type": "SOCCER_SCORE",
            "title": "Coventry City @ Liverpool",
            "startTime": base_ms,
            "status": "STATUS_SCHEDULED",
            "awayTeam": {"name": "Coventry City", "shortName": "Coventry"},
            "homeTeam": {"name": "Liverpool", "shortName": "Liverpool"},
            "metadata": {"homeScoreType": "WIN_BY", "homeScoreValue": 2, "awayScoreType": "WIN_DRAW_LOSE", "awayScoreValue": 1},
        }
        ev_liv = parse_matchup(liv_raw)
        self.assertEqual(ev_liv["market_type"], "spread")
        self.assertAlmostEqual(ev_liv["chainlink_spread"], -1.5)

        away_win_by_2 = dict(liv_raw, metadata={"awayScoreType": "WIN_BY", "awayScoreValue": 2})
        self.assertAlmostEqual(parse_matchup(away_win_by_2)["chainlink_spread"], 1.5)

        home_wod = dict(liv_raw, metadata={"homeScoreType": "WIN_OR_DRAW"})
        self.assertAlmostEqual(parse_matchup(home_wod)["chainlink_spread"], 0.5)

    def test_extract_dnb_from_1x2_and_grading(self) -> None:
        pf_ev = {
            "id": 999,
            "units": "Regular",
            "special": None,
            "live": False,
            "markets": [
                {
                    "type": "moneyline",
                    "period": 0,
                    "main": True,
                    "live": False,
                    "margin": 0.03,
                    "maxStake": 5000,
                    "outcomes": [
                        {"name": "home", "decimal": 1.90, "fairProb": 0.50},
                        {"name": "draw", "decimal": 3.50, "fairProb": 0.25},
                        {"name": "away", "decimal": 3.80, "fairProb": 0.25},
                    ],
                }
            ],
        }
        dnb = extract_full_game_market(pf_ev, "dnb")
        self.assertIsNotNone(dnb)
        self.assertEqual(dnb["market_type"], "dnb")
        self.assertEqual(dnb["pinnacle_line"], 0.0)
        self.assertIsNone(dnb["draw_decimal"])
        self.assertIsNone(dnb["draw_fair_prob"])
        self.assertAlmostEqual(dnb["home_fair_prob"], 2.0 / 3.0, places=4)
        self.assertAlmostEqual(dnb["away_fair_prob"], 1.0 / 3.0, places=4)
        self.assertAlmostEqual(dnb["home_decimal"], 1.5, places=4)
        self.assertAlmostEqual(dnb["away_decimal"], 3.0, places=4)

        self.assertEqual(compute_winner_side("dnb", 1, 1, 0.0), "push")
        self.assertEqual(compute_winner_side("dnb", 2, 1, 0.0), "home")
        self.assertEqual(compute_winner_side("dnb", 0, 1, 0.0), "away")

        # Verify chart renders cleanly for DNB with 'Фора 0'
        ev_row = {
            "chainlink_id": "soc1",
            "league": "EPL",
            "pinnfeed_sport": "soccer",
            "market_type": "dnb",
            "away_short": "Fulham",
            "home_short": "Nottm Forest",
            "title": "Fulham @ Nottingham Forest",
            "chainlink_spread": 0.0,
            "start_time_utc": "2027-01-02T15:00:00Z",
            "start_time_ms": 1798902000000,
        }
        snaps = [
            {"captured_at_utc": "2027-01-02T10:00:00Z", "market_type": "dnb", "pinnacle_line": 0.0, "chainlink_line": 0.0, "home_decimal": 1.60, "away_decimal": 2.67, "home_fair_prob": 0.625, "away_fair_prob": 0.375},
            {"captured_at_utc": "2027-01-02T12:00:00Z", "market_type": "dnb", "pinnacle_line": 0.0, "chainlink_line": 0.0, "home_decimal": 1.50, "away_decimal": 3.00, "home_fair_prob": 0.667, "away_fair_prob": 0.333},
        ]
        mov = compute_event_movement(ev_row, snaps)
        self.assertIsNotNone(mov)
        with tempfile.TemporaryDirectory() as tmp:
            paths = generate_report_charts([mov], Path(tmp), charts_per_sheet=4, generated_at_msk=datetime.now(MSK))
            self.assertTrue(paths[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
            summary = build_text_summary([mov], datetime.now(MSK), ["soccer"])
            self.assertIn("Фора 0", summary)

    def test_spurs_alias_sport_aware(self) -> None:
        pinn = {
            "soccer": [
                {
                    "id": 10,
                    "sport": "soccer",
                    "home": "Manchester City",
                    "away": "Tottenham Hotspur",
                    "startTime": "2027-01-02T15:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                },
                {
                    "id": 11,
                    "sport": "soccer",
                    "home": "Brentford",
                    "away": "Crystal Palace",
                    "startTime": "2027-01-02T15:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                },
            ],
            "basketball": [
                {
                    "id": 20,
                    "sport": "basketball",
                    "home": "Charlotte Hornets",
                    "away": "San Antonio Spurs",
                    "startTime": "2027-01-02T23:00:00Z",
                    "units": "Regular",
                    "special": None,
                    "live": False,
                }
            ],
        }
        soc_spurs = {
            "pinnfeed_sport": "soccer",
            "title": "Tottenham Hotspur @ Manchester City",
            "away_short": "Spurs",
            "away_team": "Spurs",
            "home_short": "Man City",
            "home_team": "Man City",
            "start_time_utc": "2027-01-02T15:00:00Z",
        }
        res_soc = match_chainlink_to_pinnfeed(soc_spurs, pinn)
        self.assertIsNotNone(res_soc)
        self.assertEqual(res_soc[0]["id"], 10)

        soc_cp = {
            "pinnfeed_sport": "soccer",
            "title": "Crystal Palace @ Brentford",
            "away_short": "C Palace",
            "away_team": "C Palace",
            "home_short": "Brentford",
            "home_team": "Brentford",
            "start_time_utc": "2027-01-02T15:00:00Z",
        }
        res_cp = match_chainlink_to_pinnfeed(soc_cp, pinn)
        self.assertIsNotNone(res_cp)
        self.assertEqual(res_cp[0]["id"], 11)

        nba_spurs = {
            "pinnfeed_sport": "basketball",
            "title": "Spurs @ Hornets",
            "away_short": "Spurs",
            "away_team": "Spurs",
            "home_short": "Hornets",
            "home_team": "Hornets",
            "start_time_utc": "2027-01-02T23:00:00Z",
        }
        res_nba = match_chainlink_to_pinnfeed(nba_spurs, pinn)
        self.assertIsNotNone(res_nba)
        self.assertEqual(res_nba[0]["id"], 20)


if __name__ == "__main__":
    unittest.main()
