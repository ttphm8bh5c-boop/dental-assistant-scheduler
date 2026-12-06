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
    cycle_date_range,
    cycle_index_for_date,
    date_data_status,
    default_counting_rules,
    default_cycle_index_for_state,
    format_clinic_staff_requirement,
    format_doctor_display,
    format_week_label,
    is_clinic_slot_allowed,
    is_week_data_complete,
    is_week_locked,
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
    s_d, e_d = cycle_date_range(cycle_idx)
    return f"第 {cycle_idx} 週期 ({s_d.month}/{s_d.day}–{e_d.month}/{e_d.day}｜四週變形)"


def _format_short_week_btn(wk: str, idx_in_cycle: int) -> str:
    ws = week_start_sunday(wk)
    we = week_end_saturday(ws)
    return f"W{idx_in_cycle} {ws.month}/{ws.day}–{we.month}/{we.day}"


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


class ManualAssistantFillDialog(QtWidgets.QDialog):
    """Interactive dialog to manually add/remove an assistant onto clinics (prioritizing busiest open-doctor days)."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget],
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        assistant_name: str,
        week_key: str,
        cycle_idx: int,
        adjacent_states: list[AppState],
        on_manual_result_updated: Callable[[ScheduleResult], None],
        on_print_preview: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.get_state = get_state
        self.get_result = get_result
        self.assistant_name = assistant_name
        self.week_key = week_key_for_date(week_key)
        self.cycle_idx = max(1, int(cycle_idx))
        self.adjacent_states = list(adjacent_states or [])
        self.on_manual_result_updated = on_manual_result_updated
        self.on_print_preview = on_print_preview

        self.setWindowTitle(f"➕ 手動補班／加強人力 — {assistant_name}（{format_week_label(self.week_key)}）")
        self.resize(860, 560)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self.header_lbl = QtWidgets.QLabel("")
        self.header_lbl.setWordWrap(True)
        self.header_lbl.setStyleSheet(
            f"background:{COLORS['surface_alt']}; border:1px solid {COLORS['border']}; border-radius:4px; "
            "padding:8px 10px; font-weight:700;"
        )
        lay.addWidget(self.header_lbl)

        filter_row = QtWidgets.QHBoxLayout()
        self.chk_only_available = QtWidgets.QCheckBox("僅顯示可補排診次（隱藏請假／衝堂）")
        self.chk_only_available.setChecked(True)
        self.chk_only_available.toggled.connect(self.refresh_rows)
        filter_row.addWidget(self.chk_only_available)

        self.chk_sort_busiest = QtWidgets.QCheckBox("優先顯示當日醫師開診最多的日子")
        self.chk_sort_busiest.setChecked(True)
        self.chk_sort_busiest.toggled.connect(self.refresh_rows)
        filter_row.addWidget(self.chk_sort_busiest)
        filter_row.addStretch(1)
        lay.addLayout(filter_row)

        self.cand_table = QtWidgets.QTableWidget(0, 6)
        self.cand_table.setHorizontalHeaderLabels([
            "日期（當日開診數）",
            "診段（同時段醫師數）",
            "醫師與時間",
            "目前排班人力",
            "可排狀態／提醒",
            "操作",
        ])
        self.cand_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.cand_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.cand_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.cand_table.verticalHeader().setVisible(False)
        self.cand_table.verticalHeader().setDefaultSectionSize(30)
        self.cand_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cand_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        lay.addWidget(self.cand_table, 1)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_done = QtWidgets.QPushButton("關閉")
        self.btn_done.setObjectName("PrimaryBtn")
        self.btn_done.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_done)
        lay.addLayout(btn_row)

        self.refresh_rows()

    def refresh_rows(self) -> None:
        state = self.get_state()
        result = self.get_result()
        cyc_weeks = weeks_in_cycle(self.cycle_idx)
        summaries = compute_schedule_summaries(
            state, result=result, adjacent_states=self.adjacent_states, target_week_keys=cyc_weeks
        )
        w_row = next(
            (
                r for r in summaries["weekly_quota_rows"]
                if r["assistant_name"] == self.assistant_name and r["week_key"] == self.week_key
            ),
            None,
        )
        if w_row is not None:
            req = int(w_row["required_clinics"])
            act = int(w_row["actual_clinics"])
            ann_d = int(w_row["annual_leave_days"])
            ann_c = int(w_row["annual_credit"])
            hol_c = int(w_row["holiday_credit"])
            tot = int(w_row["total_counted"])
            delta = int(w_row["delta"])
            if delta < 0:
                status_txt = f"<span style='color:{COLORS['danger']};'>尚差 {abs(delta)} 診達本週目標（可手動補班至 {req} 診）</span>"
            elif delta == 0:
                status_txt = f"<span style='color:#065F46;'>已達本週目標（仍可加派加強忙日人力）</span>"
            else:
                status_txt = f"<span style='color:#0369A1;'>已超出應排 +{delta} 診</span>"
            self.header_lbl.setText(
                f"<b>{self.assistant_name}</b>｜{format_week_label(self.week_key)}｜"
                f"實排 <b>{act}</b> ／ 應排 <b>{req}</b>｜特休 {ann_d}天({ann_c}診)｜國假折抵 {hol_c}診｜合計 {tot}｜{status_txt}"
            )
        else:
            self.header_lbl.setText(f"<b>{self.assistant_name}</b>｜{format_week_label(self.week_key)}")

        entries = suggest_manual_clinics_for_assistant(
            state, result, self.assistant_name, self.week_key, adjacent_states=self.adjacent_states
        )
        if self.chk_only_available.isChecked():
            entries = [e for e in entries if e["is_assigned"] or not e["hard_blocked"]]
        if not self.chk_sort_busiest.isChecked():
            p_idx = {p: i for i, p in enumerate(PERIODS)}
            entries = sorted(
                entries,
                key=lambda e: (
                    0 if (not e["is_assigned"] and not e["hard_blocked"]) else (1 if e["is_assigned"] else 2),
                    e["date"],
                    p_idx.get(e["period"], 9),
                    e["start_time"],
                    e["clinic_id"],
                ),
            )

        self.cand_table.setRowCount(len(entries))
        for r_i, e in enumerate(entries):
            d_obj = dt.date.fromisoformat(e["date"])
            wd_zh = weekday_zh_for_date(e["date"])
            date_txt = f"{d_obj.month}/{d_obj.day} (週{wd_zh})｜共 {e['day_clinic_count']} 診"
            p_zh = PERIOD_LABELS.get(e["period"], e["period"])
            per_txt = f"{p_zh} ({e['period_clinic_count']} 醫同時)"
            doc_txt = f"{e['doctor_label']}  {e['start_time']}–{e['end_time']}"
            staff_txt = "、".join(e["assigned"]) if e["assigned"] else "（未排）"
            staff_txt += f" [{len(e['assigned'])}/{e['min_staff']}~{e['desired_staff']}]"
            if e["is_assigned"]:
                warn_txt = "✅ 已排此診"
            elif not e["warnings"]:
                warn_txt = "✅ 可直接補排" + ("（缺口）" if e["has_gap"] else "")
            else:
                warn_txt = "⚠ " + "；".join(e["warnings"])

            row_vals = [date_txt, per_txt, doc_txt, staff_txt, warn_txt]
            for c_i, val in enumerate(row_vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c_i in (0, 1):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if e["is_assigned"]:
                    it.setBackground(QtGui.QColor("#ECFDF5"))
                elif e["has_gap"] and not e["hard_blocked"]:
                    it.setBackground(QtGui.QColor(COLORS["warning_soft"]))
                elif e["hard_blocked"]:
                    it.setForeground(QtGui.QColor(COLORS["text_muted"]))
                self.cand_table.setItem(r_i, c_i, it)

            cid = e["clinic_id"]
            if e["is_assigned"]:
                btn = QtWidgets.QPushButton("✖ 移除")
                btn.setStyleSheet(
                    "QPushButton { background:#FEE2E2; color:#B91C1C; border:1px solid #FCA5A5; font-weight:700; padding:2px 8px; border-radius:4px; }"
                )
                btn.clicked.connect(lambda _c=False, c_id=cid: self.toggle_clinic(c_id, add=False))
            elif not e["hard_blocked"]:
                btn = QtWidgets.QPushButton("➕ 補排此診")
                btn.setObjectName("PrimaryBtn")
                btn.clicked.connect(
                    lambda _c=False, c_id=cid, wrns=list(e["warnings"]), dt_s=date_txt, dc_s=doc_txt:
                    self._confirm_and_add(c_id, wrns, dt_s, dc_s)
                )
            else:
                btn = QtWidgets.QPushButton("不可排")
                btn.setEnabled(False)
                btn.setToolTip("\n".join(e["warnings"]))
            self.cand_table.setCellWidget(r_i, 5, btn)

        self.cand_table.resizeColumnsToContents()

    def _confirm_and_add(self, clinic_id: str, warnings: list[str], date_txt: str, doc_txt: str) -> None:
        if warnings and popups_enabled(self):
            ans = QtWidgets.QMessageBox.question(
                self,
                "確認手動補排（含軟性提醒）",
                f"將「{self.assistant_name}」手動補排至：\n{date_txt}｜{doc_txt}\n\n注意事項：\n• "
                + "\n• ".join(warnings)
                + "\n\n確定仍要手動補排並確認？",
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        self.toggle_clinic(clinic_id, add=True)

    def toggle_clinic(self, clinic_id: str, add: bool) -> Optional[ScheduleResult]:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法手動補班或修改人員。")
            return None
        cur_res = self.get_result()
        if cur_res is not None and getattr(cur_res, "has_incumbent", True):
            new_ca = {k: list(v) for k, v in cur_res.clinic_assignments.items()}
        else:
            new_ca = {c.id: list(c.locked_assistants) for c in state.active_clinics()}

        if add:
            ev_man = evaluate_manual_clinic_assignment(
                state,
                clinic_id,
                self.assistant_name,
                current_assignments=new_ca,
                adjacent_states=self.adjacent_states,
            )
            if ev_man["hard_blocked"]:
                msg = "\n".join(ev_man["hard_errors"])
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(self, "不可手動補排", msg)
                raise ValueError(msg)

        cur_list = list(new_ca.get(clinic_id, []))
        if add:
            if self.assistant_name not in cur_list:
                cur_list.append(self.assistant_name)
        else:
            cur_list = [n for n in cur_list if n != self.assistant_name]
        new_ca[clinic_id] = cur_list

        updated = rebuild_result_after_manual_edits(
            state,
            cur_res,
            new_ca,
            adjacent_states=self.adjacent_states,
            target_week_keys=weeks_in_cycle(self.cycle_idx),
        )
        res_saved = self.on_manual_result_updated(updated)
        if res_saved is False:
            return None
        self.refresh_rows()
        return updated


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
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed
        self.on_print_preview = on_print_preview
        self.on_manual_result_updated = on_manual_result_updated

        self._loaded_ym: tuple[int, int] = (0, 0)
        self._selected_cycle: int = 1
        self._selected_week_key: str = ""
        self._week_btns: dict[str, QtWidgets.QPushButton] = {}
        self._summary_expanded: bool = True
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)

        # ---- Compact Single-Row Sub-Nav & Status Bar ----
        nav = QtWidgets.QFrame()
        nav.setObjectName("Card")
        n_lay = QtWidgets.QHBoxLayout(nav)
        n_lay.setContentsMargins(6, 4, 6, 4)
        n_lay.setSpacing(5)

        self._sub_btns: list[QtWidgets.QPushButton] = []
        for idx, lbl in enumerate(["📅 週班表", "👩‍⚕️ 依助理", "🔄 異動"]):
            b = QtWidgets.QPushButton(lbl)
            b.clicked.connect(lambda _c=False, i=idx: self.show_subview(i))
            n_lay.addWidget(b)
            self._sub_btns.append(b)

        n_lay.addStretch(1)

        self.mode_badge = QtWidgets.QLabel("未排班")
        self.mode_badge.setStyleSheet(
            f"background:#E2E8F0; color:{COLORS['text_muted']}; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
        )
        n_lay.addWidget(self.mode_badge)

        self.trial_badge = QtWidgets.QLabel("試排資料")
        self.trial_badge.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
        )
        self.trial_badge.setVisible(False)
        n_lay.addWidget(self.trial_badge)

        self.incomplete_badge = QtWidgets.QLabel("資料未齊")
        self.incomplete_badge.setStyleSheet(
            f"background:{COLORS['danger_soft']}; color:#991B1B; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
        )
        self.incomplete_badge.setVisible(False)
        n_lay.addWidget(self.incomplete_badge)

        self.counting_rules_pill = QtWidgets.QLabel("⏳ 試算口徑待確認")
        self.counting_rules_pill.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; border:1px solid {COLORS['warning_border']}; "
            "font-size:8.5pt; font-weight:600; padding:2px 6px; border-radius:4px;"
        )
        self.counting_rules_pill.setVisible(False)
        n_lay.addWidget(self.counting_rules_pill)

        self.diff_pill = QtWidgets.QLabel("")
        self.diff_pill.setStyleSheet(
            f"background:{COLORS['purple_soft']}; color:{COLORS['purple']}; font-size:8.5pt; font-weight:700; padding:2px 6px; border-radius:4px;"
        )
        self.diff_pill.setVisible(False)
        n_lay.addWidget(self.diff_pill)

        self.btn_toggle_summary = QtWidgets.QPushButton("📊 週統計 ▾")
        self.btn_toggle_summary.setToolTip("展開或收合下方本週／四週期摘要表")
        self.btn_toggle_summary.clicked.connect(self._toggle_summary_drawer)
        n_lay.addWidget(self.btn_toggle_summary)
        lay.addWidget(nav)

        # ---- Slim Alert Strip (only shown on real warning: 資料未齊 / 正式失敗) ----
        self.notice_banner = QtWidgets.QLabel("")
        self.notice_banner.setWordWrap(True)
        self.notice_banner.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.notice_banner.setStyleSheet(
            f"background:{COLORS['danger_soft']}; color:#991B1B; border:1px solid {COLORS['danger']}; "
            f"border-radius:4px; padding:3px 8px; font-size:8.5pt; font-weight:700;"
        )
        self.notice_banner.setVisible(False)
        lay.addWidget(self.notice_banner)

        # ---- Compact Amber Overflow / Annual-Leave Suggestion Strip ----
        self.overflow_alert_lbl = QtWidgets.QLabel("")
        self.overflow_alert_lbl.setWordWrap(True)
        self.overflow_alert_lbl.setMinimumWidth(0)
        self.overflow_alert_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.overflow_alert_lbl.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; border:1px solid {COLORS['warning_border']}; "
            f"border-radius:4px; padding:3px 8px; font-size:8.4pt; font-weight:700;"
        )
        self.overflow_alert_lbl.setVisible(False)
        lay.addWidget(self.overflow_alert_lbl)

        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)

        # ---- Subview 0: Compact At-a-Glance Mon-Sat Weekly Roster + Collapsible Summary ----
        wk_w = QtWidgets.QWidget()
        wk_lay = QtWidgets.QVBoxLayout(wk_w)
        wk_lay.setContentsMargins(0, 0, 0, 0)
        wk_lay.setSpacing(4)

        bar = QtWidgets.QFrame()
        bar.setObjectName("Card")
        row_cycle = QtWidgets.QHBoxLayout(bar)
        row_cycle.setContentsMargins(6, 3, 6, 3)
        row_cycle.setSpacing(5)

        row_cycle.addWidget(QtWidgets.QLabel("<b>週期：</b>"))
        self.cycle_cb = QtWidgets.QComboBox()
        self.cycle_cb.setMinimumWidth(165)
        self.cycle_cb.currentIndexChanged.connect(self._on_cycle_changed)
        row_cycle.addWidget(self.cycle_cb)

        self.wk_bar_lay = QtWidgets.QHBoxLayout()
        self.wk_bar_lay.setSpacing(3)
        row_cycle.addLayout(self.wk_bar_lay)
        row_cycle.addStretch(1)

        self.week_meta_lbl = QtWidgets.QLabel("")
        self.week_meta_lbl.setObjectName("MutedText")
        self.week_meta_lbl.setMinimumWidth(0)
        row_cycle.addWidget(self.week_meta_lbl)
        wk_lay.addWidget(bar)

        # Compact visible doctor full-name legend strip (always shows Dr.I 林依靜 etc.)
        self.doctor_legend_lbl = QtWidgets.QLabel("")
        self.doctor_legend_lbl.setWordWrap(True)
        self.doctor_legend_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.doctor_legend_lbl.setStyleSheet(
            f"background:{COLORS['surface']}; border:1px solid {COLORS['border']}; border-radius:4px; "
            "padding:2px 8px; font-size:8.3pt;"
        )
        wk_lay.addWidget(self.doctor_legend_lbl)

        self.wk_splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)

        self.wk_scroll = QtWidgets.QScrollArea()
        self.wk_scroll.setWidgetResizable(True)
        self.wk_scroll.setMinimumHeight(180)
        self.wk_inner = QtWidgets.QWidget()
        self.wk_inner.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.wk_grid = QtWidgets.QGridLayout(self.wk_inner)
        self.wk_grid.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.wk_grid.setContentsMargins(1, 1, 1, 1)
        self.wk_grid.setSpacing(2)
        self.wk_scroll.setWidget(self.wk_inner)
        self.wk_splitter.addWidget(self.wk_scroll)

        # Collapsible Bottom Summary Tabs: Weekly Per-Assistant Summary & 4-Week Cycle Summary
        self.summary_tabs = QtWidgets.QTabWidget()
        self.summary_tabs.setMinimumHeight(90)

        wk_sum_w = QtWidgets.QWidget()
        wk_sum_lay = QtWidgets.QVBoxLayout(wk_sum_w)
        wk_sum_lay.setContentsMargins(2, 2, 2, 2)
        wk_sum_lay.setSpacing(3)

        sum_bar = QtWidgets.QHBoxLayout()
        sum_bar.setSpacing(6)
        self.btn_manual_fill = QtWidgets.QPushButton("➕ 手動補班")
        self.btn_manual_fill.setObjectName("PrimaryBtn")
        self.btn_manual_fill.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_manual_fill.clicked.connect(self._open_manual_fill_for_selected_assistant)
        sum_bar.addWidget(self.btn_manual_fill)

        self.manual_shortfall_lbl = QtWidgets.QLabel("")
        self.manual_shortfall_lbl.setStyleSheet(
            f"background:#E2E8F0; color:{COLORS['text_muted']}; font-size:8.5pt; font-weight:700; "
            "padding:2px 8px; border-radius:4px;"
        )
        sum_bar.addWidget(self.manual_shortfall_lbl)

        sum_hint = QtWidgets.QLabel("💡 尚未補滿者自動排在最上方；點選或雙擊助理列手動補班，補滿後自動往下移")
        sum_hint.setObjectName("MutedText")
        sum_bar.addWidget(sum_hint, 1)
        wk_sum_lay.addLayout(sum_bar)

        self.weekly_summary_table = QtWidgets.QTableWidget(0, 9)
        self.weekly_summary_table.setHorizontalHeaderLabels([
            "助理",
            "實排診次",
            "特休天數",
            "特休折抵",
            "國假折抵",
            "合計",
            "應排診次",
            "差額",
            "排休／狀態備註",
        ])
        self.weekly_summary_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Stretch
        )
        self.weekly_summary_table.verticalHeader().setVisible(False)
        self.weekly_summary_table.verticalHeader().setDefaultSectionSize(22)
        self.weekly_summary_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.weekly_summary_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.weekly_summary_table.cellDoubleClicked.connect(lambda row, _col: self._open_manual_fill_for_row(row))
        wk_sum_lay.addWidget(self.weekly_summary_table)
        self.summary_tabs.addTab(wk_sum_w, "📊 本週助理診次摘要")

        cyc_sum_w = QtWidgets.QWidget()
        cyc_sum_lay = QtWidgets.QVBoxLayout(cyc_sum_w)
        cyc_sum_lay.setContentsMargins(2, 2, 2, 2)
        self.cycle_summary_table = QtWidgets.QTableWidget(0, 10)
        self.cycle_summary_table.setHorizontalHeaderLabels([
            "助理",
            "四週週期",
            "涵蓋週數",
            "實排診次",
            "特休天數",
            "特休折抵",
            "國假折抵",
            "合計",
            "應排診次",
            "差額／摘要",
        ])
        self.cycle_summary_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Stretch
        )
        self.cycle_summary_table.verticalHeader().setVisible(False)
        self.cycle_summary_table.verticalHeader().setDefaultSectionSize(22)
        self.cycle_summary_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cycle_summary_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        cyc_sum_lay.addWidget(self.cycle_summary_table)
        self.summary_tabs.addTab(cyc_sum_w, "📈 四週週期彙總（與 Excel 一致）")

        self.wk_splitter.addWidget(self.summary_tabs)
        self.wk_splitter.setStretchFactor(0, 3)
        self.wk_splitter.setStretchFactor(1, 2)
        self.wk_splitter.setSizes([410, 250])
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

    def _toggle_summary_drawer(self) -> None:
        self._summary_expanded = not self._summary_expanded
        self.summary_tabs.setVisible(self._summary_expanded)
        self.btn_toggle_summary.setText("📊 週統計 ▾" if self._summary_expanded else "📊 週統計 ▸")

    # ------------------------------------------------------------------
    # Public Navigation API
    # ------------------------------------------------------------------
    def show_subview(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._sub_btns):
            btn.setObjectName("PrimaryBtn" if i == index else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.btn_toggle_summary.setVisible(index == 0)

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
            prefix = "🔒" if locked else ""
            suffix = "" if ok else "⚠"
            btn = QtWidgets.QPushButton(f"{prefix}{_format_short_week_btn(wk, idx)}{suffix}")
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
            btn.setObjectName("PrimaryBtn" if wk == self._selected_week_key else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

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

        self.trial_badge.setVisible(bool(state.is_demo_data or state.is_trial_demo_data))

        has_pending, pending_tip = _describe_pending_counting_rules(state)
        self.counting_rules_pill.setVisible(has_pending)
        self.counting_rules_pill.setToolTip(pending_tip)

        critical_notices: list[str] = []
        if wk:
            ok, missing_dates = is_week_data_complete(state, wk)
            self.incomplete_badge.setVisible(not ok)
            if not ok:
                md_str = "、".join(_format_md(d) for d in missing_dates)
                self.incomplete_badge.setText(f"⚠ 資料未齊(缺{len(missing_dates)}日)")
                self.incomplete_badge.setToolTip(f"缺少醫師診次日期：{md_str}")
                critical_notices.append(f"⚠ 資料未齊：尚缺 {md_str}，僅試算已知部分。")
            locked = is_week_locked(state, wk)
            self.week_meta_lbl.setText(
                f"🔒 週日整天・週六晚診固定休｜{'🔒排休已鎖定' if locked else '🔓排休未鎖定'}｜點卡片可編輯"
            )
        else:
            self.incomplete_badge.setVisible(False)
            self.week_meta_lbl.setText("")

        if result is not None and not result.formal_passed and (
            result.solve_mode in ("formal", "diagnostic")
            or result.formal_status_message == "無法產生符合規則的正式班表"
        ):
            critical_notices.append("🚨 無法產生符合規則的正式班表（請至「🚨 缺口與診斷協調」查看差額與缺口）。")

        if critical_notices:
            self.notice_banner.setText(" ｜ ".join(critical_notices))
            self.notice_banner.setVisible(True)
        else:
            self.notice_banner.setVisible(False)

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
            self.overflow_alert_lbl.setVisible(True)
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
        corner.setFixedSize(56, 30)
        corner.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        corner.setStyleSheet(
            "background:#E2E8F0; color:#0F172A; font-size:8.8pt; font-weight:700; padding:2px; border:1px solid #94A3B8;"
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
            hdr_cell.setFixedHeight(30)
            hdr_bg = "#FFF7ED" if is_hol else ("#FEF3C7" if d_status == "unprovided" else "#E2E8F0")
            hdr_cell.setStyleSheet(f"QFrame {{ background:{hdr_bg}; border:1px solid #94A3B8; }}")
            hl_lay = QtWidgets.QHBoxLayout(hdr_cell)
            hl_lay.setContentsMargins(4, 3, 4, 3)
            hl_lay.setSpacing(4)
            hl_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

            d_lbl = QtWidgets.QLabel(f"<b>週{weekday_zh_for_date(date_str)} {_format_md(date_str)}</b>")
            d_lbl.setStyleSheet("color:#0F172A; font-size:8.8pt; border:none; background:transparent;")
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
            "AM": ("☀\n早班", "#FEF9C3", "#854D0E"),
            "PM": ("☀\n午班", "#FFEDD5", "#9A3412"),
            "EVE": ("🌙\n晚班", "#EDE9FE", "#5B21B6"),
        }

        for r_idx, period in enumerate(PERIODS, start=1):
            p_txt, p_bg, p_fg = period_meta.get(period, (PERIOD_LABELS.get(period, period), "#F1F5F9", "#0F172A"))
            p_cell = QtWidgets.QLabel(p_txt)
            p_cell.setFixedWidth(56)
            p_cell.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            p_cell.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Minimum)
            p_cell.setStyleSheet(
                f"background:{p_bg}; color:{p_fg}; font-size:8.8pt; font-weight:700; "
                "padding:4px 2px; border:1px solid #94A3B8;"
            )
            self.wk_grid.addWidget(p_cell, r_idx, 0)
            self.wk_grid.setRowStretch(r_idx, 0)

            for col_i, date_str in enumerate(dates, start=1):
                d_status = day_statuses[date_str]
                slot = QtWidgets.QFrame()
                slot.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
                slot.setStyleSheet(f"QFrame {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']}; }}")
                sl = QtWidgets.QVBoxLayout(slot)
                sl.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
                sl.setContentsMargins(3, 3, 3, 3)
                sl.setSpacing(3)
                sl.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

                slot_ok, slot_reason = is_clinic_slot_allowed(date_str, period)
                day_p = sorted(
                    clinics_map.get((date_str, period), []),
                    key=lambda x: (doc_rank.get(x.doctor_code, 99), x.start_time, x.id),
                )

                if not slot_ok:
                    slot.setStyleSheet("QFrame { background:#F1F5F9; border:1px solid #CBD5E1; }")
                    slot.setToolTip(slot_reason)
                    locked_lbl = QtWidgets.QLabel("🔒 固定休診")
                    locked_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    locked_lbl.setStyleSheet(
                        "color:#64748B; font-size:8.5pt; font-weight:700; padding:6px 4px; border:none;"
                    )
                    sl.addWidget(locked_lbl)
                elif d_status == "unprovided":
                    pend = QtWidgets.QLabel("待確認")
                    pend.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    pend.setStyleSheet(
                        f"color:#92400E; background:{COLORS['warning_soft']}; font-size:8.5pt; font-weight:700; "
                        "padding:6px 4px; border-radius:3px; border:none;"
                    )
                    sl.addWidget(pend)
                elif not day_p:
                    closed_lbl = QtWidgets.QLabel("/")
                    closed_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    closed_lbl.setStyleSheet("color:#CBD5E1; font-size:11pt; font-weight:700; padding:6px; border:none;")
                    sl.addWidget(closed_lbl)
                else:
                    for cl in day_p:
                        doc_rule = state.doctor_rules.get(cl.doctor_code)
                        st = get_doctor_style(cl.doctor_code, doc_rule.color if doc_rule else None)
                        has_gap = cl.id in gap_map
                        bg = COLORS["danger_soft"] if has_gap else st["bg"]
                        bdr = COLORS["danger"] if has_gap else st["border"]

                        card = _ClickableCard()
                        card.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
                        card.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                        card.setStyleSheet(
                            f"QFrame {{ background:{bg}; border:1px solid {bdr}; border-radius:3px; }}"
                        )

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
                        hl_tag = "🔥" if cl.is_high_load else ""

                        g_rec = gap_map.get(cl.id)
                        gap_html = (
                            f"<br><b style='color:{COLORS['danger']};'>⚠{g_rec.summary}</b>"
                            if g_rec is not None
                            else ""
                        )

                        card.setToolTip(
                            f"{doc_full}｜{cl.start_time}–{cl.end_time}｜{req_txt}\n"
                            f"已排：{staff_txt}"
                            + (f"\n缺口：{g_rec.summary}（{g_rec.reason}）" if g_rec else "")
                            + "\n（點擊可編輯時間、人力與鎖定人員）"
                        )

                        c_lay = QtWidgets.QVBoxLayout(card)
                        c_lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
                        c_lay.setContentsMargins(5, 3, 5, 3)
                        c_lay.setSpacing(1)

                        use_two_lines = (len(names) >= 3) or (special_t and len(names) >= 2)
                        sep = "<br>" if use_two_lines else " "
                        base_min_h = 40 if use_two_lines else 24
                        if g_rec is not None:
                            base_min_h += 16
                        card.setMinimumHeight(base_min_h)

                        line_lbl = QtWidgets.QLabel(
                            f"<b style='color:{st['fg']};'>{doc_short}</b>{time_tag}{hl_tag}{sep}"
                            f"<span style='color:{COLORS['text']};'>{staff_txt}</span>{gap_html}"
                        )
                        line_lbl.setWordWrap(True)
                        line_lbl.setSizePolicy(
                            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
                        )
                        line_lbl.setStyleSheet("border:none; background:transparent; font-size:8.4pt;")
                        c_lay.addWidget(line_lbl)

                        card.clicked.connect(lambda clinic=cl: self._open_clinic_editor(clinic))
                        sl.addWidget(card)

                # Blank paper write-in footer reserved for non-chairside staff (active duty scheduling retired)
                if d_status != "unprovided" and day_p:
                    rl = QtWidgets.QLabel(f"{ROLE_TYPE_LABELS['duty']}：")
                    rl.setStyleSheet(f"font-size:7.6pt; color:{COLORS['text_muted']}; border:none;")
                    sl.addWidget(rl)

                self.wk_grid.addWidget(slot, r_idx, col_i)

    # ------------------------------------------------------------------
    # Weekly & 4-Week Cycle Summaries (consuming compute_schedule_summaries)
    # ------------------------------------------------------------------
    def _render_summary_tables(self) -> None:
        state = self.get_state()
        result = self.get_result()
        adj = self._adjacent_states()
        wk = self._selected_week_key
        cyc_weeks = weeks_in_cycle(self._selected_cycle)

        summaries = compute_schedule_summaries(
            state,
            result=result,
            adjacent_states=adj,
            target_week_keys=cyc_weeks,
        )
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

        if hasattr(self, "manual_shortfall_lbl"):
            if result is None:
                self.manual_shortfall_lbl.setText("尚未排班")
                self.manual_shortfall_lbl.setStyleSheet(
                    f"background:#E2E8F0; color:{COLORS['text_muted']}; font-size:8.5pt; font-weight:700; "
                    "padding:2px 8px; border-radius:4px;"
                )
            else:
                wk_in_scope = wk in solved_wk_set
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
                else:
                    self.manual_shortfall_lbl.setText("✅ 週差額：0 班（全員已補滿）")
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

        weekly_rows.sort(
            key=lambda r: (
                0 if _wk_needs_fill(r) else 1,
                -int(r.get("shortfall", 0)) if _wk_needs_fill(r) else (0 if int(r.get("delta", 0)) == 0 else 1),
                r["assistant_name"],
            )
        )

        self.weekly_summary_table.setRowCount(len(weekly_rows))
        for r_i, row in enumerate(weekly_rows):
            res_row = res_wk_map.get((row["assistant_name"], row["week_key"])) or {}
            is_proviso_11 = bool(res_row.get("proviso_11_applied", row.get("proviso_11_applied", False)))
            sched_str = (
                "、".join(_format_md(d) for d in row["scheduled_off_dates"])
                if row["scheduled_off_dates"]
                else ("整週特休" if row.get("is_full_week_annual_leave") else "未選排休")
            )
            delta_val = int(row["delta"])
            note_parts = [f"排休:{sched_str}"]
            if not row["data_complete"]:
                note_parts.append("資料未齊")
            elif not wk_in_solve_scope:
                note_parts.append("未納入本次部分求解")
            elif row.get("negative_target"):
                note_parts.append("資料待確認(<0)")
            elif is_proviso_11:
                note_parts.append(str(res_row.get("summary_text") or "人力過多 11 診但書（四週平衡）"))
            elif row["shortfall"] > 0:
                note_parts.append(row["summary_text"])
            elif row.get("is_full_week_annual_leave"):
                note_parts.append("整週特休 0 診")
            elif result is not None and delta_val == 0:
                note_parts.append("✅ 已補滿" if result.solve_mode == "manual" else "✅ 已滿班")
            elif result is not None and delta_val > 0:
                note_parts.append(f"✅ 已加派 +{delta_val} 診")

            delta_str = f"+{delta_val}" if delta_val > 0 else str(delta_val)
            vals = [
                row["assistant_name"],
                str(row["actual_clinics"]),
                str(row["annual_leave_days"]),
                str(row["annual_credit"]),
                str(row["holiday_credit"]),
                str(row["total_counted"]),
                str(row["required_clinics"]),
                delta_str,
                " ｜ ".join(note_parts),
            ]
            for c_i, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c_i < 8:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if is_proviso_11:
                    it.setBackground(QtGui.QColor("#E0F2FE"))
                    if c_i in (7, 8):
                        it.setForeground(QtGui.QColor("#0369A1"))
                elif wk_in_solve_scope and (row.get("negative_target") or (row["data_complete"] and delta_val < 0)):
                    it.setBackground(QtGui.QColor(COLORS["danger_soft"]))
                    if c_i in (7, 8):
                        it.setForeground(QtGui.QColor(COLORS["danger"]))
                elif wk_in_solve_scope and row["data_complete"] and delta_val > 0 and result is not None:
                    it.setBackground(QtGui.QColor("#ECFDF5"))
                    if c_i in (7, 8):
                        it.setForeground(QtGui.QColor("#065F46"))
                elif wk_in_solve_scope and row["data_complete"] and delta_val == 0 and result is not None:
                    if c_i in (7, 8):
                        it.setForeground(QtGui.QColor(COLORS["success"]))
                self.weekly_summary_table.setItem(r_i, c_i, it)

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
            c_lbl = f"第 {row['cycle_index']} 週期 ({_format_md(row['cycle_start'])}–{_format_md(row['cycle_end'])})"
            wks_lbl = f"{row['complete_weeks']}/{row['weeks_in_scope']} 完整"
            delta_val = int(row["delta"])
            cyc_summary_txt = str(res_crow.get("summary_text") or row["summary_text"])
            delta_str = f"{'+' if delta_val > 0 else ''}{delta_val}（{cyc_summary_txt}）"
            vals = [
                row["assistant_name"],
                c_lbl,
                wks_lbl,
                str(row["actual_clinics"]),
                str(row["annual_leave_days"]),
                str(row["annual_credit"]),
                str(row["holiday_credit"]),
                str(row["total_counted"]),
                str(row["required_clinics"]),
                delta_str,
            ]
            for c_i, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c_i < 9:
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if row["all_data_complete"] and delta_val < 0:
                    it.setBackground(QtGui.QColor(COLORS["danger_soft"]))
                elif row["all_data_complete"] and delta_val > 0 and result is not None:
                    it.setBackground(QtGui.QColor("#ECFDF5"))
                self.cycle_summary_table.setItem(r_i, c_i, it)

    def _open_clinic_editor(self, clinic: ClinicSession) -> None:
        ClinicEditorDialog(self, self.get_state(), self.get_result(), self.on_state_changed, clinic=clinic).exec()

    def _on_manual_result_updated(self, new_result: ScheduleResult) -> bool:
        if self.on_manual_result_updated is not None:
            res = self.on_manual_result_updated(new_result)
            return True if res is None else bool(res)
        win = self.window()
        if hasattr(win, "apply_manual_result"):
            res = win.apply_manual_result(new_result)
            return True if res is None else bool(res)
        return True

    def open_manual_fill_dialog(
        self,
        assistant_name: str,
        week_key: Optional[str] = None,
        show_modal: bool = True,
    ) -> Optional[ManualAssistantFillDialog]:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "本月班表已定案鎖死，無法手動補班或修改人員。")
            return None
        eff_wk = week_key_for_date(week_key or self._selected_week_key)
        dlg = ManualAssistantFillDialog(
            parent=self,
            get_state=self.get_state,
            get_result=self.get_result,
            assistant_name=assistant_name,
            week_key=eff_wk,
            cycle_idx=self._selected_cycle,
            adjacent_states=self._adjacent_states(),
            on_manual_result_updated=self._on_manual_result_updated,
            on_print_preview=self._on_print_preview_clicked,
        )
        if show_modal:
            dlg.exec()
        return dlg

    def _open_manual_fill_for_row(self, row: int) -> None:
        if row < 0 or row >= self.weekly_summary_table.rowCount():
            return
        it = self.weekly_summary_table.item(row, 0)
        if it is None:
            return
        name = it.text().strip()
        if name:
            self.open_manual_fill_dialog(name, self._selected_week_key, show_modal=True)

    def _open_manual_fill_for_selected_assistant(self) -> None:
        row = self.weekly_summary_table.currentRow()
        if row >= 0:
            self._open_manual_fill_for_row(row)
            return
        # Default to first row with negative delta (short of target), else first row
        for r_i in range(self.weekly_summary_table.rowCount()):
            d_it = self.weekly_summary_table.item(r_i, 7)
            if d_it is not None:
                try:
                    if int(d_it.text().replace("+", "").strip()) < 0:
                        self.weekly_summary_table.selectRow(r_i)
                        self._open_manual_fill_for_row(r_i)
                        return
                except ValueError:
                    pass
        if self.weekly_summary_table.rowCount() > 0:
            self.weekly_summary_table.selectRow(0)
            self._open_manual_fill_for_row(0)
        elif popups_enabled(self):
            QtWidgets.QMessageBox.information(self, "尚無助理列", "目前週次沒有可選擇的助理摘要列。")

    # ------------------------------------------------------------------
    # Subview 1: By-Assistant View
    # ------------------------------------------------------------------
    def _render_assistant_view(self) -> None:
        state = self.get_state()
        result = self.get_result()
        adj = self._adjacent_states()
        assts = state.visible_assistants()
        self.asst_table.setRowCount(len(assts))

        month_wks = weeks_in_cycle(self._selected_cycle)
        cyc_date_set = {d for wk in month_wks for d in week_dates_sun_sat(wk)}
        cs, ce = cycle_date_range(self._selected_cycle)
        cyc_range_str = f"第 {self._selected_cycle} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day}｜四週變形班表)"
        summaries = compute_schedule_summaries(
            state, result=result, adjacent_states=adj, target_week_keys=month_wks
        )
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
                    if (
                        clinic_obj := next(
                            (
                                c for c in state.active_clinics()
                                if c.date == s["date"] and c.period == s["period"] and c.doctor_code == s.get("doctor_code")
                            ),
                            None,
                        )
                    )
                    and clinic_obj.is_high_load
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
        self.diff_pill.setVisible(True)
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
