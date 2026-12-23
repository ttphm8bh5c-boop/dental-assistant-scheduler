"""Authentic Clinic Weekly Paper Roster Data Builder, A4 HTML & Native PDF Generator."""

from __future__ import annotations

import datetime as dt
import html
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from dental_scheduler.models import (
    AppState,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_PALETTE,
    MAIN_DOCTOR_ORDER,
    PERIODS,
    WEEKDAY_ZH,
    check_result_freshness,
    cycle_date_range,
    cycle_index_for_date,
    date_data_status,
    default_target_week_keys,
    format_doctor_display,
    format_week_label,
    is_clinic_slot_allowed,
    is_week_data_complete,
    resolve_holidays_for_week,
    sync_national_holidays,
    week_dates_sun_sat,
    week_end_saturday,
    week_in_cycle_for_date,
    week_index_for_date,
    week_key_for_date,
    week_start_sunday,
    week_workdates_mon_sat,
    weeks_covering_range,
)
from dental_scheduler.solver import ScheduleResult, compute_schedule_summaries


# Paper-sheet doctor palette (high-contrast text for both color and B&W printing)
PAPER_DOCTOR_COLORS: dict[str, dict[str, str]] = {
    "K": {"bg": "#DCFCE7", "accent": "#15803D", "text": "#14532D", "border": "#86EFAC"},
    "C": {"bg": "#FCE7F3", "accent": "#DB2777", "text": "#831843", "border": "#F9A8D4"},
    "N": {"bg": "#FFEDD5", "accent": "#EA580C", "text": "#7C2D12", "border": "#FDBA74"},
    "I": {"bg": "#F3E8FF", "accent": "#7E22CE", "text": "#581C87", "border": "#D8B4FE"},
    "P": {"bg": "#E0F2FE", "accent": "#0284C7", "text": "#0C4A6E", "border": "#7DD3FC"},
    "X": {"bg": "#CCFBF1", "accent": "#0F766E", "text": "#134E4A", "border": "#5EEAD4"},
}

FONT_STACK = '"Microsoft JhengHei", "PingFang TC", "Noto Sans TC", sans-serif'
QT_FONT_STACK = "Microsoft JhengHei, PingFang TC, Noto Sans TC, sans-serif"


def _doctor_print_palette(code: str, state: Optional[AppState]) -> dict[str, str]:
    if code in PAPER_DOCTOR_COLORS:
        return PAPER_DOCTOR_COLORS[code]
    if code in DOCTOR_PALETTE:
        pal = DOCTOR_PALETTE[code]
        return {
            "bg": pal.get("bg", pal.get("tint", "#F1F5F9")),
            "accent": pal.get("solid", pal.get("primary", "#475569")),
            "text": pal.get("text", "#0F172A"),
            "border": pal.get("border", "#94A3B8"),
        }
    rule = state.doctor_rules.get(code) if state else None
    solid = rule.color if (rule and rule.color) else "#475569"
    h = solid.lstrip("#")
    if len(h) == 6:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        bg = f"#{int(255 * 0.86 + r * 0.14):02X}{int(255 * 0.86 + g * 0.14):02X}{int(255 * 0.86 + b * 0.14):02X}"
        text = f"#{int(r * 0.55):02X}{int(g * 0.55):02X}{int(b * 0.55):02X}"
        return {"bg": bg, "accent": solid, "text": text, "border": solid}
    return {"bg": "#F1F5F9", "accent": "#475569", "text": "#0F172A", "border": "#94A3B8"}


def default_week_keys_for_state(state: AppState) -> list[str]:
    """Return the exact 4 canonical Sun-Sat week_keys for the state's active 4-week cycle."""
    return default_target_week_keys(state)


def _week_key_from_legacy_index(
    state: AppState, week_idx: int, result: Optional[ScheduleResult] = None
) -> str:
    """Resolve a 1-based print page position within the selected schedule scope."""
    weeks = resolve_week_keys(state, result=result)
    if not 1 <= week_idx <= len(weeks):
        raise ValueError(f"所選週期沒有第 {week_idx} 週")
    return weeks[week_idx - 1]


def resolve_week_keys(
    state: AppState,
    week_keys: Optional[Iterable[Union[str, dt.date, int]]] = None,
    week_indices: Optional[Iterable[Union[int, str, dt.date]]] = None,
    *,
    result: Optional[ScheduleResult] = None,
) -> list[str]:
    """Resolve explicit Sun-Sat week_keys or legacy 1-based week_indices into ordered unique week_keys."""
    raw = week_keys if week_keys is not None else week_indices
    if raw is None:
        return list(result.target_week_keys) if result and result.target_week_keys else default_week_keys_for_state(state)
    resolved: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, int) and not isinstance(item, bool):
            wk = _week_key_from_legacy_index(state, item, result)
        elif isinstance(item, str) and item.strip().isdigit():
            wk = _week_key_from_legacy_index(state, int(item.strip()), result)
        else:
            wk = week_key_for_date(item)
        if wk not in seen:
            seen.add(wk)
            resolved.append(wk)
    return resolved or default_week_keys_for_state(state)


def _format_concise_gap_text(gap: Any) -> str:
    """Format exact spec gap text readable in both color and B&W print."""
    parts: list[str] = []
    s_min = int(getattr(gap, "short_min", 0) or 0)
    s_indep = int(getattr(gap, "short_indep", 0) or 0)
    s_desig = int(getattr(gap, "short_desig", 0) or 0)
    if s_min > 0:
        parts.append(f"缺 {s_min} 位助理")
    if s_indep > 0:
        parts.append("缺熟手" if s_indep == 1 else f"缺熟手{s_indep}")
    if s_desig > 0:
        parts.append(f"缺 {s_desig} 位指定名單助理")
    if parts:
        return "／".join(parts)
    summary = str(getattr(gap, "summary", "") or "").strip()
    return summary or "人力缺口"


def _format_assistant_display_name(state: Optional[AppState], name: str) -> str:
    """Annotate trainee assistants as 'Name(見習)' so paper/Excel clearly distinguish non-headcount trainees."""
    if state is not None:
        asst = state.assistants.get(name)
        if asst is not None and getattr(asst, "is_trainee", False):
            return f"{name}(見習)"
    return name


def build_doctor_legend_text(state: AppState, doc_order: Iterable[str]) -> str:
    """Build crisp visible doctor full-name legend (always including 'Dr.I 林依靜' etc.)."""
    parts: list[str] = []
    for code in doc_order:
        rule = state.doctor_rules.get(code)
        full_name = rule.name if rule else ""
        parts.append(format_doctor_display(code, full_name))
    return "醫師對照：" + " ｜ ".join(parts) if parts else ""


def format_result_status_badge(result: Optional[ScheduleResult]) -> Optional[dict[str, str]]:
    """Return explicit print/export status badge distinguishing formal, diagnostic, trial, and failed results."""
    if result is None:
        return None
    has_inc = bool(getattr(result, "has_incumbent", True))
    s_mode = str(getattr(result, "solve_mode", "trial") or "trial")
    is_diag = bool(getattr(result, "is_diagnostic", False)) or s_mode == "diagnostic"
    formal_ok = bool(getattr(result, "formal_passed", False)) and has_inc and s_mode == "formal"

    if not has_inc:
        return {"text": "無可行解（未通過正式規則）", "kind": "warn"}
    if s_mode == "manual":
        return {"text": "人工確認班表（手動調整）", "kind": "formal"}
    if formal_ok:
        return {"text": "正式班表（已通過）", "kind": "formal"}
    if is_diag:
        return {"text": "協調診斷試算（未通過正式規則）", "kind": "diagnostic"}
    if s_mode == "formal":
        return {"text": "未通過正式規則", "kind": "warn"}
    return {"text": "試排試算（未經正式驗證）", "kind": "trial"}


def _format_short_md_wd(date_str: str) -> str:
    d = dt.date.fromisoformat(date_str)
    return f"{d.month}/{d.day}(週{WEEKDAY_ZH[d.weekday()]})"


def _format_assistant_summary_item(row: dict[str, Any], is_trainee: bool = False) -> dict[str, Any]:
    name = str(row["assistant_name"])
    display_name = f"{name}(見習)" if is_trainee else name
    actual = int(row.get("actual_clinics", 0))
    ann_cred = int(row.get("annual_credit", 0))
    hol_cred = int(row.get("holiday_credit", 0))
    tot = int(row.get("total_counted", actual + ann_cred + hol_cred))
    req = int(row.get("required_clinics", 12))
    sf = 0 if is_trainee else int(row.get("shortfall", 0))
    neg = False if is_trainee else bool(row.get("negative_target", False))
    full_ann = bool(row.get("is_full_week_annual_leave", False))
    sched_dates: list[str] = list(row.get("scheduled_off_dates", []))
    ann_dates: list[str] = list(row.get("annual_leave_dates", []))

    if is_trainee:
        formula_compact = f"見習 {actual} 診"
    elif full_ann and not neg and actual == 0:
        formula_compact = "整週特休＝0"
    elif ann_cred > 0 or hol_cred > 0:
        bits = [f"實排 {actual}"]
        if ann_cred > 0:
            bits.append(f"特休 {ann_cred}")
        if hol_cred > 0:
            bits.append(f"國假 {hol_cred}")
        formula_compact = "＋".join(bits) + f"＝{tot}"
    else:
        formula_compact = f"實排 {actual}"

    if neg:
        formula_compact += "（待確認）"
    elif sf > 0:
        formula_compact += f"（差{sf}）"

    if is_trainee:
        off_str = "排休 " + "、".join(_format_short_md_wd(d) for d in sched_dates) if sched_dates else ""
    elif sched_dates:
        off_str = "排休 " + "、".join(_format_short_md_wd(d) for d in sched_dates)
    elif full_ann:
        off_str = ""
    else:
        off_str = "排休 未選"

    off_wds = [WEEKDAY_ZH[dt.date.fromisoformat(d).weekday()] for d in sched_dates]
    display_line = f"{display_name}　{formula_compact}"
    if off_str:
        display_line += f"　{off_str}"

    return {
        "name": display_name,
        "raw_name": name,
        "is_trainee": is_trainee,
        "clinic_count": actual,
        "required_clinics": 0 if is_trainee else req,
        "annual_leave_days": int(row.get("annual_leave_days", 0)),
        "annual_credit": ann_cred,
        "holiday_credit": hol_cred,
        "total_counted": tot,
        "delta": 0 if is_trainee else int(row.get("delta", actual - req)),
        "shortfall": sf,
        "negative_target": neg,
        "is_full_week_annual_leave": full_ann,
        "scheduled_off_dates": sched_dates,
        "annual_leave_dates": ann_dates,
        "scheduled_off_text": off_str,
        "off_weekdays": off_wds,
        "formula_compact": formula_compact,
        "display_line": display_line,
    }


def _collect_week_doctor_order(state: AppState, mon_sat_dates: set[str]) -> list[str]:
    """Return strict main-5 doctor order [K, C, N, I, P], appending extra active doctors only if active in week."""
    active_in_week = {
        c.doctor_code
        for c in state.active_clinics()
        if c.date in mon_sat_dates
    }
    doc_order = list(MAIN_DOCTOR_ORDER)
    for code in state.active_doctor_codes():
        if code not in doc_order and code in active_in_week:
            doc_order.append(code)
    for code in sorted(active_in_week):
        if code not in doc_order:
            doc_order.append(code)
    return doc_order


def build_weekly_sheet_data(
    state: AppState,
    result: Optional[ScheduleResult],
    week_idx: Union[int, str, dt.date],
    adjacent_states: Optional[list[AppState]] = None,
) -> dict[str, Any]:
    """Build structured data for one Sun-Sat weekly roster (Mon-Sat rows) matching the clinic paper sheet.

    `week_idx` accepts either a canonical Sunday `week_key` (e.g. '2027-01-03'), any ISO date/date
    in the week, or a legacy 1-based month week index (int).
    """
    if isinstance(week_idx, int) and not isinstance(week_idx, bool):
        wk = _week_key_from_legacy_index(state, week_idx, result)
        legacy_idx = week_idx
    elif isinstance(week_idx, str) and week_idx.strip().isdigit():
        legacy_idx = int(week_idx.strip())
        wk = _week_key_from_legacy_index(state, legacy_idx, result)
    else:
        wk = week_key_for_date(week_idx)
        mon_d = week_workdates_mon_sat(wk)[0]
        legacy_idx = week_index_for_date(mon_d)

    ws_date = week_start_sunday(wk)
    we_date = week_end_saturday(ws_date)
    c_idx = cycle_index_for_date(ws_date)
    w_in_c = week_in_cycle_for_date(ws_date)
    cs_date, ce_date = cycle_date_range(c_idx)
    cycle_range_text = f"{cs_date.month}/{cs_date.day}–{ce_date.month}/{ce_date.day}"
    mon_sat = week_workdates_mon_sat(wk)
    mon_sat_set = set(mon_sat)
    sun_sat = week_dates_sun_sat(wk)

    data_complete, missing_dates = is_week_data_complete(state, wk)

    hol_map = resolve_holidays_for_week(state, wk, adjacent_states=adjacent_states)
    all_holidays = set(hol_map.keys())
    holidays_in_week: list[str] = []
    for d_iso in sun_sat:
        if d_iso in hol_map:
            d_obj = dt.date.fromisoformat(d_iso)
            lbl = str(hol_map[d_iso] or "國定假日").strip()
            holidays_in_week.append(f"{d_obj.month}/{d_obj.day} {lbl}")

    # Badges
    badges: list[dict[str, str]] = []
    if getattr(state, "is_trial_demo_data", False) or getattr(state, "is_demo_data", False):
        badges.append({"text": "試排資料", "kind": "demo"})
    if not data_complete:
        badges.append({"text": "資料未齊", "kind": "incomplete"})
    res_badge = format_result_status_badge(result)
    if res_badge is not None:
        badges.append(res_badge)

    doc_order = _collect_week_doctor_order(state, mon_sat_set)
    clinics_dpd: dict[tuple[str, str, str], Any] = {}
    for c in state.active_clinics():
        if c.date in mon_sat_set and is_clinic_slot_allowed(c.date, c.period)[0]:
            clinics_dpd[(c.date, c.period, c.doctor_code)] = c

    gap_map = {g.task_id: g for g in (result.gaps if result else [])}
    clinic_assign = result.clinic_assignments if result else {}

    sat_date = mon_sat[-1]
    sat_has_eve = False

    days_data: list[dict[str, Any]] = []
    for d_str in mon_sat:
        d = dt.date.fromisoformat(d_str)
        wd = d.weekday()  # 0..5 (Mon..Sat)
        d_status = date_data_status(state, d_str)
        is_unprovided = d_status == "unprovided"
        is_holiday = d_str in all_holidays
        hol_lbl = str(state.holiday_dates.get(d_str, "") or "") if is_holiday else ""

        periods_data: dict[str, Any] = {}
        for period in PERIODS:
            doc_entries: dict[str, dict[str, Any]] = {}
            for doc_code in doc_order:
                c = clinics_dpd.get((d_str, period, doc_code))
                if c is None:
                    doc_entries[doc_code] = {
                        "is_open": False,
                        "is_unprovided": is_unprovided,
                        "time_hint": "",
                        "start_time": "",
                        "end_time": "",
                        "assistants": [],
                        "locked": [],
                        "has_gap": False,
                        "gap_text": "",
                        "gap_summary": "",
                    }
                else:
                    def_start, _ = DEFAULT_PERIOD_TIMES[period]
                    time_hint = c.start_time if c.start_time != def_start else ""
                    assigned = list(clinic_assign.get(c.id, []))
                    # Include manually locked trainees/staff even if result is None
                    effective_names = assigned if assigned else list(c.locked_assistants)
                    display_names = [_format_assistant_display_name(state, n) for n in effective_names]
                    trainee_names = [
                        n for n in effective_names
                        if getattr(state.assistants.get(n), "is_trainee", False)
                    ]
                    g = gap_map.get(c.id)
                    doc_entries[doc_code] = {
                        "is_open": True,
                        "is_unprovided": False,
                        "time_hint": time_hint,
                        "start_time": c.start_time,
                        "end_time": c.end_time,
                        "assistants": assigned,
                        "display_assistants": display_names,
                        "trainees": trainee_names,
                        "locked": list(c.locked_assistants),
                        "has_gap": g is not None,
                        "gap_text": _format_concise_gap_text(g) if g is not None else "",
                        "gap_summary": g.summary if g is not None else "",
                        "ik_shared": bool(getattr(c, "ik_shared", False)),
                    }

            # 值日生保留紙本空白手寫欄（專供無法跟診之非跟診人員手寫，不填入任何跟診助理或舊版鎖班）
            periods_data[period] = {
                "doctors": doc_entries,
                "duty": [],
                "duty_display": [],
            }

        days_data.append(
            {
                "date": d_str,
                "short_date": f"{d.month}/{d.day}",
                "weekday": wd,
                "weekday_zh": WEEKDAY_ZH[wd],
                "date_status": d_status,
                "is_unprovided": is_unprovided,
                "is_holiday": is_holiday,
                "holiday_label": hol_lbl,
                "periods": periods_data,
            }
        )

    # Unified Sun-Sat weekly assistant summary from solver.compute_schedule_summaries
    summaries = compute_schedule_summaries(
        state,
        result,
        adjacent_states=adjacent_states,
        target_week_keys=[wk],
    )
    # Count clinic assignments in this week per assistant (for inactive/trainee visibility check)
    assigned_counts_week: dict[str, int] = {}
    for day_item in days_data:
        for p_key in PERIODS:
            p_info = day_item["periods"][p_key]
            for d_info in p_info["doctors"].values():
                if not d_info["is_open"]:
                    continue
                eff_list = d_info["assistants"] if d_info["assistants"] else d_info["locked"]
                for a_n in eff_list:
                    assigned_counts_week[a_n] = assigned_counts_week.get(a_n, 0) + 1

    weekly_assistant_summary: list[dict[str, Any]] = []
    seen_summary_names: set[str] = set()
    for row in summaries["weekly_quota_rows"]:
        if row["week_key"] != wk:
            continue
        a_name = str(row["assistant_name"])
        a_obj = state.assistants.get(a_name)
        is_trainee = bool(getattr(a_obj, "is_trainee", False)) if a_obj is not None else False
        is_active = bool(getattr(a_obj, "active", True)) if a_obj is not None else True
        actual_cnt = max(int(row.get("actual_clinics", 0)), assigned_counts_week.get(a_name, 0))
        if (not is_active or is_trainee) and actual_cnt == 0:
            continue
        seen_summary_names.add(a_name)
        weekly_assistant_summary.append(_format_assistant_summary_item(row, is_trainee=is_trainee))

    # If a trainee or inactive assistant was manually assigned/locked this week and omitted by solver summary, show cleanly
    for a_name, cnt in sorted(assigned_counts_week.items()):
        if cnt <= 0 or a_name in seen_summary_names:
            continue
        a_obj = state.assistants.get(a_name)
        is_trainee = bool(getattr(a_obj, "is_trainee", False)) if a_obj is not None else False
        synthetic_row = {
            "assistant_name": a_name,
            "actual_clinics": cnt,
            "required_clinics": 0,
            "annual_leave_days": 0,
            "annual_credit": 0,
            "holiday_credit": 0,
            "total_counted": cnt,
            "delta": 0,
            "shortfall": 0,
            "negative_target": False,
            "is_full_week_annual_leave": False,
            "scheduled_off_dates": [
                d for d in (a_obj.scheduled_off_dates if a_obj else []) if wk <= d <= we_date.isoformat()
            ],
            "annual_leave_dates": [],
        }
        weekly_assistant_summary.append(_format_assistant_summary_item(synthetic_row, is_trainee=is_trainee))

    week_range_text = (
        f"{ws_date.year}/{ws_date.month:02d}/{ws_date.day:02d}（日）～ "
        f"{we_date.year}/{we_date.month:02d}/{we_date.day:02d}（六）"
    )
    cycle_label = f"第 {c_idx} 週期"
    week_label = format_week_label(wk, include_cycle=True)
    doctor_legend = build_doctor_legend_text(state, doc_order)

    return {
        "year": state.year,
        "month": state.month,
        "week_idx": legacy_idx,
        "week_key": wk,
        "week_start": wk,
        "week_end": we_date.isoformat(),
        "cycle_index": c_idx,
        "cycle_start": cs_date.isoformat(),
        "cycle_end": ce_date.isoformat(),
        "cycle_range_text": cycle_range_text,
        "week_in_cycle": w_in_c,
        "cycle_label": cycle_label,
        "week_range_text": week_range_text,
        "week_label": week_label,
        "sunday_note": "週日固定休・週六晚診固定休（診次按週日～週六計算）",
        "doctor_legend": doctor_legend,
        "data_complete": data_complete,
        "missing_dates": list(missing_dates),
        "badges": badges,
        "holidays_in_week": holidays_in_week,
        "days": days_data,
        "doc_order": doc_order,
        "sat_doctors": list(doc_order),
        "sat_has_eve": sat_has_eve,
        "summary_placement": "bottom" if sat_has_eve else "sat_eve",
        "weekly_assistant_summary": weekly_assistant_summary,
    }


# ---------------------------------------------------------------------------
# Browser / Offline HTML Renderer (A4 Portrait, 1 week per page)
# ---------------------------------------------------------------------------

def _render_doctor_cell_html(
    doc_info: dict[str, Any],
    show_time_hints: bool,
    state: Optional[AppState] = None,
) -> str:
    if doc_info.get("is_unprovided"):
        return '<td class="doc-cell unprovided-cell"><div class="unprovided-tag">待確認</div></td>'
    if not doc_info["is_open"]:
        return '<td class="doc-cell closed-cell"><div class="slash">/</div></td>'

    parts: list[str] = []
    if doc_info.get("ik_shared"):
        parts.append('<div class="ik-tag"><span style="color:#6B21A8;font-weight:700;">Dr.I</span>/<span style="color:#166534;font-weight:700;">Dr.K</span> 共用</div>')
    if show_time_hints and doc_info["time_hint"]:
        parts.append(f'<div class="time-hint">{html.escape(doc_info["time_hint"])}</div>')

    locked_set = set(doc_info["locked"])
    trainee_set = set(doc_info.get("trainees", []))
    names = doc_info["assistants"] if doc_info["assistants"] else doc_info["locked"]
    for name in names:
        disp = _format_assistant_display_name(state, name) if state is not None else (
            f"{name}(見習)" if name in trainee_set else name
        )
        cls_bits = ["asst-name"]
        if name in locked_set:
            cls_bits.append("locked")
        if name in trainee_set or disp.endswith("(見習)"):
            cls_bits.append("trainee")
        parts.append(f'<div class="{" ".join(cls_bits)}">{html.escape(disp)}</div>')

    if doc_info["has_gap"]:
        parts.append(f'<div class="gap-tag">{html.escape(doc_info["gap_text"])}</div>')

    cell_cls = "doc-cell open-cell ik-shared-cell" if doc_info.get("ik_shared") else "doc-cell open-cell"
    return f'<td class="{cell_cls}">{"".join(parts)}</td>'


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
        doc_label = format_doctor_display(code)
        hdr_cells.append(
            f'<th class="doc-subhdr" style="background:{pal["bg"]};color:{pal["text"]};'
            f'border-top:2px solid {pal["accent"]};">{html.escape(doc_label)}</th>'
        )
        body_cells.append(_render_doctor_cell_html(period_data["doctors"][code], show_time_hints, state))

    colspan = len(doc_codes)
    return (
        f'<table class="inner-period">'
        f'<tr>{"".join(hdr_cells)}</tr>'
        f'<tr class="staff-row">{"".join(body_cells)}</tr>'
        f'<tr><td class="role-row role-row-duty" colspan="{colspan}">'
        f'<span class="role-lbl">值日生：</span>'
        f'</td></tr>'
        f'<tr><td class="role-row role-row-counter" colspan="{colspan}">'
        f'<span class="role-lbl">櫃檯：</span>'
        f'</td></tr>'
        f'</table>'
    )


def _render_summary_box_html(items: list[dict[str, Any]], placement: str) -> str:
    sum_items: list[str] = []
    for item in items:
        sf_cls = " sum-shortfall" if item["shortfall"] > 0 or item["negative_target"] else ""
        off_badge = (
            f' <span class="sum-off">{html.escape(item["scheduled_off_text"])}</span>'
            if item["scheduled_off_text"]
            else ""
        )
        sum_items.append(
            f'<div class="sum-item{sf_cls}">'
            f'<span class="sum-name">{html.escape(item["name"])}</span>　'
            f'<span class="sum-cnt">{html.escape(item["formula_compact"])}</span>'
            f'{off_badge}'
            f'</div>'
        )
    if placement == "bottom":
        return (
            '<div class="bottom-summary-box">'
            '<div class="sat-sum-title">本週助理診數與排休統計（週六有晚診，統計置於同頁底部）</div>'
            f'<div class="bottom-sum-grid">{"".join(sum_items)}</div>'
            '</div>'
        )
    return (
        '<div class="sat-summary-box">'
        '<div class="sat-sum-title">本週助理診數統計</div>'
        f'<div class="sat-sum-grid">{"".join(sum_items)}</div>'
        '</div>'
    )


def _render_badges_html(badges: list[dict[str, str]]) -> str:
    if not badges:
        return ""
    chips: list[str] = []
    for b in badges:
        kind = html.escape(b["kind"])
        chips.append(f'<span class="badge badge-{kind}">{html.escape(b["text"])}</span>')
    return " ".join(chips)


def generate_printable_html(
    state: AppState,
    result: Optional[ScheduleResult],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> str:
    """Generate offline self-contained A4 portrait HTML (1 week per page) matching the clinic paper sheet."""
    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices, result=result)

    pages_html: list[str] = []
    for wk in target_weeks:
        wdata = build_weekly_sheet_data(state, result, wk, adjacent_states=adjacent_states)
        week_docs = wdata["doc_order"]
        sat_has_eve = wdata["sat_has_eve"]
        rows_html: list[str] = []

        for day in wdata["days"]:
            is_sat = day["weekday"] == 5
            extra_tags: list[str] = []
            if day["is_holiday"]:
                extra_tags.append('<div class="d-hol">國假</div>')
            if day["is_unprovided"]:
                extra_tags.append('<div class="d-unp">待確認</div>')

            date_cell = (
                f'<td class="date-cell">'
                f'<div class="d-num">{html.escape(day["short_date"])}</div>'
                f'<div class="d-wd">({html.escape(day["weekday_zh"])})</div>'
                f'{"".join(extra_tags)}'
                f'</td>'
            )

            am_html = _render_period_block_html(day["periods"]["AM"], week_docs, show_time_hints, state)
            pm_html = _render_period_block_html(day["periods"]["PM"], week_docs, show_time_hints, state)
            if is_sat and not sat_has_eve:
                eve_html = _render_summary_box_html(wdata["weekly_assistant_summary"], placement="sat_eve")
            else:
                eve_html = _render_period_block_html(day["periods"]["EVE"], week_docs, show_time_hints, state)

            rows_html.append(
                f'<tr class="day-row">{date_cell}'
                f'<td class="period-td">{am_html}</td>'
                f'<td class="period-td">{pm_html}</td>'
                f'<td class="period-td">{eve_html}</td>'
                f'</tr>'
            )

        bottom_html = (
            _render_summary_box_html(wdata["weekly_assistant_summary"], placement="bottom")
            if sat_has_eve
            else ""
        )
        hol_note = (
            f' ｜ 國定假日：{html.escape("、".join(wdata["holidays_in_week"]))}（當週每人折抵 2 診）'
            if wdata["holidays_in_week"]
            else ""
        )
        page_cls = "sheet-page compact-sat-eve" if sat_has_eve else "sheet-page"
        badges_html = _render_badges_html(wdata["badges"])

        doctor_legend = wdata.get("doctor_legend", "")
        legend_html = (
            f'<div class="sheet-legend">{html.escape(doctor_legend)}</div>'
            if doctor_legend
            else ""
        )

        pages_html.append(
            f'<section class="{page_cls}">'
            f'<div class="sheet-header">'
            f'<div class="sheet-title">{html.escape(wdata["cycle_label"])}'
            f'（第 {wdata["week_in_cycle"]} 週／共 4 週｜四週變形 {html.escape(wdata["cycle_range_text"])}）｜'
            f'{html.escape(wdata["week_range_text"])} {badges_html}</div>'
            f'<div class="sheet-subtitle">{html.escape(wdata["sunday_note"])}{hol_note}</div>'
            f'{legend_html}'
            f'</div>'
            f'<table class="roster-table">'
            f'<thead><tr>'
            f'<th class="th-date">日期</th>'
            f'<th class="th-period">早班</th>'
            f'<th class="th-period">午班</th>'
            f'<th class="th-period">晚班</th>'
            f'</tr></thead>'
            f'<tbody>{"".join(rows_html)}</tbody>'
            f'</table>'
            f'{bottom_html}'
            f'</section>'
        )

    first_c_idx = cycle_index_for_date(target_weeks[0]) if target_weeks else 1
    first_cs, first_ce = cycle_date_range(first_c_idx)
    doc_scope_title = f"第 {first_c_idx} 週期 ({first_cs.month}/{first_cs.day}–{first_ce.month}/{first_ce.day}) 四週變形週班表列印 (A4)"

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<title>{html.escape(doc_scope_title)}</title>
<style>
  @page {{ size: A4 portrait; margin: 6mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 10px;
    background: #E2E8F0;
    font-family: {FONT_STACK};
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
    width: 198mm;
    margin: 0 auto 14px auto;
    background: #FFFFFF;
    padding: 4mm;
    border: 1px solid #94A3B8;
    break-after: page;
    page-break-after: always;
  }}
  .sheet-page:last-child {{ break-after: auto; page-break-after: auto; }}
  .sheet-header {{ margin-bottom: 4px; text-align: center; }}
  .sheet-title {{
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.3px;
    line-height: 1.35;
  }}
  .sheet-subtitle {{
    font-size: 10.5px;
    color: #334155;
    margin-top: 1px;
  }}
  .sheet-legend {{
    font-size: 10px;
    color: #1E293B;
    font-weight: 600;
    margin-top: 2px;
  }}
  .badge {{
    display: inline-block;
    font-size: 9px;
    font-weight: 700;
    padding: 1px 5px;
    border-radius: 3px;
    border: 1px solid #0F172A;
    vertical-align: middle;
    margin-left: 3px;
  }}
  .badge-demo {{ background: #FEF3C7; color: #78350F; border-color: #B45309; }}
  .badge-trial {{ background: #FEF3C7; color: #92400E; border-color: #B45309; }}
  .badge-incomplete {{ background: #FEE2E2; color: #991B1B; border-color: #B91C1C; }}
  .badge-diagnostic {{ background: #EDE9FE; color: #5B21B6; border-color: #6D28D9; }}
  .badge-formal {{ background: #DCFCE7; color: #166534; border-color: #15803D; }}
  .badge-warn {{ background: #FEE2E2; color: #991B1B; border-color: #B91C1C; }}
  .roster-table {{
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
    border: 2px solid #0F172A;
  }}
  .roster-table > thead > tr > th,
  .roster-table > tbody > tr > td {{
    border: 2px solid #0F172A;
    vertical-align: top;
  }}
  .th-date {{ width: 38px; background: #F1F5F9; font-size: 11.5px; padding: 3px 2px; text-align: center; }}
  .th-period {{ background: #F1F5F9; font-size: 12.5px; padding: 4px; text-align: center; font-weight: 700; }}
  .date-cell {{
    text-align: center;
    vertical-align: middle !important;
    background: #F8FAFC;
    padding: 2px;
  }}
  .d-num {{ font-size: 12px; font-weight: 700; }}
  .d-wd {{ font-size: 10px; color: #1E293B; margin-top: 1px; }}
  .d-hol {{ font-size: 8px; font-weight: 700; color: #991B1B; border: 1px solid #991B1B; border-radius: 2px; margin-top: 2px; }}
  .d-unp {{ font-size: 8px; font-weight: 700; color: #92400E; border: 1px solid #92400E; border-radius: 2px; margin-top: 2px; }}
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
    font-size: 10.5px;
    font-weight: 700;
    text-align: center;
    padding: 3px 1px;
  }}
  .doc-cell {{
    height: 112px;
    padding: 3px 1px;
    vertical-align: top;
    text-align: center;
    font-size: 11px;
    line-height: 1.3;
  }}
  .compact-sat-eve .doc-cell {{
    height: 92px;
    padding: 2px 1px;
    font-size: 10.5px;
    line-height: 1.25;
  }}
  .closed-cell {{
    background: #FAFAFA;
    vertical-align: middle !important;
  }}
  .unprovided-cell {{
    background: #FEFCE8;
    vertical-align: middle !important;
  }}
  .ik-shared-cell {{
    background: linear-gradient(to bottom, #F3E8FF 0%, #F3E8FF 48%, #DCFCE7 52%, #DCFCE7 100%);
  }}
  .ik-tag {{
    font-size: 7.8px;
    font-weight: 700;
    margin-bottom: 1px;
  }}
  .unprovided-tag {{
    font-size: 8.5px;
    font-weight: 700;
    color: #854D0E;
  }}
  .slash {{
    color: #475569;
    font-size: 16px;
    font-weight: 700;
  }}
  .time-hint {{
    font-size: 9.5px;
    font-weight: 700;
    color: #991B1B;
    border-bottom: 1px dotted #991B1B;
    margin-bottom: 1px;
  }}
  .asst-name {{
    font-size: 11px;
    font-weight: 600;
    color: #0F172A;
  }}
  .asst-name.locked {{
    text-decoration: underline;
    font-weight: 700;
  }}
  .asst-name.trainee {{
    color: #475569;
    font-style: italic;
    font-size: 9.5px;
  }}
  .gap-tag {{
    font-size: 8.8px;
    color: #991B1B;
    font-weight: 700;
    border: 1px solid #991B1B;
    background: #FEE2E2;
    border-radius: 2px;
    margin-top: 2px;
    padding: 0 1px;
  }}
  .role-row {{
    font-size: 10px;
    padding: 3px 5px;
    background: #FFFFFF;
    text-align: left;
    height: 24px;
  }}
  .compact-sat-eve .role-row {{
    height: 22px;
    padding: 2px 4px;
    font-size: 9.5px;
  }}
  .role-lbl {{ font-weight: 700; color: #1E293B; }}
  .role-row-duty {{ border-bottom: 1px solid #CBD5E1; height: 20px; padding: 2px 5px; }}
  .role-row-counter {{ border-top: 1px solid #CBD5E1; height: 20px; padding: 2px 5px; }}
  .compact-sat-eve .role-row-duty,
  .compact-sat-eve .role-row-counter {{ height: 18px; padding: 1px 4px; }}
  .sat-summary-box {{
    padding: 4px 5px;
    background: #FFFFFF;
    height: 100%;
  }}
  .bottom-summary-box {{
    margin-top: 6px;
    border: 2px solid #0F172A;
    padding: 4px 8px;
    background: #FFFFFF;
  }}
  .sat-sum-title {{
    font-size: 10.5px;
    font-weight: 700;
    border-bottom: 1px solid #475569;
    padding-bottom: 2px;
    margin-bottom: 3px;
    background: #F1F5F9;
    padding-left: 4px;
  }}
  .sat-sum-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 2px 6px;
  }}
  .bottom-sum-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 2px 12px;
  }}
  .sum-item {{ font-size: 9.5px; line-height: 1.32; }}
  .sum-shortfall {{ font-weight: 700; color: #991B1B; }}
  .sum-name {{ font-weight: 700; }}
  .sum-cnt {{ color: #0F172A; }}
  .sum-off {{ color: #334155; font-size: 8.8px; }}
  @media print {{
    body {{ background: #FFFFFF; padding: 0; }}
    .no-print {{ display: none !important; }}
    .sheet-page {{ border: none; margin: 0; padding: 0; width: 100%; }}
  }}
</style>
</head>
<body>
  <div class="no-print">
    <span>牙科助理智慧排班 — A4 直式四週變形週班表列印（{html.escape(doc_scope_title)}，共 {len(target_weeks)} 週）</span>
    <button class="print-btn" onclick="window.print()">列印 / 另存 PDF</button>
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
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
    allow_stale: bool = False,
) -> str:
    """Write offline A4 printable HTML to filepath and return string path (blocking stale/unsolved results unless allow_stale=True)."""
    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices)
    if not allow_stale:
        if result is None:
            wk_set = set(target_weeks)
            if any(week_key_for_date(c.date) in wk_set for c in state.active_clinics()):
                raise ValueError("尚未產生排班結果，無法儲存列印 HTML。")
        else:
            freshness, reason = check_result_freshness(
                state,
                result,
                adjacent_states=adjacent_states,
                target_week_keys=target_weeks,
            )
            if freshness != "fresh":
                raise ValueError(f"無法儲存列印 HTML（{reason}），請先重新排班後再輸出。")

    out = Path(filepath)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        generate_printable_html(
            state,
            result,
            week_indices=week_indices,
            week_keys=target_weeks,
            show_time_hints=show_time_hints,
            adjacent_states=adjacent_states,
        ),
        encoding="utf-8",
    )
    return str(out)


# ---------------------------------------------------------------------------
# Qt QTextDocument HTML Renderer (Strict 1 Week per A4 Portrait Page)
# ---------------------------------------------------------------------------

def _qt_doctor_cell_html(
    doc_info: dict[str, Any],
    show_time_hints: bool,
    cell_height_px: int,
    left_thick: bool = False,
    right_thick: bool = False,
    state: Optional[AppState] = None,
    extra_cell_pad_px: int = 0,
) -> str:
    b_left = "2px solid #0F172A" if left_thick else "1px solid #64748B"
    b_right = "2px solid #0F172A" if right_thick else "1px solid #64748B"
    border_css = f"border-left:{b_left}; border-right:{b_right}; border-top:1px solid #64748B; border-bottom:1px solid #64748B;"
    pad_bot = 5 + max(0, int(extra_cell_pad_px))

    if doc_info.get("is_unprovided"):
        return (
            f'<td align="center" valign="middle" bgcolor="#FEFCE8" height="{cell_height_px}" '
            f'style="{border_css} color:#854D0E; font-size:9.5pt; font-weight:bold; '
            f'padding-top:5px; padding-bottom:{pad_bot}px; padding-left:1px; padding-right:1px;">待確認</td>'
        )
    if not doc_info["is_open"]:
        return (
            f'<td align="center" valign="middle" bgcolor="#FAFAFA" height="{cell_height_px}" '
            f'style="{border_css} color:#475569; font-size:18pt; font-weight:bold; '
            f'padding-top:5px; padding-bottom:{pad_bot}px; padding-left:1px; padding-right:1px;">/</td>'
        )

    lines: list[str] = []
    if show_time_hints and doc_info["time_hint"]:
        lines.append(
            f'<div style="color:#991B1B; font-size:9pt; font-weight:bold; margin:1px 0;">'
            f'{html.escape(doc_info["time_hint"])}</div>'
        )
    locked_set = set(doc_info["locked"])
    trainee_set = set(doc_info.get("trainees", []))
    names = doc_info["assistants"] if doc_info["assistants"] else doc_info["locked"]
    for n in names:
        is_tr = (n in trainee_set) or (state is not None and bool(getattr(state.assistants.get(n), "is_trainee", False)))
        disp = f"{n}(見習)" if is_tr else n
        if is_tr:
            inner = f"<u>{html.escape(disp)}</u>" if n in locked_set else html.escape(disp)
            lines.append(
                f'<div style="color:#475569; font-size:8.5pt; font-style:italic; font-weight:600; margin:1px 0;">{inner}</div>'
            )
        elif n in locked_set:
            lines.append(
                f'<div style="color:#0F172A; font-size:10pt; font-weight:bold; margin:1px 0;"><u>{html.escape(disp)}</u></div>'
            )
        else:
            lines.append(
                f'<div style="color:#0F172A; font-size:10pt; font-weight:600; margin:1px 0;">{html.escape(disp)}</div>'
            )
    if doc_info["has_gap"]:
        lines.append(
            f'<div style="color:#991B1B; background-color:#FEE2E2; font-size:7.8pt; font-weight:bold; margin-top:3px;">'
            f'[{html.escape(doc_info["gap_text"])}]</div>'
        )
    if not lines:
        lines.append("&nbsp;")
    if doc_info.get("ik_shared"):
        return (
            f'<td align="center" valign="top" bgcolor="#DCFCE7" height="{cell_height_px}" '
            f'style="{border_css} padding:0;">'
            f'<table width="100%" cellspacing="0" cellpadding="2" style="border-collapse:collapse;">'
            f'<tr><td align="center" bgcolor="#F3E8FF" '
            f'style="color:#6B21A8; font-size:8pt; font-weight:bold; border-bottom:1px solid #D8B4FE; padding:2px 1px;">'
            f'Dr.I／Dr.K 共用</td></tr>'
            f'<tr><td align="center" valign="top" bgcolor="#DCFCE7" '
            f'style="padding-top:4px; padding-bottom:{pad_bot}px; padding-left:1px; padding-right:1px;">'
            f'{"".join(lines)}</td></tr>'
            f'</table></td>'
        )
    return (
        f'<td align="center" valign="top" bgcolor="#FFFFFF" height="{cell_height_px}" '
        f'style="{border_css} padding-top:5px; padding-bottom:{pad_bot}px; padding-left:1px; padding-right:1px;">'
        f'{"".join(lines)}</td>'
    )


def _qt_summary_table_html(items: list[dict[str, Any]], placement: str) -> str:
    half = (len(items) + 1) // 2
    sum_rows: list[str] = []
    font_sz = "7.5pt" if placement == "sat_eve" else "9.5pt"
    pad = "2px 3px" if placement == "sat_eve" else "4px 8px"
    for r_i in range(half):
        left_it = items[r_i]
        right_it = items[r_i + half] if (r_i + half) < len(items) else None
        is_last = r_i == half - 1

        def _fmt_cell(it: Optional[dict[str, Any]]) -> str:
            if it is None:
                return ""
            color = "#991B1B" if (it["shortfall"] > 0 or it["negative_target"]) else "#0F172A"
            off_part = (
                f' <span style="color:#334155;">{html.escape(it["scheduled_off_text"])}</span>'
                if it["scheduled_off_text"]
                else ""
            )
            return (
                f'<span style="color:{color};"><b>{html.escape(it["name"])}</b> '
                f'{html.escape(it["formula_compact"])}</span>{off_part}'
            )

        if placement == "bottom":
            b_bot = "2px solid #0F172A" if is_last else "1px dotted #CBD5E1"
            sum_rows.append(
                f'<tr>'
                f'<td width="50%" valign="top" style="font-size:{font_sz}; line-height:1.28; padding:{pad}; '
                f'border-left:2px solid #0F172A; border-right:1px solid #94A3B8; border-bottom:{b_bot};">'
                f'{_fmt_cell(left_it)}</td>'
                f'<td width="50%" valign="top" style="font-size:{font_sz}; line-height:1.28; padding:{pad}; '
                f'border-left:1px solid #94A3B8; border-right:2px solid #0F172A; border-bottom:{b_bot};">'
                f'{_fmt_cell(right_it)}</td>'
                f'</tr>'
            )
        else:
            b_bot = "none" if is_last else "1px dotted #CBD5E1"
            sum_rows.append(
                f'<tr>'
                f'<td width="50%" valign="top" style="font-size:{font_sz}; line-height:1.15; padding:{pad}; '
                f'border-right:1px dotted #CBD5E1; border-bottom:{b_bot};">'
                f'{_fmt_cell(left_it)}</td>'
                f'<td width="50%" valign="top" style="font-size:{font_sz}; line-height:1.15; padding:{pad}; border-bottom:{b_bot};">'
                f'{_fmt_cell(right_it)}</td>'
                f'</tr>'
            )

    if placement == "bottom":
        title = "本週助理診數與排休統計（週六有晚診，統計區移至本頁底部）"
        return (
            '<table width="100%" cellspacing="0" cellpadding="1" '
            'style="border-collapse:collapse; margin-top:8px;">'
            f'<tr><td colspan="2" bgcolor="#F1F5F9" '
            f'style="font-size:10pt; font-weight:bold; border:2px solid #0F172A; padding:5px 8px;">'
            f'{title}</td></tr>'
            f'{"".join(sum_rows)}'
            '</table>'
        )
    return (
        '<table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;">'
        '<tr><td colspan="2" bgcolor="#F1F5F9" '
        'style="font-size:8.5pt; font-weight:bold; border-bottom:1px solid #475569; padding:2px 4px;">'
        '本週助理診數統計</td></tr>'
        f'{"".join(sum_rows)}'
        '</table>'
    )


def _qt_badges_html(badges: list[dict[str, str]]) -> str:
    if not badges:
        return ""
    palette = {
        "demo": ("#FEF3C7", "#78350F"),
        "trial": ("#FEF3C7", "#92400E"),
        "incomplete": ("#FEE2E2", "#991B1B"),
        "diagnostic": ("#EDE9FE", "#5B21B6"),
        "formal": ("#DCFCE7", "#166534"),
        "warn": ("#FEE2E2", "#991B1B"),
    }
    out: list[str] = []
    for b in badges:
        bg, fg = palette.get(b["kind"], ("#F1F5F9", "#0F172A"))
        out.append(
            f'<span style="background-color:{bg}; color:{fg}; font-size:9.5pt; font-weight:bold;">'
            f'【{html.escape(b["text"])}】</span>'
        )
    return " ".join(out)


def generate_single_week_qt_html(
    wdata: dict[str, Any],
    state: AppState,
    show_time_hints: bool = True,
    *,
    extra_cell_pad_px: int = 0,
    duty_pad_v_px: int = 5,
) -> str:
    """Generate clean flat-grid HTML4/CSS2 markup for ONE single A4 portrait page (one Sun-Sat week)."""
    week_docs = wdata["doc_order"]
    n_docs = len(week_docs)
    sat_has_eve = wdata["sat_has_eve"]
    cell_height_px = 102 if sat_has_eve else 132

    date_pct = 6.5
    doc_pct = round((100.0 - date_pct) / (3 * n_docs), 2)

    rows: list[str] = []
    for day in wdata["days"]:
        is_sat = day["weekday"] == 5
        extra_bits: list[str] = []
        if day["is_holiday"]:
            extra_bits.append('<div style="font-size:8.5pt; font-weight:bold; color:#991B1B;">國假</div>')
        if day["is_unprovided"]:
            extra_bits.append('<div style="font-size:8.5pt; font-weight:bold; color:#854D0E;">待確認</div>')

        date_td = (
            f'<td rowspan="4" width="{date_pct}%" align="center" valign="middle" bgcolor="#F8FAFC" '
            f'style="border:2px solid #0F172A; padding:2px;">'
            f'<div style="font-size:10.5pt; font-weight:bold;">{html.escape(day["short_date"])}</div>'
            f'<div style="font-size:9.5pt; color:#1E293B;">({html.escape(day["weekday_zh"])})</div>'
            f'{"".join(extra_bits)}'
            f'</td>'
        )

        # Row 0: Repeating doctor sub-headers (+ Saturday EVE summary spanning 4 rows when no Sat EVE)
        subhdr_tds: list[str] = [date_td]
        staff_tds: list[str] = []
        duty_tds: list[str] = []
        counter_tds: list[str] = []

        for p_key in PERIODS:
            if is_sat and p_key == "EVE" and not sat_has_eve:
                sum_tbl = _qt_summary_table_html(wdata["weekly_assistant_summary"], placement="sat_eve")
                subhdr_tds.append(
                    f'<td colspan="{n_docs}" rowspan="4" valign="top" bgcolor="#FFFFFF" '
                    f'style="border:2px solid #0F172A; padding:0;">{sum_tbl}</td>'
                )
                continue

            p_data = day["periods"][p_key]
            for d_idx, code in enumerate(week_docs):
                pal = _doctor_print_palette(code, state)
                doc_label = format_doctor_display(code)
                left_thick = d_idx == 0
                right_thick = d_idx == n_docs - 1
                b_l = "2px solid #0F172A" if left_thick else "1px solid #64748B"
                b_r = "2px solid #0F172A" if right_thick else "1px solid #64748B"
                subhdr_tds.append(
                    f'<td width="{doc_pct}%" align="center" bgcolor="{pal["bg"]}" '
                    f'style="border-left:{b_l}; border-right:{b_r}; border-top:2px solid #0F172A; '
                    f'border-bottom:1px solid #64748B; color:{pal["text"]}; '
                    f'font-size:9.5pt; font-weight:bold; padding:4px 1px;">{html.escape(doc_label)}</td>'
                )
                staff_cell_h = (cell_height_px + 60) if (is_sat and not sat_has_eve) else cell_height_px
                staff_tds.append(
                    _qt_doctor_cell_html(
                        p_data["doctors"][code],
                        show_time_hints,
                        staff_cell_h,
                        left_thick=left_thick,
                        right_thick=right_thick,
                        state=state,
                        extra_cell_pad_px=extra_cell_pad_px,
                    )
                )

            # 值日生（上）與櫃檯（下）保留空白手寫欄（供組長／非跟診人員手寫，不填入跟診助理姓名）
            pad_v = max(2, int(duty_pad_v_px))
            duty_tds.append(
                f'<td colspan="{n_docs}" height="20" valign="middle" bgcolor="#FFFFFF" '
                f'style="border-left:2px solid #0F172A; border-right:2px solid #0F172A; '
                f'border-top:1px solid #64748B; border-bottom:1px solid #CBD5E1; '
                f'font-size:9.5pt; padding:{pad_v}px 6px;"><b>值日生：</b></td>'
            )
            counter_tds.append(
                f'<td colspan="{n_docs}" height="20" valign="middle" bgcolor="#FFFFFF" '
                f'style="border-left:2px solid #0F172A; border-right:2px solid #0F172A; '
                f'border-top:1px solid #CBD5E1; border-bottom:2px solid #0F172A; '
                f'font-size:9.5pt; padding:{pad_v}px 6px;"><b>櫃檯：</b></td>'
            )

        rows.append(f'<tr>{"".join(subhdr_tds)}</tr>')
        rows.append(f'<tr>{"".join(staff_tds)}</tr>')
        rows.append(f'<tr>{"".join(duty_tds)}</tr>')
        rows.append(f'<tr>{"".join(counter_tds)}</tr>')

    bottom_html = (
        _qt_summary_table_html(wdata["weekly_assistant_summary"], placement="bottom")
        if sat_has_eve
        else ""
    )
    hol_note = (
        f' ｜ 國定假日：{html.escape("、".join(wdata["holidays_in_week"]))}（每人折抵 2 診）'
        if wdata["holidays_in_week"]
        else ""
    )
    badges_html = _qt_badges_html(wdata["badges"])
    doctor_legend = wdata.get("doctor_legend", "")
    legend_div = (
        f'<div align="center" style="font-size:9.2pt; font-weight:bold; color:#1E293B; margin-bottom:5px;">'
        f'{html.escape(doctor_legend)}</div>'
        if doctor_legend
        else ""
    )

    cyc_rng = wdata.get("cycle_range_text")
    if not cyc_rng:
        cs_d, ce_d = cycle_date_range(int(wdata.get("cycle_index", 1)))
        cyc_rng = f"{cs_d.month}/{cs_d.day}–{ce_d.month}/{ce_d.day}"
    body = (
        f'<div align="center" style="font-size:11.5pt; font-weight:bold; margin-bottom:3px;">'
        f'{html.escape(wdata["cycle_label"])}（第 {wdata["week_in_cycle"]} 週／共 4 週｜四週變形 {html.escape(cyc_rng)}）｜'
        f'{html.escape(wdata["week_range_text"])} {badges_html}</div>'
        f'<div align="center" style="font-size:9.5pt; color:#334155; margin-bottom:2px;">'
        f'{html.escape(wdata["sunday_note"])}{hol_note}</div>'
        f'{legend_div}'
        f'<table width="100%" cellspacing="0" cellpadding="0" '
        f'style="border-collapse:collapse; border:2px solid #0F172A;">'
        f'<tr>'
        f'<th width="{date_pct}%" bgcolor="#F1F5F9" style="border:2px solid #0F172A; font-size:10pt; padding:5px 2px;">日期</th>'
        f'<th colspan="{n_docs}" bgcolor="#F1F5F9" style="border:2px solid #0F172A; font-size:11pt; padding:5px;">早班</th>'
        f'<th colspan="{n_docs}" bgcolor="#F1F5F9" style="border:2px solid #0F172A; font-size:11pt; padding:5px;">午班</th>'
        f'<th colspan="{n_docs}" bgcolor="#F1F5F9" style="border:2px solid #0F172A; font-size:11pt; padding:5px;">晚班</th>'
        f'</tr>'
        f'{"".join(rows)}'
        f'</table>'
        f'{bottom_html}'
    )
    return (
        f'<html><body style="font-family:{QT_FONT_STACK}; color:#0F172A; margin:0; padding:0;">'
        f'{body}</body></html>'
    )


def generate_qt_printable_html(
    state: AppState,
    result: Optional[ScheduleResult],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> str:
    """Generate clean HTML4/CSS2 markup compatible with Qt QTextDocument A4 printing."""
    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices, result=result)
    pages: list[str] = []
    for idx_pos, wk in enumerate(target_weeks):
        wdata = build_weekly_sheet_data(state, result, wk, adjacent_states=adjacent_states)
        single = generate_single_week_qt_html(wdata, state, show_time_hints=show_time_hints)
        # Strip outer <html><body>...</body></html> wrapper for combined multi-page HTML
        start_tag = single.find(">", single.find("<body")) + 1
        end_tag = single.rfind("</body>")
        inner = single[start_tag:end_tag] if (start_tag > 0 and end_tag > start_tag) else single
        pb = ' style="page-break-after:always;"' if idx_pos < len(target_weeks) - 1 else ""
        pages.append(f'<div{pb}>{inner}</div>')

    return (
        f'<html><body style="font-family:{QT_FONT_STACK}; color:#0F172A; margin:0; padding:0;">'
        f'{"".join(pages)}</body></html>'
    )


# ---------------------------------------------------------------------------
# Strict 1-Week-Per-A4-Portrait-Page Qt Vector Renderer & PDF Export
# ---------------------------------------------------------------------------

def render_weeks_to_painter_device(
    device: Any,
    state: AppState,
    result: Optional[ScheduleResult],
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    week_indices: Optional[Iterable[Union[int, str, dt.date]]] = None,
    show_time_hints: bool = True,
    adjacent_states: Optional[list[AppState]] = None,
) -> int:
    """Render each Sun-Sat week onto STRICTLY 1 A4 portrait page of a QPrinter / QPdfWriter.

    Uses per-week QTextDocument layout + QPainter vector scaling so multi-week export of N weeks
    ALWAYS produces strictly N pages with zero clipping, zero split tables, and zero blank pages.
    """
    from PySide6 import QtCore, QtGui

    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices, result=result)
    if not target_weeks:
        return 0

    # Determine printable rectangle in device pixels
    if hasattr(device, "pageRect"):
        try:
            from PySide6 import QtPrintSupport
            target_rect = device.pageRect(QtPrintSupport.QPrinter.Unit.DevicePixel)
        except Exception:
            target_rect = QtCore.QRectF(0, 0, device.width(), device.height())
    else:
        target_rect = QtCore.QRectF(0, 0, device.width(), device.height())

    # Logical width matching A4 portrait proportions (~870px -> ~62px per doctor, ~0.86x scale)
    logical_width = 870.0

    painter = QtGui.QPainter()
    if not painter.begin(device):
        raise RuntimeError("無法初始化 Qt 列印／PDF 繪製裝置。")
    try:
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
        base_font = QtGui.QFont("Microsoft JhengHei", 9)

        def _layout_week_doc(wdata_obj: dict[str, Any], extra_pad: int, duty_pad: int) -> tuple[QtGui.QTextDocument, float, float]:
            html_str = generate_single_week_qt_html(
                wdata_obj,
                state,
                show_time_hints=show_time_hints,
                extra_cell_pad_px=extra_pad,
                duty_pad_v_px=duty_pad,
            )
            d = QtGui.QTextDocument()
            d.setDocumentMargin(0)
            d.setDefaultFont(base_font)
            d.setHtml(html_str)
            # Set textWidth AFTER setHtml (and do NOT call adjustSize, which collapses width="100%" tables)
            d.setTextWidth(logical_width)
            sz = d.size()
            return d, max(logical_width, float(sz.width())), max(1.0, float(sz.height()))

        for idx_pos, wk in enumerate(target_weeks):
            if idx_pos > 0:
                device.newPage()

            wdata = build_weekly_sheet_data(state, result, wk, adjacent_states=adjacent_states)
            doc, doc_w, doc_h = _layout_week_doc(wdata, 0, 3)
            target_h = doc_w * (float(target_rect.height()) / float(target_rect.width()))

            if doc_h < target_h * 0.93:
                slack = target_h * 0.96 - doc_h
                duty_pad = min(7, max(3, 3 + int((slack * 0.20) / 24.0)))
                rem_slack = max(0.0, slack - 24.0 * (duty_pad - 3))
                extra_pad = max(0, min(65, int(rem_slack / 6.0)))
                doc2, doc2_w, doc2_h = _layout_week_doc(wdata, extra_pad, duty_pad)
                if doc2_h > target_h and extra_pad > 0:
                    overshoot = doc2_h - target_h
                    adj_pad = max(0, extra_pad - int(overshoot / 6.0) - 2)
                    doc2, doc2_w, doc2_h = _layout_week_doc(wdata, adj_pad, duty_pad)
                if doc2_h <= target_h and doc2_w <= doc_w + 1.0:
                    doc, doc_w, doc_h = doc2, doc2_w, doc2_h

            scale_x = float(target_rect.width()) / doc_w
            scale_y = float(target_rect.height()) / doc_h
            scale = min(scale_x, scale_y)

            x_offset = max(0.0, (float(target_rect.width()) - doc_w * scale) * 0.5)

            painter.save()
            painter.translate(x_offset, 0.0)
            painter.scale(scale, scale)
            doc.drawContents(painter, QtCore.QRectF(0.0, 0.0, doc_w, doc_h))
            painter.restore()
    finally:
        painter.end()

    return len(target_weeks)


def export_weeks_pdf(
    state: AppState,
    result: Optional[ScheduleResult],
    output_path: Union[str, Path],
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    show_time_hints: bool = True,
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
    week_indices: Optional[Iterable[Union[int, str, dt.date]]] = None,
) -> str:
    """Export one or more Sun-Sat weeks to a native A4 portrait PDF (strictly 1 week per page)."""
    import sys
    from PySide6 import QtCore, QtGui, QtPrintSupport, QtWidgets

    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices, result=result)
    if not allow_stale:
        if result is None:
            if state.active_clinics():
                raise ValueError("尚未產生排班結果，無法列印或匯出 PDF。")
        else:
            freshness, reason = check_result_freshness(
                state, result, adjacent_states=adjacent_states, target_week_keys=target_weeks
            )
            if freshness != "fresh":
                raise ValueError(f"無法輸出列印／PDF（{reason}），請先重新排班後再輸出。")

    # QTextDocument font metrics require a Qt GUI application instance
    if QtGui.QGuiApplication.instance() is None:
        QtWidgets.QApplication(sys.argv[:1])

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QtPrintSupport.QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(out))
    printer.setPageSize(QtGui.QPageSize(QtGui.QPageSize.PageSizeId.A4))
    printer.setPageOrientation(QtGui.QPageLayout.Orientation.Portrait)
    printer.setPageMargins(QtCore.QMarginsF(6, 6, 6, 6), QtGui.QPageLayout.Unit.Millimeter)

    render_weeks_to_painter_device(
        printer,
        state,
        result,
        week_keys=target_weeks,
        show_time_hints=show_time_hints,
        adjacent_states=adjacent_states,
    )
    return str(out)
