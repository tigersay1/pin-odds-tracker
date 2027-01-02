from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Set, Tuple

from .config import parse_iso_utc

# Multi-word/token aliases (keys are normalized lowercase strings)
SPORT_TEAM_ALIASES: Dict[Tuple[str, str], str] = {
    ("basketball", "spurs"): "san antonio spurs",
    ("soccer", "spurs"): "tottenham hotspur",
    ("soccer", "c palace"): "crystal palace",
}

TEAM_ALIASES: Dict[str, str] = {
    "man utd": "manchester united",
    "man united": "manchester united",
    "man city": "manchester city",
    "app state": "appalachian state",
    "appalachian st": "appalachian state",
    "georgia st": "georgia state",
    "ole miss": "mississippi",
    "smu": "southern methodist",
    "lsu": "louisiana state",
    "uconn": "connecticut",
    "southern miss": "southern mississippi",
    "unc": "north carolina",
    "usc": "southern california",
    "ucla": "california los angeles",
    "ucf": "central florida",
    "unlv": "nevada las vegas",
    "vcu": "virginia commonwealth",
    "byu": "brigham young",
    "tcu": "texas christian",
    "utep": "texas el paso",
    "utsa": "texas san antonio",
    "lmu": "loyola marymount",
    "st john s": "saint johns",
    "st johns": "saint johns",
    "st mary s": "saint marys",
    "st marys": "saint marys",
    "nottm forest": "nottingham forest",
    "wolves": "wolverhampton wanderers",
    "brighton": "brighton hove albion",
    "psg": "paris saint germain",
}

TOKEN_ALIASES: Dict[str, str] = {
    "utd": "united",
    "st": "state",
    "mt": "mount",
}

SOCCER_STOPWORDS: Set[str] = {"fc", "ac", "cf", "sc", "afc", "cfc", "rc", "cd", "ud", "sv", "bv", "fk", "sk"}

COMMON_DROP_WORDS: Set[str] = {"the", "and"}


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_name(name: str, sport: Optional[str] = None) -> str:
    s = strip_accents((name or "").lower())
    s = s.replace("&", " and ")
    s = re.sub(r"['’`]", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    if sport and (sport, s) in SPORT_TEAM_ALIASES:
        s = SPORT_TEAM_ALIASES[(sport, s)]
    elif s in TEAM_ALIASES:
        s = TEAM_ALIASES[s]

    tokens = s.split()
    out: List[str] = []
    for tok in tokens:
        if tok in COMMON_DROP_WORDS:
            continue
        if sport == "soccer" and tok in SOCCER_STOPWORDS:
            continue
        if tok == "st" and sport == "soccer":
            out.append("saint")
        else:
            out.append(TOKEN_ALIASES.get(tok, tok))

    joined = " ".join(out)
    if sport and (sport, joined) in SPORT_TEAM_ALIASES:
        joined = SPORT_TEAM_ALIASES[(sport, joined)]
    elif joined in TEAM_ALIASES:
        joined = TEAM_ALIASES[joined]
    return joined


def _token_similarity(a: str, b: str) -> float:
    ta = set(a.split())
    tb = set(b.split())
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if inter == 0:
        return 0.0
    jaccard = inter / float(len(ta | tb))
    containment = inter / float(min(len(ta), len(tb)))
    # Favor containment when one side is a subset (e.g., "Brighton" vs "Brighton Hove Albion")
    return max(jaccard, 0.88 * containment if inter >= 1 else 0.0)


def name_similarity(a: str, b: str, sport: Optional[str] = None) -> float:
    na = normalize_name(a, sport)
    nb = normalize_name(b, sport)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # Also check raw alias without soccer stopword stripping edge case
    seq = SequenceMatcher(None, na, nb).ratio()
    tok = _token_similarity(na, nb)
    # Prefix/substring check for unambiguous names (length >= 5)
    sub = 0.0
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 5 and shorter in longer:
        sub = 0.85
    # Check "st" as "saint" variant if "state" was produced
    alt_sim = 0.0
    if "state" in na or "state" in nb:
        na2 = na.replace("state", "saint")
        nb2 = nb.replace("state", "saint")
        if na2 == nb2:
            alt_sim = 1.0
        else:
            alt_sim = SequenceMatcher(None, na2, nb2).ratio()
    return max(seq, tok, sub, alt_sim)


def build_chainlink_team_variants(cl_event: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    away_variants: List[str] = []
    home_variants: List[str] = []

    def add_unique(lst: List[str], val: Optional[str]) -> None:
        v = (val or "").strip()
        if v and v not in lst:
            lst.append(v)

    title = str(cl_event.get("title") or "").strip()
    cleaned = re.sub(r"^who\s+will\s+win\?\s*", "", title, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*-\s*ats\s*$", "", cleaned, flags=re.IGNORECASE)
    if " @ " in cleaned:
        parts = cleaned.split(" @ ", 1)
        add_unique(away_variants, parts[0])
        add_unique(home_variants, parts[1])
    elif " vs. " in cleaned.lower():
        parts = re.split(r"\s+vs\.?\s+", cleaned, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) == 2:
            add_unique(away_variants, parts[0])
            add_unique(home_variants, parts[1])

    away_short = cl_event.get("away_short") or ""
    away_name = cl_event.get("away_team") or ""
    home_short = cl_event.get("home_short") or ""
    home_name = cl_event.get("home_team") or ""

    add_unique(away_variants, away_short)
    add_unique(away_variants, away_name)
    if away_short and away_name and away_short.lower() != away_name.lower():
        add_unique(away_variants, "{} {}".format(away_short, away_name))

    add_unique(home_variants, home_short)
    add_unique(home_variants, home_name)
    if home_short and home_name and home_short.lower() != home_name.lower():
        add_unique(home_variants, "{} {}".format(home_short, home_name))

    return away_variants, home_variants


def _best_variant_similarity(variants: List[str], candidate: str, sport: Optional[str]) -> float:
    if not variants or not candidate:
        return 0.0
    return max(name_similarity(v, candidate, sport) for v in variants)


def match_chainlink_to_pinnfeed(
    cl_event: Dict[str, Any],
    pinn_events_by_sport: Dict[str, List[Dict[str, Any]]],
    max_time_diff_sec: int = 14400,
) -> Optional[Tuple[Dict[str, Any], bool, float]]:
    """
    Find the best matching PinnFeed event for a Chainlink event.
    Returns (pinn_event, swapped, confidence) or None.
    When swapped is True, PinnFeed home corresponds to Chainlink away and vice versa.
    """
    sport = cl_event.get("pinnfeed_sport")
    if not sport:
        return None
    candidates = pinn_events_by_sport.get(sport) or []
    if not candidates:
        return None

    cl_start = parse_iso_utc(cl_event["start_time_utc"])
    away_variants, home_variants = build_chainlink_team_variants(cl_event)
    if not away_variants or not home_variants:
        return None

    best_tuple: Optional[Tuple[Dict[str, Any], bool, float]] = None
    best_score = -1.0

    for pf in candidates:
        if str(pf.get("units") or "Regular") != "Regular":
            continue
        if pf.get("special") is not None:
            continue
        if pf.get("live"):
            continue

        pf_start_raw = pf.get("startTime")
        if not pf_start_raw:
            continue
        pf_start = parse_iso_utc(pf_start_raw)
        diff_sec = abs((pf_start - cl_start).total_seconds())
        if diff_sec > max_time_diff_sec:
            continue

        pf_home = str(pf.get("home") or "")
        pf_away = str(pf.get("away") or "")

        time_bonus = 0.03 if diff_sec <= 5400 else 0.0

        # Normal orientation
        h_sim = _best_variant_similarity(home_variants, pf_home, sport)
        a_sim = _best_variant_similarity(away_variants, pf_away, sport)
        if min(h_sim, a_sim) >= 0.50:
            avg_sim = (h_sim + a_sim) / 2.0
            score = avg_sim + time_bonus
            if avg_sim >= 0.65 and score > best_score:
                best_score = score
                best_tuple = (pf, False, min(1.0, avg_sim))

        # Swapped orientation (neutral site / reversed home-away)
        h_sim_sw = _best_variant_similarity(home_variants, pf_away, sport)
        a_sim_sw = _best_variant_similarity(away_variants, pf_home, sport)
        if min(h_sim_sw, a_sim_sw) >= 0.50:
            avg_sim_sw = (h_sim_sw + a_sim_sw) / 2.0
            score_sw = avg_sim_sw + time_bonus - 0.005  # tiny tie-break favoring normal orientation
            if avg_sim_sw >= 0.65 and score_sw > best_score:
                best_score = score_sw
                best_tuple = (pf, True, min(1.0, avg_sim_sw))

    return best_tuple
