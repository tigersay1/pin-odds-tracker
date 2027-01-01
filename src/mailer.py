from __future__ import annotations

import html
import logging
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import MSK, AppConfig, parse_iso_utc
from .metrics import EventMovement, format_spread
from .stats import BucketStats, has_meaningful_move

logger = logging.getLogger(__name__)


def _sanitize_error(exc: Exception, secret: str) -> str:
    msg = str(exc)
    if secret:
        msg = msg.replace(secret, "<REDACTED>")
    return msg


def _recipients_list(email_to: str) -> List[str]:
    return [addr.strip() for addr in (email_to or "").split(",") if addr.strip()]


def build_email_subject(movements: List[EventMovement], generated_at_msk: datetime) -> str:
    ts = generated_at_msk.strftime("%d.%m %H:%M МСК")
    if not movements:
        return "[Pinnacle] Движение линии — {} (0 матчей)".format(ts)
    top = movements[0]
    if top.spread_shifted:
        top_part = "топ: {} {} ({} → {})".format(
            top.home_label,
            "фора",
            format_spread(top.first_line),
            format_spread(top.current_line),
        )
    elif top.best_dec_drop > 0:
        top_part = "топ: {} -{:.2f}".format(top.best_side_label, top.best_dec_drop)
    else:
        top_part = "ожидание динамики"
    return "[Pinnacle] Движение линии — {} ({} матчей | {})".format(
        ts, len(movements), top_part
    )


def build_html_report(
    movements: List[EventMovement],
    generated_at_msk: datetime,
    in_plan_sports: List[str],
    chart_paths: List[Path],
    inline_cids: Optional[List[str]] = None,
    unmatched_count: int = 0,
) -> str:
    ts = html.escape(generated_at_msk.strftime("%d.%m.%Y %H:%M МСК"))
    sports_str = html.escape(", ".join(in_plan_sports) if in_plan_sports else "—")
    unmatched_html = ""
    if unmatched_count > 0:
        unmatched_html = (
            '<div style="color:#94a3b8;font-size:13px;margin-top:4px;">'
            "Не сопоставлено с PinnFeed (вкл. другие виды спорта): {}</div>"
        ).format(unmatched_count)

    rows_html: List[str] = []
    for rank, mov in enumerate(movements, start=1):
        kick = parse_iso_utc(mov.start_time_utc).astimezone(MSK).strftime("%d.%m %H:%M")
        mkt = "ATS {}".format(format_spread(mov.chainlink_spread)) if mov.market_type == "spread" else "ML"
        if mov.spread_shifted:
            move_color = "#facc15"
        elif mov.best_dec_drop > 0.05:
            move_color = "#4ade80"
        else:
            move_color = "#cbd5e1"
        rows_html.append(
            "<tr>"
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#94a3b8;">{}</td>'
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#38bdf8;font-weight:bold;">{}</td>'
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#f8fafc;">{} @ {}</td>'
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#c084fc;">{}</td>'
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#cbd5e1;">{}</td>'
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:{};">{}</td>'
            "</tr>".format(
                rank,
                html.escape(mov.league),
                html.escape(mov.away_label),
                html.escape(mov.home_label),
                html.escape(mkt),
                html.escape(kick),
                move_color,
                html.escape(mov.headline),
            )
        )

    table_block = ""
    if rows_html:
        table_block = (
            '<table style="width:100%;border-collapse:collapse;margin-top:16px;font-size:13px;'
            'background:#1e293b;border-radius:8px;overflow:hidden;">'
            "<thead>"
            '<tr style="background:#0f172a;color:#94a3b8;text-align:left;">'
            '<th style="padding:10px;border-bottom:1px solid #334155;">#</th>'
            '<th style="padding:10px;border-bottom:1px solid #334155;">Лига</th>'
            '<th style="padding:10px;border-bottom:1px solid #334155;">Матч</th>'
            '<th style="padding:10px;border-bottom:1px solid #334155;">Рынок</th>'
            '<th style="padding:10px;border-bottom:1px solid #334155;">Старт МСК</th>'
            '<th style="padding:10px;border-bottom:1px solid #334155;">Движение</th>'
            "</tr>"
            "</thead>"
            "<tbody>{}</tbody>"
            "</table>"
        ).format("".join(rows_html))
    else:
        table_block = (
            '<p style="color:#94a3b8;margin-top:16px;">Нет активных сопоставленных матчей для отчёта.</p>'
        )

    charts_html: List[str] = []
    for idx, path in enumerate(chart_paths):
        if inline_cids and idx < len(inline_cids):
            src = "cid:{}".format(inline_cids[idx].strip("<>"))
        else:
            src = html.escape(path.name)
        charts_html.append(
            '<div style="margin-top:20px;">'
            '<div style="color:#94a3b8;font-size:12px;margin-bottom:6px;">Лист {} из {} ({})</div>'
            '<img src="{}" alt="{}" style="width:100%;max-width:1200px;border-radius:8px;'
            'border:1px solid #334155;display:block;" />'
            "</div>".format(idx + 1, len(chart_paths), html.escape(path.name), src, html.escape(path.name))
        )

    return (
        "<!DOCTYPE html>"
        '<html lang="ru"><head><meta charset="utf-8">'
        "<title>Движение линии Pinnacle — {}</title></head>"
        '<body style="margin:0;padding:20px;background:#0f172a;color:#e2e8f0;'
        'font-family:Segoe UI,Arial,sans-serif;">'
        '<div style="max-width:1200px;margin:0 auto;">'
        '<h2 style="margin:0 0 6px 0;color:#f8fafc;">Движение линии Pinnacle (Chainlink)</h2>'
        '<div style="color:#94a3b8;font-size:14px;">{} &bull; Виды спорта PinnFeed: {} &bull; '
        "Матчей: {}</div>"
        "{}"
        "{}"
        "{}"
        "</div></body></html>"
    ).format(ts, ts, sports_str, len(movements), unmatched_html, table_block, "".join(charts_html))


def _send_message_obj(config: AppConfig, msg: EmailMessage, timeout: int = 30) -> None:
    if not config.email_configured:
        raise ValueError(
            "SMTP settings are incomplete. Set smtp_host, smtp_user, smtp_password, and email_to."
        )
    context = ssl.create_default_context()
    use_ssl = config.smtp_use_ssl or config.smtp_port == 465
    try:
        if use_ssl:
            with smtplib.SMTP_SSL(
                config.smtp_host, config.smtp_port, context=context, timeout=timeout
            ) as server:
                server.login(config.smtp_user, config.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=timeout) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(config.smtp_user, config.smtp_password)
                server.send_message(msg)
    except Exception as exc:
        raise RuntimeError(
            "Email send failed ({}:{}): {}".format(
                config.smtp_host, config.smtp_port, _sanitize_error(exc, config.smtp_password)
            )
        ) from None


def send_email_report(
    config: AppConfig,
    subject: str,
    summary_text: str,
    html_body: str,
    chart_paths: List[Path],
    inline_cids: List[str],
    timeout: int = 45,
) -> None:
    recipients = _recipients_list(config.email_to)
    if not recipients:
        raise ValueError("email_to is empty.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.email_from or config.smtp_user
    msg["To"] = ", ".join(recipients)
    msg.set_content(summary_text)
    msg.add_alternative(html_body, subtype="html")

    html_part = msg.get_payload()[1]
    for path, cid in zip(chart_paths, inline_cids):
        cid_header = cid if cid.startswith("<") else "<{}>".format(cid)
        data = Path(path).read_bytes()
        html_part.add_related(
            data,
            maintype="image",
            subtype="png",
            cid=cid_header,
            filename=Path(path).name,
        )

    _send_message_obj(config, msg, timeout=timeout)


def generate_inline_cids(count: int) -> List[str]:
    return [make_msgid(domain="odds-tracker.local") for _ in range(count)]


def send_test_email(config: AppConfig, timeout: int = 30) -> None:
    recipients = _recipients_list(config.email_to)
    if not recipients:
        raise ValueError("email_to is empty.")

    msg = EmailMessage()
    msg["Subject"] = "[Pinnacle] Тест подключения почты"
    msg["From"] = config.email_from or config.smtp_user
    msg["To"] = ", ".join(recipients)
    msg.set_content(
        "Тестовое письмо: трекер движения линии Pinnacle (Chainlink) успешно подключён к почте."
    )
    _send_message_obj(config, msg, timeout=timeout)


def build_stats_email_subject(generated_at_msk: datetime, total_completed: int) -> str:
    return "[Pinnacle] Утренняя статистика гипотезы — {} ({} матчей)".format(
        generated_at_msk.strftime("%d.%m.%Y"), total_completed
    )


def _format_leagues_map(leagues_map: Dict[str, int]) -> str:
    if not leagues_map:
        return "—"
    parts = [
        "{}: {}".format(lg, cnt)
        for lg, cnt in sorted(leagues_map.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return ", ".join(parts)


def format_sport_forecast_text(
    sport_forecast: Optional[List[Dict[str, Any]]],
    cutoff_msk: Optional[datetime],
    in_plan_sports: Optional[List[str]] = None,
    generated_at_msk: Optional[datetime] = None,
) -> str:
    if not sport_forecast or cutoff_msk is None:
        return ""
    active = set(in_plan_sports or [])
    if generated_at_msk is not None:
        until_24h_str = (generated_at_msk + timedelta(hours=24)).strftime("%d.%m %H:%M МСК")
    else:
        until_24h_str = "ближайшие 24 ч"
    top_candidates = [
        r["sport"] for r in sport_forecast if r["sport"] != "other" and r["count_next_24h"] > 0
    ][:2]
    lines: List[str] = [
        "Виды спорта на Chainlink на ближайшие 24 ч до {} (рекомендация для PinnFeed):".format(
            until_24h_str
        )
    ]
    if top_candidates:
        if active and set(top_candidates).issubset(active):
            lines.append("Рекомендуемые топ-2 (за 24 ч): {} (уже включены в PinnFeed)".format(", ".join(top_candidates)))
        else:
            lines.append(
                "Рекомендуемые топ-2 (за 24 ч): {} (сейчас включены: {})".format(
                    ", ".join(top_candidates), ", ".join(sorted(active)) if active else "—"
                )
            )
    for row in sport_forecast:
        mark = " [ВКЛ]" if row["sport"] in active else ""
        lines.append(
            "  - {}{}: {} за 24 ч ({}) | до {}: {}".format(
                row["sport"],
                mark,
                row["count_next_24h"],
                _format_leagues_map(row.get("leagues_24h") or {}),
                cutoff_msk.strftime("%H:%M"),
                row["count_before_cutoff"],
            )
        )
    return "\n".join(lines)


def build_stats_html_report(
    buckets: List[BucketStats],
    recent_movements: List[EventMovement],
    generated_at_msk: datetime,
    total_completed: int,
    resolved_now: int,
    sport_forecast: Optional[List[Dict[str, Any]]] = None,
    cutoff_msk: Optional[datetime] = None,
    in_plan_sports: Optional[List[str]] = None,
) -> str:
    ts = html.escape(generated_at_msk.strftime("%d.%m.%Y %H:%M МСК"))

    forecast_section = ""
    if sport_forecast and cutoff_msk is not None:
        active = set(in_plan_sports or [])
        until_24h_str = html.escape(
            (generated_at_msk + timedelta(hours=24)).strftime("%d.%m %H:%M МСК")
        )
        top_candidates = [
            r["sport"] for r in sport_forecast if r["sport"] != "other" and r["count_next_24h"] > 0
        ][:2]
        if top_candidates:
            if active and set(top_candidates).issubset(active):
                rec_html = (
                    '<div style="color:#4ade80;font-size:13.5px;margin-top:6px;">'
                    "Топ-2 на ближайшие 24 ч: <b>{}</b> — уже включены в PinnFeed ✅</div>"
                ).format(html.escape(", ".join(top_candidates)))
            else:
                rec_html = (
                    '<div style="color:#facc15;font-size:13.5px;margin-top:6px;">'
                    "Рекомендуется выбрать в PinnFeed (за 24 ч): <b>{}</b> (сейчас включены: {})</div>"
                ).format(
                    html.escape(", ".join(top_candidates)),
                    html.escape(", ".join(sorted(active)) if active else "—"),
                )
        else:
            rec_html = ""

        fc_rows: List[str] = []
        top_set = set(top_candidates)
        for row in sport_forecast:
            sport_name = str(row["sport"])
            is_top = sport_name in top_set
            is_in_plan = sport_name in active
            row_bg = "background:#172554;" if is_top else ""
            status_html = (
                '<span style="color:#4ade80;font-weight:bold;">✅ Включён</span>'
                if is_in_plan
                else '<span style="color:#94a3b8;">—</span>'
            )
            fc_rows.append(
                '<tr style="{}">'
                '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:{};font-weight:bold;">{}</td>'
                '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#f8fafc;font-weight:bold;">{}</td>'
                '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#cbd5e1;">{}</td>'
                '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#94a3b8;">{}</td>'
                '<td style="padding:8px 10px;border-bottom:1px solid #334155;text-align:center;">{}</td>'
                "</tr>".format(
                    row_bg,
                    "#38bdf8" if is_top else "#e2e8f0",
                    html.escape(sport_name),
                    int(row["count_next_24h"]),
                    html.escape(_format_leagues_map(row.get("leagues_24h") or {})),
                    int(row["count_before_cutoff"]),
                    status_html,
                )
            )
        forecast_section = (
            '<div style="margin-top:16px;padding:14px 16px;background:#1e293b;border-radius:8px;border:1px solid #334155;">'
            '<h3 style="margin:0;color:#f8fafc;font-size:15px;">'
            "Виды спорта на Chainlink на ближайшие 24 ч (до {})</h3>"
            "{}"
            '<table style="width:100%;border-collapse:collapse;margin-top:10px;font-size:12.5px;">'
            '<thead><tr style="background:#0f172a;color:#94a3b8;text-align:left;">'
            '<th style="padding:8px 10px;border-bottom:1px solid #334155;">Вид спорта (PinnFeed)</th>'
            '<th style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;">За 24 ч</th>'
            '<th style="padding:8px 10px;border-bottom:1px solid #334155;">Лиги (за 24 ч)</th>'
            '<th style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;">До {} МСК</th>'
            '<th style="padding:8px 10px;border-bottom:1px solid #334155;text-align:center;">Статус в PinnFeed</th>'
            "</tr></thead>"
            "<tbody>{}</tbody></table></div>"
        ).format(
            until_24h_str,
            rec_html,
            html.escape(cutoff_msk.strftime("%H:%M")),
            "".join(fc_rows),
        )

    bucket_rows: List[str] = []
    for b in buckets:
        wlp = "{}-{}-{}".format(b.wins, b.losses, b.pushes)
        wr = "{:.1f}%".format(b.actual_winrate * 100.0) if b.actual_winrate is not None else "—"
        ofp = "{:.1f}%".format(b.mean_open_fair_prob * 100.0) if b.mean_open_fair_prob is not None else "—"
        cfp = "{:.1f}%".format(b.mean_close_fair_prob * 100.0) if b.mean_close_fair_prob is not None else "—"
        edge_str = "{:+.2f}".format(b.edge_vs_close_pp) if b.edge_vs_close_pp is not None else "—"
        rc_str = "{:+.1f}%".format(b.roi_at_close_pct) if b.roi_at_close_pct is not None else "—"
        ro_str = "{:+.1f}%".format(b.roi_at_open_pct) if b.roi_at_open_pct is not None else "—"
        zs = "{:+.2f}".format(b.z_score) if b.z_score is not None else "—"
        pv = "{:.4f}".format(b.p_value_one_sided) if b.p_value_one_sided is not None else "—"

        edge_color = (
            "#4ade80"
            if (b.edge_vs_close_pp is not None and b.edge_vs_close_pp > 0)
            else ("#f87171" if (b.edge_vs_close_pp is not None and b.edge_vs_close_pp < 0) else "#cbd5e1")
        )
        rc_color = (
            "#4ade80"
            if (b.roi_at_close_pct is not None and b.roi_at_close_pct > 0)
            else ("#f87171" if (b.roi_at_close_pct is not None and b.roi_at_close_pct < 0) else "#cbd5e1")
        )
        bucket_rows.append(
            "<tr>"
            '<td style="padding:8px 10px;border-bottom:1px solid #334155;color:#f8fafc;font-weight:bold;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#cbd5e1;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#cbd5e1;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#f8fafc;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#94a3b8;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#94a3b8;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:{};font-weight:bold;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:{};font-weight:bold;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#cbd5e1;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#94a3b8;">{}</td>'
            '<td style="padding:8px 8px;border-bottom:1px solid #334155;text-align:right;color:#94a3b8;">{}</td>'
            "</tr>".format(
                html.escape(b.label),
                b.total,
                html.escape(wlp),
                html.escape(wr),
                html.escape(ofp),
                html.escape(cfp),
                edge_color,
                html.escape(edge_str),
                rc_color,
                html.escape(rc_str),
                html.escape(ro_str),
                html.escape(zs),
                html.escape(pv),
            )
        )

    recent_rows: List[str] = []
    for mov in recent_movements[:50]:
        mkt = "ATS {}".format(format_spread(mov.chainlink_spread)) if mov.market_type == "spread" else "ML"
        score = (
            "{}:{}".format(mov.away_score, mov.home_score)
            if (mov.away_score is not None and mov.home_score is not None)
            else "—"
        )
        if not has_meaningful_move(mov):
            side_text = "—"
            res_text, res_color = "—", "#94a3b8"
        elif mov.winner_side == "push":
            side_text = mov.best_side_label
            res_text, res_color = "PUSH", "#facc15"
        elif mov.winner_side == mov.best_side:
            side_text = mov.best_side_label
            res_text, res_color = "WIN", "#4ade80"
        elif mov.winner_side is not None:
            side_text = mov.best_side_label
            res_text, res_color = "LOSS", "#f87171"
        else:
            side_text = mov.best_side_label
            res_text, res_color = "—", "#94a3b8"
        recent_rows.append(
            "<tr>"
            '<td style="padding:7px 10px;border-bottom:1px solid #334155;color:#38bdf8;font-weight:bold;">{}</td>'
            '<td style="padding:7px 10px;border-bottom:1px solid #334155;color:#f8fafc;">{} @ {}</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #334155;color:#c084fc;">{}</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #334155;text-align:center;color:#f8fafc;">{}</td>'
            '<td style="padding:7px 10px;border-bottom:1px solid #334155;color:#cbd5e1;">{}</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #334155;color:#e2e8f0;">{}</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #334155;text-align:center;color:{};font-weight:bold;">{}</td>'
            "</tr>".format(
                html.escape(mov.league),
                html.escape(mov.away_label),
                html.escape(mov.home_label),
                html.escape(mkt),
                html.escape(score),
                html.escape(mov.headline),
                html.escape(side_text),
                res_color,
                res_text,
            )
        )

    recent_section = ""
    if recent_rows:
        recent_section = (
            '<h3 style="margin:24px 0 8px 0;color:#f8fafc;">Недавно завершённые матчи (последние 30 ч)</h3>'
            '<table style="width:100%;border-collapse:collapse;font-size:12.5px;background:#1e293b;border-radius:8px;overflow:hidden;">'
            "<thead><tr style=\"background:#0f172a;color:#94a3b8;text-align:left;\">"
            '<th style="padding:9px 10px;border-bottom:1px solid #334155;">Лига</th>'
            '<th style="padding:9px 10px;border-bottom:1px solid #334155;">Матч</th>'
            '<th style="padding:9px 8px;border-bottom:1px solid #334155;">Рынок</th>'
            '<th style="padding:9px 8px;border-bottom:1px solid #334155;text-align:center;">Счёт</th>'
            '<th style="padding:9px 10px;border-bottom:1px solid #334155;">Движение линии</th>'
            '<th style="padding:9px 8px;border-bottom:1px solid #334155;">Сторона</th>'
            '<th style="padding:9px 8px;border-bottom:1px solid #334155;text-align:center;">Итог</th>'
            "</tr></thead>"
            "<tbody>{}</tbody></table>"
        ).format("".join(recent_rows))
    else:
        recent_section = (
            '<p style="color:#94a3b8;margin-top:20px;">За последние 30 часов новых завершённых матчей с ≥ 2 замерами нет.</p>'
        )

    return (
        "<!DOCTYPE html>"
        '<html lang="ru"><head><meta charset="utf-8">'
        "<title>Утренняя статистика гипотезы — {}</title></head>"
        '<body style="margin:0;padding:20px;background:#0f172a;color:#e2e8f0;'
        'font-family:Segoe UI,Arial,sans-serif;">'
        '<div style="max-width:1200px;margin:0 auto;">'
        '<h2 style="margin:0 0 6px 0;color:#f8fafc;">Утренняя статистика гипотезы (Pinnacle / Chainlink)</h2>'
        '<div style="color:#94a3b8;font-size:14px;">{} &bull; Всего завершённых матчей с движением (≥ 2 замеров): {} &bull; '
        "Подтянуто результатов сейчас: {}</div>"
        "{}"
        '<table style="width:100%;border-collapse:collapse;margin-top:16px;font-size:12.5px;'
        'background:#1e293b;border-radius:8px;overflow:hidden;">'
        "<thead><tr style=\"background:#0f172a;color:#94a3b8;text-align:right;\">"
        '<th style="padding:10px;border-bottom:1px solid #334155;text-align:left;">Фильтр</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">N</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">W-L-P</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">WR%</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">OpenFP%</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">CloseFP%</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">Edge п.п.</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">ROI Cl%</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">ROI Op%</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">z</th>'
        '<th style="padding:10px 8px;border-bottom:1px solid #334155;">p-val</th>'
        "</tr></thead>"
        "<tbody>{}</tbody></table>"
        "{}"
        "</div></body></html>"
    ).format(ts, ts, total_completed, resolved_now, forecast_section, "".join(bucket_rows), recent_section)


def send_stats_email(
    config: AppConfig,
    subject: str,
    plain_text: str,
    html_body: str,
    timeout: int = 30,
) -> None:
    recipients = _recipients_list(config.email_to)
    if not recipients:
        raise ValueError("email_to is empty.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.email_from or config.smtp_user
    msg["To"] = ", ".join(recipients)
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")
    _send_message_obj(config, msg, timeout=timeout)
