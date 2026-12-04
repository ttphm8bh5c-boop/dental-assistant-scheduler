from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Optional, Union

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from dental_scheduler.models import (
    ACTIVE_ROLE_TYPES,
    AppState,
    DOCTOR_ORDER,
    DOCTOR_PALETTE,
    PERIODS,
    PERIOD_LABELS,
    WEEK_LABELS,
    check_result_freshness,
    compute_state_fingerprint,
    month_week_indices,
    month_week_labels,
    week_index_for_date,
    weekday_zh_for_date,
)
from dental_scheduler.solver import ScheduleResult

HEADER_FILL = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
WARN_FILL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
ALERT_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
OK_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")

HEADER_FONT = Font(name="Microsoft JhengHei", size=11, bold=True, color="FFFFFF")
TITLE_FONT = Font(name="Microsoft JhengHei", size=14, bold=True, color="0F172A")
SUBTITLE_FONT = Font(name="Microsoft JhengHei", size=10, italic=True, color="475569")
SECTION_FONT = Font(name="Microsoft JhengHei", size=11, bold=True, color="1E293B")
BODY_FONT = Font(name="Microsoft JhengHei", size=10, color="0F172A")
BOLD_BODY_FONT = Font(name="Microsoft JhengHei", size=10, bold=True, color="0F172A")

THIN_SIDE = Side(style="thin", color="CBD5E1")
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)


def _style_header_row(ws, row_idx: int, num_cols: int) -> None:
    ws.row_dimensions[row_idx].height = 24
    for col in range(1, num_cols + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = CELL_BORDER


def _auto_fit_columns(ws, min_width: int = 10, max_width: int = 46) -> None:
    for col_cells in ws.columns:
        col_letter = get_column_letter(col_cells[0].column)
        best = min_width
        for cell in col_cells:
            if cell.row == 1 and ws.merged_cells.ranges:
                continue
            val = "" if cell.value is None else str(cell.value)
            lines = val.splitlines() or [""]
            longest = max(sum(2 if ord(ch) > 127 else 1 for ch in line) for line in lines)
            best = max(best, min(max_width, longest + 3))
        ws.column_dimensions[col_letter].width = best


def export_schedule_to_excel(
    state: AppState,
    result: Optional[ScheduleResult],
    filepath: Union[str, Path],
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
) -> str:
    """Export the solved dental assistant schedule to a styled 4-sheet Excel workbook."""
    if result is None:
        raise ValueError("尚未產生排班結果，請先執行自動排班後再匯出。")
    if not allow_stale:
        freshness, reason = check_result_freshness(
            state, result, adjacent_states=adjacent_states
        )
        if freshness != "fresh":
            raise ValueError(f"無法匯出（{reason}），請先重新排班後再匯出。")
    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()

    # -----------------------------------------------------------------------
    # Sheet 1: 週班表
    # -----------------------------------------------------------------------
    ws_week = wb.active
    ws_week.title = "週班表"
    ws_week.views.sheetView[0].showGridLines = True

    demo_tag = "【試排資料】" if state.is_demo_data else "【正式規則】"
    ws_week.merge_cells("A1:F1")
    ws_week["A1"] = f"牙科助理智慧排班系統 — {state.year} 年 {state.month} 月週班表 {demo_tag}"
    ws_week["A1"].font = TITLE_FONT
    ws_week.row_dimensions[1].height = 28

    ws_week.merge_cells("A2:F2")
    ws_week["A2"] = (
        f"求解狀態：{result.status_label} ｜ 完整門診：{result.complete_clinics}/{result.total_clinics} "
        f"｜ 缺口項目：{len(result.gaps)} ｜ 鎖定衝突：{len(result.conflicts)} ｜ 產出時間：{result.solved_at}"
    )
    ws_week["A2"].font = SUBTITLE_FONT
    ws_week.row_dimensions[2].height = 20

    # Doctor color legend row (matching real clinic calendar colors; includes added active doctors)
    ws_week.cell(row=3, column=1, value="醫師色標：").font = BOLD_BODY_FONT
    ws_week.cell(row=3, column=1).alignment = Alignment(horizontal="right", vertical="center")
    active_docs = state.active_doctor_codes() or list(DOCTOR_ORDER)
    for col_i, doc_code in enumerate(active_docs, start=2):
        rule = state.doctor_rules.get(doc_code)
        if doc_code in DOCTOR_PALETTE:
            pal = DOCTOR_PALETTE[doc_code]
        elif rule and rule.color:
            pal = {"solid": rule.color, "fg": "#FFFFFF"}
        else:
            pal = {"solid": "#1E3A5F", "fg": "#FFFFFF"}
        cell = ws_week.cell(
            row=3,
            column=col_i,
            value=f"{doc_code} {rule.name if rule else doc_code}",
        )
        cell.fill = PatternFill(
            start_color=pal["solid"].lstrip("#"),
            end_color=pal["solid"].lstrip("#"),
            fill_type="solid",
        )
        cell.font = Font(
            name="Microsoft JhengHei",
            size=10,
            bold=True,
            color=pal["fg"].lstrip("#"),
        )
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = CELL_BORDER
    ws_week.row_dimensions[3].height = 20

    headers_week = ["週別", "日期", "星期", "早診 (AM)", "午診 (PM)", "晚診 (EVE)"]
    for idx, h in enumerate(headers_week, 1):
        ws_week.cell(row=4, column=idx, value=h)
    _style_header_row(ws_week, 4, len(headers_week))

    clinics_by_dp: dict[tuple[str, str], list] = {}
    for c in state.active_clinics():
        clinics_by_dp.setdefault((c.date, c.period), []).append(c)

    gap_by_id = {g.task_id: g for g in result.gaps}

    row_idx = 5
    first_day = dt.date(state.year, state.month, 1)
    next_month = dt.date(state.year + (1 if state.month == 12 else 0), (state.month % 12) + 1, 1)
    total_days = (next_month - first_day).days

    week_labels = month_week_labels(state.year, state.month, exclude_sunday=False)
    for day_offset in range(total_days):
        d = first_day + dt.timedelta(days=day_offset)
        date_str = d.isoformat()
        w_idx = week_index_for_date(date_str)
        wd_zh = weekday_zh_for_date(date_str)

        ws_week.cell(row=row_idx, column=1, value=week_labels.get(w_idx, f"第{w_idx}週"))
        ws_week.cell(row=row_idx, column=2, value=date_str)
        ws_week.cell(row=row_idx, column=3, value=f"週{wd_zh}")

        max_lines = 1
        has_gap_row = False
        is_pending = date_str in state.pending_dates and not any(
            (date_str, p) in clinics_by_dp for p in PERIODS
        )

        for p_idx, period in enumerate(PERIODS, start=4):
            lines: list[str] = []
            day_clinics = clinics_by_dp.get((date_str, period), [])
            if is_pending and period == "AM":
                lines.append("【待確認（尚未排定門診）】")
            for c in day_clinics:
                doc_rule = state.doctor_rules.get(c.doctor_code)
                doc_name = doc_rule.name if doc_rule else c.doctor_code
                assigned = result.clinic_assignments.get(c.id, [])
                locked_set = set(c.locked_assistants)
                asst_disp = ", ".join(
                    f"{n}[鎖]" if n in locked_set else n for n in assigned
                ) or "（無人）"
                hl_tag = " [高負荷]" if c.is_high_load else ""
                line = f"{c.doctor_code} {doc_name} ({c.start_time}-{c.end_time}){hl_tag}: {asst_disp}"
                if c.id in gap_by_id:
                    line += f" ⚠{gap_by_id[c.id].summary}"
                    has_gap_row = True
                lines.append(line)

            # Enabled active role rows (e.g. 值日生) for this date & period
            if day_clinics:
                for role_type in ACTIVE_ROLE_TYPES:
                    rule = state.role_rules.get(f"{period}_{role_type}")
                    if rule and rule.status == "enabled":
                        slot_id = f"{date_str}_{period}_{role_type}"
                        r_assigned = result.role_assignments.get(slot_id, [])
                        r_disp = ", ".join(r_assigned) or "（無人）"
                        r_line = f"[{rule.label}] {r_disp}"
                        if slot_id in gap_by_id:
                            r_line += f" ⚠{gap_by_id[slot_id].summary}"
                            has_gap_row = True
                        lines.append(r_line)

            cell = ws_week.cell(row=row_idx, column=p_idx, value="\n".join(lines))
            cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            max_lines = max(max_lines, len(lines))

        for col in range(1, 7):
            cell = ws_week.cell(row=row_idx, column=col)
            cell.font = BODY_FONT
            cell.border = CELL_BORDER
            if col <= 3:
                cell.alignment = Alignment(horizontal="center", vertical="center")
            if is_pending:
                cell.fill = WARN_FILL
            elif has_gap_row and col >= 4:
                cell.fill = ALERT_FILL
            elif row_idx % 2 == 0:
                cell.fill = ZEBRA_FILL

        ws_week.row_dimensions[row_idx].height = max(22, max_lines * 18 + 6)
        row_idx += 1

    ws_week.column_dimensions["A"].width = 18
    ws_week.column_dimensions["B"].width = 13
    ws_week.column_dimensions["C"].width = 8
    ws_week.column_dimensions["D"].width = 40
    ws_week.column_dimensions["E"].width = 42
    ws_week.column_dimensions["F"].width = 40
    ws_week.freeze_panes = "A5"

    # -----------------------------------------------------------------------
    # Sheet 2: 助理工時統計
    # -----------------------------------------------------------------------
    week_indices = month_week_indices(state.year, state.month)
    ws_stats = wb.create_sheet(title="助理工時統計")
    headers_stats = [
        "助理姓名",
        "狀態",
        "可獨立跟診",
        "總診數",
        "總工時(h)",
        "晚診數",
        "高負荷診數",
        "單日最高工時(h)",
    ]
    for w_num in week_indices:
        headers_stats.extend([f"W{w_num}診數", f"W{w_num}工時(h)"])
    headers_stats.extend(
        [
            "週診數上限",
            "週工時上限(h)",
            "本月尚可多上(診)",
            "本月剩餘工時(h)",
            "週二早診可機動日期",
            "請假筆數",
            "本月差額(診)",
            "本月差額(h)",
            "下月排班建議",
        ]
    )

    last_col_letter = get_column_letter(len(headers_stats))
    ws_stats.merge_cells(f"A1:{last_col_letter}1")
    ws_stats["A1"] = f"助理出勤與工時統計表 — {state.year} 年 {state.month} 月"
    ws_stats["A1"].font = TITLE_FONT
    ws_stats.row_dimensions[1].height = 26

    ws_stats.merge_cells(f"A2:{last_col_letter}2")
    ws_stats["A2"] = (
        f"🎯 {result.optimization_mode_label} ｜ 月均 {result.avg_clinics_per_assistant:.1f} 診 / {result.avg_hours_per_assistant:.1f}h"
        f"（週均 {result.avg_weekly_clinics:.1f} 診 / {result.avg_weekly_hours:.1f}h） ｜ {result.surplus_assessment}"
    )
    ws_stats["A2"].font = SUBTITLE_FONT
    ws_stats.row_dimensions[2].height = 20

    for idx, h in enumerate(headers_stats, 1):
        ws_stats.cell(row=3, column=idx, value=h)
    _style_header_row(ws_stats, 3, len(headers_stats))

    ordered_assts = sorted(
        state.assistants.values(), key=lambda a: (0 if a.active else 1, a.name)
    )
    r_idx = 4
    for a in ordered_assts:
        st = result.assistant_stats.get(a.name)
        tue_txt = (
            ", ".join(f"{int(d[5:7])}/{int(d[8:10])}" for d in st.tuesday_am_free_dates)
            if (st and st.tuesday_am_free_dates)
            else "—"
        )
        vals = [
            a.name,
            "在職" if a.active else ("已離職(隱藏)" if a.archived else "停用（歷史）"),
            "是" if a.is_independent else "否（需搭配獨立）",
            st.total_clinics if st else 0,
            st.total_hours if st else 0.0,
            st.evening_count if st else 0,
            st.high_load_count if st else 0,
            st.max_daily_hours_worked if st else 0.0,
        ]
        for w_num in week_indices:
            w_key = str(w_num)
            vals.append(st.weekly_clinics.get(w_key, 0) if st else 0)
            vals.append(st.weekly_hours.get(w_key, 0.0) if st else 0.0)
        vals.extend(
            [
                a.weekly_target_clinics,
                a.weekly_max_hours,
                st.total_addable_clinics if st else 0,
                st.total_remaining_hours if st else 0.0,
                tue_txt,
                st.leave_count if st else 0,
                st.delta_clinics_vs_avg if st else 0.0,
                st.delta_hours_vs_avg if st else 0.0,
                st.next_month_note if st else "—",
            ]
        )
        for col, v in enumerate(vals, 1):
            c = ws_stats.cell(row=r_idx, column=col, value=v)
            c.font = BOLD_BODY_FONT if col == 1 else BODY_FONT
            c.border = CELL_BORDER
            c.alignment = Alignment(horizontal="center", vertical="center")
            if r_idx % 2 == 1:
                c.fill = ZEBRA_FILL
        ws_stats.row_dimensions[r_idx].height = 20
        r_idx += 1

    _auto_fit_columns(ws_stats, min_width=10, max_width=22)
    ws_stats.freeze_panes = "B4"

    # -----------------------------------------------------------------------
    # Sheet 3: 缺口與協調清單
    # -----------------------------------------------------------------------
    ws_gaps = wb.create_sheet(title="缺口與協調清單")
    ws_gaps.merge_cells("A1:H1")
    ws_gaps["A1"] = f"缺口與備選加班／協調清單（管理者專用） — {state.year} 年 {state.month} 月"
    ws_gaps["A1"].font = TITLE_FONT
    ws_gaps.row_dimensions[1].height = 26

    # Section A: Lock Conflicts
    ws_gaps["A3"] = f"一、鎖定／規則衝突（共 {len(result.conflicts)} 筆）"
    ws_gaps["A3"].font = SECTION_FONT
    conf_headers = ["日期", "時段", "門診／職務", "鎖定助理", "衝突原因"]
    for idx, h in enumerate(conf_headers, 1):
        ws_gaps.cell(row=4, column=idx, value=h)
    _style_header_row(ws_gaps, 4, len(conf_headers))

    g_row = 5
    if result.conflicts:
        for cf in result.conflicts:
            vals = [
                cf.date,
                PERIOD_LABELS.get(cf.period, cf.period),
                cf.target_label,
                cf.assistant_name,
                cf.reason,
            ]
            for col, v in enumerate(vals, 1):
                c = ws_gaps.cell(row=g_row, column=col, value=v)
                c.font = BODY_FONT
                c.border = CELL_BORDER
                c.fill = ALERT_FILL
                c.alignment = Alignment(horizontal="left" if col >= 3 else "center", vertical="center", wrap_text=True)
            ws_gaps.row_dimensions[g_row].height = 22
            g_row += 1
    else:
        ws_gaps.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=5)
        c = ws_gaps.cell(row=g_row, column=1, value="目前無鎖定或規則衝突")
        c.font = BODY_FONT
        c.fill = OK_FILL
        c.border = CELL_BORDER
        c.alignment = Alignment(horizontal="center", vertical="center")
        g_row += 1

    g_row += 1
    ws_gaps.cell(row=g_row, column=1, value=f"二、最佳解下仍存在之缺口與備選加班人選（共 {len(result.gaps)} 筆）").font = SECTION_FONT
    g_row += 1

    gap_headers = [
        "日期",
        "時段",
        "門診／職務",
        "時間",
        "目前已排人員",
        "缺口摘要",
        "原因說明",
        "備選加班／協調人選（依建議排序）",
    ]
    for idx, h in enumerate(gap_headers, 1):
        ws_gaps.cell(row=g_row, column=idx, value=h)
    _style_header_row(ws_gaps, g_row, len(gap_headers))
    g_row += 1

    if result.gaps:
        for gap in result.gaps:
            cand_lines = [
                f"{c.tier_label}｜{c.assistant_name}{'（可獨立）' if c.is_independent else ''}：{c.reason}"
                for c in gap.candidates
            ]
            cand_text = "\n".join(cand_lines) if cand_lines else "（無符合條件之備選人選）"
            vals = [
                gap.date,
                PERIOD_LABELS.get(gap.period, gap.period),
                gap.target_label,
                gap.time_range,
                ", ".join(gap.assigned) or "（無人）",
                gap.summary,
                gap.reason,
                cand_text,
            ]
            for col, v in enumerate(vals, 1):
                c = ws_gaps.cell(row=g_row, column=col, value=v)
                c.font = BOLD_BODY_FONT if col == 6 else BODY_FONT
                c.border = CELL_BORDER
                c.fill = WARN_FILL if col == 6 else ZEBRA_FILL
                c.alignment = Alignment(
                    horizontal="center" if col <= 4 else "left",
                    vertical="top",
                    wrap_text=True,
                )
            ws_gaps.row_dimensions[g_row].height = max(24, max(1, len(cand_lines)) * 18 + 6)
            g_row += 1
    else:
        ws_gaps.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=8)
        c = ws_gaps.cell(
            row=g_row,
            column=1,
            value="所有門診與已啟用職務皆已滿足最低人力、可獨立跟診及指定人力需求，無缺口。",
        )
        c.font = BODY_FONT
        c.fill = OK_FILL
        c.border = CELL_BORDER
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws_gaps.row_dimensions[g_row].height = 24

    ws_gaps.column_dimensions["A"].width = 13
    ws_gaps.column_dimensions["B"].width = 10
    ws_gaps.column_dimensions["C"].width = 18
    ws_gaps.column_dimensions["D"].width = 14
    ws_gaps.column_dimensions["E"].width = 20
    ws_gaps.column_dimensions["F"].width = 28
    ws_gaps.column_dimensions["G"].width = 34
    ws_gaps.column_dimensions["H"].width = 52

    # -----------------------------------------------------------------------
    # Sheet 4: 逐診明細
    # -----------------------------------------------------------------------
    ws_det = wb.create_sheet(title="逐診明細")
    ws_det.merge_cells("A1:Q1")
    ws_det["A1"] = f"逐診排班明細表 — {state.year} 年 {state.month} 月"
    ws_det["A1"].font = TITLE_FONT
    ws_det.row_dimensions[1].height = 26

    det_headers = [
        "門診編號",
        "週別",
        "日期",
        "星期",
        "時段",
        "醫師",
        "開始時間",
        "結束時間",
        "工時(h)",
        "最低人數",
        "理想人數",
        "最低獨立",
        "已排人員",
        "鎖定人員",
        "是否達標",
        "高負荷",
        "備註",
    ]
    for idx, h in enumerate(det_headers, 1):
        ws_det.cell(row=3, column=idx, value=h)
    _style_header_row(ws_det, 3, len(det_headers))

    d_row = 4
    for c in state.clinics:
        doc_rule = state.doctor_rules.get(c.doctor_code)
        doc_label = f"{c.doctor_code} {doc_rule.name}" if doc_rule else c.doctor_code
        assigned = result.clinic_assignments.get(c.id, [])
        if c.cancelled:
            status_txt = "已停診"
        elif c.id in gap_by_id:
            status_txt = f"缺口：{gap_by_id[c.id].summary}"
        else:
            status_txt = "已達標"

        vals = [
            c.id,
            f"W{week_index_for_date(c.date)}",
            c.date,
            f"週{weekday_zh_for_date(c.date)}",
            PERIOD_LABELS.get(c.period, c.period),
            doc_label,
            c.start_time,
            c.end_time,
            round(c.duration_min / 60.0, 2),
            c.min_staff,
            c.effective_desired_staff,
            c.min_independent,
            ", ".join(assigned),
            ", ".join(c.locked_assistants),
            status_txt,
            "是" if c.is_high_load else "",
            c.note,
        ]
        for col, v in enumerate(vals, 1):
            cell = ws_det.cell(row=d_row, column=col, value=v)
            cell.font = BODY_FONT
            cell.border = CELL_BORDER
            cell.alignment = Alignment(
                horizontal="left" if col in (1, 6, 13, 14, 15, 17) else "center",
                vertical="center",
                wrap_text=True,
            )
            if c.cancelled:
                cell.fill = SUBHEADER_FILL
            elif col == 6 and c.doctor_code in DOCTOR_PALETTE:
                pal = DOCTOR_PALETTE[c.doctor_code]
                cell.fill = PatternFill(
                    start_color=pal["solid"].lstrip("#"),
                    end_color=pal["solid"].lstrip("#"),
                    fill_type="solid",
                )
                cell.font = Font(
                    name="Microsoft JhengHei",
                    size=10,
                    bold=True,
                    color=pal["fg"].lstrip("#"),
                )
            elif c.id in gap_by_id:
                cell.fill = ALERT_FILL
            elif d_row % 2 == 1:
                cell.fill = ZEBRA_FILL
        ws_det.row_dimensions[d_row].height = 20
        d_row += 1

    _auto_fit_columns(ws_det, min_width=9, max_width=32)
    ws_det.freeze_panes = "A4"

    wb.save(out_path)
    return str(out_path.resolve())
