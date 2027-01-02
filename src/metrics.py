from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SideStats:
    side: str
    label: str
    first_dec: Optional[float]
    current_dec: Optional[float]
    dec_drop: float
    drop_pct: float
    first_fair_prob: Optional[float]
    current_fair_prob: Optional[float]
    fair_prob_delta_pp: float


@dataclass
class EventMovement:
    chainlink_id: str
    league: str
    pinnfeed_sport: str
    market_type: str
    away_label: str
    home_label: str
    title: str
    start_time_utc: str
    start_time_ms: int
    snapshots_count: int
    snapshots: List[Dict[str, Any]]
    sides: Dict[str, SideStats]
    best_side: str
    best_side_label: str
    best_dec_drop: float
    best_drop_pct: float
    best_fair_prob_delta_pp: float
    chainlink_spread: Optional[float]
    first_line: Optional[float]
    current_line: Optional[float]
    line_shift: float
    edge_vs_chainlink: Optional[float]
    spread_shifted: bool
    shift_side: Optional[str]
    sort_score: float
    initial_chainlink_spread: Optional[float] = None
    chainlink_spread_shifted: bool = False
    winner_side: Optional[str] = None
    home_score: Optional[int] = None
    away_score: Optional[int] = None
    headline: str = field(default="")


def _calc_side_stats(
    side: str, label: str, first_snap: Dict[str, Any], last_snap: Dict[str, Any]
) -> Optional[SideStats]:
    dec_key = "{}_decimal".format(side)
    fp_key = "{}_fair_prob".format(side)
    first_dec = first_snap.get(dec_key)
    current_dec = last_snap.get(dec_key)
    if first_dec is None or current_dec is None:
        return None
    first_dec_f = float(first_dec)
    current_dec_f = float(current_dec)
    dec_drop = first_dec_f - current_dec_f
    drop_pct = (dec_drop / first_dec_f * 100.0) if first_dec_f > 0 else 0.0

    first_fp = first_snap.get(fp_key)
    current_fp = last_snap.get(fp_key)
    first_fp_f = float(first_fp) if first_fp is not None else None
    current_fp_f = float(current_fp) if current_fp is not None else None
    fp_delta_pp = (
        (current_fp_f - first_fp_f) * 100.0
        if (first_fp_f is not None and current_fp_f is not None)
        else 0.0
    )

    return SideStats(
        side=side,
        label=label,
        first_dec=first_dec_f,
        current_dec=current_dec_f,
        dec_drop=dec_drop,
        drop_pct=drop_pct,
        first_fair_prob=first_fp_f,
        current_fair_prob=current_fp_f,
        fair_prob_delta_pp=fp_delta_pp,
    )


def format_spread(value: Optional[float]) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 1e-6:
        return "{:+d}".format(int(round(value)))
    return "{:+.1f}".format(value)


def format_market_tag(market_type: str, chainlink_spread: Optional[float]) -> str:
    if market_type == "dnb":
        return "Фора 0"
    if market_type == "spread":
        return "ATS {}".format(format_spread(chainlink_spread))
    return "ML"


def compute_event_movement(
    event_row: Dict[str, Any], snapshots: List[Dict[str, Any]]
) -> Optional[EventMovement]:
    if not snapshots:
        return None

    first_snap = snapshots[0]
    last_snap = snapshots[-1]

    away_label = str(event_row.get("away_short") or event_row.get("away_team") or "Away")
    home_label = str(event_row.get("home_short") or event_row.get("home_team") or "Home")
    market_type = str(event_row.get("market_type") or last_snap.get("market_type") or "moneyline")
    sport = str(event_row.get("pinnfeed_sport") or "")

    sides: Dict[str, SideStats] = {}
    for side, label in (("home", home_label), ("away", away_label), ("draw", "Ничья")):
        st = _calc_side_stats(side, label, first_snap, last_snap)
        if st is not None:
            sides[side] = st

    if not sides:
        return None

    best_side_stat = max(sides.values(), key=lambda s: (s.dec_drop, s.fair_prob_delta_pp))

    cl_spread_raw = event_row.get("chainlink_spread")
    cl_spread = float(cl_spread_raw) if cl_spread_raw is not None else None
    init_cl_raw = event_row.get("initial_chainlink_spread")
    if init_cl_raw is not None:
        initial_cl_spread: Optional[float] = float(init_cl_raw)
    else:
        snap_cl_vals = [
            float(s["chainlink_line"])
            for s in snapshots
            if s.get("chainlink_line") is not None
        ]
        initial_cl_spread = snap_cl_vals[0] if snap_cl_vals else cl_spread
    cl_spread_shifted = (
        market_type == "spread"
        and initial_cl_spread is not None
        and cl_spread is not None
        and abs(cl_spread - initial_cl_spread) > 1e-6
    )

    first_line_raw = first_snap.get("pinnacle_line")
    curr_line_raw = last_snap.get("pinnacle_line")
    first_line = float(first_line_raw) if first_line_raw is not None else None
    curr_line = float(curr_line_raw) if curr_line_raw is not None else None

    line_shift = 0.0
    edge_vs_cl: Optional[float] = None
    spread_shifted = False
    shift_side: Optional[str] = None

    if market_type == "spread" and first_line is not None and curr_line is not None:
        line_shift = curr_line - first_line
        if cl_spread is not None:
            edge_vs_cl = curr_line - cl_spread
        if abs(line_shift) > 1e-6:
            spread_shifted = True
            # Negative home handicap shift (-7.5 -> -8.5) means money on HOME
            shift_side = "home" if line_shift < 0 else "away"

    if market_type == "spread" and spread_shifted and shift_side in sides:
        chosen = sides[shift_side]
        per_point_equiv = 0.60 if sport in ("hockey", "soccer") else 0.30
        line_equiv_drop = abs(line_shift) * per_point_equiv
        beyond_cl_bonus = 0.0
        if edge_vs_cl is not None:
            # Bonus if current Pinnacle line moved past Chainlink spread in the same direction as shift
            if shift_side == "home" and edge_vs_cl < 0:
                beyond_cl_bonus = abs(edge_vs_cl) * 0.05
            elif shift_side == "away" and edge_vs_cl > 0:
                beyond_cl_bonus = abs(edge_vs_cl) * 0.05
        sort_score = max(0.0, chosen.dec_drop) + line_equiv_drop + beyond_cl_bonus
    else:
        chosen = best_side_stat
        sort_score = max(0.0, chosen.dec_drop)

    # Headline text
    cl_display = (
        "{}→{}".format(format_spread(initial_cl_spread), format_spread(cl_spread))
        if cl_spread_shifted
        else format_spread(cl_spread)
    )
    if spread_shifted and curr_line is not None and first_line is not None:
        side_display = chosen.label
        cl_part = (
            " | {}: {}".format("CL" if cl_spread_shifted else "Chainlink", cl_display)
            if cl_spread is not None
            else ""
        )
        headline = "⚡ ФОРА: {} → {} ({}) | кэф: {:.2f} → {:.2f}{}".format(
            format_spread(first_line),
            format_spread(curr_line),
            side_display,
            chosen.first_dec or 0.0,
            chosen.current_dec or 0.0,
            cl_part,
        )
    elif len(snapshots) < 2:
        cl_part = (
            " | {}: {}".format("CL" if cl_spread_shifted else "Chainlink", cl_display)
            if market_type == "spread" and cl_spread is not None
            else ""
        )
        headline = "1 замер — ожидание динамики | {}: {:.2f}{}".format(
            chosen.label, chosen.current_dec or 0.0, cl_part
        )
    else:
        arrow = "▼" if chosen.dec_drop > 0 else ("▲" if chosen.dec_drop < 0 else "▬")
        fp_part = ""
        if chosen.first_fair_prob is not None and chosen.current_fair_prob is not None:
            fp_part = " | fairProb: {:.1f}% → {:.1f}% ({:+.1f} п.п.)".format(
                chosen.first_fair_prob * 100.0,
                chosen.current_fair_prob * 100.0,
                chosen.fair_prob_delta_pp,
            )
        cl_part = ""
        if market_type == "spread" and cl_spread is not None and curr_line is not None:
            if cl_spread_shifted:
                cl_part = " | CL: {} | Pin {}".format(cl_display, format_spread(curr_line))
            elif abs(curr_line - cl_spread) > 1e-6:
                cl_part = " | фора Pin {} vs CL {}".format(format_spread(curr_line), format_spread(cl_spread))
        headline = "{} {}: {:.2f} → {:.2f} ({:+.2f}){}{}".format(
            arrow,
            chosen.label,
            chosen.first_dec or 0.0,
            chosen.current_dec or 0.0,
            -chosen.dec_drop,
            fp_part,
            cl_part,
        )

    return EventMovement(
        chainlink_id=str(event_row["chainlink_id"]),
        league=str(event_row.get("league") or ""),
        pinnfeed_sport=sport,
        market_type=market_type,
        away_label=away_label,
        home_label=home_label,
        title=str(event_row.get("title") or "{} @ {}".format(away_label, home_label)),
        start_time_utc=str(event_row.get("start_time_utc") or ""),
        start_time_ms=int(event_row.get("start_time_ms") or 0),
        snapshots_count=len(snapshots),
        snapshots=snapshots,
        sides=sides,
        best_side=chosen.side,
        best_side_label=chosen.label,
        best_dec_drop=chosen.dec_drop,
        best_drop_pct=chosen.drop_pct,
        best_fair_prob_delta_pp=chosen.fair_prob_delta_pp,
        chainlink_spread=cl_spread,
        first_line=first_line,
        current_line=curr_line,
        line_shift=line_shift,
        edge_vs_chainlink=edge_vs_cl,
        spread_shifted=spread_shifted,
        shift_side=shift_side,
        sort_score=sort_score,
        initial_chainlink_spread=initial_cl_spread,
        chainlink_spread_shifted=cl_spread_shifted,
        winner_side=event_row.get("winner_side"),
        home_score=event_row.get("home_score"),
        away_score=event_row.get("away_score"),
        headline=headline,
    )


def sort_movements(movements: List[EventMovement]) -> List[EventMovement]:
    return sorted(
        movements,
        key=lambda m: (
            -m.sort_score,
            -abs(m.line_shift),
            -m.best_fair_prob_delta_pp,
            m.start_time_ms,
        ),
    )
