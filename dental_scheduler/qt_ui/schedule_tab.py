"""Tab 3 (Qt 6): Compact At-a-Glance Weekly Roster Matrix (Sun-Sat / 4-Week Cycles), Summaries, By-Assistant & Diff Views."""

from __future__ import annotations

import datetime as dt
import inspect
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    MAIN_DOCTOR_ORDER,
    PERIODS,
    PERIOD_LABELS,
    ROLE_TYPE_LABELS,
    check_result_freshness,
    cycle_date_range,
    cycle_index_for_date,
    date_data_status,
    default_counting_rules,
    default_cycle_index_for_state,
    format_clinic_staff_requirement,
    format_cycle_date_range,
    format_doctor_display,
    format_week_date_range,
    format_week_label,
    is_clinic_slot_allowed,
    is_week_data_complete,
    is_week_locked,
    set_assistant_annual_leave,
    set_assistant_scheduled_off,
    week_dates_sun_sat,
    week_end_saturday,
    week_key_for_date,
    week_start_sunday,
    week_workdates_mon_sat,
    weekday_zh_for_date,
    weeks_covering_range,
    weeks_in_cycle,
)
from dental_scheduler.solver import (
    ScheduleResult,
    compute_gap_shortage_totals,
    compute_schedule_summaries,
    compute_shortfall_totals,
    evaluate_manual_clinic_assignment,
    rebuild_result_after_manual_edits,
    suggest_manual_clinics_for_assistant,
)
from .dialogs import ClinicEditorDialog
from .theme import (
    COLORS,
    clear_layout,
    format_short_date,
    get_doctor_style,
    popups_enabled,
    show_finalized_locked_info,
)


def _get_cycle_summaries(
    state: AppState,
    result: Optional[ScheduleResult],
    adj: Optional[list[AppState]],
    month_wks: list[str],
) -> dict:
    """Reuse fresh precomputed summaries on result instead of recomputing from scratch."""
    if (
        result is not None
        and getattr(result, "weekly_quota_rows", None)
        and getattr(result, "cycle_summary_rows", None)
        and set(month_wks).issubset({r.get("week_key") for r in result.weekly_quota_rows})
        and check_result_freshness(state, result, adjacent_states=adj)[0] == "fresh"
    ):
        return {
            "weekly_quota_rows": result.weekly_quota_rows,
            "cycle_summary_rows": result.cycle_summary_rows,
        }
    return compute_schedule_summaries(
        state,
        result=result,
        adjacent_states=adj,
        target_week_keys=month_wks,
    )


def _deduplicated_annual_leave_days(alerts: list[dict]) -> int:
    try:
        from dental_scheduler.solver import compute_deduplicated_annual_leave_days
        return int(compute_deduplicated_annual_leave_days(alerts))
    except Exception:
        wk_direct: dict[tuple[int, str], int] = {}
        wk_daily_by_date: dict[tuple[int, str, str], int] = {}
        cycle_by_cycle: dict[int, int] = {}
        for idx, a in enumerate(alerts or []):
            days = max(0, int(a.get("suggested_annual_leave_days", 0) or 0))
            kind = str(a.get("alert_kind") or "overflow")
            c_raw = a.get("cycle_index")
            if c_raw is not None:
                c_idx = int(c_raw)
            else:
                wk_raw = str(a.get("week_key") or "").strip()
                try:
                    c_idx = cycle_index_for_date(wk_raw) if len(wk_raw) == 10 else 0
                except Exception:
                    c_idx = 0
            if kind == "cycle_shortfall":
                cycle_by_cycle[c_idx] = max(cycle_by_cycle.get(c_idx, 0), days)
            elif kind == "daily_surplus":
                wk = str(a.get("week_key") or a.get("week_label") or f"__wk_{idx}")
                d_key = str(a.get("date") or a.get("date_label") or f"__d_{idx}")
                wk_daily_by_date[(c_idx, wk, d_key)] = max(wk_daily_by_date.get((c_idx, wk, d_key), 0), days)
            else:
                wk = str(a.get("week_key") or a.get("week_label") or f"__wk_{idx}")
                wk_direct[(c_idx, wk)] = max(wk_direct.get((c_idx, wk), 0), days)
        wk_daily_sum: dict[tuple[int, str], int] = {}
        for (c_idx, wk, _d), d in wk_daily_by_date.items():
            wk_daily_sum[(c_idx, wk)] = wk_daily_sum.get((c_idx, wk), 0) + d
        all_cw = set(wk_direct) | set(wk_daily_sum)
        weekly_by_cycle: dict[int, int] = {}
        for cw in all_cw:
            c_idx = cw[0]
            weekly_by_cycle[c_idx] = weekly_by_cycle.get(c_idx, 0) + max(wk_direct.get(cw, 0), wk_daily_sum.get(cw, 0))
        all_cycles = set(weekly_by_cycle) | set(cycle_by_cycle)
        return sum(max(weekly_by_cycle.get(c, 0), cycle_by_cycle.get(c, 0)) for c in all_cycles)


def _format_deduplicated_overflow_notice(alerts: list[dict], raw_notice: str = "") -> str:
    if not alerts:
        return str(raw_notice or "").strip()
    total_sug = _deduplicated_annual_leave_days(alerts)
    try:
        from dental_scheduler.solver import format_deduplicated_overflow_notice
        rebuilt = str(format_deduplicated_overflow_notice(alerts, "") or "").strip()
        if rebuilt:
            if total_sug > 0 and f"{total_sug} 人天" not in rebuilt:
                rebuilt += f"\n（合計建議協調安排約 {total_sug} 人天特休，每 1 天特休可折抵 2 診，依各助理的每週與四週配額）"
            return rebuilt
    except Exception:
        pass
    lines: list[str] = []
    for a in alerts:
        s_txt = str(a.get("summary") or "").strip()
        if not s_txt:
            wk_lbl = str(a.get("week_label") or a.get("week_key", ""))
            sug_d = int(a.get("suggested_annual_leave_days", 0) or 0)
            s_txt = f"{wk_lbl}：建議安排 {sug_d} 人天特休"
        lines.append(f"• {s_txt}")
    out = (
        "⚠ 排班協調與特休建議（每 1 天特休可折抵 2 診，依各助理的每週與四週配額）：\n"
        + "\n".join(lines)
    )
    if total_sug > 0:
        out += f"\n（合計建議協調安排約 {total_sug} 人天特休，已扣除同週重複計算，依各助理的每週與四週配額）"
    return out


class _ClickableCard(QtWidgets.QFrame):
    clicked = QtCore.Signal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


def _format_md(d_iso: str) -> str:
    d = dt.date.fromisoformat(d_iso)
    return f"{d.month}/{d.day}"


def _format_compact_day(d_iso: str) -> str:
    d = dt.date.fromisoformat(d_iso)
    return f"{d.month}/{d.day} ({weekday_zh_for_date(d_iso)})"


def _format_cycle_option(cycle_idx: int) -> str:
    return f"第 {cycle_idx} 週期｜{format_cycle_date_range(cycle_idx)}"


def _format_short_week_btn(wk: str, idx_in_cycle: int) -> str:
    ws = week_start_sunday(wk)
    we = week_end_saturday(ws)
    if ws.year != we.year:
        return f"W{idx_in_cycle} {ws.year}/{ws.month}/{ws.day}–{we.year}/{we.month}/{we.day}"
    return f"W{idx_in_cycle} {ws.month}/{ws.day}–{we.month}/{we.day}"


def _find_non_overridable_conflicts(
    state: AppState,
    assignments: dict[str, list[str]],
    week_keys: Iterable[str],
    adjacent_states: list[AppState],
    *,
    include_overridable: bool = False,
) -> list[str]:
    wk_set = set(week_keys)
    violations: list[str] = []
    for cid_k, names_k in (assignments or {}).items():
        cl_k = state.get_clinic(cid_k)
        if cl_k is None or week_key_for_date(cl_k.date) not in wk_set:
            continue
        for nm_k in names_k:
            ev_k = evaluate_manual_clinic_assignment(
                state, cid_k, nm_k, current_assignments=assignments, adjacent_states=adjacent_states
            )
            errs_k = list(ev_k.get("absolute_hard_errors") or []) + list(ev_k.get("leave_errors") or [])
            if include_overridable:
                errs_k += list(ev_k.get("overridable_rule_errors") or [])
            for err_s in errs_k:
                violations.append(f"{cl_k.date} {PERIOD_LABELS.get(cl_k.period, cl_k.period)} / {nm_k}：{err_s}")
    return violations


def _is_special_start_time(clinic: ClinicSession, state: AppState) -> bool:
    def_s, _def_e = DEFAULT_PERIOD_TIMES.get(clinic.period, ("", ""))
    rule = state.doctor_rules.get(clinic.doctor_code)
    if rule is not None:
        r_s, _r_e = rule.get_period_times(None, clinic.period)
        if clinic.start_time != def_s and clinic.start_time != r_s:
            return True
    return clinic.start_time != def_s


def _describe_pending_counting_rules(state: AppState) -> tuple[bool, str]:
    cr = dict(default_counting_rules())
    if isinstance(state.counting_rules, dict):
        cr.update(state.counting_rules)

    pending_parts: list[str] = []
    if not cr.get("handoff_1630_confirmed", False):
        mode_lbl = "計 1 診（合併）" if cr.get("handoff_1630_count_mode") == "combined" else "計 2 診（分開）"
        pending_parts.append(f"• 16:30 交接（Dr.I 午＋Dr.K 16:30）：{mode_lbl}")
    if not cr.get("require_min_one_clinic_on_available_day_confirmed", False):
        min1_lbl = "每日至少 1 診" if cr.get("require_min_one_clinic_on_available_day") else "整週自由分配"
        pending_parts.append(f"• 無排假可排日：{min1_lbl}")
    if not cr.get("holiday_open_policy_confirmed", False):
        pending_parts.append("• 國定假日開診／休診與同日假別登記方式（待確認）")
    if not cr.get("whole_week_leave_policy_confirmed", False):
        pending_parts.append("• 整週請假例外規範（待確認）")

    if not pending_parts:
        return False, ""
    return True, "尚待診所確認之試算口徑（可至「⚙️ 規則與人員設定」調整）：\n" + "\n".join(pending_parts)


class ManualClinicCellEditorDialog(QtWidgets.QDialog):
    """Click any clinic cell after AI solve to manually add, remove, or swap staff (reminds without blocking)."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget],
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        clinic_id: str,
        cycle_idx: int,
        adjacent_states: list[AppState],
        on_manual_result_updated: Callable[[ScheduleResult], bool],
        on_open_advanced_editor: Optional[Callable[[ClinicSession], None]] = None,
        on_undo: Optional[Callable[[], bool]] = None,
        can_undo: Optional[Callable[[], bool]] = None,
        on_state_changed: Optional[Callable[[bool], None]] = None,
        on_coordinate_leave: Optional[Callable[[str, str], None]] = None,
    ):
        super().__init__(parent)
        self.get_state = get_state
        self.get_result = get_result
        self.clinic_id = clinic_id
        self.cycle_idx = max(1, int(cycle_idx))
        self.adjacent_states = list(adjacent_states or [])
        self.on_manual_result_updated = on_manual_result_updated
        self.on_open_advanced_editor = on_open_advanced_editor
        self.on_undo = on_undo
        self.can_undo = can_undo
        self.on_state_changed = on_state_changed
        self.on_coordinate_leave = on_coordinate_leave
        self._detail_expanded = False
        self._detail_full_text = ""

        state = self.get_state()
        clinic = state.get_clinic(clinic_id)
        if clinic is not None:
            rule = state.doctor_rules.get(clinic.doctor_code)
            doc_disp = format_doctor_display(clinic.doctor_code, rule.name if rule else "")
            p_zh = PERIOD_LABELS.get(clinic.period, clinic.period)
            self.setWindowTitle(f"✏️ 人工填格／調班 — {format_short_date(clinic.date)} {p_zh} {doc_disp}")
        else:
            self.setWindowTitle("✏️ 人工填格／調班")
        self.resize(900, 620)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        self.header_lbl = QtWidgets.QLabel("")
        self.header_lbl.setWordWrap(True)
        self.header_lbl.setStyleSheet(
            f"background:{COLORS['surface_alt']}; border:1px solid {COLORS['border']}; border-radius:6px; "
            "padding:8px 10px; font-weight:700;"
        )
        lay.addWidget(self.header_lbl)

        tip_lbl = QtWidgets.QLabel(
            "💡 規則到就提醒、絕不鎖死人工調班：綠「可直接補位」直接填入；黃「規則提醒」會在旁列出超限／重疊／不上晚診／跨醫師等提醒，點「⚠ 仍要排入」確認即可排入；紫「已排休／請假」點選可前往「助理排假月曆」協調排假日期；僅固定休診或停用人員不可指派。"
        )
        tip_lbl.setWordWrap(True)
        tip_lbl.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:#1E3A8A; border:1px solid #BFDBFE; "
            "border-radius:6px; padding:6px 10px; font-size:8.6pt; font-weight:700;"
        )
        lay.addWidget(tip_lbl)

        # Current assigned staff section
        cur_grp = QtWidgets.QGroupBox("目前已填入本診人員")
        cur_v = QtWidgets.QVBoxLayout(cur_grp)
        cur_v.setSpacing(6)

        self.assigned_host = QtWidgets.QWidget()
        self.assigned_flow = QtWidgets.QHBoxLayout(self.assigned_host)
        self.assigned_flow.setContentsMargins(0, 0, 0, 0)
        self.assigned_flow.setSpacing(6)
        cur_v.addWidget(self.assigned_host)
        lay.addWidget(cur_grp)

        # Candidate assistants table
        cand_grp = QtWidgets.QGroupBox("補班候選人員（依「可直接補位 → 需協調 → 不可指派」與餘診排序）")
        cand_v = QtWidgets.QVBoxLayout(cand_grp)
        self.cand_table = QtWidgets.QTableWidget(0, 4)
        self.cand_table.setHorizontalHeaderLabels([
            "助理姓名",
            "本週實排／應排（尚缺）",
            "可行性分類與原因（點列看完整說明）",
            "填入本診",
        ])
        hdr = self.cand_table.horizontalHeader()
        hdr.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.cand_table.verticalHeader().setVisible(False)
        self.cand_table.verticalHeader().setDefaultSectionSize(30)
        self.cand_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cand_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.cand_table.itemSelectionChanged.connect(self._update_selected_reason_detail)
        cand_v.addWidget(self.cand_table, 1)

        detail_bar = QtWidgets.QHBoxLayout()
        detail_bar.setSpacing(6)
        self.reason_detail_lbl = QtWidgets.QLabel("點選上方任一候選人員列，顯示完整可行性與限制原因。")
        self.reason_detail_lbl.setWordWrap(True)
        self.reason_detail_lbl.setStyleSheet(
            f"background:{COLORS['surface_alt']}; color:{COLORS['text']}; border:1px solid {COLORS['border']}; "
            "border-radius:4px; padding:6px 8px; font-size:8.6pt;"
        )
        detail_bar.addWidget(self.reason_detail_lbl, 1)
        self.btn_expand_detail = QtWidgets.QPushButton("展開詳情")
        self.btn_expand_detail.setVisible(False)
        self.btn_expand_detail.clicked.connect(self._toggle_reason_detail)
        detail_bar.addWidget(self.btn_expand_detail)
        cand_v.addLayout(detail_bar)
        lay.addWidget(cand_grp, 1)

        # Footer
        btn_row = QtWidgets.QHBoxLayout()
        self.btn_undo = QtWidgets.QPushButton("↩️ 復原剛才調整")
        self.btn_undo.clicked.connect(self._handle_undo)
        btn_row.addWidget(self.btn_undo)

        self.btn_advanced = QtWidgets.QPushButton("⚙️ 進階：編輯門診時間／人數／停診")
        self.btn_advanced.clicked.connect(self._handle_open_advanced)
        btn_row.addWidget(self.btn_advanced)

        btn_row.addStretch(1)
        self.btn_close = QtWidgets.QPushButton("完成關閉")
        self.btn_close.setObjectName("PrimaryBtn")
        self.btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_close)
        lay.addLayout(btn_row)

        self.refresh_view()

    def _current_assignments_copy(self) -> dict[str, list[str]]:
        state = self.get_state()
        cur_res = self.get_result()
        if cur_res is not None and getattr(cur_res, "has_incumbent", True):
            return {k: list(v) for k, v in cur_res.clinic_assignments.items()}
        return {c.id: list(c.locked_assistants) for c in state.active_clinics()}

    def _commit_assignments(
        self,
        new_ca: dict[str, list[str]],
        allow_override: bool = True,
        check_carried_conflicts: bool = False,
    ) -> Optional[ScheduleResult]:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法手動調班。")
            return None
        clinic = state.get_clinic(self.clinic_id)
        if clinic is None:
            return None
        slot_ok, slot_reason = is_clinic_slot_allowed(clinic.date, clinic.period)
        if not slot_ok:
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "固定休診時段", slot_reason)
            raise ValueError(slot_reason)

        cur_res = self.get_result()
        preserved_weeks = (
            list(cur_res.target_week_keys)
            if (cur_res is not None and getattr(cur_res, "target_week_keys", None))
            else weeks_in_cycle(self.cycle_idx)
        )
        if (
            cur_res is not None
            and getattr(cur_res, "target_week_keys", None)
            and week_key_for_date(clinic.date) not in set(preserved_weeks)
        ):
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(
                    self,
                    "未納入局部班表",
                    "目前班表為局部單週結果，尚未包含此門診所屬週次，請先針對該週或整週期排班後再手動調整。",
                )
            return None
        carried_violations = _find_non_overridable_conflicts(
            state,
            new_ca,
            preserved_weeks,
            self.adjacent_states,
            include_overridable=not allow_override,
        )
        if check_carried_conflicts and carried_violations:
            msg_cv = "既有或新增指派違反不可跨過規則／請假衝突：\n" + "\n".join(carried_violations[:6])
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "不可指派", msg_cv)
            raise ValueError(msg_cv)
        updated = rebuild_result_after_manual_edits(
            state,
            cur_res,
            new_ca,
            adjacent_states=self.adjacent_states,
            target_week_keys=preserved_weeks,
            validate_assignments=not allow_override,
        )
        if not check_carried_conflicts and carried_violations:
            updated.input_fingerprint = "carried_conflict_stale"
        res_saved = self.on_manual_result_updated(updated)
        if res_saved is False:
            return None
        self.refresh_view()
        return updated

    def add_assistant(self, assistant_name: str, allow_override: bool = False) -> Optional[ScheduleResult]:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法手動調班。")
            return None
        clinic = state.get_clinic(self.clinic_id)
        if clinic is None:
            return None
        cur_res = self.get_result()
        preserved_weeks = (
            list(cur_res.target_week_keys)
            if (cur_res is not None and getattr(cur_res, "target_week_keys", None))
            else weeks_in_cycle(self.cycle_idx)
        )
        if (
            cur_res is not None
            and getattr(cur_res, "target_week_keys", None)
            and week_key_for_date(clinic.date) not in set(preserved_weeks)
        ):
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(
                    self,
                    "未納入局部班表",
                    "目前班表為局部單週結果，尚未包含此門診所屬週次，請先針對該週或整週期排班後再手動調整。",
                )
            return None
        new_ca = self._current_assignments_copy()
        ev = evaluate_manual_clinic_assignment(
            state,
            self.clinic_id,
            assistant_name,
            current_assignments=new_ca,
            adjacent_states=self.adjacent_states,
        )
        abs_errs = list(ev.get("absolute_hard_errors") or []) + list(ev.get("leave_errors") or [])
        ov_errs = list(ev.get("overridable_rule_errors") or [])
        if abs_errs:
            msg = "\n".join(abs_errs)
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "不可指派", msg)
            raise ValueError(msg)
        if ov_errs and not allow_override:
            msg = "\n".join(ov_errs)
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "規則／上限提醒", msg)
            raise ValueError(msg)
        cur_list = list(new_ca.get(self.clinic_id, []))
        if assistant_name not in cur_list:
            cur_list.append(assistant_name)
        new_ca[self.clinic_id] = cur_list
        return self._commit_assignments(new_ca, allow_override=True, check_carried_conflicts=True)

    def remove_assistant(self, assistant_name: str) -> Optional[ScheduleResult]:
        new_ca = self._current_assignments_copy()
        cur_list = [n for n in new_ca.get(self.clinic_id, []) if n != assistant_name]
        new_ca[self.clinic_id] = cur_list
        return self._commit_assignments(new_ca, allow_override=True, check_carried_conflicts=False)

    def _confirm_reminders(self, action_desc: str, reminders: list[str]) -> bool:
        if not reminders or not popups_enabled(self):
            return True
        ans = QtWidgets.QMessageBox.question(
            self,
            "超過規則／法定上限提醒",
            f"{action_desc}\n\n以下項目已達法定上限或排班規則提醒：\n• "
            + "\n• ".join(reminders)
            + "\n\n確定仍要由人工排入？",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        return ans == QtWidgets.QMessageBox.StandardButton.Yes

    def _on_add_clicked(self, name: str, reminders: list[str], allow_override: bool = False) -> None:
        if not self._confirm_reminders(f"將「{name}」填入此診：", reminders):
            return
        self.add_assistant(name, allow_override=allow_override)

    def release_leave_and_recheck(self, assistant_name: str, leave_info: Optional[dict]) -> bool:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法異動請假紀錄。")
            return False
        if not leave_info:
            return False
        asst = state.assistants.get(assistant_name)
        if asst is None:
            return False
        d_iso = str(leave_info.get("date") or "")
        if popups_enabled(self):
            ans = QtWidgets.QMessageBox.question(
                self,
                "先解除請假並重新檢查",
                f"是否先解除「{assistant_name}」在 {d_iso} 的請假紀錄並重新檢查可排性？\n"
                "（解除請假後仍需再次點選「➕ 填入」，不會自動排入班表）",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
                QtWidgets.QMessageBox.StandardButton.Yes,
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return False
        prev_sched = list(asst.scheduled_off_dates)
        prev_annual = list(asst.annual_leave_dates)
        prev_unavail = list(state.unavailabilities)
        if leave_info.get("has_scheduled_off"):
            set_assistant_scheduled_off(asst, d_iso, False)
        if leave_info.get("has_annual_leave"):
            set_assistant_annual_leave(asst, d_iso, False)
        uid_set = set(leave_info.get("unavailability_ids") or [])
        if uid_set:
            state.unavailabilities = [u for u in state.unavailabilities if u.id not in uid_set]
        if self.on_state_changed is not None:
            saved_ok = self.on_state_changed(False)
            if saved_ok is False:
                asst.scheduled_off_dates = prev_sched
                asst.annual_leave_dates = prev_annual
                state.unavailabilities = prev_unavail
                return False
        self.refresh_view()
        return True

    def coordinate_leave_in_calendar(self, assistant_name: str, leave_info: Optional[dict]) -> bool:
        """Prompt that the assistant has leave on this date and jump to CalendarTab to coordinate it."""
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法調整排假日期。")
            return False
        clinic = state.get_clinic(self.clinic_id)
        d_iso = str((leave_info or {}).get("date") or (clinic.date if clinic else ""))
        has_off = bool((leave_info or {}).get("has_scheduled_off"))
        has_ann = bool((leave_info or {}).get("has_annual_leave"))
        if has_off and has_ann:
            leave_kind = "排休與特休"
        elif has_off:
            leave_kind = "排休"
        elif has_ann:
            leave_kind = "特休"
        else:
            leave_kind = "請假／不可排時段"
        d_disp = f"{format_short_date(d_iso)}（{d_iso}）" if d_iso else "當日"
        if popups_enabled(self):
            if self.on_coordinate_leave is None:
                QtWidgets.QMessageBox.information(
                    self,
                    f"該助理當日{leave_kind}",
                    f"「{assistant_name}」在 {d_disp}已有{leave_kind}，無法直接排入本診。\n\n"
                    "請前往「🗓️ 助理排假月曆」協調排假日期。",
                )
                return False
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Icon.Information)
            box.setWindowTitle(f"該助理當日{leave_kind}")
            box.setText(
                f"「{assistant_name}」在 {d_disp}已有{leave_kind}，無法直接排入本診。\n\n"
                "是否前往「🗓️ 助理排假月曆」協調排假日期？"
            )
            go_btn = box.addButton("🗓️ 前往助理排假畫面", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            box.addButton("取消", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(go_btn)
            box.exec()
            if box.clickedButton() is not go_btn:
                return False
        if self.on_coordinate_leave is None:
            return False
        self.accept()
        self.on_coordinate_leave(assistant_name, d_iso)
        return True

    def _toggle_reason_detail(self) -> None:
        self._detail_expanded = not self._detail_expanded
        self.btn_expand_detail.setText("收合詳情" if self._detail_expanded else "展開詳情")
        self._apply_reason_detail_text()

    def _apply_reason_detail_text(self) -> None:
        if not hasattr(self, "reason_detail_lbl"):
            return
        full = self._detail_full_text or "點選上方任一候選人員列，顯示完整可行性與限制原因。"
        if len(full) > 95 and not self._detail_expanded:
            self.btn_expand_detail.setVisible(True)
            self.reason_detail_lbl.setText(full[:95] + "…（點右側「展開詳情」查看完整內容）")
        else:
            self.btn_expand_detail.setVisible(len(full) > 95)
            self.reason_detail_lbl.setText(full)

    def _update_selected_reason_detail(self) -> None:
        row = self.cand_table.currentRow()
        if row < 0 and self.cand_table.rowCount() > 0:
            row = 0
        if 0 <= row < self.cand_table.rowCount():
            it_name = self.cand_table.item(row, 0)
            it_reason = self.cand_table.item(row, 2)
            nm_txt = it_name.text() if it_name is not None else ""
            full_txt = (it_reason.data(QtCore.Qt.ItemDataRole.UserRole) if it_reason is not None else "") or ""
            self._detail_full_text = f"{nm_txt}：{full_txt}" if full_txt else nm_txt
        else:
            self._detail_full_text = ""
        self._apply_reason_detail_text()

    def _handle_undo(self) -> None:
        if self.on_undo is not None and self.on_undo():
            self.refresh_view()

    def _handle_open_advanced(self) -> None:
        clinic = self.get_state().get_clinic(self.clinic_id)
        self.accept()
        if clinic is not None and self.on_open_advanced_editor is not None:
            self.on_open_advanced_editor(clinic)

    def refresh_view(self) -> None:
        state = self.get_state()
        clinic = state.get_clinic(self.clinic_id)
        cur_res = self.get_result()
        ca = self._current_assignments_copy()
        assigned = list(ca.get(self.clinic_id, []))

        if clinic is None:
            self.header_lbl.setText("找不到診次資料")
            self.cand_table.setRowCount(0)
            return

        rule = state.doctor_rules.get(clinic.doctor_code)
        doc_disp = format_doctor_display(clinic.doctor_code, rule.name if rule else "")
        p_zh = PERIOD_LABELS.get(clinic.period, clinic.period)
        req_txt = format_clinic_staff_requirement(
            clinic.min_staff, clinic.desired_staff, clinic.designated_min_count, clinic.doctor_code
        )
        in_coverage = (
            cur_res is None
            or not getattr(cur_res, "target_week_keys", None)
            or week_key_for_date(clinic.date) in set(cur_res.target_week_keys)
        )
        gap = next((g for g in cur_res.gaps if g.task_id == self.clinic_id), None) if cur_res else None
        if not in_coverage:
            gap_txt = f"｜<span style='color:{COLORS['warning']};'>⚠ 此週尚未納入目前局部班表，請先重新排班</span>"
        elif gap:
            gap_txt = f"｜<span style='color:{COLORS['danger']};'>⚠ {gap.summary}</span>"
        else:
            gap_txt = "｜<span style='color:#065F46;'>✅ 人力足夠</span>"
        self.header_lbl.setText(
            f"<b>{format_short_date(clinic.date)} {p_zh}｜{doc_disp}</b>（{clinic.start_time}–{clinic.end_time}）"
            f"｜需求：{req_txt}｜目前：{len(assigned)} 位{gap_txt}"
        )

        # Rebuild assigned pills
        clear_layout(self.assigned_flow)
        if not assigned:
            empty_lbl = QtWidgets.QLabel("（目前本診尚未填入任何助理，請從下方清單點選填入）")
            empty_lbl.setStyleSheet(f"color:{COLORS['text_muted']}; font-weight:600;")
            self.assigned_flow.addWidget(empty_lbl)
        else:
            for nm in assigned:
                ev_cur = evaluate_manual_clinic_assignment(
                    state,
                    self.clinic_id,
                    nm,
                    current_assignments=ca,
                    adjacent_states=self.adjacent_states,
                )
                rem_cur = list(ev_cur["warnings"])
                pill = QtWidgets.QFrame()
                pill.setStyleSheet(
                    "QFrame { background:#F8FAFC; border:1px solid #CBD5E1; border-radius:6px; }"
                )
                p_lay = QtWidgets.QHBoxLayout(pill)
                p_lay.setContentsMargins(8, 3, 6, 3)
                p_lay.setSpacing(6)
                lbl = QtWidgets.QLabel(f"{nm}{' ⚠' if rem_cur else ''}")
                lbl.setStyleSheet(
                    f"font-weight:700; border:none; background:transparent; color:{'#B45309' if rem_cur else COLORS['text']};"
                )
                if rem_cur:
                    lbl.setToolTip("\n".join(rem_cur))
                p_lay.addWidget(lbl)
                rm_btn = QtWidgets.QPushButton("✖ 移除")
                rm_btn.setEnabled(in_coverage and not state.finalized)
                rm_btn.setStyleSheet(
                    "QPushButton { background:#FEE2E2; color:#B91C1C; border:1px solid #FCA5A5; font-weight:700; padding:1px 6px; border-radius:4px; }"
                )
                rm_btn.clicked.connect(lambda _c=False, a_nm=nm: self.remove_assistant(a_nm))
                p_lay.addWidget(rm_btn)
                self.assigned_flow.addWidget(pill)
        self.assigned_flow.addStretch(1)

        # Weekly summaries for delta sorting
        wk = week_key_for_date(clinic.date)
        cyc_weeks = weeks_in_cycle(self.cycle_idx)
        summaries = _get_cycle_summaries(state, cur_res, self.adjacent_states, cyc_weeks)
        quota_by_name = {
            r["assistant_name"]: r
            for r in summaries["weekly_quota_rows"]
            if r["week_key"] == wk
        }

        slot_ok, _slot_reason = is_clinic_slot_allowed(clinic.date, clinic.period)
        cat_rank = {"available": 0, "coordinate_now": 1, "coordinate_leave": 2, "blocked": 3}
        candidates: list[dict] = []
        for a in state.active_assistants():
            if a.name in assigned:
                continue
            ev = evaluate_manual_clinic_assignment(
                state,
                self.clinic_id,
                a.name,
                current_assignments=ca,
                adjacent_states=self.adjacent_states,
            )
            q_row = quota_by_name.get(a.name)
            act = int(q_row["actual_clinics"]) if q_row else 0
            req = int(q_row["required_clinics"]) if q_row else 0
            delta = int(q_row["delta"]) if q_row else 0
            reminders = list(ev["warnings"])
            is_trainee = bool(getattr(a, "is_trainee", False))
            cat = str(ev.get("category", "blocked"))
            candidates.append({
                "name": a.name,
                "is_trainee": is_trainee,
                "actual": act,
                "required": req,
                "delta": delta,
                "reminders": reminders,
                "hard_errors": list(ev.get("hard_errors", [])),
                "soft_warnings": list(ev.get("soft_warnings", [])),
                "leave_errors": list(ev.get("leave_errors", [])),
                "non_leave_hard_errors": list(ev.get("non_leave_hard_errors", [])),
                "absolute_hard_errors": list(ev.get("absolute_hard_errors", [])),
                "overridable_rule_errors": list(ev.get("overridable_rule_errors", [])),
                "leave_release_info": ev.get("leave_release_info"),
                "category": cat,
                "tier": cat_rank.get(cat, 3),
            })

        candidates.sort(key=lambda c: (c["tier"], 0 if c["delta"] < 0 else 1, c["delta"], c["name"]))

        self.cand_table.setRowCount(len(candidates))
        for r_i, c in enumerate(candidates):
            nm = c["name"]
            disp_nm = f"{nm} (見習·不計人力)" if c["is_trainee"] else nm
            if c["delta"] < 0:
                q_txt = f"{c['actual']} / {c['required']}（尚差 {abs(c['delta'])}）"
            elif c["delta"] == 0:
                q_txt = f"{c['actual']} / {c['required']}（已滿）"
            else:
                q_txt = f"{c['actual']} / {c['required']}（+{c['delta']}）"
            cat = c["category"]
            if cat == "available":
                rem_txt = "✅ 可直接補位：無衝突，可直接填入"
            elif cat == "coordinate_now":
                coord_msgs = (c["overridable_rule_errors"] + c["soft_warnings"]) or c["reminders"]
                rem_txt = "⚠ 規則提醒：" + "；".join(coord_msgs)
            elif cat == "coordinate_leave":
                rem_txt = "📞 該助理排休／請假：" + "；".join(c["leave_errors"] or c["reminders"])
            else:
                rem_txt = "⛔ 不可指派：" + "；".join(c["absolute_hard_errors"] or c["reminders"])

            for col_i, val in enumerate((disp_nm, q_txt, rem_txt)):
                it = QtWidgets.QTableWidgetItem(val)
                if col_i == 1:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if col_i == 2:
                    it.setData(QtCore.Qt.ItemDataRole.UserRole, rem_txt)
                    it.setToolTip(rem_txt)
                if cat == "available":
                    it.setBackground(QtGui.QColor("#ECFDF5"))
                elif cat == "coordinate_now":
                    it.setBackground(QtGui.QColor(COLORS["warning_soft"]))
                elif cat == "coordinate_leave":
                    it.setBackground(QtGui.QColor("#FAF5FF"))
                else:
                    it.setBackground(QtGui.QColor("#F8FAFC"))
                    it.setForeground(QtGui.QColor(COLORS["text_muted"]))
                self.cand_table.setItem(r_i, col_i, it)

            if cat == "available":
                add_btn = QtWidgets.QPushButton("➕ 填入")
                add_btn.setObjectName("PrimaryBtn")
                add_btn.setEnabled(in_coverage and slot_ok and not state.finalized)
                add_btn.clicked.connect(
                    lambda _chk=False, a_nm=nm: self._on_add_clicked(a_nm, [])
                )
            elif cat == "coordinate_now":
                coord_msgs = (c["overridable_rule_errors"] + c["soft_warnings"]) or c["reminders"]
                add_btn = QtWidgets.QPushButton("⚠ 仍要排入")
                add_btn.setStyleSheet(
                    f"QPushButton {{ background:{COLORS['warning_soft']}; color:#92400E; border:1px solid {COLORS['warning_border']}; font-weight:700; padding:2px 8px; border-radius:4px; }}"
                )
                add_btn.setEnabled(in_coverage and slot_ok and not state.finalized)
                add_btn.setToolTip("\n".join(coord_msgs))
                add_btn.clicked.connect(
                    lambda _chk=False, a_nm=nm, rems=list(coord_msgs): self._on_add_clicked(a_nm, rems, allow_override=True)
                )
            elif cat == "coordinate_leave":
                add_btn = QtWidgets.QPushButton("🗓️ 前往協調排假")
                add_btn.setStyleSheet(
                    "QPushButton { background:#F3E8FF; color:#6B21A8; border:1px solid #D8B4FE; font-weight:700; padding:2px 8px; border-radius:4px; }"
                )
                add_btn.setEnabled(in_coverage and slot_ok and not state.finalized)
                add_btn.setToolTip("該助理當日已排休／請假，點選前往「助理排假月曆」協調排假日期")
                add_btn.clicked.connect(
                    lambda _chk=False, a_nm=nm, linfo=c["leave_release_info"]: self.coordinate_leave_in_calendar(a_nm, linfo)
                )
            else:
                add_btn = QtWidgets.QPushButton("⛔ 不可指派")
                add_btn.setEnabled(False)
                add_btn.setToolTip("\n".join(c["reminders"]))
            self.cand_table.setCellWidget(r_i, 3, add_btn)

        self.cand_table.resizeColumnsToContents()
        self._update_selected_reason_detail()
        undo_ok = bool(self.can_undo and self.can_undo() and not state.finalized)
        self.btn_undo.setEnabled(undo_ok)


class ScheduleTab(QtWidgets.QWidget):
    """Tab 3: Compact At-a-Glance Weekly Roster Matrix, Weekly & Cycle Summaries, By-Assistant & Diff Views."""

    print_week_requested = QtCore.Signal(str)
    cycle_changed = QtCore.Signal(int)

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_state_changed: Callable[[bool], None],
        on_print_preview: Optional[Callable[..., None]] = None,
        on_manual_result_updated: Optional[Callable[[ScheduleResult], None]] = None,
        on_open_gaps: Optional[Callable[[Optional[str]], None]] = None,
        on_coordinate_leave: Optional[Callable[[str, str], None]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed
        self.on_print_preview = on_print_preview
        self.on_manual_result_updated = on_manual_result_updated
        self.on_open_gaps = on_open_gaps
        self.on_coordinate_leave = on_coordinate_leave

        self._loaded_ym: tuple[int, int] = (0, 0)
        self._selected_cycle: int = 1
        self._selected_week_key: str = ""
        self._week_btns: dict[str, QtWidgets.QPushButton] = {}
        self._summary_expanded: bool = True
        self._summary_compact_mode: bool = False
        self._summary_user_override: Optional[bool] = None
        self._manual_undo_stack: list[dict] = []
        self._asst_view_dirty: bool = False
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)

        # ---- Hidden Legacy Sub-Nav (週班表/依助理/異動 removed from UI; kept for test compatibility) ----
        nav = QtWidgets.QFrame()
        nav.setVisible(False)
        n_lay = QtWidgets.QHBoxLayout(nav)
        n_lay.setContentsMargins(0, 0, 0, 0)

        self._sub_btns: list[QtWidgets.QPushButton] = []
        for idx, lbl in enumerate(["週班表", "依助理", "異動"]):
            b = QtWidgets.QPushButton(lbl)
            b.setVisible(False)
            b.clicked.connect(lambda _c=False, i=idx: self.show_subview(i))
            n_lay.addWidget(b)
            self._sub_btns.append(b)

        self.mode_badge = QtWidgets.QLabel("未排班")
        self.mode_badge.setVisible(False)
        n_lay.addWidget(self.mode_badge)

        self.trial_badge = QtWidgets.QLabel("試排資料")
        self.trial_badge.setVisible(False)
        n_lay.addWidget(self.trial_badge)

        self.incomplete_badge = QtWidgets.QLabel("資料未齊")
        self.incomplete_badge.setVisible(False)
        n_lay.addWidget(self.incomplete_badge)

        self.counting_rules_pill = QtWidgets.QLabel("⏳ 試算口徑待確認")
        self.counting_rules_pill.setVisible(False)
        n_lay.addWidget(self.counting_rules_pill)

        self.diff_pill = QtWidgets.QLabel("")
        self.diff_pill.setVisible(False)
        n_lay.addWidget(self.diff_pill)
        lay.addWidget(nav)

        apple_tool_btn_qss = (
            "QPushButton { background:#F5F5F7; color:#1D1D1F; border:1px solid #E5E5EA; "
            "border-radius:7px; padding:4px 10px; font-size:8.6pt; font-weight:600; }"
            "QPushButton:hover { background:#EBEBF0; }"
            "QPushButton:disabled { color:#AEAEB2; background:#F9F9FB; }"
        )
        self.btn_undo_manual = QtWidgets.QPushButton("↩️ 復原調班")
        self.btn_undo_manual.setToolTip("復原上一步人工填格／調班修改")
        self.btn_undo_manual.setStyleSheet(apple_tool_btn_qss)
        self.btn_undo_manual.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_undo_manual.setEnabled(False)
        self.btn_undo_manual.clicked.connect(self.undo_last_manual_edit)

        self.btn_toggle_summary = QtWidgets.QPushButton("📊 側欄摘要 ◂")
        self.btn_toggle_summary.setToolTip("展開或收合右側助理補／減班摘要")
        self.btn_toggle_summary.setStyleSheet(apple_tool_btn_qss)
        self.btn_toggle_summary.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_summary.clicked.connect(self._toggle_summary_drawer)

        # ---- Hidden Alert Strips (kept populated for assertions, visually hidden) ----
        self.notice_banner = QtWidgets.QLabel("")
        self.notice_banner.setWordWrap(True)
        self.notice_banner.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.notice_banner.setVisible(False)
        lay.addWidget(self.notice_banner)

        self.overflow_alert_lbl = QtWidgets.QLabel("")
        self.overflow_alert_lbl.setWordWrap(True)
        self.overflow_alert_lbl.setMinimumWidth(0)
        self.overflow_alert_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.overflow_alert_lbl.setVisible(False)
        lay.addWidget(self.overflow_alert_lbl)

        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)

        # ---- Subview 0: Ultra-Clean Mon-Sat Weekly Roster + Assistant Status Sidebar ----
        wk_w = QtWidgets.QWidget()
        wk_lay = QtWidgets.QVBoxLayout(wk_w)
        wk_lay.setContentsMargins(0, 0, 0, 0)
        wk_lay.setSpacing(5)

        bar = QtWidgets.QFrame()
        bar.setStyleSheet(
            "QFrame { background:#FFFFFF; border:1px solid #E5E5EA; border-radius:10px; }"
        )
        row_cycle = QtWidgets.QHBoxLayout(bar)
        row_cycle.setContentsMargins(10, 5, 10, 5)
        row_cycle.setSpacing(6)

        cycle_lbl = QtWidgets.QLabel("週期")
        cycle_lbl.setStyleSheet("color:#6E6E73; font-size:8.6pt; font-weight:600; border:none;")
        row_cycle.addWidget(cycle_lbl)
        self.cycle_cb = QtWidgets.QComboBox()
        self.cycle_cb.setMinimumWidth(155)
        self.cycle_cb.setStyleSheet(
            "QComboBox { background:#F5F5F7; color:#1D1D1F; border:1px solid #E5E5EA; "
            "border-radius:7px; padding:3px 8px; font-size:8.6pt; font-weight:600; }"
        )
        self.cycle_cb.currentIndexChanged.connect(self._on_cycle_changed)
        row_cycle.addWidget(self.cycle_cb)

        self.wk_bar_lay = QtWidgets.QHBoxLayout()
        self.wk_bar_lay.setSpacing(4)
        row_cycle.addLayout(self.wk_bar_lay)
        row_cycle.addStretch(1)
        row_cycle.addWidget(self.btn_undo_manual)
        row_cycle.addWidget(self.btn_toggle_summary)
        wk_lay.addWidget(bar)

        # Clean single-line current-week range pill + doctor legend strip
        legend_row = QtWidgets.QHBoxLayout()
        legend_row.setContentsMargins(0, 0, 0, 0)
        legend_row.setSpacing(6)
        self.week_meta_lbl = QtWidgets.QLabel("")
        self.week_meta_lbl.setStyleSheet(
            "background:#EFF6FF; color:#1D4ED8; border:1px solid #BFDBFE; border-radius:8px; "
            "padding:4px 10px; font-size:8.3pt; font-weight:700;"
        )
        self.week_meta_lbl.setMinimumWidth(0)
        self.week_meta_lbl.setVisible(True)
        legend_row.addWidget(self.week_meta_lbl)

        self.doctor_legend_lbl = QtWidgets.QLabel("")
        self.doctor_legend_lbl.setWordWrap(False)
        self.doctor_legend_lbl.setMinimumWidth(0)
        self.doctor_legend_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.doctor_legend_lbl.setStyleSheet(
            "background:#F5F5F7; border:1px solid #E5E5EA; border-radius:8px; "
            "padding:4px 10px; font-size:8.3pt; color:#1D1D1F;"
        )
        legend_row.addWidget(self.doctor_legend_lbl, 1)
        wk_lay.addLayout(legend_row)

        self.wk_splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.wk_splitter.setChildrenCollapsible(False)

        self.wk_scroll = QtWidgets.QScrollArea()
        self.wk_scroll.setWidgetResizable(True)
        self.wk_scroll.setMinimumHeight(180)
        self.wk_scroll.setMinimumWidth(0)
        self.wk_scroll.setStyleSheet("QScrollArea { border:1px solid #E5E5EA; border-radius:10px; background:#FFFFFF; }")
        self.wk_inner = QtWidgets.QWidget()
        self.wk_inner.setStyleSheet("background:#FFFFFF;")
        self.wk_inner.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.wk_grid = QtWidgets.QGridLayout(self.wk_inner)
        self.wk_grid.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.wk_grid.setContentsMargins(0, 0, 0, 0)
        self.wk_grid.setSpacing(0)
        self.wk_scroll.setWidget(self.wk_inner)
        self.wk_splitter.addWidget(self.wk_scroll)

        # Right Decision Helper Sidebar: Assistant Status & 4-Week Cycle Summary
        self.summary_tabs = QtWidgets.QTabWidget()
        self.summary_tabs.setMinimumHeight(110)
        self.summary_tabs.setMinimumWidth(280)

        wk_sum_w = QtWidgets.QWidget()
        wk_sum_lay = QtWidgets.QVBoxLayout(wk_sum_w)
        wk_sum_lay.setContentsMargins(8, 8, 8, 8)
        wk_sum_lay.setSpacing(6)

        sum_bar = QtWidgets.QHBoxLayout()
        sum_bar.setSpacing(6)
        self.manual_shortfall_lbl = QtWidgets.QLabel("")
        self.manual_shortfall_lbl.setWordWrap(True)
        self.manual_shortfall_lbl.setMinimumWidth(0)
        self.manual_shortfall_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.manual_shortfall_lbl.setStyleSheet(
            f"background:#F2F2F7; color:{COLORS['text_muted']}; font-size:8.5pt; font-weight:700; "
            "padding:4px 8px; border-radius:6px;"
        )
        sum_bar.addWidget(self.manual_shortfall_lbl, 1)
        wk_sum_lay.addLayout(sum_bar)

        filter_row = QtWidgets.QHBoxLayout()
        filter_row.setSpacing(8)
        self.chk_show_met_quota = QtWidgets.QCheckBox("顯示已滿班")
        self.chk_show_met_quota.setChecked(False)
        self.chk_show_met_quota.setStyleSheet("font-size:8.5pt; color:#1D1D1F; font-weight:600;")
        self.chk_show_met_quota.toggled.connect(lambda _c: self._render_summary_tables())
        filter_row.addWidget(self.chk_show_met_quota)

        self._sum_hint_lbl = QtWidgets.QLabel("點左側門診卡片調班，排滿自動隱藏")
        self._sum_hint_lbl.setStyleSheet("color:#6E6E73; font-size:8.2pt;")
        filter_row.addWidget(self._sum_hint_lbl)
        filter_row.addStretch(1)
        wk_sum_lay.addLayout(filter_row)

        self.weekly_all_clear_box = QtWidgets.QWidget()
        ac_lay = QtWidgets.QVBoxLayout(self.weekly_all_clear_box)
        ac_lay.setContentsMargins(0, 0, 0, 0)
        ac_lay.setSpacing(8)
        self.weekly_all_clear_lbl = QtWidgets.QLabel("✅ 本週助理目標班數已達標，本週無門診缺口")
        self.weekly_all_clear_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.weekly_all_clear_lbl.setWordWrap(True)
        self.weekly_all_clear_lbl.setStyleSheet(
            "background:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; "
            "border-radius:10px; padding:20px 10px; font-size:9.5pt; font-weight:700;"
        )
        self.weekly_all_clear_lbl.setVisible(False)
        ac_lay.addWidget(self.weekly_all_clear_lbl)
        ac_lay.addStretch(1)
        self.weekly_all_clear_box.setVisible(False)
        wk_sum_lay.addWidget(self.weekly_all_clear_box, 1)

        self.weekly_summary_table = QtWidgets.QTableWidget(0, 5)
        self.weekly_summary_table.setHorizontalHeaderLabels(["助理", "狀態", "實排", "法定", "差額"])
        self.weekly_summary_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Interactive
        )
        self.weekly_summary_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.ResizeMode.Stretch
        )
        self.weekly_summary_table.horizontalHeader().setMinimumSectionSize(40)
        self.weekly_summary_table.verticalHeader().setVisible(False)
        self.weekly_summary_table.verticalHeader().setDefaultSectionSize(28)
        self.weekly_summary_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.weekly_summary_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        wk_sum_lay.addWidget(self.weekly_summary_table, 1)
        self.summary_tabs.addTab(wk_sum_w, "📊 本週摘要")

        cyc_sum_w = QtWidgets.QWidget()
        cyc_sum_lay = QtWidgets.QVBoxLayout(cyc_sum_w)
        cyc_sum_lay.setContentsMargins(8, 8, 8, 8)
        self.cycle_summary_table = QtWidgets.QTableWidget(0, 5)
        self.cycle_summary_table.setHorizontalHeaderLabels(["助理", "四週狀態", "實排", "法定", "差額"])
        self.cycle_summary_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Interactive
        )
        self.cycle_summary_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.ResizeMode.Stretch
        )
        self.cycle_summary_table.horizontalHeader().setMinimumSectionSize(40)
        self.cycle_summary_table.verticalHeader().setVisible(False)
        self.cycle_summary_table.verticalHeader().setDefaultSectionSize(28)
        self.cycle_summary_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cycle_summary_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        cyc_sum_lay.addWidget(self.cycle_summary_table, 1)
        self.summary_tabs.addTab(cyc_sum_w, "📈 四週彙總")

        self.wk_splitter.addWidget(self.summary_tabs)
        self.wk_splitter.setStretchFactor(0, 7)
        self.wk_splitter.setStretchFactor(1, 4)
        self.wk_splitter.setSizes([860, 420])
        wk_lay.addWidget(self.wk_splitter, 1)
        self.stack.addWidget(wk_w)

        # ---- Subview 1: By-Assistant View ----
        asst_w = QtWidgets.QWidget()
        a_lay = QtWidgets.QVBoxLayout(asst_w)
        a_lay.setContentsMargins(0, 0, 0, 0)
        a_lay.setSpacing(6)

        self.balance_banner = QtWidgets.QLabel("")
        self.balance_banner.setWordWrap(True)
        self.balance_banner.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.balance_banner.setStyleSheet(
            f"background:{COLORS['surface_alt']}; color:{COLORS['text']}; padding:6px 10px; "
            f"border:1px solid {COLORS['border']}; border-radius:4px; font-weight:600;"
        )
        a_lay.addWidget(self.balance_banner)

        asst_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)

        self.asst_table = QtWidgets.QTableWidget(0, 10)
        self.asst_table.setHorizontalHeaderLabels([
            "助理",
            "狀態",
            "本週期實排診數",
            "本週期總工時",
            "各週（週日–週六）診數／應排",
            "各週工時（上限）",
            "特休／排休天數",
            "晚班",
            "高負荷",
            "備註",
        ])
        self.asst_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.asst_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.asst_table.verticalHeader().setVisible(False)
        self.asst_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.asst_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.asst_table.itemSelectionChanged.connect(self._on_assistant_row_selected)
        asst_split.addWidget(self.asst_table)

        shift_box = QtWidgets.QWidget()
        sb_lay = QtWidgets.QVBoxLayout(shift_box)
        sb_lay.setContentsMargins(0, 0, 0, 0)
        sb_lay.setSpacing(4)
        self.shift_title = QtWidgets.QLabel("點選上方助理查看班次時間軸：")
        self.shift_title.setObjectName("SectionTitle")
        sb_lay.addWidget(self.shift_title)

        self.shift_table = QtWidgets.QTableWidget(0, 6)
        self.shift_table.setHorizontalHeaderLabels(["日期", "診段", "門診／職務", "時間", "工時", "接班／鎖定備註"])
        self.shift_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.shift_table.verticalHeader().setVisible(False)
        self.shift_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        sb_lay.addWidget(self.shift_table, 1)
        asst_split.addWidget(shift_box)
        asst_split.setSizes([320, 240])
        a_lay.addWidget(asst_split, 1)
        self.stack.addWidget(asst_w)

        # ---- Subview 2: Diff View ----
        diff_w = QtWidgets.QWidget()
        d_lay = QtWidgets.QVBoxLayout(diff_w)
        d_lay.setContentsMargins(0, 0, 0, 0)
        d_lay.setSpacing(6)

        self.diff_summary_lbl = QtWidgets.QLabel("尚未執行重算，或前次無差異紀錄。")
        self.diff_summary_lbl.setObjectName("SectionTitle")
        d_lay.addWidget(self.diff_summary_lbl)

        self.diff_table = QtWidgets.QTableWidget(0, 6)
        self.diff_table.setHorizontalHeaderLabels(["日期", "診段", "門診／職務", "異動類型", "被改派／移除", "新指派"])
        self.diff_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.diff_table.verticalHeader().setVisible(False)
        self.diff_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        d_lay.addWidget(self.diff_table, 1)

        gap_row = QtWidgets.QHBoxLayout()
        self.new_gaps_lbl = QtWidgets.QLabel("新增缺口：無")
        self.new_gaps_lbl.setWordWrap(True)
        self.new_gaps_lbl.setStyleSheet(
            f"background:{COLORS['danger_soft']}; color:{COLORS['danger']}; padding:6px; border-radius:4px;"
        )
        self.resolved_gaps_lbl = QtWidgets.QLabel("已解除缺口：無")
        self.resolved_gaps_lbl.setWordWrap(True)
        self.resolved_gaps_lbl.setStyleSheet(
            f"background:{COLORS['success_soft']}; color:#065F46; padding:6px; border-radius:4px;"
        )
        gap_row.addWidget(self.new_gaps_lbl, 1)
        gap_row.addWidget(self.resolved_gaps_lbl, 1)
        d_lay.addLayout(gap_row)
        self.stack.addWidget(diff_w)

        self.show_subview(0)

    def _handle_open_gaps_clicked(self) -> None:
        if self.on_open_gaps is not None:
            self.on_open_gaps(self._selected_week_key)
        else:
            win = self.window()
            if hasattr(win, "open_gaps_tab"):
                win.open_gaps_tab(self._selected_week_key)

    def _apply_sidebar_layout_mode(self, auto_compact: Optional[bool] = None) -> None:
        if self.wk_splitter.orientation() != QtCore.Qt.Orientation.Horizontal:
            return
        if not self._summary_expanded:
            self.summary_tabs.setVisible(False)
            self.btn_toggle_summary.setText("📊 展開側欄摘要 ▸")
            return
        self.summary_tabs.setVisible(True)
        use_compact = self._summary_compact_mode if auto_compact is None else bool(auto_compact)
        if self._summary_user_override is True:
            use_compact = False
        self._summary_compact_mode = use_compact
        if use_compact:
            self.summary_tabs.setMinimumWidth(240)
            avail_w = max(980, self.width())
            self.wk_splitter.setSizes([max(710, avail_w - 265), 255])
            if hasattr(self, "_sum_hint_lbl"):
                self._sum_hint_lbl.setVisible(False)
            self.btn_toggle_summary.setText("📊 展開完整側欄 ▸")
        else:
            self.summary_tabs.setMinimumWidth(280)
            avail_w = max(980, self.width())
            side_w = min(430, max(310, int(avail_w * 0.32)))
            self.wk_splitter.setSizes([max(600, avail_w - side_w), side_w])
            if hasattr(self, "_sum_hint_lbl"):
                self._sum_hint_lbl.setVisible(True)
            self.btn_toggle_summary.setText("📊 側欄摘要 ◂")

    def _toggle_summary_drawer(self) -> None:
        if self._summary_expanded and self._summary_compact_mode:
            self._summary_user_override = True
            self._summary_compact_mode = False
            self._apply_sidebar_layout_mode(auto_compact=False)
            return
        self._summary_expanded = not self._summary_expanded
        self._summary_user_override = self._summary_expanded
        self._summary_compact_mode = False
        self._apply_sidebar_layout_mode(auto_compact=False)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        want_ori = (
            QtCore.Qt.Orientation.Vertical
            if self.width() < 1100
            else QtCore.Qt.Orientation.Horizontal
        )
        if self.wk_splitter.orientation() != want_ori:
            self.wk_splitter.setOrientation(want_ori)
            if want_ori == QtCore.Qt.Orientation.Horizontal:
                self.summary_tabs.setMinimumWidth(280)
                self.wk_splitter.setSizes([max(520, int(self.width() * 0.66)), max(290, int(self.width() * 0.34))])
            else:
                self.summary_tabs.setMinimumWidth(0)
                self.wk_splitter.setSizes([380, 230])

    # ------------------------------------------------------------------
    # Public Navigation API
    # ------------------------------------------------------------------
    def show_subview(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._sub_btns):
            if i == index:
                btn.setStyleSheet(
                    "QPushButton { background:#FFFFFF; color:#1D1D1F; border:1px solid #E5E5EA; "
                    "border-radius:6px; padding:4px 12px; font-size:8.8pt; font-weight:700; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background:transparent; color:#6E6E73; border:none; "
                    "border-radius:6px; padding:4px 12px; font-size:8.8pt; font-weight:600; }"
                    "QPushButton:hover { color:#1D1D1F; }"
                )
        self.btn_toggle_summary.setVisible(index == 0)
        if index == 1 and getattr(self, "_asst_view_dirty", False):
            self._render_assistant_view()

    def current_week_key(self) -> str:
        return self._selected_week_key

    def current_cycle_index(self) -> int:
        return self._selected_cycle

    def set_active_cycle(self, cycle_idx: int) -> None:
        """Sync ScheduleTab's active 4-week cycle with CalendarTab."""
        c_idx = max(1, int(cycle_idx))
        if c_idx == self._selected_cycle and self._selected_week_key in weeks_in_cycle(c_idx):
            return
        self._selected_cycle = c_idx
        cyc_weeks = weeks_in_cycle(c_idx)
        if self._selected_week_key not in cyc_weeks:
            self._selected_week_key = cyc_weeks[0]
        self._rebuild_cycle_selector(ensure_cycle=c_idx)
        self._render_status_banners()
        self._render_weekly_matrix()
        self._render_summary_tables()
        self._render_assistant_view()
        self._render_diff_view()

    def focus_week(self, week_key: str) -> None:
        """Jump directly to the Sun-Sat week containing `week_key` (date or Sunday ISO)."""
        state = self.get_state()
        self._loaded_ym = (state.year, state.month)
        wk = week_key_for_date(week_key)
        c_idx = cycle_index_for_date(wk)
        self.show_subview(0)

        idx = self.cycle_cb.findData(c_idx)
        if idx < 0:
            self._rebuild_cycle_selector(ensure_cycle=c_idx)
            idx = self.cycle_cb.findData(c_idx)

        self._selected_cycle = c_idx
        self._selected_week_key = wk
        if idx >= 0 and self.cycle_cb.currentIndex() != idx:
            self.cycle_cb.blockSignals(True)
            self.cycle_cb.setCurrentIndex(idx)
            self.cycle_cb.blockSignals(False)
        self._rebuild_week_buttons()
        self._render_status_banners()
        self._render_weekly_matrix()
        self._render_summary_tables()
        self._render_assistant_view()
        self._render_diff_view()

    def _on_print_preview_clicked(self) -> None:
        wk = self._selected_week_key
        if wk:
            self.print_week_requested.emit(wk)
        if self.on_print_preview is not None:
            try:
                sig = inspect.signature(self.on_print_preview)
                if len(sig.parameters) >= 1:
                    self.on_print_preview(wk)
                else:
                    self.on_print_preview()
            except Exception:
                self.on_print_preview()

    # ------------------------------------------------------------------
    # Cycle & Sun-Sat Week Selectors
    # ------------------------------------------------------------------
    def _relevant_cycles(self, state: AppState, ensure_cycle: Optional[int] = None) -> list[int]:
        default_c = default_cycle_index_for_state(state)
        cycles: set[int] = {default_c, default_c + 1}
        if default_c > 1:
            cycles.add(default_c - 1)
        for c in state.clinics:
            if not c.cancelled:
                cycles.add(cycle_index_for_date(c.date))
        if ensure_cycle is not None:
            cycles.add(max(1, int(ensure_cycle)))
        if self._selected_cycle >= 1:
            cycles.add(int(self._selected_cycle))
        if self._selected_week_key:
            try:
                cycles.add(cycle_index_for_date(self._selected_week_key))
            except Exception:
                pass
        return sorted(c for c in cycles if c >= 1) or [1]

    def _rebuild_cycle_selector(self, ensure_cycle: Optional[int] = None) -> None:
        state = self.get_state()
        cycles = self._relevant_cycles(state, ensure_cycle=ensure_cycle)
        if self._selected_cycle not in cycles:
            default_c = default_cycle_index_for_state(state)
            self._selected_cycle = default_c if default_c in cycles else cycles[0]

        self.cycle_cb.blockSignals(True)
        self.cycle_cb.clear()
        cur_idx = 0
        for i, c_idx in enumerate(cycles):
            self.cycle_cb.addItem(_format_cycle_option(c_idx), c_idx)
            if c_idx == self._selected_cycle:
                cur_idx = i
        self.cycle_cb.setCurrentIndex(cur_idx)
        self.cycle_cb.blockSignals(False)

        cyc_weeks = weeks_in_cycle(self._selected_cycle)
        if self._selected_week_key not in cyc_weeks:
            best = cyc_weeks[0]
            for wk in cyc_weeks:
                ok, _ = is_week_data_complete(state, wk)
                if ok:
                    best = wk
                    break
            self._selected_week_key = best

        self._rebuild_week_buttons()

    def _rebuild_week_buttons(self) -> None:
        state = self.get_state()
        clear_layout(self.wk_bar_lay)
        self._week_btns.clear()

        cyc_weeks = weeks_in_cycle(self._selected_cycle)
        if self._selected_week_key not in cyc_weeks:
            self._selected_week_key = cyc_weeks[0]

        for idx, wk in enumerate(cyc_weeks, start=1):
            ok, _missing = is_week_data_complete(state, wk)
            locked = is_week_locked(state, wk)
            prefix = "🔒 " if locked else ""
            btn = QtWidgets.QPushButton(f"{prefix}{_format_short_week_btn(wk, idx)}")
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(
                format_week_label(wk)
                + ("｜已鎖定排休" if locked else "｜排休未鎖定")
                + ("｜資料完整" if ok else "｜資料未齊")
            )
            btn.clicked.connect(lambda _c=False, w=wk: self._select_week(w))
            self.wk_bar_lay.addWidget(btn)
            self._week_btns[wk] = btn

        self._update_week_btn_styles()

    def _on_cycle_changed(self, idx: int) -> None:
        c_idx = self.cycle_cb.itemData(idx)
        if c_idx is None:
            return
        new_c = max(1, int(c_idx))
        changed = new_c != self._selected_cycle
        self._selected_cycle = new_c
        cyc_weeks = weeks_in_cycle(self._selected_cycle)
        if self._selected_week_key not in cyc_weeks:
            self._selected_week_key = cyc_weeks[0]
        if changed:
            self.cycle_changed.emit(self._selected_cycle)
        self._rebuild_week_buttons()
        self._render_status_banners()
        self._render_weekly_matrix()
        self._render_summary_tables()
        self._render_assistant_view()
        self._render_diff_view()

    def _select_week(self, week_key: str) -> None:
        self._selected_week_key = week_key_for_date(week_key)
        self._update_week_btn_styles()
        self._render_status_banners()
        self._render_weekly_matrix()
        self._render_summary_tables()

    def _update_week_btn_styles(self) -> None:
        for wk, btn in self._week_btns.items():
            if wk == self._selected_week_key:
                btn.setStyleSheet(
                    "QPushButton { background:#007AFF; color:#FFFFFF; border:1px solid #007AFF; "
                    "border-radius:7px; padding:4px 10px; font-size:8.6pt; font-weight:700; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background:#F5F5F7; color:#1D1D1F; border:1px solid #E5E5EA; "
                    "border-radius:7px; padding:4px 10px; font-size:8.6pt; font-weight:600; }"
                    "QPushButton:hover { background:#EBEBF0; }"
                )

    # ------------------------------------------------------------------
    # Refresh Entrypoint
    # ------------------------------------------------------------------
    def _adjacent_states(self) -> list[AppState]:
        win = self.window()
        if hasattr(win, "_adjacent_month_states"):
            try:
                return win._adjacent_month_states()
            except Exception:
                return []
        return []

    def refresh(self) -> None:
        state = self.get_state()
        ym_changed = self._loaded_ym != (state.year, state.month)
        if ym_changed or not self._selected_week_key:
            self._loaded_ym = (state.year, state.month)
            win = self.window()
            cal_c = None
            if hasattr(win, "calendar_tab") and hasattr(win.calendar_tab, "get_active_cycle"):
                try:
                    cal_c = int(win.calendar_tab.get_active_cycle())
                except Exception:
                    cal_c = None
            if ym_changed or not self._selected_week_key:
                self._selected_cycle = cal_c if cal_c is not None else default_cycle_index_for_state(state)
                if ym_changed:
                    self._selected_week_key = ""
            self._rebuild_cycle_selector()
        else:
            self._rebuild_cycle_selector(ensure_cycle=self._selected_cycle)

        self._render_status_banners()
        self._render_weekly_matrix()
        self._render_summary_tables()
        self._render_assistant_view()
        self._render_diff_view()

    def _render_status_banners(self) -> None:
        state = self.get_state()
        result = self.get_result()
        wk = self._selected_week_key

        if result is None:
            self.mode_badge.setText("未排班")
            self.mode_badge.setStyleSheet(
                f"background:#E2E8F0; color:{COLORS['text_muted']}; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
        elif not result.has_incumbent:
            self.mode_badge.setText("⛔ 無可行解")
            self.mode_badge.setStyleSheet(
                f"background:{COLORS['danger_soft']}; color:#991B1B; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
        elif result.solve_mode == "manual":
            self.mode_badge.setText("✅ 人工確認")
            self.mode_badge.setStyleSheet(
                f"background:{COLORS['success_soft']}; color:#065F46; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
        elif result.formal_passed:
            self.mode_badge.setText("✅ 正式通過")
            self.mode_badge.setStyleSheet(
                f"background:{COLORS['success_soft']}; color:#065F46; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
        elif result.is_diagnostic or result.solve_mode == "diagnostic":
            self.mode_badge.setText("🔍 診斷試算")
            self.mode_badge.setStyleSheet(
                f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
        elif result.solve_mode == "formal":
            self.mode_badge.setText("⛔ 正式未過")
            self.mode_badge.setStyleSheet(
                f"background:{COLORS['danger_soft']}; color:#991B1B; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
        else:
            self.mode_badge.setText("🧪 試排")
            self.mode_badge.setStyleSheet(
                f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
            )

        self.mode_badge.setVisible(False)
        self.trial_badge.setVisible(False)

        has_pending, pending_tip = _describe_pending_counting_rules(state)
        self.counting_rules_pill.setVisible(False)
        self.counting_rules_pill.setToolTip(pending_tip)

        critical_notices: list[str] = []
        if wk:
            ok, missing_dates = is_week_data_complete(state, wk)
            self.incomplete_badge.setVisible(False)
            if not ok:
                md_str = "、".join(_format_md(d) for d in missing_dates)
                self.incomplete_badge.setText(f"⚠ 資料未齊(缺{len(missing_dates)}日)")
                self.incomplete_badge.setToolTip(f"缺少醫師診次日期：{md_str}")
                critical_notices.append(f"⚠ 資料未齊：尚缺 {md_str}，僅試算已知部分。")
            locked = is_week_locked(state, wk)
            cyc_wks = weeks_in_cycle(self._selected_cycle)
            w_num = (cyc_wks.index(wk) + 1) if wk in cyc_wks else 1
            self.week_meta_lbl.setText(
                f"目前查看：W{w_num}（{format_week_date_range(wk)}｜{'🔒排休已鎖定' if locked else '🔓排休未鎖定'}）"
            )
            self.week_meta_lbl.setVisible(True)
        else:
            self.incomplete_badge.setVisible(False)
            self.week_meta_lbl.setText("")
            self.week_meta_lbl.setVisible(False)

        if result is not None and not result.formal_passed and (
            result.solve_mode in ("formal", "diagnostic")
            or result.formal_status_message == "無法產生符合規則的正式班表"
        ):
            critical_notices.append("🚨 無法產生符合規則的正式班表（請至「🚨 缺口與診斷協調」查看差額與缺口）。")

        if critical_notices:
            self.notice_banner.setText(" ｜ ".join(critical_notices))
        else:
            self.notice_banner.setText("")
        self.notice_banner.setVisible(False)
        self.diff_pill.setVisible(False)

        ov_alerts = list(getattr(result, "weekly_overflow_alerts", None) or []) if result is not None else []
        if ov_alerts:
            total_sug = _deduplicated_annual_leave_days(ov_alerts)
            ov_notice = str(getattr(result, "overflow_notice", "") or "").strip()
            has_daily = any(a.get("alert_kind") == "daily_surplus" for a in ov_alerts)
            has_overflow = any(a.get("alert_kind", "overflow") == "overflow" for a in ov_alerts)
            has_shortfall = any(a.get("alert_kind") in ("shortfall", "cycle_shortfall") for a in ov_alerts)
            if has_daily and has_shortfall:
                prefix = "⚠ 可排日人力過剩／診數不足"
            elif has_daily:
                prefix = "⚠ 可排日人力過剩"
            elif has_overflow and has_shortfall:
                prefix = "⚠ 人力溢出／診數不足"
            elif has_shortfall:
                prefix = "⚠ 診數不足／特休建議"
            else:
                prefix = "⚠ 人力溢出"
            ordered_alerts = sorted(
                ov_alerts,
                key=lambda a: (0 if a.get("alert_kind") == "daily_surplus" else 1),
            )
            compact_parts: list[str] = []
            for a in ordered_alerts[:3]:
                kind = str(a.get("alert_kind") or "overflow")
                w_lbl = str(a.get("week_label") or a.get("week_key", ""))
                sug_d = int(a.get("suggested_annual_leave_days", 0) or 0)
                cred_c = int(a.get("credit_clinics", sug_d * 2) or (sug_d * 2))
                if kind == "daily_surplus":
                    d_lbl = str(a.get("date_label") or a.get("date") or w_lbl)
                    ov_c = int(a.get("day_overflow_slots", a.get("overflow_over_desired", 0)) or 0)
                    docs = a.get("cancelled_doctors") or []
                    d_tag = f"({'/'.join(format_doctor_display(d) for d in docs)}停診)" if docs else ""
                    compact_parts.append(f"{d_lbl}{d_tag}溢{ov_c}診→特休{sug_d}人天({cred_c}診)")
                elif kind == "overflow":
                    ov_c = int(a.get("overflow_over_desired", 0) or 0)
                    docs = a.get("cancelled_doctors") or []
                    d_tag = f"({'/'.join(format_doctor_display(d) for d in docs)}停診)" if docs else ""
                    compact_parts.append(f"{w_lbl}{d_tag}溢{ov_c}診→特休{sug_d}人天({cred_c}診)")
                else:
                    s_short = str(a.get("summary") or f"{w_lbl} 建議特休{sug_d}人天({cred_c}診)").strip()
                    if len(s_short) > 48:
                        s_short = s_short[:47] + "…"
                    compact_parts.append(s_short)
            more_tag = f" 等 {len(ov_alerts)} 項" if len(ov_alerts) > 3 else ""
            rebuilt_notice = _format_deduplicated_overflow_notice(ov_alerts, ov_notice)
            self.overflow_alert_lbl.setText(
                f"{prefix}（共建議特休 {total_sug} 人天＝{total_sug * 2} 診，特休固定每 1 天 2 診）：{' ｜ '.join(compact_parts)}{more_tag}"
            )
            self.overflow_alert_lbl.setToolTip(
                f"{rebuilt_notice}\n請至「📅 醫師／排假月曆」安排助理特休。"
            )
            self.overflow_alert_lbl.setVisible(False)
        else:
            self.overflow_alert_lbl.setVisible(False)

    # ------------------------------------------------------------------
    # Subview 0: Compact At-a-Glance Mon-Sat Weekly Matrix (ZERO Counter)
    # ------------------------------------------------------------------
    def _ordered_week_doctors(self, state: AppState, week_clinics: list[ClinicSession]) -> list[str]:
        docs = list(MAIN_DOCTOR_ORDER)
        extra_docs = {c.doctor_code for c in week_clinics if c.doctor_code not in docs}
        rank = {code: idx for idx, code in enumerate(DOCTOR_ORDER)}
        for code in sorted(extra_docs, key=lambda c: (rank.get(c, 99), c)):
            docs.append(code)
        return docs

    def _render_weekly_matrix(self) -> None:
        state = self.get_state()
        result = self.get_result()
        self.wk_inner.setUpdatesEnabled(False)
        try:
            self._render_weekly_matrix_body(state, result)
        finally:
            self.wk_inner.setUpdatesEnabled(True)

    def _render_weekly_matrix_body(self, state: AppState, result: Optional[ScheduleResult]) -> None:
        clear_layout(self.wk_grid)

        if not self._selected_week_key:
            return

        wk = self._selected_week_key
        dates = week_workdates_mon_sat(wk)
        date_set = set(dates)

        clinics_map: dict[tuple[str, str], list[ClinicSession]] = {}
        week_clinics: list[ClinicSession] = []
        for c in state.active_clinics():
            if c.date in date_set:
                clinics_map.setdefault((c.date, c.period), []).append(c)
                week_clinics.append(c)

        ordered_docs = self._ordered_week_doctors(state, week_clinics)
        doc_rank = {code: i for i, code in enumerate(ordered_docs)}
        gap_map = {g.task_id: g for g in (result.gaps if result else [])}
        holiday_set = set(state.national_holidays)

        # Render compact visible doctor full-name legend (Dr.K 郭俊良 .. Dr.I 林依靜 .. Dr.P 張沛縈)
        legend_chips: list[str] = []
        for code in ordered_docs:
            rule = state.doctor_rules.get(code)
            st_doc = get_doctor_style(code, rule.color if rule else None)
            full_disp = format_doctor_display(code, rule.name if rule else "")
            legend_chips.append(
                f"<span style='background:{st_doc['bg']}; color:{st_doc['fg']}; "
                f"border:1px solid {st_doc['border']}; padding:0px 4px; font-weight:700;'>{full_disp}</span>"
            )
        self.doctor_legend_lbl.setText("醫師對照： " + " &nbsp;".join(legend_chips))

        # ---- Row 0: Landscape Headers — 時段 | 週一..週六 (left -> right) ----
        corner = QtWidgets.QLabel("時段")
        corner.setFixedSize(56, 32)
        corner.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        corner.setStyleSheet(
            "background:#F5F5F7; color:#1D1D1F; font-size:8.8pt; font-weight:700; padding:2px; border:1px solid #E5E5EA;"
        )
        self.wk_grid.addWidget(corner, 0, 0)
        self.wk_grid.setColumnStretch(0, 0)
        self.wk_grid.setRowStretch(0, 0)

        day_statuses: dict[str, str] = {}
        for col_i, date_str in enumerate(dates, start=1):
            d_status = date_data_status(state, date_str)
            day_statuses[date_str] = d_status
            is_hol = date_str in holiday_set

            hdr_cell = QtWidgets.QFrame()
            hdr_cell.setFixedHeight(32)
            hdr_bg = "#FFF7ED" if is_hol else ("#FEF3C7" if d_status == "unprovided" else "#F5F5F7")
            hdr_cell.setStyleSheet(f"QFrame {{ background:{hdr_bg}; border:1px solid #E5E5EA; }}")
            hl_lay = QtWidgets.QHBoxLayout(hdr_cell)
            hl_lay.setContentsMargins(4, 3, 4, 3)
            hl_lay.setSpacing(4)
            hl_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

            d_lbl = QtWidgets.QLabel(f"<b>週{weekday_zh_for_date(date_str)} {_format_md(date_str)}</b>")
            d_lbl.setStyleSheet("color:#1D1D1F; font-size:8.8pt; border:none; background:transparent;")
            hl_lay.addWidget(d_lbl)
            if is_hol:
                hol_name = state.holiday_dates.get(date_str, "國假")
                h_tag = QtWidgets.QLabel(f"🎌{hol_name}")
                h_tag.setStyleSheet("color:#B45309; font-size:7.8pt; font-weight:700; border:none; background:transparent;")
                hl_lay.addWidget(h_tag)
            if d_status == "unprovided":
                u_tag = QtWidgets.QLabel("待確認")
                u_tag.setStyleSheet(
                    f"background:{COLORS['warning_soft']}; color:#92400E; font-size:7.6pt; "
                    "font-weight:700; padding:0px 3px; border-radius:2px; border:none;"
                )
                hl_lay.addWidget(u_tag)
            elif d_status == "confirmed_closed":
                c_tag = QtWidgets.QLabel("休診")
                c_tag.setStyleSheet(f"color:{COLORS['text_muted']}; font-size:7.6pt; border:none; background:transparent;")
                hl_lay.addWidget(c_tag)

            self.wk_grid.addWidget(hdr_cell, 0, col_i)
            self.wk_grid.setColumnStretch(col_i, 1)

        # ---- Rows 1..3: 早班 (AM) / 午班 (PM) / 晚班 (EVE) top -> bottom ----
        period_meta = {
            "AM": ("☀\n早班", "#FEFCE8", "#854D0E"),
            "PM": ("☀\n午班", "#FFF7ED", "#9A3412"),
            "EVE": ("🌙\n晚班", "#F5F3FF", "#5B21B6"),
        }

        for r_idx, period in enumerate(PERIODS, start=1):
            p_txt, p_bg, p_fg = period_meta.get(period, (PERIOD_LABELS.get(period, period), "#F5F5F7", "#1D1D1F"))
            p_cell = QtWidgets.QLabel(p_txt)
            p_cell.setFixedWidth(56)
            p_cell.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            p_cell.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Minimum)
            p_cell.setStyleSheet(
                f"background:{p_bg}; color:{p_fg}; font-size:8.8pt; font-weight:700; "
                "padding:4px 2px; border:1px solid #E5E5EA;"
            )
            self.wk_grid.addWidget(p_cell, r_idx, 0)
            self.wk_grid.setRowStretch(r_idx, 0)

            for col_i, date_str in enumerate(dates, start=1):
                d_status = day_statuses[date_str]
                slot = QtWidgets.QFrame()
                slot.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
                slot.setStyleSheet("QFrame { background:#FFFFFF; border:1px solid #E5E5EA; }")
                sl = QtWidgets.QVBoxLayout(slot)
                sl.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
                sl.setContentsMargins(5, 5, 5, 5)
                sl.setSpacing(5)
                sl.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

                slot_ok, slot_reason = is_clinic_slot_allowed(date_str, period)
                day_p = sorted(
                    clinics_map.get((date_str, period), []),
                    key=lambda x: (doc_rank.get(x.doctor_code, 99), x.start_time, x.id),
                )

                if not slot_ok:
                    slot.setStyleSheet("QFrame { background:#F5F5F7; border:1px solid #E5E5EA; }")
                    slot.setToolTip(slot_reason)
                    locked_lbl = QtWidgets.QLabel("🔒 固定休診")
                    locked_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    locked_lbl.setStyleSheet(
                        "color:#8E8E93; font-size:8.5pt; font-weight:600; padding:6px 4px; border:none;"
                    )
                    sl.addWidget(locked_lbl)
                elif d_status == "unprovided":
                    pend = QtWidgets.QLabel("待確認")
                    pend.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    pend.setStyleSheet(
                        f"color:#92400E; background:{COLORS['warning_soft']}; font-size:8.5pt; font-weight:700; "
                        "padding:6px 4px; border-radius:6px; border:none;"
                    )
                    sl.addWidget(pend)
                elif not day_p:
                    closed_lbl = QtWidgets.QLabel("/")
                    closed_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    closed_lbl.setStyleSheet("color:#D1D1D6; font-size:11pt; font-weight:700; padding:6px; border:none;")
                    sl.addWidget(closed_lbl)
                else:
                    for cl in day_p:
                        doc_rule = state.doctor_rules.get(cl.doctor_code)
                        st = get_doctor_style(cl.doctor_code, doc_rule.color if doc_rule else None)
                        has_gap = cl.id in gap_map
                        is_ik_shared = bool(getattr(cl, "ik_shared", False))
                        bg = "#FFF1F2" if has_gap else st["bg"]
                        bdr = "#FDA4AF" if has_gap else ("#C4B5FD" if is_ik_shared else st["border"])

                        card = _ClickableCard()
                        card.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
                        card.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

                        assigned = result.clinic_assignments.get(cl.id, []) if result else []
                        lock_set = set(cl.locked_assistants)
                        names: list[str] = []
                        for n in assigned:
                            asst_obj = state.assistants.get(n)
                            tag = f"🔒{n}" if n in lock_set else n
                            if asst_obj is not None and getattr(asst_obj, "is_trainee", False):
                                tag += "(見習)"
                            names.append(tag)
                        staff_txt = "、".join(names) if names else "（未排）"

                        doc_short = format_doctor_display(cl.doctor_code)
                        doc_full = format_doctor_display(cl.doctor_code, doc_rule.name if doc_rule else "")
                        req_txt = format_clinic_staff_requirement(
                            cl.min_staff, cl.desired_staff, cl.designated_min_count, cl.doctor_code
                        )
                        special_t = _is_special_start_time(cl, state)
                        time_tag = f" <b style='color:#B45309; background:#FEF3C7;'>{cl.start_time}</b>" if special_t else ""

                        g_rec = gap_map.get(cl.id)
                        if g_rec is not None:
                            missing = max(
                                int(getattr(g_rec, "short_min", 0) or 0),
                                int(getattr(g_rec, "short_indep", 0) or 0),
                                int(getattr(g_rec, "short_desig", 0) or 0),
                                int(getattr(g_rec, "short_role", 0) or 0),
                            )
                            gap_msg = f"⚠ 缺 {missing} 位助理 · 點此補人" if missing > 0 else "⚠ 缺助理 · 點此補人"
                            gap_html = f"<br><b style='color:#DC2626;'>{gap_msg}</b>"
                        else:
                            gap_html = ""

                        tip_prefix = (
                            "Dr.I 林依靜（前半）＋ Dr.K 郭俊良（後半）｜I+K 共用診（只算 1 診，同一組助理）"
                            if is_ik_shared
                            else f"{doc_full}｜{cl.start_time}–{cl.end_time}｜{req_txt}"
                        )
                        card.setToolTip(
                            tip_prefix
                            + (f"｜{cl.start_time}–{cl.end_time}｜{req_txt}" if is_ik_shared else "")
                            + ("｜高負荷診次" if cl.is_high_load else "")
                            + f"\n已排：{staff_txt}"
                            + (f"\n缺口：{g_rec.summary}（{g_rec.reason}）" if g_rec else "")
                            + ("\n（點擊可直接人工填入／移除人員，亦可切換進階編輯）" if result else "\n（點擊可編輯時間、人力與鎖定人員）")
                        )

                        if is_ik_shared:
                            card.setStyleSheet(
                                f"_ClickableCard {{ background:#FFFFFF; border:1px solid {bdr}; border-radius:8px; }}"
                            )
                            c_lay = QtWidgets.QVBoxLayout(card)
                            c_lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
                            c_lay.setContentsMargins(0, 0, 0, 0)
                            c_lay.setSpacing(0)

                            top_band = QtWidgets.QFrame()
                            top_band.setStyleSheet(
                                "QFrame { background:#F3E8FF; border:none; border-bottom:1px solid #E9D5FF; "
                                "border-top-left-radius:7px; border-top-right-radius:7px; }"
                            )
                            tb_lay = QtWidgets.QVBoxLayout(top_band)
                            tb_lay.setContentsMargins(7, 4, 7, 4)
                            tb_lay.setSpacing(0)
                            top_lbl = QtWidgets.QLabel(
                                "<b style='color:#6B21A8;'>Dr.I</b> "
                                "<span style='color:#7E22CE; font-size:7.8pt;'>前半 · I+K 共用診</span>"
                            )
                            top_lbl.setStyleSheet("border:none; background:transparent; font-size:8.5pt;")
                            tb_lay.addWidget(top_lbl)
                            c_lay.addWidget(top_band)

                            bot_band = QtWidgets.QFrame()
                            bot_bg = "#FFF1F2" if has_gap else "#DCFCE7"
                            bot_band.setStyleSheet(
                                f"QFrame {{ background:{bot_bg}; border:none; "
                                "border-bottom-left-radius:7px; border-bottom-right-radius:7px; }}"
                            )
                            bb_lay = QtWidgets.QVBoxLayout(bot_band)
                            bb_lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
                            bb_lay.setContentsMargins(7, 5, 7, 6)
                            bb_lay.setSpacing(0)
                            line_lbl = QtWidgets.QLabel(
                                f"<div style='line-height:1.25;'><b style='color:#166534;'>{doc_short}</b>{time_tag}<br>"
                                f"<span style='color:#1D1D1F;'>{staff_txt}</span>{gap_html}</div>"
                            )
                            line_lbl.setWordWrap(True)
                            line_lbl.setSizePolicy(
                                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.MinimumExpanding
                            )
                            line_lbl.setStyleSheet("border:none; background:transparent; font-size:8.8pt;")
                            bb_lay.addWidget(line_lbl)
                            c_lay.addWidget(bot_band)
                            card.setMinimumHeight(max(58, top_band.sizeHint().height() + line_lbl.sizeHint().height() + 14))
                        else:
                            card.setStyleSheet(
                                f"QFrame {{ background:{bg}; border:1px solid {bdr}; border-radius:8px; }}"
                            )
                            c_lay = QtWidgets.QVBoxLayout(card)
                            c_lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
                            c_lay.setContentsMargins(7, 6, 7, 7)
                            c_lay.setSpacing(2)

                            use_two_lines = (len(names) >= 3) or (special_t and len(names) >= 2)
                            sep = "<br>" if use_two_lines else " "
                            base_min_h = 44 if use_two_lines else 28
                            if g_rec is not None:
                                base_min_h += 18

                            line_lbl = QtWidgets.QLabel(
                                f"<div style='line-height:1.25;'><b style='color:{st['fg']};'>{doc_short}</b>{time_tag}{sep}"
                                f"<span style='color:#1D1D1F;'>{staff_txt}</span>{gap_html}</div>"
                            )
                            line_lbl.setWordWrap(True)
                            line_lbl.setSizePolicy(
                                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.MinimumExpanding
                            )
                            line_lbl.setStyleSheet("border:none; background:transparent; font-size:8.8pt;")
                            c_lay.addWidget(line_lbl)
                            card.setMinimumHeight(max(base_min_h, line_lbl.sizeHint().height() + 14))

                        card.clicked.connect(lambda clinic=cl: self._open_clinic_editor(clinic))
                        sl.addWidget(card)

                self.wk_grid.addWidget(slot, r_idx, col_i)

        spacer_w = QtWidgets.QWidget()
        spacer_w.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        self.wk_grid.addWidget(spacer_w, 4, 0, 1, len(dates) + 1)
        self.wk_grid.setRowStretch(4, 1)

    # ------------------------------------------------------------------
    # Weekly & 4-Week Cycle Summaries (consuming compute_schedule_summaries)
    # ------------------------------------------------------------------
    def _render_summary_tables(self) -> None:
        state = self.get_state()
        result = self.get_result()
        adj = self._adjacent_states()
        wk = self._selected_week_key
        cyc_weeks = weeks_in_cycle(self._selected_cycle)

        summaries = _get_cycle_summaries(state, result, adj, cyc_weeks)
        weekly_rows = [r for r in summaries["weekly_quota_rows"] if r["week_key"] == wk]
        cycle_rows = [r for r in summaries["cycle_summary_rows"] if r["cycle_index"] == self._selected_cycle]

        res_wk_map = {
            (r.get("assistant_name"), r.get("week_key")): r
            for r in (getattr(result, "weekly_quota_rows", None) or [])
        }
        res_cyc_map = {
            (r.get("assistant_name"), r.get("cycle_index")): r
            for r in (getattr(result, "cycle_summary_rows", None) or [])
        }

        solved_wk_set = (
            set(result.target_week_keys)
            if (result is not None and result.target_week_keys)
            else set(cyc_weeks)
        )
        in_scope_weekly_rows = [
            r for r in summaries["weekly_quota_rows"] if r.get("week_key") in solved_wk_set
        ]

        has_incumbent = result is not None and bool(getattr(result, "has_incumbent", True))
        wk_data_complete = bool(weekly_rows) and all(bool(r.get("data_complete")) for r in weekly_rows)
        wk_in_scope = result is not None and wk in solved_wk_set
        wk_gaps = [
            g for g in (getattr(result, "gaps", None) or [])
            if getattr(g, "date", "") and week_key_for_date(g.date) == wk
        ]
        wk_gap_clinics, wk_gap_seats = compute_gap_shortage_totals(wk_gaps)
        cyc_gap_clinics, cyc_gap_seats = compute_gap_shortage_totals(getattr(result, "gaps", None) or [])

        if hasattr(self, "manual_shortfall_lbl"):
            if result is None:
                self.manual_shortfall_lbl.setText("尚未排班")
                self.manual_shortfall_lbl.setStyleSheet(
                    f"background:#E2E8F0; color:{COLORS['text_muted']}; font-size:8.5pt; font-weight:700; "
                    "padding:2px 8px; border-radius:4px;"
                )
            elif not has_incumbent:
                self.manual_shortfall_lbl.setText("⛔ 本週無可行解")
                self.manual_shortfall_lbl.setStyleSheet(
                    f"background:{COLORS['danger_soft']}; color:{COLORS['danger']}; font-size:8.5pt; font-weight:700; "
                    "padding:2px 8px; border-radius:4px;"
                )
            else:
                wk_sf_clinics, wk_sf_rows = (
                    compute_shortfall_totals(weekly_rows) if wk_in_scope else (0, 0)
                )
                cyc_sf_clinics, cyc_sf_rows = compute_shortfall_totals(in_scope_weekly_rows)
                if cyc_sf_clinics > 0:
                    wk_tail = (
                        f"｜本週待補 {wk_sf_clinics} 班（{wk_sf_rows} 人）"
                        if wk_in_scope
                        else "｜本週未納入本次部分求解"
                    )
                    self.manual_shortfall_lbl.setText(
                        f"⚠ 週差額：{cyc_sf_clinics} 班（{cyc_sf_rows} 人週）{wk_tail}"
                    )
                    self.manual_shortfall_lbl.setStyleSheet(
                        f"background:{COLORS['danger_soft']}; color:{COLORS['danger']}; font-size:8.5pt; font-weight:700; "
                        "padding:2px 8px; border-radius:4px;"
                    )
                elif not wk_in_scope:
                    self.manual_shortfall_lbl.setText("✅ 週差額：0 班｜本週未納入本次部分求解")
                    self.manual_shortfall_lbl.setStyleSheet(
                        "background:#F2F2F7; color:#6E6E73; font-size:8.5pt; font-weight:700; padding:2px 8px; border-radius:4px;"
                    )
                elif not wk_data_complete:
                    self.manual_shortfall_lbl.setText("✅ 週差額：0 班｜本週資料未齊")
                    self.manual_shortfall_lbl.setStyleSheet(
                        f"background:{COLORS['warning_soft']}; color:#B45309; font-size:8.5pt; font-weight:700; padding:2px 8px; border-radius:4px;"
                    )
                elif wk_gap_clinics > 0:
                    self.manual_shortfall_lbl.setText(
                        f"⚠ 週差額：0 班（本週仍有 {wk_gap_clinics} 診待補人）"
                    )
                    self.manual_shortfall_lbl.setStyleSheet(
                        f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8.5pt; font-weight:700; padding:2px 8px; border-radius:4px;"
                    )
                elif cyc_gap_clinics > 0:
                    self.manual_shortfall_lbl.setText(
                        f"⚠ 週差額：0 班（整週期仍有 {cyc_gap_clinics} 診待補人）"
                    )
                    self.manual_shortfall_lbl.setStyleSheet(
                        f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8.5pt; font-weight:700; padding:2px 8px; border-radius:4px;"
                    )
                else:
                    self.manual_shortfall_lbl.setText("✅ 週差額：0 班（助理目標已達標）")
                    self.manual_shortfall_lbl.setStyleSheet(
                        f"background:{COLORS['success_soft']}; color:#065F46; font-size:8.5pt; font-weight:700; "
                        "padding:2px 8px; border-radius:4px;"
                    )

        wk_in_solve_scope = (result is None) or (wk in solved_wk_set)

        def _wk_needs_fill(r: dict) -> bool:
            if not wk_in_solve_scope:
                return False
            rr = res_wk_map.get((r["assistant_name"], r["week_key"])) or {}
            p11 = bool(rr.get("proviso_11_applied", r.get("proviso_11_applied", False)))
            if r.get("negative_target"):
                return True
            return bool(r.get("data_complete") and not p11 and (int(r.get("shortfall", 0)) > 0 or int(r.get("delta", 0)) < 0))

        def _wk_over_quota(r: dict) -> bool:
            return bool(
                wk_in_solve_scope
                and r.get("data_complete")
                and int(r.get("delta", 0)) > 0
                and not _wk_needs_fill(r)
            )

        def _wk_sort_key(r: dict) -> tuple[int, int, str]:
            d = int(r.get("delta", 0))
            if _wk_needs_fill(r) or (wk_in_solve_scope and d < 0):
                short_amt = max(int(r.get("shortfall", 0)), abs(d) if d < 0 else 0)
                return (0, -short_amt, r["assistant_name"])
            if _wk_over_quota(r):
                return (1, -d, r["assistant_name"])
            return (2, 0, r["assistant_name"])

        weekly_rows.sort(key=_wk_sort_key)

        if result is not None and not self.chk_show_met_quota.isChecked():
            display_rows = [
                r
                for r in weekly_rows
                if _wk_needs_fill(r)
                or (wk_in_solve_scope and r.get("data_complete") and int(r.get("delta", 0)) != 0)
            ]
        else:
            display_rows = weekly_rows

        show_empty_state = result is not None and len(display_rows) == 0
        if show_empty_state:
            if not has_incumbent:
                self.weekly_all_clear_lbl.setText("⛔ 本週無可行解（請點上方「🚨 缺人診次」或「⚙️ 設定 → 🚨 缺口與診斷協調」）")
                self.weekly_all_clear_lbl.setStyleSheet(
                    "background:#FFF1F2; color:#DC2626; border:1px solid #FDA4AF; "
                    "border-radius:10px; padding:18px 10px; font-size:9.3pt; font-weight:700;"
                )
            elif not wk_in_scope:
                self.weekly_all_clear_lbl.setText("ℹ️ 本週未納入本次部分求解")
                self.weekly_all_clear_lbl.setStyleSheet(
                    "background:#F2F2F7; color:#6E6E73; border:1px solid #E5E5EA; "
                    "border-radius:10px; padding:18px 10px; font-size:9.3pt; font-weight:700;"
                )
            elif not wk_data_complete:
                self.weekly_all_clear_lbl.setText("⚠ 本週醫師門診資料尚未齊全")
                self.weekly_all_clear_lbl.setStyleSheet(
                    "background:#FFF7ED; color:#B45309; border:1px solid #FDBA74; "
                    "border-radius:10px; padding:18px 10px; font-size:9.3pt; font-weight:700;"
                )
            elif wk_gap_clinics > 0:
                seat_txt = f"（缺 {wk_gap_seats} 人次）" if wk_gap_seats > 0 else ""
                self.weekly_all_clear_lbl.setText(
                    f"⚠ 本週助理目標班數已達標\n但本週仍有 {wk_gap_clinics} 診門診待補人{seat_txt}"
                )
                self.weekly_all_clear_lbl.setStyleSheet(
                    "background:#FFF7ED; color:#92400E; border:1px solid #FDBA74; "
                    "border-radius:10px; padding:16px 10px; font-size:9.3pt; font-weight:700;"
                )
            elif cyc_gap_clinics > 0:
                self.weekly_all_clear_lbl.setText(
                    f"ℹ️ 本週助理目標班數已達標\n（本週無缺口，整週期仍有 {cyc_gap_clinics} 診待補人）"
                )
                self.weekly_all_clear_lbl.setStyleSheet(
                    "background:#EFF6FF; color:#1E40AF; border:1px solid #BFDBFE; "
                    "border-radius:10px; padding:16px 10px; font-size:9.2pt; font-weight:700;"
                )
            else:
                self.weekly_all_clear_lbl.setText("✅ 本週助理目標班數已達標，本週無門診缺口")
                self.weekly_all_clear_lbl.setStyleSheet(
                    "background:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; "
                    "border-radius:10px; padding:18px 10px; font-size:9.5pt; font-weight:700;"
                )
        self.weekly_all_clear_box.setVisible(show_empty_state)
        self.weekly_all_clear_lbl.setVisible(show_empty_state)
        self.weekly_summary_table.setVisible(not show_empty_state)

        if self._summary_user_override is None and self.summary_tabs.currentIndex() == 0:
            self._apply_sidebar_layout_mode(auto_compact=show_empty_state)

        self.weekly_summary_table.setRowCount(len(display_rows))
        for r_i, row in enumerate(display_rows):
            res_row = res_wk_map.get((row["assistant_name"], row["week_key"])) or {}
            is_proviso_11 = bool(res_row.get("proviso_11_applied", row.get("proviso_11_applied", False)))
            sched_str = (
                "、".join(_format_md(d) for d in row["scheduled_off_dates"])
                if row["scheduled_off_dates"]
                else ("整週特休" if row.get("is_full_week_annual_leave") else "未選排休")
            )
            delta_val = int(row["delta"])

            row_bg: Optional[str] = None
            status_fg: Optional[str] = None
            status_bold = False
            if not row["data_complete"]:
                status_txt = "資料未齊"
            elif not wk_in_solve_scope:
                status_txt = "未納入本次求解"
            elif row.get("negative_target"):
                status_txt = "法定待確認"
                row_bg = "#FFF1F2"
                status_fg = "#DC2626"
                status_bold = True
            elif is_proviso_11:
                status_txt = "11 診但書（四週平衡）"
                row_bg = "#E0F2FE"
                status_fg = "#0369A1"
            elif delta_val < 0:
                status_txt = f"未滿法定班數（尚差 {abs(delta_val)} 診）"
                row_bg = "#FFF1F2"
                status_fg = "#DC2626"
                status_bold = True
            elif delta_val > 0 and result is not None:
                status_txt = f"⚠ 超排 +{delta_val} 診"
                row_bg = "#FFF7ED"
                status_fg = "#B45309"
                status_bold = True
            elif row.get("is_full_week_annual_leave"):
                status_txt = "整週特休"
                if result is not None:
                    status_fg = "#16A34A"
            elif result is not None and delta_val == 0:
                status_txt = "✓ 已達法定班數"
                status_fg = "#16A34A"
            else:
                status_txt = f"法定 {row['required_clinics']} 診"

            delta_str = f"+{delta_val}" if delta_val > 0 else str(delta_val)
            tip_txt = (
                f"排休：{sched_str}｜特休 {row['annual_leave_days']} 天（折 {row['annual_credit']} 診）"
                f"｜國假折 {row['holiday_credit']} 診｜合計 {row['total_counted']} 診"
            )
            vals = [
                row["assistant_name"],
                status_txt,
                str(row["actual_clinics"]),
                str(row["required_clinics"]),
                delta_str,
            ]
            for c_i, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                it.setToolTip(tip_txt)
                if c_i != 1:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                else:
                    it.setTextAlignment(
                        QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
                    )
                if row_bg:
                    it.setBackground(QtGui.QColor(row_bg))
                if c_i in (1, 4) and status_fg:
                    it.setForeground(QtGui.QColor(status_fg))
                    if status_bold:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                self.weekly_summary_table.setItem(r_i, c_i, it)
        self.weekly_summary_table.resizeColumnsToContents()
        self.weekly_summary_table.setColumnWidth(0, max(68, self.weekly_summary_table.columnWidth(0) + 8))

        cycle_rows.sort(
            key=lambda r: (
                0 if (int(r.get("shortfall", 0)) > 0 or (r["all_data_complete"] and int(r["delta"]) < 0)) else 1,
                -int(r.get("shortfall", 0)),
                int(r["delta"]),
                r["assistant_name"],
            )
        )
        self.cycle_summary_table.setRowCount(len(cycle_rows))
        for r_i, row in enumerate(cycle_rows):
            res_crow = res_cyc_map.get((row["assistant_name"], row["cycle_index"])) or {}
            delta_val = int(row["delta"])
            cyc_row_bg: Optional[str] = None
            cyc_fg: Optional[str] = None
            cyc_bold = False
            if not row["all_data_complete"]:
                cyc_status_txt = f"資料未齊（{row['complete_weeks']}/{row['weeks_in_scope']}週）"
            elif delta_val < 0:
                cyc_status_txt = f"未滿法定班數（尚差 {abs(delta_val)} 診）"
                cyc_row_bg = "#FFF1F2"
                cyc_fg = "#DC2626"
                cyc_bold = True
            elif delta_val > 0 and result is not None:
                cyc_status_txt = f"⚠ 超排 +{delta_val} 診"
                cyc_row_bg = "#FFF7ED"
                cyc_fg = "#B45309"
                cyc_bold = True
            elif result is not None and delta_val == 0:
                cyc_status_txt = "✓ 已達法定班數"
                cyc_fg = "#16A34A"
            else:
                cyc_status_txt = str(res_crow.get("summary_text") or row["summary_text"])

            delta_str = f"+{delta_val}" if delta_val > 0 else str(delta_val)
            cyc_tip = (
                f"第 {row['cycle_index']} 週期 ({_format_md(row['cycle_start'])}–{_format_md(row['cycle_end'])})｜"
                f"{row['complete_weeks']}/{row['weeks_in_scope']} 週完整｜"
                f"特休 {row['annual_leave_days']} 天（折 {row['annual_credit']} 診）｜"
                f"國假折 {row['holiday_credit']} 診｜合計 {row['total_counted']} 診"
            )
            vals = [
                row["assistant_name"],
                cyc_status_txt,
                str(row["actual_clinics"]),
                str(row["required_clinics"]),
                delta_str,
            ]
            for c_i, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                it.setToolTip(cyc_tip)
                if c_i != 1:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                else:
                    it.setTextAlignment(
                        QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
                    )
                if cyc_row_bg:
                    it.setBackground(QtGui.QColor(cyc_row_bg))
                if c_i in (1, 4) and cyc_fg:
                    it.setForeground(QtGui.QColor(cyc_fg))
                    if cyc_bold:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                self.cycle_summary_table.setItem(r_i, c_i, it)
        self.cycle_summary_table.resizeColumnsToContents()
        self.cycle_summary_table.setColumnWidth(0, max(68, self.cycle_summary_table.columnWidth(0) + 8))

    def _open_clinic_editor(self, clinic: ClinicSession) -> None:
        state = self.get_state()
        result = self.get_result()
        if result is not None and getattr(result, "has_incumbent", True) and not state.finalized:
            self.open_clinic_cell_editor(clinic.id, show_modal=True)
            return
        self._open_advanced_clinic_editor(clinic)

    def _open_advanced_clinic_editor(self, clinic: ClinicSession) -> None:
        ClinicEditorDialog(self, self.get_state(), self.get_result(), self.on_state_changed, clinic=clinic).exec()

    def open_clinic_cell_editor(
        self,
        clinic_id: str,
        show_modal: bool = True,
    ) -> Optional[ManualClinicCellEditorDialog]:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法人工調班。")
            return None
        dlg = ManualClinicCellEditorDialog(
            parent=self,
            get_state=self.get_state,
            get_result=self.get_result,
            clinic_id=clinic_id,
            cycle_idx=self._selected_cycle,
            adjacent_states=self._adjacent_states(),
            on_manual_result_updated=self._on_manual_result_updated,
            on_open_advanced_editor=self._open_advanced_clinic_editor,
            on_undo=self.undo_last_manual_edit,
            can_undo=lambda: bool(self._manual_undo_stack),
            on_state_changed=self.on_state_changed,
            on_coordinate_leave=self.on_coordinate_leave,
        )
        if show_modal:
            dlg.exec()
        return dlg

    def clear_manual_undo_stack(self) -> None:
        self._manual_undo_stack.clear()
        self._update_undo_button()

    def _update_undo_button(self) -> None:
        if hasattr(self, "btn_undo_manual"):
            state = self.get_state()
            self.btn_undo_manual.setEnabled(bool(self._manual_undo_stack) and not state.finalized)

    def undo_last_manual_edit(self) -> bool:
        state = self.get_state()
        if state.finalized or not self._manual_undo_stack:
            return False
        prev_dict = self._manual_undo_stack.pop()
        prev_res = ScheduleResult.from_dict(prev_dict)
        adj = self._adjacent_states()
        if check_result_freshness(state, prev_res, adjacent_states=adj)[0] != "fresh":
            chk_wks = prev_res.target_week_keys or weeks_in_cycle(self._selected_cycle)
            undo_conflicts = _find_non_overridable_conflicts(
                state, prev_res.clinic_assignments, chk_wks, adj
            )
            if undo_conflicts:
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(
                        self,
                        "無法復原至已衝突班表",
                        "復原目標班表與目前請假／休診紀錄衝突：\n" + "\n".join(undo_conflicts[:6]),
                    )
                self._update_undo_button()
                return False
            prev_mode = prev_res.solve_mode
            prev_res = rebuild_result_after_manual_edits(
                state,
                prev_res,
                prev_res.clinic_assignments,
                adjacent_states=adj,
                target_week_keys=prev_res.target_week_keys or None,
                validate_assignments=False,
            )
            prev_res.solve_mode = prev_mode
        ok = self._on_manual_result_updated(prev_res, record_undo=False)
        if not ok:
            self._manual_undo_stack.append(prev_dict)
        self._update_undo_button()
        return ok

    def _on_manual_result_updated(self, new_result: ScheduleResult, *, record_undo: bool = True) -> bool:
        prev_snapshot = self.get_result().to_dict() if (record_undo and self.get_result() is not None) else None
        ok = True
        if self.on_manual_result_updated is not None:
            res = self.on_manual_result_updated(new_result)
            ok = True if res is None else bool(res)
        else:
            win = self.window()
            if hasattr(win, "apply_manual_result"):
                res = win.apply_manual_result(new_result)
                ok = True if res is None else bool(res)
        if ok and prev_snapshot is not None:
            self._manual_undo_stack.append(prev_snapshot)
            if len(self._manual_undo_stack) > 20:
                self._manual_undo_stack.pop(0)
        self._update_undo_button()
        return ok

    # ------------------------------------------------------------------
    # Subview 1: By-Assistant View
    # ------------------------------------------------------------------
    def _render_assistant_view(self) -> None:
        if self.stack.currentIndex() != 1:
            self._asst_view_dirty = True
            return
        self._asst_view_dirty = False
        state = self.get_state()
        result = self.get_result()
        adj = self._adjacent_states()
        assts = state.visible_assistants()
        self.asst_table.setRowCount(len(assts))

        month_wks = weeks_in_cycle(self._selected_cycle)
        cyc_date_set = {d for wk in month_wks for d in week_dates_sun_sat(wk)}
        cs, ce = cycle_date_range(self._selected_cycle)
        cyc_range_str = f"第 {self._selected_cycle} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day}｜四週變形班表)"
        summaries = _get_cycle_summaries(state, result, adj, month_wks)
        high_load_keys = {
            (c.date, c.period, c.doctor_code)
            for c in state.active_clinics()
            if c.is_high_load
        }
        by_asst_wk: dict[str, list[dict]] = {}
        for row in summaries["weekly_quota_rows"]:
            by_asst_wk.setdefault(row["assistant_name"], []).append(row)

        if result:
            active_regulars = [
                a for a in state.active_assistants()
                if a.name in result.assistant_stats and not getattr(a, "is_trainee", False)
            ]
            cyc_clinics_list: list[int] = []
            cyc_hours_list: list[float] = []
            for a_obj in active_regulars:
                st_a = result.assistant_stats[a_obj.name]
                a_shifts = [s for s in st_a.shifts if s["date"] in cyc_date_set]
                cyc_clinics_list.append(len(a_shifts))
                cyc_hours_list.append(sum(float(s.get("hours", 0.0)) for s in a_shifts))
            avg_c = (sum(cyc_clinics_list) / len(cyc_clinics_list)) if cyc_clinics_list else 0.0
            avg_h = (sum(cyc_hours_list) / len(cyc_hours_list)) if cyc_hours_list else 0.0
            formal_txt = (
                "✅ 正式班表通過"
                if result.formal_passed
                else (result.formal_status_message or result.optimization_mode_label)
            )
            self.balance_banner.setText(
                f"🎯 {result.optimization_mode_label}（{formal_txt}）：{cyc_range_str} "
                f"在職正式跟診 {len(active_regulars)} 人平均 {avg_c:.1f} 診 / {avg_h:.1f}h"
                f"（按週日–週六每週獨立結算 12 診制，四週一週期）。"
            )
        else:
            self.balance_banner.setText(
                f"⚖️ 尚未排班，請按右上角「⚡ 正式排班」後檢視 {cyc_range_str} 每位助理各週（週日–週六）應排診次與工時。"
            )

        for r, a in enumerate(assts):
            st_obj = result.assistant_stats.get(a.name) if result else None
            q_rows = by_asst_wk.get(a.name, [])
            period_tags = [lbl for ok, lbl in [(a.can_morning, "早"), (a.can_afternoon, "午"), (a.can_evening, "晚")] if not ok]
            p_suffix = f" [不上{'/'.join(period_tags)}]" if period_tags else ""
            if getattr(a, "is_trainee", False):
                base_st = "見習(不計人力)" + ("/停用" if not a.active else "")
            else:
                base_st = "停用" if not a.active else ("熟手" if a.is_independent else "需搭配")
            status_txt = base_st + p_suffix

            wk_c_parts = []
            wk_h_parts = []
            for qr in q_rows:
                ws = _format_md(qr["week_start"])
                tag = "" if qr["data_complete"] else "*"
                wk_c_parts.append(f"{ws}:{qr['actual_clinics']}/{qr['required_clinics']}{tag}")
                wk_h_parts.append(f"{ws}:{qr['worked_hours']:.1f}h")
            wc_str = " ".join(wk_c_parts) or ("見習不計" if getattr(a, "is_trainee", False) else "—")
            wh_str = (" ".join(wk_h_parts) + f" (限{a.weekly_max_hours:.0f}h)") if wk_h_parts else "—"
            cyc_ann_cnt = sum(1 for d in a.annual_leave_dates if d in cyc_date_set)
            cyc_off_cnt = sum(1 for d in a.scheduled_off_dates if d in cyc_date_set)
            leave_str = f"特休 {cyc_ann_cnt} 天／排休 {cyc_off_cnt} 天"
            note_extra = getattr(a, "pending_note", "") or (st_obj.next_month_note if st_obj else "") or "—"

            if st_obj:
                cyc_shifts = [s for s in st_obj.shifts if s["date"] in cyc_date_set]
                cyc_clinics = len(cyc_shifts)
                cyc_hours = sum(float(s.get("hours", 0.0)) for s in cyc_shifts)
                cyc_eve = sum(1 for s in cyc_shifts if s.get("period") == "EVE")
                cyc_hl = sum(
                    1
                    for s in cyc_shifts
                    if (s["date"], s["period"], s.get("doctor_code")) in high_load_keys
                )
                vals = [
                    a.name,
                    status_txt,
                    str(cyc_clinics),
                    f"{cyc_hours:.1f}h",
                    wc_str,
                    wh_str,
                    leave_str,
                    str(cyc_eve),
                    str(cyc_hl),
                    note_extra,
                ]
            else:
                vals = [
                    a.name,
                    status_txt,
                    "0",
                    "0.0h",
                    wc_str,
                    wh_str,
                    leave_str,
                    "0",
                    "0",
                    note_extra,
                ]

            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c in (0, 1, 2, 3, 6, 7, 8):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self.asst_table.setItem(r, c, it)

        self.asst_table.resizeColumnsToContents()

    def _on_assistant_row_selected(self) -> None:
        row = self.asst_table.currentRow()
        if row < 0:
            return
        item = self.asst_table.item(row, 0)
        if item is None:
            return
        name = item.text()
        result = self.get_result()
        cs, ce = cycle_date_range(self._selected_cycle)
        cyc_date_set = {d for wk in weeks_in_cycle(self._selected_cycle) for d in week_dates_sun_sat(wk)}
        self.shift_title.setText(
            f"👩‍⚕️ {name} 第 {self._selected_cycle} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day}) 班次時間軸（含 16:30 無重疊接班標記）"
        )
        all_shifts = result.assistant_stats[name].shifts if (result and name in result.assistant_stats) else []
        shifts = [s for s in all_shifts if s["date"] in cyc_date_set]
        self.shift_table.setRowCount(len(shifts))
        for r, s in enumerate(shifts):
            note = ("🔒 鎖定 " if s.get("locked") else "") + s.get("handoff", "")
            vals = [
                format_short_date(s["date"]),
                PERIOD_LABELS.get(s["period"], s["period"]),
                s["target_label"],
                f"{s['start_time']}–{s['end_time']}",
                f"{s['hours']:.1f}h",
                note.strip(),
            ]
            for c, val in enumerate(vals):
                self.shift_table.setItem(r, c, QtWidgets.QTableWidgetItem(val))

    # ------------------------------------------------------------------
    # Subview 2: Diff View
    # ------------------------------------------------------------------
    def _render_diff_view(self) -> None:
        result = self.get_result()
        diff = result.diff if result else None
        if diff is None:
            self.diff_pill.setText("")
            self.diff_pill.setVisible(False)
            self.diff_summary_lbl.setText("尚未執行重算，或前次無差異紀錄。")
            self.diff_table.setRowCount(0)
            self.new_gaps_lbl.setText("新增缺口：無")
            self.resolved_gaps_lbl.setText("已解除缺口：無")
            return

        self.diff_pill.setText(diff.summary_text)
        self.diff_pill.setVisible(False)
        self.diff_summary_lbl.setText(f"🔄 {diff.summary_text}")
        self.diff_table.setRowCount(len(diff.affected_clinics))
        for r, entry in enumerate(diff.affected_clinics):
            vals = [
                format_short_date(entry.date),
                PERIOD_LABELS.get(entry.period, entry.period),
                entry.target_label,
                entry.change_type,
                "、".join(entry.removed) if entry.removed else "—",
                "、".join(entry.added) if entry.added else "—",
            ]
            for c, val in enumerate(vals):
                self.diff_table.setItem(r, c, QtWidgets.QTableWidgetItem(val))

        self.new_gaps_lbl.setText("新增缺口：\n" + ("\n".join(f"• {g}" for g in diff.new_gaps) if diff.new_gaps else "無"))
        self.resolved_gaps_lbl.setText(
            "已解除缺口：\n" + ("\n".join(f"• {g}" for g in diff.resolved_gaps) if diff.resolved_gaps else "無")
        )
