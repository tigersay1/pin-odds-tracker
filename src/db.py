from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import now_utc, to_iso_utc


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS events (
    chainlink_id TEXT PRIMARY KEY,
    game_id TEXT,
    league TEXT,
    pinnfeed_sport TEXT,
    market_type TEXT,
    title TEXT,
    away_team TEXT,
    away_short TEXT,
    home_team TEXT,
    home_short TEXT,
    chainlink_spread REAL,
    initial_chainlink_spread REAL,
    start_time_utc TEXT,
    start_time_ms INTEGER,
    first_seen_utc TEXT,
    last_seen_utc TEXT,
    status TEXT,
    pinnfeed_event_id INTEGER,
    pinnfeed_home TEXT,
    pinnfeed_away TEXT,
    pinnfeed_swapped INTEGER DEFAULT 0,
    match_confidence REAL,
    home_score INTEGER,
    away_score INTEGER,
    winner_side TEXT,
    result_checked_utc TEXT
);

CREATE TABLE IF NOT EXISTS odds_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chainlink_id TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL,
    pinnfeed_as_of TEXT,
    market_type TEXT NOT NULL,
    pinnacle_line REAL,
    chainlink_line REAL,
    line_diff_from_chainlink REAL,
    home_decimal REAL,
    away_decimal REAL,
    draw_decimal REAL,
    home_fair_prob REAL,
    away_fair_prob REAL,
    draw_fair_prob REAL,
    margin REAL,
    max_stake REAL,
    market_updated_at TEXT,
    FOREIGN KEY (chainlink_id) REFERENCES events(chainlink_id)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_event_time
    ON odds_snapshots(chainlink_id, captured_at_utc);

CREATE TABLE IF NOT EXISTS report_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sent_at_utc TEXT NOT NULL,
    report_slot TEXT NOT NULL UNIQUE,
    events_count INTEGER,
    telegram_sent INTEGER,
    report_dir TEXT
);

CREATE TABLE IF NOT EXISTS poll_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    polled_at_utc TEXT NOT NULL,
    sports_queried TEXT,
    chainlink_active_count INTEGER,
    matched_count INTEGER,
    snapshots_saved INTEGER,
    pinnfeed_remaining INTEGER,
    error TEXT
);
"""


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA busy_timeout=10000;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(SCHEMA_SQL)
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(report_log)").fetchall()
        }
        if "email_sent" not in cols:
            self.conn.execute("ALTER TABLE report_log ADD COLUMN email_sent INTEGER DEFAULT 0")

        ev_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(events)").fetchall()
        }
        if "initial_chainlink_spread" not in ev_cols:
            self.conn.execute("ALTER TABLE events ADD COLUMN initial_chainlink_spread REAL")
            self.conn.execute(
                "UPDATE events SET initial_chainlink_spread = chainlink_spread "
                "WHERE initial_chainlink_spread IS NULL AND chainlink_spread IS NOT NULL"
            )

        snap_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(odds_snapshots)").fetchall()
        }
        if "chainlink_line" not in snap_cols:
            self.conn.execute("ALTER TABLE odds_snapshots ADD COLUMN chainlink_line REAL")
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception:
            pass
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def upsert_event(self, ev: Dict[str, Any], seen_utc: Optional[str] = None) -> None:
        ts = seen_utc or to_iso_utc(now_utc())
        self.conn.execute(
            """
            INSERT INTO events (
                chainlink_id, game_id, league, pinnfeed_sport, market_type,
                title, away_team, away_short, home_team, home_short,
                chainlink_spread, initial_chainlink_spread, start_time_utc, start_time_ms,
                first_seen_utc, last_seen_utc, status
            ) VALUES (
                :chainlink_id, :game_id, :league, :pinnfeed_sport, :market_type,
                :title, :away_team, :away_short, :home_team, :home_short,
                :chainlink_spread, :chainlink_spread, :start_time_utc, :start_time_ms,
                :seen_utc, :seen_utc, :status
            )
            ON CONFLICT(chainlink_id) DO UPDATE SET
                game_id = excluded.game_id,
                league = excluded.league,
                pinnfeed_sport = excluded.pinnfeed_sport,
                market_type = excluded.market_type,
                title = excluded.title,
                away_team = excluded.away_team,
                away_short = excluded.away_short,
                home_team = excluded.home_team,
                home_short = excluded.home_short,
                chainlink_spread = COALESCE(excluded.chainlink_spread, events.chainlink_spread),
                initial_chainlink_spread = COALESCE(events.initial_chainlink_spread, excluded.chainlink_spread),
                start_time_utc = excluded.start_time_utc,
                start_time_ms = excluded.start_time_ms,
                last_seen_utc = excluded.last_seen_utc,
                status = excluded.status
            """,
            {
                "chainlink_id": str(ev["chainlink_id"]),
                "game_id": str(ev.get("game_id") or ev["chainlink_id"]),
                "league": ev.get("league"),
                "pinnfeed_sport": ev.get("pinnfeed_sport"),
                "market_type": ev.get("market_type"),
                "title": ev.get("title"),
                "away_team": ev.get("away_team"),
                "away_short": ev.get("away_short"),
                "home_team": ev.get("home_team"),
                "home_short": ev.get("home_short"),
                "chainlink_spread": ev.get("chainlink_spread"),
                "start_time_utc": ev.get("start_time_utc"),
                "start_time_ms": ev.get("start_time_ms"),
                "seen_utc": ts,
                "status": ev.get("status"),
            },
        )
        self.conn.commit()

    def update_event_match(
        self,
        chainlink_id: str,
        pinnfeed_event_id: int,
        pinnfeed_home: str,
        pinnfeed_away: str,
        pinnfeed_swapped: bool,
        match_confidence: float,
    ) -> None:
        self.conn.execute(
            """
            UPDATE events SET
                pinnfeed_event_id = ?,
                pinnfeed_home = ?,
                pinnfeed_away = ?,
                pinnfeed_swapped = ?,
                match_confidence = ?
            WHERE chainlink_id = ?
            """,
            (
                int(pinnfeed_event_id),
                pinnfeed_home,
                pinnfeed_away,
                1 if pinnfeed_swapped else 0,
                float(match_confidence),
                str(chainlink_id),
            ),
        )
        self.conn.commit()

    def insert_snapshot(self, snap: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO odds_snapshots (
                chainlink_id, captured_at_utc, pinnfeed_as_of, market_type,
                pinnacle_line, chainlink_line, line_diff_from_chainlink,
                home_decimal, away_decimal, draw_decimal,
                home_fair_prob, away_fair_prob, draw_fair_prob,
                margin, max_stake, market_updated_at
            ) VALUES (
                :chainlink_id, :captured_at_utc, :pinnfeed_as_of, :market_type,
                :pinnacle_line, :chainlink_line, :line_diff_from_chainlink,
                :home_decimal, :away_decimal, :draw_decimal,
                :home_fair_prob, :away_fair_prob, :draw_fair_prob,
                :margin, :max_stake, :market_updated_at
            )
            """,
            {
                "chainlink_id": str(snap["chainlink_id"]),
                "captured_at_utc": snap["captured_at_utc"],
                "pinnfeed_as_of": snap.get("pinnfeed_as_of"),
                "market_type": snap["market_type"],
                "pinnacle_line": snap.get("pinnacle_line"),
                "chainlink_line": snap.get("chainlink_line"),
                "line_diff_from_chainlink": snap.get("line_diff_from_chainlink"),
                "home_decimal": snap.get("home_decimal"),
                "away_decimal": snap.get("away_decimal"),
                "draw_decimal": snap.get("draw_decimal"),
                "home_fair_prob": snap.get("home_fair_prob"),
                "away_fair_prob": snap.get("away_fair_prob"),
                "draw_fair_prob": snap.get("draw_fair_prob"),
                "margin": snap.get("margin"),
                "max_stake": snap.get("max_stake"),
                "market_updated_at": snap.get("market_updated_at"),
            },
        )
        self.conn.commit()

    def get_upcoming_matched_events(self, now_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        cutoff = now_iso or to_iso_utc(now_utc())
        rows = self.conn.execute(
            """
            SELECT e.* FROM events e
            WHERE e.pinnfeed_event_id IS NOT NULL
              AND e.start_time_utc > ?
              AND EXISTS (
                  SELECT 1 FROM odds_snapshots s WHERE s.chainlink_id = e.chainlink_id
              )
            ORDER BY e.start_time_utc ASC
            """,
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_unmatched_upcoming_events(
        self, now_iso: Optional[str] = None, sports: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        cutoff = now_iso or to_iso_utc(now_utc())
        if sports:
            placeholders = ",".join("?" for _ in sports)
            rows = self.conn.execute(
                """
                SELECT * FROM events
                WHERE pinnfeed_event_id IS NULL
                  AND start_time_utc > ?
                  AND pinnfeed_sport IN ({})
                ORDER BY start_time_utc ASC
                """.format(placeholders),
                [cutoff] + list(sports),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT * FROM events
                WHERE pinnfeed_event_id IS NULL
                  AND start_time_utc > ?
                ORDER BY start_time_utc ASC
                """,
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_event_snapshots(self, chainlink_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT * FROM odds_snapshots
            WHERE chainlink_id = ?
            ORDER BY captured_at_utc ASC, id ASC
            """,
            (str(chainlink_id),),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_events_pending_result(self, cutoff_iso: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT e.* FROM events e
            WHERE e.start_time_utc < ?
              AND e.winner_side IS NULL
              AND EXISTS (
                  SELECT 1 FROM odds_snapshots s WHERE s.chainlink_id = e.chainlink_id
              )
            ORDER BY e.start_time_utc ASC
            """,
            (cutoff_iso,),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_event_result(
        self,
        chainlink_id: str,
        home_score: Optional[int],
        away_score: Optional[int],
        winner_side: Optional[str],
        checked_utc: Optional[str] = None,
    ) -> None:
        ts = checked_utc or to_iso_utc(now_utc())
        if winner_side is not None:
            self.conn.execute(
                """
                UPDATE events SET
                    home_score = ?,
                    away_score = ?,
                    winner_side = ?,
                    result_checked_utc = ?
                WHERE chainlink_id = ?
                """,
                (home_score, away_score, winner_side, ts, str(chainlink_id)),
            )
        else:
            self.conn.execute(
                "UPDATE events SET result_checked_utc = ? WHERE chainlink_id = ?",
                (ts, str(chainlink_id)),
            )
        self.conn.commit()

    def get_completed_events_with_snapshots(
        self, min_snapshots: int = 2
    ) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        rows = self.conn.execute(
            """
            SELECT e.* FROM events e
            WHERE e.winner_side IS NOT NULL
              AND (SELECT COUNT(*) FROM odds_snapshots s WHERE s.chainlink_id = e.chainlink_id) >= ?
            ORDER BY e.start_time_utc ASC
            """,
            (int(min_snapshots),),
        ).fetchall()
        result: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
        for r in rows:
            ev = dict(r)
            snaps = self.get_event_snapshots(ev["chainlink_id"])
            result.append((ev, snaps))
        return result

    def has_report_slot(self, report_slot: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM report_log WHERE report_slot = ? LIMIT 1", (report_slot,)
        ).fetchone()
        return row is not None

    def log_report(
        self,
        report_slot: str,
        events_count: int,
        email_sent: bool = False,
        report_dir: str = "",
        sent_at_utc: Optional[str] = None,
    ) -> None:
        ts = sent_at_utc or to_iso_utc(now_utc())
        self.conn.execute(
            """
            INSERT INTO report_log (sent_at_utc, report_slot, events_count, telegram_sent, email_sent, report_dir)
            VALUES (?, ?, ?, 0, ?, ?)
            ON CONFLICT(report_slot) DO UPDATE SET
                sent_at_utc = excluded.sent_at_utc,
                events_count = excluded.events_count,
                email_sent = excluded.email_sent,
                report_dir = excluded.report_dir
            """,
            (ts, report_slot, int(events_count), 1 if email_sent else 0, str(report_dir)),
        )
        self.conn.commit()

    def log_poll(
        self,
        sports_queried: str,
        chainlink_active_count: int,
        matched_count: int,
        snapshots_saved: int,
        pinnfeed_remaining: Optional[int],
        error: Optional[str] = None,
        polled_at_utc: Optional[str] = None,
    ) -> None:
        ts = polled_at_utc or to_iso_utc(now_utc())
        self.conn.execute(
            """
            INSERT INTO poll_log (
                polled_at_utc, sports_queried, chainlink_active_count,
                matched_count, snapshots_saved, pinnfeed_remaining, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                sports_queried,
                int(chainlink_active_count),
                int(matched_count),
                int(snapshots_saved),
                pinnfeed_remaining,
                error,
            ),
        )
        self.conn.commit()

    def get_last_poll_time(self) -> Optional[str]:
        row = self.conn.execute(
            "SELECT polled_at_utc FROM poll_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["polled_at_utc"] if row else None

    def get_last_in_plan_sports(self) -> List[str]:
        row = self.conn.execute(
            "SELECT sports_queried FROM poll_log WHERE sports_queried IS NOT NULL AND sports_queried != '' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row or not row["sports_queried"]:
            return []
        return [s.strip() for s in str(row["sports_queried"]).split(",") if s.strip()]

    def get_last_resolve_time(self) -> Optional[str]:
        row = self.conn.execute(
            "SELECT MAX(result_checked_utc) AS ts FROM events"
        ).fetchone()
        return row["ts"] if (row and row["ts"]) else None

    def get_upcoming_start_times(
        self, now_iso: Optional[str] = None, sports: Optional[List[str]] = None
    ) -> List[str]:
        cutoff = now_iso or to_iso_utc(now_utc())
        if sports:
            placeholders = ",".join("?" for _ in sports)
            rows = self.conn.execute(
                """
                SELECT start_time_utc FROM events
                WHERE start_time_utc > ?
                  AND (pinnfeed_event_id IS NOT NULL OR pinnfeed_sport IN ({}))
                ORDER BY start_time_utc ASC
                """.format(placeholders),
                [cutoff] + list(sports),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT start_time_utc FROM events
                WHERE start_time_utc > ?
                  AND pinnfeed_event_id IS NOT NULL
                ORDER BY start_time_utc ASC
                """,
                (cutoff,),
            ).fetchall()
        return [str(r["start_time_utc"]) for r in rows if r["start_time_utc"]]

    def get_recent_completed_events_with_snapshots(
        self, since_iso: str, min_snapshots: int = 2
    ) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        rows = self.conn.execute(
            """
            SELECT e.* FROM events e
            WHERE e.winner_side IS NOT NULL
              AND e.result_checked_utc >= ?
              AND (SELECT COUNT(*) FROM odds_snapshots s WHERE s.chainlink_id = e.chainlink_id) >= ?
            ORDER BY e.start_time_utc DESC
            """,
            (since_iso, int(min_snapshots)),
        ).fetchall()
        result: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
        for r in rows:
            ev = dict(r)
            snaps = self.get_event_snapshots(ev["chainlink_id"])
            result.append((ev, snaps))
        return result

    def get_db_summary(self) -> Dict[str, Any]:
        total_events = self.conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]
        matched_events = self.conn.execute(
            "SELECT COUNT(*) AS c FROM events WHERE pinnfeed_event_id IS NOT NULL"
        ).fetchone()["c"]
        completed_events = self.conn.execute(
            "SELECT COUNT(*) AS c FROM events WHERE winner_side IS NOT NULL"
        ).fetchone()["c"]
        total_snapshots = self.conn.execute("SELECT COUNT(*) AS c FROM odds_snapshots").fetchone()["c"]
        total_polls = self.conn.execute("SELECT COUNT(*) AS c FROM poll_log").fetchone()["c"]
        total_reports = self.conn.execute("SELECT COUNT(*) AS c FROM report_log").fetchone()["c"]
        last_poll_row = self.conn.execute(
            "SELECT * FROM poll_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "total_events": total_events,
            "matched_events": matched_events,
            "completed_events": completed_events,
            "total_snapshots": total_snapshots,
            "total_polls": total_polls,
            "total_reports": total_reports,
            "last_poll": dict(last_poll_row) if last_poll_row else None,
        }
