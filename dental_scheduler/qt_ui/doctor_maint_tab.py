"""Tab 2 (Qt 6): Dedicated Doctor Clinic Maintenance & Multi-Month (1-3+ Months Ahead) Builder."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    confirm_date_closed,
    cycle_date_range,
    cycle_index_for_date,
    date_data_status,
    default_cycle_index_for_state,
    format_clinic_staff_requirement,
    format_doctor_display,
    set_doctor_day_shifts,
    short_holiday_label,
    week_workdates_mon_sat,
    weeks_in_cycle,
)
from dental_scheduler.solver import ScheduleResult
from .dialogs import DayClinicsDialog, DoctorEditorDialog
from .theme import COLORS, ToggleSwitch, get_doctor_style, clear_layout


WEEKDAY_HEADERS = ["週一", "週二", "週三", "週四", "週五", "週六"]

SHIFT_STAMPS: list[tuple[str, str, tuple[str, ...]]] = [
    ("AM", "早診", ("AM",)),
    ("PM", "午診", ("PM",)),
    ("EVE", "晚診", ("EVE",)),
    ("AM_PM", "早午診", ("AM", "PM")),
    ("PM_EVE", "午晚診", ("PM", "EVE")),
    ("FULL", "全天（早午晚）", ("AM", "PM", "EVE")),
    ("PM_IK", "🟣🟢 午診（I+K 共用診）", ("PM",)),
    ("PM_EVE_IK", "🟣🟢 午晚診（午 I+K 共用＋晚）", ("PM", "EVE")),
    ("OFF", "🚫 醫師請假／休診", ()),
]


class _MaintDayCell(QtWidgets.QFrame):
    clicked = QtCore.Signal()
    double_clicked = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self._click_timer = QtCore.QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self.clicked.emit)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            interval = max(120, QtWidgets.QApplication.doubleClickInterval())
            self._click_timer.start(interval)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._click_timer.stop()
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class DoctorMaintenanceTab(QtWidgets.QWidget):
    """Tab 2: 4-week rolling cycle Doctor Clinic Maintenance, shift stamping & leave marking."""

    cycle_changed = QtCore.Signal(int)

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], ScheduleResult | None],
        get_saved_months: Callable[[], list[tuple[int, int]]],
        on_switch_month: Callable[[int, int], None],
        on_open_create_months: Callable[[], None],
        on_clinics_changed: Callable[[], None],
        on_open_day_changed: Callable[[bool], None],
        on_save_default_template: Optional[Callable[[int], tuple[Path, int]]] = None,
        on_apply_default_template: Optional[Callable[[int], int]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.get_saved_months = get_saved_months
        self.on_switch_month = on_switch_month
        self.on_open_create_months = on_open_create_months
        self.on_clinics_changed = on_clinics_changed
        self.on_open_day_changed = on_open_day_changed
        self.on_save_default_template = on_save_default_template
        self.on_apply_default_template = on_apply_default_template

        self._loaded_ym: tuple[int, int] = (0, 0)
        self._active_cycle: int = 1
        self._loaded_cycle: int = 0
        self._selected_doctor: str = "K"
        self._selected_stamp: str = "PM_EVE"
        self._doc_btns: dict[str, QtWidgets.QPushButton] = {}
        self._stamp_radios: dict[str, QtWidgets.QRadioButton] = {}
        self._weekday_radios: dict[int, QtWidgets.QRadioButton] = {}
        self._weekday_headers: list[QtWidgets.QLabel] = []
        self._cells: dict[str, _MaintDayCell] = {}
        self._cell_labels: dict[str, tuple[QtWidgets.QLabel, QtWidgets.QLabel, QtWidgets.QLabel]] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Top Bar (2 compact rows so minimumSizeHint stays well under 1440 at 120% zoom)
        top_card = QtWidgets.QFrame()
        top_card.setObjectName("Card")
        t_outer = QtWidgets.QVBoxLayout(top_card)
        t_outer.setContentsMargins(10, 6, 10, 6)
        t_outer.setSpacing(5)

        t_lay = QtWidgets.QHBoxLayout()
        t_lay.setSpacing(6)

        t_lbl = QtWidgets.QLabel("🗓️ 醫師門診維護 — 四週變形週期：")
        t_lbl.setObjectName("SectionTitle")
        t_lay.addWidget(t_lbl)

        self.btn_prev_cycle = QtWidgets.QPushButton("◀")
        self.btn_prev_cycle.setFixedWidth(26)
        self.btn_prev_cycle.setToolTip("切換上一四週週期")
        self.btn_prev_cycle.clicked.connect(
            lambda: self.set_active_cycle(max(1, self._active_cycle - 1), emit_signal=True)
        )
        self.btn_prev_cycle.setVisible(False)
        t_lay.addWidget(self.btn_prev_cycle)

        self.cycle_cb = QtWidgets.QComboBox()
        self.cycle_cb.setMinimumWidth(160)
        self.cycle_cb.setToolTip("切換四週變形班表週期（固定 4 週＝24 個週一～週六排診日）")
        self.cycle_cb.currentIndexChanged.connect(self._on_cycle_combo_changed)
        t_lay.addWidget(self.cycle_cb)

        self.btn_next_cycle = QtWidgets.QPushButton("▶")
        self.btn_next_cycle.setFixedWidth(26)
        self.btn_next_cycle.setToolTip("切換下一四週週期")
        self.btn_next_cycle.clicked.connect(
            lambda: self.set_active_cycle(self._active_cycle + 1, emit_signal=True)
        )
        self.btn_next_cycle.setVisible(False)
        t_lay.addWidget(self.btn_next_cycle)

        t_lay.addSpacing(8)

        lock_lbl = QtWidgets.QLabel("編輯保護：")
        lock_lbl.setStyleSheet("font-weight:700;")
        t_lay.addWidget(lock_lbl)
        self.edit_lock_switch = ToggleSwitch(
            initial=True,
            on_text="門診鎖定 🔒",
            off_text="編輯中 🔓",
            on_color=COLORS["danger"],
        )
        self.edit_lock_switch.toggled.connect(self._on_edit_lock_toggled)
        t_lay.addWidget(self.edit_lock_switch)

        t_lay.addStretch()
        t_outer.addLayout(t_lay)

        self.counts_lay = QtWidgets.QHBoxLayout()
        self.counts_lay.setSpacing(5)
        t_outer.addLayout(self.counts_lay)
        root.addWidget(top_card)

        # Main Split: Left Tool Palette + Right 6-Col Solid-Grid Calendar
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(8)

        left_scroll = QtWidgets.QScrollArea()
        left_scroll.setObjectName("Card")
        left_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        left_scroll.setWidgetResizable(True)
        left_scroll.setFixedWidth(310)
        left_card = QtWidgets.QFrame()
        left_card.setObjectName("Card")
        l_lay = QtWidgets.QVBoxLayout(left_card)
        l_lay.setContentsMargins(10, 10, 10, 10)
        l_lay.setSpacing(8)
        l_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        left_scroll.setWidget(left_card)

        s1_row = QtWidgets.QHBoxLayout()
        s1 = QtWidgets.QLabel("1️⃣ 選擇要維護的醫師")
        s1.setObjectName("SectionTitle")
        s1_row.addWidget(s1)
        s1_row.addStretch()
        self.add_doc_btn = QtWidgets.QPushButton("➕ 新增醫師")
        self.add_doc_btn.setObjectName("PrimaryBtn")
        self.add_doc_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.add_doc_btn.clicked.connect(self._open_add_doctor_dialog)
        s1_row.addWidget(self.add_doc_btn)
        l_lay.addLayout(s1_row)

        self.doc_grid = QtWidgets.QGridLayout()
        self.doc_grid.setSpacing(5)
        l_lay.addLayout(self.doc_grid)

        # Doctor active participation switch card
        active_card = QtWidgets.QFrame()
        active_card.setObjectName("SubCard")
        ac_lay = QtWidgets.QHBoxLayout(active_card)
        ac_lay.setContentsMargins(8, 6, 8, 6)
        ac_lay.setSpacing(6)
        ac_lay.addWidget(QtWidgets.QLabel("排診狀態："))
        self.doc_active_switch = ToggleSwitch(
            initial=True,
            on_text="參加排診 ✔",
            off_text="未參加排診",
            on_color=COLORS["success"],
        )
        self.doc_active_switch.toggled.connect(self._on_doc_active_toggled)
        ac_lay.addWidget(self.doc_active_switch)
        ac_lay.addStretch()
        self.edit_doc_btn = QtWidgets.QPushButton("✏️ 編輯")
        self.edit_doc_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.edit_doc_btn.clicked.connect(self._open_edit_doctor_dialog)
        ac_lay.addWidget(self.edit_doc_btn)
        l_lay.addWidget(active_card)

        s2 = QtWidgets.QLabel("2️⃣ 選擇蓋章班別（點選右側日期套用）")
        s2.setObjectName("SectionTitle")
        l_lay.addWidget(s2)

        stamp_box = QtWidgets.QFrame()
        stamp_box.setObjectName("SubCard")
        st_lay = QtWidgets.QVBoxLayout(stamp_box)
        st_lay.setContentsMargins(8, 6, 8, 6)
        st_lay.setSpacing(3)
        self.stamp_group = QtWidgets.QButtonGroup(self)
        for key, label, _ in SHIFT_STAMPS:
            rb = QtWidgets.QRadioButton(label)
            if key == self._selected_stamp:
                rb.setChecked(True)
            if key == "OFF":
                rb.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
            rb.toggled.connect(lambda ch, k=key: self._on_stamp_toggled(k, ch))
            self.stamp_group.addButton(rb)
            self._stamp_radios[key] = rb
            st_lay.addWidget(rb)
        l_lay.addWidget(stamp_box)

        self._batch_section_lbl = QtWidgets.QLabel("3️⃣ 依星期整週期快速套用（單選一天）")
        self._batch_section_lbl.setObjectName("SectionTitle")
        self._batch_section_lbl.setVisible(False)
        l_lay.addWidget(self._batch_section_lbl)

        self._weekday_selector_widget = QtWidgets.QWidget(self)
        wd_row = QtWidgets.QHBoxLayout(self._weekday_selector_widget)
        wd_row.setContentsMargins(0, 0, 0, 0)
        self.weekday_group = QtWidgets.QButtonGroup(self)
        self.weekday_group.setExclusive(True)
        for wd_i, wd_txt in enumerate(["一", "二", "三", "四", "五", "六"]):
            rb = QtWidgets.QRadioButton(wd_txt)
            if wd_i == 0:
                rb.setChecked(True)
            rb.setVisible(False)
            self.weekday_group.addButton(rb, wd_i)
            self._weekday_radios[wd_i] = rb
            wd_row.addWidget(rb)
        self.weekday_group.idToggled.connect(self._on_weekday_selected)
        self._weekday_selector_widget.setVisible(False)
        l_lay.addWidget(self._weekday_selector_widget)

        self.batch_btn = QtWidgets.QPushButton("✅ 套用所有【週一】至本週期（4 週）")
        self.batch_btn.setObjectName("SuccessBtn")
        self.batch_btn.clicked.connect(self._batch_apply_weekdays)
        self.batch_btn.setVisible(False)
        l_lay.addWidget(self.batch_btn)

        self.clr_btn = QtWidgets.QPushButton("🗑️ 清空此醫師本週期門診")
        self.clr_btn.setObjectName("DangerBtn")
        self.clr_btn.clicked.connect(self._clear_doctor_month)
        l_lay.addWidget(self.clr_btn)

        s4 = QtWidgets.QLabel("3️⃣ 預設醫師班表範本")
        s4.setObjectName("SectionTitle")
        l_lay.addWidget(s4)

        self.btn_save_default_tpl = QtWidgets.QPushButton("📌 將本週期設為預設醫師班表")
        self.btn_save_default_tpl.setObjectName("PrimaryBtn")
        self.btn_save_default_tpl.setToolTip("將目前顯示的四週週期診次存成預設醫師班表，往後切換新週期或建立新月份時會自動帶入")
        self.btn_save_default_tpl.clicked.connect(self._save_as_default_template)
        l_lay.addWidget(self.btn_save_default_tpl)

        self.btn_apply_default_tpl = QtWidgets.QPushButton("📋 帶入預設醫師班表至本週期")
        self.btn_apply_default_tpl.setToolTip("以已儲存的預設醫師班表範本覆寫帶入至目前四週週期（保留各醫師最新預設時間規則）")
        self.btn_apply_default_tpl.clicked.connect(self._apply_default_template)
        l_lay.addWidget(self.btn_apply_default_tpl)

        tip = QtWidgets.QLabel("💡 關閉上方「門診鎖定 🔒」後即可編輯\n💡 單擊日期：亮起開診／再點一次取消休診\n💡 雙擊日期：開啟單日細項（如修改 Dr.K 16:30）")
        tip.setObjectName("MutedText")
        tip.setWordWrap(True)
        l_lay.addWidget(tip)

        # Right Main Calendar Area
        right_card = QtWidgets.QFrame()
        right_card.setObjectName("Card")
        r_lay = QtWidgets.QVBoxLayout(right_card)
        r_lay.setContentsMargins(10, 8, 10, 10)
        r_lay.setSpacing(6)

        self.cal_banner = QtWidgets.QLabel("")
        self.cal_banner.setObjectName("SectionTitle")
        self.cal_banner.setWordWrap(True)
        self.cal_banner.setMinimumWidth(0)
        r_lay.addWidget(self.cal_banner)

        self.maint_lock_banner = QtWidgets.QLabel(
            "🔒 門診維護已預設鎖定（防止誤觸開診／清診）— 如需編輯，請關閉上方「門診鎖定 🔒」開關"
        )
        self.maint_lock_banner.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.maint_lock_banner.setStyleSheet(
            f"background:{COLORS['locked_bg']}; color:#C2410C; border:1px solid {COLORS['locked_border']}; "
            "font-weight:700; padding:4px 8px; border-radius:4px;"
        )
        r_lay.addWidget(self.maint_lock_banner)

        self.ik_shared_note_lbl = QtWidgets.QLabel(
            "💡 週一、二、四下午：排班填入 Dr.K 就好（Dr.I 上前半、Dr.K 上後半，I＋K 共用此班，不需重複排 Dr.I）。"
        )
        self.ik_shared_note_lbl.setWordWrap(True)
        self.ik_shared_note_lbl.setStyleSheet(
            "background:#EBF5FF; color:#1E40AF; border:1px solid #BFDBFE; "
            "border-radius:8px; padding:6px 10px; font-weight:600;"
        )
        r_lay.addWidget(self.ik_shared_note_lbl)

        grid_scroll = QtWidgets.QScrollArea()
        grid_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        grid_scroll.setWidgetResizable(True)
        self.grid_frame = QtWidgets.QFrame()
        self.grid_frame.setStyleSheet(f"QFrame {{ background-color: {COLORS['grid_line']}; border: none; }}")
        self.grid_lay = QtWidgets.QGridLayout(self.grid_frame)
        self.grid_lay.setContentsMargins(1, 1, 1, 1)
        self.grid_lay.setSpacing(1)
        grid_scroll.setWidget(self.grid_frame)
        r_lay.addWidget(grid_scroll, 1)

        body.addWidget(left_scroll)
        body.addWidget(right_card, 1)
        root.addLayout(body, 1)

    def get_active_cycle(self) -> int:
        return self._active_cycle

    def set_active_cycle(self, cycle_idx: int, emit_signal: bool = False) -> None:
        """Switch DoctorMaintenanceTab strictly to the 4-week rolling cycle `cycle_idx` (24 Mon-Sat workdays)."""
        c_idx = max(1, int(cycle_idx))
        changed = c_idx != self._active_cycle
        self._active_cycle = c_idx
        if self._loaded_cycle != c_idx or not self._cells:
            self._rebuild_grid(c_idx)
        self._sync_cycle_selector()
        self._refresh_doctor_buttons()
        self._refresh_counts()
        self._render_all_cells()
        self._sync_lock_ui()
        if emit_signal and changed:
            self.cycle_changed.emit(c_idx)

    def _sync_cycle_selector(self) -> None:
        state = self.get_state()
        cur_c = max(1, int(self._active_cycle or 1))
        def_c = default_cycle_index_for_state(state)
        c_idxs: set[int] = {def_c, cur_c}
        for c in state.clinics:
            if not c.cancelled:
                c_idxs.add(cycle_index_for_date(c.date))
        for adj in (max(1, cur_c - 1), cur_c + 1, cur_c + 2):
            c_idxs.add(adj)
        ordered = sorted(c for c in c_idxs if c >= 1)

        self.cycle_cb.blockSignals(True)
        self.cycle_cb.clear()
        sel_pos = 0
        for i, ci in enumerate(ordered):
            cs, ce = cycle_date_range(ci)
            self.cycle_cb.addItem(f"第 {ci} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day})", ci)
            if ci == cur_c:
                sel_pos = i
        self.cycle_cb.setCurrentIndex(sel_pos)
        self.cycle_cb.blockSignals(False)
        self.btn_prev_cycle.setEnabled(cur_c > 1)

    def _on_cycle_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        ci = self.cycle_cb.itemData(idx)
        if ci is not None:
            self.set_active_cycle(int(ci), emit_signal=True)

    def _rebuild_grid(self, cycle_idx: int) -> None:
        c_idx = max(1, int(cycle_idx))
        self._loaded_cycle = c_idx
        cyc_weeks = weeks_in_cycle(c_idx)

        clear_layout(self.grid_lay)
        self._cells.clear()
        self._cell_labels.clear()
        self._weekday_headers.clear()

        for col, wd in enumerate(WEEKDAY_HEADERS):
            lbl = QtWidgets.QLabel(wd)
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedHeight(26)
            self._weekday_headers.append(lbl)
            self.grid_lay.addWidget(lbl, 0, col)
            self.grid_lay.setColumnStretch(col, 1)
        self._style_weekday_headers()

        for r_idx, wk in enumerate(cyc_weeks, start=1):
            self.grid_lay.setRowStretch(r_idx, 1)
            for c_pos, date_str in enumerate(week_workdates_mon_sat(wk)):
                d_obj = dt.date.fromisoformat(date_str)
                cell = _MaintDayCell()
                cell.setMinimumHeight(74)
                cell.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                clay = QtWidgets.QVBoxLayout(cell)
                clay.setContentsMargins(5, 4, 5, 4)
                clay.setSpacing(2)

                d_lbl = QtWidgets.QLabel(f"{d_obj.month}/{d_obj.day}")
                d_lbl.setStyleSheet("font-size:8.5pt; font-weight:700; border:none; background:transparent;")
                main_lbl = QtWidgets.QLabel("")
                main_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                other_lbl = QtWidgets.QLabel("")
                other_lbl.setWordWrap(True)
                other_lbl.setStyleSheet(f"font-size:7.5pt; color:{COLORS['text_subtle']}; border:none; background:transparent;")

                clay.addWidget(d_lbl)
                clay.addWidget(main_lbl)
                clay.addWidget(other_lbl)
                clay.addStretch()

                cell.clicked.connect(lambda d=date_str: self._stamp_date(d))
                cell.double_clicked.connect(lambda d=date_str: self._open_day_dialog(d))
                self.grid_lay.addWidget(cell, r_idx, c_pos)
                self._cells[date_str] = cell
                self._cell_labels[date_str] = (d_lbl, main_lbl, other_lbl)

    def refresh(self) -> None:
        state = self.get_state()
        ym_changed = self._loaded_ym != (state.year, state.month)
        if ym_changed:
            self._loaded_ym = (state.year, state.month)
            win = self.window()
            cal_c = None
            if hasattr(win, "calendar_tab") and hasattr(win.calendar_tab, "get_active_cycle"):
                try:
                    cal_c = int(win.calendar_tab.get_active_cycle())
                except Exception:
                    cal_c = None
            self._active_cycle = cal_c if cal_c is not None else default_cycle_index_for_state(state)

        if self._loaded_cycle != self._active_cycle or not self._cells:
            self._rebuild_grid(self._active_cycle)

        self._sync_cycle_selector()

        self._refresh_doctor_buttons()
        self._refresh_counts()
        self._render_all_cells()
        self._sync_lock_ui()

    def _select_doctor(self, code: str) -> None:
        self._selected_doctor = code
        self._refresh_doctor_buttons()
        self._render_all_cells()

    def _on_stamp_toggled(self, key: str, checked: bool) -> None:
        if checked:
            self._selected_stamp = key

    def _on_weekday_selected(self, _wd_id: int, checked: bool) -> None:
        if not checked:
            return
        self._style_weekday_headers()
        self._render_all_cells()

    def _style_weekday_headers(self) -> None:
        selected_wd = self.weekday_group.checkedId()
        if hasattr(self, "batch_btn") and 0 <= selected_wd < len(WEEKDAY_HEADERS):
            self.batch_btn.setText(f"✅ 套用所有【{WEEKDAY_HEADERS[selected_wd]}】至本週期（4 週）")
        for col, lbl in enumerate(self._weekday_headers):
            wd_txt = WEEKDAY_HEADERS[col]
            is_sat = col == 5
            if is_sat:
                lbl.setToolTip("週六僅開放早診／午診（週六晚診與週日整天固定休診已鎖定）")
            else:
                lbl.setToolTip("")
            if col == selected_wd:
                lbl.setText(
                    "🟨 週六 (套用目標·晚休🔒)" if is_sat else f"🟨 {wd_txt} (套用目標)"
                )
                lbl.setStyleSheet(
                    "background:#FEF08A; color:#92400E; font-weight:700; border:2px solid #F59E0B;"
                )
            else:
                lbl.setText("週六 (晚休🔒)" if is_sat else wd_txt)
                lbl.setStyleSheet(
                    f"background:{'#FEE2E2' if is_sat else '#E2E8F0'}; "
                    f"color:{'#B91C1C' if is_sat else COLORS['text']}; font-weight:700; border:none;"
                )

    def _refresh_doctor_buttons(self) -> None:
        state = self.get_state()
        codes = state.visible_doctor_codes()
        if codes and self._selected_doctor not in codes:
            self._selected_doctor = codes[0]

        clear_layout(self.doc_grid)
        self._doc_btns.clear()

        for i, code in enumerate(codes):
            rule = state.doctor_rules[code]
            name = rule.name
            st = get_doctor_style(code, rule.color)
            is_sel = code == self._selected_doctor
            disp = format_doctor_display(code, name)
            btn = QtWidgets.QPushButton(
                f"{'▶ ' if is_sel else ''}{disp}" + ("" if rule.active else " (停)")
            )
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, dc=code: self._select_doctor(dc))

            if not rule.active:
                border_col = "#0F172A" if is_sel else "#CBD5E1"
                bw = 2 if is_sel else 1
                btn.setStyleSheet(
                    f"QPushButton {{ background:#F1F5F9; color:#64748B; "
                    f"border:{bw}px solid {border_col}; font-weight:700; padding:5px 4px; }}"
                )
            elif is_sel:
                btn.setStyleSheet(
                    f"QPushButton {{ background:{st['solid_bg']}; color:{st['solid_fg']}; "
                    f"border:2px solid #0F172A; font-weight:700; padding:5px 4px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background:{st['bg']}; color:{st['fg']}; "
                    f"border:1px solid {st['border']}; font-weight:700; padding:5px 4px; }}"
                )
            self.doc_grid.addWidget(btn, i // 2, i % 2)
            self._doc_btns[code] = btn

        doc_rule = state.doctor_rules.get(self._selected_doctor)
        is_active = doc_rule.active if doc_rule else True
        self.doc_active_switch.blockSignals(True)
        self.doc_active_switch.setChecked(is_active)
        self.doc_active_switch.blockSignals(False)

        doc_disp = format_doctor_display(self._selected_doctor, doc_rule.name if doc_rule else "")
        req_suffix = (
            f"｜{format_clinic_staff_requirement(doc_rule.min_staff, doc_rule.desired_staff, doc_rule.designated_min_count, doc_rule.code)}"
            if doc_rule is not None
            else ""
        )
        cs, ce = cycle_date_range(max(1, int(self._active_cycle or 1)))
        cyc_tag = f"第 {self._active_cycle} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day}｜四週變形 24 排診日)"
        if is_active:
            self.cal_banner.setText(
                f"📅 {cyc_tag} — 目前編輯：【{doc_disp}{req_suffix}】（點擊日期套用所選班別或請假休診）"
            )
            self.cal_banner.setStyleSheet("")
        else:
            self.cal_banner.setText(
                f"⏸️ {cyc_tag} — 【{doc_disp}{req_suffix}】目前未參加排診（開啟左側開關即可掛入醫師檔）"
            )
            self.cal_banner.setStyleSheet(f"color:{COLORS['danger']};")

        is_k = self._selected_doctor == "K"
        for k_stamp in ("PM_IK", "PM_EVE_IK"):
            rb = self._stamp_radios.get(k_stamp)
            if rb is not None:
                rb.setVisible(is_k)
        if not is_k and self._selected_stamp in ("PM_IK", "PM_EVE_IK"):
            fallback = "PM" if self._selected_stamp == "PM_IK" else "PM_EVE"
            self._selected_stamp = fallback
            if fallback in self._stamp_radios:
                self._stamp_radios[fallback].setChecked(True)

    def _is_maint_locked(self) -> bool:
        return hasattr(self, "edit_lock_switch") and self.edit_lock_switch.isChecked()

    def _on_edit_lock_toggled(self, _checked: bool) -> None:
        self._sync_lock_ui()

    def _sync_lock_ui(self) -> None:
        state = self.get_state()
        locked = self._is_maint_locked() or state.finalized
        if hasattr(self, "maint_lock_banner"):
            if state.finalized:
                self.maint_lock_banner.setText("🔒 本月班表已定案鎖死，僅供查閱，無法再修改門診。")
                self.maint_lock_banner.setVisible(True)
            else:
                self.maint_lock_banner.setText(
                    "🔒 門診維護已預設鎖定（防止誤觸開診／清診）— 如需編輯，請關閉上方「門診鎖定 🔒」開關"
                )
                self.maint_lock_banner.setVisible(locked)
        for btn in (self.add_doc_btn, self.edit_doc_btn, self.batch_btn, self.clr_btn, self.btn_apply_default_tpl):
            btn.setEnabled(not locked)
        if hasattr(self, "doc_active_switch"):
            self.doc_active_switch.setEnabled(not locked)
        if hasattr(self, "edit_lock_switch"):
            self.edit_lock_switch.setEnabled(not state.finalized)
        cursor = QtCore.Qt.CursorShape.ArrowCursor if locked else QtCore.Qt.CursorShape.PointingHandCursor
        for cell in self._cells.values():
            cell.setCursor(cursor)

    def _guard_not_finalized(self, state: AppState) -> bool:
        show_pop = getattr(self.window(), "show_error_popup", True)
        if state.finalized:
            if show_pop:
                QtWidgets.QMessageBox.information(
                    self,
                    "月份已定案鎖死",
                    f"{state.year} 年 {state.month} 月班表已定案鎖死，僅供查閱，無法再修改門診。",
                )
            return False
        if self._is_maint_locked():
            if show_pop:
                QtWidgets.QMessageBox.information(
                    self,
                    "門診維護已鎖定",
                    "為防止誤觸修改，門診維護預設為鎖定狀態。\n請先將上方「門診鎖定 🔒」開關切換為關閉（編輯中 🔓）後再修改。",
                )
            return False
        return True

    def _on_doc_active_toggled(self, checked: bool) -> None:
        state = self.get_state()
        if state.finalized or self._is_maint_locked():
            self._refresh_doctor_buttons()
            return
        rule = state.doctor_rules.get(self._selected_doctor)
        if rule is None:
            return
        rule.active = bool(checked)
        self._refresh_doctor_buttons()
        self._refresh_counts()
        self._render_all_cells()
        self._sync_lock_ui()
        self.on_clinics_changed()

    def _open_add_doctor_dialog(self) -> None:
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        dlg = DoctorEditorDialog(self, state, doctor_code=None)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted and dlg.saved_code:
            self._selected_doctor = dlg.saved_code
            self._refresh_doctor_buttons()
            self._refresh_counts()
            self._render_all_cells()
            self.on_clinics_changed()

    def _open_edit_doctor_dialog(self) -> None:
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        if self._selected_doctor not in state.doctor_rules:
            return
        dlg = DoctorEditorDialog(self, state, doctor_code=self._selected_doctor)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self._refresh_doctor_buttons()
            self._refresh_counts()
            self._render_all_cells()
            self.on_clinics_changed()

    def _refresh_counts(self) -> None:
        state = self.get_state()
        active_codes = state.active_doctor_codes()
        counts = {code: 0 for code in active_codes}
        cycle_dates = set(self._cells.keys())
        total = 0
        for c in state.active_clinics():
            if c.date not in cycle_dates:
                continue
            total += 1
            counts[c.doctor_code] = counts.get(c.doctor_code, 0) + 1

        clear_layout(self.counts_lay)
        self.counts_lay.addWidget(QtWidgets.QLabel(f"<b>本週期（4 週）共 {total} 診：</b>"))
        for code in active_codes:
            rule = state.doctor_rules.get(code)
            st = get_doctor_style(code, rule.color if rule else None)
            p = QtWidgets.QLabel(f" {format_doctor_display(code)} {counts.get(code, 0)} ")
            p.setStyleSheet(
                f"background:{st['bg']}; color:{st['fg']}; border:1px solid {st['border']}; "
                "font-weight:700; padding:2px 6px; border-radius:3px;"
            )
            self.counts_lay.addWidget(p)
        self.counts_lay.addStretch()

    def _render_single_cell(self, date_str: str, state: AppState) -> None:
        cell = self._cells.get(date_str)
        if cell is None:
            return
        d_lbl, main_lbl, other_lbl = self._cell_labels[date_str]
        doc = self._selected_doctor
        doc_rule = state.doctor_rules.get(doc)
        st = get_doctor_style(doc, doc_rule.color if doc_rule else None)
        doc_active = doc_rule.active if doc_rule else True

        sel_periods: set[str] = set()
        sel_special_times: list[str] = []
        sel_pm_ik = False
        others: dict[str, set[str]] = {}
        k_pm_ik_other = False
        doc_rank = {code: idx for idx, code in enumerate(DOCTOR_ORDER)}
        for c in state.clinics:
            if c.cancelled or c.date != date_str:
                continue
            if c.doctor_code == doc:
                sel_periods.add(c.period)
                if c.period == "PM" and bool(getattr(c, "ik_shared", False)):
                    sel_pm_ik = True
                def_s = DEFAULT_PERIOD_TIMES.get(c.period, ("", ""))[0]
                if c.start_time and c.start_time != def_s:
                    sel_special_times.append(c.start_time)
            elif c.doctor_code not in state.doctor_rules or state.doctor_rules[c.doctor_code].active:
                others.setdefault(c.doctor_code, set()).add(c.period)
                if c.doctor_code == "K" and c.period == "PM" and bool(getattr(c, "ik_shared", False)):
                    k_pm_ik_other = True

        selected_wd = self.weekday_group.checkedId()
        d_obj = dt.date.fromisoformat(date_str)
        is_target_wd = (not self.batch_btn.isHidden()) and (d_obj.weekday() == selected_wd)
        is_sat = d_obj.weekday() == 5
        sat_note = "｜🔒 週六晚診固定休診（僅開放早／午診）" if is_sat else ""
        hol_name = state.holiday_dates.get(date_str, "")
        short_h = (short_holiday_label(hol_name) or hol_name) if hol_name else ""
        m_num, d_num = int(date_str[5:7]), int(date_str[8:10])
        if hol_name:
            d_lbl.setText(f"{m_num}/{d_num} 🎌{short_h}")
            d_lbl.setStyleSheet("font-size:8.5pt; font-weight:700; color:#DC2626; border:none; background:transparent;")
            cell.setToolTip(f"🎌 國定假日：{hol_name}（當週每 1 天國定假日折抵 2 診，同週可累計折抵）{sat_note}")
        else:
            d_lbl.setText(f"{m_num}/{d_num}" + (" 🟨" if is_target_wd else ""))
            d_lbl.setStyleSheet(
                f"font-size:8.5pt; font-weight:700; color:{'#92400E' if is_target_wd else COLORS['text']}; border:none; background:transparent;"
            )
            base_tip = "🟨 目前本週期（4 週）套用目標星期" if is_target_wd else ""
            cell.setToolTip((base_tip + sat_note).lstrip("｜"))

        if sel_periods:
            if sel_pm_ik and doc_active and not hol_name:
                bg_col = (
                    "qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                    "stop:0 #F3E8FF, stop:0.49 #F3E8FF, stop:0.51 #DCFCE7, stop:1 #DCFCE7)"
                )
            else:
                bg_col = "#FFF1F2" if hol_name else (st["bg"] if doc_active else "#F1F5F9")
            bdr_css = "3px solid #F59E0B" if is_target_wd else ("1px solid #FCA5A5" if hol_name else "none")
            cell.setStyleSheet(f"QFrame {{ background:{bg_col}; border:{bdr_css}; }}")
            p_txt = self._periods_label(sel_periods)
            sp_txt = f" {sel_special_times[0]}" if sel_special_times else ""
            if sel_pm_ik and doc_active:
                lbl_txt = f"Dr.I/K {'午共用' if sel_periods == {'PM'} else p_txt}{sp_txt}"
                main_lbl.setText(lbl_txt)
                main_lbl.setStyleSheet(
                    "background: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                    "stop:0 #7E22CE, stop:0.49 #7E22CE, stop:0.51 #15803D, stop:1 #15803D); "
                    "color:#FFFFFF; font-size:8pt; font-weight:700; padding:2px 4px; border-radius:4px; border:none;"
                )
            else:
                main_lbl.setText(f"{format_doctor_display(doc)} {p_txt}{sp_txt}" + ("" if doc_active else " (停)"))
                if doc_active:
                    main_lbl.setStyleSheet(
                        f"background:{st['solid_bg']}; color:{st['solid_fg']}; font-size:8pt; "
                        "font-weight:700; padding:2px 4px; border-radius:3px; border:none;"
                    )
                else:
                    main_lbl.setStyleSheet(
                        "background:#CBD5E1; color:#475569; font-size:8pt; "
                        "font-weight:700; padding:2px 4px; border-radius:3px; border:none;"
                    )
        else:
            d_status = date_data_status(state, date_str)
            is_all_empty = not others
            is_pending = (date_str in state.pending_dates) and is_all_empty
            empty_bg = "#FEE2E2" if hol_name else ("#FEFCE8" if is_target_wd else ("#FFFBEB" if is_pending else "#FFFFFF"))
            empty_bdr = "3px solid #F59E0B" if is_target_wd else ("1px solid #FCA5A5" if hol_name else "none")
            cell.setStyleSheet(f"QFrame {{ background:{empty_bg}; border:{empty_bdr}; }}")
            if hol_name:
                empty_txt = f"🎌無診({short_h})"
            elif is_pending:
                empty_txt = "待確認"
            elif is_all_empty:
                empty_txt = "無診"
            else:
                empty_txt = "/"
            main_lbl.setText(empty_txt)
            main_lbl.setStyleSheet(
                f"background:{'#FECACA' if hol_name else ('#FEF3C7' if is_pending else '#F1F5F9')}; "
                f"color:{'#991B1B' if hol_name else ('#92400E' if is_pending else ('#64748B' if is_all_empty else '#94A3B8'))}; "
                "font-size:8pt; padding:2px 4px; border-radius:3px; border:none;"
            )

        if others:
            other_parts = [
                f"{format_doctor_display(oc)}:{self._periods_label(ps)}"
                + ("(I+K)" if (oc == "K" and k_pm_ik_other) else "")
                for oc, ps in sorted(others.items(), key=lambda kv: (doc_rank.get(kv[0], 99), kv[0]))
            ]
            other_lbl.setText(" ".join(other_parts))
            other_lbl.setVisible(True)
        else:
            other_lbl.setText("")
            other_lbl.setVisible(False)

    @staticmethod
    def _periods_label(ps: set[str]) -> str:
        if ps == {"AM", "PM", "EVE"}:
            return "全天"
        m = {"AM": "早", "PM": "午", "EVE": "晚"}
        return "".join(m[p] for p in ("AM", "PM", "EVE") if p in ps)

    def _render_all_cells(self) -> None:
        state = self.get_state()
        for date_str in self._cells:
            self._render_single_cell(date_str, state)

    def _stamp_periods(self) -> set[str]:
        for k, _, ps in SHIFT_STAMPS:
            if k == self._selected_stamp:
                return set(ps)
        return set()

    def _stamp_pm_ik_shared(self) -> bool:
        return self._selected_stamp in ("PM_IK", "PM_EVE_IK")

    def _stamp_date(self, date_str: str) -> None:
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        target_periods = self._stamp_periods()
        target_pm_ik = self._stamp_pm_ik_shared()
        current_periods = {
            c.period
            for c in state.clinics
            if not c.cancelled and c.doctor_code == self._selected_doctor and c.date == date_str
        }
        current_pm_ik = any(
            (not c.cancelled)
            and c.doctor_code == self._selected_doctor
            and c.date == date_str
            and c.period == "PM"
            and bool(getattr(c, "ik_shared", False))
            for c in state.clinics
        )
        next_periods = (
            set()
            if (target_periods and current_periods == target_periods and current_pm_ik == target_pm_ik)
            else target_periods
        )
        try:
            set_doctor_day_shifts(
                state,
                self._selected_doctor,
                date_str,
                next_periods,
                pm_ik_shared=(target_pm_ik if next_periods else False),
            )
        except ValueError as exc:
            if getattr(self.window(), "show_error_popup", True):
                QtWidgets.QMessageBox.warning(self, "無法設定診次", str(exc))
            return
        self._render_single_cell(date_str, state)
        self._refresh_counts()
        self.on_clinics_changed()

    def _batch_apply_weekdays(self) -> None:
        selected_wd = self.weekday_group.checkedId()
        if selected_wd < 0:
            QtWidgets.QMessageBox.information(self, "未選擇星期", "請先選擇要套用的星期（一～六）。")
            return
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        ps = self._stamp_periods()
        pm_ik = self._stamp_pm_ik_shared()
        target_dates = [
            d_str for d_str in sorted(self._cells.keys())
            if dt.date.fromisoformat(d_str).weekday() == selected_wd
        ]
        orig_clinics = copy.deepcopy(state.clinics)
        orig_pending = list(state.pending_dates)
        orig_closed = list(state.confirmed_closed_dates)
        try:
            for d_str in target_dates:
                set_doctor_day_shifts(state, self._selected_doctor, d_str, ps, pm_ik_shared=pm_ik)
        except ValueError as exc:
            state.clinics = orig_clinics
            state.pending_dates = orig_pending
            state.confirmed_closed_dates = orig_closed
            if getattr(self.window(), "show_error_popup", True):
                QtWidgets.QMessageBox.warning(self, "無法批次套用", str(exc))
            return
        self._render_all_cells()
        self._refresh_counts()
        self.on_clinics_changed()

    def _clear_doctor_month(self) -> None:
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        doc = self._selected_doctor
        cs, ce = cycle_date_range(max(1, int(self._active_cycle or 1)))
        ans = QtWidgets.QMessageBox.question(
            self,
            "確認清空",
            f"確定要清空 {format_doctor_display(doc)} 在第 {self._active_cycle} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day}) 的所有門診嗎？",
        )
        if ans != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        cycle_dates = set(self._cells.keys())
        had_active = {
            c.date for c in state.clinics
            if (not c.cancelled) and c.date in cycle_dates
        }
        state.clinics = [
            c for c in state.clinics
            if not (c.doctor_code == doc and c.date in cycle_dates)
        ]
        still_active = {
            c.date for c in state.clinics
            if (not c.cancelled) and c.date in cycle_dates
        }
        for d_str in sorted(had_active - still_active):
            confirm_date_closed(state, d_str, True)
        self._render_all_cells()
        self._refresh_counts()
        self.on_clinics_changed()

    def _save_as_default_template(self) -> None:
        if self.on_save_default_template is None:
            return
        c_idx = max(1, int(self._active_cycle or 1))
        cs, ce = cycle_date_range(c_idx)
        _path, count = self.on_save_default_template(c_idx)
        if getattr(self.window(), "show_error_popup", True):
            QtWidgets.QMessageBox.information(
                self,
                "已更新預設醫師班表",
                f"已將第 {c_idx} 週期（{cs.month}/{cs.day}–{ce.month}/{ce.day}，共 {count} 診）設為預設醫師班表。\n"
                "往後建立新月份或切換至尚未排診的新週期時將自動帶入。",
            )

    def _apply_default_template(self) -> None:
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        if self.on_apply_default_template is None:
            return
        c_idx = max(1, int(self._active_cycle or 1))
        cs, ce = cycle_date_range(c_idx)
        cycle_dates = set(self._cells.keys())
        has_existing = any((not c.cancelled) and c.date in cycle_dates for c in state.clinics)
        show_pop = getattr(self.window(), "show_error_popup", True)
        if has_existing and show_pop:
            ans = QtWidgets.QMessageBox.question(
                self,
                "確認帶入預設醫師班表",
                f"第 {c_idx} 週期（{cs.month}/{cs.day}–{ce.month}/{ce.day}）已有門診資料，確定要以「預設醫師班表範本」覆寫此週期嗎？",
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        added = self.on_apply_default_template(c_idx)
        if added <= 0:
            if show_pop:
                QtWidgets.QMessageBox.information(
                    self,
                    "尚無預設範本",
                    "目前尚未儲存預設醫師班表範本，請先於已完成編輯的週期點擊「📌 將本週期設為預設醫師班表」。",
                )
            return
        self._refresh_doctor_buttons()
        self._refresh_counts()
        self._render_all_cells()
        self._sync_lock_ui()

    def _open_day_dialog(self, date_str: str) -> None:
        state = self.get_state()
        if not self._guard_not_finalized(state):
            return
        DayClinicsDialog(self, date_str, state, self.get_result(), self.on_open_day_changed).exec()
