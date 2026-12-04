"""Tab 3 (Qt 6): Weekly Roster Matrix (with Print Preview button), By-Assistant View, and Diff View."""

from __future__ import annotations

import datetime as dt
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    ACTIVE_ROLE_TYPES,
    AppState,
    ClinicSession,
    PERIODS,
    PERIOD_LABELS,
    ROLE_TYPE_LABELS,
    month_days,
    month_week_labels,
    week_index_for_date,
)
from dental_scheduler.solver import ScheduleResult
from .dialogs import ClinicEditorDialog
from .theme import COLORS, format_short_date, get_doctor_style, clear_layout


class _ClickableCard(QtWidgets.QFrame):
    clicked = QtCore.Signal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class ScheduleTab(QtWidgets.QWidget):
    """Tab 3: Weekly Matrix (defaults to Week 1 for zero lag), By-Assistant View, and Diff View."""

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_state_changed: Callable[[bool], None],
        on_print_preview: Optional[Callable[[], None]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed
        self.on_print_preview = on_print_preview

        self._loaded_ym: tuple[int, int] = (0, 0)
        self._week_filter: str = "1"
        self._week_btns: dict[str, QtWidgets.QPushButton] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Sub-nav bar
        nav = QtWidgets.QFrame()
        nav.setObjectName("Card")
        n_lay = QtWidgets.QHBoxLayout(nav)
        n_lay.setContentsMargins(10, 6, 10, 6)
        n_lay.setSpacing(6)

        self._sub_btns: list[QtWidgets.QPushButton] = []
        for idx, lbl in enumerate(["📅 週班表", "👩‍⚕️ 依助理查看", "🔄 上次重算差異"]):
            b = QtWidgets.QPushButton(lbl)
            b.clicked.connect(lambda _c=False, i=idx: self.show_subview(i))
            n_lay.addWidget(b)
            self._sub_btns.append(b)

        n_lay.addStretch()

        if self.on_print_preview is not None:
            pbtn = QtWidgets.QPushButton("🖨️ 預覽列印（週班表）")
            pbtn.setObjectName("SuccessBtn")
            pbtn.clicked.connect(self.on_print_preview)
            n_lay.addWidget(pbtn)

        self.diff_pill = QtWidgets.QLabel("尚無重算差異")
        self.diff_pill.setStyleSheet(f"background:#E2E8F0; color:{COLORS['text_muted']}; font-weight:700; padding:3px 8px; border-radius:4px;")
        n_lay.addWidget(self.diff_pill)
        lay.addWidget(nav)

        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)

        # Subview 0: Weekly Matrix
        wk_w = QtWidgets.QWidget()
        wk_lay = QtWidgets.QVBoxLayout(wk_w)
        wk_lay.setContentsMargins(0, 0, 0, 0)
        wk_lay.setSpacing(6)

        bar = QtWidgets.QFrame()
        bar.setObjectName("Card")
        self.wk_bar_lay = QtWidgets.QHBoxLayout(bar)
        self.wk_bar_lay.setContentsMargins(10, 5, 10, 5)
        self.wk_bar_lay.setSpacing(4)
        wk_lay.addWidget(bar)

        self.wk_scroll = QtWidgets.QScrollArea()
        self.wk_scroll.setWidgetResizable(True)
        self.wk_inner = QtWidgets.QWidget()
        self.wk_grid = QtWidgets.QGridLayout(self.wk_inner)
        self.wk_grid.setContentsMargins(2, 2, 2, 2)
        self.wk_grid.setSpacing(4)
        self.wk_scroll.setWidget(self.wk_inner)
        wk_lay.addWidget(self.wk_scroll, 1)
        self.stack.addWidget(wk_w)

        # Subview 1: By-Assistant View
        asst_w = QtWidgets.QWidget()
        a_lay = QtWidgets.QVBoxLayout(asst_w)
        a_lay.setContentsMargins(0, 0, 0, 0)
        a_lay.setSpacing(6)

        self.balance_banner = QtWidgets.QLabel("")
        self.balance_banner.setWordWrap(True)
        self.balance_banner.setStyleSheet(
            f"background:{COLORS['surface_alt']}; color:{COLORS['text']}; padding:6px 10px; "
            f"border:1px solid {COLORS['border']}; border-radius:4px; font-weight:600;"
        )
        a_lay.addWidget(self.balance_banner)

        self.asst_table = QtWidgets.QTableWidget(0, 12)
        self.asst_table.setHorizontalHeaderLabels(
            [
                "助理",
                "狀態",
                "本月總診數",
                "本月總工時",
                "各週診數（上限）",
                "各週工時（上限）",
                "尚可多上（未達上限）",
                "週二早診機動（植牙加班）",
                "本月晚班",
                "高負荷",
                "本月請假",
                "本月多／少上（下月參考）",
            ]
        )
        self.asst_table.verticalHeader().setVisible(False)
        self.asst_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.asst_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.asst_table.itemSelectionChanged.connect(self._on_assistant_row_selected)
        a_lay.addWidget(self.asst_table, 1)

        self.shift_title = QtWidgets.QLabel("點選上方助理查看班次時間軸：")
        self.shift_title.setObjectName("SectionTitle")
        a_lay.addWidget(self.shift_title)

        self.shift_table = QtWidgets.QTableWidget(0, 6)
        self.shift_table.setHorizontalHeaderLabels(["日期", "診段", "門診／職務", "時間", "工時", "接班／鎖定備註"])
        self.shift_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.shift_table.verticalHeader().setVisible(False)
        self.shift_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        a_lay.addWidget(self.shift_table, 1)
        self.stack.addWidget(asst_w)

        # Subview 2: Diff View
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
        self.new_gaps_lbl.setStyleSheet(f"background:{COLORS['danger_soft']}; color:{COLORS['danger']}; padding:6px; border-radius:4px;")
        self.resolved_gaps_lbl = QtWidgets.QLabel("已解除缺口：無")
        self.resolved_gaps_lbl.setWordWrap(True)
        self.resolved_gaps_lbl.setStyleSheet(f"background:{COLORS['success_soft']}; color:#065F46; padding:6px; border-radius:4px;")
        gap_row.addWidget(self.new_gaps_lbl, 1)
        gap_row.addWidget(self.resolved_gaps_lbl, 1)
        d_lay.addLayout(gap_row)
        self.stack.addWidget(diff_w)

        self.show_subview(0)

    def show_subview(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._sub_btns):
            btn.setObjectName("PrimaryBtn" if i == index else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _rebuild_week_bar(self, year: int, month: int) -> None:
        self._loaded_ym = (year, month)
        clear_layout(self.wk_bar_lay)
        self._week_btns.clear()

        self.wk_bar_lay.addWidget(QtWidgets.QLabel("<b>週別篩選：</b>"))
        labels = month_week_labels(year, month, exclude_sunday=True)
        options = [(str(k), v) for k, v in sorted(labels.items())] + [("ALL", f"全部 ({month}月)")]
        if self._week_filter not in {o[0] for o in options}:
            self._week_filter = options[0][0]

        for code, lbl in options:
            b = QtWidgets.QPushButton(lbl)
            b.clicked.connect(lambda _c=False, c=code: self._set_week_filter(c))
            self.wk_bar_lay.addWidget(b)
            self._week_btns[code] = b

        self.wk_bar_lay.addStretch()
        tip = QtWidgets.QLabel("（點擊任一診次卡片可編輯時間／鎖定人員）")
        tip.setObjectName("MutedText")
        self.wk_bar_lay.addWidget(tip)
        self._update_week_btn_styles()

    def _set_week_filter(self, code: str) -> None:
        self._week_filter = code
        self._update_week_btn_styles()
        self._render_weekly_matrix()

    def _update_week_btn_styles(self) -> None:
        for code, b in self._week_btns.items():
            b.setObjectName("PrimaryBtn" if code == self._week_filter else "")
            b.style().unpolish(b)
            b.style().polish(b)

    def refresh(self) -> None:
        state = self.get_state()
        if self._loaded_ym != (state.year, state.month):
            self._rebuild_week_bar(state.year, state.month)
        self._render_weekly_matrix()
        self._render_assistant_view()
        self._render_diff_view()

    def _render_weekly_matrix(self) -> None:
        state = self.get_state()
        result = self.get_result()

        clear_layout(self.wk_grid)

        for col_i, htxt in enumerate(["日期", "☀ 早診 (AM)", "☀ 午診 (PM)", "🌙 晚診 (EVE)"]):
            hl = QtWidgets.QLabel(htxt)
            hl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            hl.setStyleSheet("background:#E2E8F0; font-weight:700; padding:5px; border:1px solid #CBD5E1;")
            self.wk_grid.addWidget(hl, 0, col_i)
        self.wk_grid.setColumnStretch(0, 0)
        for c in (1, 2, 3):
            self.wk_grid.setColumnStretch(c, 1)

        clinics_map: dict[tuple[str, str], list[ClinicSession]] = {}
        for c in state.active_clinics():
            clinics_map.setdefault((c.date, c.period), []).append(c)

        gap_map = {g.task_id: g for g in (result.gaps if result else [])}
        dates = [
            d_str
            for d_str in month_days(state.year, state.month)
            if dt.date.fromisoformat(d_str).weekday() != 6
            or any((d_str, p) in clinics_map for p in PERIODS)
        ]
        if self._week_filter != "ALL":
            twk = int(self._week_filter)
            dates = [d for d in dates if week_index_for_date(d) == twk]

        for r_idx, date_str in enumerate(dates, start=1):
            dcell = QtWidgets.QFrame()
            dcell.setFixedWidth(105)
            dcell.setStyleSheet(f"QFrame {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']}; }}")
            dl = QtWidgets.QVBoxLayout(dcell)
            dl.setContentsMargins(6, 6, 6, 6)
            dl.addWidget(QtWidgets.QLabel(f"<b>{format_short_date(date_str)}</b>"))
            dl.addWidget(QtWidgets.QLabel(f"第{week_index_for_date(date_str)}週"))
            dl.addStretch()
            self.wk_grid.addWidget(dcell, r_idx, 0)

            for c_idx, period in enumerate(PERIODS, start=1):
                slot = QtWidgets.QFrame()
                slot.setStyleSheet(f"QFrame {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']}; }}")
                sl = QtWidgets.QVBoxLayout(slot)
                sl.setContentsMargins(5, 4, 5, 4)
                sl.setSpacing(3)
                sl.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

                day_p = sorted(clinics_map.get((date_str, period), []), key=lambda x: (x.start_time, x.doctor_code))
                if not day_p:
                    empty = QtWidgets.QLabel("—")
                    empty.setStyleSheet("color:#CBD5E1; border:none;")
                    sl.addWidget(empty)
                else:
                    for cl in day_p:
                        doc_rule = state.doctor_rules.get(cl.doctor_code)
                        st = get_doctor_style(cl.doctor_code, doc_rule.color if doc_rule else None)
                        has_gap = cl.id in gap_map
                        bg = COLORS["danger_soft"] if has_gap else st["bg"]
                        bdr = COLORS["danger"] if has_gap else st["accent"]
                        card = _ClickableCard()
                        card.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                        card.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid {bdr}; border-radius:3px; }}")
                        c_lay = QtWidgets.QVBoxLayout(card)
                        c_lay.setContentsMargins(5, 3, 5, 3)
                        c_lay.setSpacing(1)

                        assigned = result.clinic_assignments.get(cl.id, []) if result else []
                        lock_set = set(cl.locked_assistants)
                        names = [f"🔒{n}" if n in lock_set else n for n in assigned]
                        staff_txt = "、".join(names) if names else "（尚未排班）"
                        doc_rule = state.doctor_rules.get(cl.doctor_code)
                        doc_name = doc_rule.name if doc_rule else cl.doctor_code
                        top_lbl = QtWidgets.QLabel(
                            f"<b style='color:{st['fg']};'>{cl.doctor_code} {doc_name}</b> "
                            f"{cl.start_time}–{cl.end_time}{' 🔥' if cl.is_high_load else ''}"
                            + (f" <b style='color:{COLORS['danger']};'>⚠缺口</b>" if has_gap else "")
                        )
                        top_lbl.setStyleSheet("border:none; background:transparent;")
                        bot_lbl = QtWidgets.QLabel(staff_txt)
                        bot_lbl.setWordWrap(True)
                        bot_lbl.setStyleSheet("border:none; background:transparent;")
                        c_lay.addWidget(top_lbl)
                        c_lay.addWidget(bot_lbl)
                        card.clicked.connect(lambda clinic=cl: self._open_clinic_editor(clinic))
                        sl.addWidget(card)

                # Duty role footer (櫃台人員分開排班，不在此顯示)
                if day_p or any(
                    state.role_rules.get(f"{period}_{rt}") and state.role_rules[f"{period}_{rt}"].status == "enabled"
                    for rt in ACTIVE_ROLE_TYPES
                ):
                    role_parts = []
                    for rt in ACTIVE_ROLE_TYPES:
                        rr = state.role_rules.get(f"{period}_{rt}")
                        rlbl = ROLE_TYPE_LABELS[rt]
                        if rr is None or rr.status == "unset":
                            role_parts.append(f"{rlbl}:未設定")
                        elif rr.status == "disabled":
                            role_parts.append(f"{rlbl}:不需要")
                        else:
                            sid = f"{date_str}_{period}_{rt}"
                            r_asgn = result.role_assignments.get(sid, []) if result else []
                            role_parts.append(f"{rlbl}:{'、'.join(r_asgn) if r_asgn else '缺人'}")
                    rl = QtWidgets.QLabel(" ｜ ".join(role_parts))
                    rl.setStyleSheet(f"font-size:8pt; color:{COLORS['text_muted']}; border:none;")
                    sl.addWidget(rl)

                self.wk_grid.addWidget(slot, r_idx, c_idx)

    def _open_clinic_editor(self, clinic: ClinicSession) -> None:
        ClinicEditorDialog(self, self.get_state(), self.get_result(), self.on_state_changed, clinic=clinic).exec()

    def _render_assistant_view(self) -> None:
        state = self.get_state()
        result = self.get_result()
        assts = state.visible_assistants()
        self.asst_table.setRowCount(len(assts))
        w_keys = sorted(month_week_labels(state.year, state.month, exclude_sunday=True).keys())

        if result:
            active_stats = [
                result.assistant_stats[a.name]
                for a in state.active_assistants()
                if a.name in result.assistant_stats
            ]
            avg_c = (sum(s.total_clinics for s in active_stats) / len(active_stats)) if active_stats else 0.0
            avg_h = (sum(s.total_hours for s in active_stats) / len(active_stats)) if active_stats else 0.0
            over_list = [f"{s.name}(+{s.delta_clinics_vs_avg:g})" for s in active_stats if s.delta_clinics_vs_avg >= 0.5]
            under_list = [f"{s.name}({s.delta_clinics_vs_avg:g})" for s in active_stats if s.delta_clinics_vs_avg <= -0.5]
            carry_txt = " ｜ 🔄 已套用上月結轉補償" if state.carryover_balance else ""
            hol_weeks = state.holiday_weeks()
            hol_txt = (
                " ｜ 🎌 假日週(" + "、".join(f"W{w}:限{state.holiday_weekly_clinic_cap}診" for w in sorted(hol_weeks)) + ")"
                if hol_weeks
                else ""
            )
            mode_line = (
                f"🎯 {result.optimization_mode_label}：在職 {len(active_stats)} 人平均每月 {avg_c:.1f} 診 / {avg_h:.1f}h"
                f"（約每週 {result.avg_weekly_clinics:.1f} 診 / {result.avg_weekly_hours:.1f}h）"
                f"{hol_txt}"
                f"{f' ｜ {result.surplus_assessment}' if result.surplus_assessment else ''}"
            )
            if not over_list and not under_list:
                bal_txt = f"{mode_line}\n⚖️ 公平差額：本月工時均勻平衡{carry_txt}"
            else:
                o_s = "、".join(over_list) if over_list else "無"
                u_s = "、".join(under_list) if under_list else "無"
                bal_txt = f"{mode_line}\n⚖️ 公平差額：🔺 多上（下月可少排）：{o_s} ｜ 🔻 少上（下月可補排）：{u_s}{carry_txt}"
            self.balance_banner.setText(bal_txt)
        else:
            self.balance_banner.setText("⚖️ 尚未排班，請按右上角「⚡ 自動排班」後檢視最佳化（最少人力）平均診數、工時與可多上餘裕。")

        for r, a in enumerate(assts):
            st_obj = result.assistant_stats.get(a.name) if result else None
            period_tags = [lbl for ok, lbl in [(a.can_morning, "早"), (a.can_afternoon, "午"), (a.can_evening, "晚")] if not ok]
            p_suffix = f" [不上{'/'.join(period_tags)}]" if period_tags else ""
            status_txt = ("停用" if not a.active else ("熟手" if a.is_independent else "需搭配(非獨立)")) + p_suffix
            if st_obj:
                hol_wks = state.holiday_weeks()
                wc_str = " ".join(
                    f"W{w}:{st_obj.weekly_clinics.get(str(w), 0)}/{state.week_clinic_cap(a, w)}"
                    + ("*" if w in hol_wks else "")
                    for w in w_keys
                ) + (" (*國定假日週)" if hol_wks else f" (上限{a.weekly_target_clinics}診)")
                wh_str = " ".join(f"W{w}:{st_obj.weekly_hours.get(str(w), 0.0):.1f}" for w in w_keys) + f" (上限{a.weekly_max_hours:.0f}h)"
                w_add_detail = " ".join(
                    f"W{w}:+{st_obj.weekly_addable_clinics.get(str(w), 0)}" for w in w_keys
                )
                headroom_str = (
                    f"+{st_obj.total_addable_clinics} 診 (剩 {st_obj.total_remaining_hours:.1f}h)｜{w_add_detail}"
                    if a.active
                    else "—"
                )
                tue_dates_fmt = [
                    f"{int(d[5:7])}/{int(d[8:10])}" for d in st_obj.tuesday_am_free_dates
                ]
                tue_str = "、".join(tue_dates_fmt) if tue_dates_fmt else ("無空檔／上限已滿" if a.active else "—")
                eve_str = f"{st_obj.evening_count}" if a.can_evening else f"{st_obj.evening_count} (不上晚診)"
                note_txt = st_obj.next_month_note or "—"
                vals = [
                    a.name,
                    status_txt,
                    str(st_obj.total_clinics),
                    f"{st_obj.total_hours:.1f}h",
                    wc_str,
                    wh_str,
                    headroom_str,
                    tue_str,
                    eve_str,
                    str(st_obj.high_load_count),
                    str(st_obj.leave_count),
                    note_txt,
                ]
            else:
                lv = sum(1 for u in state.unavailabilities if u.assistant_name == a.name)
                vals = [
                    a.name,
                    status_txt,
                    "0",
                    "0.0h",
                    f"上限 {a.weekly_target_clinics}診",
                    f"上限 {a.weekly_max_hours:.0f}h",
                    "—",
                    "—",
                    "0",
                    "0",
                    str(lv),
                    "—",
                ]

            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c in (0, 1, 2, 3, 8, 9, 10):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if c == 6 and st_obj is not None and a.active:
                    it.setForeground(QtGui.QColor("#047857" if st_obj.total_addable_clinics > 0 else "#94A3B8"))
                if c == 11 and st_obj is not None:
                    if st_obj.delta_clinics_vs_avg >= 0.5:
                        it.setForeground(QtGui.QColor("#B45309"))
                    elif st_obj.delta_clinics_vs_avg <= -0.5:
                        it.setForeground(QtGui.QColor("#1D4ED8"))
                    else:
                        it.setForeground(QtGui.QColor("#047857"))
                self.asst_table.setItem(r, c, it)

        self.asst_table.resizeColumnsToContents()

    def _on_assistant_row_selected(self) -> None:
        row = self.asst_table.currentRow()
        if row < 0:
            return
        name = self.asst_table.item(row, 0).text()
        result = self.get_result()
        self.shift_title.setText(f"👩‍⚕️ {name} 班次時間軸（含 16:30 無重疊接班標記）")
        shifts = result.assistant_stats[name].shifts if (result and name in result.assistant_stats) else []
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

    def _render_diff_view(self) -> None:
        result = self.get_result()
        diff = result.diff if result else None
        if diff is None:
            self.diff_pill.setText("尚無重算差異")
            self.diff_summary_lbl.setText("尚未執行重算，或前次無差異紀錄。")
            self.diff_table.setRowCount(0)
            self.new_gaps_lbl.setText("新增缺口：無")
            self.resolved_gaps_lbl.setText("已解除缺口：無")
            return

        self.diff_pill.setText(diff.summary_text)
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
        self.resolved_gaps_lbl.setText("已解除缺口：\n" + ("\n".join(f"• {g}" for g in diff.resolved_gaps) if diff.resolved_gaps else "無"))
