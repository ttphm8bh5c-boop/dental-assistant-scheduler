"""Tab 6 (Qt 6): Historical Monthly Rosters, Finalization Lock & Annual Year-End Review."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6 import QtCore, QtWidgets

from dental_scheduler.history import (
    AnnualAssistantSummary,
    MonthlyHistorySummary,
    export_annual_stats_to_excel,
    list_available_history_years,
    load_year_history,
)
from dental_scheduler.models import AppState, PERIODS, PERIOD_LABELS
from dental_scheduler.solver import ScheduleResult
from .print_preview import PrintPreviewDialog
from .theme import COLORS, app_export_dir


class HistoryTab(QtWidgets.QWidget):
    """Tab 6: Locked historical schedules, annual attendance/leave KPIs, and year-end Excel export."""

    def __init__(
        self,
        get_state_dir: Callable[[], Path],
        get_current_ym: Callable[[], tuple[int, int]],
        on_finalize_and_next_month: Callable[[], None],
        on_set_month_finalized: Callable[[int, int, bool], None],
        on_switch_month: Callable[[int, int], None],
    ):
        super().__init__()
        self.get_state_dir = get_state_dir
        self.get_current_ym = get_current_ym
        self.on_finalize_and_next_month = on_finalize_and_next_month
        self.on_set_month_finalized = on_set_month_finalized
        self.on_switch_month = on_switch_month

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

        # Bottom detail split: Monthly breakdown + Leave records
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
        btn_open = QtWidgets.QPushButton("📂 切換檢視此月")
        btn_open.clicked.connect(self._switch_to_selected_month)
        btn_print = QtWidgets.QPushButton("🖨️ 預覽列印此月")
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
        self.month_roster_table = QtWidgets.QTableWidget(0, 4)
        self.month_roster_table.setHorizontalHeaderLabels(["日期", "早診", "午診", "晚診"])
        self.month_roster_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.month_roster_table.verticalHeader().setVisible(False)
        self.month_roster_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        rl.addWidget(self.month_roster_table)
        split.addWidget(right)
        split.setSizes([520, 620])
        lay.addWidget(split)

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
        res = st.last_result or {}
        clinic_assign = res.get("clinic_assignments", {})
        role_assign = res.get("role_assignments", {})

        by_dp: dict[tuple[str, str], list[str]] = {}
        dates_set: set[str] = set()
        for c in st.active_clinics():
            dates_set.add(c.date)
            assigned = clinic_assign.get(c.id, c.locked_assistants)
            asst_txt = "、".join(assigned) if assigned else "（未排）"
            by_dp.setdefault((c.date, c.period), []).append(f"{c.doctor_code}: {asst_txt}")

        for sid, names in role_assign.items():
            if sid.endswith("_duty") and names:
                parts = sid.split("_")
                if len(parts) >= 2:
                    by_dp.setdefault((parts[0], parts[1]), []).append(f"值日: {'、'.join(names)}")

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
                f"{ms.year} 年 {ms.month} 月 班表{ms.freshness_reason or '尚未排班完成'}，無法直接列印。\n請先「切換檢視此月」並重新執行自動排班。",
            )
            return
        res = ScheduleResult.from_dict(ms.state.last_result) if ms.state.last_result else None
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
