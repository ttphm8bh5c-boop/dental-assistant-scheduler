"""Historical Month Roster Aggregation, Annual Attendance & Leave Review, and Excel Export."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from dental_scheduler.models import (
    AppState,
    PERIOD_LABELS,
    check_result_freshness,
    list_saved_months,
    load_state,
    result_covers_full_month_formal,
    state_path_for_month,
    default_target_week_keys,
    cycle_index_for_date,
    weeks_in_cycle,
)


@dataclass
class MonthlyHistorySummary:
    year: int
    month: int
    finalized: bool
    finalized_at: str
    total_clinics: int
    complete_clinics: int
    gap_count: int
    has_result: bool
    status_label: str
    state_path: Path
    state: AppState
    freshness: str = "none"  # "fresh" | "stale" | "unverified" | "none"
    freshness_reason: str = ""
    counted_in_annual_stats: bool = False
    display_result: Optional[dict[str, Any]] = None


@dataclass
class AnnualAssistantSummary:
    name: str
    status_label: str
    is_archived: bool
    months_worked: int
    total_clinics: int
    avg_clinics_per_month: float
    total_hours: float
    evening_count: int
    high_load_count: int
    leave_days: int
    full_day_leaves: int
    partial_leaves: int
    leave_records_count: int
    delta_clinics_vs_avg: float = 0.0
    delta_hours_vs_avg: float = 0.0
    monthly_clinics: dict[int, int] = field(default_factory=dict)
    monthly_hours: dict[int, float] = field(default_factory=dict)
    monthly_leaves: dict[int, int] = field(default_factory=dict)
    monthly_rows: list[dict[str, Any]] = field(default_factory=list)
    leave_details: list[dict[str, str]] = field(default_factory=list)


def list_available_history_years(state_dir: Union[str, Path]) -> list[int]:
    """Return sorted distinct years present in saved state files."""
    years = sorted({y for y, _m in list_saved_months(state_dir)})
    return years or [2027]


def load_year_history(
    state_dir: Union[str, Path],
    year: int,
) -> tuple[list[MonthlyHistorySummary], list[AnnualAssistantSummary]]:
    """Aggregate monthly schedule snapshots and annual assistant attendance/leave stats for `year`."""
    root = Path(state_dir)
    months_for_year = [(y, m) for y, m in list_saved_months(root) if y == year]

    month_summaries: list[MonthlyHistorySummary] = []
    # Keep latest known profile status per assistant across the year
    latest_profile: dict[str, tuple[bool, bool]] = {}  # name -> (active, archived)
    asst_monthly_clinics: dict[str, dict[int, int]] = {}
    asst_monthly_hours: dict[str, dict[int, float]] = {}
    asst_monthly_leaves: dict[str, dict[int, int]] = {}
    asst_totals: dict[str, dict[str, Any]] = {}
    asst_leave_dates: dict[str, set[str]] = {}
    asst_leave_details: dict[str, list[dict[str, str]]] = {}
    seen_structured_leaves: set[tuple[str, str, str]] = set()

    def _ensure_asst(name: str) -> None:
        if name not in asst_totals:
            asst_totals[name] = {
                "total_clinics": 0,
                "total_hours": 0.0,
                "evening_count": 0,
                "high_load_count": 0,
                "full_day_leaves": 0,
                "partial_leaves": 0,
                "leave_records_count": 0,
            }
            asst_monthly_clinics[name] = {}
            asst_monthly_hours[name] = {}
            asst_monthly_leaves[name] = {}
            asst_leave_dates[name] = set()
            asst_leave_details[name] = []

    loaded_by_ym: dict[tuple[int, int], AppState] = {}
    counted_weeks: set[str] = set()

    for y, m in sorted(months_for_year):
        p = state_path_for_month(root, y, m)
        if not p.exists():
            continue
        try:
            loaded_by_ym[(y, m)] = load_state(str(p))
        except Exception:
            continue
    # Load boundary months (prev Dec / next Jan) for accurate cross-month freshness check
    for ay, am in ((year - 1, 12), (year + 1, 1)):
        ap = state_path_for_month(root, ay, am)
        if ap.exists():
            try:
                loaded_by_ym[(ay, am)] = load_state(str(ap))
            except Exception:
                pass

    for y, m in sorted(months_for_year):
        p = state_path_for_month(root, y, m)
        st = loaded_by_ym.get((y, m))
        if st is None:
            continue

        for name, a in st.assistants.items():
            latest_profile[name] = (a.active, a.archived)
            _ensure_asst(name)

        prev_ym = (y - 1, 12) if m == 1 else (y, m - 1)
        next_ym = (y + 1, 1) if m == 12 else (y, m + 1)
        adj_states = [
            loaded_by_ym[k] for k in (prev_ym, next_ym) if k in loaded_by_ym
        ]

        def history_freshness(result: Optional[dict[str, Any]]) -> tuple[str, str]:
            freshness, reason = check_result_freshness(st, result, adjacent_states=adj_states)
            if st.finalized and result and freshness != "fresh":
                prev_only = [loaded_by_ym[prev_ym]] if prev_ym in loaded_by_ym else []
                if check_result_freshness(st, result, adjacent_states=prev_only)[0] == "fresh":
                    return "fresh", "已定案正式班表（不受後續月份異動影響）"
            return freshness, reason

        res = st.last_result or {}
        freshness, fresh_reason = history_freshness(st.last_result)
        official_results: list[dict[str, Any]] = []
        candidates = dict(st.cycle_results)
        weeks = res.get("target_week_keys") or default_target_week_keys(st)
        if weeks and (weeks == weeks_in_cycle(cycle_index_for_date(weeks[0])) or not candidates):
            candidates[weeks[0]] = res
        for first_week, candidate in sorted(candidates.items()):
            candidate_weeks = candidate.get("target_week_keys") or default_target_week_keys(st)
            if set(candidate_weeks) & counted_weeks:
                continue
            canonical = weeks_in_cycle(cycle_index_for_date(first_week))
            required_weeks = canonical if candidate_weeks == canonical else default_target_week_keys(st)
            covers_ok, reason = result_covers_full_month_formal(st, candidate, required_weeks)
            if covers_ok and history_freshness(candidate)[0] == "fresh":
                official_results.append(candidate)
                counted_weeks.update(candidate_weeks)
            elif candidate == res and freshness == "fresh" and not covers_ok:
                fresh_reason = reason
        if official_results and (not res or freshness != "fresh"):
            res = official_results[-1]
            freshness, fresh_reason = history_freshness(res)
        has_result = bool(res)
        counted_stats = bool(official_results)
        display_results = official_results or ([res] if has_result else [])
        total_c = sum(int(r.get("total_clinics", 0)) for r in display_results) if display_results else len(st.active_clinics())
        comp_c = sum(int(r.get("complete_clinics", 0)) for r in display_results)
        gap_cnt = sum(len(r.get("gaps", [])) for r in display_results)
        status_lbl = str(res.get("status_label", "尚未排班"))

        month_summaries.append(
            MonthlyHistorySummary(
                year=y,
                month=m,
                finalized=st.finalized,
                finalized_at=st.finalized_at,
                total_clinics=total_c,
                complete_clinics=comp_c,
                gap_count=gap_cnt,
                has_result=has_result,
                status_label=status_lbl,
                state_path=p,
                state=st,
                freshness=freshness,
                freshness_reason=fresh_reason,
                counted_in_annual_stats=counted_stats,
                display_result=res if has_result else None,
            )
        )

        # Only count verified fresh results into official annual clinics/hours totals (never stale/unverified)
        for official_result in official_results:
            stats_dict = official_result.get("assistant_stats", {})
            for name, st_item in stats_dict.items():
                _ensure_asst(name)
                c_cnt = int(st_item.get("total_clinics", 0))
                hrs = float(st_item.get("total_hours", 0.0))
                eve = int(st_item.get("evening_count", 0))
                hl = int(st_item.get("high_load_count", 0))
                asst_monthly_clinics[name][m] = asst_monthly_clinics[name].get(m, 0) + c_cnt
                asst_monthly_hours[name][m] = round(asst_monthly_hours[name].get(m, 0.0) + hrs, 2)
                asst_totals[name]["total_clinics"] += c_cnt
                asst_totals[name]["total_hours"] = round(asst_totals[name]["total_hours"] + hrs, 2)
                asst_totals[name]["evening_count"] += eve
                asst_totals[name]["high_load_count"] += hl

        month_leave_dates_by_asst: dict[str, set[str]] = {}
        unavail_full_kinds: dict[tuple[str, str], set[str]] = {}
        for u in st.unavailabilities:
            _ensure_asst(u.assistant_name)
            asst_totals[u.assistant_name]["leave_records_count"] += 1
            if u.scope == "ALL_DAY":
                asst_totals[u.assistant_name]["full_day_leaves"] += 1
                scope_zh = "全天"
                note_txt = u.note or ""
                if "特休" in note_txt:
                    unavail_full_kinds.setdefault((u.assistant_name, u.date), set()).add("特休")
                elif "排休" in note_txt:
                    unavail_full_kinds.setdefault((u.assistant_name, u.date), set()).add("排休")
                else:
                    unavail_full_kinds.setdefault((u.assistant_name, u.date), set()).add("ALL_DAY")
            else:
                asst_totals[u.assistant_name]["partial_leaves"] += 1
                scope_zh = f"{PERIOD_LABELS.get(u.scope, u.scope)} ({u.start_time}-{u.end_time})"

            asst_leave_dates[u.assistant_name].add(u.date)
            month_leave_dates_by_asst.setdefault(u.assistant_name, set()).add(u.date)
            asst_leave_details[u.assistant_name].append(
                {
                    "month": f"{m}月",
                    "date": u.date,
                    "scope": scope_zh,
                    "note": u.note or "",
                }
            )

        ym_prefix = f"{y:04d}-{m:02d}-"
        y_prefix = f"{y:04d}-"
        for asst_name, a in st.assistants.items():
            _ensure_asst(asst_name)
            for kind_lbl, date_list in (
                ("排休", a.scheduled_off_dates),
                ("特休", a.annual_leave_dates),
            ):
                for d_str in date_list:
                    if not d_str.startswith(y_prefix):
                        continue
                    d_y, d_m = int(d_str[:4]), int(d_str[5:7])
                    if not d_str.startswith(ym_prefix) and (d_y, d_m) in loaded_by_ym:
                        continue
                    asst_leave_dates[asst_name].add(d_str)
                    month_leave_dates_by_asst.setdefault(asst_name, set()).add(d_str)
                    existing_kinds = unavail_full_kinds.get((asst_name, d_str), set())
                    if kind_lbl in existing_kinds or "ALL_DAY" in existing_kinds:
                        continue
                    rec_key = (asst_name, d_str, kind_lbl)
                    if rec_key in seen_structured_leaves:
                        continue
                    seen_structured_leaves.add(rec_key)
                    asst_totals[asst_name]["leave_records_count"] += 1
                    asst_totals[asst_name]["full_day_leaves"] += 1
                    asst_leave_details[asst_name].append(
                        {
                            "month": f"{d_m}月",
                            "date": d_str,
                            "scope": f"全天（{kind_lbl}）",
                            "note": "",
                        }
                    )

        for name, d_set in month_leave_dates_by_asst.items():
            asst_monthly_leaves[name][m] = len(d_set)

    annual_rows: list[AnnualAssistantSummary] = []
    for name in sorted(asst_totals.keys()):
        is_act, is_arch = latest_profile.get(name, (True, False))
        if is_arch:
            st_label = "已離職(隱藏)"
        elif not is_act:
            st_label = "停用"
        else:
            st_label = "在職"

        tot = asst_totals[name]
        mc_map = asst_monthly_clinics[name]
        mh_map = asst_monthly_hours[name]
        ml_map = asst_monthly_leaves[name]
        months_worked = sum(1 for v in mc_map.values() if v > 0)
        avg_c = round(tot["total_clinics"] / months_worked, 1) if months_worked > 0 else 0.0

        m_rows = []
        for ms in month_summaries:
            m_num = ms.month
            m_rows.append(
                {
                    "month": m_num,
                    "finalized": ms.finalized,
                    "clinics": mc_map.get(m_num, 0),
                    "hours": mh_map.get(m_num, 0.0),
                    "leave_days": ml_map.get(m_num, 0),
                }
            )

        details_sorted = sorted(asst_leave_details[name], key=lambda x: (x["date"], x["scope"]))
        annual_rows.append(
            AnnualAssistantSummary(
                name=name,
                status_label=st_label,
                is_archived=is_arch,
                months_worked=months_worked,
                total_clinics=tot["total_clinics"],
                avg_clinics_per_month=avg_c,
                total_hours=round(tot["total_hours"], 2),
                evening_count=tot["evening_count"],
                high_load_count=tot["high_load_count"],
                leave_days=len(asst_leave_dates[name]),
                full_day_leaves=tot["full_day_leaves"],
                partial_leaves=tot["partial_leaves"],
                leave_records_count=tot["leave_records_count"],
                monthly_clinics=mc_map,
                monthly_hours=mh_map,
                monthly_leaves=ml_map,
                monthly_rows=m_rows,
                leave_details=details_sorted,
            )
        )

    # Compute cumulative over/under deltas vs active annual average
    active_annual = [r for r in annual_rows if not r.is_archived and r.months_worked > 0]
    if active_annual:
        avg_c = sum(r.total_clinics for r in active_annual) / len(active_annual)
        avg_h = sum(r.total_hours for r in active_annual) / len(active_annual)
        for r in active_annual:
            r.delta_clinics_vs_avg = round(r.total_clinics - avg_c, 1)
            r.delta_hours_vs_avg = round(r.total_hours - avg_h, 1)

    # Sort active staff first, then by total clinics descending
    annual_rows.sort(key=lambda r: (1 if r.is_archived else 0, -r.total_clinics, r.name))
    return month_summaries, annual_rows


def export_annual_stats_to_excel(
    year: int,
    months: list[MonthlyHistorySummary],
    annual_rows: list[AnnualAssistantSummary],
    filepath: Union[str, Path],
) -> str:
    """Export annual assistant attendance & leave statistics to a 3-sheet Excel workbook."""
    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    hdr_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    zebra = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    hdr_font = Font(name="Microsoft JhengHei", size=11, bold=True, color="FFFFFF")
    title_font = Font(name="Microsoft JhengHei", size=14, bold=True, color="0F172A")
    body_font = Font(name="Microsoft JhengHei", size=10, color="0F172A")
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def _style_hdr(ws, row_i: int, cols: int) -> None:
        ws.row_dimensions[row_i].height = 24
        for c in range(1, cols + 1):
            cell = ws.cell(row=row_i, column=c)
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border

    # Sheet 1: 年度考核總表
    ws1 = wb.active
    ws1.title = "年度考核總表"
    headers1 = [
        "助理姓名",
        "人員狀態",
        "出勤月數",
        "年度總診數",
        "月均診數",
        "年度總工時(h)",
        "晚診次數",
        "高負荷診次數",
        "請假總天數",
        "全天假筆數",
        "部分時段假筆數",
        "累計多/少上(診)",
    ]
    last_col = get_column_letter(len(headers1))
    ws1.merge_cells(f"A1:{last_col}1")
    ws1["A1"] = f"牙科助理年度出勤與休假考核表 — {year} 年"
    ws1["A1"].font = title_font
    ws1.row_dimensions[1].height = 28

    for idx, h in enumerate(headers1, 1):
        ws1.cell(row=3, column=idx, value=h)
    _style_hdr(ws1, 3, len(headers1))

    for r_i, row in enumerate(annual_rows, start=4):
        vals = [
            row.name,
            row.status_label,
            row.months_worked,
            row.total_clinics,
            row.avg_clinics_per_month,
            row.total_hours,
            row.evening_count,
            row.high_load_count,
            row.leave_days,
            row.full_day_leaves,
            row.partial_leaves,
            row.delta_clinics_vs_avg,
        ]
        for c_i, val in enumerate(vals, 1):
            c = ws1.cell(row=r_i, column=c_i, value=val)
            c.font = body_font
            c.border = border
            c.alignment = Alignment(horizontal="center", vertical="center")
            if r_i % 2 == 1:
                c.fill = zebra
        ws1.row_dimensions[r_i].height = 20

    # Sheet 2: 逐月診數與請假
    ws2 = wb.create_sheet(title="逐月診數與請假")
    m_nums = [ms.month for ms in months] or list(range(1, 13))
    headers2 = ["助理姓名", "人員狀態"]
    for m in m_nums:
        headers2.extend([f"{m}月診數", f"{m}月請假(天)"])
    ws2.merge_cells(f"A1:{get_column_letter(len(headers2))}1")
    ws2["A1"] = f"{year} 年各月助理診數與請假對照"
    ws2["A1"].font = title_font
    ws2.row_dimensions[1].height = 26

    for idx, h in enumerate(headers2, 1):
        ws2.cell(row=3, column=idx, value=h)
    _style_hdr(ws2, 3, len(headers2))

    for r_i, row in enumerate(annual_rows, start=4):
        vals: list[Any] = [row.name, row.status_label]
        for m in m_nums:
            vals.append(row.monthly_clinics.get(m, 0))
            vals.append(row.monthly_leaves.get(m, 0))
        for c_i, val in enumerate(vals, 1):
            c = ws2.cell(row=r_i, column=c_i, value=val)
            c.font = body_font
            c.border = border
            c.alignment = Alignment(horizontal="center", vertical="center")
            if r_i % 2 == 1:
                c.fill = zebra
        ws2.row_dimensions[r_i].height = 20

    # Sheet 3: 全年請假明細
    ws3 = wb.create_sheet(title="全年請假明細")
    headers3 = ["助理姓名", "月份", "請假日期", "請假時段", "備註"]
    ws3.merge_cells("A1:E1")
    ws3["A1"] = f"{year} 年助理請假逐筆明細"
    ws3["A1"].font = title_font
    ws3.row_dimensions[1].height = 26
    for idx, h in enumerate(headers3, 1):
        ws3.cell(row=3, column=idx, value=h)
    _style_hdr(ws3, 3, len(headers3))

    r3 = 4
    for row in annual_rows:
        for ld in row.leave_details:
            for c_i, val in enumerate([row.name, ld["month"], ld["date"], ld["scope"], ld["note"]], 1):
                c = ws3.cell(row=r3, column=c_i, value=val)
                c.font = body_font
                c.border = border
                c.alignment = Alignment(horizontal="left" if c_i == 5 else "center", vertical="center")
            ws3.row_dimensions[r3].height = 20
            r3 += 1

    for ws in (ws1, ws2, ws3):
        for col_cells in ws.columns:
            col_letter = get_column_letter(col_cells[0].column)
            ws.column_dimensions[col_letter].width = 16

    wb.save(out_path)
    return str(out_path)
