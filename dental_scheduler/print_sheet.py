"""Authentic Clinic Weekly Paper Roster Data Builder & Offline A4 HTML Print Generator."""

from __future__ import annotations

import datetime as dt
import html
from pathlib import Path
from typing import Any, Optional, Union

from dental_scheduler.models import (
    AppState,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    DOCTOR_PALETTE,
    PERIODS,
    WEEKDAY_ZH,
    month_days,
    month_week_labels,
    week_index_for_date,
)
from dental_scheduler.solver import ScheduleResult


def build_weekly_sheet_data(
    state: AppState,
    result: Optional[ScheduleResult],
    week_idx: int,
) -> dict[str, Any]:
    """Build structured data for one Mon-Sat weekly roster matching the clinic's paper sheet."""
    week_labels = month_week_labels(state.year, state.month, exclude_sunday=True)
    week_label = week_labels.get(week_idx, f"第{week_idx}週")

    # Collect Mon-Sat dates belonging to week_idx
    dates_in_week: list[str] = []
    for d_str in month_days(state.year, state.month):
        d = dt.date.fromisoformat(d_str)
        if d.weekday() == 6:
            continue
        if week_index_for_date(d_str) == week_idx:
            dates_in_week.append(d_str)

    # Index clinics by (date, period, doctor_code)
    doc_order = state.active_doctor_codes() or list(DOCTOR_ORDER)
    clinics_dpd: dict[tuple[str, str, str], Any] = {}
    for c in state.active_clinics():
        clinics_dpd[(c.date, c.period, c.doctor_code)] = c

    gap_map = {g.task_id: g for g in (result.gaps if result else [])}
    clinic_assign = result.clinic_assignments if result else {}
    role_assign = result.role_assignments if result else {}

    sat_doctors_set: set[str] = {d for d in ("K", "C") if d in doc_order}
    days_data: list[dict[str, Any]] = []

    # Track assistant clinic counts and active weekdays within this week
    asst_week_clinics: dict[str, int] = {a.name: 0 for a in state.active_assistants()}
    asst_work_days: dict[str, set[int]] = {a.name: set() for a in state.active_assistants()}

    for d_str in dates_in_week:
        d = dt.date.fromisoformat(d_str)
        wd = d.weekday()  # 0..5
        periods_data: dict[str, Any] = {}

        for period in PERIODS:
            doc_entries: dict[str, dict[str, Any]] = {}
            for doc_code in doc_order:
                c = clinics_dpd.get((d_str, period, doc_code))
                if c is None:
                    doc_entries[doc_code] = {
                        "is_open": False,
                        "time_hint": "",
                        "assistants": [],
                        "locked": [],
                        "has_gap": False,
                        "gap_text": "",
                    }
                else:
                    if wd == 5:
                        sat_doctors_set.add(doc_code)
                    def_start, _ = DEFAULT_PERIOD_TIMES[period]
                    time_hint = f"▲{c.start_time}" if c.start_time != def_start else ""
                    assigned = list(clinic_assign.get(c.id, []))
                    for a_name in assigned:
                        if a_name in asst_week_clinics:
                            asst_week_clinics[a_name] += 1
                            asst_work_days[a_name].add(wd)
                    g = gap_map.get(c.id)
                    doc_entries[doc_code] = {
                        "is_open": True,
                        "time_hint": time_hint,
                        "assistants": assigned,
                        "locked": list(c.locked_assistants),
                        "has_gap": g is not None,
                        "gap_text": g.summary if g is not None else "",
                    }

            duty_id = f"{d_str}_{period}_duty"
            duty_list = list(role_assign.get(duty_id, state.role_locks.get(duty_id, [])))
            # 櫃台（門診人員）另行分開排班，本程式不填入櫃台人員，僅保留紙本空白手寫欄
            counter_list: list[str] = []

            periods_data[period] = {
                "doctors": doc_entries,
                "duty": duty_list,
                "counter": counter_list,
            }

        days_data.append(
            {
                "date": d_str,
                "short_date": f"{d.month}/{d.day}",
                "weekday": wd,
                "weekday_zh": WEEKDAY_ZH[wd],
                "periods": periods_data,
            }
        )

    # Weekly assistant summary (shown in Saturday evening box, matching IMG_3516/3520)
    week_wds = [dt.date.fromisoformat(ds).weekday() for ds in dates_in_week]
    weekly_assistant_summary: list[dict[str, Any]] = []
    for a in state.active_assistants():
        worked = asst_work_days.get(a.name, set())
        off_wds = [WEEKDAY_ZH[w] for w in week_wds if w not in worked]
        weekly_assistant_summary.append(
            {
                "name": a.name,
                "clinic_count": asst_week_clinics.get(a.name, 0),
                "off_weekdays": off_wds,
            }
        )

    sat_doctors = [d for d in doc_order if d in sat_doctors_set]
    return {
        "year": state.year,
        "month": state.month,
        "week_idx": week_idx,
        "week_label": week_label,
        "days": days_data,
        "doc_order": doc_order,
        "sat_doctors": sat_doctors,
        "weekly_assistant_summary": weekly_assistant_summary,
    }


def _render_doctor_cell_html(doc_info: dict[str, Any], show_time_hints: bool) -> str:
    if not doc_info["is_open"]:
        return '<td class="doc-cell closed-cell"><div class="slash">/</div></td>'

    parts: list[str] = []
    if show_time_hints and doc_info["time_hint"]:
        parts.append(f'<div class="time-hint">{html.escape(doc_info["time_hint"])}</div>')

    locked_set = set(doc_info["locked"])
    for name in doc_info["assistants"]:
        cls = "asst-name locked" if name in locked_set else "asst-name"
        parts.append(f'<div class="{cls}">{html.escape(name)}</div>')

    if not doc_info["assistants"] and doc_info["locked"]:
        for name in doc_info["locked"]:
            parts.append(f'<div class="asst-name locked">{html.escape(name)}</div>')

    if doc_info["has_gap"]:
        parts.append(f'<div class="gap-tag">⚠ {html.escape(doc_info["gap_text"])}</div>')

    return f'<td class="doc-cell open-cell">{"".join(parts)}</td>'


def _doctor_print_palette(code: str, state: Optional[AppState]) -> dict[str, str]:
    if code in DOCTOR_PALETTE:
        return DOCTOR_PALETTE[code]
    rule = state.doctor_rules.get(code) if state else None
    solid = rule.color if (rule and rule.color) else "#475569"
    h = solid.lstrip("#")
    if len(h) == 6:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        tint = f"#{int(255*0.88+r*0.12):02X}{int(255*0.88+g*0.12):02X}{int(255*0.88+b*0.12):02X}"
        text = f"#{int(r*0.62):02X}{int(g*0.62):02X}{int(b*0.62):02X}"
        return {"solid": solid, "fg": "#FFFFFF", "tint": tint, "text": text}
    return {"solid": "#475569", "fg": "#FFFFFF", "tint": "#F1F5F9", "text": "#0F172A"}


def _render_period_block_html(
    period_data: dict[str, Any],
    doc_codes: list[str],
    show_time_hints: bool,
    state: AppState,
) -> str:
    hdr_cells: list[str] = []
    body_cells: list[str] = []
    for code in doc_codes:
        pal = _doctor_print_palette(code, state)
        doc_label = "Dr.I" if code == "L" else f"Dr.{code}"
        # Use tint header with crisp dark text like printed sheet, plus solid top accent
        hdr_cells.append(
            f'<th class="doc-subhdr" style="background:{pal["tint"]};color:{pal.get("text","#0F172A")};border-top:2.5px solid {pal["solid"]};">{doc_label}</th>'
        )
        body_cells.append(_render_doctor_cell_html(period_data["doctors"][code], show_time_hints))

    duty_txt = " ".join(period_data["duty"]) if period_data["duty"] else ""
    counter_txt = " ".join(period_data["counter"]) if period_data["counter"] else ""
    colspan = len(doc_codes)

    return (
        f'<table class="inner-period">'
        f'<tr>{"".join(hdr_cells)}</tr>'
        f'<tr class="staff-row">{"".join(body_cells)}</tr>'
        f'<tr><td class="role-row" colspan="{colspan}"><span class="role-lbl">值日生</span> {html.escape(duty_txt)}</td></tr>'
        f'<tr><td class="role-row" colspan="{colspan}"><span class="role-lbl">櫃台</span> {html.escape(counter_txt)}</td></tr>'
        f'</table>'
    )


def generate_printable_html(
    state: AppState,
    result: Optional[ScheduleResult],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
) -> str:
    """Generate offline self-contained A4 portrait HTML matching the clinic's paper weekly roster."""
    all_weeks = sorted(month_week_labels(state.year, state.month, exclude_sunday=True).keys())
    target_weeks = week_indices if week_indices else all_weeks

    pages_html: list[str] = []
    for w_idx in target_weeks:
        wdata = build_weekly_sheet_data(state, result, w_idx)
        rows_html: list[str] = []

        for day in wdata["days"]:
            is_sat = day["weekday"] == 5
            date_cell = (
                f'<td class="date-cell">'
                f'<div class="d-num">{html.escape(day["short_date"])}</div>'
                f'<div class="d-wd">({html.escape(day["weekday_zh"])})</div>'
                f'</td>'
            )

            if not is_sat:
                week_docs = wdata["doc_order"]
                am_html = _render_period_block_html(day["periods"]["AM"], week_docs, show_time_hints, state)
                pm_html = _render_period_block_html(day["periods"]["PM"], week_docs, show_time_hints, state)
                eve_html = _render_period_block_html(day["periods"]["EVE"], week_docs, show_time_hints, state)
            else:
                sat_docs = wdata["sat_doctors"]
                am_html = _render_period_block_html(day["periods"]["AM"], sat_docs, show_time_hints, state)
                pm_html = _render_period_block_html(day["periods"]["PM"], sat_docs, show_time_hints, state)
                # Saturday Evening: Weekly Assistant Clinic Count Summary (2 columns)
                sum_items: list[str] = []
                for item in wdata["weekly_assistant_summary"]:
                    off_str = "".join(item["off_weekdays"])
                    off_badge = f'<span class="sum-off">{html.escape(off_str)}</span>' if off_str else ""
                    sum_items.append(
                        f'<div class="sum-item">'
                        f'<span class="sum-name">{html.escape(item["name"])}</span> '
                        f'<span class="sum-cnt">{item["clinic_count"]}診</span> '
                        f'{off_badge}'
                        f'</div>'
                    )
                eve_html = (
                    f'<div class="sat-summary-box">'
                    f'<div class="sat-sum-title">本週助理診數統計</div>'
                    f'<div class="sat-sum-grid">{"".join(sum_items)}</div>'
                    f'</div>'
                )

            rows_html.append(
                f'<tr>{date_cell}<td class="period-td">{am_html}</td><td class="period-td">{pm_html}</td><td class="period-td">{eve_html}</td></tr>'
            )

        pages_html.append(
            f'<section class="sheet-page">'
            f'<div class="sheet-title">{state.year} 年 {state.month} 月｜{html.escape(wdata["week_label"])} 牙科助理班表</div>'
            f'<table class="roster-table">'
            f'<thead><tr>'
            f'<th class="th-date">日期</th>'
            f'<th class="th-period">☀ 早班</th>'
            f'<th class="th-period">☀ 午班</th>'
            f'<th class="th-period">🌙 晚班</th>'
            f'</tr></thead>'
            f'<tbody>{"".join(rows_html)}</tbody>'
            f'</table>'
            f'</section>'
        )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<title>{state.year}年{state.month}月 週班表列印</title>
<style>
  @page {{ size: A4 portrait; margin: 7mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 10px;
    background: #E2E8F0;
    font-family: "Microsoft JhengHei UI", "Microsoft JhengHei", sans-serif;
    color: #0F172A;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
  .no-print {{
    max-width: 210mm;
    margin: 0 auto 10px auto;
    padding: 8px 12px;
    background: #0F172A;
    color: #FFFFFF;
    border-radius: 6px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 13px;
  }}
  .print-btn {{
    background: #2563EB;
    color: #FFFFFF;
    border: none;
    padding: 6px 14px;
    border-radius: 5px;
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
  }}
  .sheet-page {{
    width: 196mm;
    margin: 0 auto 14px auto;
    background: #FFFFFF;
    padding: 5mm;
    border: 1px solid #94A3B8;
    break-after: page;
  }}
  .sheet-page:last-child {{ break-after: auto; }}
  .sheet-title {{
    font-size: 14px;
    font-weight: 700;
    margin-bottom: 4px;
    text-align: center;
    letter-spacing: 0.5px;
  }}
  .roster-table {{
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
  }}
  .roster-table th, .roster-table td {{
    border: 1.5px solid #1E293B;
    vertical-align: top;
  }}
  .th-date {{ width: 34px; background: #F1F5F9; font-size: 11px; padding: 4px 2px; text-align: center; }}
  .th-period {{ background: #F1F5F9; font-size: 12px; padding: 4px; text-align: center; }}
  .date-cell {{
    text-align: center;
    vertical-align: middle !important;
    background: #F8FAFC;
    padding: 2px;
  }}
  .d-num {{ font-size: 11px; font-weight: 700; }}
  .d-wd {{ font-size: 10px; color: #334155; margin-top: 2px; }}
  .period-td {{ padding: 0; }}
  .inner-period {{
    width: 100%;
    height: 100%;
    border-collapse: collapse;
    table-layout: fixed;
  }}
  .inner-period th, .inner-period td {{
    border: 1px solid #64748B;
  }}
  .doc-subhdr {{
    font-size: 9.5px;
    font-weight: 700;
    text-align: center;
    padding: 2px 1px;
  }}
  .doc-cell {{
    height: 74px;
    padding: 2px 2px;
    vertical-align: top;
    text-align: center;
    font-size: 9.5px;
    line-height: 1.28;
  }}
  .closed-cell {{
    background: #FAFAFA;
    vertical-align: middle !important;
  }}
  .slash {{
    color: #DC2626;
    font-size: 18px;
    font-weight: 400;
    opacity: 0.7;
  }}
  .time-hint {{
    font-size: 8.5px;
    font-weight: 700;
    color: #B91C1C;
    margin-bottom: 1px;
  }}
  .asst-name {{
    font-size: 9.5px;
    font-weight: 600;
    color: #0F172A;
  }}
  .asst-name.locked {{
    text-decoration: underline;
    color: #1D4ED8;
  }}
  .gap-tag {{
    font-size: 8px;
    color: #DC2626;
    font-weight: 700;
    margin-top: 2px;
  }}
  .role-row {{
    font-size: 9px;
    padding: 1px 4px;
    background: #FFFFFF;
    text-align: left;
    height: 15px;
  }}
  .role-lbl {{ font-weight: 700; color: #334155; }}
  .sat-summary-box {{
    padding: 4px 6px;
    background: #FFFFFF;
    height: 100%;
  }}
  .sat-sum-title {{
    font-size: 10px;
    font-weight: 700;
    border-bottom: 1px solid #94A3B8;
    padding-bottom: 2px;
    margin-bottom: 3px;
  }}
  .sat-sum-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 2px 6px;
  }}
  .sum-item {{ font-size: 9.5px; line-height: 1.3; }}
  .sum-name {{ font-weight: 700; }}
  .sum-cnt {{ color: #1E293B; }}
  .sum-off {{ color: #DC2626; font-size: 8.5px; }}
  @media print {{
    body {{ background: #FFFFFF; padding: 0; }}
    .no-print {{ display: none !important; }}
    .sheet-page {{ border: none; margin: 0; padding: 0; width: 100%; }}
  }}
</style>
</head>
<body>
  <div class="no-print">
    <span>🦷 牙科助理智慧排班 — A4 週班表列印（{state.year} 年 {state.month} 月）</span>
    <button class="print-btn" onclick="window.print()">🖨️ 列印 / 另存 PDF</button>
  </div>
  {"".join(pages_html)}
</body>
</html>
"""


def save_printable_html(
    state: AppState,
    result: Optional[ScheduleResult],
    filepath: Union[str, Path],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
) -> str:
    """Write offline A4 printable HTML to filepath and return string path."""
    out = Path(filepath)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        generate_printable_html(state, result, week_indices=week_indices, show_time_hints=show_time_hints),
        encoding="utf-8",
    )
    return str(out)


def _qt_doctor_cell_html(doc_info: dict[str, Any], show_time_hints: bool) -> str:
    if not doc_info["is_open"]:
        return (
            '<td align="center" valign="middle" bgcolor="#FAFAFA" '
            'style="border:1px solid #64748B; color:#DC2626; font-size:13pt; padding:3px;">/</td>'
        )
    lines: list[str] = []
    if show_time_hints and doc_info["time_hint"]:
        lines.append(f'<div style="color:#B91C1C; font-size:7.5pt; font-weight:bold;">{html.escape(doc_info["time_hint"])}</div>')
    locked_set = set(doc_info["locked"])
    names = doc_info["assistants"] if doc_info["assistants"] else doc_info["locked"]
    for n in names:
        if n in locked_set:
            lines.append(f'<div style="color:#1D4ED8; font-size:8pt; font-weight:bold;"><u>{html.escape(n)}</u></div>')
        else:
            lines.append(f'<div style="color:#0F172A; font-size:8pt; font-weight:bold;">{html.escape(n)}</div>')
    if doc_info["has_gap"]:
        lines.append(f'<div style="color:#DC2626; font-size:7pt; font-weight:bold;">⚠{html.escape(doc_info["gap_text"])}</div>')
    return (
        f'<td align="center" valign="top" bgcolor="#FFFFFF" '
        f'style="border:1px solid #64748B; padding:2px 1px; height:64px;">{"".join(lines)}</td>'
    )


def _qt_period_table_html(
    period_data: dict[str, Any],
    doc_codes: list[str],
    show_time_hints: bool,
    state: Optional[AppState] = None,
) -> str:
    pct = max(15, int(100 / max(1, len(doc_codes))))
    hdr_cells = []
    body_cells = []
    for code in doc_codes:
        pal = _doctor_print_palette(code, state)
        doc_label = "Dr.I" if code == "L" else f"Dr.{code}"
        hdr_cells.append(
            f'<td width="{pct}%" align="center" bgcolor="{pal["tint"]}" '
            f'style="border:1px solid #64748B; color:{pal.get("text","#0F172A")}; '
            f'font-size:8pt; font-weight:bold; padding:2px 1px;">{doc_label}</td>'
        )
        body_cells.append(_qt_doctor_cell_html(period_data["doctors"][code], show_time_hints))

    duty_txt = " ".join(period_data["duty"]) if period_data["duty"] else ""
    counter_txt = " ".join(period_data["counter"]) if period_data["counter"] else ""
    colspan = len(doc_codes)
    return (
        '<table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;">'
        f'<tr>{"".join(hdr_cells)}</tr>'
        f'<tr>{"".join(body_cells)}</tr>'
        f'<tr><td colspan="{colspan}" bgcolor="#FFFFFF" style="border:1px solid #64748B; font-size:7.5pt; padding:1px 3px;">'
        f'<b>值日生</b> {html.escape(duty_txt)}</td></tr>'
        f'<tr><td colspan="{colspan}" bgcolor="#FFFFFF" style="border:1px solid #64748B; font-size:7.5pt; padding:1px 3px;">'
        f'<b>櫃台</b> {html.escape(counter_txt)}</td></tr>'
        '</table>'
    )


def generate_qt_printable_html(
    state: AppState,
    result: Optional[ScheduleResult],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
) -> str:
    """Generate clean HTML4/CSS2 nested-table markup compatible with Qt QTextDocument A4 printing."""
    all_weeks = sorted(month_week_labels(state.year, state.month, exclude_sunday=True).keys())
    target_weeks = week_indices if week_indices else all_weeks

    pages: list[str] = []
    for idx_pos, w_idx in enumerate(target_weeks):
        wdata = build_weekly_sheet_data(state, result, w_idx)
        rows: list[str] = []
        for day in wdata["days"]:
            is_sat = day["weekday"] == 5
            date_td = (
                f'<td width="6%" align="center" valign="middle" bgcolor="#F8FAFC" '
                f'style="border:1.5px solid #1E293B; padding:2px;">'
                f'<div style="font-size:8.5pt; font-weight:bold;">{html.escape(day["short_date"])}</div>'
                f'<div style="font-size:7.5pt; color:#334155;">({html.escape(day["weekday_zh"])})</div>'
                f'</td>'
            )
            if not is_sat:
                week_docs = wdata["doc_order"]
                am_td = _qt_period_table_html(day["periods"]["AM"], week_docs, show_time_hints, state)
                pm_td = _qt_period_table_html(day["periods"]["PM"], week_docs, show_time_hints, state)
                eve_td = _qt_period_table_html(day["periods"]["EVE"], week_docs, show_time_hints, state)
            else:
                sat_docs = wdata["sat_doctors"]
                am_td = _qt_period_table_html(day["periods"]["AM"], sat_docs, show_time_hints, state)
                pm_td = _qt_period_table_html(day["periods"]["PM"], sat_docs, show_time_hints, state)
                items = wdata["weekly_assistant_summary"]
                half = (len(items) + 1) // 2
                sum_rows = []
                for r_i in range(half):
                    left_it = items[r_i]
                    right_it = items[r_i + half] if (r_i + half) < len(items) else None
                    l_off = "".join(left_it["off_weekdays"])
                    l_txt = f'<b>{html.escape(left_it["name"])}</b> {left_it["clinic_count"]}診 <span style="color:#DC2626;">{html.escape(l_off)}</span>'
                    if right_it:
                        r_off = "".join(right_it["off_weekdays"])
                        r_txt = f'<b>{html.escape(right_it["name"])}</b> {right_it["clinic_count"]}診 <span style="color:#DC2626;">{html.escape(r_off)}</span>'
                    else:
                        r_txt = ""
                    sum_rows.append(
                        f'<tr><td width="50%" style="font-size:8pt; padding:1px 3px;">{l_txt}</td>'
                        f'<td width="50%" style="font-size:8pt; padding:1px 3px;">{r_txt}</td></tr>'
                    )
                eve_td = (
                    '<table width="100%" cellspacing="0" cellpadding="2" style="border-collapse:collapse;">'
                    '<tr><td colspan="2" bgcolor="#F1F5F9" style="font-size:8.5pt; font-weight:bold; border-bottom:1px solid #94A3B8; padding:2px 4px;">本週助理診數統計</td></tr>'
                    f'{"".join(sum_rows)}'
                    '</table>'
                )
            rows.append(
                f'<tr>{date_td}'
                f'<td width="31%" valign="top" style="border:1.5px solid #1E293B; padding:0;">{am_td}</td>'
                f'<td width="31%" valign="top" style="border:1.5px solid #1E293B; padding:0;">{pm_td}</td>'
                f'<td width="32%" valign="top" style="border:1.5px solid #1E293B; padding:0;">{eve_td}</td>'
                f'</tr>'
            )

        pb = ' style="page-break-after:always;"' if idx_pos < len(target_weeks) - 1 else ""
        pages.append(
            f'<div{pb}>'
            f'<div align="center" style="font-size:11pt; font-weight:bold; margin-bottom:4px;">'
            f'{state.year} 年 {state.month} 月｜{html.escape(wdata["week_label"])} 牙科助理班表</div>'
            f'<table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;">'
            f'<tr>'
            f'<th width="6%" bgcolor="#F1F5F9" style="border:1.5px solid #1E293B; font-size:8.5pt; padding:3px;">日期</th>'
            f'<th width="31%" bgcolor="#F1F5F9" style="border:1.5px solid #1E293B; font-size:9pt; padding:3px;">☀ 早班</th>'
            f'<th width="31%" bgcolor="#F1F5F9" style="border:1.5px solid #1E293B; font-size:9pt; padding:3px;">☀ 午班</th>'
            f'<th width="32%" bgcolor="#F1F5F9" style="border:1.5px solid #1E293B; font-size:9pt; padding:3px;">🌙 晚班</th>'
            f'</tr>'
            f'{"".join(rows)}'
            f'</table>'
            f'</div>'
        )

    return f'<html><body style="font-family:Microsoft JhengHei UI, PingFang TC, sans-serif; color:#0F172A;">{"".join(pages)}</body></html>'
