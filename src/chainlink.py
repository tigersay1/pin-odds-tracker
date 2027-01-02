from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from .config import MSK, now_utc, parse_iso_utc, to_iso_utc

CHAINLINK_ACTIVE_URL = "https://chainlink.club602.com/api/matchups/active"

LEAGUE_TO_PINNFEED_SPORT: Dict[str, str] = {
    "NBA": "basketball",
    "NBASL": "basketball",
    "MBB": "basketball",
    "WBB": "basketball",
    "WNBA": "basketball",
    "NHL": "hockey",
    "NFL": "american-football",
    "CFB": "american-football",
    "MLB": "baseball",
    "EPL": "soccer",
    "FRA": "soccer",
    "BRA": "soccer",
    "MLS": "soccer",
    "UCL": "soccer",
    "LALIGA": "soccer",
    "ESP": "soccer",
    "GER": "soccer",
    "BUNDESLIGA": "soccer",
    "ITA": "soccer",
    "SERIEA": "soccer",
    "NED": "soccer",
    "POR": "soccer",
    "MEX": "soccer",
    "SOCCER": "soccer",
    "ATP": "tennis",
    "WTA": "tennis",
    "UFC": "mma",
    "MMA": "mma",
    "PGA": "golf",
}

LEAGUE_TO_ESPN_PATH: Dict[str, str] = {
    "NBA": "basketball/nba",
    "MBB": "basketball/mens-college-basketball",
    "WBB": "basketball/womens-college-basketball",
    "WNBA": "basketball/wnba",
    "NHL": "hockey/nhl",
    "NFL": "football/nfl",
    "CFB": "football/college-football",
    "MLB": "baseball/mlb",
    "EPL": "soccer/eng.1",
    "FRA": "soccer/fra.1",
    "BRA": "soccer/bra.1",
    "MLS": "soccer/usa.1",
    "UCL": "soccer/uefa.champions",
    "ESP": "soccer/esp.1",
    "LALIGA": "soccer/esp.1",
    "GER": "soccer/ger.1",
    "BUNDESLIGA": "soccer/ger.1",
    "ITA": "soccer/ita.1",
    "SERIEA": "soccer/ita.1",
    "NED": "soccer/ned.1",
    "POR": "soccer/por.1",
    "MEX": "soccer/mex.1",
}


def parse_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def map_league_to_sport(league: str, image_url: Optional[str] = None) -> Optional[str]:
    lg = (league or "").strip().upper()
    if lg in LEAGUE_TO_PINNFEED_SPORT:
        return LEAGUE_TO_PINNFEED_SPORT[lg]
    url = (image_url or "").lower()
    if "/soccer/" in url:
        return "soccer"
    if "/nba/" in url or "/wnba/" in url:
        return "basketball"
    if "/nhl/" in url:
        return "hockey"
    if "/nfl/" in url:
        return "american-football"
    if "/mlb/" in url:
        return "baseball"
    if "/tennis/" in url:
        return "tennis"
    if "/ncaa/" in url and lg in ("MBB", "WBB"):
        return "basketball"
    if "/ncaa/" in url and lg == "CFB":
        return "american-football"
    return None


def _infer_soccer_score_spread(metadata: Dict[str, Any]) -> Optional[float]:
    home_type = str(metadata.get("homeScoreType") or "").upper()
    away_type = str(metadata.get("awayScoreType") or "").upper()
    home_val = parse_float(metadata.get("homeScoreValue"))
    away_val = parse_float(metadata.get("awayScoreValue"))

    if home_type == "WIN_BY" and home_val is not None:
        return -(home_val - 0.5)
    if away_type == "WIN_BY" and away_val is not None:
        return away_val - 0.5
    if home_type == "WIN_OR_DRAW":
        return 0.5
    if away_type == "WIN_OR_DRAW":
        return -0.5
    return None


def parse_matchup(raw: Dict[str, Any]) -> Dict[str, Any]:
    metadata = raw.get("metadata") or {}
    away_team = raw.get("awayTeam") or {}
    home_team = raw.get("homeTeam") or {}

    raw_type = str(raw.get("type") or "").upper()
    spread = parse_float(metadata.get("spread"))
    start_ms = int(raw.get("startTime") or 0)
    start_dt = datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc)
    league = str(raw.get("league") or "").upper()
    pinnfeed_sport = map_league_to_sport(league, away_team.get("image") or home_team.get("image"))

    if raw_type == "SPREAD":
        market_type = "spread"
        final_spread = spread
    elif raw_type == "SOCCER_SCORE":
        inferred = _infer_soccer_score_spread(metadata)
        final_spread = inferred if inferred is not None else spread
        if final_spread is not None:
            market_type = "spread"
        else:
            market_type = "dnb"
            final_spread = 0.0
    elif pinnfeed_sport == "soccer":
        market_type = "dnb"
        final_spread = 0.0
    else:
        market_type = "moneyline"
        final_spread = spread

    return {
        "chainlink_id": str(raw["id"]),
        "game_id": str(raw.get("gameId") or raw["id"]),
        "league": league,
        "pinnfeed_sport": pinnfeed_sport,
        "market_type": market_type,
        "raw_type": raw_type,
        "title": str(raw.get("title") or "").strip(),
        "away_team": str(away_team.get("name") or "").strip(),
        "away_short": str(away_team.get("shortName") or away_team.get("name") or "").strip(),
        "home_team": str(home_team.get("name") or "").strip(),
        "home_short": str(home_team.get("shortName") or home_team.get("name") or "").strip(),
        "chainlink_spread": final_spread,
        "start_time_utc": to_iso_utc(start_dt),
        "start_time_ms": start_ms,
        "status": str(raw.get("status") or ""),
        "featured": bool(raw.get("featured")),
        "ml_home": parse_float(metadata.get("mlHome")),
        "ml_away": parse_float(metadata.get("mlAway")),
    }


def fetch_active_matchups(
    window_hours: int = 36,
    apply_board_filter: bool = True,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    resp = requests.get(
        CHAINLINK_ACTIVE_URL,
        headers={"User-Agent": "Mozilla/5.0 (compatible; OddsTracker/1.0)"},
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    raw_items = payload.get("matchups") or []

    now_ms = int(now_utc().timestamp() * 1000)
    min_ms = now_ms - 3600 * 1000
    max_ms = now_ms + window_hours * 3600 * 1000

    parsed: List[Dict[str, Any]] = []
    for item in raw_items:
        if item.get("active") is False or item.get("abandoned"):
            continue
        status = str(item.get("status") or "")
        if status not in ("STATUS_SCHEDULED", "STATUS_DELAYED"):
            continue
        start_ms = int(item.get("startTime") or 0)
        if not (min_ms <= start_ms <= max_ms):
            continue

        ev = parse_matchup(item)
        if apply_board_filter and ev["league"] in ("MBB", "WBB") and not ev["featured"]:
            spread = ev["chainlink_spread"]
            has_tight_spread = spread is not None and abs(spread) <= 9.5
            has_both_ml = ev["ml_home"] is not None and ev["ml_away"] is not None
            if not (has_tight_spread or has_both_ml):
                continue

        parsed.append(ev)

    parsed.sort(key=lambda x: x["start_time_ms"])
    return parsed


def summarize_upcoming_sports(
    matchups: List[Dict[str, Any]],
    dt_msk: datetime,
    cutoff_hour_msk: int = 3,
) -> Tuple[List[Dict[str, Any]], datetime]:
    """
    Aggregate upcoming Chainlink matchups by PinnFeed sport for the next 24 hours
    (primary ranking key) and also track the subset before the next
    `cutoff_hour_msk`:00 MSK.
    """
    dt_local = dt_msk.astimezone(MSK)
    if dt_local.hour >= cutoff_hour_msk:
        cutoff_msk = (dt_local + timedelta(days=1)).replace(
            hour=cutoff_hour_msk, minute=0, second=0, microsecond=0
        )
    else:
        cutoff_msk = dt_local.replace(
            hour=cutoff_hour_msk, minute=0, second=0, microsecond=0
        )
    window_24h = dt_local + timedelta(hours=24)

    buckets: Dict[str, Dict[str, Any]] = {}
    for ev in matchups:
        start_raw = ev.get("start_time_utc")
        if not start_raw:
            continue
        try:
            start_msk = parse_iso_utc(str(start_raw)).astimezone(MSK)
        except Exception:
            continue
        if start_msk <= dt_local:
            continue

        in_cutoff = start_msk <= cutoff_msk
        in_24h = start_msk <= window_24h
        if not (in_cutoff or in_24h):
            continue

        sport = str(ev.get("pinnfeed_sport") or "other")
        league = str(ev.get("league") or "?")
        entry = buckets.get(sport)
        if entry is None:
            entry = {
                "sport": sport,
                "count_before_cutoff": 0,
                "leagues_before_cutoff": {},
                "count_next_24h": 0,
                "leagues_24h": {},
            }
            buckets[sport] = entry

        if in_cutoff:
            entry["count_before_cutoff"] += 1
            entry["leagues_before_cutoff"][league] = (
                entry["leagues_before_cutoff"].get(league, 0) + 1
            )
        if in_24h:
            entry["count_next_24h"] += 1
            entry["leagues_24h"][league] = entry["leagues_24h"].get(league, 0) + 1

    rows = sorted(
        buckets.values(),
        key=lambda r: (-r["count_next_24h"], -r["count_before_cutoff"], r["sport"]),
    )
    return rows, cutoff_msk
