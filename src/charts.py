from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

from .config import MSK, parse_iso_utc
from .metrics import EventMovement, format_spread

BG_COLOR = "#0f172a"
PANEL_COLOR = "#1e293b"
TEXT_COLOR = "#e2e8f0"
MUTED_COLOR = "#94a3b8"
GRID_COLOR = "#334155"
HOME_COLOR = "#38bdf8"
AWAY_COLOR = "#fb923c"
DRAW_COLOR = "#94a3b8"
LINE_COLOR = "#c084fc"
CL_LINE_COLOR = "#4ade80"


def _to_msk_naive_mpl(iso_utc: str) -> datetime:
    return parse_iso_utc(iso_utc).astimezone(MSK).replace(tzinfo=None)


def _configure_style() -> None:
    plt.rcParams["font.family"] = "DejaVu Sans"
    plt.rcParams["axes.edgecolor"] = GRID_COLOR
    plt.rcParams["axes.linewidth"] = 0.8


def _plot_single_event(ax: Any, rank: int, mov: EventMovement) -> None:
    ax.set_facecolor(PANEL_COLOR)
    ax.grid(True, color=GRID_COLOR, alpha=0.45, linestyle="--", linewidth=0.6)
    ax.tick_params(colors=TEXT_COLOR, labelsize=8)

    xs = [_to_msk_naive_mpl(s["captured_at_utc"]) for s in mov.snapshots]
    home_ys = [s.get("home_decimal") for s in mov.snapshots]
    away_ys = [s.get("away_decimal") for s in mov.snapshots]
    draw_ys = [s.get("draw_decimal") for s in mov.snapshots]
    has_draw = any(v is not None for v in draw_ys)

    is_single = len(xs) == 1
    if is_single:
        if home_ys[0] is not None:
            ax.scatter(xs, home_ys, color=HOME_COLOR, s=55, zorder=4, label="{} (H)".format(mov.home_label))
        if away_ys[0] is not None:
            ax.scatter(xs, away_ys, color=AWAY_COLOR, s=55, zorder=4, label="{} (A)".format(mov.away_label))
        if has_draw and draw_ys[0] is not None:
            ax.scatter(xs, draw_ys, color=DRAW_COLOR, s=45, zorder=4, label="Ничья")
    else:
        ax.plot(
            xs,
            home_ys,
            color=HOME_COLOR,
            marker="o",
            markersize=4.5,
            linewidth=2.0,
            label="{} (H)".format(mov.home_label),
        )
        ax.plot(
            xs,
            away_ys,
            color=AWAY_COLOR,
            marker="o",
            markersize=4.5,
            linewidth=2.0,
            label="{} (A)".format(mov.away_label),
        )
        if has_draw:
            ax.plot(
                xs,
                draw_ys,
                color=DRAW_COLOR,
                marker="o",
                markersize=3.5,
                linewidth=1.4,
                linestyle="--",
                label="Ничья",
            )

    # Annotate first and last decimal values
    for ys, color, offset_y in ((home_ys, HOME_COLOR, 7), (away_ys, AWAY_COLOR, -13), (draw_ys, DRAW_COLOR, 6)):
        valid_idx = [i for i, v in enumerate(ys) if v is not None]
        if not valid_idx:
            continue
        i0, i1 = valid_idx[0], valid_idx[-1]
        ax.annotate(
            "{:.2f}".format(float(ys[i0])),
            (xs[i0], float(ys[i0])),
            textcoords="offset points",
            xytext=(6, offset_y),
            fontsize=7.5,
            color=color,
            fontweight="bold",
        )
        if i1 != i0:
            ax.annotate(
                "{:.2f}".format(float(ys[i1])),
                (xs[i1], float(ys[i1])),
                textcoords="offset points",
                xytext=(-26, offset_y),
                fontsize=7.5,
                color=color,
                fontweight="bold",
            )

    all_dec = [float(v) for v in (home_ys + away_ys + draw_ys) if v is not None]
    if all_dec:
        d_lo, d_hi = min(all_dec), max(all_dec)
        d_pad = max(0.08, (d_hi - d_lo) * 0.14)
        ax.set_ylim(max(1.01, d_lo - d_pad), d_hi + d_pad)

    ax.set_ylabel("Коэффициент (dec)", color=MUTED_COLOR, fontsize=8)

    # Right axis for spread line movement or difference vs Chainlink
    lines_raw = [s.get("pinnacle_line") for s in mov.snapshots]
    valid_lines = [float(v) for v in lines_raw if v is not None]
    cl_lines_raw = [s.get("chainlink_line") for s in mov.snapshots]
    valid_cl_lines = [float(v) for v in cl_lines_raw if v is not None]
    show_line_axis = False
    if mov.market_type == "spread" and valid_lines:
        cl_diff = mov.chainlink_spread is not None and any(
            abs(v - mov.chainlink_spread) > 1e-6 for v in valid_lines
        )
        if mov.spread_shifted or cl_diff or mov.chainlink_spread_shifted:
            show_line_axis = True

    legend_handles, legend_labels = ax.get_legend_handles_labels()
    if show_line_axis:
        ax2 = ax.twinx()
        ax2.tick_params(colors=LINE_COLOR, labelsize=8)
        ax2.spines["right"].set_color(LINE_COLOR)
        ax2.spines["top"].set_color(GRID_COLOR)
        line_xs = [xs[i] for i, v in enumerate(lines_raw) if v is not None]
        line_ys = [float(v) for v in lines_raw if v is not None]
        h_pin = ax2.step(
            line_xs,
            line_ys,
            where="post",
            color=LINE_COLOR,
            linestyle="--",
            linewidth=1.8,
            label="Фора Pin (H)",
        )[0]
        legend_handles.append(h_pin)
        legend_labels.append("Фора Pin (H)")
        all_line_vals = list(line_ys)
        cl_step_needed = len({round(v, 4) for v in valid_cl_lines}) >= 2
        if cl_step_needed:
            cl_xs = [xs[i] for i, v in enumerate(cl_lines_raw) if v is not None]
            cl_ys = [float(v) for v in cl_lines_raw if v is not None]
            cl_label = "Chainlink {}→{}".format(
                format_spread(cl_ys[0]), format_spread(cl_ys[-1])
            )
            h_cl = ax2.step(
                cl_xs,
                cl_ys,
                where="post",
                color=CL_LINE_COLOR,
                linestyle=":",
                linewidth=1.8,
                label=cl_label,
            )[0]
            legend_handles.append(h_cl)
            legend_labels.append(cl_label)
            all_line_vals.extend(cl_ys)
        elif mov.chainlink_spread is not None:
            cl_label = (
                "Chainlink {}→{}".format(
                    format_spread(mov.initial_chainlink_spread),
                    format_spread(mov.chainlink_spread),
                )
                if mov.chainlink_spread_shifted
                else "Chainlink {}".format(format_spread(mov.chainlink_spread))
            )
            h_cl = ax2.axhline(
                mov.chainlink_spread,
                color=CL_LINE_COLOR,
                linestyle=":",
                linewidth=1.6,
                label=cl_label,
            )
            legend_handles.append(h_cl)
            legend_labels.append(cl_label)
            all_line_vals.append(mov.chainlink_spread)
        ax2.set_ylabel("Фора Home", color=LINE_COLOR, fontsize=8)
        lo, hi = min(all_line_vals), max(all_line_vals)
        pad = max(0.5, (hi - lo) * 0.35)
        ax2.set_ylim(lo - pad, hi + pad)

    # X axis formatting
    if len(xs) == 1:
        ax.set_xticks(xs)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M"))
    else:
        span_hours = (xs[-1] - xs[0]).total_seconds() / 3600.0
        fmt = "%d.%m %H:%M" if span_hours >= 20 else "%H:%M"
        ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt))
        if span_hours <= 12:
            step = 1 if span_hours <= 5 else 2
            ax.xaxis.set_major_locator(mdates.HourLocator(interval=step))
        else:
            ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=6))
    for lbl in ax.get_xticklabels():
        lbl.set_rotation(15)
        lbl.set_ha("right")

    # Titles
    kick_msk = parse_iso_utc(mov.start_time_utc).astimezone(MSK).strftime("%d.%m %H:%M МСК")
    mkt_tag = (
        "ATS {}".format(format_spread(mov.chainlink_spread))
        if mov.market_type == "spread"
        else "ML"
    )
    title_line = "#{} [{}] {} @ {}   •   {}   •   {}".format(
        rank, mov.league, mov.away_label, mov.home_label, mkt_tag, kick_msk
    )
    ax.text(
        0.0,
        1.11,
        title_line,
        transform=ax.transAxes,
        color=TEXT_COLOR,
        fontsize=9.5,
        fontweight="bold",
        va="bottom",
    )
    sub_color = "#facc15" if mov.spread_shifted else (CL_LINE_COLOR if mov.best_dec_drop > 0.05 else MUTED_COLOR)
    ax.text(
        0.0,
        1.03,
        mov.headline,
        transform=ax.transAxes,
        color=sub_color,
        fontsize=8.2,
        va="bottom",
    )

    ax.legend(
        legend_handles,
        legend_labels,
        loc="upper left",
        fontsize=7,
        facecolor=BG_COLOR,
        edgecolor=GRID_COLOR,
        labelcolor=TEXT_COLOR,
        framealpha=0.85,
        ncol=min(4, max(1, len(legend_labels))),
    )


def generate_report_charts(
    movements: List[EventMovement],
    report_dir: Path,
    charts_per_sheet: int = 4,
    generated_at_msk: datetime = None,
) -> List[Path]:
    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    if not movements:
        return []

    _configure_style()
    per_sheet = max(1, int(charts_per_sheet))
    total_sheets = int(math.ceil(len(movements) / float(per_sheet)))
    ts_str = (generated_at_msk or datetime.now(MSK)).strftime("%d.%m.%Y %H:%M МСК")

    paths: List[Path] = []
    for sheet_idx in range(total_sheets):
        chunk = movements[sheet_idx * per_sheet : (sheet_idx + 1) * per_sheet]
        cols = 1 if len(chunk) == 1 else 2
        rows = 1 if len(chunk) <= 2 else int(math.ceil(len(chunk) / 2.0))
        fig_h = 5.6 if rows == 1 else 10.5
        fig, axes = plt.subplots(rows, cols, figsize=(16, fig_h), facecolor=BG_COLOR)
        if rows == 1 and cols == 1:
            axes_list = [axes]
        else:
            axes_list = list(axes.flat)

        for i, mov in enumerate(chunk):
            rank = sheet_idx * per_sheet + i + 1
            _plot_single_event(axes_list[i], rank, mov)

        for j in range(len(chunk), len(axes_list)):
            axes_list[j].set_visible(False)

        fig.suptitle(
            "Движение линии Pinnacle (Chainlink)  |  {}  |  Лист {}/{}".format(
                ts_str, sheet_idx + 1, total_sheets
            ),
            color=TEXT_COLOR,
            fontsize=12.5,
            fontweight="bold",
            y=0.985,
        )
        fig.subplots_adjust(
            left=0.055,
            right=0.945,
            top=0.77 if rows == 1 else 0.86,
            bottom=0.11 if rows == 1 else 0.08,
            wspace=0.22,
            hspace=0.48,
        )

        out_path = report_dir / "sheet_{:02d}.png".format(sheet_idx + 1)
        fig.savefig(str(out_path), dpi=140, facecolor=BG_COLOR)
        plt.close(fig)
        paths.append(out_path)

    return paths


def build_text_summary(
    movements: List[EventMovement],
    generated_at_msk: datetime,
    in_plan_sports: List[str],
    unmatched_count: int = 0,
) -> str:
    lines: List[str] = [
        "📊 Отчёт движения линии Pinnacle — {}".format(generated_at_msk.strftime("%d.%m.%Y %H:%M МСК")),
        "Активные виды спорта PinnFeed: {}".format(", ".join(in_plan_sports) if in_plan_sports else "—"),
        "Отслеживаемых матчей (предстоящих): {}".format(len(movements)),
    ]
    if unmatched_count > 0:
        lines.append("Не сопоставлено с PinnFeed (вкл. другие виды спорта): {}".format(unmatched_count))
    lines.append("")

    if not movements:
        lines.append("Нет активных сопоставленных матчей для отчёта.")
        lines.append(
            "Проверьте, какие виды спорта включены в личном кабинете PinnFeed "
            "(на Free доступны 2 вида спорта)."
        )
        return "\n".join(lines)

    for rank, mov in enumerate(movements, start=1):
        kick = parse_iso_utc(mov.start_time_utc).astimezone(MSK).strftime("%d.%m %H:%M")
        mkt = "ATS {}".format(format_spread(mov.chainlink_spread)) if mov.market_type == "spread" else "ML"
        lines.append(
            "{}. [{}] {} @ {} ({}, {}) — {}".format(
                rank, mov.league, mov.away_label, mov.home_label, mkt, kick, mov.headline
            )
        )
    return "\n".join(lines)


def save_report_artifacts(
    movements: List[EventMovement],
    report_dir: Path,
    summary_text: str,
    generated_at_msk: datetime,
) -> None:
    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "summary.txt").write_text(summary_text, encoding="utf-8")

    payload: Dict[str, Any] = {
        "generated_at_msk": generated_at_msk.isoformat(),
        "events_count": len(movements),
        "events": [
            {
                "chainlink_id": m.chainlink_id,
                "league": m.league,
                "pinnfeed_sport": m.pinnfeed_sport,
                "market_type": m.market_type,
                "away_label": m.away_label,
                "home_label": m.home_label,
                "start_time_utc": m.start_time_utc,
                "snapshots_count": m.snapshots_count,
                "best_side": m.best_side,
                "best_side_label": m.best_side_label,
                "best_dec_drop": round(m.best_dec_drop, 4),
                "best_drop_pct": round(m.best_drop_pct, 2),
                "best_fair_prob_delta_pp": round(m.best_fair_prob_delta_pp, 2),
                "chainlink_spread": m.chainlink_spread,
                "first_line": m.first_line,
                "current_line": m.current_line,
                "line_shift": m.line_shift,
                "spread_shifted": m.spread_shifted,
                "sort_score": round(m.sort_score, 4),
                "headline": m.headline,
            }
            for m in movements
        ],
    }
    (report_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
