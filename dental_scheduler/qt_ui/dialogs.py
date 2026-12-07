"""Native Qt 6 Dialogs: Clinic Editor, Day Clinics, Create Future Months (1-3+), and Reset Confirmation."""

from __future__ import annotations

import copy
import datetime as dt
from typing import Callable, Optional

from PySide6 import QtCore, QtWidgets

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    HARD_HOLIDAY_WEEKLY_CLINIC_CAP,
    K_PM_START_PRESETS,
    PERIODS,
    PERIOD_LABELS,
    add_clinic_session,
    add_doctor_rule,
    add_months,
    confirm_date_closed,
    date_data_status,
    default_cycle_index_for_state,
    default_holidays_for_month,
    format_clinic_staff_requirement,
    format_doctor_display,
    format_week_label,
    hhmm_to_min,
    is_clinic_slot_allowed,
    normalize_doctor_code,
    pick_unique_doctor_color,
    set_clinic_cancelled,
    set_national_holiday,
    sync_national_holidays,
    week_dates_sun_sat,
    week_index_for_date,
    week_key_for_date,
    week_workdates_mon_sat,
    weekday_zh_for_date,
    weeks_in_cycle,
)
from dental_scheduler.models import cycle_date_range
from dental_scheduler.solver import ScheduleResult, check_manual_assignment, validate_locks
from .theme import (
    COLORS,
    ToggleSwitch,
    clear_layout,
    format_short_date,
    get_doctor_style,
    popups_enabled,
    show_finalized_locked_info,
)


class ClinicEditorDialog(QtWidgets.QDialog):
    """Add or edit a single clinic session with real-time manual lock conflict checking."""

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        state: AppState,
        result: Optional[ScheduleResult],
        on_saved: Callable[[bool], None],
        clinic: Optional[ClinicSession] = None,
        default_date: Optional[str] = None,
        default_period: Optional[str] = None,
    ):
        super().__init__(parent)
        self.state = state
        self.result = result
        self.on_saved = on_saved
        self.clinic = clinic
        self.is_new = clinic is None
        win = parent.window() if parent is not None else None
        if win is not None and hasattr(win, "get_active_cycle_index"):
            try:
                c_idx = max(1, int(win.get_active_cycle_index()))
            except Exception:
                c_idx = default_cycle_index_for_state(state)
        else:
            c_idx = default_cycle_index_for_state(state)
        days = [d for wk in weeks_in_cycle(c_idx) for d in week_workdates_mon_sat(wk)]
        self._available_dates = sorted(set(days) | ({clinic.date} if clinic is not None else set()))
        self.default_date = (
            default_date
            if (default_date and default_date in self._available_dates)
            else self._available_dates[0]
        )
        self.default_period = default_period if default_period in PERIODS else "AM"

        if self.is_new:
            title = "新增門診（加診）"
        else:
            doc_rule = state.doctor_rules.get(clinic.doctor_code)
            doc_disp = format_doctor_display(clinic.doctor_code, doc_rule.name if doc_rule else "")
            title = f"門診詳情與編輯 — {format_short_date(clinic.date)} {PERIOD_LABELS.get(clinic.period, clinic.period)} {doc_disp}"
        self.setWindowTitle(title)
        self.resize(740, 640)
        self._lock_checks: dict[str, QtWidgets.QCheckBox] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root_lay = QtWidgets.QVBoxLayout(self)
        root_lay.setContentsMargins(12, 12, 12, 12)
        root_lay.setSpacing(8)

        # Header
        hdr = QtWidgets.QFrame()
        hdr.setObjectName("Card")
        h_lay = QtWidgets.QHBoxLayout(hdr)
        h_lay.setContentsMargins(12, 8, 12, 8)
        t_lbl = QtWidgets.QLabel(
            "➕ 新增門診（加診）" if self.is_new else f"🩺 門診設定與人員鎖定 — {format_short_date(self.clinic.date)}"
        )
        t_lbl.setObjectName("SectionTitle")
        h_lay.addWidget(t_lbl)
        h_lay.addStretch()
        if not self.is_new and self.clinic is not None:
            rule = self.state.doctor_rules.get(self.clinic.doctor_code)
            st = get_doctor_style(self.clinic.doctor_code, rule.color if rule else None)
            doc_disp = format_doctor_display(self.clinic.doctor_code, rule.name if rule else "")
            pill = QtWidgets.QLabel(f" {doc_disp} ")
            pill.setStyleSheet(
                f"background:{st['bg']}; color:{st['fg']}; border:1px solid {st['border']}; "
                "font-weight:700; padding:3px 8px; border-radius:4px;"
            )
            h_lay.addWidget(pill)
        root_lay.addWidget(hdr)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        body_w = QtWidgets.QWidget()
        body = QtWidgets.QVBoxLayout(body_w)
        body.setSpacing(8)
        scroll.setWidget(body_w)
        root_lay.addWidget(scroll, 1)

        # Section 1: Basic Info & Times
        g1 = QtWidgets.QGroupBox("基本資訊與門診時間")
        g1_lay = QtWidgets.QVBoxLayout(g1)

        row0 = QtWidgets.QHBoxLayout()
        row0.addWidget(QtWidgets.QLabel("日期："))
        self.date_cb = QtWidgets.QComboBox()
        self.date_cb.addItems(self._available_dates)
        self.date_cb.setCurrentText(self.default_date if self.is_new else self.clinic.date)
        self.date_cb.setEnabled(self.is_new)
        self.date_cb.currentIndexChanged.connect(self._on_doc_or_period_changed)
        row0.addWidget(self.date_cb)

        row0.addWidget(QtWidgets.QLabel("醫師："))
        self.doc_cb = QtWidgets.QComboBox()
        active_codes = self.state.active_doctor_codes()
        if not self.is_new and self.clinic is not None and self.clinic.doctor_code not in active_codes:
            active_codes.append(self.clinic.doctor_code)
        for code in active_codes:
            rule = self.state.doctor_rules.get(code)
            self.doc_cb.addItem(format_doctor_display(code, rule.name if rule else ""), code)
        init_doc = (active_codes[0] if active_codes else "K") if self.is_new else self.clinic.doctor_code
        idx = self.doc_cb.findData(init_doc)
        if idx >= 0:
            self.doc_cb.setCurrentIndex(idx)
        self.doc_cb.setEnabled(self.is_new)
        self.doc_cb.currentIndexChanged.connect(self._on_doc_or_period_changed)
        row0.addWidget(self.doc_cb)

        row0.addWidget(QtWidgets.QLabel("時段："))
        self.period_cb = QtWidgets.QComboBox()
        period_names = {"AM": "早班", "PM": "午班", "EVE": "晚班"}
        for p in PERIODS:
            self.period_cb.addItem(f"{period_names[p]} ({p})", p)
        init_p = self.default_period if self.is_new else self.clinic.period
        pidx = self.period_cb.findData(init_p)
        if pidx >= 0:
            self.period_cb.setCurrentIndex(pidx)
        self.period_cb.setEnabled(self.is_new)
        self.period_cb.currentIndexChanged.connect(self._on_doc_or_period_changed)
        row0.addWidget(self.period_cb)
        row0.addStretch()
        g1_lay.addLayout(row0)

        row1 = QtWidgets.QHBoxLayout()
        row1.addWidget(QtWidgets.QLabel("開始時間："))
        self.start_edit = QtWidgets.QLineEdit()
        self.start_edit.setFixedWidth(70)
        self.start_edit.textChanged.connect(self._update_conflict_warning)
        row1.addWidget(self.start_edit)
        row1.addWidget(QtWidgets.QLabel("結束時間："))
        self.end_edit = QtWidgets.QLineEdit()
        self.end_edit.setFixedWidth(70)
        self.end_edit.textChanged.connect(self._update_conflict_warning)
        row1.addWidget(self.end_edit)

        row1.addWidget(QtWidgets.QLabel("  Dr.K 午班快選："))
        for preset in K_PM_START_PRESETS:
            b = QtWidgets.QPushButton(preset)
            b.setFixedWidth(52)
            b.clicked.connect(lambda _c=False, t=preset: self.start_edit.setText(t))
            row1.addWidget(b)
        row1.addStretch()
        g1_lay.addLayout(row1)

        row2 = QtWidgets.QHBoxLayout()
        self.high_load_cb = QtWidgets.QCheckBox("高負荷診次（🔥 Maggie 標記，求解優先平衡）")
        row2.addWidget(self.high_load_cb)
        row2.addWidget(QtWidgets.QLabel("備註："))
        self.note_edit = QtWidgets.QLineEdit()
        row2.addWidget(self.note_edit, 1)
        g1_lay.addLayout(row2)
        body.addWidget(g1)

        # Section 2: Staffing rules
        g2 = QtWidgets.QGroupBox("人力需求與指定名單")
        g2_lay = QtWidgets.QVBoxLayout(g2)

        self.staff_req_lbl = QtWidgets.QLabel("")
        self.staff_req_lbl.setWordWrap(True)
        self.staff_req_lbl.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:#1E3A8A; font-weight:700; "
            "padding:4px 8px; border-radius:4px;"
        )
        g2_lay.addWidget(self.staff_req_lbl)

        sp_row = QtWidgets.QHBoxLayout()
        self.min_spin = QtWidgets.QSpinBox()
        self.min_spin.setRange(0, 10)
        self.des_spin = QtWidgets.QSpinBox()
        self.des_spin.setRange(0, 10)
        self.indep_spin = QtWidgets.QSpinBox()
        self.indep_spin.setRange(0, 10)
        self.desig_min_spin = QtWidgets.QSpinBox()
        self.desig_min_spin.setRange(0, 10)
        self.extra_spin = QtWidgets.QSpinBox()
        self.extra_spin.setRange(0, 10)
        for sp in (self.min_spin, self.des_spin, self.desig_min_spin):
            sp.valueChanged.connect(self._update_staff_req_label)
        for lbl, sp in [
            ("最低人數：", self.min_spin),
            ("期望人數：", self.des_spin),
            ("獨立熟手至少：", self.indep_spin),
            ("指定名單至少：", self.desig_min_spin),
            ("額外支援：", self.extra_spin),
        ]:
            sp_row.addWidget(QtWidgets.QLabel(lbl))
            sp_row.addWidget(sp)
        sp_row.addStretch()
        g2_lay.addLayout(sp_row)

        cand_row = QtWidgets.QHBoxLayout()
        cand_row.addWidget(QtWidgets.QLabel("指定名單候選（逗號分隔）："))
        self.desig_cands_edit = QtWidgets.QLineEdit()
        cand_row.addWidget(self.desig_cands_edit, 1)
        cand_row.addWidget(QtWidgets.QLabel("常見搭班偏好："))
        self.pref_edit = QtWidgets.QLineEdit()
        cand_row.addWidget(self.pref_edit, 1)
        g2_lay.addLayout(cand_row)
        body.addWidget(g2)

        # Section 3: Assigned & Manual Lock
        g3 = QtWidgets.QGroupBox("指派與手動鎖定（重算時保留鎖定；即時檢查衝突）")
        g3_lay = QtWidgets.QVBoxLayout(g3)

        assigned = self.result.clinic_assignments.get(self.clinic.id, []) if (self.result and self.clinic) else []
        fmt_assigned = [
            f"{n}(見習)" if (n in self.state.assistants and getattr(self.state.assistants[n], "is_trainee", False)) else n
            for n in assigned
        ]
        info_txt = "目前求解分配：" + ("、".join(fmt_assigned) if fmt_assigned else "（尚未排班或無人員）")
        if self.result and self.clinic:
            gap = next((g for g in self.result.gaps if g.task_id == self.clinic.id), None)
            if gap:
                info_txt += f"  ｜  ⚠ {gap.summary}（{gap.reason}）"
        self.info_lbl = QtWidgets.QLabel(info_txt)
        self.info_lbl.setWordWrap(True)
        g3_lay.addWidget(self.info_lbl)

        grid_w = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(grid_w)
        grid.setContentsMargins(0, 4, 0, 4)
        locked_set = set(self.clinic.locked_assistants) if self.clinic else set()
        for i, a in enumerate(self.state.active_assistants()):
            tag = " (見習·不計人力)" if getattr(a, "is_trainee", False) else ("" if a.is_independent else " (非獨立)")
            cb = QtWidgets.QCheckBox(a.name + tag)
            cb.setChecked(a.name in locked_set)
            cb.stateChanged.connect(self._update_conflict_warning)
            self._lock_checks[a.name] = cb
            grid.addWidget(cb, i // 4, i % 4)
        g3_lay.addWidget(grid_w)

        self.conflict_lbl = QtWidgets.QLabel("")
        self.conflict_lbl.setWordWrap(True)
        self.conflict_lbl.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        g3_lay.addWidget(self.conflict_lbl)
        body.addWidget(g3)

        # Load values
        if self.is_new:
            self._on_doc_or_period_changed()
        else:
            c = self.clinic
            self.start_edit.setText(c.start_time)
            self.end_edit.setText(c.end_time)
            self.min_spin.setValue(c.min_staff)
            self.des_spin.setValue(c.desired_staff)
            self.indep_spin.setValue(c.min_independent)
            self.desig_min_spin.setValue(c.designated_min_count)
            self.extra_spin.setValue(c.extra_support)
            self.high_load_cb.setChecked(c.is_high_load)
            self.note_edit.setText(c.note)
            self.desig_cands_edit.setText(", ".join(c.designated_candidates))
            self.pref_edit.setText(", ".join(c.preferred_assistants))

        self._update_staff_req_label()
        self._update_conflict_warning()

        # Footer buttons
        btns = QtWidgets.QHBoxLayout()
        if not self.is_new and self.clinic is not None:
            slot_ok, slot_reason = is_clinic_slot_allowed(self.clinic.date, self.clinic.period)
            blocked_restore = bool(self.clinic.cancelled and not slot_ok)
            cancel_txt = (
                "🔒 固定休診不可復原"
                if blocked_restore
                else ("復原此診" if self.clinic.cancelled else "標記停診（取消此診）")
            )
            cancel_btn = QtWidgets.QPushButton(cancel_txt)
            cancel_btn.setObjectName("DangerBtn")
            cancel_btn.setEnabled((not self.state.finalized) and (not blocked_restore))
            if blocked_restore:
                cancel_btn.setToolTip(slot_reason)
            cancel_btn.clicked.connect(self._toggle_cancel)
            btns.addWidget(cancel_btn)
        btns.addStretch()

        close_btn = QtWidgets.QPushButton("取消")
        close_btn.clicked.connect(self.reject)
        btns.addWidget(close_btn)

        self.save_btn = QtWidgets.QPushButton("💾 儲存設定")
        self.save_btn.setObjectName("PrimaryBtn")
        self.save_btn.clicked.connect(lambda: self._save(False))
        btns.addWidget(self.save_btn)

        self.save_solve_btn = QtWidgets.QPushButton("⚡ 儲存並重算班表")
        self.save_solve_btn.setObjectName("SuccessBtn")
        self.save_solve_btn.clicked.connect(lambda: self._save(True))
        btns.addWidget(self.save_solve_btn)
        root_lay.addLayout(btns)
        self._sync_slot_lock()

    def _on_doc_or_period_changed(self) -> None:
        if not self.is_new:
            self._update_conflict_warning()
            return
        code = self.doc_cb.currentData()
        period = self.period_cb.currentData()
        date_str = self.date_cb.currentText()
        rule = self.state.doctor_rules.get(code)
        if rule is None:
            self._update_conflict_warning()
            return
        s_t, e_t = rule.get_period_times(date_str, period)
        self.start_edit.setText(s_t)
        self.end_edit.setText(e_t)
        self.min_spin.setValue(rule.min_staff)
        self.des_spin.setValue(rule.desired_staff)
        self.indep_spin.setValue(rule.min_independent)
        self.desig_min_spin.setValue(rule.designated_min_count)
        self.extra_spin.setValue(0)
        self.desig_cands_edit.setText(", ".join(rule.designated_candidates))
        self.pref_edit.setText(", ".join(rule.preferred_assistants))
        self._update_staff_req_label()
        self._update_conflict_warning()

    def _update_staff_req_label(self) -> None:
        if not hasattr(self, "staff_req_lbl"):
            return
        if self.des_spin.value() < self.min_spin.value():
            self.des_spin.blockSignals(True)
            self.des_spin.setValue(self.min_spin.value())
            self.des_spin.blockSignals(False)
        doc_code = (
            str(self.doc_cb.currentData() or "")
            if self.is_new
            else (self.clinic.doctor_code if self.clinic else "")
        )
        req_txt = format_clinic_staff_requirement(
            self.min_spin.value(),
            self.des_spin.value(),
            self.desig_min_spin.value(),
            doc_code,
        )
        self.staff_req_lbl.setText(f"本診配置標準：{req_txt}")

    def _get_adjacent_states(self) -> list[AppState]:
        cur: Optional[QtWidgets.QWidget] = self
        while cur is not None:
            fn = getattr(cur, "_adjacent_month_states", None)
            if callable(fn):
                return list(fn(self.state.year, self.state.month))
            cur = cur.parentWidget()
        return []

    def _build_candidate_validation(self) -> list[str]:
        s_t = self.start_edit.text().strip()
        e_t = self.end_edit.text().strip()
        try:
            if hhmm_to_min(e_t) <= hhmm_to_min(s_t):
                return ["結束時間必須晚於開始時間"]
        except Exception as exc:
            return [f"時間格式錯誤：{exc}"]

        date_str = self.date_cb.currentText() if self.is_new else self.clinic.date
        code = normalize_doctor_code(self.doc_cb.currentData()) if self.is_new else self.clinic.doctor_code
        period = self.period_cb.currentData() if self.is_new else self.clinic.period

        slot_ok, slot_reason = is_clinic_slot_allowed(date_str, period)
        if not slot_ok:
            return [slot_reason]

        locked = [name for name, cb in self._lock_checks.items() if cb.isChecked()]
        if not locked:
            return []

        desig_cands = [x.strip() for x in self.desig_cands_edit.text().split(",") if x.strip()]
        prefs = [x.strip() for x in self.pref_edit.text().split(",") if x.strip()]

        cand_state = copy.deepcopy(self.state)
        if self.is_new:
            cand_c = add_clinic_session(
                cand_state,
                date=date_str,
                period=period,
                doctor_code=code,
                start_time=s_t,
                end_time=e_t,
                extra_support=self.extra_spin.value(),
                is_high_load=self.high_load_cb.isChecked(),
                note=self.note_edit.text().strip() or "手動加診",
                custom_rule=True,
            )
        else:
            cand_c = cand_state.get_clinic(self.clinic.id)
            if cand_c is None:
                return ["找不到對應門診紀錄"]
            cand_c.start_time = s_t
            cand_c.end_time = e_t
            cand_c.extra_support = self.extra_spin.value()
            cand_c.is_high_load = self.high_load_cb.isChecked()
            cand_c.note = self.note_edit.text().strip()
            cand_c.custom_rule = True

        cand_c.min_staff = self.min_spin.value()
        cand_c.desired_staff = self.des_spin.value()
        cand_c.min_independent = self.indep_spin.value()
        cand_c.designated_candidates = desig_cands
        cand_c.designated_min_count = self.desig_min_spin.value()
        cand_c.preferred_assistants = prefs
        cand_c.locked_assistants = list(locked)

        adj = self._get_adjacent_states()
        cur_assignments: Optional[dict[str, list[str]]] = None
        if self.result is not None:
            cur_assignments = {
                k: list(v) for k, v in self.result.clinic_assignments.items()
            }

        msgs: list[str] = []
        seen: set[str] = set()
        for name in locked:
            reasons = check_manual_assignment(
                cand_state,
                cand_c.id,
                name,
                current_assignments=cur_assignments,
                adjacent_states=adj,
            )
            for r in reasons:
                line = f"• {name}：{r}"
                if line not in seen:
                    seen.add(line)
                    msgs.append(line)

        locked_set = set(locked)
        for cf in validate_locks(cand_state, adjacent_states=adj):
            if cf.task_id == cand_c.id or cf.assistant_name in locked_set:
                line = f"• {cf.assistant_name}：{cf.reason}"
                if line not in seen:
                    seen.add(line)
                    msgs.append(line)

        return msgs

    def _sync_slot_lock(self) -> tuple[bool, str]:
        date_str = self.date_cb.currentText() if self.is_new else self.clinic.date
        period = self.period_cb.currentData() if self.is_new else self.clinic.period
        slot_ok, slot_reason = is_clinic_slot_allowed(date_str, str(period or ""))
        if hasattr(self, "save_btn") and hasattr(self, "save_solve_btn"):
            can_save = slot_ok and (not self.state.finalized)
            self.save_btn.setEnabled(can_save)
            self.save_solve_btn.setEnabled(can_save)
            tip = (
                slot_reason
                if not slot_ok
                else ("本月班表已定案鎖死，無法儲存門診修改。" if self.state.finalized else "")
            )
            self.save_btn.setToolTip(tip)
            self.save_solve_btn.setToolTip(tip)
        return (slot_ok, slot_reason)

    def _update_conflict_warning(self) -> None:
        self._sync_slot_lock()
        if not hasattr(self, "conflict_lbl"):
            return
        msgs = self._build_candidate_validation()
        self.conflict_lbl.setText("⚠ 手動鎖定／排診衝突警示：\n" + "\n".join(msgs) if msgs else "")

    def _toggle_cancel(self) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法停診／恢復。")
            return
        if self.clinic is None:
            return
        try:
            set_clinic_cancelled(self.state, self.clinic, not self.clinic.cancelled)
        except ValueError as exc:
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "禁止復原門診", str(exc))
            return
        self.accept()
        self.on_saved(True)

    def _save(self, should_resolve: bool) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法儲存門診修改。")
            self.reject()
            return
        s_t = self.start_edit.text().strip()
        e_t = self.end_edit.text().strip()
        try:
            if hhmm_to_min(e_t) <= hhmm_to_min(s_t):
                raise ValueError("結束時間必須晚於開始時間")
        except Exception as exc:
            if popups_enabled(self):
                QtWidgets.QMessageBox.critical(self, "時間格式錯誤", f"請輸入正確 HH:MM 時間：{exc}")
            return

        validation_errors = self._build_candidate_validation()
        if validation_errors:
            self._update_conflict_warning()
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(
                    self,
                    "無法儲存門診／鎖定衝突",
                    "以下設定存在規範或排班衝突，已阻止寫入：\n\n" + "\n".join(validation_errors),
                )
            return

        desig_cands = [x.strip() for x in self.desig_cands_edit.text().split(",") if x.strip()]
        prefs = [x.strip() for x in self.pref_edit.text().split(",") if x.strip()]
        locked = [name for name, cb in self._lock_checks.items() if cb.isChecked()]

        if self.is_new:
            date_str = self.date_cb.currentText()
            code = self.doc_cb.currentData()
            period = self.period_cb.currentData()
            c = add_clinic_session(
                self.state,
                date=date_str,
                period=period,
                doctor_code=normalize_doctor_code(code),
                start_time=s_t,
                end_time=e_t,
                extra_support=self.extra_spin.value(),
                is_high_load=self.high_load_cb.isChecked(),
                note=self.note_edit.text().strip() or "手動加診",
                custom_rule=True,
            )
            c.min_staff = self.min_spin.value()
            c.desired_staff = self.des_spin.value()
            c.min_independent = self.indep_spin.value()
            c.designated_candidates = desig_cands
            c.designated_min_count = self.desig_min_spin.value()
            c.preferred_assistants = prefs
            c.locked_assistants = locked
            confirm_date_closed(self.state, date_str, False)
        else:
            c = self.clinic
            assert c is not None
            c.start_time = s_t
            c.end_time = e_t
            c.min_staff = self.min_spin.value()
            c.desired_staff = self.des_spin.value()
            c.min_independent = self.indep_spin.value()
            c.designated_candidates = desig_cands
            c.designated_min_count = self.desig_min_spin.value()
            c.preferred_assistants = prefs
            c.extra_support = self.extra_spin.value()
            c.is_high_load = self.high_load_cb.isChecked()
            c.note = self.note_edit.text().strip()
            c.locked_assistants = locked
            c.custom_rule = True
            if not c.cancelled:
                confirm_date_closed(self.state, c.date, False)

        self.accept()
        self.on_saved(should_resolve)


class DayClinicsDialog(QtWidgets.QDialog):
    """Manage all clinics on a single date grouped by 早班/午班/晚班, day status, and national holiday."""

    data_changed = QtCore.Signal(bool)

    _PERIOD_TITLES = {"AM": "早班", "PM": "午班", "EVE": "晚班"}

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        date_str: str,
        state: AppState,
        result: Optional[ScheduleResult],
        on_changed: Callable[[bool], None],
    ):
        super().__init__(parent)
        self.date_str = date_str
        self.state = state
        self.result = result
        self.on_changed = on_changed

        self.setWindowTitle(f"單日門診管理 — {format_short_date(date_str)}")
        self.resize(700, 560)
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        # Header
        hdr = QtWidgets.QHBoxLayout()
        wk_lbl = format_week_label(week_key_for_date(self.date_str))
        t_lbl = QtWidgets.QLabel(f"📅 {format_short_date(self.date_str)}  ·  {wk_lbl}")
        t_lbl.setObjectName("SectionTitle")
        hdr.addWidget(t_lbl)
        hdr.addStretch()
        day_is_sunday = dt.date.fromisoformat(self.date_str).weekday() == 6
        self.btn_add_clinic = QtWidgets.QPushButton(
            "🔒 週日固定休診" if day_is_sunday else "➕ 本日新增門診（加診）"
        )
        self.btn_add_clinic.setObjectName("PrimaryBtn")
        self.btn_add_clinic.setEnabled((not self.state.finalized) and (not day_is_sunday))
        if day_is_sunday:
            self.btn_add_clinic.setToolTip(f"{self.date_str}（週日）為診所固定休診日，不開放門診")
        self.btn_add_clinic.clicked.connect(lambda: self._add_clinic(None))
        hdr.addWidget(self.btn_add_clinic)
        lay.addLayout(hdr)

        # Day-level Leader controls: Data Status + National Holiday
        ctrl_card = QtWidgets.QFrame()
        ctrl_card.setObjectName("SubCard")
        c_lay = QtWidgets.QVBoxLayout(ctrl_card)
        c_lay.setContentsMargins(10, 8, 10, 8)
        c_lay.setSpacing(6)

        status_row = QtWidgets.QHBoxLayout()
        status_row.setSpacing(6)
        status_row.addWidget(QtWidgets.QLabel("資料狀態："))
        self.status_badge = QtWidgets.QLabel("")
        status_row.addWidget(self.status_badge)
        status_row.addStretch()

        self.btn_mark_confirmed_closed = QtWidgets.QPushButton("標記已確認無診")
        self.btn_mark_confirmed_closed.clicked.connect(self._mark_confirmed_closed)
        status_row.addWidget(self.btn_mark_confirmed_closed)

        self.btn_mark_unprovided = QtWidgets.QPushButton("標記資料未提供")
        self.btn_mark_unprovided.clicked.connect(self._mark_unprovided)
        status_row.addWidget(self.btn_mark_unprovided)
        c_lay.addLayout(status_row)

        hol_row = QtWidgets.QHBoxLayout()
        hol_row.setSpacing(6)
        self.holiday_checkbox = QtWidgets.QCheckBox("國定假日（Leader 設定：當週全員折抵 2 診，每週至多折抵 1 次）")
        self.holiday_checkbox.setEnabled(not self.state.finalized)
        self.holiday_checkbox.toggled.connect(self._on_holiday_toggled)
        hol_row.addWidget(self.holiday_checkbox)

        self.holiday_name_edit = QtWidgets.QLineEdit()
        self.holiday_name_edit.setPlaceholderText("假日名稱（如元旦、端午）")
        self.holiday_name_edit.setFixedWidth(150)
        self.holiday_name_edit.setEnabled(not self.state.finalized)
        hol_row.addWidget(self.holiday_name_edit)

        self.btn_apply_holiday = QtWidgets.QPushButton("套用名稱")
        self.btn_apply_holiday.setEnabled(not self.state.finalized)
        self.btn_apply_holiday.clicked.connect(self._apply_holiday_name)
        hol_row.addWidget(self.btn_apply_holiday)
        c_lay.addLayout(hol_row)
        lay.addWidget(ctrl_card)

        self.list_scroll = QtWidgets.QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_body = QtWidgets.QWidget()
        self.list_lay = QtWidgets.QVBoxLayout(self.list_body)
        self.list_lay.setContentsMargins(2, 2, 2, 2)
        self.list_lay.setSpacing(8)
        self.list_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.list_scroll.setWidget(self.list_body)
        lay.addWidget(self.list_scroll, 1)

        self._sync_day_controls()
        self._render_list()

        close_row = QtWidgets.QHBoxLayout()
        close_row.addStretch()
        close_btn = QtWidgets.QPushButton("關閉")
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        lay.addLayout(close_row)

    def _emit_changed(self, should_resolve: bool = False) -> None:
        self.on_changed(should_resolve)
        self.data_changed.emit(should_resolve)

    def _sync_day_controls(self) -> None:
        status = date_data_status(self.state, self.date_str)
        has_active = status == "has_clinics"
        if status == "has_clinics":
            txt, bg, fg = "有開診", COLORS["success_soft"], "#065F46"
        elif status == "sunday_closed":
            txt, bg, fg = "🔒 週日固定休診", "#E2E8F0", "#475569"
        elif status == "confirmed_closed":
            txt, bg, fg = "已確認無診（/）", "#E2E8F0", "#334155"
        else:
            txt, bg, fg = "待確認（資料未提供）", COLORS["warning_soft"], "#92400E"
        self.status_badge.setText(txt)
        self.status_badge.setStyleSheet(
            f"background:{bg}; color:{fg}; font-weight:700; padding:2px 8px; border-radius:4px;"
        )

        can_toggle_status = (not self.state.finalized) and (not has_active) and (status != "sunday_closed")
        self.btn_mark_confirmed_closed.setEnabled(can_toggle_status and status != "confirmed_closed")
        self.btn_mark_unprovided.setEnabled(can_toggle_status and status != "unprovided")
        if status == "sunday_closed":
            tip = "週日為診所固定休診日，已鎖定不可變更"
            self.btn_mark_confirmed_closed.setToolTip(tip)
            self.btn_mark_unprovided.setToolTip(tip)
        elif has_active:
            tip = "當日已有開診門診；如需改為無診，請先將門診標記停診。"
            self.btn_mark_confirmed_closed.setToolTip(tip)
            self.btn_mark_unprovided.setToolTip(tip)
        else:
            self.btn_mark_confirmed_closed.setToolTip("標記此日為已確認休診（週表顯示 /）")
            self.btn_mark_unprovided.setToolTip("標記此日為資料未提供（顯示「待確認」）")

        sync_national_holidays(self.state)
        is_hol = self.date_str in self.state.national_holidays
        self.holiday_checkbox.blockSignals(True)
        self.holiday_checkbox.setChecked(is_hol)
        self.holiday_checkbox.blockSignals(False)
        self.holiday_name_edit.setText(self.state.holiday_dates.get(self.date_str, ""))
        self.holiday_name_edit.setEnabled((not self.state.finalized) and is_hol)
        self.btn_apply_holiday.setEnabled((not self.state.finalized) and is_hol)

    def _mark_confirmed_closed(self) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self)
            return
        confirm_date_closed(self.state, self.date_str, True)
        self._sync_day_controls()
        self._render_list()
        self._emit_changed(False)

    def _mark_unprovided(self) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self)
            return
        confirm_date_closed(self.state, self.date_str, False)
        if self.date_str not in self.state.pending_dates:
            self.state.pending_dates.append(self.date_str)
            self.state.pending_dates.sort()
        self._sync_day_controls()
        self._render_list()
        self._emit_changed(False)

    def _on_holiday_toggled(self, checked: bool) -> None:
        if self.state.finalized:
            self._sync_day_controls()
            return
        name = self.holiday_name_edit.text().strip()
        set_national_holiday(self.state, self.date_str, checked, label=name)
        self._sync_day_controls()
        self._emit_changed(False)

    def _apply_holiday_name(self) -> None:
        if self.state.finalized:
            return
        if self.holiday_checkbox.isChecked():
            set_national_holiday(
                self.state,
                self.date_str,
                True,
                label=self.holiday_name_edit.text().strip() or "國定假日",
            )
            self._sync_day_controls()
            self._emit_changed(False)

    def _render_list(self) -> None:
        clear_layout(self.list_lay)
        self._period_add_btns: dict[str, QtWidgets.QPushButton] = {}
        doc_rank = {code: i for i, code in enumerate(DOCTOR_ORDER)}
        day_status = date_data_status(self.state, self.date_str)
        day_clinics = [c for c in self.state.clinics if c.date == self.date_str]

        for period in PERIODS:
            group = QtWidgets.QFrame()
            group.setObjectName("Card")
            g_lay = QtWidgets.QVBoxLayout(group)
            g_lay.setContentsMargins(10, 8, 10, 8)
            g_lay.setSpacing(6)

            p_hdr = QtWidgets.QHBoxLayout()
            p_title = QtWidgets.QLabel(f"【{self._PERIOD_TITLES[period]}】")
            p_title.setObjectName("SectionTitle")
            p_hdr.addWidget(p_title)
            p_hdr.addStretch()

            slot_ok, slot_reason = is_clinic_slot_allowed(self.date_str, period)
            p_add = QtWidgets.QPushButton(
                f"➕ 新增{self._PERIOD_TITLES[period]}"
                if slot_ok
                else f"🔒 {self._PERIOD_TITLES[period]}固定休"
            )
            p_add.setEnabled((not self.state.finalized) and slot_ok)
            if not slot_ok:
                p_add.setToolTip(slot_reason)
            p_add.clicked.connect(lambda _ch=False, pr=period: self._add_clinic(pr))
            self._period_add_btns[period] = p_add
            p_hdr.addWidget(p_add)
            g_lay.addLayout(p_hdr)

            p_clinics = sorted(
                [c for c in day_clinics if c.period == period],
                key=lambda x: (x.cancelled, doc_rank.get(x.doctor_code, 99), x.doctor_code, x.start_time),
            )
            if not p_clinics:
                if not slot_ok:
                    lbl = QtWidgets.QLabel(f"🔒 {slot_reason}")
                    lbl.setStyleSheet(
                        "background:#F1F5F9; color:#475569; font-weight:700; padding:4px 6px; border-radius:4px;"
                    )
                    g_lay.addWidget(lbl)
                else:
                    empty_txt = (
                        "待確認（資料未提供）"
                        if day_status == "unprovided"
                        else "/（本時段無診）"
                    )
                    lbl = QtWidgets.QLabel(empty_txt)
                    lbl.setObjectName("MutedText")
                    lbl.setStyleSheet(
                        f"color:{'#92400E' if day_status == 'unprovided' else COLORS['text_subtle']}; "
                        "padding:4px 6px;"
                    )
                    g_lay.addWidget(lbl)
            else:
                for c in p_clinics:
                    doc_rule = self.state.doctor_rules.get(c.doctor_code)
                    st = get_doctor_style(c.doctor_code, doc_rule.color if doc_rule else None)
                    card = QtWidgets.QFrame()
                    bg = "#F1F5F9" if c.cancelled else st["bg"]
                    border = "#CBD5E1" if c.cancelled else st["border"]
                    card.setStyleSheet(
                        f"QFrame {{ background:{bg}; border:1px solid {border}; border-radius:4px; }}"
                    )
                    row = QtWidgets.QHBoxLayout(card)
                    row.setContentsMargins(8, 5, 8, 5)
                    row.setSpacing(6)

                    doc_disp = format_doctor_display(c.doctor_code, doc_rule.name if doc_rule else "")
                    pill = QtWidgets.QLabel(f" {doc_disp} ")
                    pill.setStyleSheet(
                        f"background:{'#94A3B8' if c.cancelled else st['solid_bg']}; "
                        f"color:{'#FFFFFF' if c.cancelled else st['solid_fg']}; "
                        "font-weight:700; padding:2px 6px; border-radius:3px; border:none;"
                    )
                    row.addWidget(pill)

                    def_start, def_end = DEFAULT_PERIOD_TIMES[period]
                    is_special_time = (c.start_time != def_start) or (c.end_time != def_end)
                    time_txt = f"{c.start_time}–{c.end_time}" + (" ★特殊時間" if is_special_time else "")
                    req_txt = format_clinic_staff_requirement(
                        c.min_staff, c.desired_staff, c.designated_min_count, c.doctor_code
                    )
                    assigned = self.result.clinic_assignments.get(c.id, []) if self.result else []
                    fmt_assigned = [
                        f"{n}(見習)"
                        if (n in self.state.assistants and getattr(self.state.assistants[n], "is_trainee", False))
                        else n
                        for n in assigned
                    ]
                    gap = next((g for g in self.result.gaps if g.task_id == c.id), None) if self.result else None
                    if c.cancelled:
                        status_txt = "【已停診】"
                    else:
                        parts_st = [req_txt]
                        if fmt_assigned:
                            parts_st.append(f"已排：{', '.join(fmt_assigned)}")
                        if gap:
                            parts_st.append(f"⚠ {gap.summary}")
                        status_txt = " ｜ ".join(parts_st)
                    info = QtWidgets.QLabel(f"{time_txt} ｜ {status_txt}")
                    info.setWordWrap(True)
                    info.setStyleSheet(
                        f"border:none; background:transparent; "
                        f"color:{'#64748B' if c.cancelled else st['fg']}; "
                        f"font-weight:{'700' if is_special_time and not c.cancelled else '500'};"
                    )
                    row.addWidget(info, 1)

                    # Inline quick start & end time edit (supports 16:30 handoff & single-day exceptions)
                    start_ed = QtWidgets.QLineEdit(c.start_time)
                    start_ed.setFixedWidth(50)
                    start_ed.setToolTip("開始時間（例如 16:30）")
                    start_ed.setEnabled((not self.state.finalized) and (not c.cancelled))
                    row.addWidget(start_ed)

                    dash_lbl = QtWidgets.QLabel("–")
                    dash_lbl.setStyleSheet("border:none; background:transparent;")
                    row.addWidget(dash_lbl)

                    end_ed = QtWidgets.QLineEdit(c.end_time)
                    end_ed.setFixedWidth(50)
                    end_ed.setToolTip("結束時間（例如 16:30）")
                    end_ed.setEnabled((not self.state.finalized) and (not c.cancelled))
                    row.addWidget(end_ed)

                    btn_time = QtWidgets.QPushButton("改時間")
                    btn_time.setEnabled((not self.state.finalized) and (not c.cancelled))
                    btn_time.clicked.connect(
                        lambda _ch=False, cl=c, sed=start_ed, eed=end_ed: self._quick_update_times(
                            cl, sed.text(), eed.text()
                        )
                    )
                    row.addWidget(btn_time)

                    blocked_restore = bool(c.cancelled and not slot_ok)
                    btn_cancel = QtWidgets.QPushButton(
                        "🔒 不可復原" if blocked_restore else ("復原" if c.cancelled else "停診")
                    )
                    btn_cancel.setEnabled((not self.state.finalized) and (not blocked_restore))
                    if blocked_restore:
                        btn_cancel.setToolTip(slot_reason)
                    btn_cancel.clicked.connect(lambda _ch=False, cl=c: self._toggle_cancel_clinic(cl))
                    row.addWidget(btn_cancel)

                    edit_btn = QtWidgets.QPushButton("編輯／鎖班")
                    edit_btn.clicked.connect(lambda _ch=False, cl=c: self._edit_clinic(cl))
                    row.addWidget(edit_btn)
                    g_lay.addWidget(card)

            self.list_lay.addWidget(group)

    def _quick_update_times(self, clinic: ClinicSession, new_start: str, new_end: str) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self)
            return
        s_t = (new_start or "").strip()
        e_t = (new_end or "").strip()
        try:
            if hhmm_to_min(e_t) <= hhmm_to_min(s_t):
                raise ValueError("結束時間必須晚於開始時間")
        except Exception as exc:
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "時間格式錯誤", f"請輸入正確 HH:MM：{exc}")
            return
        clinic.start_time = s_t
        clinic.end_time = e_t
        clinic.custom_rule = True
        self._render_list()
        self._emit_changed(False)

    def _quick_update_start_time(self, clinic: ClinicSession, new_start: str) -> None:
        self._quick_update_times(clinic, new_start, clinic.end_time)

    def _toggle_cancel_clinic(self, clinic: ClinicSession) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self)
            return
        try:
            set_clinic_cancelled(self.state, clinic, not clinic.cancelled)
        except ValueError as exc:
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "禁止復原門診", str(exc))
            return
        self._sync_day_controls()
        self._render_list()
        self._emit_changed(False)

    def _add_clinic(self, period: Optional[str] = None) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法新增門診。")
            return
        dlg = ClinicEditorDialog(
            self,
            self.state,
            self.result,
            self._on_child_saved,
            clinic=None,
            default_date=self.date_str,
            default_period=period,
        )
        dlg.exec()

    def _edit_clinic(self, clinic: ClinicSession) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，僅供查閱，無法編輯或鎖班。")
            return
        dlg = ClinicEditorDialog(self, self.state, self.result, self._on_child_saved, clinic=clinic)
        dlg.exec()

    def _on_child_saved(self, should_resolve: bool) -> None:
        self._sync_day_controls()
        self._render_list()
        self._emit_changed(should_resolve)


class CreateFutureMonthsDialog(QtWidgets.QDialog):
    """Allow 管理者 to pre-create 1, 2, 3+ future months (individually or batch)."""

    def __init__(self, parent: QtWidgets.QWidget, current_year: int, current_month: int):
        super().__init__(parent)
        self.current_year = current_year
        self.current_month = current_month
        self.selected_months: list[tuple[int, int]] = []
        self.copy_pattern: bool = True

        self.setWindowTitle("預建未來月份醫師門診")
        self.resize(470, 320)
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        t = QtWidgets.QLabel(f"📅 以 {self.current_year} 年 {self.current_month} 月為範本預建未來月份")
        t.setObjectName("SectionTitle")
        lay.addWidget(t)

        m1 = add_months(self.current_year, self.current_month, 1)
        m2 = add_months(self.current_year, self.current_month, 2)
        m3 = add_months(self.current_year, self.current_month, 3)

        self.r1 = QtWidgets.QRadioButton(f"建立下 1 個月（{m1[0]} 年 {m1[1]} 月）")
        self.r2 = QtWidgets.QRadioButton(f"一次預建未來 2 個月（{m1[0]}/{m1[1]}、{m2[0]}/{m2[1]}）")
        self.r3 = QtWidgets.QRadioButton(f"一次預建未來 3 個月（{m1[0]}/{m1[1]}、{m2[0]}/{m2[1]}、{m3[0]}/{m3[1]}）")
        self.rc = QtWidgets.QRadioButton("自訂指定年份／月份：")
        self.r3.setChecked(True)

        for rb in (self.r1, self.r2, self.r3, self.rc):
            lay.addWidget(rb)

        custom_row = QtWidgets.QHBoxLayout()
        custom_row.setContentsMargins(24, 0, 0, 0)
        self.year_spin = QtWidgets.QSpinBox()
        self.year_spin.setRange(2026, 2035)
        self.year_spin.setValue(m2[0])
        self.month_spin = QtWidgets.QSpinBox()
        self.month_spin.setRange(1, 12)
        self.month_spin.setValue(m2[1])
        custom_row.addWidget(self.year_spin)
        custom_row.addWidget(QtWidgets.QLabel("年"))
        custom_row.addWidget(self.month_spin)
        custom_row.addWidget(QtWidgets.QLabel("月"))
        custom_row.addStretch()
        lay.addLayout(custom_row)

        self.copy_cb = QtWidgets.QCheckBox("自動帶入目前月份各醫師「固定星期」開診規律（預建後只需點掉醫師請假日即可）")
        self.copy_cb.setChecked(True)
        lay.addWidget(self.copy_cb)

        note = QtWidgets.QLabel("※ 若該月份檔案已存在，系統會自動保留既有排診，不會覆蓋您的修改。")
        note.setObjectName("MutedText")
        note.setWordWrap(True)
        lay.addWidget(note)

        lay.addStretch()
        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QtWidgets.QPushButton("✅ 立即建立並切換")
        ok_btn.setObjectName("PrimaryBtn")
        ok_btn.clicked.connect(self._confirm)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

    def _confirm(self) -> None:
        if self.r1.isChecked():
            self.selected_months = [add_months(self.current_year, self.current_month, 1)]
        elif self.r2.isChecked():
            self.selected_months = [add_months(self.current_year, self.current_month, i) for i in (1, 2)]
        elif self.r3.isChecked():
            self.selected_months = [add_months(self.current_year, self.current_month, i) for i in (1, 2, 3)]
        else:
            self.selected_months = [(self.year_spin.value(), self.month_spin.value())]
        self.copy_pattern = self.copy_cb.isChecked()
        self.accept()


class ResetConfirmDialog(QtWidgets.QDialog):
    """Lists exact modifications before resetting to clean demo data."""

    def __init__(self, parent: QtWidgets.QWidget, modifications: list[str], on_confirm: Callable[[], None]):
        super().__init__(parent)
        self.on_confirm = on_confirm
        self.setWindowTitle("確認還原示範資料")
        self.resize(500, 360)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        title = QtWidgets.QLabel("⚠ 確定要還原 2027 年 1 月示範資料嗎？")
        title.setObjectName("SectionTitle")
        title.setStyleSheet(f"color:{COLORS['danger']};")
        lay.addWidget(title)

        sub = QtWidgets.QLabel("以下已進行的修改與結果將會被清除並恢復為原始 136 診示範設定：")
        sub.setWordWrap(True)
        lay.addWidget(sub)

        box = QtWidgets.QTextEdit()
        box.setReadOnly(True)
        box.setPlainText("\n".join(f"• {m}" for m in modifications))
        lay.addWidget(box, 1)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("取消保留")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QtWidgets.QPushButton("確定清除並還原")
        ok_btn.setObjectName("DangerBtn")
        ok_btn.clicked.connect(self._do_confirm)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

    def _do_confirm(self) -> None:
        self.accept()
        self.on_confirm()


class DoctorEditorDialog(QtWidgets.QDialog):
    """Add a new doctor or edit an existing doctor's active/schedule settings."""

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        state: AppState,
        doctor_code: Optional[str] = None,
    ):
        super().__init__(parent)
        self.state = state
        self.editing_code = doctor_code
        self.rule = state.doctor_rules.get(doctor_code) if doctor_code else None
        self.is_new = self.rule is None
        self.saved_code: Optional[str] = None

        used_colors = {r.color for r in state.doctor_rules.values() if r.color}
        self._color_hex = (
            self.rule.color if self.rule is not None else pick_unique_doctor_color(used_colors)
        )

        self.setWindowTitle(
            "新增醫師" if self.is_new else f"編輯醫師 — {format_doctor_display(self.rule.code, self.rule.name)}"
        )
        self.resize(500, 500)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        form = QtWidgets.QFormLayout()
        form.setSpacing(8)

        self.code_ed = QtWidgets.QLineEdit(self.rule.code if self.rule else "")
        self.code_ed.setPlaceholderText("例如：W、D、H（1～4 碼英文代號）")
        self.code_ed.setMaxLength(4)
        self.code_ed.setEnabled(self.is_new)
        form.addRow("醫師代號：", self.code_ed)

        self.name_ed = QtWidgets.QLineEdit(self.rule.name if self.rule else "")
        self.name_ed.setPlaceholderText("例如：王大明")
        form.addRow("醫師姓名：", self.name_ed)

        # Color row (auto-picked non-duplicate color + optional randomize)
        col_row = QtWidgets.QHBoxLayout()
        self.color_preview = QtWidgets.QLabel(f"  {self._color_hex}  ")
        self.color_preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.color_preview.setMinimumWidth(110)
        col_row.addWidget(self.color_preview)
        reroll_btn = QtWidgets.QPushButton("🎲 換一色（不重複）")
        reroll_btn.clicked.connect(self._reroll_color)
        col_row.addWidget(reroll_btn)
        col_row.addStretch()
        form.addRow("代表色：", col_row)
        self._update_color_preview()

        self.active_switch = ToggleSwitch(
            initial=self.rule.active if self.rule else True,
            on_text="參加排診 ✔",
            off_text="未參加排診",
            on_color=COLORS["success"],
        )
        form.addRow("掛入排診：", self.active_switch)

        staff_row = QtWidgets.QHBoxLayout()
        self.min_sp = QtWidgets.QSpinBox()
        self.min_sp.setRange(0, 10)
        self.min_sp.setValue(self.rule.min_staff if self.rule else 2)
        self.des_sp = QtWidgets.QSpinBox()
        self.des_sp.setRange(0, 10)
        self.des_sp.setValue(self.rule.desired_staff if self.rule else 2)
        self.ind_sp = QtWidgets.QSpinBox()
        self.ind_sp.setRange(0, 10)
        self.ind_sp.setValue(self.rule.min_independent if self.rule else 1)
        self.desig_min_sp = QtWidgets.QSpinBox()
        self.desig_min_sp.setRange(0, 10)
        self.desig_min_sp.setValue(self.rule.designated_min_count if self.rule else 0)
        for sp in (self.min_sp, self.des_sp, self.desig_min_sp):
            sp.valueChanged.connect(self._update_staff_req_preview)
        for lbl, sp in [
            ("最低：", self.min_sp),
            ("期望：", self.des_sp),
            ("獨立：", self.ind_sp),
            ("指定至少：", self.desig_min_sp),
        ]:
            staff_row.addWidget(QtWidgets.QLabel(lbl))
            staff_row.addWidget(sp)
        staff_row.addStretch()
        form.addRow("人力需求：", staff_row)

        self.staff_req_lbl = QtWidgets.QLabel("")
        self.staff_req_lbl.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:#1E3A8A; font-weight:700; padding:3px 7px; border-radius:4px;"
        )
        form.addRow("配置標準：", self.staff_req_lbl)
        self._update_staff_req_preview()

        self.desig_cands_ed = QtWidgets.QLineEdit(
            ", ".join(self.rule.designated_candidates) if self.rule else ""
        )
        self.desig_cands_ed.setPlaceholderText("例如：Emily, Zoey, Anny, Ruby")
        form.addRow("指定名單候選：", self.desig_cands_ed)

        self.pref_ed = QtWidgets.QLineEdit(
            ", ".join(self.rule.preferred_assistants) if self.rule else ""
        )
        self.pref_ed.setPlaceholderText("例如：Aria, Mia")
        form.addRow("優先搭班名單：", self.pref_ed)

        self.time_edits: dict[str, tuple[QtWidgets.QLineEdit, QtWidgets.QLineEdit]] = {}
        times_box = QtWidgets.QVBoxLayout()
        for p in PERIODS:
            s0, e0 = (
                self.rule.default_times.get(p, list(DEFAULT_PERIOD_TIMES[p]))
                if self.rule
                else list(DEFAULT_PERIOD_TIMES[p])
            )
            tr = QtWidgets.QHBoxLayout()
            tr.addWidget(QtWidgets.QLabel(f"{PERIOD_LABELS[p]}："))
            se = QtWidgets.QLineEdit(s0)
            se.setFixedWidth(64)
            ee = QtWidgets.QLineEdit(e0)
            ee.setFixedWidth(64)
            tr.addWidget(se)
            tr.addWidget(QtWidgets.QLabel("–"))
            tr.addWidget(ee)
            tr.addStretch()
            times_box.addLayout(tr)
            self.time_edits[p] = (se, ee)
        form.addRow("預設診間時間：", times_box)

        lay.addLayout(form)

        self.grant_all_cb = QtWidgets.QCheckBox("自動開放所有現有助理具備此醫師跟診資格")
        self.grant_all_cb.setChecked(self.is_new)
        self.grant_all_cb.setVisible(self.is_new)
        lay.addWidget(self.grant_all_cb)

        lay.addStretch()
        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QtWidgets.QPushButton("💾 儲存醫師" if not self.is_new else "➕ 新增並掛入醫師檔")
        ok_btn.setObjectName("PrimaryBtn")
        ok_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

    def _update_color_preview(self) -> None:
        st = get_doctor_style("_PREVIEW", self._color_hex)
        self.color_preview.setText(f"  {self._color_hex}  ")
        self.color_preview.setStyleSheet(
            f"background:{st['solid_bg']}; color:{st['solid_fg']}; font-weight:700; "
            "padding:4px 10px; border-radius:4px;"
        )

    def _reroll_color(self) -> None:
        used = {r.color.upper() for r in self.state.doctor_rules.values() if r.color}
        used.add(self._color_hex.upper())
        self._color_hex = pick_unique_doctor_color(used)
        self._update_color_preview()

    def _update_staff_req_preview(self) -> None:
        if not hasattr(self, "staff_req_lbl"):
            return
        if self.des_sp.value() < self.min_sp.value():
            self.des_sp.blockSignals(True)
            self.des_sp.setValue(self.min_sp.value())
            self.des_sp.blockSignals(False)
        code = self.rule.code if self.rule else self.code_ed.text().strip().upper()
        self.staff_req_lbl.setText(
            format_clinic_staff_requirement(
                self.min_sp.value(),
                self.des_sp.value(),
                self.desig_min_sp.value(),
                code,
            )
        )

    def _save(self) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改醫師規則。")
            self.reject()
            return
        code = self.code_ed.text().strip().upper()
        name = self.name_ed.text().strip()
        times_map = {p: [se.text().strip(), ee.text().strip()] for p, (se, ee) in self.time_edits.items()}
        desig_cands = [x.strip() for x in self.desig_cands_ed.text().split(",") if x.strip()]
        prefs = [x.strip() for x in self.pref_ed.text().split(",") if x.strip()]

        if self.is_new:
            try:
                rule = add_doctor_rule(
                    self.state,
                    code=code,
                    name=name,
                    color=self._color_hex,
                    active=self.active_switch.isChecked(),
                    min_staff=self.min_sp.value(),
                    desired_staff=self.des_sp.value(),
                    min_independent=self.ind_sp.value(),
                    default_times=times_map,
                    grant_all_assistants=self.grant_all_cb.isChecked(),
                )
            except ValueError as exc:
                QtWidgets.QMessageBox.warning(self, "無法新增醫師", str(exc))
                return
            rule.designated_min_count = self.desig_min_sp.value()
            rule.designated_candidates = desig_cands
            rule.preferred_assistants = prefs
            self.saved_code = rule.code
        else:
            if not name:
                QtWidgets.QMessageBox.warning(self, "欄位不完整", "請輸入醫師姓名。")
                return
            assert self.rule is not None
            self.rule.name = name
            self.rule.color = self._color_hex
            self.rule.active = self.active_switch.isChecked()
            self.rule.min_staff = self.min_sp.value()
            self.rule.desired_staff = self.des_sp.value()
            self.rule.min_independent = self.ind_sp.value()
            self.rule.designated_min_count = self.desig_min_sp.value()
            self.rule.designated_candidates = desig_cands
            self.rule.preferred_assistants = prefs
            self.rule.default_times = times_map
            self.saved_code = self.rule.code

        self.accept()


class HolidayManagerDialog(QtWidgets.QDialog):
    """Select national holiday dates for the current month (caps that week at 10 clinics/assistant)."""

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        state: AppState,
        on_saved: Callable[[bool], None],
    ):
        super().__init__(parent)
        self.state = state
        self.on_saved = on_saved
        win = parent.window() if parent is not None else None
        if win is not None and hasattr(win, "get_active_cycle_index"):
            try:
                self._cycle_index = max(1, int(win.get_active_cycle_index()))
            except Exception:
                self._cycle_index = default_cycle_index_for_state(state)
        else:
            self._cycle_index = default_cycle_index_for_state(state)
        cs, ce = cycle_date_range(self._cycle_index)
        self.setWindowTitle(
            f"國定假日與假日週診數上限設定 — 第 {self._cycle_index} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day} 四週變形)"
        )
        self.resize(620, 560)
        self._row_widgets: list[tuple[str, QtWidgets.QCheckBox, QtWidgets.QLineEdit]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        banner = QtWidgets.QLabel(
            f"🎌 <b>國定假日週規範：</b>凡該週（週日～週六）內包含任一日「國定假日」（如國慶日、中秋節、端午節、元旦），"
            f"該週每一個國定假日皆累計折抵 <b>2 診</b>（例如同週 2 個國假減排 4 診；1 個國假無特休時應排 <b>{self.state.holiday_weekly_clinic_cap} 診</b>）。"
        )
        banner.setWordWrap(True)
        banner.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; padding:8px 10px; "
            f"border:1px solid {COLORS['warning_border']}; border-radius:4px;"
        )
        lay.addWidget(banner)

        ctrl = QtWidgets.QHBoxLayout()
        ctrl.addWidget(QtWidgets.QLabel("國定假日週診數上限："))
        self.cap_spin = QtWidgets.QSpinBox()
        self.cap_spin.setRange(1, HARD_HOLIDAY_WEEKLY_CLINIC_CAP)
        self.cap_spin.setValue(min(HARD_HOLIDAY_WEEKLY_CLINIC_CAP, self.state.holiday_weekly_clinic_cap))
        self.cap_spin.valueChanged.connect(self._update_preview)
        ctrl.addWidget(self.cap_spin)
        ctrl.addWidget(QtWidgets.QLabel("診／週"))
        ctrl.addStretch()

        tw_btn = QtWidgets.QPushButton("🇹🇼 載入台灣官方國定假日")
        tw_btn.clicked.connect(self._apply_tw_defaults)
        ctrl.addWidget(tw_btn)

        clr_btn = QtWidgets.QPushButton("清空本週期勾選")
        clr_btn.clicked.connect(self._clear_all)
        ctrl.addWidget(clr_btn)
        lay.addLayout(ctrl)

        days = [d for wk in weeks_in_cycle(self._cycle_index) for d in week_dates_sun_sat(wk)]
        self.table = QtWidgets.QTableWidget(len(days), 4)
        self.table.setHorizontalHeaderLabels(["日期", "週別", "國定假日", "假日名稱（如 國慶日／中秋節／補假）"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)

        for r, d_str in enumerate(days):
            wd_zh = weekday_zh_for_date(d_str)
            wk_lbl = format_week_label(week_key_for_date(d_str), include_cycle=True)
            it_d = QtWidgets.QTableWidgetItem(f"{int(d_str[5:7])}/{int(d_str[8:10])} (週{wd_zh})")
            it_d.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            it_w = QtWidgets.QTableWidgetItem(wk_lbl)
            it_w.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

            cb = QtWidgets.QCheckBox("設為國定假日")
            is_hol = d_str in self.state.holiday_dates or d_str in self.state.national_holidays
            cb.setChecked(is_hol)
            cb.stateChanged.connect(self._update_preview)

            name_ed = QtWidgets.QLineEdit(self.state.holiday_dates.get(d_str, ""))
            name_ed.setPlaceholderText("例如：國慶日、中秋節、端午節...")

            self.table.setItem(r, 0, it_d)
            self.table.setItem(r, 1, it_w)
            self.table.setCellWidget(r, 2, cb)
            self.table.setCellWidget(r, 3, name_ed)
            self._row_widgets.append((d_str, cb, name_ed))

        self.table.resizeColumnsToContents()
        lay.addWidget(self.table, 1)

        self.preview_lbl = QtWidgets.QLabel("")
        self.preview_lbl.setWordWrap(True)
        self.preview_lbl.setStyleSheet(f"color:{COLORS['primary']}; font-weight:700;")
        lay.addWidget(self.preview_lbl)
        self._update_preview()

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel_btn = QtWidgets.QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton("💾 儲存本週期國定假日設定")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        lay.addLayout(btns)

    def _apply_tw_defaults(self) -> None:
        tw: dict[str, str] = {}
        seen_ym: set[tuple[int, int]] = set()
        for d_str, _cb, _ed in self._row_widgets:
            ym = (int(d_str[:4]), int(d_str[5:7]))
            if ym not in seen_ym:
                seen_ym.add(ym)
                tw.update(default_holidays_for_month(ym[0], ym[1]))
        for d_str, cb, ed in self._row_widgets:
            if d_str in tw:
                cb.setChecked(True)
                ed.setText(tw[d_str])
        self._update_preview()

    def _clear_all(self) -> None:
        for _d, cb, _ed in self._row_widgets:
            cb.setChecked(False)
        self._update_preview()

    def _update_preview(self) -> None:
        hol_weeks: dict[str, list[str]] = {}
        for d_str, cb, ed in self._row_widgets:
            if cb.isChecked():
                wk = week_key_for_date(d_str)
                lbl = ed.text().strip() or "國定假日"
                hol_weeks.setdefault(wk, []).append(f"{int(d_str[5:7])}/{int(d_str[8:10])} {lbl}")
        if hol_weeks:
            parts = [f"{format_week_label(wk)} ({'、'.join(items)})" for wk, items in sorted(hol_weeks.items())]
            self.preview_lbl.setText(f"📌 套用後：{'，'.join(parts)} → 各折抵 2 診（同週多假日僅折抵 1 次）；其餘週依各助理基準配額計算。")
        else:
            self.preview_lbl.setText("📌 本週期目前未勾選國定假日 → 所有週無國定假日折抵（基準 12 診）。")

    def _save(self) -> None:
        if self.state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改國定假日設定。")
            self.reject()
            return
        cycle_dates = {d_str for d_str, _cb, _ed in self._row_widgets}
        kept = {d: v for d, v in self.state.holiday_dates.items() if d not in cycle_dates}
        for d_str, cb, ed in self._row_widgets:
            if cb.isChecked():
                kept[d_str] = ed.text().strip() or "國定假日"
        self.state.holiday_dates = dict(sorted(kept.items()))
        self.state.national_holidays = sorted(self.state.holiday_dates.keys())
        sync_national_holidays(self.state)
        self.state.holiday_weekly_clinic_cap = min(HARD_HOLIDAY_WEEKLY_CLINIC_CAP, self.cap_spin.value())
        self.state.holidays_confirmed = True
        self.accept()
        self.on_saved(False)
