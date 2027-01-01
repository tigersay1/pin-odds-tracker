from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .db import Database
from .metrics import EventMovement, compute_event_movement


@dataclass
class BucketStats:
    label: str
    total: int
    wins: int
    losses: int
    pushes: int
    actual_winrate: Optional[float]
    mean_open_fair_prob: Optional[float]
    mean_close_fair_prob: Optional[float]
    edge_vs_close_pp: Optional[float]
    roi_at_close_pct: Optional[float]
    roi_at_open_pct: Optional[float]
    z_score: Optional[float]
    p_value_one_sided: Optional[float]


def _normal_one_sided_pvalue(z: float) -> float:
    """P(Z >= z) for standard normal Z."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def evaluate_bucket(label: str, items: List[EventMovement]) -> BucketStats:
    wins = 0
    losses = 0
    pushes = 0
    open_fps: List[float] = []
    close_fps: List[float] = []
    close_pnl = 0.0
    open_pnl = 0.0
    close_cnt = 0
    open_cnt = 0

    for m in items:
        if m.winner_side is None:
            continue
        side_stat = m.sides.get(m.best_side)
        if side_stat is None:
            continue

        if m.winner_side == "push":
            pushes += 1
            continue

        is_win = m.winner_side == m.best_side
        if is_win:
            wins += 1
        else:
            losses += 1

        if side_stat.first_fair_prob is not None:
            open_fps.append(side_stat.first_fair_prob)
        if side_stat.current_fair_prob is not None:
            close_fps.append(side_stat.current_fair_prob)

        if side_stat.current_dec is not None:
            close_pnl += (side_stat.current_dec - 1.0) if is_win else -1.0
            close_cnt += 1
        if side_stat.first_dec is not None:
            open_pnl += (side_stat.first_dec - 1.0) if is_win else -1.0
            open_cnt += 1

    graded = wins + losses
    if graded == 0:
        return BucketStats(
            label=label,
            total=len(items),
            wins=0,
            losses=0,
            pushes=pushes,
            actual_winrate=None,
            mean_open_fair_prob=None,
            mean_close_fair_prob=None,
            edge_vs_close_pp=None,
            roi_at_close_pct=None,
            roi_at_open_pct=None,
            z_score=None,
            p_value_one_sided=None,
        )

    actual_wr = wins / float(graded)
    mean_open_fp = (sum(open_fps) / len(open_fps)) if open_fps else None
    mean_close_fp = (sum(close_fps) / len(close_fps)) if close_fps else None
    edge_pp = ((actual_wr - mean_close_fp) * 100.0) if mean_close_fp is not None else None
    roi_close = (close_pnl / float(close_cnt) * 100.0) if close_cnt > 0 else None
    roi_open = (open_pnl / float(open_cnt) * 100.0) if open_cnt > 0 else None

    z_score: Optional[float] = None
    p_val: Optional[float] = None
    if mean_close_fp is not None and 0.0 < mean_close_fp < 1.0:
        se = math.sqrt(mean_close_fp * (1.0 - mean_close_fp) / float(graded))
        if se > 0:
            z_score = (actual_wr - mean_close_fp) / se
            p_val = _normal_one_sided_pvalue(z_score)

    return BucketStats(
        label=label,
        total=graded + pushes,
        wins=wins,
        losses=losses,
        pushes=pushes,
        actual_winrate=actual_wr,
        mean_open_fair_prob=mean_open_fp,
        mean_close_fair_prob=mean_close_fp,
        edge_vs_close_pp=edge_pp,
        roi_at_close_pct=roi_close,
        roi_at_open_pct=roi_open,
        z_score=z_score,
        p_value_one_sided=p_val,
    )


def has_meaningful_move(m: EventMovement) -> bool:
    """Return True if the event had any decimal drop (> 0) or spread shift."""
    return bool(m.spread_shifted or m.best_dec_drop > 1e-6)


def compute_hypothesis_report(
    movements: List[EventMovement], min_drop: float = 0.05
) -> List[BucketStats]:
    moved_only = [m for m in movements if has_meaningful_move(m)]
    buckets: List[Tuple[str, List[EventMovement]]] = [
        ("all (moved)", moved_only),
        ("drop >= {:.2f}".format(min_drop), [m for m in movements if m.best_dec_drop >= min_drop]),
    ]
    for thr in (0.05, 0.10, 0.15, 0.20, 0.30):
        lbl = "drop >= {:.2f}".format(thr)
        if lbl != buckets[1][0]:
            buckets.append((lbl, [m for m in movements if m.best_dec_drop >= thr]))
    buckets.append(
        ("spread_shift >= 0.5", [m for m in movements if m.spread_shifted and abs(m.line_shift) >= 0.5])
    )
    return [evaluate_bucket(lbl, items) for lbl, items in buckets]


def format_stats_table(buckets: List[BucketStats]) -> str:
    header = (
        f"{'Фильтр':<21} {'N':>4} {'W-L-P':>10} {'WR%':>7} {'OpenFP%':>8} "
        f"{'CloseFP%':>9} {'Edge п.п.':>10} {'ROI Cl%':>8} {'ROI Op%':>8} {'z':>6} {'p-val':>7}"
    )
    sep = "-" * len(header)
    lines = [header, sep]
    for b in buckets:
        wlp = "{}-{}-{}".format(b.wins, b.losses, b.pushes)
        wr = "{:.1f}%".format(b.actual_winrate * 100.0) if b.actual_winrate is not None else "—"
        ofp = "{:.1f}%".format(b.mean_open_fair_prob * 100.0) if b.mean_open_fair_prob is not None else "—"
        cfp = "{:.1f}%".format(b.mean_close_fair_prob * 100.0) if b.mean_close_fair_prob is not None else "—"
        edge = "{:+.2f}".format(b.edge_vs_close_pp) if b.edge_vs_close_pp is not None else "—"
        rc = "{:+.1f}%".format(b.roi_at_close_pct) if b.roi_at_close_pct is not None else "—"
        ro = "{:+.1f}%".format(b.roi_at_open_pct) if b.roi_at_open_pct is not None else "—"
        zs = "{:+.2f}".format(b.z_score) if b.z_score is not None else "—"
        pv = "{:.4f}".format(b.p_value_one_sided) if b.p_value_one_sided is not None else "—"
        lines.append(
            f"{b.label:<21} {b.total:>4} {wlp:>10} {wr:>7} {ofp:>8} "
            f"{cfp:>9} {edge:>10} {rc:>8} {ro:>8} {zs:>6} {pv:>7}"
        )
    return "\n".join(lines)


def run_stats_from_db(db: Database, min_drop: float = 0.05) -> Tuple[List[BucketStats], str]:
    pairs = db.get_completed_events_with_snapshots(min_snapshots=2)
    movements: List[EventMovement] = []
    for ev, snaps in pairs:
        m = compute_event_movement(ev, snaps)
        if m is not None:
            movements.append(m)
    buckets = compute_hypothesis_report(movements, min_drop=min_drop)
    return buckets, format_stats_table(buckets)
