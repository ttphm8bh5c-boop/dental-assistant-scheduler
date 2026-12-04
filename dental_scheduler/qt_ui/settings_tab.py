"""Tab 5 (Qt 6): Settings Tab (Doctor Rules, Assistant Profiles, Duty & Counter Roles)."""

from __future__ import annotations

from typing import Callable

from PySide6 import QtCore, QtWidgets

from dental_scheduler.models import (
    ACTIVE_ROLE_TYPES,
    AppState,
    Assistant,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    HARD_DAILY_MAX_HOURS,
    HARD_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_MAX_HOURS,
    PERIODS,
    PERIOD_LABELS,
    delete_doctor_permanently,
    set_assistant_archived,
)
from .theme import COLORS, get_doctor_style, clear_layout, show_finalized_locked_info


class SettingsTab(QtWidgets.QWidget):
    """Tab 5: Edit Doctor Rules, Assistant Profiles, and Duty/Counter Roles."""

    def __init__(
        self,
        get_state: Callable[[], AppState],
        on_state_changed: Callable[[bool], None],
    ):
        super().__init__()
        self.get_state = get_state
        self.on_state_changed = on_state_changed
        self._doc_widgets: dict[str, dict] = {}
        self._role_widgets: dict[str, dict] = {}
        self._asst_period_checks: dict[str, tuple[QtWidgets.QCheckBox, QtWidgets.QCheckBox, QtWidgets.QCheckBox]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)

        self.sub_tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.sub_tabs)

        self.doc_tab = QtWidgets.QWidget()
        self.asst_tab = QtWidgets.QWidget()
        self.role_tab = QtWidgets.QWidget()
        self.archive_tab = QtWidgets.QWidget()

        self.sub_tabs.addTab(self.doc_tab, "👨‍⚕️ 醫師規則與搭班偏好")
        self.sub_tabs.addTab(self.asst_tab, "👩‍⚕️ 助理名單與資格工時")
        self.sub_tabs.addTab(self.role_tab, "🛎️ 值日生設定")
        self.sub_tabs.addTab(self.archive_tab, "🗄️ 離職人員管理")

        self._build_doc_tab()
        self._build_asst_tab()
        self._build_role_tab()
        self._build_archive_tab()

    # ------------------------------------------------------------------
    # Sub-tab 1: Doctor Rules
    # ------------------------------------------------------------------
    def _build_doc_tab(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.doc_tab)
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(QtWidgets.QLabel("修改醫師預設規則後可套用至本月未客製診次，並可由 Maggie 確認轉為正式規則。"))
        bar.addStretch()
        confirm_btn = QtWidgets.QPushButton("✅ 確認正式規則（移除試排標記）")
        confirm_btn.setObjectName("SuccessBtn")
        confirm_btn.clicked.connect(self._confirm_formal)
        bar.addWidget(confirm_btn)
        lay.addLayout(bar)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        self.doc_body = QtWidgets.QWidget()
        self.doc_lay = QtWidgets.QVBoxLayout(self.doc_body)
        self.doc_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.doc_body)
        lay.addWidget(scroll, 1)

    def _refresh_doc_tab(self) -> None:
        state = self.get_state()
        clear_layout(self.doc_lay)
        self._doc_widgets.clear()

        for code in state.visible_doctor_codes():
            rule = state.doctor_rules[code]
            st = get_doctor_style(code, rule.color)
            status_tag = "" if rule.active else "（未參加排診）"
            grp = QtWidgets.QGroupBox(f"{code} — {rule.name} {status_tag}".strip())
            gl = QtWidgets.QVBoxLayout(grp)

            r1 = QtWidgets.QHBoxLayout()
            active_cb = QtWidgets.QCheckBox("參加排診")
            active_cb.setChecked(rule.active)
            r1.addWidget(active_cb)
            min_sp = QtWidgets.QSpinBox()
            min_sp.setRange(0, 10)
            min_sp.setValue(rule.min_staff)
            des_sp = QtWidgets.QSpinBox()
            des_sp.setRange(0, 10)
            des_sp.setValue(rule.desired_staff)
            ind_sp = QtWidgets.QSpinBox()
            ind_sp.setRange(0, 10)
            ind_sp.setValue(rule.min_independent)
            dmin_sp = QtWidgets.QSpinBox()
            dmin_sp.setRange(0, 10)
            dmin_sp.setValue(rule.designated_min_count)

            for lbl, sp in [("最低人力：", min_sp), ("期望人力：", des_sp), ("獨立熟手至少：", ind_sp), ("指定名單至少：", dmin_sp)]:
                r1.addWidget(QtWidgets.QLabel(lbl))
                r1.addWidget(sp)
            r1.addStretch()
            gl.addLayout(r1)

            r2 = QtWidgets.QHBoxLayout()
            cands_ed = QtWidgets.QLineEdit(", ".join(rule.designated_candidates))
            prefs_ed = QtWidgets.QLineEdit(", ".join(rule.preferred_assistants))
            r2.addWidget(QtWidgets.QLabel("指定名單候選："))
            r2.addWidget(cands_ed, 1)
            r2.addWidget(QtWidgets.QLabel("一般搭班偏好："))
            r2.addWidget(prefs_ed, 1)
            gl.addLayout(r2)

            r3 = QtWidgets.QHBoxLayout()
            time_edits: dict[str, tuple[QtWidgets.QLineEdit, QtWidgets.QLineEdit]] = {}
            for p in PERIODS:
                s0, e0 = rule.default_times.get(p, list(DEFAULT_PERIOD_TIMES[p]))
                se = QtWidgets.QLineEdit(s0)
                se.setFixedWidth(55)
                ee = QtWidgets.QLineEdit(e0)
                ee.setFixedWidth(55)
                r3.addWidget(QtWidgets.QLabel(f"{PERIOD_LABELS[p]}:"))
                r3.addWidget(se)
                r3.addWidget(QtWidgets.QLabel("–"))
                r3.addWidget(ee)
                time_edits[p] = (se, ee)
            r3.addStretch()
            save_btn = QtWidgets.QPushButton("💾 儲存並套用至本月")
            save_btn.setStyleSheet(f"background:{st['solid_bg']}; color:{st['solid_fg']}; font-weight:700;")
            save_btn.clicked.connect(lambda _c=False, dc=code: self._save_doc_rule(dc))
            r3.addWidget(save_btn)
            gl.addLayout(r3)

            self._doc_widgets[code] = {
                "active": active_cb,
                "min": min_sp,
                "des": des_sp,
                "ind": ind_sp,
                "dmin": dmin_sp,
                "cands": cands_ed,
                "prefs": prefs_ed,
                "times": time_edits,
            }
            self.doc_lay.addWidget(grp)

    def _save_doc_rule(self, code: str) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改醫師規則。")
            return
        rule = state.doctor_rules[code]
        w = self._doc_widgets[code]
        rule.active = w["active"].isChecked()
        rule.min_staff = w["min"].value()
        rule.desired_staff = w["des"].value()
        rule.min_independent = w["ind"].value()
        rule.designated_min_count = w["dmin"].value()
        rule.designated_candidates = [x.strip() for x in w["cands"].text().split(",") if x.strip()]
        rule.preferred_assistants = [x.strip() for x in w["prefs"].text().split(",") if x.strip()]
        for p, (se, ee) in w["times"].items():
            rule.default_times[p] = [se.text().strip(), ee.text().strip()]

        from dental_scheduler.models import apply_doctor_rule_to_clinics

        apply_doctor_rule_to_clinics(state, code, overwrite_custom=False)
        self.on_state_changed(False)
        QtWidgets.QMessageBox.information(self, "已套用", f"{code} 規則已更新並套用至本月未客製診次。")

    def _confirm_formal(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法變更正式狀態。")
            return
        state.is_demo_data = False
        for a in state.assistants.values():
            a.is_demo_profile = False
        self.on_state_changed(False)
        QtWidgets.QMessageBox.information(self, "已確認", "已切換為正式排班規則，頂部「試排資料」提示已移除。")

    # ------------------------------------------------------------------
    # Sub-tab 2: Assistants
    # ------------------------------------------------------------------
    def _build_asst_tab(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.asst_tab)
        bar = QtWidgets.QHBoxLayout()
        add_btn = QtWidgets.QPushButton("➕ 新增助理")
        add_btn.setObjectName("PrimaryBtn")
        add_btn.clicked.connect(lambda: self._open_asst_dialog(None))
        edit_btn = QtWidgets.QPushButton("✏️ 編輯選取助理")
        edit_btn.clicked.connect(self._edit_selected_asst)
        tog_btn = QtWidgets.QPushButton("🔄 啟用／停用")
        tog_btn.clicked.connect(self._toggle_selected_asst)
        bar.addWidget(add_btn)
        bar.addWidget(edit_btn)
        bar.addWidget(tog_btn)
        bar.addStretch()
        self.save_asst_btn = QtWidgets.QPushButton("💾 存檔（儲存跟診早／午／晚設定）")
        self.save_asst_btn.setObjectName("SuccessBtn")
        self.save_asst_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.save_asst_btn.clicked.connect(lambda: self.save_assistant_periods(show_popup=True))
        bar.addWidget(self.save_asst_btn)
        lay.addLayout(bar)

        self.asst_table = QtWidgets.QTableWidget(0, 8)
        self.asst_table.setHorizontalHeaderLabels(
            ["姓名", "狀態", "可跟醫師", "獨立跟診", "可值日", "可跟診時段（早／午／晚）", "每週診數上限", "每日/每週工時上限"]
        )
        hdr = self.asst_table.horizontalHeader()
        hdr.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.asst_table.verticalHeader().setVisible(False)
        self.asst_table.verticalHeader().setDefaultSectionSize(32)
        self.asst_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.asst_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.asst_table, 1)

    def _refresh_asst_tab(self) -> None:
        state = self.get_state()
        assts = state.visible_assistants()
        self._asst_period_checks.clear()
        self.asst_table.setRowCount(len(assts))
        for r, a in enumerate(assts):
            vals = {
                0: a.name,
                1: "啟用" if a.active else "停用",
                2: ",".join(a.qualified_doctors),
                3: "是" if a.is_independent else "否(需搭配)",
                4: "是" if a.can_duty else "否",
                6: f"{a.weekly_target_clinics} 診",
                7: f"{a.daily_max_hours:.1f}h / {a.weekly_max_hours:.1f}h",
            }
            for c, v in vals.items():
                it = QtWidgets.QTableWidgetItem(v)
                it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self.asst_table.setItem(r, c, it)

            p_cell = QtWidgets.QWidget()
            p_lay = QtWidgets.QHBoxLayout(p_cell)
            p_lay.setContentsMargins(6, 2, 6, 2)
            p_lay.setSpacing(8)
            p_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            cb_am = QtWidgets.QCheckBox("早")
            cb_am.setChecked(bool(a.can_morning))
            cb_pm = QtWidgets.QCheckBox("午")
            cb_pm.setChecked(bool(a.can_afternoon))
            cb_eve = QtWidgets.QCheckBox("晚")
            cb_eve.setChecked(bool(a.can_evening))
            for cb in (cb_am, cb_pm, cb_eve):
                p_lay.addWidget(cb)
            self.asst_table.setCellWidget(r, 5, p_cell)
            self._asst_period_checks[a.name] = (cb_am, cb_pm, cb_eve)
        self.asst_table.resizeColumnsToContents()

    def save_assistant_periods(self, show_popup: bool = False) -> None:
        """Persist inline 早/午/晚跟診 checkboxes for all visible assistants."""
        state = self.get_state()
        if state.finalized:
            if show_popup:
                show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改。")
            return
        for name, (cb_am, cb_pm, cb_eve) in self._asst_period_checks.items():
            asst = state.assistants.get(name)
            if asst is None:
                continue
            asst.can_morning = cb_am.isChecked()
            asst.can_afternoon = cb_pm.isChecked()
            asst.can_evening = cb_eve.isChecked()
            asst.is_demo_profile = False
        self.on_state_changed(False)
        if show_popup:
            QtWidgets.QMessageBox.information(self, "已存檔", "已儲存所有助理的「早／午／晚」跟診時段設定。")

    def _selected_asst_name(self) -> str | None:
        row = self.asst_table.currentRow()
        if row < 0:
            return None
        return self.asst_table.item(row, 0).text()

    def _edit_selected_asst(self) -> None:
        name = self._selected_asst_name()
        if name:
            self._open_asst_dialog(self.get_state().assistants.get(name))

    def _toggle_selected_asst(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法調整助理啟用狀態。")
            return
        name = self._selected_asst_name()
        if not name:
            return
        a = state.assistants.get(name)
        if a:
            a.active = not a.active
            self.on_state_changed(False)

    def _open_asst_dialog(self, asst: Assistant | None) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法新增或編輯助理設定。")
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("新增助理" if asst is None else f"編輯助理 — {asst.name}")
        dlg.resize(400, 340)
        lay = QtWidgets.QVBoxLayout(dlg)
        form = QtWidgets.QFormLayout()

        name_ed = QtWidgets.QLineEdit(asst.name if asst else "")
        name_ed.setEnabled(asst is None)
        active_cb = QtWidgets.QCheckBox("啟用")
        active_cb.setChecked(asst.active if asst else True)
        indep_cb = QtWidgets.QCheckBox("可獨立跟診")
        indep_cb.setChecked(asst.is_independent if asst else True)
        duty_cb = QtWidgets.QCheckBox("可當值日生")
        duty_cb.setChecked(asst.can_duty if asst else True)
        am_cb = QtWidgets.QCheckBox("早診 (AM)")
        am_cb.setChecked(asst.can_morning if asst else True)
        pm_cb = QtWidgets.QCheckBox("午診 (PM)")
        pm_cb.setChecked(asst.can_afternoon if asst else True)
        eve_cb = QtWidgets.QCheckBox("晚診 (EVE)")
        eve_cb.setChecked(asst.can_evening if asst else True)
        default_docs = state.all_doctor_codes() or list(DOCTOR_ORDER)
        quals_ed = QtWidgets.QLineEdit(",".join(asst.qualified_doctors if asst else default_docs))
        tgt_sp = QtWidgets.QSpinBox()
        tgt_sp.setRange(0, HARD_WEEKLY_CLINIC_CAP)
        tgt_sp.setValue(min(HARD_WEEKLY_CLINIC_CAP, asst.weekly_target_clinics) if asst else HARD_WEEKLY_CLINIC_CAP)
        dmax_sp = QtWidgets.QDoubleSpinBox()
        dmax_sp.setRange(1.0, HARD_DAILY_MAX_HOURS)
        dmax_sp.setValue(min(HARD_DAILY_MAX_HOURS, asst.daily_max_hours) if asst else HARD_DAILY_MAX_HOURS)
        wmax_sp = QtWidgets.QDoubleSpinBox()
        wmax_sp.setRange(4.0, HARD_WEEKLY_MAX_HOURS)
        wmax_sp.setValue(min(HARD_WEEKLY_MAX_HOURS, asst.weekly_max_hours) if asst else HARD_WEEKLY_MAX_HOURS)

        form.addRow("姓名：", name_ed)
        form.addRow("資格：", quals_ed)
        form.addRow("每週診數上限（至多）：", tgt_sp)
        form.addRow("每日工時上限：", dmax_sp)
        form.addRow("每週工時上限：", wmax_sp)
        p_row = QtWidgets.QHBoxLayout()
        p_row.addWidget(am_cb)
        p_row.addWidget(pm_cb)
        p_row.addWidget(eve_cb)
        p_row.addStretch()
        form.addRow("可跟診時段：", p_row)
        lay.addLayout(form)
        for cb in (active_cb, indep_cb, duty_cb):
            lay.addWidget(cb)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel = QtWidgets.QPushButton("取消")
        cancel.clicked.connect(dlg.reject)
        ok = QtWidgets.QPushButton("存檔")
        ok.setObjectName("PrimaryBtn")

        def save():
            cur_state = self.get_state()
            if cur_state is not state or cur_state.finalized:
                show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法儲存助理設定。")
                dlg.reject()
                return
            nm = name_ed.text().strip()
            if not nm:
                return
            quals = [x.strip() for x in quals_ed.text().split(",") if x.strip()]
            w_clinics = min(HARD_WEEKLY_CLINIC_CAP, tgt_sp.value())
            d_max_h = min(HARD_DAILY_MAX_HOURS, dmax_sp.value())
            w_max_h = min(HARD_WEEKLY_MAX_HOURS, wmax_sp.value())
            if asst is None:
                state.assistants[nm] = Assistant(
                    name=nm,
                    active=active_cb.isChecked(),
                    qualified_doctors=quals or default_docs,
                    is_independent=indep_cb.isChecked(),
                    can_counter=False,
                    can_duty=duty_cb.isChecked(),
                    can_morning=am_cb.isChecked(),
                    can_afternoon=pm_cb.isChecked(),
                    can_evening=eve_cb.isChecked(),
                    weekly_target_clinics=w_clinics,
                    daily_max_hours=d_max_h,
                    weekly_max_hours=w_max_h,
                    is_demo_profile=False,
                )
            else:
                asst.active = active_cb.isChecked()
                asst.qualified_doctors = quals or list(DOCTOR_ORDER)
                asst.is_independent = indep_cb.isChecked()
                asst.can_duty = duty_cb.isChecked()
                asst.can_morning = am_cb.isChecked()
                asst.can_afternoon = pm_cb.isChecked()
                asst.can_evening = eve_cb.isChecked()
                asst.weekly_target_clinics = w_clinics
                asst.daily_max_hours = d_max_h
                asst.weekly_max_hours = w_max_h
                asst.is_demo_profile = False
            dlg.accept()
            self.on_state_changed(False)

        ok.clicked.connect(save)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)
        dlg.exec()

    # ------------------------------------------------------------------
    # Sub-tab 3: Roles (Duty; Counter scheduled separately)
    # ------------------------------------------------------------------
    def _build_role_tab(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.role_tab)
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(QtWidgets.QLabel("設定各時段「值日生」需求（預設為「未設定」；門診櫃台人員另行分開排班）。"))
        bar.addStretch()
        save_btn = QtWidgets.QPushButton("💾 儲存值日生設定")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save_roles)
        bar.addWidget(save_btn)
        lay.addLayout(bar)

        self.role_grid_w = QtWidgets.QWidget()
        self.role_grid = QtWidgets.QGridLayout(self.role_grid_w)
        self.role_grid.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.role_grid_w)

        hol_grp = QtWidgets.QGroupBox("🎌 國定假日週診次上限（有國定假日之週每位助理至多 10 診，其餘週至多 12 診）")
        hg_lay = QtWidgets.QHBoxLayout(hol_grp)
        self.hol_status_lbl = QtWidgets.QLabel("")
        self.hol_status_lbl.setWordWrap(True)
        hg_lay.addWidget(self.hol_status_lbl, 1)
        hol_btn = QtWidgets.QPushButton("🎌 編輯本月國定假日日期")
        hol_btn.setObjectName("PrimaryBtn")
        hol_btn.clicked.connect(self._open_holiday_dialog)
        hg_lay.addWidget(hol_btn)
        lay.addWidget(hol_grp)
        lay.addStretch(1)

    def _open_holiday_dialog(self) -> None:
        from .dialogs import HolidayManagerDialog

        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "此月份已定案鎖死，僅供查閱。")
            return
        HolidayManagerDialog(self, state, self.on_state_changed).exec()

    def _refresh_role_tab(self) -> None:
        state = self.get_state()
        clear_layout(self.role_grid)
        self._role_widgets.clear()

        for c, h in enumerate(["時段", "角色", "需求狀態", "人數", "允許與跟診兼任", "開始時間", "結束時間"]):
            hl = QtWidgets.QLabel(f"<b>{h}</b>")
            self.role_grid.addWidget(hl, 0, c)

        r_idx = 1
        for p in PERIODS:
            for rt in ACTIVE_ROLE_TYPES:
                key = f"{p}_{rt}"
                rr = state.role_rules[key]
                st_cb = QtWidgets.QComboBox()
                for code, lbl in [("unset", "未設定"), ("disabled", "不需要"), ("enabled", "需要")]:
                    st_cb.addItem(lbl, code)
                st_cb.setCurrentIndex(max(0, st_cb.findData(rr.status)))
                cnt_sp = QtWidgets.QSpinBox()
                cnt_sp.setRange(0, 5)
                cnt_sp.setValue(rr.required_count)
                conc_cb = QtWidgets.QCheckBox("可兼任")
                conc_cb.setChecked(rr.allow_concurrent_chairside)
                se = QtWidgets.QLineEdit(rr.start_time)
                se.setFixedWidth(64)
                ee = QtWidgets.QLineEdit(rr.end_time)
                ee.setFixedWidth(64)

                self.role_grid.addWidget(QtWidgets.QLabel(PERIOD_LABELS[p]), r_idx, 0)
                self.role_grid.addWidget(QtWidgets.QLabel(rr.label), r_idx, 1)
                self.role_grid.addWidget(st_cb, r_idx, 2)
                self.role_grid.addWidget(cnt_sp, r_idx, 3)
                self.role_grid.addWidget(conc_cb, r_idx, 4)
                self.role_grid.addWidget(se, r_idx, 5)
                self.role_grid.addWidget(ee, r_idx, 6)
                self._role_widgets[key] = {"st": st_cb, "cnt": cnt_sp, "conc": conc_cb, "s": se, "e": ee}
                r_idx += 1

        if hasattr(self, "hol_status_lbl"):
            hw = state.holiday_weeks()
            if hw:
                hw_str = "、".join(f"第{w}週 ({'／'.join(items)})" for w, items in sorted(hw.items()))
                self.hol_status_lbl.setText(
                    f"本月國定假日週：{hw_str} → 該週上限 {state.holiday_weekly_clinic_cap} 診；其餘週維持至多 12 診。"
                )
            else:
                self.hol_status_lbl.setText("本月目前未設定國定假日 → 所有週維持每位助理至多 12 診。")

    def _save_roles(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改值日生規則。")
            return
        for key, w in self._role_widgets.items():
            rr = state.role_rules[key]
            rr.status = w["st"].currentData()
            rr.required_count = w["cnt"].value()
            rr.allow_concurrent_chairside = w["conc"].isChecked()
            rr.start_time = w["s"].text().strip()
            rr.end_time = w["e"].text().strip()
        self.on_state_changed(False)
        QtWidgets.QMessageBox.information(self, "已儲存", "值日生規則已更新。")

    # ------------------------------------------------------------------
    # Sub-tab 4: Departed Doctors (Delete) & Departed Assistants (Hide/Archive)
    # ------------------------------------------------------------------
    def _build_archive_tab(self) -> None:
        lay = QtWidgets.QVBoxLayout(self.archive_tab)
        lay.setSpacing(8)

        note = QtWidgets.QLabel(
            "💡 <b>離職處理規範：</b>醫師離職可直接從本月醫師檔刪除（不影響過去已定案月份）；"
            "助理離職一律採「隱藏封存」，不列入自動排班與月曆名單，但完整保留於歷史班表與年度考核統計。"
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:{COLORS['text']}; padding:8px; "
            f"border:1px solid {COLORS['primary']}; border-radius:4px;"
        )
        lay.addWidget(note)

        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)

        # Top: Departed Doctors (Direct Delete)
        doc_grp = QtWidgets.QGroupBox("👨‍⚕️ 離職醫師管理（直接刪除本月醫師檔）")
        d_lay = QtWidgets.QVBoxLayout(doc_grp)
        d_bar = QtWidgets.QHBoxLayout()
        d_bar.addStretch()
        del_doc_btn = QtWidgets.QPushButton("🗑️ 刪除選取醫師")
        del_doc_btn.setObjectName("DangerBtn")
        del_doc_btn.clicked.connect(self._delete_selected_doctor)
        d_bar.addWidget(del_doc_btn)
        d_lay.addLayout(d_bar)

        self.archive_doc_table = QtWidgets.QTableWidget(0, 4)
        self.archive_doc_table.setHorizontalHeaderLabels(["代號", "醫師姓名", "排診狀態", "本月門診數"])
        self.archive_doc_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.archive_doc_table.verticalHeader().setVisible(False)
        self.archive_doc_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.archive_doc_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        d_lay.addWidget(self.archive_doc_table)
        split.addWidget(doc_grp)

        # Bottom: Departed Assistants (Hide / Restore, keep history)
        asst_grp = QtWidgets.QGroupBox("👩‍⚕️ 離職助理管理（隱藏不排班，保留歷史出勤與請假紀錄）")
        a_lay = QtWidgets.QVBoxLayout(asst_grp)
        a_bar = QtWidgets.QHBoxLayout()
        a_bar.addStretch()
        hide_btn = QtWidgets.QPushButton("🙈 隱藏離職助理（保留歷史紀錄）")
        hide_btn.setObjectName("DangerBtn")
        hide_btn.clicked.connect(lambda: self._archive_selected_assistant(True))
        restore_btn = QtWidgets.QPushButton("♻️ 復職恢復顯示")
        restore_btn.setObjectName("SuccessBtn")
        restore_btn.clicked.connect(lambda: self._archive_selected_assistant(False))
        a_bar.addWidget(restore_btn)
        a_bar.addWidget(hide_btn)
        a_lay.addLayout(a_bar)

        self.archive_asst_table = QtWidgets.QTableWidget(0, 4)
        self.archive_asst_table.setHorizontalHeaderLabels(["助理姓名", "目前狀態", "可獨立跟診", "本月請假筆數"])
        self.archive_asst_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.archive_asst_table.verticalHeader().setVisible(False)
        self.archive_asst_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.archive_asst_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        a_lay.addWidget(self.archive_asst_table)
        split.addWidget(asst_grp)

        lay.addWidget(split, 1)

    def _refresh_archive_tab(self) -> None:
        state = self.get_state()
        doc_counts: dict[str, int] = {}
        for c in state.clinics:
            if not c.cancelled:
                doc_counts[c.doctor_code] = doc_counts.get(c.doctor_code, 0) + 1

        docs = list(state.doctor_rules.values())
        self.archive_doc_table.setRowCount(len(docs))
        for r, dr in enumerate(docs):
            st_txt = "參加排診" if (dr.active and not dr.archived) else "未參加排診"
            vals = [dr.code, dr.name, st_txt, f"{doc_counts.get(dr.code, 0)} 診"]
            for c, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self.archive_doc_table.setItem(r, c, it)

        leave_counts: dict[str, int] = {}
        for u in state.unavailabilities:
            leave_counts[u.assistant_name] = leave_counts.get(u.assistant_name, 0) + 1

        assts = sorted(state.assistants.values(), key=lambda a: (1 if a.archived else 0, a.name))
        self.archive_asst_table.setRowCount(len(assts))
        for r, a in enumerate(assts):
            if a.archived:
                st_txt = "已離職（隱藏，保留紀錄）"
            elif a.active:
                st_txt = "在職"
            else:
                st_txt = "停用"
            vals = [
                a.name,
                st_txt,
                "是" if a.is_independent else "否",
                f"{leave_counts.get(a.name, 0)} 筆",
            ]
            for c, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if a.archived:
                    it.setForeground(QtCore.Qt.GlobalColor.darkGray)
                self.archive_asst_table.setItem(r, c, it)

    def delete_doctor(self, code: str, confirm: bool = True) -> bool:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案", "本月已定案鎖死，無法刪除醫師。")
            return False
        rule = state.doctor_rules.get(code)
        if rule is None:
            return False
        if confirm:
            ans = QtWidgets.QMessageBox.warning(
                self,
                "確認刪除離職醫師",
                f"確定要從本月刪除「{rule.code} {rule.name}」醫師檔與其本月門診嗎？\n（已定案的歷史月份記錄不受影響。）",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
                QtWidgets.QMessageBox.StandardButton.Cancel,
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return False
        delete_doctor_permanently(state, code)
        self.on_state_changed(False)
        return True

    def archive_assistant(self, name: str, archived: bool, confirm: bool = False) -> bool:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案", "本月已定案鎖死，無法調整人員封存狀態。")
            return False
        asst = state.assistants.get(name)
        if asst is None:
            return False
        if confirm and archived:
            ans = QtWidgets.QMessageBox.question(
                self,
                "確認隱藏離職助理",
                f"確定要將「{name}」設為離職隱藏嗎？\n隱藏後不會列入排班，但仍可在「歷史班表與年度統計」查詢完整紀錄。",
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return False
        set_assistant_archived(state, name, archived)
        if not archived:
            asst.active = True
        self.on_state_changed(False)
        return True

    def _delete_selected_doctor(self) -> None:
        row = self.archive_doc_table.currentRow()
        if row < 0:
            return
        code = self.archive_doc_table.item(row, 0).text()
        self.delete_doctor(code, confirm=True)

    def _archive_selected_assistant(self, archived: bool) -> None:
        row = self.archive_asst_table.currentRow()
        if row < 0:
            return
        name = self.archive_asst_table.item(row, 0).text()
        self.archive_assistant(name, archived, confirm=archived)

    def refresh(self) -> None:
        self._refresh_doc_tab()
        self._refresh_asst_tab()
        self._refresh_role_tab()
        self._refresh_archive_tab()
