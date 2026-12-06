"""Tab 5 (Qt 6): Settings Tab (Doctor Rules, Assistant Profiles, Counting Rules & National Holidays, Archive)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    Assistant,
    DEFAULT_ASSISTANT_PIN,
    DEFAULT_LEADER_PIN,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    HARD_DAILY_MAX_HOURS,
    HARD_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_MAX_HOURS,
    PERIODS,
    PERIOD_LABELS,
    default_counting_rules,
    delete_doctor_permanently,
    format_clinic_staff_requirement,
    format_doctor_display,
    format_week_label,
    patch_roster_authority,
    reconcile_team_locks_on_eligibility_expansion,
    set_assistant_archived,
    sync_national_holidays,
    validate_pin,
    week_key_for_date,
)
from .theme import COLORS, clear_layout, get_doctor_style, popups_enabled, show_finalized_locked_info


def _make_pending_badge(confirmed: bool) -> tuple[str, str]:
    if confirmed:
        return (
            "已確認",
            f"background:{COLORS['success_soft']}; color:#065F46; font-size:8pt; font-weight:700; padding:1px 6px; border-radius:3px;",
        )
    return (
        "待確認",
        f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8pt; font-weight:700; padding:1px 6px; border-radius:3px;",
    )


class SettingsTab(QtWidgets.QWidget):
    """Tab 5: Edit Doctor Rules, Assistant Profiles, Pending Counting Rules & National Holidays."""

    def __init__(
        self,
        get_state: Callable[[], AppState],
        on_state_changed: Callable[[bool], None],
        get_state_dir: Optional[Callable[[], Path]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.on_state_changed = on_state_changed
        self.get_state_dir = get_state_dir
        self._doc_widgets: dict[str, dict] = {}
        self._asst_period_checks: dict[str, tuple[QtWidgets.QCheckBox, QtWidgets.QCheckBox, QtWidgets.QCheckBox]] = {}
        self._build_ui()

    @staticmethod
    def _scheduling_eligible_names(state: AppState) -> set[str]:
        return {a.name for a in state.active_assistants() if not getattr(a, "is_trainee", False)}

    def _commit_assistant_mutation(
        self,
        state: AppState,
        prev_eligible: set[str],
        mutated_names: list[str],
        *,
        snapshot: Optional[dict] = None,
        fields_only: Optional[dict[str, dict]] = None,
    ) -> bool:
        reconcile_team_locks_on_eligibility_expansion(state, prev_eligible)
        sd = self.get_state_dir() if self.get_state_dir is not None else getattr(self.window(), "state_dir", None)
        if sd is not None:
            try:
                if fields_only is not None:
                    patch_roster_authority(sd, state, updated_assistant_fields=fields_only)
                else:
                    updated = {n: state.assistants[n] for n in mutated_names if n in state.assistants}
                    patch_roster_authority(sd, state, updated_assistants=updated)
            except Exception as exc:
                if snapshot is not None:
                    state.assistants = snapshot["assistants"]
                    state.assistant_cycle_locks = snapshot["assistant_cycle_locks"]
                    state.weekly_off_locks = snapshot["weekly_off_locks"]
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(
                        self,
                        "儲存名單失敗",
                        f"寫入共用名單權威檔失敗，已還原變更：{exc}",
                    )
                return False
        return True

    def _commit_leader_pin_mutation(self, state: AppState, new_pin: str, prev_pin: str) -> bool:
        sd = self.get_state_dir() if self.get_state_dir is not None else getattr(self.window(), "state_dir", None)
        if sd is not None:
            try:
                patch_roster_authority(sd, state, leader_pin=new_pin)
            except Exception as exc:
                state.leader_pin = prev_pin
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(
                        self,
                        "儲存密碼失敗",
                        f"寫入 Leader 密碼失敗，已還原原密碼：{exc}",
                    )
                return False
        return True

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
        self.sub_tabs.addTab(self.role_tab, "⚖️ 計次規則與國定假日")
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
        info_lbl = QtWidgets.QLabel("修改醫師預設規則後可套用至本月未客製診次，並可由 Maggie 確認轉為正式規則。")
        info_lbl.setWordWrap(True)
        info_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum)
        bar.addWidget(info_lbl, 1)
        confirm_btn = QtWidgets.QPushButton("✅ 確認正式規則（移除試排標記）")
        confirm_btn.setObjectName("SuccessBtn")
        confirm_btn.clicked.connect(self._confirm_formal)
        bar.addWidget(confirm_btn)
        lay.addLayout(bar)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        self.doc_body = QtWidgets.QWidget()
        self.doc_body.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.doc_lay = QtWidgets.QVBoxLayout(self.doc_body)
        self.doc_lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.doc_lay.setSpacing(10)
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
            disp_name = format_doctor_display(code, rule.name)
            req_summary = format_clinic_staff_requirement(
                rule.min_staff, rule.desired_staff, rule.designated_min_count, code
            )
            grp = QtWidgets.QGroupBox(f"{disp_name} — {req_summary} {status_tag}".strip())
            grp.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
            )
            gl = QtWidgets.QVBoxLayout(grp)
            gl.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
            gl.setSpacing(6)

            # Visual staff requirement & pairing summary badge strip
            badge_row = QtWidgets.QHBoxLayout()
            badge_row.setSpacing(6)
            req_badge = QtWidgets.QLabel(f"👥 {req_summary}")
            req_badge.setStyleSheet(
                f"background:{st['bg']}; color:{st['fg']}; border:1px solid {st['border']}; "
                "font-weight:700; padding:2px 8px; border-radius:4px;"
            )
            badge_row.addWidget(req_badge)
            if rule.designated_candidates and rule.designated_min_count > 0:
                des_lbl = QtWidgets.QLabel(
                    f"指定名單（至少 {rule.designated_min_count} 位）：{'、'.join(rule.designated_candidates)}"
                )
                des_lbl.setStyleSheet(f"color:{COLORS['text']}; font-weight:600;")
                badge_row.addWidget(des_lbl)
            elif rule.preferred_assistants:
                pref_lbl = QtWidgets.QLabel(f"搭班偏好（可替補）：{'、'.join(rule.preferred_assistants)}")
                pref_lbl.setObjectName("MutedText")
                badge_row.addWidget(pref_lbl)
            badge_row.addStretch(1)
            gl.addLayout(badge_row)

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
        if popups_enabled(self):
            QtWidgets.QMessageBox.information(
                self, "已套用", f"{format_doctor_display(code, rule.name)} 規則已更新並套用至本月未客製診次。"
            )

    def _confirm_formal(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法變更正式狀態。")
            return
        state.is_demo_data = False
        state.is_trial_demo_data = False
        for a in state.assistants.values():
            a.is_demo_profile = False
        self.on_state_changed(False)
        if popups_enabled(self):
            QtWidgets.QMessageBox.information(self, "已確認", "已切換為正式排班規則，頂部「試排資料」提示已移除。")

    # ------------------------------------------------------------------
    # Sub-tab 2: Assistants (ZERO Counter options)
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
        self.btn_leader_pin = QtWidgets.QPushButton("🔑 Leader 密碼")
        self.btn_leader_pin.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_leader_pin.clicked.connect(self._open_leader_pin_dialog)
        bar.addWidget(self.btn_leader_pin)
        bar.addStretch()
        self.save_asst_btn = QtWidgets.QPushButton("💾 存檔（儲存跟診早／午／晚設定）")
        self.save_asst_btn.setObjectName("SuccessBtn")
        self.save_asst_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.save_asst_btn.clicked.connect(lambda: self.save_assistant_periods(show_popup=True))
        bar.addWidget(self.save_asst_btn)
        lay.addLayout(bar)

        self.asst_table = QtWidgets.QTableWidget(0, 9)
        self.asst_table.setHorizontalHeaderLabels([
            "姓名",
            "狀態",
            "見習（不計人力）",
            "可跟醫師",
            "獨立跟診",
            "可跟診時段（早／午／晚）",
            "每週診數上限",
            "每日/每週工時上限",
            "待確認備註",
        ])
        hdr = self.asst_table.horizontalHeader()
        hdr.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(8, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.asst_table.verticalHeader().setVisible(False)
        self.asst_table.verticalHeader().setDefaultSectionSize(32)
        self.asst_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.asst_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.asst_table, 1)

    def _refresh_asst_tab(self) -> None:
        state = self.get_state()
        assts = state.visible_assistants()
        self._asst_period_checks.clear()
        for old_r in range(self.asst_table.rowCount()):
            old_w = self.asst_table.cellWidget(old_r, 5)
            if old_w is not None:
                self.asst_table.removeCellWidget(old_r, 5)
                old_w.hide()
                old_w.deleteLater()
        self.asst_table.clearContents()
        self.asst_table.setRowCount(0)
        self.asst_table.setRowCount(len(assts))
        for r, a in enumerate(assts):
            is_trainee = bool(getattr(a, "is_trainee", False))
            pending_note = str(getattr(a, "pending_note", "") or "")
            vals = {
                0: a.name,
                1: "啟用" if a.active else "停用",
                2: "是（見習／不計人力）" if is_trainee else "否",
                3: ",".join(format_doctor_display(c) for c in a.qualified_doctors),
                4: "是" if a.is_independent else "否(需搭配)",
                6: "見習不計" if is_trainee else f"{a.weekly_target_clinics} 診",
                7: f"{a.daily_max_hours:.1f}h / {a.weekly_max_hours:.1f}h",
                8: pending_note or "—",
            }
            for c, v in vals.items():
                it = QtWidgets.QTableWidgetItem(v)
                if c != 8:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if pending_note and c == 8:
                    it.setToolTip(pending_note)
                    it.setForeground(QtCore.Qt.GlobalColor.darkYellow)
                if is_trainee and c in (1, 2):
                    it.setForeground(QtCore.Qt.GlobalColor.darkMagenta)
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
        self.asst_table.setColumnWidth(8, max(180, self.asst_table.columnWidth(8)))

    def save_assistant_periods(self, show_popup: bool = False) -> None:
        """Persist inline 早/午/晚跟診 checkboxes for all visible assistants."""
        state = self.get_state()
        if state.finalized:
            if show_popup:
                show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改。")
            return
        import copy
        snap = {
            "assistants": copy.deepcopy(state.assistants),
            "assistant_cycle_locks": copy.deepcopy(state.assistant_cycle_locks),
            "weekly_off_locks": copy.deepcopy(state.weekly_off_locks),
        }
        prev_eligible = self._scheduling_eligible_names(state)
        fields_only: dict[str, dict] = {}
        for name, (cb_am, cb_pm, cb_eve) in self._asst_period_checks.items():
            asst = state.assistants.get(name)
            if asst is None:
                continue
            am_v = cb_am.isChecked()
            pm_v = cb_pm.isChecked()
            eve_v = cb_eve.isChecked()
            if (
                asst.can_morning != am_v
                or asst.can_afternoon != pm_v
                or asst.can_evening != eve_v
                or asst.is_demo_profile
            ):
                asst.can_morning = am_v
                asst.can_afternoon = pm_v
                asst.can_evening = eve_v
                asst.is_demo_profile = False
                fields_only[name] = {
                    "can_morning": am_v,
                    "can_afternoon": pm_v,
                    "can_evening": eve_v,
                    "is_demo_profile": False,
                }
        if fields_only and not self._commit_assistant_mutation(
            state,
            prev_eligible,
            list(fields_only.keys()),
            snapshot=snap,
            fields_only=fields_only,
        ):
            return
        self.on_state_changed(False)
        if show_popup and popups_enabled(self):
            QtWidgets.QMessageBox.information(self, "已存檔", "已儲存所有助理的「早／午／晚」跟診時段設定。")

    def _selected_asst_name(self) -> str | None:
        row = self.asst_table.currentRow()
        if row < 0:
            return None
        it = self.asst_table.item(row, 0)
        return it.text() if it else None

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
            import copy
            snap = {
                "assistants": copy.deepcopy(state.assistants),
                "assistant_cycle_locks": copy.deepcopy(state.assistant_cycle_locks),
                "weekly_off_locks": copy.deepcopy(state.weekly_off_locks),
            }
            prev_eligible = self._scheduling_eligible_names(state)
            a.active = not a.active
            if self._commit_assistant_mutation(
                state,
                prev_eligible,
                [name],
                snapshot=snap,
                fields_only={name: {"active": a.active}},
            ):
                self.on_state_changed(False)
            else:
                self._refresh_asst_tab()

    def _open_asst_dialog(self, asst: Assistant | None) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法新增或編輯助理設定。")
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("新增助理" if asst is None else f"編輯助理 — {asst.name}")
        dlg.resize(440, 410)
        lay = QtWidgets.QVBoxLayout(dlg)
        form = QtWidgets.QFormLayout()

        name_ed = QtWidgets.QLineEdit(asst.name if asst else "")
        name_ed.setEnabled(asst is None)
        active_cb = QtWidgets.QCheckBox("啟用")
        active_cb.setChecked(asst.active if asst else True)
        trainee_cb = QtWidgets.QCheckBox("見習（不計入跟診人力，預設不自動排班）")
        trainee_cb.setChecked(bool(getattr(asst, "is_trainee", False)) if asst else False)
        indep_cb = QtWidgets.QCheckBox("可獨立跟診")
        indep_cb.setChecked(asst.is_independent if asst else True)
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
        pending_note_ed = QtWidgets.QLineEdit(str(getattr(asst, "pending_note", "") or "") if asst else "")
        pending_note_ed.setPlaceholderText("例：週六不上班（待確認備註）")
        pin_ed = QtWidgets.QLineEdit(getattr(asst, "pin", DEFAULT_ASSISTANT_PIN) if asst else DEFAULT_ASSISTANT_PIN)
        pin_ed.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        pin_ed.setMaxLength(4)
        pin_ed.setValidator(QtGui.QRegularExpressionValidator(QtCore.QRegularExpression(r"^\d{0,4}$")))
        pin_ed.setPlaceholderText("4位數字（預設 0000）")

        pin_row = QtWidgets.QHBoxLayout()
        pin_row.setContentsMargins(0, 0, 0, 0)
        pin_row.setSpacing(6)
        pin_row.addWidget(pin_ed, 1)
        pin_reveal_cb = QtWidgets.QCheckBox("顯示")
        pin_reveal_cb.toggled.connect(
            lambda checked: pin_ed.setEchoMode(
                QtWidgets.QLineEdit.EchoMode.Normal if checked else QtWidgets.QLineEdit.EchoMode.Password
            )
        )
        pin_reset_btn = QtWidgets.QPushButton(f"重設 {DEFAULT_ASSISTANT_PIN}")
        pin_reset_btn.clicked.connect(lambda: pin_ed.setText(DEFAULT_ASSISTANT_PIN))
        pin_row.addWidget(pin_reveal_cb)
        pin_row.addWidget(pin_reset_btn)

        form.addRow("姓名：", name_ed)
        form.addRow("登入密碼（4位數字）：", pin_row)
        form.addRow("資格（例 K,C,N,I,P）：", quals_ed)
        form.addRow("每週診數上限（至多）：", tgt_sp)
        form.addRow("每日工時上限：", dmax_sp)
        form.addRow("每週工時上限：", wmax_sp)
        p_row = QtWidgets.QHBoxLayout()
        p_row.addWidget(am_cb)
        p_row.addWidget(pm_cb)
        p_row.addWidget(eve_cb)
        p_row.addStretch()
        form.addRow("可跟診時段：", p_row)
        form.addRow("待確認備註：", pending_note_ed)
        lay.addLayout(form)
        for cb in (active_cb, trainee_cb, indep_cb):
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
            try:
                pin_val = validate_pin(pin_ed.text().strip(), 4, "助理登入密碼")
            except ValueError as exc:
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(dlg, "密碼格式不符", str(exc))
                return
            quals = [x.strip() for x in quals_ed.text().split(",") if x.strip()]
            w_clinics = min(HARD_WEEKLY_CLINIC_CAP, tgt_sp.value())
            d_max_h = min(HARD_DAILY_MAX_HOURS, dmax_sp.value())
            w_max_h = min(HARD_WEEKLY_MAX_HOURS, wmax_sp.value())
            import copy
            snap = {
                "assistants": copy.deepcopy(state.assistants),
                "assistant_cycle_locks": copy.deepcopy(state.assistant_cycle_locks),
                "weekly_off_locks": copy.deepcopy(state.weekly_off_locks),
            }
            prev_eligible = self._scheduling_eligible_names(state)
            if asst is None:
                state.assistants[nm] = Assistant(
                    name=nm,
                    active=active_cb.isChecked(),
                    qualified_doctors=quals or default_docs,
                    is_independent=indep_cb.isChecked(),
                    can_counter=False,
                    can_duty=False,
                    can_morning=am_cb.isChecked(),
                    can_afternoon=pm_cb.isChecked(),
                    can_evening=eve_cb.isChecked(),
                    weekly_target_clinics=w_clinics,
                    daily_max_hours=d_max_h,
                    weekly_max_hours=w_max_h,
                    is_demo_profile=False,
                    is_trainee=trainee_cb.isChecked(),
                    pending_note=pending_note_ed.text().strip(),
                    pin=pin_val,
                )
            else:
                target_asst = cur_state.assistants.get(nm)
                if target_asst is None:
                    return
                target_asst.active = active_cb.isChecked()
                target_asst.qualified_doctors = quals or list(DOCTOR_ORDER)
                target_asst.is_independent = indep_cb.isChecked()
                target_asst.can_counter = False
                target_asst.can_duty = False
                target_asst.can_morning = am_cb.isChecked()
                target_asst.can_afternoon = pm_cb.isChecked()
                target_asst.can_evening = eve_cb.isChecked()
                target_asst.weekly_target_clinics = w_clinics
                target_asst.daily_max_hours = d_max_h
                target_asst.weekly_max_hours = w_max_h
                target_asst.is_demo_profile = False
                target_asst.is_trainee = trainee_cb.isChecked()
                target_asst.pending_note = pending_note_ed.text().strip()
                target_asst.pin = pin_val
            if not self._commit_assistant_mutation(state, prev_eligible, [nm], snapshot=snap):
                return
            dlg.accept()
            self.on_state_changed(False)

        ok.clicked.connect(save)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)
        dlg.exec()

    def _open_leader_pin_dialog(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改 Leader 密碼。")
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("修改排班 Leader 密碼（6 位數字）")
        dlg.resize(360, 170)
        lay = QtWidgets.QVBoxLayout(dlg)
        form = QtWidgets.QFormLayout()
        pin_ed = QtWidgets.QLineEdit(getattr(state, "leader_pin", DEFAULT_LEADER_PIN))
        pin_ed.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        pin_ed.setMaxLength(6)
        pin_ed.setValidator(QtGui.QRegularExpressionValidator(QtCore.QRegularExpression(r"^\d{0,6}$")))
        pin_ed.setPlaceholderText("請輸入 6 位數字（預設 000000）")
        pin_row = QtWidgets.QHBoxLayout()
        pin_row.setContentsMargins(0, 0, 0, 0)
        pin_row.setSpacing(6)
        pin_row.addWidget(pin_ed, 1)
        pin_reveal_cb = QtWidgets.QCheckBox("顯示")
        pin_reveal_cb.toggled.connect(
            lambda checked: pin_ed.setEchoMode(
                QtWidgets.QLineEdit.EchoMode.Normal if checked else QtWidgets.QLineEdit.EchoMode.Password
            )
        )
        pin_reset_btn = QtWidgets.QPushButton(f"重設 {DEFAULT_LEADER_PIN}")
        pin_reset_btn.clicked.connect(lambda: pin_ed.setText(DEFAULT_LEADER_PIN))
        pin_row.addWidget(pin_reveal_cb)
        pin_row.addWidget(pin_reset_btn)
        form.addRow("Leader 6 位數密碼：", pin_row)
        lay.addLayout(form)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel = QtWidgets.QPushButton("取消")
        cancel.clicked.connect(dlg.reject)
        ok = QtWidgets.QPushButton("儲存")
        ok.setObjectName("PrimaryBtn")

        def save_leader_pin() -> None:
            cur_state = self.get_state()
            if cur_state is not state or cur_state.finalized:
                show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改 Leader 密碼。")
                dlg.reject()
                return
            try:
                new_pin = validate_pin(pin_ed.text().strip(), 6, "Leader 密碼")
            except ValueError as exc:
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(dlg, "密碼格式不符", str(exc))
                return
            prev_pin = cur_state.leader_pin
            cur_state.leader_pin = new_pin
            if not self._commit_leader_pin_mutation(cur_state, new_pin, prev_pin):
                return
            dlg.accept()
            self.on_state_changed(False)
            if popups_enabled(self):
                QtWidgets.QMessageBox.information(self, "已儲存", "已更新排班 Leader 6 位數密碼。")

        ok.clicked.connect(save_leader_pin)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)
        dlg.exec()

    # ------------------------------------------------------------------
    # Sub-tab 3: Pending Counting Rules, National Holidays & Duty Role (ZERO Counter)
    # ------------------------------------------------------------------
    def _build_role_tab(self) -> None:
        outer = QtWidgets.QVBoxLayout(self.role_tab)
        outer.setContentsMargins(4, 4, 4, 4)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        body = QtWidgets.QWidget()
        body.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
        )
        lay = QtWidgets.QVBoxLayout(body)
        lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        lay.setSpacing(10)
        lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        # ---- Section A: Pending Counting Rules (Editable Trial Basis) ----
        cr_grp = QtWidgets.QGroupBox("⚖️ 尚待診所確認之計次規則（試算口徑，可編輯）")
        cr_lay = QtWidgets.QVBoxLayout(cr_grp)
        cr_lay.setSpacing(8)

        cr_note = QtWidgets.QLabel(
            "以下項目為目前試算口徑，正式班表定案前請由 Maggie 或 leader 確認。變更後請點「💾 儲存計次規則」並重新排班。"
        )
        cr_note.setWordWrap(True)
        cr_note.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; padding:6px 8px; "
            f"border:1px solid {COLORS['warning_border']}; border-radius:4px; font-weight:600;"
        )
        cr_lay.addWidget(cr_note)

        cr_grid = QtWidgets.QGridLayout()
        cr_grid.setSpacing(6)

        # Row 0: 16:30 handoff (Dr.I PM + Dr.K 16:30)
        self.cb_handoff_1630 = QtWidgets.QComboBox()
        self.cb_handoff_1630.addItem("計 2 診（分開計算）", "separate")
        self.cb_handoff_1630.addItem("計 1 診（合併計算，預設—助理不變）", "combined")
        self.badge_handoff_1630 = QtWidgets.QLabel("待確認")
        self.chk_handoff_1630_confirmed = QtWidgets.QCheckBox("診所已確認")
        self.chk_handoff_1630_confirmed.toggled.connect(self._update_counting_badges)
        cr_grid.addWidget(QtWidgets.QLabel("<b>16:30 交接（Dr.I 午＋Dr.K 16:30）：</b>"), 0, 0)
        cr_grid.addWidget(self.cb_handoff_1630, 0, 1)
        cr_grid.addWidget(self.badge_handoff_1630, 0, 2)
        cr_grid.addWidget(self.chk_handoff_1630_confirmed, 0, 3)

        # Row 1: Require min 1 clinic on available day
        self.cb_min_one_avail = QtWidgets.QComboBox()
        self.cb_min_one_avail.addItem("否（交由求解器整週分配）", False)
        self.cb_min_one_avail.addItem("是（無排假可排日至少排 1 診，預設）", True)
        self.badge_min_one_avail = QtWidgets.QLabel("待確認")
        self.chk_min_one_confirmed = QtWidgets.QCheckBox("診所已確認")
        self.chk_min_one_confirmed.toggled.connect(self._update_counting_badges)
        cr_grid.addWidget(QtWidgets.QLabel("<b>無排假可排日是否強制至少 1 診：</b>"), 1, 0)
        cr_grid.addWidget(self.cb_min_one_avail, 1, 1)
        cr_grid.addWidget(self.badge_min_one_avail, 1, 2)
        cr_grid.addWidget(self.chk_min_one_confirmed, 1, 3)

        cr_grid.setColumnStretch(1, 1)
        cr_lay.addLayout(cr_grid)

        # Surplus-11 Proviso (disabled by default; opt-in 4-week 48-clinic balance with hard cap 12)
        proviso_box = QtWidgets.QFrame()
        proviso_box.setStyleSheet(
            "QFrame { background:#F8FAFC; border:1px solid #CBD5E1; border-radius:4px; }"
        )
        pv_lay = QtWidgets.QHBoxLayout(proviso_box)
        pv_lay.setContentsMargins(8, 5, 8, 5)
        pv_lay.setSpacing(6)
        pv_badge = QtWidgets.QLabel("預設關閉")
        pv_badge.setStyleSheet(
            "background:#E2E8F0; color:#475569; font-size:8pt; font-weight:700; padding:1px 6px; border-radius:3px; border:none;"
        )
        self.chk_allow_surplus_11 = QtWidgets.QCheckBox(
            "人力過多週允許排 11 診但書（預設關閉：嚴格維持每週 12 診，可排日人力過剩時改由系統逐日提醒助理排特休）"
        )
        self.chk_allow_surplus_11.setChecked(False)
        self.chk_allow_surplus_11.setStyleSheet("color:#334155; font-weight:600; border:none; background:transparent;")
        self.chk_allow_surplus_11.toggled.connect(self._on_surplus_11_toggled)
        pv_lay.addWidget(pv_badge)
        pv_lay.addWidget(self.chk_allow_surplus_11, 1)
        cr_lay.addWidget(proviso_box)

        # Pending confirmation checklist items (Holiday policy & Whole-week leave exception)
        pol_box = QtWidgets.QFrame()
        pol_box.setObjectName("SubCard")
        pol_lay = QtWidgets.QVBoxLayout(pol_box)
        pol_lay.setContentsMargins(8, 6, 8, 6)
        pol_lay.setSpacing(4)
        pol_lay.addWidget(QtWidgets.QLabel("<b>國定假日開診／休診與同日假別、整週請假例外備註（待確認清單）：</b>"))

        r_hol_pol = QtWidgets.QHBoxLayout()
        self.badge_hol_pol = QtWidgets.QLabel("待確認")
        self.chk_holiday_policy_confirmed = QtWidgets.QCheckBox(
            "國定假日當天開診／休診原則，以及國定假日與排休／特休同日之登記方式（交由 leader 確認）"
        )
        self.chk_holiday_policy_confirmed.toggled.connect(self._update_counting_badges)
        r_hol_pol.addWidget(self.badge_hol_pol)
        r_hol_pol.addWidget(self.chk_holiday_policy_confirmed, 1)
        pol_lay.addLayout(r_hol_pol)

        r_ww_pol = QtWidgets.QHBoxLayout()
        self.badge_ww_pol = QtWidgets.QLabel("待確認")
        self.chk_whole_week_leave_confirmed = QtWidgets.QCheckBox(
            "整週請假（例：週一～週六 6 天全請特休應排 0 診）或特殊出勤條件之例外處理（交由 leader 確認）"
        )
        self.chk_whole_week_leave_confirmed.toggled.connect(self._update_counting_badges)
        r_ww_pol.addWidget(self.badge_ww_pol)
        r_ww_pol.addWidget(self.chk_whole_week_leave_confirmed, 1)
        pol_lay.addLayout(r_ww_pol)
        cr_lay.addWidget(pol_box)

        cr_btn_row = QtWidgets.QHBoxLayout()
        cr_btn_row.addStretch(1)
        self.btn_save_counting_rules = QtWidgets.QPushButton("💾 儲存計次規則設定")
        self.btn_save_counting_rules.setObjectName("PrimaryBtn")
        self.btn_save_counting_rules.clicked.connect(lambda: self.save_counting_rules(show_popup=True))
        cr_btn_row.addWidget(self.btn_save_counting_rules)
        cr_lay.addLayout(cr_btn_row)
        lay.addWidget(cr_grp)

        # ---- Section B: National Holiday Management ----
        hol_grp = QtWidgets.QGroupBox("🎌 國定假日管理（每週折抵 2 診，同週多國假上限僅折抵一次）")
        hg_outer = QtWidgets.QVBoxLayout(hol_grp)
        hg_outer.setSpacing(6)
        hol_rule_lbl = QtWidgets.QLabel(
            "規則說明：由 leader 標記國定假日後，該週（週日～週六）所有助理各折抵 2 診；"
            "同一週若有多個國定假日仍只折抵一次（上限 2 診）。當日是否開診或休診依診所行事曆設定。"
        )
        hol_rule_lbl.setWordWrap(True)
        hol_rule_lbl.setObjectName("MutedText")
        hg_outer.addWidget(hol_rule_lbl)

        hg_lay = QtWidgets.QHBoxLayout()
        self.hol_status_lbl = QtWidgets.QLabel("")
        self.hol_status_lbl.setWordWrap(True)
        hg_lay.addWidget(self.hol_status_lbl, 1)
        hol_btn = QtWidgets.QPushButton("🎌 編輯國定假日日期")
        hol_btn.setObjectName("PrimaryBtn")
        hol_btn.clicked.connect(self._open_holiday_dialog)
        hg_lay.addWidget(hol_btn)
        hg_outer.addLayout(hg_lay)
        lay.addWidget(hol_grp)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

    def _update_counting_badges(self) -> None:
        pairs = [
            (self.badge_handoff_1630, self.chk_handoff_1630_confirmed.isChecked()),
            (self.badge_min_one_avail, self.chk_min_one_confirmed.isChecked()),
            (self.badge_hol_pol, self.chk_holiday_policy_confirmed.isChecked()),
            (self.badge_ww_pol, self.chk_whole_week_leave_confirmed.isChecked()),
        ]
        for badge, confirmed in pairs:
            txt, style = _make_pending_badge(confirmed)
            badge.setText(txt)
            badge.setStyleSheet(style)

    def _on_surplus_11_toggled(self, checked: bool) -> None:
        state = self.get_state()
        if state.finalized:
            self.chk_allow_surplus_11.blockSignals(True)
            self.chk_allow_surplus_11.setChecked(
                bool((state.counting_rules or {}).get("allow_surplus_11_proviso", False))
            )
            self.chk_allow_surplus_11.blockSignals(False)
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改計次規則。")
            return
        cr = dict(default_counting_rules())
        if isinstance(state.counting_rules, dict):
            cr.update(state.counting_rules)
        cr["allow_surplus_11_proviso"] = bool(checked)
        state.counting_rules = cr
        self.on_state_changed(False)

    def save_counting_rules(self, show_popup: bool = False) -> None:
        state = self.get_state()
        if state.finalized:
            if show_popup:
                show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改計次規則。")
            return
        cr = dict(default_counting_rules())
        if isinstance(state.counting_rules, dict):
            cr.update(state.counting_rules)
        cr["handoff_1630_count_mode"] = str(self.cb_handoff_1630.currentData() or "combined")
        cr["handoff_1630_confirmed"] = bool(self.chk_handoff_1630_confirmed.isChecked())
        cr["duty_counts_as_clinic"] = False
        cr["duty_counts_as_clinic_confirmed"] = True
        cr["require_min_one_clinic_on_available_day"] = bool(self.cb_min_one_avail.currentData())
        cr["require_min_one_clinic_on_available_day_confirmed"] = bool(self.chk_min_one_confirmed.isChecked())
        cr["holiday_open_policy_confirmed"] = bool(self.chk_holiday_policy_confirmed.isChecked())
        cr["whole_week_leave_policy_confirmed"] = bool(self.chk_whole_week_leave_confirmed.isChecked())
        cr["allow_surplus_11_proviso"] = bool(self.chk_allow_surplus_11.isChecked())
        state.counting_rules = cr
        self.on_state_changed(False)
        if show_popup and popups_enabled(self):
            QtWidgets.QMessageBox.information(self, "已儲存", "計次規則設定已更新，請重新執行排班以套用新口徑。")

    def _open_holiday_dialog(self) -> None:
        from .dialogs import HolidayManagerDialog

        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "此月份已定案鎖死，僅供查閱。")
            return
        HolidayManagerDialog(self, state, self.on_state_changed).exec()

    def _refresh_role_tab(self) -> None:
        state = self.get_state()

        # Refresh Counting Rules widgets from state.counting_rules
        cr = dict(default_counting_rules())
        if isinstance(state.counting_rules, dict):
            cr.update(state.counting_rules)

        self.cb_handoff_1630.blockSignals(True)
        idx_h = self.cb_handoff_1630.findData(cr.get("handoff_1630_count_mode", "combined"))
        self.cb_handoff_1630.setCurrentIndex(max(0, idx_h))
        self.cb_handoff_1630.blockSignals(False)

        self.cb_min_one_avail.blockSignals(True)
        idx_m = self.cb_min_one_avail.findData(bool(cr.get("require_min_one_clinic_on_available_day", True)))
        self.cb_min_one_avail.setCurrentIndex(max(0, idx_m))
        self.cb_min_one_avail.blockSignals(False)

        self.chk_allow_surplus_11.blockSignals(True)
        self.chk_allow_surplus_11.setChecked(bool(cr.get("allow_surplus_11_proviso", False)))
        self.chk_allow_surplus_11.blockSignals(False)

        for chk, key in [
            (self.chk_handoff_1630_confirmed, "handoff_1630_confirmed"),
            (self.chk_min_one_confirmed, "require_min_one_clinic_on_available_day_confirmed"),
            (self.chk_holiday_policy_confirmed, "holiday_open_policy_confirmed"),
            (self.chk_whole_week_leave_confirmed, "whole_week_leave_policy_confirmed"),
        ]:
            chk.blockSignals(True)
            chk.setChecked(bool(cr.get(key, False)))
            chk.blockSignals(False)
        self._update_counting_badges()

        # Refresh National Holidays summary (synced with state.national_holidays, grouped by Sun-Sat week)
        nat_hols = sync_national_holidays(state)
        window = self.window()
        if hasattr(window, "_active_cycle_week_keys"):
            weeks = set(window._active_cycle_week_keys())
            nat_hols = [d for d in nat_hols if week_key_for_date(d) in weeks]
        if nat_hols:
            by_wk: dict[str, list[str]] = {}
            for d_iso in nat_hols:
                wk = week_key_for_date(d_iso)
                d_obj = dt.date.fromisoformat(d_iso)
                lbl = state.holiday_dates.get(d_iso, "國定假日")
                by_wk.setdefault(wk, []).append(f"{d_obj.month}/{d_obj.day} {lbl}")
            wk_parts = [
                f"{format_week_label(wk, include_cycle=False)}（{'、'.join(items)} → 折抵 2 診）"
                for wk, items in sorted(by_wk.items())
            ]
            self.hol_status_lbl.setText("目前標記國定假日：" + " ｜ ".join(wk_parts))
        else:
            self.hol_status_lbl.setText("目前未標記國定假日 → 各週無國定假日折抵（各助理基準診數減去特休折抵）。")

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
        note.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum)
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
            vals = [dr.code, format_doctor_display(dr.code, dr.name), st_txt, f"{doc_counts.get(dr.code, 0)} 診"]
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
            total_lv = leave_counts.get(a.name, 0) + len(a.scheduled_off_dates) + len(a.annual_leave_dates)
            vals = [
                a.name,
                st_txt,
                "是" if a.is_independent else "否",
                f"{total_lv} 筆",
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
                f"確定要從本月刪除「{format_doctor_display(rule.code, rule.name)}」醫師檔與其本月門診嗎？\n（已定案的歷史月份記錄不受影響。）",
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
        import copy
        snap = {
            "assistants": copy.deepcopy(state.assistants),
            "assistant_cycle_locks": copy.deepcopy(state.assistant_cycle_locks),
            "weekly_off_locks": copy.deepcopy(state.weekly_off_locks),
        }
        prev_eligible = self._scheduling_eligible_names(state)
        set_assistant_archived(state, name, archived)
        if not archived:
            asst.active = True
        if not self._commit_assistant_mutation(
            state,
            prev_eligible,
            [name],
            snapshot=snap,
            fields_only={name: {"archived": asst.archived, "active": asst.active}},
        ):
            self._refresh_asst_tab()
            self._refresh_archive_tab()
            return False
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
