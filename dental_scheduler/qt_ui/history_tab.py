"""Tab 6 (Qt 6): Historical Monthly Rosters, Finalization Lock, Annual Year-End Review & Read-Only Legacy Counter Viewer."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6 import QtCore, QtWidgets

from dental_scheduler.history import (
    AnnualAssistantSummary,
    MonthlyHistorySummary,
    export_annual_stats_to_excel,
    list_available_history_years,
    load_year_history,
)
from dental_scheduler.models import AppState, PERIODS, PERIOD_LABELS, format_doctor_display
from dental_scheduler.solver import ScheduleResult
from .print_preview import PrintPreviewDialog
from .theme import COLORS, app_export_dir

_LEGACY_KIND_LABELS = {
    "role_assignment": "舊版櫃檯指派",
    "role_lock": "舊版櫃檯鎖定",
    "role_override": "舊版櫃檯覆寫",
    "role_rule": "舊版櫃檯規則",
    "result_gap": "舊版櫃檯缺口",
    "result_conflict": "舊版櫃檯衝突",
    "result_diff": "舊版櫃檯異動",
}


def _parse_slot_date_period(key_str: str) -> tuple[str, str]:
    s = str(key_str or "").strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})_(AM|PM|EVE)(?:_.*)?$", s)
    if m:
        p = m.group(2)
        return m.group(1), f"{PERIOD_LABELS.get(p, p)} ({p})"
    m2 = re.match(r"^(AM|PM|EVE)(?:_.*)?$", s)
    if m2:
        p = m2.group(1)
        return "—", f"{PERIOD_LABELS.get(p, p)} ({p})"
    return "—", "—"


def _format_legacy_counter_row(rec: dict[str, Any], default_source: str) -> tuple[str, str, str, str, str]:
    kind_raw = str(rec.get("kind", "legacy_counter"))
    kind_lbl = _LEGACY_KIND_LABELS.get(kind_raw, kind_raw)

    src_inner = str(rec.get("source", "")).strip()
    source_lbl = f"{default_source} ({src_inner})" if (src_inner and src_inner not in default_source) else (src_inner or default_source)

    key_hint = str(rec.get("slot_id") or rec.get("key") or "")
    data = rec.get("data") if isinstance(rec.get("data"), dict) else {}

    date_str = str(rec.get("date") or data.get("date") or "").strip()
    period_raw = str(rec.get("period") or data.get("period") or "").strip()
    if not date_str or not period_raw:
        p_date, p_period = _parse_slot_date_period(key_hint or str(data.get("task_id", "")))
        if not date_str:
            date_str = p_date
        if not period_raw:
            period_lbl = p_period
        else:
            period_lbl = f"{PERIOD_LABELS.get(period_raw, period_raw)} ({period_raw})" if period_raw in PERIOD_LABELS else period_raw
    else:
        period_lbl = f"{PERIOD_LABELS.get(period_raw, period_raw)} ({period_raw})" if period_raw in PERIOD_LABELS else period_raw

    detail_parts: list[str] = []
    assts = rec.get("assistants") or data.get("locked_assistants") or data.get("assigned")
    if isinstance(assts, list) and assts:
        detail_parts.append("助理：" + "、".join(str(x) for x in assts))
    if isinstance(rec.get("assistant_name"), str) and rec.get("assistant_name"):
        detail_parts.append(f"助理：{rec['assistant_name']}")
    if isinstance(data.get("assistant_name"), str) and data.get("assistant_name"):
        detail_parts.append(f"助理：{data['assistant_name']}")
    if data:
        if "status" in data:
            detail_parts.append(f"狀態:{data['status']}")
        if "required_count" in data:
            detail_parts.append(f"人數:{data['required_count']}")
        if "start_time" in data and "end_time" in data:
            detail_parts.append(f"{data['start_time']}–{data['end_time']}")
        if "summary" in data and data["summary"]:
            detail_parts.append(str(data["summary"]))
        if "reason" in data and data["reason"]:
            detail_parts.append(str(data["reason"]))
    if not detail_parts:
        compact = {k: v for k, v in rec.items() if k not in ("kind", "source", "slot_id", "key")}
        detail_parts.append(json.dumps(compact, ensure_ascii=False) if compact else (key_hint or "—"))

    return (source_lbl, kind_lbl, date_str or "—", period_lbl or "—", " ｜ ".join(detail_parts))


class HistoryTab(QtWidgets.QWidget):
    """Tab 6: Locked historical schedules, annual attendance/leave KPIs, year-end Excel export & legacy counter viewer."""

    def __init__(
        self,
        get_state_dir: Callable[[], Path],
        get_current_ym: Callable[[], tuple[int, int]],
        on_finalize_and_next_month: Callable[[], None],
        on_set_month_finalized: Callable[[int, int, bool], None],
        on_switch_month: Callable[[int, int], None],
        get_state: Optional[Callable[[], AppState]] = None,
    ):
        super().__init__()
        self.get_state_dir = get_state_dir
        self.get_current_ym = get_current_ym
        self.on_finalize_and_next_month = on_finalize_and_next_month
        self.on_set_month_finalized = on_set_month_finalized
        self.on_switch_month = on_switch_month
        self.get_state = get_state

        self._months: list[MonthlyHistorySummary] = []
        self._annual_rows: list[AnnualAssistantSummary] = []
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Top Action Bar
        top_card = QtWidgets.QFrame()
        top_card.setObjectName("Card")
        t_lay = QtWidgets.QHBoxLayout(top_card)
        t_lay.setContentsMargins(10, 6, 10, 6)
        t_lay.setSpacing(8)

        t_lay.addWidget(QtWidgets.QLabel("📚 查詢年度："))
        self.year_cb = QtWidgets.QComboBox()
        self.year_cb.setMinimumWidth(96)
        self.year_cb.currentIndexChanged.connect(self._on_year_changed)
        t_lay.addWidget(self.year_cb)

        refresh_btn = QtWidgets.QPushButton("🔄 重新整理")
        refresh_btn.clicked.connect(self.refresh)
        t_lay.addWidget(refresh_btn)

        t_lay.addStretch()

        self.btn_advance = QtWidgets.QPushButton("🔒 結算目前月份定案並進入下個月")
        self.btn_advance.setObjectName("SuccessBtn")
        self.btn_advance.clicked.connect(self.on_finalize_and_next_month)
        t_lay.addWidget(self.btn_advance)

        export_btn = QtWidgets.QPushButton("📊 匯出年度考核 Excel")
        export_btn.setObjectName("PrimaryBtn")
        export_btn.clicked.connect(self._export_annual_excel)
        t_lay.addWidget(export_btn)
        lay.addWidget(top_card)

        self.sub_tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.sub_tabs, 1)

        # Sub-tab 1: Annual Assistant Review
        self.annual_tab = QtWidgets.QWidget()
        self._build_annual_tab()
        self.sub_tabs.addTab(self.annual_tab, "🏆 年度出勤與請假統計（年終考核）")

        # Sub-tab 2: Historical Month Snapshots
        self.months_tab = QtWidgets.QWidget()
        self._build_months_tab()
        self.sub_tabs.addTab(self.months_tab, "🗂️ 歷史月份班表查閱與定案鎖定")

        # Sub-tab 3: Read-Only Legacy Counter Records Viewer
        self.legacy_counter_tab = QtWidgets.QWidget()
        self._build_legacy_counter_tab()
        self.sub_tabs.addTab(self.legacy_counter_tab, "🗃️ 舊版櫃檯紀錄（唯讀查閱）")

    def _build_annual_tab(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.annual_tab)
        lay.setSpacing(6)

        kpi_row = QtWidgets.QHBoxLayout()
        kpi_row.setSpacing(8)
        self.kpi_labels: dict[str, QtWidgets.QLabel] = {}
        for key, title, col in [
            ("months", "已記錄 / 已定案月份", COLORS["primary"]),
            ("clinics", "年度開診總人次", COLORS["success"]),
            ("staff", "統計助理人數（含離職）", COLORS["text"]),
            ("leaves", "全年請假總天次", COLORS["danger"]),
        ]:
            box = QtWidgets.QFrame()
            box.setObjectName("Card")
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(10, 6, 10, 6)
            tl = QtWidgets.QLabel(title)
            tl.setObjectName("MutedText")
            vl = QtWidgets.QLabel("—")
            vl.setStyleSheet(f"font-size:12.5pt; font-weight:700; color:{col};")
            bl.addWidget(tl)
            bl.addWidget(vl)
            kpi_row.addWidget(box, 1)
            self.kpi_labels[key] = vl
        lay.addLayout(kpi_row)

        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)

        self.annual_table = QtWidgets.QTableWidget(0, 11)
        self.annual_table.setHorizontalHeaderLabels([
            "助理姓名",
            "人員狀態",
            "出勤月數",
            "年度總診數",
            "月均診數",
            "年度總工時(h)",
            "晚診數",
            "高負荷診",
            "請假天數(全/部)",
            "累計多／少上",
            "各月診數概覽",
        ])
        self.annual_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.annual_table.verticalHeader().setVisible(False)
        self.annual_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.annual_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.annual_table.itemSelectionChanged.connect(self._on_annual_row_selected)
        split.addWidget(self.annual_table)

        bot_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)

        m_grp = QtWidgets.QGroupBox("📅 逐月出勤與請假明細（點選上方助理查看）")
        ml = QtWidgets.QVBoxLayout(m_grp)
        self.month_detail_table = QtWidgets.QTableWidget(0, 5)
        self.month_detail_table.setHorizontalHeaderLabels(["月份", "定案狀態", "門診數", "工時(h)", "請假天數"])
        self.month_detail_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.month_detail_table.verticalHeader().setVisible(False)
        self.month_detail_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        ml.addWidget(self.month_detail_table)
        bot_split.addWidget(m_grp)

        l_grp = QtWidgets.QGroupBox("📝 全年逐筆請假紀錄")
        ll = QtWidgets.QVBoxLayout(l_grp)
        self.leave_detail_table = QtWidgets.QTableWidget(0, 4)
        self.leave_detail_table.setHorizontalHeaderLabels(["月份", "請假日期", "時段", "備註"])
        self.leave_detail_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.leave_detail_table.verticalHeader().setVisible(False)
        self.leave_detail_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        ll.addWidget(self.leave_detail_table)
        bot_split.addWidget(l_grp)

        split.addWidget(bot_split)
        split.setSizes([340, 220])
        lay.addWidget(split, 1)

    def _build_months_tab(self) -> None:
        lay = QtWidgets.QHBoxLayout(self.months_tab)
        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)

        left = QtWidgets.QGroupBox("已儲存月份清單")
        ll = QtWidgets.QVBoxLayout(left)
        bar = QtWidgets.QHBoxLayout()
        btn_lock = QtWidgets.QPushButton("🔒 定案鎖死")
        btn_lock.setObjectName("SuccessBtn")
        btn_lock.clicked.connect(lambda: self._toggle_selected_month_finalized(True))
        btn_unlock = QtWidgets.QPushButton("🔓 解鎖修改")
        btn_unlock.clicked.connect(lambda: self._toggle_selected_month_finalized(False))
        btn_open = QtWidgets.QPushButton("📂 切換此月")
        btn_open.clicked.connect(self._switch_to_selected_month)
        btn_print = QtWidgets.QPushButton("🖨️ 預覽列印")
        btn_print.setObjectName("PrimaryBtn")
        btn_print.clicked.connect(self._print_selected_month)
        for b in (btn_lock, btn_unlock, btn_open, btn_print):
            bar.addWidget(b)
        ll.addLayout(bar)

        self.months_table = QtWidgets.QTableWidget(0, 5)
        self.months_table.setHorizontalHeaderLabels(["月份", "定案狀態", "完整開診", "缺口", "定案時間"])
        self.months_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.months_table.verticalHeader().setVisible(False)
        self.months_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.months_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.months_table.itemSelectionChanged.connect(self._on_month_row_selected)
        ll.addWidget(self.months_table)
        split.addWidget(left)

        right = QtWidgets.QGroupBox("唯讀班表快照（當月最後定案內容）")
        rl = QtWidgets.QVBoxLayout(right)
        self.roster_doc_legend_lbl = QtWidgets.QLabel("")
        self.roster_doc_legend_lbl.setWordWrap(True)
        self.roster_doc_legend_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.roster_doc_legend_lbl.setStyleSheet(
            f"background:{COLORS['surface_alt']}; color:{COLORS['text_muted']}; padding:3px 6px; "
            f"border:1px solid {COLORS['border']}; border-radius:3px; font-size:8.3pt;"
        )
        rl.addWidget(self.roster_doc_legend_lbl)
        self.month_roster_table = QtWidgets.QTableWidget(0, 4)
        self.month_roster_table.setHorizontalHeaderLabels(["日期", "早診", "午診", "晚診"])
        self.month_roster_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.month_roster_table.verticalHeader().setVisible(False)
        self.month_roster_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        rl.addWidget(self.month_roster_table)
        split.addWidget(right)
        split.setSizes([520, 620])
        lay.addWidget(split)

    def _build_legacy_counter_tab(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.legacy_counter_tab)
        lay.setSpacing(6)

        self.legacy_counter_banner = QtWidgets.QLabel(
            "🗃️ 舊版櫃檯紀錄（唯讀查閱）：櫃檯角色已退役，不再參與現行自動排班、每週計診、工時統計與新版 Excel／PDF 匯出；"
            "此處僅唯讀保存從舊版班表升級或匯入之原始櫃檯紀錄供歷史查閱。"
        )
        self.legacy_counter_banner.setWordWrap(True)
        self.legacy_counter_banner.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.legacy_counter_banner.setStyleSheet(
            f"background:{COLORS['surface_alt']}; color:{COLORS['text_muted']}; padding:8px 10px; "
            f"border:1px solid {COLORS['border']}; border-radius:4px; font-weight:600;"
        )
        lay.addWidget(self.legacy_counter_banner)

        self.legacy_counter_count_lbl = QtWidgets.QLabel("共 0 筆舊版櫃檯紀錄")
        self.legacy_counter_count_lbl.setObjectName("SectionTitle")
        lay.addWidget(self.legacy_counter_count_lbl)

        self.legacy_counter_table = QtWidgets.QTableWidget(0, 5)
        self.legacy_counter_table.setHorizontalHeaderLabels(["來源", "紀錄類型", "日期", "時段", "助理／詳細內容"])
        hdr = self.legacy_counter_table.horizontalHeader()
        hdr.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.legacy_counter_table.verticalHeader().setVisible(False)
        self.legacy_counter_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.legacy_counter_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.legacy_counter_table, 1)

    def refresh(self) -> None:
        state_dir = self.get_state_dir()
        cur_year, _ = self.get_current_ym()
        years = list_available_history_years(state_dir)
        if cur_year not in years:
            years = sorted(set(years) | {cur_year})

        prev_sel_year = self.year_cb.currentData()
        target_year = prev_sel_year if prev_sel_year in years else cur_year

        self.year_cb.blockSignals(True)
        self.year_cb.clear()
        sel_idx = 0
        for idx, y in enumerate(years):
            self.year_cb.addItem(f"{y} 年", y)
            if y == target_year:
                sel_idx = idx
        self.year_cb.setCurrentIndex(sel_idx)
        self.year_cb.blockSignals(False)

        self._load_selected_year()

    def _on_year_changed(self, _idx: int) -> None:
        self._load_selected_year()

    def _load_selected_year(self) -> None:
        year = self.year_cb.currentData()
        if year is None:
            return
        self._months, self._annual_rows = load_year_history(self.get_state_dir(), int(year))

        finalized_cnt = sum(1 for m in self._months if m.finalized and m.freshness == "fresh")
        unverified_cnt = sum(1 for m in self._months if m.has_result and m.freshness != "fresh")
        verified_clinics = sum(m.total_clinics for m in self._months if m.counted_in_annual_stats)
        total_leaves = sum(r.leave_days for r in self._annual_rows)
        self.kpi_labels["months"].setText(
            f"{len(self._months)} 個月（{finalized_cnt} 已定案驗證"
            + (f"／{unverified_cnt} 過期未計" if unverified_cnt else "")
            + "）"
        )
        self.kpi_labels["clinics"].setText(f"{verified_clinics} 診（已驗證）")
        self.kpi_labels["staff"].setText(f"{len(self._annual_rows)} 人")
        self.kpi_labels["leaves"].setText(f"{total_leaves} 天次")

        self.annual_table.setRowCount(len(self._annual_rows))
        for r, row in enumerate(self._annual_rows):
            m_summary = " ".join(f"{m}月:{cnt}" for m, cnt in sorted(row.monthly_clinics.items()) if cnt > 0) or "—"
            delta_txt = (
                f"+{row.delta_clinics_vs_avg:g}診"
                if row.delta_clinics_vs_avg >= 0.5
                else (f"{row.delta_clinics_vs_avg:g}診" if row.delta_clinics_vs_avg <= -0.5 else "均衡")
            )
            vals = [
                row.name,
                row.status_label,
                str(row.months_worked),
                str(row.total_clinics),
                f"{row.avg_clinics_per_month:.1f}",
                f"{row.total_hours:.1f}h",
                str(row.evening_count),
                str(row.high_load_count),
                f"{row.leave_days} 天 ({row.full_day_leaves}全/{row.partial_leaves}部)",
                delta_txt,
                m_summary,
            ]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c < 10:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if row.is_archived:
                    it.setForeground(QtCore.Qt.GlobalColor.darkGray)
                self.annual_table.setItem(r, c, it)

        if self._annual_rows:
            self.annual_table.selectRow(0)
            self._render_annual_details(self._annual_rows[0])
        else:
            self.month_detail_table.setRowCount(0)
            self.leave_detail_table.setRowCount(0)

        self.months_table.setRowCount(len(self._months))
        for r, ms in enumerate(self._months):
            if ms.finalized and ms.freshness == "fresh":
                status_str = "🔒 已定案（已驗證）"
            elif ms.finalized:
                status_str = "⚠️ 已定案（過期/缺指紋）"
            elif ms.has_result and ms.freshness == "fresh":
                status_str = "✏️ 編輯中（最新試算）"
            elif ms.has_result:
                status_str = "⚠️ 試算過期/缺指紋"
            else:
                status_str = "📝 編輯中（未排班）"
            vals = [
                f"{ms.year} 年 {ms.month} 月",
                status_str,
                f"{ms.complete_clinics} / {ms.total_clinics}" if ms.has_result else f"0 / {ms.total_clinics}",
                str(ms.gap_count) if ms.has_result else "—",
                ms.finalized_at or "—",
            ]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if ms.freshness_reason:
                    it.setToolTip(ms.freshness_reason)
                self.months_table.setItem(r, c, it)

        if self._months:
            self.months_table.selectRow(len(self._months) - 1)
            self._render_month_roster(self._months[-1])
        else:
            self.month_roster_table.setRowCount(0)

        self._render_legacy_counter_records()

    def _render_legacy_counter_records(self) -> None:
        rows: list[tuple[str, str, str, str, str]] = []
        seen_sigs: set[str] = set()

        def _collect(records: list[dict[str, Any]], source_label: str) -> None:
            for rec in (records or []):
                if not isinstance(rec, dict):
                    continue
                sig = source_label + "::" + json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                rows.append(_format_legacy_counter_row(rec, source_label))

        if self.get_state is not None:
            cur_st = self.get_state()
            if cur_st is not None and getattr(cur_st, "legacy_counter_records", None):
                _collect(cur_st.legacy_counter_records, f"{cur_st.year}年{cur_st.month}月（目前工作月）")

        for ms in self._months:
            st = ms.state
            if st is not None and getattr(st, "legacy_counter_records", None):
                _collect(st.legacy_counter_records, f"{ms.year}年{ms.month}月")

        self.legacy_counter_count_lbl.setText(
            f"舊版櫃檯紀錄（唯讀查閱）：共 {len(rows)} 筆"
            if rows
            else "舊版櫃檯紀錄（唯讀查閱）：目前無舊版櫃檯紀錄"
        )
        self.legacy_counter_table.setRowCount(len(rows))
        for r_i, row_vals in enumerate(rows):
            for c_i, val in enumerate(row_vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c_i in (0, 1, 2, 3):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self.legacy_counter_table.setItem(r_i, c_i, it)
        self.legacy_counter_table.resizeColumnsToContents()

    def _on_annual_row_selected(self) -> None:
        row = self.annual_table.currentRow()
        if 0 <= row < len(self._annual_rows):
            self._render_annual_details(self._annual_rows[row])

    def _render_annual_details(self, summary: AnnualAssistantSummary) -> None:
        self.month_detail_table.setRowCount(len(summary.monthly_rows))
        for r, mr in enumerate(summary.monthly_rows):
            vals = [
                f"{mr['month']} 月",
                "🔒 已定案" if mr["finalized"] else "編輯中",
                str(mr["clinics"]),
                f"{mr['hours']:.1f}h",
                f"{mr['leave_days']} 天",
            ]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self.month_detail_table.setItem(r, c, it)

        self.leave_detail_table.setRowCount(len(summary.leave_details))
        for r, ld in enumerate(summary.leave_details):
            vals = [ld["month"], ld["date"], ld["scope"], ld["note"] or "—"]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c < 3:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self.leave_detail_table.setItem(r, c, it)

    def _on_month_row_selected(self) -> None:
        row = self.months_table.currentRow()
        if 0 <= row < len(self._months):
            self._render_month_roster(self._months[row])

    def _render_month_roster(self, ms: MonthlyHistorySummary) -> None:
        st = ms.state
        # Include every saved cycle in this historical file, with the latest solve
        # taking precedence for any week it covers.
        clinic_assign = {}
        role_assign = {}
        for res in [*st.cycle_results.values(), st.last_result or {}]:
            clinic_assign.update(res.get("clinic_assignments") or {})
            role_assign.update(res.get("role_assignments") or {})

        def _fmt_asst(name: str) -> str:
            a = st.assistants.get(name)
            if a is not None and getattr(a, "is_trainee", False):
                return f"{name}(見習)"
            return name

        # Visible full-name doctor legend (ensures Dr.I 林依靜 is always visible)
        doc_legend_parts = [
            format_doctor_display(code, rule.name)
            for code, rule in st.doctor_rules.items()
            if not rule.archived
        ]
        if hasattr(self, "roster_doc_legend_lbl"):
            self.roster_doc_legend_lbl.setText(
                "醫師對照：" + " ｜ ".join(doc_legend_parts) if doc_legend_parts else ""
            )

        by_dp: dict[tuple[str, str], list[str]] = {}
        dates_set: set[str] = set()
        for c in st.active_clinics():
            dates_set.add(c.date)
            assigned = clinic_assign.get(c.id, c.locked_assistants)
            asst_txt = "、".join(_fmt_asst(n) for n in assigned) if assigned else "（未排）"
            doc_rule = st.doctor_rules.get(c.doctor_code)
            doc_disp = format_doctor_display(c.doctor_code, doc_rule.name if doc_rule else "")
            by_dp.setdefault((c.date, c.period), []).append(f"{doc_disp}: {asst_txt}")

        duty_by_dp: dict[tuple[str, str], list[str]] = {}

        def _add_duty_names(d_iso: str, period: str, names: list[str]) -> None:
            if not d_iso or period not in PERIODS or not names:
                return
            dates_set.add(d_iso)
            bucket = duty_by_dp.setdefault((d_iso, period), [])
            for nm in names:
                ns = str(nm).strip()
                if ns and ns not in bucket:
                    bucket.append(ns)

        for sid, names in role_assign.items():
            if str(sid).endswith("_duty") and names:
                parts = str(sid).split("_")
                if len(parts) >= 2:
                    _add_duty_names(parts[0], parts[1], list(names))

        for sid, names in (getattr(st, "role_locks", {}) or {}).items():
            if str(sid).endswith("_duty") and names:
                parts = str(sid).split("_")
                if len(parts) >= 2:
                    _add_duty_names(parts[0], parts[1], list(names))

        for sid, slot in (getattr(st, "imported_duty_slots", {}) or {}).items():
            if not isinstance(slot, dict):
                continue
            d_iso = str(slot.get("date") or "").strip()
            period = str(slot.get("period") or "").strip()
            if (not d_iso or not period) and str(sid).endswith("_duty"):
                parts = str(sid).split("_")
                if len(parts) >= 2:
                    d_iso = d_iso or parts[0]
                    period = period or parts[1]
            _add_duty_names(d_iso, period, list(slot.get("assistants") or []))

        for (d_iso, period), names in duty_by_dp.items():
            duty_fmt = "、".join(_fmt_asst(n) for n in names)
            by_dp.setdefault((d_iso, period), []).append(f"值日: {duty_fmt}")

        dates = sorted(dates_set)
        self.month_roster_table.setRowCount(len(dates))
        for r, d_str in enumerate(dates):
            d_it = QtWidgets.QTableWidgetItem(d_str)
            d_it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.month_roster_table.setItem(r, 0, d_it)
            for col_i, p in enumerate(PERIODS, start=1):
                txt = "\n".join(by_dp.get((d_str, p), [])) or "—"
                self.month_roster_table.setItem(r, col_i, QtWidgets.QTableWidgetItem(txt))
        self.month_roster_table.resizeRowsToContents()

    def _selected_month_summary(self) -> Optional[MonthlyHistorySummary]:
        row = self.months_table.currentRow()
        if 0 <= row < len(self._months):
            return self._months[row]
        return None

    def _toggle_selected_month_finalized(self, finalized: bool) -> None:
        ms = self._selected_month_summary()
        if ms is None:
            return
        self.on_set_month_finalized(ms.year, ms.month, finalized)
        self.refresh()

    def _switch_to_selected_month(self) -> None:
        ms = self._selected_month_summary()
        if ms is not None:
            self.on_switch_month(ms.year, ms.month)

    def _print_selected_month(self) -> None:
        ms = self._selected_month_summary()
        if ms is None:
            return
        if ms.freshness != "fresh":
            QtWidgets.QMessageBox.warning(
                self,
                "無法直接列印",
                f"{ms.year} 年 {ms.month} 月 班表{ms.freshness_reason or '尚未排班完成'}，無法直接列印。\n請先「切換此月」並重新執行自動排班。",
            )
            return
        res = ScheduleResult.from_dict(ms.display_result) if ms.display_result else None
        win = self.window()
        adj = (
            win._adjacent_month_states(ms.year, ms.month)
            if hasattr(win, "_adjacent_month_states")
            else None
        )
        PrintPreviewDialog(self, ms.state, res, adjacent_states=adj).exec()

    def _export_annual_excel(self) -> None:
        year = self.year_cb.currentData() or self.get_current_ym()[0]
        default_name = str(app_export_dir() / f"{year}年_牙科助理年度出勤考核表.xlsx")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "匯出年度考核 Excel", default_name, "Excel 活頁簿 (*.xlsx)")
        if not path:
            return
        out = export_annual_stats_to_excel(int(year), self._months, self._annual_rows, path)
        QtWidgets.QMessageBox.information(self, "匯出成功", f"已匯出年度考核報表：\n{out}")
