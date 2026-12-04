"""Tab 4 (Qt 6): Boss Gap & Overtime Coordinator (Conflicts, Best-Case Gaps & Surplus/Standby Headroom)."""

from __future__ import annotations

import datetime as dt
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    PERIODS,
    PERIOD_LABELS,
    add_clinic_session,
    hhmm_to_min,
    month_days,
)
from dental_scheduler.solver import (
    GapRecord,
    ScheduleResult,
    find_overtime_standby_candidates,
)
from .theme import COLORS, TIER_COLORS, format_short_date, clear_layout, show_finalized_locked_info


class GapsTab(QtWidgets.QWidget):
    """Tab 4: Conflicts, Gaps, Ranked Backups & Post-Optimization Headroom / Overtime Simulator."""

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_unlock_conflict: Callable[[str, str, bool], None],
        on_apply_candidate: Callable[[str, dict], None],
        on_solve_requested: Callable[[], None],
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_unlock_conflict = on_unlock_conflict
        self.on_apply_candidate = on_apply_candidate
        self.on_solve_requested = on_solve_requested
        self._gaps: list[GapRecord] = []
        self._loaded_ym: tuple[int, int] = (0, 0)
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        # KPI Strip (including Minimal-Optimization Average & Headroom)
        kpi_row = QtWidgets.QHBoxLayout()
        kpi_row.setSpacing(8)
        self.kpi_labels: dict[str, QtWidgets.QLabel] = {}
        for key, title, col in [
            ("complete", "完整開診數", COLORS["success"]),
            ("gaps", "尚有缺口項目", COLORS["danger"]),
            ("conflicts", "鎖定／規則衝突", COLORS["warning"]),
            ("opt", "求解最佳性狀態", COLORS["primary"]),
            ("headroom", "最佳化(最少人力)均診／餘裕", "#0F766E"),
        ]:
            box = QtWidgets.QFrame()
            box.setObjectName("Card")
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(12, 8, 12, 8)
            tl = QtWidgets.QLabel(title)
            tl.setObjectName("MutedText")
            vl = QtWidgets.QLabel("—")
            vl.setStyleSheet(f"font-size:12pt; font-weight:700; color:{col};")
            bl.addWidget(tl)
            bl.addWidget(vl)
            kpi_row.addWidget(box, 1)
            self.kpi_labels[key] = vl
        lay.addLayout(kpi_row)

        # Sub-navigation inside Tab 4
        sub_nav = QtWidgets.QFrame()
        sub_nav.setObjectName("Card")
        sn_lay = QtWidgets.QHBoxLayout(sub_nav)
        sn_lay.setContentsMargins(10, 5, 10, 5)
        sn_lay.setSpacing(6)
        self._sub_btns: list[QtWidgets.QPushButton] = []
        for idx, lbl in enumerate([
            "🚨 缺口與補位協調",
            "💪 最佳化後餘裕與臨時加班（週二植牙）",
        ]):
            b = QtWidgets.QPushButton(lbl)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, i=idx: self.show_subview(i))
            sn_lay.addWidget(b)
            self._sub_btns.append(b)
        sn_lay.addStretch()
        self.sub_hint_lbl = QtWidgets.QLabel("💡 可於右側分頁查詢每位助理未達上限前可多上的診數，或模擬週二早診植牙臨時加班調派。")
        self.sub_hint_lbl.setObjectName("MutedText")
        sn_lay.addWidget(self.sub_hint_lbl)
        lay.addWidget(sub_nav)

        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)

        # ---- Subview 0: Conflicts + Gaps ----
        sv0 = QtWidgets.QWidget()
        sv0_lay = QtWidgets.QVBoxLayout(sv0)
        sv0_lay.setContentsMargins(0, 0, 0, 0)
        sv0_lay.setSpacing(8)

        cg = QtWidgets.QGroupBox("⚠ 鎖定／規則衝突區（衝突鎖定不會強排，可一鍵解除）")
        c_lay = QtWidgets.QVBoxLayout(cg)
        cbar = QtWidgets.QHBoxLayout()
        cbar.addStretch()
        btn_un_sel = QtWidgets.QPushButton("🔓 解除選取鎖定並重算")
        btn_un_sel.setObjectName("DangerBtn")
        btn_un_sel.clicked.connect(self._unlock_selected)
        btn_un_all = QtWidgets.QPushButton("解除全部衝突鎖定並重算")
        btn_un_all.clicked.connect(self._unlock_all)
        cbar.addWidget(btn_un_all)
        cbar.addWidget(btn_un_sel)
        c_lay.addLayout(cbar)

        self.conflict_table = QtWidgets.QTableWidget(0, 5)
        self.conflict_table.setHorizontalHeaderLabels(["日期", "診段", "門診／職務", "鎖定助理", "衝突原因說明"])
        self.conflict_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.conflict_table.verticalHeader().setVisible(False)
        self.conflict_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.conflict_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.conflict_table.setMaximumHeight(130)
        c_lay.addWidget(self.conflict_table)
        sv0_lay.addWidget(cg)

        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)

        gg = QtWidgets.QGroupBox("🚨 最佳情形下的缺口清單（點選一筆查看右側備選加班／協調人選）")
        g_lay = QtWidgets.QVBoxLayout(gg)
        self.gap_table = QtWidgets.QTableWidget(0, 6)
        self.gap_table.setHorizontalHeaderLabels(["日期", "診段", "門診／職務", "時間", "目前已排", "缺口摘要"])
        self.gap_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.gap_table.verticalHeader().setVisible(False)
        self.gap_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.gap_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.gap_table.itemSelectionChanged.connect(self._on_gap_selected)
        g_lay.addWidget(self.gap_table)
        split.addWidget(gg)

        bg = QtWidgets.QGroupBox("🤝 備選加班／協調人選（依建議順位排序）")
        b_lay = QtWidgets.QVBoxLayout(bg)
        self.gap_detail_lbl = QtWidgets.QLabel("請先在左側點選一筆缺口項目。")
        self.gap_detail_lbl.setWordWrap(True)
        self.gap_detail_lbl.setStyleSheet(f"background:{COLORS['surface_alt']}; padding:6px; border:1px solid {COLORS['border']}; border-radius:4px;")
        b_lay.addWidget(self.gap_detail_lbl)

        self.cand_scroll = QtWidgets.QScrollArea()
        self.cand_scroll.setWidgetResizable(True)
        self.cand_body = QtWidgets.QWidget()
        self.cand_lay = QtWidgets.QVBoxLayout(self.cand_body)
        self.cand_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.cand_scroll.setWidget(self.cand_body)
        b_lay.addWidget(self.cand_scroll, 1)
        split.addWidget(bg)
        split.setSizes([680, 460])

        sv0_lay.addWidget(split, 1)
        self.stack.addWidget(sv0)

        # ---- Subview 1: Post-Optimization Headroom & Overtime Standby ----
        sv1 = QtWidgets.QWidget()
        sv1_lay = QtWidgets.QVBoxLayout(sv1)
        sv1_lay.setContentsMargins(0, 0, 0, 0)
        sv1_lay.setSpacing(8)

        self.overtime_summary_lbl = QtWidgets.QLabel("請先執行「⚡ 自動排班」查看最佳化（最少人力）平均工時與可多上診數餘裕。")
        self.overtime_summary_lbl.setWordWrap(True)
        self.overtime_summary_lbl.setStyleSheet(
            f"background:{COLORS['success_soft']}; color:#065F46; padding:8px 12px; "
            f"border:1px solid {COLORS['success']}; border-radius:5px; font-weight:700;"
        )
        sv1_lay.addWidget(self.overtime_summary_lbl)

        sim_card = QtWidgets.QGroupBox("🦷 臨時加班／機動加診試算（預設週二早診 C 醫師植牙加班，可立即查誰在 12 診／40h 上限內可上）")
        sim_lay = QtWidgets.QHBoxLayout(sim_card)
        sim_lay.setSpacing(6)

        sim_lay.addWidget(QtWidgets.QLabel("日期："))
        self.ot_date_cb = QtWidgets.QComboBox()
        self.ot_date_cb.setMinimumWidth(145)
        self.ot_date_cb.currentIndexChanged.connect(self._on_ot_inputs_changed)
        sim_lay.addWidget(self.ot_date_cb)

        sim_lay.addWidget(QtWidgets.QLabel("診段："))
        self.ot_period_cb = QtWidgets.QComboBox()
        for p in PERIODS:
            self.ot_period_cb.addItem(f"{PERIOD_LABELS[p]} ({p})", p)
        self.ot_period_cb.currentIndexChanged.connect(self._on_ot_doc_or_period_changed)
        sim_lay.addWidget(self.ot_period_cb)

        sim_lay.addWidget(QtWidgets.QLabel("醫師："))
        self.ot_doc_cb = QtWidgets.QComboBox()
        self.ot_doc_cb.currentIndexChanged.connect(self._on_ot_doc_or_period_changed)
        sim_lay.addWidget(self.ot_doc_cb)

        sim_lay.addWidget(QtWidgets.QLabel("時間："))
        self.ot_start_edit = QtWidgets.QLineEdit("09:00")
        self.ot_start_edit.setFixedWidth(60)
        self.ot_end_edit = QtWidgets.QLineEdit("12:00")
        self.ot_end_edit.setFixedWidth(60)
        sim_lay.addWidget(self.ot_start_edit)
        sim_lay.addWidget(QtWidgets.QLabel("–"))
        sim_lay.addWidget(self.ot_end_edit)

        self.ot_hl_cb = QtWidgets.QCheckBox("植牙／高負荷")
        self.ot_hl_cb.setChecked(True)
        sim_lay.addWidget(self.ot_hl_cb)

        btn_eval = QtWidgets.QPushButton("🔍 試算可用助理")
        btn_eval.setObjectName("PrimaryBtn")
        btn_eval.clicked.connect(self._refresh_overtime_table)
        sim_lay.addWidget(btn_eval)

        btn_add_ot = QtWidgets.QPushButton("➕ 加入臨時加班門診並重算")
        btn_add_ot.setObjectName("SuccessBtn")
        btn_add_ot.clicked.connect(self._add_overtime_clinic_and_solve)
        sim_lay.addWidget(btn_add_ot)
        sim_lay.addStretch()
        sv1_lay.addWidget(sim_card)

        self.ot_table = QtWidgets.QTableWidget(0, 7)
        self.ot_table.setHorizontalHeaderLabels([
            "助理",
            "資歷",
            "此時段可否機動",
            "本週已排診／時",
            "本週尚餘未達上限",
            "本月共可再加診",
            "評估與調派建議（嚴守 12 診／40h 上限）",
        ])
        self.ot_table.verticalHeader().setVisible(False)
        self.ot_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.ot_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        sv1_lay.addWidget(self.ot_table, 1)

        self.stack.addWidget(sv1)
        self.show_subview(0)

    def show_subview(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._sub_btns):
            btn.setObjectName("PrimaryBtn" if i == index else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _populate_ot_selectors(self) -> None:
        state = self.get_state()
        self._loaded_ym = (state.year, state.month)

        self.ot_date_cb.blockSignals(True)
        self.ot_date_cb.clear()
        first_tuesday_idx = 0
        found_tue = False
        for d_str in month_days(state.year, state.month):
            wd = dt.date.fromisoformat(d_str).weekday()
            if wd == 6:
                continue
            lbl = format_short_date(d_str)
            idx = self.ot_date_cb.count()
            self.ot_date_cb.addItem(lbl, d_str)
            if wd == 1 and not found_tue:
                first_tuesday_idx = idx
                found_tue = True
        self.ot_date_cb.setCurrentIndex(first_tuesday_idx)
        self.ot_date_cb.blockSignals(False)

        self.ot_doc_cb.blockSignals(True)
        self.ot_doc_cb.clear()
        codes = state.active_doctor_codes()
        c_idx = 0
        for i, code in enumerate(codes):
            rule = state.doctor_rules.get(code)
            self.ot_doc_cb.addItem(f"{code} {rule.name if rule else code}", code)
            if code == "C":
                c_idx = i
        self.ot_doc_cb.setCurrentIndex(c_idx)
        self.ot_doc_cb.blockSignals(False)
        self._sync_ot_times()

    def _sync_ot_times(self) -> None:
        state = self.get_state()
        date_str = self.ot_date_cb.currentData()
        period = self.ot_period_cb.currentData() or "AM"
        code = self.ot_doc_cb.currentData() or "C"
        rule = state.doctor_rules.get(code)
        if rule:
            s_t, e_t = rule.get_period_times(date_str, period)
            self.ot_start_edit.setText(s_t)
            self.ot_end_edit.setText(e_t)

    def _on_ot_doc_or_period_changed(self) -> None:
        self._sync_ot_times()
        self._refresh_overtime_table()

    def _on_ot_inputs_changed(self) -> None:
        self._sync_ot_times()
        self._refresh_overtime_table()

    def refresh(self) -> None:
        state = self.get_state()
        if self._loaded_ym != (state.year, state.month) or self.ot_doc_cb.count() == 0:
            self._populate_ot_selectors()
        result = self.get_result()
        if result is None:
            self.kpi_labels["complete"].setText("尚未排班")
            self.kpi_labels["gaps"].setText("—")
            self.kpi_labels["conflicts"].setText("—")
            self.kpi_labels["opt"].setText("請先執行自動排班")
            self.kpi_labels["headroom"].setText("—")
            self.conflict_table.setRowCount(0)
            self.gap_table.setRowCount(0)
            self._gaps = []
            self._clear_candidates("請先按右上角「⚡ 自動排班」取得最佳情形分析。")
            self.overtime_summary_lbl.setText("請先按右上角「⚡ 自動排班」，即可檢視每位助理未達上限的剩餘診數與臨時加班可支援名單。")
            self.ot_table.setRowCount(0)
            return

        self.kpi_labels["complete"].setText(f"{result.complete_clinics} / {result.total_clinics}")
        self.kpi_labels["gaps"].setText(str(len(result.gaps)))
        self.kpi_labels["conflicts"].setText(str(len(result.conflicts)))
        self.kpi_labels["opt"].setText(result.status_label)
        self.kpi_labels["headroom"].setText(
            f"月均 {result.avg_clinics_per_assistant:.1f}診 / {result.avg_hours_per_assistant:.1f}h (餘+{result.total_addable_clinics}診)"
        )

        self.conflict_table.setRowCount(len(result.conflicts))
        for r, cf in enumerate(result.conflicts):
            vals = [format_short_date(cf.date), PERIOD_LABELS.get(cf.period, cf.period), cf.target_label, cf.assistant_name, cf.reason]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c == 0:
                    it.setData(QtCore.Qt.ItemDataRole.UserRole, (cf.task_id, cf.assistant_name))
                self.conflict_table.setItem(r, c, it)

        self._gaps = list(result.gaps)
        self.gap_table.setRowCount(len(self._gaps))
        for r, g in enumerate(self._gaps):
            vals = [
                format_short_date(g.date),
                PERIOD_LABELS.get(g.period, g.period),
                g.target_label,
                g.time_range,
                "、".join(g.assigned) if g.assigned else "無",
                g.summary,
            ]
            for c, val in enumerate(vals):
                self.gap_table.setItem(r, c, QtWidgets.QTableWidgetItem(val))

        if self._gaps:
            self.gap_table.selectRow(0)
            self._render_candidates(self._gaps[0])
        else:
            self._clear_candidates("🎉 目前所有開診與職務皆已滿足最低人力與資格需求，無任何缺口！可切換至「💪 最佳化後餘裕與臨時加班」調派人力。")

        n_active = len(state.active_assistants())
        self.overtime_summary_lbl.setText(
            f"🎯 {result.optimization_mode_label}：在職 {n_active} 位助理平均每月 {result.avg_clinics_per_assistant:.1f} 診 / {result.avg_hours_per_assistant:.1f}h"
            f"（約每週 {result.avg_weekly_clinics:.1f} 診 / {result.avg_weekly_hours:.1f}h）。\n"
            f"📊 {result.surplus_assessment}"
        )
        self._refresh_overtime_table()

    def _refresh_overtime_table(self) -> None:
        state = self.get_state()
        result = self.get_result()
        if self.ot_date_cb.count() == 0:
            self.ot_table.setRowCount(0)
            return
        date_str = self.ot_date_cb.currentData()
        period = self.ot_period_cb.currentData() or "AM"
        code = self.ot_doc_cb.currentData() or "C"
        s_t = self.ot_start_edit.text().strip() or None
        e_t = self.ot_end_edit.text().strip() or None
        try:
            if s_t and e_t:
                hhmm_to_min(s_t)
                hhmm_to_min(e_t)
        except ValueError:
            return

        win = self.window()
        adj = win._adjacent_month_states() if hasattr(win, "_adjacent_month_states") else None
        rows = find_overtime_standby_candidates(
            state,
            result,
            date_str=date_str,
            period=period,
            doctor_code=code,
            start_time=s_t,
            end_time=e_t,
            adjacent_states=adj,
        )
        self.ot_table.setRowCount(len(rows))
        for r, item in enumerate(rows):
            vals = [
                item["name"],
                "熟手(獨立)" if item["is_independent"] else "需搭配(非獨立)",
                "✅ 可支援" if item["can_take_now"] else "⛔ 無法加排",
                f"{item['week_clinics']}/{item['week_clinics_limit']}診 ({item['week_hours']:.1f}/{item['week_hours_limit']:.0f}h)",
                f"剩 {item['week_rem_clinics']} 診 / {item['week_rem_hours']:.1f}h",
                f"+{item['month_addable_clinics']} 診",
                item["status_reason"],
            ]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c in (0, 1, 2, 3, 4, 5):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if item["can_take_now"]:
                    it.setBackground(QtGui.QColor(COLORS["success_soft"]))
                self.ot_table.setItem(r, c, it)
        self.ot_table.resizeColumnsToContents()

    def _add_overtime_clinic_and_solve(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "此月份已定案鎖死，無法再加入門診。")
            return
        date_str = self.ot_date_cb.currentData()
        period = self.ot_period_cb.currentData() or "AM"
        code = self.ot_doc_cb.currentData() or "C"
        s_t = self.ot_start_edit.text().strip()
        e_t = self.ot_end_edit.text().strip()
        try:
            if hhmm_to_min(e_t) <= hhmm_to_min(s_t):
                raise ValueError("結束時間必須晚於開始時間")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "時間格式錯誤", f"請輸入正確 HH:MM：{exc}")
            return

        try:
            add_clinic_session(
                state,
                date=date_str,
                period=period,
                doctor_code=code,
                start_time=s_t,
                end_time=e_t,
                is_high_load=self.ot_hl_cb.isChecked(),
                note="臨時加班（植牙／機動加診）",
                custom_rule=True,
            )
        except ValueError as exc:
            if getattr(self.window(), "show_error_popup", True):
                QtWidgets.QMessageBox.warning(self, "無法新增門診", str(exc))
            return
        self.on_solve_requested()

    def _on_gap_selected(self) -> None:
        row = self.gap_table.currentRow()
        if 0 <= row < len(self._gaps):
            self._render_candidates(self._gaps[row])

    def _clear_candidates(self, msg: str) -> None:
        self.gap_detail_lbl.setText(msg)
        clear_layout(self.cand_lay)

    def _render_candidates(self, gap: GapRecord) -> None:
        self._clear_candidates(
            f"📌 {format_short_date(gap.date)} {PERIOD_LABELS.get(gap.period, gap.period)}｜{gap.target_label} ({gap.time_range})\n"
            f"缺口：{gap.summary}｜原因：{gap.reason}"
        )
        if not gap.candidates:
            self.cand_lay.addWidget(QtWidgets.QLabel("暫無可自動推薦的備選人員，請於設定頁新增或調整資格。"))
            return

        for cand in gap.candidates:
            tc = TIER_COLORS.get(cand.tier, TIER_COLORS[4])
            card = QtWidgets.QFrame()
            card.setStyleSheet(f"QFrame {{ background:#FFFFFF; border:1px solid {tc['border']}; border-radius:4px; }}")
            cl = QtWidgets.QVBoxLayout(card)
            cl.setContentsMargins(8, 6, 8, 6)
            cl.setSpacing(4)

            top = QtWidgets.QHBoxLayout()
            badge = QtWidgets.QLabel(f" {cand.tier_label} ")
            badge.setStyleSheet(f"background:{tc['bg']}; color:{tc['fg']}; font-weight:700; padding:2px 6px; border-radius:3px; border:none;")
            top.addWidget(badge)

            nm = QtWidgets.QLabel(f"<b>{cand.assistant_name}</b>")
            nm.setStyleSheet("border:none; background:transparent;")
            top.addWidget(nm)
            if cand.is_independent:
                ib = QtWidgets.QLabel("可獨立")
                ib.setStyleSheet(f"background:{COLORS['success_soft']}; color:#065F46; font-size:8pt; padding:1px 4px; border-radius:3px; border:none;")
                top.addWidget(ib)
            if cand.is_designated:
                db = QtWidgets.QLabel("指定名單")
                db.setStyleSheet(f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-size:8pt; padding:1px 4px; border-radius:3px; border:none;")
                top.addWidget(db)
            top.addStretch()
            cl.addLayout(top)

            rsn = QtWidgets.QLabel(cand.reason)
            rsn.setWordWrap(True)
            rsn.setStyleSheet(f"color:{COLORS['text_muted']}; border:none; background:transparent;")
            cl.addWidget(rsn)

            if cand.action_type == "relax_weekly_hours":
                b = QtWidgets.QPushButton("⚡ 放寬本週工時上限並重算")
                b.setObjectName("SuccessBtn")
                b.clicked.connect(lambda _c=False, c=cand: self.on_apply_candidate(c.action_type, c.action_payload))
                cl.addWidget(b)
            elif cand.action_type == "relax_daily_hours":
                b = QtWidgets.QPushButton("⚡ 放寬當日工時上限並重算")
                b.setObjectName("SuccessBtn")
                b.clicked.connect(lambda _c=False, c=cand: self.on_apply_candidate(c.action_type, c.action_payload))
                cl.addWidget(b)
            elif cand.action_type == "cancel_leave":
                b = QtWidgets.QPushButton("📞 協調取消該時段請假並重算")
                b.setObjectName("PrimaryBtn")
                b.clicked.connect(lambda _c=False, c=cand: self.on_apply_candidate(c.action_type, c.action_payload))
                cl.addWidget(b)

            self.cand_lay.addWidget(card)

    def _unlock_selected(self) -> None:
        if self.get_state().finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法解除鎖班。")
            return
        row = self.conflict_table.currentRow()
        if row < 0:
            return
        it = self.conflict_table.item(row, 0)
        if it:
            tid, asst = it.data(QtCore.Qt.ItemDataRole.UserRole)
            self.on_unlock_conflict(tid, asst, True)

    def _unlock_all(self) -> None:
        if self.get_state().finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法解除鎖班。")
            return
        result = self.get_result()
        if not result or not result.conflicts:
            return
        for cf in list(result.conflicts):
            self.on_unlock_conflict(cf.task_id, cf.assistant_name, False)
        self.on_solve_requested()
