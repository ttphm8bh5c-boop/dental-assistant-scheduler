"""Printable Clinic Paper Weekly Roster & Quota Summary Excel Exporter."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break

from dental_scheduler.models import (
    AppState,
    DOCTOR_PALETTE,
    MAIN_DOCTOR_ORDER,
    PERIODS,
    PERIOD_LABELS,
    WEEKDAY_ZH,
    check_result_freshness,
    cycle_date_range,
    cycle_index_for_date,
    format_clinic_staff_requirement,
    format_doctor_display,
    format_week_label,
    week_key_for_date,
    weekday_zh_for_date,
)
from dental_scheduler.print_sheet import (
    PAPER_DOCTOR_COLORS,
    _format_assistant_display_name,
    _format_concise_gap_text,
    build_doctor_legend_text,
    build_weekly_sheet_data,
    format_result_status_badge,
    resolve_week_keys,
)
from dental_scheduler.solver import ScheduleResult, compute_schedule_summaries


# ---------------------------------------------------------------------------
# Shared Excel Styles (Traditional Chinese, Color + B&W Print Readable)
# ---------------------------------------------------------------------------

HEADER_FILL = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
WARN_FILL = PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid")
ALERT_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
OK_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
CLOSED_FILL = PatternFill(start_color="FAFAFA", end_color="FAFAFA", fill_type="solid")
WHITE_FILL = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")

FONT_NAME = "Microsoft JhengHei"
HEADER_FONT = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
TITLE_FONT = Font(name=FONT_NAME, size=12, bold=True, color="0F172A")
SUBTITLE_FONT = Font(name=FONT_NAME, size=9, color="334155")
SECTION_FONT = Font(name=FONT_NAME, size=11, bold=True, color="1E293B")
BODY_FONT = Font(name=FONT_NAME, size=9.5, color="0F172A")
BOLD_BODY_FONT = Font(name=FONT_NAME, size=9.5, bold=True, color="0F172A")

PAPER_TITLE_FONT = Font(name=FONT_NAME, size=11, bold=True, color="0F172A")
PAPER_SUBTITLE_FONT = Font(name=FONT_NAME, size=8.5, color="334155")
PAPER_PERIOD_FONT = Font(name=FONT_NAME, size=9.5, bold=True, color="0F172A")
PAPER_DATE_FONT = Font(name=FONT_NAME, size=9, bold=True, color="0F172A")
PAPER_CELL_FONT = Font(name=FONT_NAME, size=8.5, color="0F172A")
PAPER_CELL_GAP_FONT = Font(name=FONT_NAME, size=8, bold=True, color="991B1B")
PAPER_CLOSED_FONT = Font(name=FONT_NAME, size=11, bold=True, color="475569")
PAPER_UNP_FONT = Font(name=FONT_NAME, size=8, bold=True, color="854D0E")
PAPER_DUTY_FONT = Font(name=FONT_NAME, size=8, bold=True, color="1E293B")
PAPER_SUM_TITLE_FONT = Font(name=FONT_NAME, size=8.5, bold=True, color="0F172A")
PAPER_SUM_FONT = Font(name=FONT_NAME, size=7.8, color="0F172A")

THIN_GRAY = Side(style="thin", color="64748B")
THIN_LIGHT = Side(style="thin", color="CBD5E1")
THICK_DARK = Side(style="medium", color="0F172A")

CELL_BORDER = Border(left=THIN_LIGHT, right=THIN_LIGHT, top=THIN_LIGHT, bottom=THIN_LIGHT)


def _doc_excel_palette(code: str, state: AppState) -> tuple[str, str]:
    """Return (bg_hex_no_hash, text_hex_no_hash) for clinic paper doctor sub-header."""
    if code in PAPER_DOCTOR_COLORS:
        p = PAPER_DOCTOR_COLORS[code]
        return p["bg"].lstrip("#"), p["text"].lstrip("#")
    if code in DOCTOR_PALETTE:
        p = DOCTOR_PALETTE[code]
        return p.get("bg", p.get("tint", "#F1F5F9")).lstrip("#"), p.get("text", "#0F172A").lstrip("#")
    rule = state.doctor_rules.get(code)
    solid = rule.color if (rule and rule.color) else "#475569"
    h = solid.lstrip("#")
    if len(h) == 6:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        bg = f"{int(255 * 0.86 + r * 0.14):02X}{int(255 * 0.86 + g * 0.14):02X}{int(255 * 0.86 + b * 0.14):02X}"
        txt = f"{int(r * 0.55):02X}{int(g * 0.55):02X}{int(b * 0.55):02X}"
        return bg, txt
    return "F1F5F9", "0F172A"


def _set_range_border(
    ws,
    r1: int,
    c1: int,
    r2: int,
    c2: int,
    left: Optional[Side] = None,
    right: Optional[Side] = None,
    top: Optional[Side] = None,
    bottom: Optional[Side] = None,
) -> None:
    """Apply outer edges to a rectangular cell range (works cleanly on merged cells)."""
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            cell = ws.cell(row=r, column=c)
            b = cell.border
            cell.border = Border(
                left=left if (c == c1 and left is not None) else b.left,
                right=right if (c == c2 and right is not None) else b.right,
                top=top if (r == r1 and top is not None) else b.top,
                bottom=bottom if (r == r2 and bottom is not None) else b.bottom,
            )


def _style_header_row(ws, row_idx: int, num_cols: int) -> None:
    ws.row_dimensions[row_idx].height = 24
    for col in range(1, num_cols + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = CELL_BORDER


def _auto_fit_columns(ws, min_width: int = 9, max_width: int = 44) -> None:
    for col_cells in ws.columns:
        col_letter = get_column_letter(col_cells[0].column)
        best = min_width
        for cell in col_cells:
            if cell.row <= 2 and ws.merged_cells.ranges:
                continue
            val = "" if cell.value is None else str(cell.value)
            lines = val.splitlines() or [""]
            longest = max(sum(2 if ord(ch) > 127 else 1 for ch in line) for line in lines)
            best = max(best, min(max_width, longest + 3))
        ws.column_dimensions[col_letter].width = best


def _format_short_off_dates(dates: list[str]) -> str:
    if not dates:
        return "—"
    out = []
    for d_str in dates:
        d = dt.date.fromisoformat(d_str)
        out.append(f"{d.month}/{d.day}(週{WEEKDAY_ZH[d.weekday()]})")
    return "、".join(out)


def _collect_workbook_doc_order(
    state: AppState,
    week_datas: list[dict[str, Any]],
) -> list[str]:
    order = list(MAIN_DOCTOR_ORDER)
    for wd in week_datas:
        for code in wd["doc_order"]:
            if code not in order:
                order.append(code)
    return order


def _write_weekly_paper_sheet(
    ws,
    state: AppState,
    week_datas: list[dict[str, Any]],
) -> None:
    """Populate Sheet 1 ('週班表') matching the exact A4 portrait clinic paper layout."""
    ws.title = "週班表"
    ws.views.sheetView[0].showGridLines = True

    doc_order = _collect_workbook_doc_order(state, week_datas)
    n_docs = len(doc_order)
    total_cols = 1 + 3 * n_docs
    last_col_letter = get_column_letter(total_cols)

    # Column widths tuned for crisp A4 portrait printing (fitToWidth=1)
    ws.column_dimensions["A"].width = 7.8
    doc_col_width = 7.4 if n_docs <= 5 else 6.4
    for col_i in range(2, total_cols + 1):
        ws.column_dimensions[get_column_letter(col_i)].width = doc_col_width

    period_col_ranges: dict[str, tuple[int, int]] = {
        "AM": (2, 1 + n_docs),
        "PM": (2 + n_docs, 1 + 2 * n_docs),
        "EVE": (2 + 2 * n_docs, 1 + 3 * n_docs),
    }
    period_titles = {"AM": "早班", "PM": "午班", "EVE": "晚班"}

    cur_row = 1
    for w_idx_pos, wdata in enumerate(week_datas):
        sat_has_eve = bool(wdata["sat_has_eve"])
        badges_txt = "".join(f"【{b['text']}】" for b in wdata["badges"])
        hol_note = (
            f" ｜ 國定假日：{'、'.join(wdata['holidays_in_week'])}（每人折抵 2 診）"
            if wdata["holidays_in_week"]
            else ""
        )

        # Row 0: Week Header Banner
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=total_cols)
        c_title = ws.cell(
            row=cur_row,
            column=1,
            value=f"{wdata['cycle_label']}（第 {wdata['week_in_cycle']} 週）｜{wdata['week_range_text']} {badges_txt}".strip(),
        )
        c_title.font = PAPER_TITLE_FONT
        c_title.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[cur_row].height = 20
        cur_row += 1

        # Row 1: Sunday Closed, Holiday Note & Visible Doctor Full-Name Legend (Dr.I 林依靜 etc.)
        doc_legend = wdata.get("doctor_legend") or build_doctor_legend_text(state, doc_order)
        sub_text = f"{wdata['sunday_note']}{hol_note}"
        if doc_legend:
            sub_text = f"{sub_text} ｜ {doc_legend}"
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=total_cols)
        c_sub = ws.cell(row=cur_row, column=1, value=sub_text)
        c_sub.font = PAPER_SUBTITLE_FONT
        c_sub.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[cur_row].height = 22
        cur_row += 1

        # Row 2: Period Header Row (日期 | 早班 | 午班 | 晚班)
        hdr_row = cur_row
        c_dh = ws.cell(row=hdr_row, column=1, value="日期")
        c_dh.font = PAPER_PERIOD_FONT
        c_dh.fill = SUBHEADER_FILL
        c_dh.alignment = Alignment(horizontal="center", vertical="center")
        _set_range_border(
            ws, hdr_row, 1, hdr_row, 1,
            left=THICK_DARK, right=THICK_DARK, top=THICK_DARK, bottom=THICK_DARK,
        )

        for p_key in PERIODS:
            c1, c2 = period_col_ranges[p_key]
            ws.merge_cells(start_row=hdr_row, start_column=c1, end_row=hdr_row, end_column=c2)
            cp = ws.cell(row=hdr_row, column=c1, value=period_titles[p_key])
            cp.font = PAPER_PERIOD_FONT
            cp.fill = SUBHEADER_FILL
            cp.alignment = Alignment(horizontal="center", vertical="center")
            _set_range_border(
                ws, hdr_row, c1, hdr_row, c2,
                left=THICK_DARK, right=THICK_DARK, top=THICK_DARK, bottom=THICK_DARK,
            )
        ws.row_dimensions[hdr_row].height = 18
        cur_row += 1

        # Mon..Sat 6 Day Rows (each day = 4 rows: sub-header, staff, 值日生, 櫃檯)
        staff_row_base_h = 34.0 if sat_has_eve else 42.0
        for day in wdata["days"]:
            is_sat = day["weekday"] == 5
            r0 = cur_row      # Repeating doctor sub-headers
            r1 = cur_row + 1  # Staff names / special time / "/" / "待確認" / gaps
            r2 = cur_row + 2  # 值日生 ONLY
            r3 = cur_row + 3  # 櫃檯 ONLY

            # Date Column (merged across r0..r3)
            date_lines = [day["short_date"], f"({day['weekday_zh']})"]
            if day["is_holiday"]:
                date_lines.append("國假")
            if day["is_unprovided"]:
                date_lines.append("待確認")
            ws.merge_cells(start_row=r0, start_column=1, end_row=r3, end_column=1)
            cd = ws.cell(row=r0, column=1, value="\n".join(date_lines))
            cd.font = PAPER_DATE_FONT
            cd.fill = WARN_FILL if day["is_unprovided"] else ZEBRA_FILL
            cd.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            _set_range_border(
                ws, r0, 1, r3, 1,
                left=THICK_DARK, right=THICK_DARK, top=THICK_DARK, bottom=THICK_DARK,
            )

            max_staff_lines = 3
            for p_key in PERIODS:
                c1, c2 = period_col_ranges[p_key]

                # Special Case: Saturday EVE merged into 2-column Weekly Summary when no Sat EVE clinics
                if is_sat and p_key == "EVE" and not sat_has_eve:
                    items = wdata["weekly_assistant_summary"]
                    half = (len(items) + 1) // 2
                    left_lines = [it["display_line"] for it in items[:half]]
                    right_lines = [it["display_line"] for it in items[half:]]

                    ws.merge_cells(start_row=r0, start_column=c1, end_row=r0, end_column=c2)
                    st_cell = ws.cell(row=r0, column=c1, value="本週助理診數統計")
                    st_cell.font = PAPER_SUM_TITLE_FONT
                    st_cell.fill = SUBHEADER_FILL
                    st_cell.alignment = Alignment(horizontal="center", vertical="center")
                    _set_range_border(
                        ws, r0, c1, r0, c2,
                        left=THICK_DARK, right=THICK_DARK, top=THICK_DARK, bottom=THIN_GRAY,
                    )

                    mid_c = c1 + (c2 - c1) // 2
                    ws.merge_cells(start_row=r1, start_column=c1, end_row=r3, end_column=mid_c)
                    lc = ws.cell(row=r1, column=c1, value="\n".join(left_lines))
                    lc.font = PAPER_SUM_FONT
                    lc.fill = WHITE_FILL
                    lc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

                    ws.merge_cells(start_row=r1, start_column=mid_c + 1, end_row=r3, end_column=c2)
                    rc = ws.cell(row=r1, column=mid_c + 1, value="\n".join(right_lines))
                    rc.font = PAPER_SUM_FONT
                    rc.fill = WHITE_FILL
                    rc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

                    _set_range_border(
                        ws, r1, c1, r3, mid_c,
                        left=THICK_DARK, right=THIN_GRAY, top=THIN_GRAY, bottom=THICK_DARK,
                    )
                    _set_range_border(
                        ws, r1, mid_c + 1, r3, c2,
                        left=THIN_GRAY, right=THICK_DARK, top=THIN_GRAY, bottom=THICK_DARK,
                    )
                    max_staff_lines = max(max_staff_lines, len(left_lines), len(right_lines))
                    continue

                p_data = day["periods"][p_key]
                for d_offset, code in enumerate(doc_order):
                    col = c1 + d_offset
                    doc_info = p_data["doctors"].get(
                        code,
                        {
                            "is_open": False,
                            "is_unprovided": day["is_unprovided"],
                            "time_hint": "",
                            "assistants": [],
                            "locked": [],
                            "has_gap": False,
                            "gap_text": "",
                        },
                    )
                    bg_hex, txt_hex = _doc_excel_palette(code, state)

                    # r0: Repeating doctor sub-header with pastel fill + Dr.X text
                    ch = ws.cell(row=r0, column=col, value=format_doctor_display(code))
                    ch.fill = PatternFill(start_color=bg_hex, end_color=bg_hex, fill_type="solid")
                    ch.font = Font(name=FONT_NAME, size=8.5, bold=True, color=txt_hex)
                    ch.alignment = Alignment(horizontal="center", vertical="center")
                    ch.border = Border(
                        left=THICK_DARK if d_offset == 0 else THIN_GRAY,
                        right=THICK_DARK if d_offset == n_docs - 1 else THIN_GRAY,
                        top=THICK_DARK,
                        bottom=THIN_GRAY,
                    )

                    # r1: Clinic cell (names vertically, special time if non-default, "/", "待確認", gap)
                    cb = ws.cell(row=r1, column=col)
                    if doc_info.get("is_unprovided"):
                        cb.value = "待確認"
                        cb.font = PAPER_UNP_FONT
                        cb.fill = WARN_FILL
                        cb.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    elif not doc_info["is_open"]:
                        cb.value = "/"
                        cb.font = PAPER_CLOSED_FONT
                        cb.fill = CLOSED_FILL
                        cb.alignment = Alignment(horizontal="center", vertical="center")
                    else:
                        cell_lines: list[str] = []
                        is_ik = bool(doc_info.get("ik_shared"))
                        if is_ik:
                            cell_lines.append("Dr.I／Dr.K 共用")
                        if doc_info["time_hint"]:
                            cell_lines.append(doc_info["time_hint"])
                        if doc_info.get("display_assistants"):
                            names = list(doc_info["display_assistants"])
                        else:
                            raw_names = doc_info["assistants"] if doc_info["assistants"] else doc_info["locked"]
                            names = [_format_assistant_display_name(state, n) for n in raw_names]
                        cell_lines.extend(names)
                        if doc_info["has_gap"]:
                            cell_lines.append(f"[{doc_info['gap_text']}]")
                        cb.value = "\n".join(cell_lines)
                        cb.font = PAPER_CELL_GAP_FONT if doc_info["has_gap"] else PAPER_CELL_FONT
                        cb.fill = (
                            ALERT_FILL
                            if doc_info["has_gap"]
                            else (PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid") if is_ik else WHITE_FILL)
                        )
                        cb.alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)
                        max_staff_lines = max(max_staff_lines, len(cell_lines))

                    cb.border = Border(
                        left=THICK_DARK if d_offset == 0 else THIN_GRAY,
                        right=THICK_DARK if d_offset == n_docs - 1 else THIN_GRAY,
                        top=THIN_GRAY,
                        bottom=THIN_GRAY,
                    )

                # r2: 值日生（上）、r3: 櫃檯（下），各佔整段全寬空白手寫欄（不填入跟診助理姓名）
                ws.merge_cells(start_row=r2, start_column=c1, end_row=r2, end_column=c2)
                cduty = ws.cell(row=r2, column=c1, value="值日生：")
                cduty.font = PAPER_DUTY_FONT
                cduty.fill = WHITE_FILL
                cduty.alignment = Alignment(horizontal="left", vertical="center")
                _set_range_border(
                    ws, r2, c1, r2, c2,
                    left=THICK_DARK, right=THICK_DARK, top=THIN_GRAY, bottom=THIN_GRAY,
                )

                ws.merge_cells(start_row=r3, start_column=c1, end_row=r3, end_column=c2)
                ccounter = ws.cell(row=r3, column=c1, value="櫃檯：")
                ccounter.font = PAPER_DUTY_FONT
                ccounter.fill = WHITE_FILL
                ccounter.alignment = Alignment(horizontal="left", vertical="center")
                _set_range_border(
                    ws, r3, c1, r3, c2,
                    left=THICK_DARK, right=THICK_DARK, top=THIN_GRAY, bottom=THICK_DARK,
                )

            ws.row_dimensions[r0].height = 15
            ws.row_dimensions[r1].height = max(staff_row_base_h, max_staff_lines * 11.8 + 4.0)
            ws.row_dimensions[r2].height = 14.0
            ws.row_dimensions[r3].height = 14.0
            cur_row += 4

        # Special Case: Saturday HAS EVE clinic -> place 2-column Weekly Summary at BOTTOM OF SAME PAGE
        if sat_has_eve:
            items = wdata["weekly_assistant_summary"]
            half = (len(items) + 1) // 2
            mid_col = total_cols // 2

            # Summary Title Row
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=total_cols)
            bt = ws.cell(
                row=cur_row,
                column=1,
                value="本週助理診數與排休統計（週六有晚診，統計區置於同頁底部）",
            )
            bt.font = PAPER_SUM_TITLE_FONT
            bt.fill = SUBHEADER_FILL
            bt.alignment = Alignment(horizontal="left", vertical="center")
            _set_range_border(
                ws, cur_row, 1, cur_row, total_cols,
                left=THICK_DARK, right=THICK_DARK, top=THICK_DARK, bottom=THIN_GRAY,
            )
            ws.row_dimensions[cur_row].height = 16
            cur_row += 1

            for r_i in range(half):
                left_it = items[r_i]
                right_it = items[r_i + half] if (r_i + half) < len(items) else None
                is_last_sum = r_i == half - 1
                bot_side = THICK_DARK if is_last_sum else THIN_LIGHT

                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=mid_col)
                lc = ws.cell(row=cur_row, column=1, value=left_it["display_line"])
                lc.font = PAPER_CELL_GAP_FONT if (left_it["shortfall"] > 0 or left_it["negative_target"]) else PAPER_SUM_FONT
                lc.fill = WHITE_FILL
                lc.alignment = Alignment(horizontal="left", vertical="center")
                _set_range_border(
                    ws, cur_row, 1, cur_row, mid_col,
                    left=THICK_DARK, right=THIN_GRAY, top=THIN_LIGHT, bottom=bot_side,
                )

                ws.merge_cells(start_row=cur_row, start_column=mid_col + 1, end_row=cur_row, end_column=total_cols)
                rc = ws.cell(row=cur_row, column=mid_col + 1, value=right_it["display_line"] if right_it else "")
                rc.font = (
                    PAPER_CELL_GAP_FONT
                    if (right_it and (right_it["shortfall"] > 0 or right_it["negative_target"]))
                    else PAPER_SUM_FONT
                )
                rc.fill = WHITE_FILL
                rc.alignment = Alignment(horizontal="left", vertical="center")
                _set_range_border(
                    ws, cur_row, mid_col + 1, cur_row, total_cols,
                    left=THIN_GRAY, right=THICK_DARK, top=THIN_LIGHT, bottom=bot_side,
                )
                ws.row_dimensions[cur_row].height = 14.5
                cur_row += 1

        week_end_row = cur_row - 1
        if w_idx_pos < len(week_datas) - 1:
            ws.row_breaks.append(Break(id=week_end_row))

    last_row = max(1, cur_row - 1)

    # A4 Portrait Print Setup (ready to print directly upon opening)
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = len(week_datas)
    ws.page_margins.left = 0.22
    ws.page_margins.right = 0.22
    ws.page_margins.top = 0.28
    ws.page_margins.bottom = 0.28
    ws.page_margins.header = 0.12
    ws.page_margins.footer = 0.12
    ws.print_area = f"A1:{last_col_letter}{last_row}"
    ws.print_options.horizontalCentered = True


def _format_cycle_scope_label(state: AppState, target_weeks: Optional[list[str]]) -> str:
    if target_weeks:
        c_idx = cycle_index_for_date(target_weeks[0])
        cs, ce = cycle_date_range(c_idx)
        return f"第 {c_idx} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day} 四週變形班表)"
    return f"{state.year} 年 {state.month} 月"


def _write_weekly_and_cycle_summary_sheet(
    wb: Workbook,
    state: AppState,
    result: ScheduleResult,
    summaries: dict[str, list[dict[str, Any]]],
    scope_label: Optional[str] = None,
) -> None:
    """Populate Sheet 2 ('週與四週期摘要') directly from solver.compute_schedule_summaries."""
    ws = wb.create_sheet(title="週與四週期摘要")
    ws.views.sheetView[0].showGridLines = True

    weekly_headers = [
        "助理姓名",
        "週期",
        "週次",
        "週區間(日–六)",
        "排休日",
        "實排",
        "特休天數",
        "特休折抵",
        "國假折抵",
        "合計",
        "應排",
        "差額",
        "工時(h)",
        "資料狀態",
        "摘要說明",
    ]
    n_cols = len(weekly_headers)
    last_col = get_column_letter(n_cols)

    res_badge = format_result_status_badge(result)
    badge_str = f"【{res_badge['text']}】" if res_badge else ""
    doc_legend = build_doctor_legend_text(state, list(MAIN_DOCTOR_ORDER) + [
        c for c in state.active_doctor_codes() if c not in MAIN_DOCTOR_ORDER
    ])

    ws.merge_cells(f"A1:{last_col}1")
    lbl_str = scope_label or f"{state.year} 年 {state.month} 月"
    ws["A1"] = f"週與四週期診次摘要 — {lbl_str} {badge_str}".strip()
    ws["A1"].font = TITLE_FONT
    ws.row_dimensions[1].height = 24

    ws.merge_cells(f"A2:{last_col}2")
    ws["A2"] = (
        f"狀態：{res_badge['text'] if res_badge else result.status_label} ｜ {result.formal_status_message} ｜ "
        f"{doc_legend} ｜ 產出時間：{result.solved_at}"
    )
    ws["A2"].font = SUBTITLE_FONT
    ws.row_dimensions[2].height = 18

    ws["A3"] = "一、每人每週診次與折抵明細（週日～週六結算，實排＋特休折抵＋國假折抵＝12）"
    ws["A3"].font = SECTION_FONT
    ws.row_dimensions[3].height = 20

    for idx, h in enumerate(weekly_headers, 1):
        ws.cell(row=4, column=idx, value=h)
    _style_header_row(ws, 4, n_cols)

    r_idx = 5
    for row in summaries["weekly_quota_rows"]:
        a_name = str(row["assistant_name"])
        a_obj = state.assistants.get(a_name)
        is_trainee = bool(getattr(a_obj, "is_trainee", False)) if a_obj is not None else False
        is_active = bool(getattr(a_obj, "active", True)) if a_obj is not None else True
        if (not is_active or is_trainee) and int(row.get("actual_clinics", 0)) == 0:
            continue

        status_txt = "完整" if row["data_complete"] else f"資料未齊（缺 {len(row['missing_dates'])} 日）"
        if is_trainee:
            status_txt = "見習（不計正式人力）"
        elif row["negative_target"]:
            status_txt = "資料待確認（目標<0）"
        elif row["is_full_week_annual_leave"]:
            status_txt = "整週特休（0 診）"

        vals = [
            _format_assistant_display_name(state, a_name),
            f"第 {row['cycle_index']} 週期",
            f"第 {row['week_in_cycle']} 週",
            f"{row['week_start']} ~ {row['week_end']}",
            _format_short_off_dates(row["scheduled_off_dates"]),
            row["actual_clinics"],
            row["annual_leave_days"],
            row["annual_credit"],
            row["holiday_credit"],
            row["total_counted"],
            0 if is_trainee else row["required_clinics"],
            0 if is_trainee else row["delta"],
            row["worked_hours"],
            status_txt,
            row["summary_text"],
        ]
        for col, v in enumerate(vals, 1):
            c = ws.cell(row=r_idx, column=col, value=v)
            c.font = BOLD_BODY_FONT if col in (1, 10, 12) else BODY_FONT
            c.border = CELL_BORDER
            c.alignment = Alignment(
                horizontal="left" if col in (5, 14, 15) else "center",
                vertical="center",
                wrap_text=True,
            )
            if row["negative_target"] or row["shortfall"] > 0:
                c.fill = ALERT_FILL
            elif not row["data_complete"]:
                c.fill = WARN_FILL
            elif row["delta"] == 0 and col in (10, 11, 12):
                c.fill = OK_FILL
            elif r_idx % 2 == 1:
                c.fill = ZEBRA_FILL
        ws.row_dimensions[r_idx].height = 20
        r_idx += 1

    # Section 2: 4-Week Cycle Totals
    r_idx += 1
    ws.cell(row=r_idx, column=1, value="二、四週期（28 天）累計總表").font = SECTION_FONT
    ws.row_dimensions[r_idx].height = 20
    r_idx += 1

    cycle_headers = [
        "助理姓名",
        "週期",
        "週期區間",
        "涵蓋週數",
        "完整週數",
        "排休天數",
        "實排合計",
        "特休天數",
        "特休折抵",
        "國假折抵",
        "合計",
        "應排合計",
        "差額",
        "總工時(h)",
        "摘要說明",
    ]
    for idx, h in enumerate(cycle_headers, 1):
        ws.cell(row=r_idx, column=idx, value=h)
    _style_header_row(ws, r_idx, len(cycle_headers))
    r_idx += 1

    for crow in summaries["cycle_summary_rows"]:
        a_name = str(crow["assistant_name"])
        a_obj = state.assistants.get(a_name)
        is_trainee = bool(getattr(a_obj, "is_trainee", False)) if a_obj is not None else False
        is_active = bool(getattr(a_obj, "active", True)) if a_obj is not None else True
        if (not is_active or is_trainee) and int(crow.get("actual_clinics", 0)) == 0:
            continue
        vals = [
            _format_assistant_display_name(state, a_name),
            f"第 {crow['cycle_index']} 週期",
            f"{crow['cycle_start']} ~ {crow['cycle_end']}",
            crow["weeks_in_scope"],
            crow["complete_weeks"],
            crow["scheduled_off_days"],
            crow["actual_clinics"],
            crow["annual_leave_days"],
            crow["annual_credit"],
            crow["holiday_credit"],
            crow["total_counted"],
            0 if is_trainee else crow["required_clinics"],
            0 if is_trainee else crow["delta"],
            crow["worked_hours"],
            crow["summary_text"],
        ]
        for col, v in enumerate(vals, 1):
            c = ws.cell(row=r_idx, column=col, value=v)
            c.font = BOLD_BODY_FONT if col in (1, 11, 13) else BODY_FONT
            c.border = CELL_BORDER
            c.alignment = Alignment(
                horizontal="left" if col == 15 else "center",
                vertical="center",
                wrap_text=True,
            )
            if crow["shortfall"] > 0:
                c.fill = ALERT_FILL
            elif not crow["all_data_complete"]:
                c.fill = WARN_FILL
            elif crow["delta"] == 0 and col in (11, 12, 13):
                c.fill = OK_FILL
            elif r_idx % 2 == 1:
                c.fill = ZEBRA_FILL
        ws.row_dimensions[r_idx].height = 20
        r_idx += 1

    _auto_fit_columns(ws, min_width=9, max_width=34)
    ws.freeze_panes = "B5"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _write_gaps_and_coordination_sheet(
    wb: Workbook,
    state: AppState,
    result: ScheduleResult,
    summaries: dict[str, list[dict[str, Any]]],
    scope_label: Optional[str] = None,
) -> None:
    """Populate Sheet 3 ('缺口與協調清單') with Section 1 = assistant weekly shortfalls, Section 2 = clinic gaps."""
    ws = wb.create_sheet(title="缺口與協調清單")
    ws.views.sheetView[0].showGridLines = True

    res_badge = format_result_status_badge(result)
    badge_str = f"【{res_badge['text']}】" if res_badge else ""
    lbl_str = scope_label or f"{state.year} 年 {state.month} 月"
    ws.merge_cells("A1:J1")
    ws["A1"] = f"缺口與協調清單（管理者專用） — {lbl_str} {badge_str}".strip()
    ws["A1"].font = TITLE_FONT
    ws.row_dimensions[1].height = 24

    ws.merge_cells("A2:J2")
    ws["A2"] = (
        f"狀態：{res_badge['text'] if res_badge else result.status_label} ｜ 正式檢核：{result.formal_status_message} ｜ "
        f"助理週缺額：{len(summaries['shortfall_rows'])} 筆 ｜ "
        f"診次缺口：{len(result.gaps)} 筆 ｜ 鎖定衝突：{len(result.conflicts)} 筆"
    )
    ws["A2"].font = SUBTITLE_FONT
    ws.row_dimensions[2].height = 18

    # Section 1: Assistant weekly shortfall rows (目標、實排、折抵、差額)
    shortfall_rows = summaries["shortfall_rows"]
    ws["A3"] = f"一、助理每週診次缺額（共 {len(shortfall_rows)} 筆）"
    ws["A3"].font = SECTION_FONT
    ws.row_dimensions[3].height = 20

    sf_headers = [
        "助理姓名",
        "週期",
        "週次",
        "目標",
        "實排",
        "特休折抵",
        "國假折抵",
        "折抵",
        "差額",
        "摘要說明",
    ]
    for idx, h in enumerate(sf_headers, 1):
        ws.cell(row=4, column=idx, value=h)
    _style_header_row(ws, 4, len(sf_headers))

    g_row = 5
    if shortfall_rows:
        for sr in shortfall_rows:
            credit_total = int(sr["annual_credit"]) + int(sr["holiday_credit"])
            vals = [
                sr["assistant_name"],
                f"第 {sr['cycle_index']} 週期",
                sr["week_label"],
                sr["required_clinics"],
                sr["actual_clinics"],
                sr["annual_credit"],
                sr["holiday_credit"],
                credit_total,
                sr["delta"],
                sr["summary_text"],
            ]
            for col, v in enumerate(vals, 1):
                c = ws.cell(row=g_row, column=col, value=v)
                c.font = BOLD_BODY_FONT if col in (1, 4, 5, 9) else BODY_FONT
                c.border = CELL_BORDER
                c.fill = ALERT_FILL
                c.alignment = Alignment(
                    horizontal="left" if col in (3, 10) else "center",
                    vertical="center",
                    wrap_text=True,
                )
            ws.row_dimensions[g_row].height = 21
            g_row += 1
    else:
        ws.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=len(sf_headers))
        c = ws.cell(row=g_row, column=1, value="目前無助理週診次缺額")
        c.font = BODY_FONT
        c.fill = OK_FILL
        c.border = CELL_BORDER
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[g_row].height = 21
        g_row += 1

    # Section 2: Clinic gaps (日期、時段、醫師、缺人／缺技能、當日休假人員、屬性)
    g_row += 1
    ws.cell(row=g_row, column=1, value=f"二、診次缺口明細與備選協調（共 {len(result.gaps)} 筆）").font = SECTION_FONT
    ws.row_dimensions[g_row].height = 20
    g_row += 1

    gap_headers = [
        "日期",
        "時段",
        "醫師",
        "時間",
        "缺人／缺技能",
        "當日休假人員",
        "屬性",
        "目前已排人員",
        "原因說明",
        "備選加班／協調人選（依建議排序）",
    ]
    for idx, h in enumerate(gap_headers, 1):
        ws.cell(row=g_row, column=idx, value=h)
    _style_header_row(ws, g_row, len(gap_headers))
    g_row += 1

    if result.gaps:
        for gap in result.gaps:
            cand_lines = [
                f"{c.tier_label}｜{c.assistant_name}{'（可獨立）' if c.is_independent else ''}：{c.reason}"
                for c in gap.candidates
            ]
            cand_text = "\n".join(cand_lines) if cand_lines else "（無符合條件之備選人選）"
            attr_label = "試算缺口" if getattr(gap, "is_tentative_gap", True) else "確定缺口"
            day_off_txt = getattr(gap, "day_off_info", "") or "—"

            # Ensure doctor label always displays Dr.I (never Dr.L)
            target_lbl = str(gap.target_label or "")
            clinic_obj = state.get_clinic(gap.task_id)
            if clinic_obj is not None:
                doc_rule = state.doctor_rules.get(clinic_obj.doctor_code)
                target_lbl = format_doctor_display(
                    clinic_obj.doctor_code,
                    doc_rule.name if doc_rule else "",
                )

            gap_disp = gap.summary or _format_concise_gap_text(gap)
            assigned_disp = ", ".join(_format_assistant_display_name(state, n) for n in gap.assigned) or "（無人）"
            vals = [
                gap.date,
                PERIOD_LABELS.get(gap.period, gap.period),
                target_lbl,
                gap.time_range,
                gap_disp,
                day_off_txt,
                attr_label,
                assigned_disp,
                gap.reason,
                cand_text,
            ]
            for col, v in enumerate(vals, 1):
                c = ws.cell(row=g_row, column=col, value=v)
                c.font = BOLD_BODY_FONT if col in (5, 7) else BODY_FONT
                c.border = CELL_BORDER
                if col == 5:
                    c.fill = WARN_FILL
                elif col == 7:
                    c.fill = WARN_FILL if attr_label == "試算缺口" else ALERT_FILL
                else:
                    c.fill = ZEBRA_FILL
                c.alignment = Alignment(
                    horizontal="center" if col in (1, 2, 4, 7) else "left",
                    vertical="top",
                    wrap_text=True,
                )
            ws.row_dimensions[g_row].height = max(24, max(1, len(cand_lines)) * 16 + 6)
            g_row += 1
    else:
        ws.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=len(gap_headers))
        c = ws.cell(
            row=g_row,
            column=1,
            value="所有門診與已啟用職務皆已滿足最低人力、可獨立跟診及指定人力需求，無缺口。",
        )
        c.font = BODY_FONT
        c.fill = OK_FILL
        c.border = CELL_BORDER
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[g_row].height = 22
        g_row += 1

    # Section 3 (optional): Lock / Rule Conflicts
    if result.conflicts:
        g_row += 1
        ws.cell(row=g_row, column=1, value=f"三、鎖定／規則衝突（共 {len(result.conflicts)} 筆）").font = SECTION_FONT
        ws.row_dimensions[g_row].height = 20
        g_row += 1
        conf_headers = ["日期", "時段", "門診／職務", "鎖定助理", "衝突原因"]
        for idx, h in enumerate(conf_headers, 1):
            ws.cell(row=g_row, column=idx, value=h)
        _style_header_row(ws, g_row, len(conf_headers))
        g_row += 1
        for cf in result.conflicts:
            vals = [
                cf.date,
                PERIOD_LABELS.get(cf.period, cf.period),
                cf.target_label,
                _format_assistant_display_name(state, cf.assistant_name),
                cf.reason,
            ]
            for col, v in enumerate(vals, 1):
                c = ws.cell(row=g_row, column=col, value=v)
                c.font = BODY_FONT
                c.border = CELL_BORDER
                c.fill = ALERT_FILL
                c.alignment = Alignment(horizontal="left" if col >= 3 else "center", vertical="center", wrap_text=True)
            ws.row_dimensions[g_row].height = 21
            g_row += 1

    col_widths = {
        "A": 13,
        "B": 10,
        "C": 18,
        "D": 13,
        "E": 22,
        "F": 24,
        "G": 12,
        "H": 18,
        "I": 30,
        "J": 46,
    }
    for col_l, width in col_widths.items():
        ws.column_dimensions[col_l].width = width
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _write_clinic_detail_sheet(
    wb: Workbook,
    state: AppState,
    result: ScheduleResult,
    target_week_keys: Optional[list[str]] = None,
) -> None:
    """Populate Sheet 4 ('逐診明細') using Dr.I labels and paper pastel fills (zero retired counter)."""
    ws = wb.create_sheet(title="逐診明細")
    ws.views.sheetView[0].showGridLines = True
    gap_by_id = {g.task_id: g for g in result.gaps}
    wk_set = set(target_week_keys) if target_week_keys else None

    det_headers = [
        "門診編號",
        "週期",
        "週次",
        "日期",
        "星期",
        "時段",
        "醫師",
        "開始時間",
        "結束時間",
        "工時(h)",
        "人力需求",
        "最低人數",
        "理想人數",
        "最低獨立",
        "已排人員",
        "鎖定人員",
        "是否達標",
        "備註",
    ]
    last_col = get_column_letter(len(det_headers))
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"] = f"逐診排班明細表 — {_format_cycle_scope_label(state, target_week_keys)}"
    ws["A1"].font = TITLE_FONT
    ws.row_dimensions[1].height = 24

    for idx, h in enumerate(det_headers, 1):
        ws.cell(row=3, column=idx, value=h)
    _style_header_row(ws, 3, len(det_headers))

    d_row = 4
    for c in state.clinics:
        wk = week_key_for_date(c.date)
        if wk_set is not None and wk not in wk_set:
            continue
        doc_rule = state.doctor_rules.get(c.doctor_code)
        doc_label = format_doctor_display(c.doctor_code, doc_rule.name if doc_rule else "")
        assigned = result.clinic_assignments.get(c.id, [])
        c_idx = cycle_index_for_date(c.date)
        req_text = format_clinic_staff_requirement(
            c.min_staff,
            c.effective_desired_staff,
            c.designated_min_count,
            c.doctor_code,
        )

        if c.cancelled:
            status_txt = "已停診"
        elif c.id in gap_by_id:
            status_txt = f"缺口：{gap_by_id[c.id].summary}"
        else:
            status_txt = "已達標"

        vals = [
            c.id,
            f"第 {c_idx} 週期",
            format_week_label(wk, include_cycle=False),
            c.date,
            f"週{weekday_zh_for_date(c.date)}",
            PERIOD_LABELS.get(c.period, c.period),
            doc_label,
            c.start_time,
            c.end_time,
            round(c.duration_min / 60.0, 2),
            req_text,
            c.min_staff,
            c.effective_desired_staff,
            c.min_independent,
            ", ".join(_format_assistant_display_name(state, n) for n in assigned),
            ", ".join(_format_assistant_display_name(state, n) for n in c.locked_assistants),
            status_txt,
            c.note,
        ]
        bg_hex, txt_hex = _doc_excel_palette(c.doctor_code, state)
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row=d_row, column=col, value=v)
            cell.font = BODY_FONT
            cell.border = CELL_BORDER
            cell.alignment = Alignment(
                horizontal="left" if col in (1, 3, 7, 11, 15, 16, 17, 18) else "center",
                vertical="center",
                wrap_text=True,
            )
            if c.cancelled:
                cell.fill = SUBHEADER_FILL
            elif col == 7:
                cell.fill = PatternFill(start_color=bg_hex, end_color=bg_hex, fill_type="solid")
                cell.font = Font(name=FONT_NAME, size=9.5, bold=True, color=txt_hex)
            elif c.id in gap_by_id:
                cell.fill = ALERT_FILL
            elif d_row % 2 == 1:
                cell.fill = ZEBRA_FILL
        ws.row_dimensions[d_row].height = 20
        d_row += 1

    _auto_fit_columns(ws, min_width=9, max_width=32)
    ws.freeze_panes = "A4"


def export_schedule_to_excel(
    state: AppState,
    result: Optional[ScheduleResult],
    filepath: Union[str, Path],
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
) -> str:
    """Export the clinic weekly roster (A4 portrait paper layout), quota summaries, and gaps to Excel."""
    if result is None:
        raise ValueError("尚未產生排班結果，請先執行自動排班後再匯出。")
    target_weeks = resolve_week_keys(state, week_keys=week_keys, result=result)
    if not allow_stale:
        freshness, reason = check_result_freshness(
            state, result, adjacent_states=adjacent_states, target_week_keys=target_weeks
        )
        if freshness != "fresh":
            raise ValueError(f"無法匯出（{reason}），請先重新排班後再匯出。")

    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    week_datas = [
        build_weekly_sheet_data(state, result, wk, adjacent_states=adjacent_states)
        for wk in target_weeks
    ]
    summaries = compute_schedule_summaries(
        state,
        result,
        adjacent_states=adjacent_states,
        target_week_keys=target_weeks,
    )

    scope_lbl = _format_cycle_scope_label(state, target_weeks)
    wb = Workbook()
    _write_weekly_paper_sheet(wb.active, state, week_datas)
    _write_weekly_and_cycle_summary_sheet(wb, state, result, summaries, scope_label=scope_lbl)
    selected_weeks = set(target_weeks)
    scoped_result = replace(
        result,
        gaps=[g for g in result.gaps if week_key_for_date(g.date) in selected_weeks],
        conflicts=[c for c in result.conflicts if week_key_for_date(c.date) in selected_weeks],
    )
    _write_gaps_and_coordination_sheet(wb, state, scoped_result, summaries, scope_label=scope_lbl)
    _write_clinic_detail_sheet(wb, state, result, target_week_keys=target_weeks)

    wb.save(out_path)
    return str(out_path.resolve())


# Convenience alias
export_to_excel = export_schedule_to_excel
