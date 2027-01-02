from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Dict, Optional, Tuple

import requests

from .chainlink import LEAGUE_TO_ESPN_PATH
from .config import now_utc, to_iso_utc
from .db import Database

logger = logging.getLogger(__name__)

ESPN_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/{path}/summary"


def compute_winner_side(
    market_type: str,
    home_score: int,
    away_score: int,
    chainlink_spread: Optional[float] = None,
) -> str:
    if market_type == "dnb":
        if home_score > away_score:
            return "home"
        if away_score > home_score:
            return "away"
        return "push"

    if market_type == "spread" and chainlink_spread is not None:
        adjusted = float(home_score) - float(away_score) + float(chainlink_spread)
        if adjusted > 1e-6:
            return "home"
        if adjusted < -1e-6:
            return "away"
        return "push"

    if home_score > away_score:
        return "home"
    if away_score > home_score:
        return "away"
    return "draw"


def fetch_espn_final_score(
    league: str, game_id: str, timeout: int = 15
) -> Optional[Tuple[int, int]]:
    espn_path = LEAGUE_TO_ESPN_PATH.get((league or "").upper())
    if not espn_path or not game_id:
        return None
    url = ESPN_SUMMARY_URL.format(path=espn_path)
    resp = requests.get(
        url,
        params={"event": str(game_id)},
        headers={"User-Agent": "Mozilla/5.0 (compatible; OddsTracker/1.0)"},
        timeout=timeout,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    header = data.get("header") or {}
    competitions = header.get("competitions") or []
    if not competitions:
        return None
    comp = competitions[0]
    status_type = (comp.get("status") or {}).get("type") or {}
    is_completed = bool(status_type.get("completed")) or str(status_type.get("name") or "") == "STATUS_FINAL"
    if not is_completed:
        return None

    home_score: Optional[int] = None
    away_score: Optional[int] = None
    for c in comp.get("competitors") or []:
        side = str(c.get("homeAway") or "").lower()
        score_raw = c.get("score")
        if score_raw is None or str(score_raw).strip() == "":
            continue
        try:
            score_val = int(float(str(score_raw)))
        except ValueError:
            continue
        if side == "home":
            home_score = score_val
        elif side == "away":
            away_score = score_val

    if home_score is None or away_score is None:
        return None
    return home_score, away_score


def resolve_pending_events(db: Database, delay_hours: float = 2.5) -> Dict[str, int]:
    cutoff = to_iso_utc(now_utc() - timedelta(hours=delay_hours))
    pending = db.get_events_pending_result(cutoff)
    resolved = 0
    errors = 0
    skipped = 0

    for ev in pending:
        league = str(ev.get("league") or "").upper()
        if league not in LEAGUE_TO_ESPN_PATH:
            skipped += 1
            continue
        try:
            score = fetch_espn_final_score(league, str(ev.get("game_id") or ev["chainlink_id"]))
            if score is not None:
                home_score, away_score = score
                winner = compute_winner_side(
                    str(ev.get("market_type") or "moneyline"),
                    home_score,
                    away_score,
                    ev.get("chainlink_spread"),
                )
                db.update_event_result(ev["chainlink_id"], home_score, away_score, winner)
                resolved += 1
                logger.info(
                    "Resolved %s [%s]: %d-%d -> %s",
                    ev.get("title"),
                    league,
                    away_score,
                    home_score,
                    winner,
                )
            else:
                db.update_event_result(ev["chainlink_id"], None, None, None)
        except Exception as exc:
            errors += 1
            logger.warning("Failed to resolve %s (%s): %s", ev["chainlink_id"], league, exc)
        time.sleep(0.3)

    return {"checked": len(pending), "resolved": resolved, "skipped": skipped, "errors": errors}
