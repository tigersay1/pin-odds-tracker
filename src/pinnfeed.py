from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

PINNFEED_BASE_URL = "https://pinnfeed.io/v1"


class PinnFeedError(RuntimeError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__("PinnFeed HTTP {} [{}]: {}".format(status_code, code, message))
        self.status_code = status_code
        self.code = code
        self.message = message


class PinnFeedClient:
    def __init__(self, api_key: str, min_interval_sec: float = 1.1, timeout: int = 60) -> None:
        self._session = requests.Session()
        self._session.headers.update(
            {
                "x-api-key": api_key,
                "Accept": "application/json",
                "User-Agent": "OddsTracker/1.0",
            }
        )
        self.min_interval_sec = float(min_interval_sec)
        self.timeout = int(timeout)
        self._last_request_ts = 0.0
        self.last_remaining: Optional[int] = None

    def _pace(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)

    def _request(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = PINNFEED_BASE_URL + path
        max_attempts = 2
        for attempt in range(max_attempts):
            self._pace()
            try:
                resp = self._session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                self._last_request_ts = time.monotonic()
                if attempt + 1 < max_attempts:
                    logger.warning("PinnFeed transient network error (%s); retrying in 2s", exc)
                    time.sleep(2.0)
                    continue
                raise
            self._last_request_ts = time.monotonic()

            rem = resp.headers.get("X-RateLimit-Remaining")
            if rem is not None and rem.isdigit():
                self.last_remaining = int(rem)

            if resp.status_code == 200:
                return resp.json()

            try:
                err_body = resp.json().get("error") or {}
            except ValueError:
                err_body = {}
            code = str(err_body.get("code") or "http_{}".format(resp.status_code))
            message = str(err_body.get("message") or resp.text[:200])

            if resp.status_code == 429 and code == "rate_limited" and attempt + 1 < max_attempts:
                retry_after = resp.headers.get("Retry-After")
                wait_sec = 2.0
                if retry_after:
                    try:
                        wait_sec = max(1.0, float(retry_after))
                    except ValueError:
                        wait_sec = 2.0
                logger.warning("PinnFeed rate_limited; waiting %.1fs before retry", wait_sec)
                time.sleep(wait_sec)
                continue

            raise PinnFeedError(resp.status_code, code, message)

        raise PinnFeedError(429, "rate_limited", "Retries exhausted")

    def get_account(self) -> Dict[str, Any]:
        return self._request("/account")

    def get_sports(self) -> List[Dict[str, Any]]:
        data = self._request("/sports")
        return list(data.get("sports") or [])

    def get_in_plan_sports(self) -> List[str]:
        sports = self.get_sports()
        return [str(s["slug"]) for s in sports if s.get("inPlan")]

    def get_prematch_odds(
        self,
        sport_slug: str,
        markets: str = "moneyline,spread",
        limit: int = 1000,
    ) -> Dict[str, Any]:
        offset = 0
        all_events: List[Dict[str, Any]] = []
        as_of: Optional[str] = None
        while True:
            page = self._request(
                "/odds",
                params={
                    "sport": sport_slug,
                    "market": markets,
                    "live": "false",
                    "main": "true",
                    "specials": "false",
                    "limit": limit,
                    "offset": offset,
                },
            )
            if as_of is None:
                as_of = page.get("asOf")
            batch = list(page.get("events") or [])
            all_events.extend(batch)
            total_count = int(page.get("count") or len(batch))
            if len(batch) < limit or offset + len(batch) >= total_count:
                break
            offset += len(batch)
        return {"asOf": as_of, "events": all_events}


def extract_full_game_market(
    pinn_event: Dict[str, Any], market_type: str
) -> Optional[Dict[str, Any]]:
    """Extract period=0 main prematch market for a regular event."""
    units = str(pinn_event.get("units") or "Regular")
    if units != "Regular":
        return None
    if pinn_event.get("special") is not None:
        return None
    if pinn_event.get("live"):
        return None

    target_type = "moneyline" if market_type == "dnb" else market_type
    markets = pinn_event.get("markets") or []
    target = None
    for m in markets:
        if (
            int(m.get("period", -1)) == 0
            and str(m.get("type") or "") == target_type
            and m.get("main") is True
            and not m.get("live")
        ):
            target = m
            break

    if target is None:
        return None

    outcomes: Dict[str, Dict[str, Any]] = {}
    for o in target.get("outcomes") or []:
        name = str(o.get("name") or "").lower()
        if name in ("home", "away", "draw"):
            outcomes[name] = o

    if "home" not in outcomes or "away" not in outcomes:
        return None

    if market_type == "dnb":
        p_home = outcomes["home"].get("fairProb")
        p_away = outcomes["away"].get("fairProb")
        if p_home is None or p_away is None:
            d_home = outcomes["home"].get("decimal")
            d_away = outcomes["away"].get("decimal")
            if d_home is None or d_away is None or float(d_home) <= 0 or float(d_away) <= 0:
                return None
            p_home = 1.0 / float(d_home)
            p_away = 1.0 / float(d_away)
        else:
            p_home = float(p_home)
            p_away = float(p_away)
            if p_home <= 0 or p_away <= 0:
                return None
        total = p_home + p_away
        dnb_home_fp = p_home / total
        dnb_away_fp = p_away / total
        return {
            "market_type": "dnb",
            "pinnacle_line": 0.0,
            "home_decimal": round(1.0 / dnb_home_fp, 4),
            "away_decimal": round(1.0 / dnb_away_fp, 4),
            "draw_decimal": None,
            "home_fair_prob": round(dnb_home_fp, 5),
            "away_fair_prob": round(dnb_away_fp, 5),
            "draw_fair_prob": None,
            "margin": float(target["margin"]) if target.get("margin") is not None else None,
            "max_stake": float(target["maxStake"]) if target.get("maxStake") is not None else None,
            "market_updated_at": target.get("updatedAt"),
        }

    line = target.get("line")
    if line is None and market_type == "spread":
        line = outcomes["home"].get("points")

    return {
        "market_type": market_type,
        "pinnacle_line": float(line) if line is not None else None,
        "home_decimal": float(outcomes["home"]["decimal"]) if outcomes["home"].get("decimal") is not None else None,
        "away_decimal": float(outcomes["away"]["decimal"]) if outcomes["away"].get("decimal") is not None else None,
        "draw_decimal": float(outcomes["draw"]["decimal"]) if "draw" in outcomes and outcomes["draw"].get("decimal") is not None else None,
        "home_fair_prob": float(outcomes["home"]["fairProb"]) if outcomes["home"].get("fairProb") is not None else None,
        "away_fair_prob": float(outcomes["away"]["fairProb"]) if outcomes["away"].get("fairProb") is not None else None,
        "draw_fair_prob": float(outcomes["draw"]["fairProb"]) if "draw" in outcomes and outcomes["draw"].get("fairProb") is not None else None,
        "margin": float(target["margin"]) if target.get("margin") is not None else None,
        "max_stake": float(target["maxStake"]) if target.get("maxStake") is not None else None,
        "market_updated_at": target.get("updatedAt"),
    }
