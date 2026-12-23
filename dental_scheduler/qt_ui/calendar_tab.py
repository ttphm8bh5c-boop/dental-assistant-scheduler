"""Tab 1 (Qt 6): Unified 7-Column Sun-Sat Dual Calendar (Doctor Clinics + Assistant Leave)."""

from __future__ import annotations

import calendar
import datetime as dt
from pathlib import Path
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    PERIODS,
    PERIOD_LABELS,
    assistant_cycle_off_progress,
    clear_demo_leave_data,
    compute_assistant_week_quota,
    cycle_date_range,
    cycle_index_for_date,
    date_data_status,
    default_cycle_index_for_state,
    find_missing_weekly_offs,
    format_clinic_staff_requirement,
    format_cycle_date_range,
    format_doctor_display,
    format_week_label,
    is_assistant_cycle_locked,
    is_assistant_week_no_off,
    is_clinic_slot_allowed,
    is_week_locked,
    load_demo_leave_data,
    set_assistant_annual_leave,
    set_assistant_cycle_locked,
    set_assistant_scheduled_off,
    set_assistant_week_no_off,
    set_week_locked,
    short_holiday_label,
    sync_national_holidays,
    validate_schedule_inputs,
    week_end_saturday,
    week_key_for_date,
    week_start_sunday,
    week_workdates_mon_sat,
    weeks_in_cycle,
)
from dental_scheduler.solver import ScheduleResult
from .dialogs import ClinicEditorDialog, DayClinicsDialog
from .theme import (
    COLORS,
    LEAVE_CATEGORY_STYLES,
    ToggleSwitch,
    clear_layout,
    format_short_date,
    get_doctor_style,
    popups_enabled,
    show_finalized_locked_info,
)


WEEKDAY_HEADERS = ["日", "一", "二", "三", "四", "五", "六"]
PERIOD_ROW_LABELS = {"AM": "早班", "PM": "午班", "EVE": "晚班"}
MIN_CYCLE_OFF_DAYS_TO_LOCK = 2


def _assistant_cycle_lock_progress(
    state: AppState, asst: object, cycle_idx: int
) -> tuple[int, int, list[str], int, int]:
    """Return (done_wks, total_wks, miss_wks, cycle_off_days, lock_progress) for `cycle_idx`."""
    c_idx = max(1, int(cycle_idx or 1))
    cs, ce = cycle_date_range(c_idx)
    cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
    sched_dates = getattr(asst, "scheduled_off_dates", ()) or ()
    cycle_off_days = sum(1 for d in set(sched_dates) if cs_iso <= d <= ce_iso)
    done_wks, total_wks, miss_wks = assistant_cycle_off_progress(state, asst, c_idx)  # type: ignore[arg-type]
    lock_progress = max(done_wks, cycle_off_days)
    return done_wks, total_wks, miss_wks, cycle_off_days, lock_progress


def _month_grid_sun_sat(year: int, month: int) -> list[list[str]]:
    """Return 7-column Sun..Sat rows of ISO date strings covering (year, month) including cross-month dates."""
    first_day = dt.date(year, month, 1)
    last_day = dt.date(year, month, calendar.monthrange(year, month)[1])
    cur = week_start_sunday(first_day)
    end = week_end_saturday(last_day)
    rows: list[list[str]] = []
    while cur <= end:
        rows.append([(cur + dt.timedelta(days=i)).isoformat() for i in range(7)])
        cur += dt.timedelta(days=7)
    return rows


def _cycle_grid_sun_sat(cycle_idx: int) -> list[list[str]]:
    """Return exact 4-week (4x7 = 28 days) Sun..Sat ISO date grid for 4-week cycle `cycle_idx`."""
    c_start, _c_end = cycle_date_range(max(1, int(cycle_idx)))
    return [[(c_start + dt.timedelta(days=w * 7 + d)).isoformat() for d in range(7)] for w in range(4)]


class _FlowLayout(QtWidgets.QLayout):
    """Responsive wrapping flow layout so doctor chips and toolbar pills wrap cleanly on narrow windows."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget] = None,
        margin: int = 0,
        h_spacing: int = 3,
        v_spacing: int = 2,
    ):
        super().__init__(parent)
        self._items: list[QtWidgets.QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QtWidgets.QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Optional[QtWidgets.QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Optional[QtWidgets.QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> QtCore.Qt.Orientation:
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QtCore.QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QtCore.QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QtCore.QSize:
        return self.minimumSize()

    def minimumSize(self) -> QtCore.QSize:
        size = QtCore.QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QtCore.QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QtCore.QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_height = 0
        for item in self._items:
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h_space
            if next_x - self._h_space > eff.right() and line_height > 0:
                x = eff.x()
                y += line_height + self._v_space
                next_x = x + sz.width() + self._h_space
                line_height = 0
            if not test_only:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), sz))
            x = next_x
            line_height = max(line_height, sz.height())
        return y + line_height - rect.y() + m.bottom()


class _ClickableFrame(QtWidgets.QFrame):
    clicked = QtCore.Signal(object)  # QtCore.Qt.KeyboardModifier
    double_clicked = QtCore.Signal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit(event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _DoctorChipButton(QtWidgets.QPushButton):
    """Compact clickable paper-sheet doctor chip inside a date cell."""

    def __init__(self, text: str, style: dict[str, str], tooltip: str = ""):
        super().__init__(text)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            f"QPushButton {{ background:{style['bg']}; color:{style['fg']}; "
            f"border:1px solid {style['border']}; border-radius:3px; "
            "font-size:7.5pt; font-weight:700; padding:0px 4px; margin:0px; }}"
            f"QPushButton:hover {{ background:{style['solid_bg']}; color:{style['solid_fg']}; "
            f"border-color:{style['solid_bg']}; }}"
        )


class CalendarTab(QtWidgets.QWidget):
    """Unified 7-Column Sun-Sat Dual Calendar supporting Doctor Clinics & Assistant Leaves."""

    selected_date_changed = QtCore.Signal(str)
    jump_to_week_schedule_requested = QtCore.Signal(str)
    jump_to_print_preview_requested = QtCore.Signal(str)
    calendar_mode_changed = QtCore.Signal(str)
    cycle_changed = QtCore.Signal(int)

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_state_changed: Callable[[bool], None],
        on_solve_requested: Callable[[], None],
        on_leave_changed: Optional[Callable[[], None]] = None,
        on_save_default_leave_template: Optional[Callable[[int], tuple[Path, int]]] = None,
        on_apply_default_leave_template: Optional[Callable[[int], int]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed
        self.on_solve_requested = on_solve_requested
        self.on_leave_changed = on_leave_changed
        self.on_save_default_leave_template = on_save_default_leave_template
        self.on_apply_default_leave_template = on_apply_default_leave_template

        self._calendar_mode: str = "assistant"
        self._loaded_ym: tuple[int, int] = (0, 0)
        self._doc_grid_cycle: Optional[int] = None
        self._leave_grid_cycle: Optional[int] = None
        self._selected_date: str = ""
        self._selected_dates: list[str] = []
        self._active_cycle: int = 1
        self._selected_assistant_name: str = ""
        self._leave_click_mode: str = "scheduled_off"
        self._leave_override_reminder: str = ""
        self._last_leave_action_message: str = ""
        self._roster_filter: str = "all"
        self._team_overview_user_resized: bool = False
        self._sizing_team_overview: bool = False

        self.doctor_filter_checks: dict[str, QtWidgets.QCheckBox] = {}
        self._assistant_status_chips: dict[str, QtWidgets.QPushButton] = {}
        self._doctor_cells: dict[str, _ClickableFrame] = {}
        self._doc_cell_widgets: dict[str, dict[str, object]] = {}

        self._leave_cells: dict[str, _ClickableFrame] = {}
        self._leave_cell_widgets: dict[str, dict[str, QtWidgets.QLabel]] = {}

        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def get_calendar_mode(self) -> str:
        return self._calendar_mode

    def get_selected_date(self) -> str:
        return self._selected_date

    def get_selected_dates(self) -> list[str]:
        return list(self._selected_dates)

    def get_active_cycle(self) -> int:
        return self._active_cycle

    def get_leave_click_mode(self) -> str:
        return self._leave_click_mode

    def set_leave_click_mode(self, mode: str) -> None:
        norm = "annual_leave" if str(mode).strip().lower() in ("annual", "annual_leave") else "scheduled_off"
        self._leave_click_mode = norm
        if hasattr(self, "leave_mode_banner"):
            self._update_leave_mode_ui()
        if self._leave_cells:
            self._render_leave_calendar()

    def set_calendar_mode(self, mode: str) -> None:
        norm = "assistant" if str(mode).strip().lower() in ("assistant", "leave") else "doctor"
        self._calendar_mode = norm
        is_doc = norm == "doctor"
        self.btn_mode_doctor.blockSignals(True)
        self.btn_mode_assistant.blockSignals(True)
        self.btn_mode_doctor.setChecked(is_doc)
        self.btn_mode_assistant.setChecked(not is_doc)
        self.btn_mode_doctor.blockSignals(False)
        self.btn_mode_assistant.blockSignals(False)
        self._update_mode_button_styles()
        self.mode_stack.setCurrentIndex(0 if is_doc else 1)
        if is_doc:
            self._render_doctor_calendar()
        else:
            self._leave_click_mode = "scheduled_off"
            self._leave_override_reminder = ""
            self._update_leave_mode_ui()
            self._render_leave_calendar()
            self._render_weekly_summary_panel()
        self.calendar_mode_changed.emit(norm)

    def set_selected_date(self, date_str: str) -> None:
        """Select a date (including cross-month dates), preserving active 4-week cycle and emitting signal."""
        if not date_str:
            return
        try:
            d_obj = dt.date.fromisoformat(str(date_str).strip())
        except ValueError:
            return
        iso = d_obj.isoformat()
        changed = iso != self._selected_date
        self._selected_date = iso
        if not self.chk_batch_select.isChecked() or cycle_index_for_date(d_obj) != self._active_cycle:
            self._selected_dates = [iso]
        elif iso not in self._selected_dates:
            self._selected_dates = sorted(set(self._selected_dates) | {iso})
        prev_cyc = self._active_cycle
        self._active_cycle = cycle_index_for_date(d_obj)
        cyc_changed = self._active_cycle != prev_cyc
        need_doc_rebuild = self._doc_grid_cycle != self._active_cycle
        need_leave_rebuild = self._leave_grid_cycle != self._active_cycle
        if need_doc_rebuild:
            self._rebuild_doctor_cycle_grid(self._active_cycle)
        if need_leave_rebuild:
            self._rebuild_leave_cycle_grid(self._active_cycle)
        if need_doc_rebuild or need_leave_rebuild:
            self._sync_leave_cycle_selector()
        self._update_header_badges()
        self._refresh_selected_highlights()
        if self._calendar_mode == "doctor":
            if need_doc_rebuild:
                self._render_doctor_calendar()
            else:
                self._render_doc_side_panel()
        else:
            if need_leave_rebuild:
                self._refresh_assistant_combo()
            self._sync_week_lock_controls()
            self._render_weekly_summary_panel()
        if cyc_changed:
            self.cycle_changed.emit(self._active_cycle)
        if changed:
            self.selected_date_changed.emit(iso)

    def select_cycle(self, cycle_idx: int) -> None:
        """Switch BOTH Doctor Calendar and Assistant Leave Calendar to ONLY the 4 weeks of `cycle_idx`."""
        c_idx = max(1, int(cycle_idx))
        c_start, _c_end = cycle_date_range(c_idx)
        mon_iso = (c_start + dt.timedelta(days=1)).isoformat()
        cyc_changed = c_idx != self._active_cycle
        self._active_cycle = c_idx
        self._selected_date = mon_iso
        self._selected_dates = [mon_iso]
        doc_rebuilt = self._doc_grid_cycle != c_idx
        if doc_rebuilt:
            self._rebuild_doctor_cycle_grid(c_idx)
        if self._leave_grid_cycle != c_idx:
            self._rebuild_leave_cycle_grid(c_idx)
        self._sync_leave_cycle_selector()
        self._update_header_badges()
        if self._calendar_mode == "doctor" or doc_rebuilt:
            self._render_doctor_calendar()
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        if cyc_changed:
            self.cycle_changed.emit(c_idx)
        self.selected_date_changed.emit(mon_iso)

    def select_assistant(self, name: str) -> None:
        state = self.get_state()
        if name in state.assistants:
            self._selected_assistant_name = name
            self._leave_click_mode = "scheduled_off"
            self._leave_override_reminder = ""
            self._update_leave_mode_ui()
            self._refresh_assistant_combo()
            self._sync_week_lock_controls()
            self._render_leave_calendar()
            self._render_weekly_summary_panel()

    def focus_assistant_leave_date(self, assistant_name: str, date_str: str) -> None:
        """Switch to assistant leave mode, clear restrictive filters, and focus `assistant_name` + `date_str`."""
        if self._calendar_mode != "assistant":
            self.set_calendar_mode("assistant")
        if hasattr(self, "chk_batch_select") and self.chk_batch_select.isChecked():
            self.chk_batch_select.setChecked(False)
        self._roster_filter = "all"
        if date_str:
            try:
                iso = dt.date.fromisoformat(str(date_str).strip()).isoformat()
            except ValueError:
                iso = ""
            if iso:
                self.set_selected_date(iso)
        state = self.get_state()
        if assistant_name in state.assistants:
            self.select_assistant(assistant_name)
        if hasattr(self, "team_leave_overview_table") and assistant_name:
            tbl = self.team_leave_overview_table
            for r in range(tbl.rowCount()):
                it0 = tbl.item(r, 0)
                if it0 is not None and it0.data(QtCore.Qt.ItemDataRole.UserRole) == assistant_name:
                    tbl.blockSignals(True)
                    tbl.selectRow(r)
                    tbl.scrollToItem(it0, QtWidgets.QAbstractItemView.ScrollHint.PositionAtCenter)
                    tbl.blockSignals(False)
                    break

    def set_doctor_filter(self, code: str, enabled: bool) -> None:
        if code in self.doctor_filter_checks:
            self.doctor_filter_checks[code].setChecked(enabled)

    def toggle_leave_date(self, date_str: str) -> bool:
        """Select `date_str` and toggle purple 排休 on it (backward-compatible helper)."""
        self.set_selected_date(date_str)
        self._selected_dates = [self._selected_date]
        return self._apply_scheduled_off()

    # ------------------------------------------------------------------
    # UI Construction (Compact & Responsive for <= 1440px @ 120% Zoom)
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(6)

        # ---- Top Unified Mode Switcher Bar ----
        mode_card = QtWidgets.QFrame()
        mode_card.setObjectName("Card")
        mode_card.setVisible(False)
        m_lay = QtWidgets.QHBoxLayout(mode_card)
        m_lay.setContentsMargins(8, 5, 8, 5)
        m_lay.setSpacing(6)

        self.btn_mode_doctor = QtWidgets.QPushButton("🩺 醫師診次月曆")
        self.btn_mode_doctor.setCheckable(True)
        self.btn_mode_doctor.setChecked(False)
        self.btn_mode_doctor.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_doctor.clicked.connect(lambda: self.set_calendar_mode("doctor"))
        self.btn_mode_doctor.setVisible(False)
        m_lay.addWidget(self.btn_mode_doctor)

        self.btn_mode_assistant = QtWidgets.QPushButton("🗓️ 助理排假月曆")
        self.btn_mode_assistant.setCheckable(True)
        self.btn_mode_assistant.setChecked(True)
        self.btn_mode_assistant.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_assistant.clicked.connect(lambda: self.set_calendar_mode("assistant"))
        self.btn_mode_assistant.setVisible(False)
        m_lay.addWidget(self.btn_mode_assistant)

        cal_title_lbl = QtWidgets.QLabel("🗓️ 助理排假與四週鎖定月曆")
        cal_title_lbl.setStyleSheet(f"font-size:10pt; font-weight:700; color:{COLORS['text']};")
        m_lay.addWidget(cal_title_lbl)

        self.trial_demo_badge = QtWidgets.QLabel("試排資料")
        self.trial_demo_badge.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; border:1px solid {COLORS['warning_border']}; "
            "font-weight:700; padding:2px 7px; border-radius:4px;"
        )
        self.trial_demo_badge.setVisible(False)
        m_lay.addWidget(self.trial_demo_badge)

        m_lay.addStretch(1)

        self.optimize_btn = QtWidgets.QPushButton("⚡ 啟動排班")
        self.optimize_btn.setObjectName("SuccessBtn")
        self.optimize_btn.clicked.connect(self.on_solve_requested)
        m_lay.addWidget(self.optimize_btn)

        outer.addWidget(mode_card)

        # ---- Stacked Dual Calendar Pages ----
        self.mode_stack = QtWidgets.QStackedWidget()
        self.mode_stack.addWidget(self._build_doctor_page())
        self.mode_stack.addWidget(self._build_assistant_page())
        self.mode_stack.setCurrentIndex(1)
        outer.addWidget(self.mode_stack, 1)

        self._update_mode_button_styles()

    def _update_mode_button_styles(self) -> None:
        active_css = (
            f"QPushButton {{ background:{COLORS['primary']}; color:#FFFFFF; "
            f"border:1px solid {COLORS['primary']}; font-weight:700; padding:5px 12px; border-radius:4px; }}"
        )
        inactive_css = (
            f"QPushButton {{ background:{COLORS['surface_alt']}; color:{COLORS['text']}; "
            f"border:1px solid {COLORS['border']}; font-weight:700; padding:5px 12px; border-radius:4px; }}"
            f"QPushButton:hover {{ background:{COLORS['primary_soft']}; border-color:{COLORS['primary']}; }}"
        )
        self.btn_mode_doctor.setStyleSheet(active_css if self._calendar_mode == "doctor" else inactive_css)
        self.btn_mode_assistant.setStyleSheet(active_css if self._calendar_mode == "assistant" else inactive_css)

    # ------------------------------------------------------------------
    # Page 0: Doctor Clinics 7-Col Calendar
    # ------------------------------------------------------------------
    def _build_doctor_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        p_lay = QtWidgets.QVBoxLayout(page)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(6)

        # Compact filter + actions bar (wrapped flow layout)
        bar = QtWidgets.QFrame()
        bar.setObjectName("Card")
        bar_lay = QtWidgets.QVBoxLayout(bar)
        bar_lay.setContentsMargins(8, 5, 8, 5)
        bar_lay.setSpacing(4)

        row1 = QtWidgets.QHBoxLayout()
        row1.setSpacing(6)

        self.btn_doc_prev_cycle = QtWidgets.QPushButton("◀")
        self.btn_doc_prev_cycle.setFixedWidth(26)
        self.btn_doc_prev_cycle.setToolTip("切換上一四週週期")
        self.btn_doc_prev_cycle.clicked.connect(lambda: self.select_cycle(max(1, self._active_cycle - 1)))
        self.btn_doc_prev_cycle.setVisible(False)
        row1.addWidget(self.btn_doc_prev_cycle)

        self.doc_cycle_cb = QtWidgets.QComboBox()
        self.doc_cycle_cb.setMinimumWidth(148)
        self.doc_cycle_cb.setToolTip("僅顯示所選四週週期（共 4 週 28 天，含 24 個排診日）")
        self.doc_cycle_cb.currentIndexChanged.connect(self._on_doc_cycle_combo_changed)
        row1.addWidget(self.doc_cycle_cb)

        self.btn_doc_next_cycle = QtWidgets.QPushButton("▶")
        self.btn_doc_next_cycle.setFixedWidth(26)
        self.btn_doc_next_cycle.setToolTip("切換下一四週週期")
        self.btn_doc_next_cycle.clicked.connect(lambda: self.select_cycle(self._active_cycle + 1))
        self.btn_doc_next_cycle.setVisible(False)
        row1.addWidget(self.btn_doc_next_cycle)

        lbl = QtWidgets.QLabel("醫師篩選：")
        lbl.setStyleSheet("font-weight:700;")
        row1.addWidget(lbl)

        self.doc_filter_w = QtWidgets.QWidget()
        self.doc_filter_lay = _FlowLayout(self.doc_filter_w, margin=0, h_spacing=4, v_spacing=3)
        row1.addWidget(self.doc_filter_w, 1)

        btn_all = QtWidgets.QPushButton("全選")
        btn_all.clicked.connect(lambda: self._set_all_doctors(True))
        btn_none = QtWidgets.QPushButton("取消全選")
        btn_none.clicked.connect(lambda: self._set_all_doctors(False))
        btn_add = QtWidgets.QPushButton("➕ 新增門診")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self._open_add_clinic_dialog)
        row1.addWidget(btn_all)
        row1.addWidget(btn_none)
        row1.addWidget(btn_add)
        bar_lay.addLayout(row1)

        counts_row = QtWidgets.QHBoxLayout()
        counts_row.setContentsMargins(0, 0, 0, 0)
        counts_row.setSpacing(6)

        self.doc_counts_w = QtWidgets.QWidget()
        self.doc_counts_lay = _FlowLayout(self.doc_counts_w, margin=0, h_spacing=5, v_spacing=3)
        counts_row.addWidget(self.doc_counts_w, 1)

        self.team_leave_summary_btn = QtWidgets.QPushButton("👥 助理登記已鎖 0/0 人｜排休 0 天｜特休 0 天")
        self.team_leave_summary_btn.setMinimumWidth(0)
        self.team_leave_summary_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.team_leave_summary_btn.setToolTip("點擊切換至助理排假月曆，檢視全員排休／特休登記與鎖定狀態")
        self.team_leave_summary_btn.setStyleSheet(
            "QPushButton { background:#F1F5F9; color:#334155; border:1px solid #CBD5E1; "
            "font-size:8.2pt; font-weight:700; padding:2px 8px; border-radius:10px; }"
            "QPushButton:hover { background:#E0F2FE; border-color:#0284C7; color:#0369A1; }"
        )
        self.team_leave_summary_btn.clicked.connect(lambda: self.set_calendar_mode("assistant"))
        counts_row.addWidget(
            self.team_leave_summary_btn,
            0,
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
        )
        bar_lay.addLayout(counts_row)
        p_lay.addWidget(bar)

        # Horizontal Splitter: Left 7-Col Grid + Right Day Detail Panel
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        self.doc_cal_scroll = QtWidgets.QScrollArea()
        self.doc_cal_scroll.setWidgetResizable(True)
        self.doc_cal_scroll.setMinimumWidth(0)
        self.doc_cal_scroll.setStyleSheet(
            f"QScrollArea {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']}; border-radius:4px; }}"
        )
        self.doc_grid_frame = QtWidgets.QFrame()
        self.doc_grid_frame.setStyleSheet(f"QFrame {{ background-color: {COLORS['grid_line']}; border: none; }}")
        self.doc_grid = QtWidgets.QGridLayout(self.doc_grid_frame)
        self.doc_grid.setContentsMargins(1, 1, 1, 1)
        self.doc_grid.setSpacing(1)
        self.doc_cal_scroll.setWidget(self.doc_grid_frame)
        splitter.addWidget(self.doc_cal_scroll)

        # Right side detail panel
        right_card = QtWidgets.QFrame()
        right_card.setObjectName("Card")
        right_card.setMinimumWidth(230)
        rt_lay = QtWidgets.QVBoxLayout(right_card)
        rt_lay.setContentsMargins(8, 8, 8, 8)
        rt_lay.setSpacing(6)

        dhdr = QtWidgets.QHBoxLayout()
        self.day_detail_title = QtWidgets.QLabel("📅 當日門診明細")
        self.day_detail_title.setObjectName("SectionTitle")
        self.day_detail_title.setMinimumWidth(0)
        dhdr.addWidget(self.day_detail_title, 1)

        self.btn_edit_day = QtWidgets.QPushButton("✏️ 編輯當日")
        self.btn_edit_day.setObjectName("PrimaryBtn")
        self.btn_edit_day.clicked.connect(lambda: self._open_day_dialog(self._selected_date))
        dhdr.addWidget(self.btn_edit_day)
        rt_lay.addLayout(dhdr)

        self.day_status_hint = QtWidgets.QLabel("")
        self.day_status_hint.setWordWrap(True)
        self.day_status_hint.setMinimumWidth(0)
        rt_lay.addWidget(self.day_status_hint)

        self.detail_scroll = QtWidgets.QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setMinimumWidth(0)
        self.detail_scroll.setStyleSheet(
            f"QScrollArea {{ background:{COLORS['surface_alt']}; border:1px solid {COLORS['border']}; border-radius:4px; }}"
        )
        self.detail_inner = QtWidgets.QWidget()
        self.detail_inner.setStyleSheet(f"background:{COLORS['surface_alt']};")
        self.detail_lay = QtWidgets.QVBoxLayout(self.detail_inner)
        self.detail_lay.setContentsMargins(6, 6, 6, 6)
        self.detail_lay.setSpacing(5)
        self.detail_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.detail_scroll.setWidget(self.detail_inner)
        rt_lay.addWidget(self.detail_scroll, 1)

        # Quick jump buttons from Doctor view too
        doc_jump_row = QtWidgets.QHBoxLayout()
        doc_jump_row.setSpacing(4)
        btn_doc_sched = QtWidgets.QPushButton("📋 該週班表")
        btn_doc_sched.clicked.connect(self._emit_jump_schedule)
        btn_doc_print = QtWidgets.QPushButton("🖨️ 列印預覽")
        btn_doc_print.clicked.connect(self._emit_jump_print)
        doc_jump_row.addWidget(btn_doc_sched)
        doc_jump_row.addWidget(btn_doc_print)
        rt_lay.addLayout(doc_jump_row)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([860, 290])
        p_lay.addWidget(splitter, 1)

        return page

    # ------------------------------------------------------------------
    # Page 1: Assistant Leave 7-Col Calendar
    # ------------------------------------------------------------------
    def _build_assistant_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        p_lay = QtWidgets.QVBoxLayout(page)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(4)

        # Compact 2-row Top Control Bar (keeps minimumSizeHint well below 1440 at 120% zoom)
        ctrl_card = QtWidgets.QFrame()
        ctrl_card.setObjectName("Card")
        c_outer = QtWidgets.QVBoxLayout(ctrl_card)
        c_outer.setContentsMargins(8, 4, 8, 4)
        c_outer.setSpacing(3)

        # Row 1: Assistant selector + 4-week Cycle switcher + Purple 排休日 + Red 特休日 + Clear + Batch select
        r1 = QtWidgets.QHBoxLayout()
        r1.setSpacing(6)

        lbl_a = QtWidgets.QLabel("助理：")
        lbl_a.setStyleSheet("font-weight:700;")
        r1.addWidget(lbl_a)

        self.assistant_combo = QtWidgets.QComboBox()
        self.assistant_combo.setMinimumWidth(118)
        self.assistant_combo.currentIndexChanged.connect(self._on_assistant_combo_changed)
        self.assistant_cb = self.assistant_combo  # Backward-compatible alias
        r1.addWidget(self.assistant_combo)

        self.btn_prev_cycle = QtWidgets.QPushButton("◀")
        self.btn_prev_cycle.setFixedWidth(26)
        self.btn_prev_cycle.setToolTip("切換上一四週週期")
        self.btn_prev_cycle.clicked.connect(lambda: self.select_cycle(max(1, self._active_cycle - 1)))
        self.btn_prev_cycle.setVisible(False)
        r1.addWidget(self.btn_prev_cycle)

        self.leave_cycle_cb = QtWidgets.QComboBox()
        self.leave_cycle_cb.setMinimumWidth(148)
        self.leave_cycle_cb.setToolTip("僅顯示所選四週週期（共 4 週 28 天）")
        self.leave_cycle_cb.currentIndexChanged.connect(self._on_leave_cycle_combo_changed)
        r1.addWidget(self.leave_cycle_cb)

        self.btn_next_cycle = QtWidgets.QPushButton("▶")
        self.btn_next_cycle.setFixedWidth(26)
        self.btn_next_cycle.setToolTip("切換下一四週週期")
        self.btn_next_cycle.clicked.connect(lambda: self.select_cycle(self._active_cycle + 1))
        self.btn_next_cycle.setVisible(False)
        r1.addWidget(self.btn_next_cycle)

        st_off = LEAVE_CATEGORY_STYLES["scheduled_off"]
        self.btn_scheduled_off = QtWidgets.QPushButton("✓ 排休日")
        self.btn_scheduled_off.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_scheduled_off.setToolTip("預設點選模式：滑鼠移到空白格子點擊即自動填入紫色排休，再點一次取消")
        self.btn_scheduled_off.setStyleSheet(
            f"QPushButton {{ background:{st_off['solid_bg']}; color:{st_off['solid_fg']}; "
            f"border:2px solid #0F172A; font-weight:700; padding:4px 12px; border-radius:4px; }}"
            "QPushButton:hover { background:#6D28D9; }"
        )
        self.btn_scheduled_off.clicked.connect(self._on_scheduled_off_btn_clicked)
        r1.addWidget(self.btn_scheduled_off)

        st_ann = LEAVE_CATEGORY_STYLES["annual_leave"]
        self.btn_annual_leave = QtWidgets.QPushButton("特休日")
        self.btn_annual_leave.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_annual_leave.setToolTip("切換「選擇本月特休日期」模式：接著點擊日期即設為紅色特休（每日折抵 2 診，特休優先於排休）")
        self.btn_annual_leave.setStyleSheet(
            f"QPushButton {{ background:{st_ann['bg']}; color:#B91C1C; "
            f"border:1px solid {st_ann['border']}; font-weight:700; padding:4px 12px; border-radius:4px; }}"
            f"QPushButton:hover {{ background:{st_ann['solid_bg']}; color:#FFFFFF; }}"
        )
        self.btn_annual_leave.clicked.connect(self._on_annual_leave_btn_clicked)
        r1.addWidget(self.btn_annual_leave)

        self.btn_clear_leave = QtWidgets.QPushButton("清除假別")
        self.btn_clear_leave.setToolTip("清除所選日期的排休與特休")
        self.btn_clear_leave.clicked.connect(self._clear_selected_dates_leave)
        self.btn_clear_leave.setVisible(False)
        r1.addWidget(self.btn_clear_leave)

        self.chk_batch_select = QtWidgets.QCheckBox("批次選取（多選特休）")
        self.chk_batch_select.setToolTip("勾選後可連續點選多個日期（亦可按住 Ctrl 點選），再一次套用特休")
        self.chk_batch_select.toggled.connect(self._on_batch_mode_toggled)
        r1.addWidget(self.chk_batch_select)

        self.batch_count_lbl = QtWidgets.QLabel("")
        self.batch_count_lbl.setStyleSheet(f"color:{COLORS['primary']}; font-weight:700;")
        r1.addWidget(self.batch_count_lbl)

        r1.addSpacing(8)

        self.btn_lock_week = QtWidgets.QPushButton("🔒 鎖定本週期排休（0/4）")
        self.btn_lock_week.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_lock_week.setToolTip("至少須先選滿本週期 2 天排休，方可鎖定該助理本週期排休")
        self.btn_lock_week.clicked.connect(self._toggle_selected_week_lock)
        self.btn_lock_week.setVisible(False)
        r1.addWidget(self.btn_lock_week)

        self.lock_switch = ToggleSwitch(
            initial=False,
            on_text="本週期已鎖 🔒",
            off_text="本週期未鎖 🔓",
            on_color=COLORS["danger"],
        )
        self.lock_switch.toggled.connect(self._on_lock_switch_toggled)
        r1.addWidget(self.lock_switch)

        self.cycle_lock_progress_lbl = QtWidgets.QLabel("")
        self.cycle_lock_progress_lbl.setStyleSheet("font-size:8.2pt; font-weight:700; color:#475569;")
        r1.addWidget(self.cycle_lock_progress_lbl)

        self.btn_jump_schedule = QtWidgets.QPushButton("前往該週班表")
        self.btn_jump_schedule.setObjectName("PrimaryBtn")
        self.btn_jump_schedule.clicked.connect(self._emit_jump_schedule)
        self.btn_jump_schedule.setVisible(False)
        r1.addWidget(self.btn_jump_schedule)

        self.btn_jump_print = QtWidgets.QPushButton("前往列印預覽")
        self.btn_jump_print.clicked.connect(self._emit_jump_print)
        self.btn_jump_print.setVisible(False)
        r1.addWidget(self.btn_jump_print)

        self.btn_load_demo_leave = QtWidgets.QPushButton("載入示範排假（Aria/Mia）")
        self.btn_load_demo_leave.clicked.connect(self._on_load_demo_leave)
        self.btn_load_demo_leave.setVisible(False)
        r1.addWidget(self.btn_load_demo_leave)

        self.btn_clear_demo_leave = QtWidgets.QPushButton("清除示範資料")
        self.btn_clear_demo_leave.setStyleSheet(f"color:{COLORS['danger']};")
        self.btn_clear_demo_leave.clicked.connect(self._on_clear_demo_leave)
        self.btn_clear_demo_leave.setVisible(False)
        r1.addWidget(self.btn_clear_demo_leave)
        r1.addStretch(1)

        c_outer.addLayout(r1)

        # Assistant Cycle Lock Status Strip (single fixed-order row; color changes in place)
        chip_stack = QtWidgets.QVBoxLayout()
        chip_stack.setContentsMargins(0, 0, 0, 0)
        chip_stack.setSpacing(3)

        self._unlocked_chip_row_widget = QtWidgets.QWidget()
        unlocked_row = QtWidgets.QHBoxLayout(self._unlocked_chip_row_widget)
        unlocked_row.setContentsMargins(0, 0, 0, 0)
        unlocked_row.setSpacing(6)
        unlocked_lbl = QtWidgets.QLabel("助理（黑未鎖／灰已鎖）：")
        unlocked_lbl.setStyleSheet("font-size:8.2pt; font-weight:700; color:#334155;")
        unlocked_row.addWidget(unlocked_lbl, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        self.assistant_chip_host = QtWidgets.QWidget()
        self.assistant_unlocked_chip_lay = _FlowLayout(self.assistant_chip_host, margin=0, h_spacing=4, v_spacing=3)
        self.assistant_chip_lay = self.assistant_unlocked_chip_lay
        unlocked_row.addWidget(self.assistant_chip_host, 1)
        chip_stack.addWidget(self._unlocked_chip_row_widget)

        self._locked_chip_row_widget = QtWidgets.QWidget()
        locked_row = QtWidgets.QHBoxLayout(self._locked_chip_row_widget)
        locked_row.setContentsMargins(0, 0, 0, 0)
        locked_row.setSpacing(6)
        locked_lbl = QtWidgets.QLabel("🔒 已鎖定（灰字）：")
        locked_lbl.setStyleSheet("font-size:8.2pt; font-weight:700; color:#64748B;")
        locked_row.addWidget(locked_lbl, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        self.assistant_locked_chip_host = QtWidgets.QWidget()
        self.assistant_locked_chip_lay = _FlowLayout(self.assistant_locked_chip_host, margin=0, h_spacing=4, v_spacing=3)
        locked_row.addWidget(self.assistant_locked_chip_host, 1)
        self._locked_chip_row_widget.setVisible(False)
        chip_stack.addWidget(self._locked_chip_row_widget)

        c_outer.addLayout(chip_stack)
        p_lay.addWidget(ctrl_card)

        # Roster Filter Bar (全部 / 未完成 / 已送出)
        rf_row = QtWidgets.QHBoxLayout()
        rf_row.setContentsMargins(2, 0, 2, 0)
        rf_row.setSpacing(6)
        rf_lbl = QtWidgets.QLabel("名單篩選：")
        rf_lbl.setStyleSheet("font-size:8.5pt; font-weight:700; color:#475569;")
        rf_row.addWidget(rf_lbl)
        self.btn_roster_filter_all = QtWidgets.QPushButton("全部 (0)")
        self.btn_roster_filter_incomplete = QtWidgets.QPushButton("未完成 (0)")
        self.btn_roster_filter_submitted = QtWidgets.QPushButton("已送出 (0)")
        for key_f, btn_f in (
            ("all", self.btn_roster_filter_all),
            ("incomplete", self.btn_roster_filter_incomplete),
            ("submitted", self.btn_roster_filter_submitted),
        ):
            btn_f.setCheckable(True)
            btn_f.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn_f.clicked.connect(lambda _c=False, k=key_f: self._set_roster_filter(k))
            rf_row.addWidget(btn_f)
        self.btn_roster_filter_all.setChecked(True)
        rf_hint = QtWidgets.QLabel("未鎖定自動上浮、已鎖定下沉（捲動可看全部，點姓名切換並定位缺週）")
        rf_hint.setStyleSheet("font-size:8.2pt; color:#64748B;")
        rf_row.addWidget(rf_hint)
        rf_row.addStretch(1)
        p_lay.addLayout(rf_row)

        # Compact Team Leave Overview Table (glanceable 4-col status for all regular active assistants)
        self.team_leave_overview_table = QtWidgets.QTableWidget(0, 4)
        self.team_leave_overview_table.setHorizontalHeaderLabels(
            ["助理姓名", "狀態（含缺少週次）", "🟣 紫色排休", "🔴 紅色特休"]
        )
        self.team_leave_overview_table.setMinimumWidth(0)
        self.team_leave_overview_table.setMinimumHeight(76)
        self.team_leave_overview_table.setMaximumHeight(88)
        self.team_leave_overview_table.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.team_leave_overview_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.team_leave_overview_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.team_leave_overview_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.team_leave_overview_table.setAlternatingRowColors(True)
        self.team_leave_overview_table.verticalHeader().setVisible(False)
        self.team_leave_overview_table.verticalHeader().setDefaultSectionSize(22)
        self.team_leave_overview_table.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.team_leave_overview_table.setTextElideMode(QtCore.Qt.TextElideMode.ElideRight)
        self.team_leave_overview_table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.team_leave_overview_table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        overview_hdr = self.team_leave_overview_table.horizontalHeader()
        overview_hdr.setMinimumSectionSize(76)
        overview_hdr.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        overview_hdr.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Interactive)
        overview_hdr.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Interactive)
        overview_hdr.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Interactive)
        overview_hdr.setStretchLastSection(True)
        self._sizing_team_overview = True
        try:
            self.team_leave_overview_table.setColumnWidth(2, 560)
            self.team_leave_overview_table.setColumnWidth(3, 560)
        finally:
            self._sizing_team_overview = False
        overview_hdr.sectionResized.connect(self._on_team_overview_section_resized)
        self.team_leave_overview_table.cellClicked.connect(self._on_team_overview_cell_clicked)
        self.team_leave_overview_table.cellActivated.connect(self._on_team_overview_cell_activated)
        self.team_leave_overview_table.cellDoubleClicked.connect(self._on_team_overview_cell_activated)
        p_lay.addWidget(self.team_leave_overview_table)

        self.leave_mode_banner = QtWidgets.QLabel("")
        self.leave_mode_banner.setWordWrap(True)
        self.leave_mode_banner.setMinimumWidth(0)
        p_lay.addWidget(self.leave_mode_banner)

        self.leave_reminder_banner = QtWidgets.QLabel("")
        self.leave_reminder_banner.setWordWrap(True)
        self.leave_reminder_banner.setMinimumWidth(0)
        self.leave_reminder_banner.setVisible(False)
        p_lay.addWidget(self.leave_reminder_banner)

        self._update_leave_mode_ui()

        # Main Horizontal Splitter: Left 7-Col Leave Grid + Right Live Weekly Summary Panel
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        self.leave_cal_scroll = QtWidgets.QScrollArea()
        self.leave_cal_scroll.setWidgetResizable(True)
        self.leave_cal_scroll.setMinimumWidth(0)
        self.leave_cal_scroll.setStyleSheet(
            f"QScrollArea {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']}; border-radius:4px; }}"
        )
        self.leave_grid_frame = QtWidgets.QFrame()
        self.leave_grid_frame.setStyleSheet(f"QFrame {{ background-color: {COLORS['grid_line']}; border: none; }}")
        self.leave_grid = QtWidgets.QGridLayout(self.leave_grid_frame)
        self.leave_grid.setContentsMargins(1, 1, 1, 1)
        self.leave_grid.setSpacing(1)
        self.leave_cal_scroll.setWidget(self.leave_grid_frame)
        splitter.addWidget(self.leave_cal_scroll)

        # Right: Live Weekly Summary + Missing Weekly Offs + Validation Warnings
        summary_scroll = QtWidgets.QScrollArea()
        summary_scroll.setWidgetResizable(True)
        summary_scroll.setMinimumWidth(250)
        summary_scroll.setStyleSheet(
            f"QScrollArea {{ background:{COLORS['surface']}; border:1px solid {COLORS['border']}; border-radius:4px; }}"
        )
        summary_w = QtWidgets.QWidget()
        s_lay = QtWidgets.QVBoxLayout(summary_w)
        s_lay.setContentsMargins(8, 8, 8, 8)
        s_lay.setSpacing(8)
        s_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        self.overwork_warning_label = QtWidgets.QLabel("")
        self.overwork_warning_label.setWordWrap(True)
        self.overwork_warning_label.setMinimumWidth(0)
        self.overwork_warning_label.setStyleSheet(
            "font-size: 16pt; font-weight: 900; color: #DC2626; "
            "background: #FEF2F2; border: 2px solid #DC2626; "
            "border-radius: 10px; padding: 10px 12px;"
        )
        self.overwork_warning_label.setVisible(False)
        s_lay.addWidget(self.overwork_warning_label)

        # Card 1: Selected Week Quota Summary
        self.week_summary_card = QtWidgets.QFrame()
        self.week_summary_card.setObjectName("SubCard")
        ws_lay = QtWidgets.QVBoxLayout(self.week_summary_card)
        ws_lay.setContentsMargins(8, 8, 8, 8)
        ws_lay.setSpacing(4)

        self.ws_title_lbl = QtWidgets.QLabel("週次摘要")
        self.ws_title_lbl.setObjectName("SectionTitle")
        self.ws_title_lbl.setWordWrap(True)
        self.ws_title_lbl.setMinimumWidth(0)
        ws_lay.addWidget(self.ws_title_lbl)

        self.ws_cycle_lbl = QtWidgets.QLabel("")
        self.ws_cycle_lbl.setWordWrap(True)
        self.ws_cycle_lbl.setMinimumWidth(0)
        ws_lay.addWidget(self.ws_cycle_lbl)

        self.ws_status_lbl = QtWidgets.QLabel("")
        self.ws_status_lbl.setWordWrap(True)
        self.ws_status_lbl.setMinimumWidth(0)
        ws_lay.addWidget(self.ws_status_lbl)

        self.btn_week_no_off = QtWidgets.QPushButton("⚡ 特例：本週不排休（可上 6 天）")
        self.btn_week_no_off.setCheckable(True)
        self.btn_week_no_off.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_week_no_off.setToolTip(
            "人力不足特例：允許該助理此週不排休（可上 6 天班、三診最多 2 天，每週上限 +2 診）"
        )
        self.btn_week_no_off.clicked.connect(self._on_toggle_week_no_off)
        ws_lay.addWidget(self.btn_week_no_off)

        self.ws_metrics_lbl = QtWidgets.QLabel("")
        self.ws_metrics_lbl.setWordWrap(True)
        self.ws_metrics_lbl.setMinimumWidth(0)
        ws_lay.addWidget(self.ws_metrics_lbl)

        self.ws_formula_lbl = QtWidgets.QLabel("")
        self.ws_formula_lbl.setWordWrap(True)
        self.ws_formula_lbl.setMinimumWidth(0)
        self.ws_formula_lbl.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:#1E3A8A; font-weight:700; padding:5px 7px; border-radius:4px;"
        )
        ws_lay.addWidget(self.ws_formula_lbl)

        self.ws_incomplete_lbl = QtWidgets.QLabel("")
        self.ws_incomplete_lbl.setWordWrap(True)
        self.ws_incomplete_lbl.setMinimumWidth(0)
        self.ws_incomplete_lbl.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; border:1px solid {COLORS['warning_border']}; "
            "font-weight:700; padding:4px 6px; border-radius:4px;"
        )
        self.ws_incomplete_lbl.setVisible(False)
        ws_lay.addWidget(self.ws_incomplete_lbl)
        s_lay.addWidget(self.week_summary_card)

        # Card 1b: Default Assistant Leave Template (Save / Apply / Auto-load)
        self.leave_template_card = QtWidgets.QFrame()
        self.leave_template_card.setObjectName("SubCard")
        lt_lay = QtWidgets.QVBoxLayout(self.leave_template_card)
        lt_lay.setContentsMargins(8, 7, 8, 7)
        lt_lay.setSpacing(5)
        lt_title = QtWidgets.QLabel("📁 預設排假範本（新週期自動帶入）")
        lt_title.setObjectName("SectionTitle")
        lt_title.setWordWrap(True)
        lt_title.setMinimumWidth(0)
        lt_lay.addWidget(lt_title)
        self.btn_save_default_leave_tpl = QtWidgets.QPushButton("📌 存為預設排假範本")
        self.btn_save_default_leave_tpl.setObjectName("PrimaryBtn")
        self.btn_save_default_leave_tpl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_save_default_leave_tpl.setToolTip(
            "將目前四週週期全員排休、特休及不排休設定存成預設範本，切換新週期或建立新月份時自動帶入"
        )
        self.btn_save_default_leave_tpl.clicked.connect(self._on_save_default_leave_template)
        lt_lay.addWidget(self.btn_save_default_leave_tpl)
        self.btn_apply_default_leave_tpl = QtWidgets.QPushButton("📋 帶入預設排假範本")
        self.btn_apply_default_leave_tpl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_apply_default_leave_tpl.setToolTip("將已儲存的預設排假範本覆寫帶入目前四週週期（已鎖定助理會保留）")
        self.btn_apply_default_leave_tpl.clicked.connect(self._on_apply_default_leave_template)
        lt_lay.addWidget(self.btn_apply_default_leave_tpl)
        s_lay.addWidget(self.leave_template_card)

        # Card 2: Pending Confirmation Validation Warnings (資料待確認)
        self.validation_card = QtWidgets.QFrame()
        self.validation_card.setStyleSheet(
            f"QFrame {{ background:{COLORS['danger_soft']}; border:1px solid {COLORS['danger']}; border-radius:4px; }}"
        )
        v_lay = QtWidgets.QVBoxLayout(self.validation_card)
        v_lay.setContentsMargins(8, 6, 8, 6)
        v_lay.setSpacing(4)
        self.val_title_lbl = QtWidgets.QLabel("⚠ 資料待確認警示")
        self.val_title_lbl.setStyleSheet("color:#991B1B; font-weight:700; border:none; background:transparent;")
        v_lay.addWidget(self.val_title_lbl)
        self.val_body_lbl = QtWidgets.QLabel("")
        self.val_body_lbl.setWordWrap(True)
        self.val_body_lbl.setMinimumWidth(0)
        self.val_body_lbl.setStyleSheet("color:#7F1D1D; font-size:8.5pt; border:none; background:transparent;")
        v_lay.addWidget(self.val_body_lbl)
        self.validation_card.setVisible(False)
        s_lay.addWidget(self.validation_card)

        # Card 3: Missing Weekly Offs (未選排休人員與週次)
        self.missing_off_card = QtWidgets.QFrame()
        self.missing_off_card.setObjectName("SubCard")
        mo_lay = QtWidgets.QVBoxLayout(self.missing_off_card)
        mo_lay.setContentsMargins(8, 6, 8, 6)
        mo_lay.setSpacing(4)
        self.missing_off_title = QtWidgets.QLabel("未選排休人員與週次")
        self.missing_off_title.setObjectName("SectionTitle")
        mo_lay.addWidget(self.missing_off_title)

        self.missing_off_list = QtWidgets.QListWidget()
        self.missing_off_list.setMaximumHeight(180)
        self.missing_off_list.itemClicked.connect(self._on_missing_off_clicked)
        mo_lay.addWidget(self.missing_off_list)
        s_lay.addWidget(self.missing_off_card)

        # Card 4: Compact Color Legend
        legend = QtWidgets.QLabel(
            "圖例：🟣 排休（0 診）｜🔴 特休（2 診/日）｜🎌 國定假日（當週折抵 2 診，限 1 次）｜⬜ 週日固定休"
        )
        legend.setObjectName("MutedText")
        legend.setWordWrap(True)
        legend.setMinimumWidth(0)
        s_lay.addWidget(legend)

        summary_scroll.setWidget(summary_w)
        splitter.addWidget(summary_scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([830, 320])
        p_lay.addWidget(splitter, 1)

        return page

    # ------------------------------------------------------------------
    # 7-Column Sun-Sat 4-Week Cycle Grid Builders
    # ------------------------------------------------------------------
    def _rebuild_month_grids(self, year: int, month: int) -> None:
        self._loaded_ym = (year, month)
        state = self.get_state()
        target_cyc = (
            cycle_index_for_date(self._selected_date)
            if self._selected_date
            else default_cycle_index_for_state(state)
        )
        self._active_cycle = target_cyc
        self._rebuild_doctor_cycle_grid(target_cyc)
        self._rebuild_leave_cycle_grid(target_cyc)

        # Preserve selected date & active cycle across month/tab switches; initialize only if unset
        if not self._selected_date:
            c_start, _c_end = cycle_date_range(target_cyc)
            self._selected_date = (c_start + dt.timedelta(days=1)).isoformat()
            self._selected_dates = [self._selected_date]
            self._active_cycle = cycle_index_for_date(self._selected_date)

    def _rebuild_doctor_cycle_grid(self, cycle_idx: int) -> None:
        """Rebuild Doctor 7-column grid showing ONLY the 4 weeks (28 days = 24 workdays + 4 Sundays) of `cycle_idx`."""
        self._doc_grid_cycle = int(cycle_idx)
        cyc_weeks = _cycle_grid_sun_sat(int(cycle_idx))

        clear_layout(self.doc_grid)
        self._doctor_cells.clear()
        self._doc_cell_widgets.clear()

        for col, wd in enumerate(WEEKDAY_HEADERS):
            lbl = QtWidgets.QLabel(wd)
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedHeight(24)
            is_sun = col == 0
            is_sat = col == 6
            bg = "#E2E8F0" if is_sun else ("#FEE2E2" if is_sat else "#EEF2F6")
            fg = "#64748B" if is_sun else ("#B91C1C" if is_sat else COLORS["text"])
            lbl.setStyleSheet(f"background:{bg}; color:{fg}; font-weight:700; border:none;")
            self.doc_grid.addWidget(lbl, 0, col)
            self.doc_grid.setColumnStretch(col, 1)

        for r_idx, week in enumerate(cyc_weeks, start=1):
            self.doc_grid.setRowStretch(r_idx, 1)
            for c_idx, date_str in enumerate(week):
                d_obj = dt.date.fromisoformat(date_str)
                is_sun = c_idx == 0

                cell = _ClickableFrame()
                cell.setMinimumHeight(88)
                cell.setMinimumWidth(92)
                cell.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

                clay = QtWidgets.QVBoxLayout(cell)
                clay.setContentsMargins(4, 3, 4, 3)
                clay.setSpacing(2)

                # Top date header row (no cross-month label or gray dimming)
                top_r = QtWidgets.QHBoxLayout()
                top_r.setContentsMargins(0, 0, 0, 0)
                top_r.setSpacing(3)
                d_txt = f"{d_obj.month}/{d_obj.day}"
                d_lbl = QtWidgets.QLabel(d_txt)
                d_lbl.setStyleSheet("font-size:8pt; font-weight:700; border:none; background:transparent;")
                tag_lbl = QtWidgets.QLabel("")
                tag_lbl.setVisible(False)
                top_r.addWidget(d_lbl)
                top_r.addStretch()
                top_r.addWidget(tag_lbl)
                clay.addLayout(top_r)

                # Body container (Sunday fixed off / unprovided / 3 period rows)
                body_w = QtWidgets.QWidget()
                body_w.setStyleSheet("background:transparent; border:none;")
                body_lay = QtWidgets.QVBoxLayout(body_w)
                body_lay.setContentsMargins(0, 0, 0, 0)
                body_lay.setSpacing(2)
                clay.addWidget(body_w, 1)

                cell.clicked.connect(lambda _mods=None, d=date_str: self._on_doc_cell_clicked(d))
                cell.double_clicked.connect(lambda d=date_str: self._open_day_dialog(d))

                self.doc_grid.addWidget(cell, r_idx, c_idx)
                self._doctor_cells[date_str] = cell
                self._doc_cell_widgets[date_str] = {
                    "date_lbl": d_lbl,
                    "tag_lbl": tag_lbl,
                    "body_lay": body_lay,
                    "is_cross": False,
                    "is_sun": is_sun,
                }

    def _rebuild_leave_cycle_grid(self, cycle_idx: int) -> None:
        """Rebuild Assistant Leave 7-column grid showing ONLY the 4 weeks (28 days) of `cycle_idx`."""
        self._leave_grid_cycle = int(cycle_idx)
        cyc_weeks = _cycle_grid_sun_sat(int(cycle_idx))

        clear_layout(self.leave_grid)
        self._leave_cells.clear()
        self._leave_cell_widgets.clear()

        for col, wd in enumerate(WEEKDAY_HEADERS):
            lbl = QtWidgets.QLabel(wd)
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedHeight(22)
            is_sun = col == 0
            is_sat = col == 6
            bg = "#E2E8F0" if is_sun else ("#FEE2E2" if is_sat else "#EEF2F6")
            fg = "#64748B" if is_sun else ("#B91C1C" if is_sat else COLORS["text"])
            lbl.setStyleSheet(f"background:{bg}; color:{fg}; font-weight:700; border:none;")
            self.leave_grid.addWidget(lbl, 0, col)
            self.leave_grid.setColumnStretch(col, 1)

        for r_idx, week in enumerate(cyc_weeks, start=1):
            self.leave_grid.setRowStretch(r_idx, 1)
            for c_idx, date_str in enumerate(week):
                d_obj = dt.date.fromisoformat(date_str)

                cell = _ClickableFrame()
                cell.setMinimumHeight(48)
                cell.setMinimumWidth(56)
                cell.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

                clay = QtWidgets.QVBoxLayout(cell)
                clay.setContentsMargins(4, 2, 4, 2)
                clay.setSpacing(1)

                top_r = QtWidgets.QHBoxLayout()
                top_r.setContentsMargins(0, 0, 0, 0)
                top_r.setSpacing(2)
                d_txt = f"{d_obj.month}/{d_obj.day}"
                d_lbl = QtWidgets.QLabel(d_txt)
                d_lbl.setStyleSheet("font-size:8.5pt; font-weight:700; border:none; background:transparent;")
                d_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                lock_lbl = QtWidgets.QLabel("")
                lock_lbl.setVisible(False)
                lock_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                top_r.addWidget(d_lbl)
                top_r.addStretch()
                top_r.addWidget(lock_lbl)
                clay.addLayout(top_r)

                hol_lbl = QtWidgets.QLabel("")
                hol_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                hol_lbl.setVisible(False)
                hol_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                clay.addWidget(hol_lbl)

                badge_lbl = QtWidgets.QLabel("")
                badge_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                badge_lbl.setWordWrap(True)
                badge_lbl.setVisible(False)
                badge_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                clay.addWidget(badge_lbl)
                clay.addStretch()

                cell.setObjectName("LeaveCell")
                cell.clicked.connect(lambda mods, d=date_str: self._on_leave_cell_clicked(d, mods))

                self.leave_grid.addWidget(cell, r_idx, c_idx)
                self._leave_cells[date_str] = cell
                self._leave_cell_widgets[date_str] = {
                    "date_lbl": d_lbl,
                    "lock_lbl": lock_lbl,
                    "hol_lbl": hol_lbl,
                    "badge_lbl": badge_lbl,
                }

    # ------------------------------------------------------------------
    # Main Refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        state = self.get_state()
        sync_national_holidays(state)
        if self._loaded_ym != (state.year, state.month):
            self._rebuild_month_grids(state.year, state.month)

        if not self._selected_date:
            c_start, _c_end = cycle_date_range(default_cycle_index_for_state(state))
            self._selected_date = (c_start + dt.timedelta(days=1)).isoformat()
        if not self._selected_dates:
            self._selected_dates = [self._selected_date]
        self._active_cycle = cycle_index_for_date(self._selected_date)
        if self._doc_grid_cycle != self._active_cycle:
            self._rebuild_doctor_cycle_grid(self._active_cycle)
        if self._leave_grid_cycle != self._active_cycle:
            self._rebuild_leave_cycle_grid(self._active_cycle)

        active_names = [a.name for a in state.active_assistants()]
        if not self._selected_assistant_name or self._selected_assistant_name not in active_names:
            self._selected_assistant_name = active_names[0] if active_names else ""

        self._update_header_badges()
        self._sync_leave_cycle_selector()
        self._rebuild_doctor_filter_bar()
        self._render_doctor_calendar()
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()

    def _sync_leave_cycle_selector(self) -> None:
        state = self.get_state()
        first_c = cycle_index_for_date(f"{state.year:04d}-{state.month:02d}-01")
        last_d = dt.date(state.year, state.month, calendar.monthrange(state.year, state.month)[1])
        last_c = cycle_index_for_date(last_d)
        c_idxs = sorted(
            {
                c
                for c in range(max(1, min(first_c, self._active_cycle) - 1), max(last_c, self._active_cycle) + 2)
                if c >= 1
            }
        )
        for cb in (self.leave_cycle_cb, self.doc_cycle_cb):
            cb.blockSignals(True)
            cb.clear()
            sel_pos = 0
            for idx, c_i in enumerate(c_idxs):
                cb.addItem(f"第 {c_i} 週期｜{format_cycle_date_range(c_i)}", c_i)
                if c_i == self._active_cycle:
                    sel_pos = idx
            cb.setCurrentIndex(sel_pos)
            cb.blockSignals(False)
        self.btn_prev_cycle.setEnabled(self._active_cycle > 1)
        self.btn_doc_prev_cycle.setEnabled(self._active_cycle > 1)

    def _on_doc_cycle_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        c_idx = self.doc_cycle_cb.itemData(idx)
        if c_idx is not None:
            self.select_cycle(int(c_idx))

    def _on_leave_cycle_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        c_idx = self.leave_cycle_cb.itemData(idx)
        if c_idx is not None:
            self.select_cycle(int(c_idx))

    def _update_header_badges(self) -> None:
        state = self.get_state()
        self.trial_demo_badge.setVisible(False)
        if self._selected_date:
            self._active_cycle = cycle_index_for_date(self._selected_date)

    # ------------------------------------------------------------------
    # Doctor Calendar Rendering & Interaction
    # ------------------------------------------------------------------
    def _rebuild_doctor_filter_bar(self) -> None:
        state = self.get_state()
        prev_checked = {k: cb.isChecked() for k, cb in self.doctor_filter_checks.items()}
        clear_layout(self.doc_filter_lay)
        self.doctor_filter_checks.clear()

        doc_rank = {code: idx for idx, code in enumerate(DOCTOR_ORDER)}
        codes = sorted(state.active_doctor_codes(), key=lambda c: (doc_rank.get(c, 99), c))

        for code in codes:
            rule = state.doctor_rules[code]
            st = get_doctor_style(code, rule.color)
            cb = QtWidgets.QCheckBox(format_doctor_display(code, rule.name))
            cb.setChecked(prev_checked.get(code, True))
            cb.setStyleSheet(
                f"QCheckBox {{ background:{st['bg']}; color:{st['fg']}; "
                f"font-weight:700; padding:2px 6px; border-radius:4px; border:1px solid {st['border']}; }}"
            )
            cb.stateChanged.connect(self._render_doctor_calendar)
            self.doc_filter_lay.addWidget(cb)
            self.doctor_filter_checks[code] = cb

    def _set_all_doctors(self, enabled: bool) -> None:
        for cb in self.doctor_filter_checks.values():
            cb.blockSignals(True)
            cb.setChecked(enabled)
            cb.blockSignals(False)
        self._render_doctor_calendar()

    def _on_doc_cell_clicked(self, date_str: str) -> None:
        self.set_selected_date(date_str)
        self._open_day_dialog(date_str)

    def _on_doc_chip_clicked(self, date_str: str) -> None:
        self.set_selected_date(date_str)
        self._open_day_dialog(date_str)

    def _style_doc_cell_frame(self, date_str: str, state: AppState, gap_count: int) -> None:
        cell = self._doctor_cells[date_str]
        info = self._doc_cell_widgets[date_str]
        d_lbl: QtWidgets.QLabel = info["date_lbl"]  # type: ignore[assignment]
        tag_lbl: QtWidgets.QLabel = info["tag_lbl"]  # type: ignore[assignment]
        is_cross = bool(info["is_cross"])
        is_sun = bool(info["is_sun"])
        is_sel = date_str == self._selected_date
        status = date_data_status(state, date_str)
        hol_name = state.holiday_dates.get(date_str, "")

        if is_sun:
            bg = "#F1F5F9"
            bdr = f"2px solid {COLORS['primary']}" if is_sel else "none"
            d_fg = COLORS["primary"] if is_sel else "#64748B"
        elif is_sel:
            bg = COLORS["today_bg"]
            bdr = f"2px solid {COLORS['primary']}"
            d_fg = COLORS["danger"] if hol_name else COLORS["primary"]
        elif status == "unprovided":
            bg = COLORS["warning_soft"]
            bdr = f"1px solid {COLORS['warning_border']}"
            d_fg = "#92400E"
        elif gap_count > 0:
            bg = "#FFF1F2"
            bdr = f"2px solid {COLORS['danger']}"
            d_fg = COLORS["danger"] if hol_name else COLORS["text"]
        elif hol_name:
            bg = "#FFF1F2"
            bdr = "1px solid #FCA5A5"
            d_fg = "#B91C1C"
        else:
            bg = COLORS["surface"]
            bdr = "none"
            d_fg = COLORS["text"]

        cell.setStyleSheet(f"QFrame {{ background:{bg}; border:{bdr}; }}")
        d_lbl.setStyleSheet(f"font-size:8pt; font-weight:700; color:{d_fg}; border:none; background:transparent;")

        short_h = short_holiday_label(hol_name)
        if gap_count > 0:
            tag_lbl.setText(f"{short_h} 缺{gap_count}" if short_h else f"缺{gap_count}")
            tag_lbl.setStyleSheet(
                f"font-size:7pt; font-weight:700; color:#FFFFFF; background:{COLORS['danger']}; "
                "padding:0px 3px; border-radius:2px; border:none;"
            )
            tag_lbl.setVisible(True)
        elif hol_name:
            tag_lbl.setText(short_h or "國定假日")
            tag_lbl.setStyleSheet(
                "font-size:7pt; font-weight:700; color:#B91C1C; background:#FEE2E2; "
                "padding:0px 3px; border-radius:2px; border:none;"
            )
            tag_lbl.setVisible(True)
        else:
            tag_lbl.setVisible(False)

        if hol_name:
            cell.setToolTip(f"國定假日：{hol_name}（當週折抵 2 診，同週多假日限 1 次）")
        elif is_sun:
            cell.setToolTip("🔒 週日整天固定休診（已鎖定）")
        else:
            cell.setToolTip("點擊開啟當日門診明細（早班／午班／晚班）")

    def _render_doctor_calendar(self) -> None:
        state = self.get_state()
        result = self.get_result()
        doc_rank = {code: idx for idx, code in enumerate(DOCTOR_ORDER)}

        # Group active clinics by (date, period)
        clinics_by_dp: dict[tuple[str, str], list[ClinicSession]] = {}
        for c in state.active_clinics():
            clinics_by_dp.setdefault((c.date, c.period), []).append(c)

        gap_dates: dict[str, int] = {}
        if result is not None:
            for g in result.gaps:
                gap_dates[g.date] = gap_dates.get(g.date, 0) + 1

        visible_docs = {code for code, cb in self.doctor_filter_checks.items() if cb.isChecked()}

        # Cycle clinic count summary pills (scoped to active 4-week cycle dates)
        cyc_date_set = set(self._doctor_cells.keys())
        active_codes = sorted(state.active_doctor_codes(), key=lambda c: (doc_rank.get(c, 99), c))
        doc_counts: dict[str, int] = {code: 0 for code in active_codes}
        total = 0
        for c in state.active_clinics():
            if cyc_date_set and c.date not in cyc_date_set:
                continue
            total += 1
            doc_counts[c.doctor_code] = doc_counts.get(c.doctor_code, 0) + 1

        clear_layout(self.doc_counts_lay)
        tot_lbl = QtWidgets.QLabel(f"<b>本週期共 {total} 診：</b>")
        self.doc_counts_lay.addWidget(tot_lbl)
        for code in active_codes:
            rule = state.doctor_rules.get(code)
            st = get_doctor_style(code, rule.color if rule else None)
            p = QtWidgets.QLabel(f" {format_doctor_display(code)} {doc_counts.get(code, 0)} ")
            p.setStyleSheet(
                f"background:{st['bg']}; color:{st['fg']}; border:1px solid {st['border']}; "
                "font-size:8pt; font-weight:700; padding:1px 5px; border-radius:3px;"
            )
            self.doc_counts_lay.addWidget(p)

        # Render each cell in 7-column Sun-Sat grid
        for date_str, cell in self._doctor_cells.items():
            self._style_doc_cell_frame(date_str, state, gap_dates.get(date_str, 0))
            info = self._doc_cell_widgets[date_str]
            body_lay: QtWidgets.QVBoxLayout = info["body_lay"]  # type: ignore[assignment]
            is_sun = bool(info["is_sun"])
            clear_layout(body_lay)

            status = date_data_status(state, date_str)
            if is_sun:
                sun_lbl = QtWidgets.QLabel("🔒 週日固定休")
                sun_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                sun_lbl.setStyleSheet(
                    "color:#64748B; background:#E2E8F0; font-size:8pt; font-weight:700; "
                    "padding:2px 4px; border-radius:3px; border:none;"
                )
                body_lay.addWidget(sun_lbl)
                if status == "unprovided":
                    pend = QtWidgets.QLabel("待確認")
                    pend.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    pend.setStyleSheet(
                        f"color:#92400E; background:{COLORS['warning_soft']}; font-size:7.5pt; "
                        "font-weight:700; padding:1px 4px; border-radius:3px; border:none;"
                    )
                    body_lay.addWidget(pend)
                body_lay.addStretch()
                continue

            if status == "unprovided":
                pend = QtWidgets.QLabel("待確認")
                pend.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                pend.setStyleSheet(
                    f"color:#92400E; background:{COLORS['warning_soft']}; "
                    f"border:1px solid {COLORS['warning_border']}; font-size:8pt; font-weight:700; "
                    "padding:3px 4px; border-radius:3px;"
                )
                body_lay.addWidget(pend)
                body_lay.addStretch()
                continue

            # Render 早班 / 午班 / 晚班 rows
            for period in PERIODS:
                p_row = QtWidgets.QHBoxLayout()
                p_row.setContentsMargins(0, 0, 0, 0)
                p_row.setSpacing(3)

                p_lbl = QtWidgets.QLabel(PERIOD_ROW_LABELS[period])
                p_lbl.setFixedWidth(26)
                p_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
                p_lbl.setStyleSheet(
                    f"font-size:7.5pt; font-weight:700; color:{COLORS['text_subtle']}; "
                    "border:none; background:transparent; padding-top:1px;"
                )
                p_row.addWidget(p_lbl)

                slot_ok, slot_reason = is_clinic_slot_allowed(date_str, period)
                slot_clinics = sorted(
                    [c for c in clinics_by_dp.get((date_str, period), []) if c.doctor_code in visible_docs],
                    key=lambda x: (doc_rank.get(x.doctor_code, 99), x.doctor_code, x.start_time),
                )
                if not slot_clinics:
                    if not slot_ok:
                        locked_lbl = QtWidgets.QLabel("🔒固定休")
                        locked_lbl.setToolTip(slot_reason)
                        locked_lbl.setStyleSheet(
                            "color:#64748B; background:#E2E8F0; font-size:7pt; font-weight:700; "
                            "padding:0px 4px; border-radius:2px; border:none;"
                        )
                        p_row.addWidget(locked_lbl, 1)
                    else:
                        slash = QtWidgets.QLabel("/")
                        slash.setStyleSheet(
                            "font-size:7.5pt; color:#94A3B8; border:none; background:transparent;"
                        )
                        p_row.addWidget(slash, 1)
                else:
                    chips_w = QtWidgets.QWidget()
                    chips_w.setStyleSheet("background:transparent; border:none;")
                    chips_flow = _FlowLayout(chips_w, margin=0, h_spacing=2, v_spacing=2)
                    def_start = DEFAULT_PERIOD_TIMES[period][0]
                    for c in slot_clinics:
                        rule = state.doctor_rules.get(c.doctor_code)
                        st = get_doctor_style(c.doctor_code, rule.color if rule else None)
                        code_txt = format_doctor_display(c.doctor_code)
                        if c.start_time and c.start_time != def_start:
                            chip_txt = f"{code_txt} {c.start_time}"
                        else:
                            chip_txt = code_txt
                        tip = f"{format_doctor_display(c.doctor_code, rule.name if rule else '')} {PERIOD_ROW_LABELS[period]} {c.start_time}–{c.end_time}"
                        btn = _DoctorChipButton(chip_txt, st, tooltip=tip)
                        btn.clicked.connect(lambda _ch=False, d=date_str: self._on_doc_chip_clicked(d))
                        chips_flow.addWidget(btn)
                    p_row.addWidget(chips_w, 1)

                body_lay.addLayout(p_row)

            body_lay.addStretch()

        self._render_doc_side_panel()

    def _render_doc_side_panel(self) -> None:
        state = self.get_state()
        result = self.get_result()
        date_str = self._selected_date
        doc_rank = {code: idx for idx, code in enumerate(DOCTOR_ORDER)}

        if date_str:
            self.day_detail_title.setText(f"📅 {format_short_date(date_str)} 明細")
            status = date_data_status(state, date_str)
            hol_name = state.holiday_dates.get(date_str, "")
            parts: list[str] = [format_week_label(week_key_for_date(date_str))]
            if status == "sunday_closed":
                parts.append("週日固定休")
            elif status == "unprovided":
                parts.append("⚠ 資料未提供（待確認）")
            elif status == "confirmed_closed":
                parts.append("已確認無診（/）")
            if hol_name:
                parts.append(f"🎌 國定假日：{hol_name}")
            self.day_status_hint.setText(" ｜ ".join(parts))
        else:
            self.day_detail_title.setText("📅 當日門診明細")
            self.day_status_hint.setText("")

        clear_layout(self.detail_lay)
        if not date_str:
            return

        gap_map = {g.task_id: g for g in (result.gaps if result else [])}
        day_clinics = [c for c in state.active_clinics() if c.date == date_str]
        status = date_data_status(state, date_str)

        for period in PERIODS:
            p_lbl = QtWidgets.QLabel(f"【{PERIOD_ROW_LABELS[period]}】")
            p_lbl.setStyleSheet(f"font-weight:700; color:{COLORS['text']}; border:none; background:transparent;")
            self.detail_lay.addWidget(p_lbl)

            p_clinics = sorted(
                [c for c in day_clinics if c.period == period],
                key=lambda x: (doc_rank.get(x.doctor_code, 99), x.doctor_code, x.start_time),
            )
            if not p_clinics:
                empty_txt = "待確認" if status == "unprovided" else "/（無診）"
                el = QtWidgets.QLabel(f"  {empty_txt}")
                el.setObjectName("MutedText")
                self.detail_lay.addWidget(el)
                continue

            for c in p_clinics:
                rule = state.doctor_rules.get(c.doctor_code)
                st = get_doctor_style(c.doctor_code, rule.color if rule else None)
                has_gap = c.id in gap_map
                card = _ClickableFrame()
                card.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                card.setStyleSheet(
                    f"QFrame {{ background:{COLORS['danger_soft'] if has_gap else st['bg']}; "
                    f"border:1px solid {COLORS['danger'] if has_gap else st['border']}; border-radius:4px; }}"
                )
                rl = QtWidgets.QVBoxLayout(card)
                rl.setContentsMargins(6, 4, 6, 4)
                rl.setSpacing(2)

                disp = format_doctor_display(c.doctor_code, rule.name if rule else "")
                def_s, def_e = DEFAULT_PERIOD_TIMES[period]
                sp = " ★" if (c.start_time != def_s or c.end_time != def_e) else ""
                top_l = QtWidgets.QLabel(f"<b>{disp}</b>  {c.start_time}–{c.end_time}{sp}")
                top_l.setStyleSheet(f"color:{st['fg']}; border:none; background:transparent;")
                rl.addWidget(top_l)

                req_txt = format_clinic_staff_requirement(
                    c.min_staff, c.desired_staff, c.designated_min_count, c.doctor_code
                )
                req_l = QtWidgets.QLabel(req_txt)
                req_l.setWordWrap(True)
                req_l.setStyleSheet(
                    f"color:{st['fg']}; font-size:8pt; font-weight:700; border:none; background:transparent;"
                )
                rl.addWidget(req_l)

                def _fmt_name(n: str) -> str:
                    a_obj = state.assistants.get(n)
                    return f"{n}(見習)" if (a_obj and getattr(a_obj, "is_trainee", False)) else n

                assigned = result.clinic_assignments.get(c.id, []) if result else []
                lock_set = set(c.locked_assistants)
                if assigned:
                    asst_txt = "已排：" + "、".join(
                        f"🔒{_fmt_name(n)}" if n in lock_set else _fmt_name(n) for n in assigned
                    )
                elif c.locked_assistants:
                    asst_txt = "🔒" + "、".join(_fmt_name(n) for n in c.locked_assistants)
                else:
                    asst_txt = "尚未排班"
                a_l = QtWidgets.QLabel(asst_txt)
                a_l.setWordWrap(True)
                a_l.setStyleSheet("font-size:8.5pt; border:none; background:transparent;")
                rl.addWidget(a_l)

                if has_gap:
                    g_l = QtWidgets.QLabel(f"⚠ {gap_map[c.id].summary}")
                    g_l.setWordWrap(True)
                    g_l.setStyleSheet(f"color:{COLORS['danger']}; font-size:8pt; font-weight:700; border:none; background:transparent;")
                    rl.addWidget(g_l)

                card.clicked.connect(lambda _mods=None, cl=c: self._open_single_clinic_editor(cl))
                self.detail_lay.addWidget(card)

    # ------------------------------------------------------------------
    # Assistant Leave Calendar Rendering & Actions
    # ------------------------------------------------------------------
    def _refresh_assistant_combo(self) -> None:
        state = self.get_state()
        c_idx = max(1, int(self._active_cycle or 1))
        active_list = sorted(
            state.active_assistants(),
            key=lambda a: (
                2
                if getattr(a, "is_trainee", False)
                else (1 if is_assistant_cycle_locked(state, a.name, c_idx) else 0)
            ),
        )
        active_names = [a.name for a in active_list]
        if self._selected_assistant_name not in active_names:
            self._selected_assistant_name = active_names[0] if active_names else ""

        self.assistant_combo.blockSignals(True)
        self.assistant_combo.clear()
        cur_locked = False
        for idx, a in enumerate(active_list):
            if getattr(a, "is_trainee", False):
                disp_a = f"{a.name}（見習）"
                fg_hex = "#64748B"
            else:
                locked_a = is_assistant_cycle_locked(state, a.name, c_idx)
                done_wks, total_wks, _miss = assistant_cycle_off_progress(state, a, c_idx)
                if locked_a:
                    disp_a = f"{a.name} 🔒"
                    fg_hex = "#94A3B8"
                else:
                    disp_a = f"{a.name} ({done_wks}/{total_wks})"
                    fg_hex = "#0F172A"
                if a.name == self._selected_assistant_name:
                    cur_locked = locked_a
            self.assistant_combo.addItem(disp_a, a.name)
            self.assistant_combo.setItemData(
                idx, QtGui.QBrush(QtGui.QColor(fg_hex)), QtCore.Qt.ItemDataRole.ForegroundRole
            )
        if self._selected_assistant_name in active_names:
            self.assistant_combo.setCurrentIndex(active_names.index(self._selected_assistant_name))
        self.assistant_combo.setStyleSheet(
            "font-weight:700; color:#94A3B8;" if cur_locked else "font-weight:700; color:#0F172A;"
        )
        self.assistant_combo.blockSignals(False)
        self._refresh_assistant_status_chips()
        self._refresh_team_leave_overview()

    def _refresh_assistant_status_chips(self) -> None:
        """Render assistant cycle-lock pills in a single fixed-order row (black unlocked, gray locked)."""
        if not hasattr(self, "assistant_unlocked_chip_lay") or not hasattr(self, "assistant_locked_chip_lay"):
            return
        state = self.get_state()
        c_idx = max(1, int(self._active_cycle or 1))
        clear_layout(self.assistant_unlocked_chip_lay)
        clear_layout(self.assistant_locked_chip_lay)
        self._assistant_status_chips.clear()

        for a in state.active_assistants():
            if getattr(a, "is_trainee", False):
                continue
            locked_a = is_assistant_cycle_locked(state, a.name, c_idx)
            done_wks, total_wks, _miss, cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
                state, a, c_idx
            )
            is_cur = a.name == self._selected_assistant_name

            btn = QtWidgets.QPushButton(f"{a.name} 🔒" if locked_a else f"{a.name} {done_wks}/{total_wks}")
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setProperty("assistant_name", a.name)
            btn.setProperty("cycle_locked", locked_a)
            fg = "#94A3B8" if locked_a else "#0F172A"
            bg = "#F1F5F9" if locked_a else "#FFFFFF"
            bdr = f"2px solid {COLORS['primary']}" if is_cur else ("1px solid #CBD5E1" if locked_a else "1px solid #94A3B8")
            btn.setStyleSheet(
                f"QPushButton {{ color:{fg}; background:{bg}; border:{bdr}; "
                "font-size:8pt; font-weight:700; padding:1px 7px; border-radius:10px; }"
            )
            if locked_a:
                chip_tip = (
                    f"{a.name}（第 {c_idx} 週期）：已鎖定（已選 {cycle_off_days} 天排休｜"
                    f"涵蓋 {done_wks}/{total_wks} 週，灰字）"
                )
            elif lock_progress >= MIN_CYCLE_OFF_DAYS_TO_LOCK:
                chip_tip = (
                    f"{a.name}（第 {c_idx} 週期）：已選 {cycle_off_days} 天排休"
                    f"（涵蓋 {done_wks}/{total_wks} 週，達 2 天門檻可鎖定，黑字）"
                )
            else:
                remain = max(0, MIN_CYCLE_OFF_DAYS_TO_LOCK - lock_progress)
                chip_tip = (
                    f"{a.name}（第 {c_idx} 週期）：已選 {cycle_off_days} 天排休"
                    f"（涵蓋 {done_wks}/{total_wks} 週，尚差 {remain} 天可鎖定，黑字）"
                )
            btn.setToolTip(chip_tip)
            btn.clicked.connect(lambda _chk=False, nm=a.name: self.select_assistant(nm))
            self.assistant_unlocked_chip_lay.addWidget(btn)
            self._assistant_status_chips[a.name] = btn

        self._unlocked_chip_row_widget.setVisible(bool(self._assistant_status_chips))
        self._locked_chip_row_widget.setVisible(False)

    def _set_roster_filter(self, mode: str) -> None:
        self._roster_filter = mode if mode in ("all", "incomplete", "submitted") else "all"
        self._refresh_team_leave_overview()

    def _update_roster_filter_styles(self) -> None:
        if not hasattr(self, "btn_roster_filter_all"):
            return
        mapping = (
            ("all", self.btn_roster_filter_all),
            ("incomplete", self.btn_roster_filter_incomplete),
            ("submitted", self.btn_roster_filter_submitted),
        )
        for key_f, btn_f in mapping:
            is_on = self._roster_filter == key_f
            btn_f.blockSignals(True)
            btn_f.setChecked(is_on)
            btn_f.blockSignals(False)
            if is_on:
                btn_f.setStyleSheet(
                    "QPushButton { background:#007AFF; color:#FFFFFF; border:1px solid #007AFF; "
                    "border-radius:7px; padding:3px 10px; font-size:8.3pt; font-weight:700; }"
                )
            else:
                btn_f.setStyleSheet(
                    "QPushButton { background:#F5F5F7; color:#1D1D1F; border:1px solid #E5E5EA; "
                    "border-radius:7px; padding:3px 10px; font-size:8.3pt; font-weight:600; }"
                    "QPushButton:hover { background:#EBEBF0; }"
                )

    def _refresh_team_leave_overview(self) -> None:
        """Refresh the compact team leave overview table and Doctor-page summary pill."""
        state = self.get_state()
        c_idx = max(1, int(self._active_cycle or 1))
        c_start, c_end = cycle_date_range(c_idx)
        c_start_str, c_end_str = c_start.isoformat(), c_end.isoformat()
        cyc_weeks = weeks_in_cycle(c_idx)

        raw_regular = [a for a in state.active_assistants() if not getattr(a, "is_trainee", False)]
        meta_by_name: dict[str, tuple[bool, int, int, list[str]]] = {}
        for a in raw_regular:
            locked_a = is_assistant_cycle_locked(state, a.name, c_idx)
            done_wks, total_wks, miss_wks = assistant_cycle_off_progress(state, a, c_idx)
            meta_by_name[a.name] = (locked_a, done_wks, total_wks, list(miss_wks))

        regular_assistants = sorted(
            raw_regular,
            key=lambda a: (
                1 if meta_by_name[a.name][0] else 0,
                0 if meta_by_name[a.name][1] < meta_by_name[a.name][2] else 1,
                a.name,
            ),
        )

        locked_count = sum(1 for a in regular_assistants if meta_by_name[a.name][0])
        incomplete_count = len(regular_assistants) - locked_count
        if hasattr(self, "btn_roster_filter_all"):
            self.btn_roster_filter_all.setText(f"全部 ({len(regular_assistants)})")
            self.btn_roster_filter_incomplete.setText(f"未完成 ({incomplete_count})")
            self.btn_roster_filter_submitted.setText(f"已送出 ({locked_count})")
            self._update_roster_filter_styles()

        if self._roster_filter == "incomplete":
            visible_assistants = [a for a in regular_assistants if not meta_by_name[a.name][0]]
        elif self._roster_filter == "submitted":
            visible_assistants = [a for a in regular_assistants if meta_by_name[a.name][0]]
        else:
            visible_assistants = regular_assistants

        total_sched_days = 0
        total_annual_days = 0
        for a in regular_assistants:
            total_sched_days += sum(
                1 for d in a.scheduled_off_dates if c_start_str <= d <= c_end_str
            )
            total_annual_days += sum(
                1 for d in a.annual_leave_dates if c_start_str <= d <= c_end_str
            )

        if hasattr(self, "team_leave_overview_table"):
            tbl = self.team_leave_overview_table
            tbl.blockSignals(True)
            tbl.setRowCount(len(visible_assistants))
            hdr_h = tbl.horizontalHeader().height() or 26
            shown_rows = min(3, max(1, len(visible_assistants)))
            tbl.setFixedHeight(min(88, max(76, hdr_h + 23 * shown_rows + 4)))
            selected_row = -1
            for row, a in enumerate(visible_assistants):
                locked_a, done_wks, total_wks, miss_wks = meta_by_name[a.name]
                miss_w_labels = [f"W{cyc_weeks.index(mw) + 1}" for mw in miss_wks if mw in cyc_weeks]
                sched_dates = sorted(
                    d for d in a.scheduled_off_dates if c_start_str <= d <= c_end_str
                )
                annual_dates = sorted(
                    d for d in a.annual_leave_dates if c_start_str <= d <= c_end_str
                )

                if a.name == self._selected_assistant_name:
                    selected_row = row

                it_name = QtWidgets.QTableWidgetItem(a.name)
                it_name.setData(QtCore.Qt.ItemDataRole.UserRole, a.name)
                f_bold = it_name.font()
                f_bold.setBold(True)
                it_name.setFont(f_bold)
                it_name.setForeground(
                    QtGui.QBrush(QtGui.QColor("#94A3B8" if locked_a else "#0F172A"))
                )

                if locked_a:
                    status_text = "🔒 已送出（已鎖定）"
                    status_col = "#64748B"
                elif done_wks >= total_wks:
                    status_text = "📝 已填完・未送出（未鎖定）"
                    status_col = "#047857"
                else:
                    miss_str = "、".join(miss_w_labels) if miss_w_labels else f"{total_wks - done_wks} 週"
                    status_text = f"⏳ 未完成・缺 {miss_str}（未鎖定）"
                    status_col = "#B45309"
                it_status = QtWidgets.QTableWidgetItem(status_text)
                it_status.setForeground(QtGui.QBrush(QtGui.QColor(status_col)))
                it_status.setToolTip(status_text)

                sched_list = "、".join(format_short_date(d) for d in sched_dates)
                if locked_a and len(sched_dates) < 4:
                    sched_text = f"{len(sched_dates)}/4（未選滿）" + (
                        f"｜{sched_list}" if sched_list else ""
                    )
                    sched_fg = "#B91C1C"
                elif sched_dates:
                    sched_text = f"{len(sched_dates)}/4｜{sched_list}"
                    sched_fg = "#6D28D9" if len(sched_dates) >= 4 else "#334155"
                else:
                    sched_text = "0/4｜無"
                    sched_fg = "#64748B"
                it_sched = QtWidgets.QTableWidgetItem(sched_text)
                it_sched.setForeground(QtGui.QBrush(QtGui.QColor(sched_fg)))
                it_sched.setToolTip(sched_text)

                if annual_dates:
                    ann_list = "、".join(format_short_date(d) for d in annual_dates)
                    ann_text = f"{len(annual_dates)} 天｜{ann_list}"
                    ann_fg = "#B91C1C"
                else:
                    ann_text = "—"
                    ann_fg = "#94A3B8"
                it_ann = QtWidgets.QTableWidgetItem(ann_text)
                it_ann.setForeground(QtGui.QBrush(QtGui.QColor(ann_fg)))
                it_ann.setToolTip(ann_text)

                tbl.setItem(row, 0, it_name)
                tbl.setItem(row, 1, it_status)
                tbl.setItem(row, 2, it_sched)
                tbl.setItem(row, 3, it_ann)

            if selected_row >= 0:
                tbl.selectRow(selected_row)
            else:
                tbl.clearSelection()
            if incomplete_count > 0 and (
                selected_row < 0 or meta_by_name[visible_assistants[selected_row].name][0]
            ):
                tbl.verticalScrollBar().setValue(0)
            tbl.resizeColumnToContents(0)
            tbl.resizeColumnToContents(1)
            tbl.setColumnWidth(1, max(195, tbl.columnWidth(1) + 20))
            tbl.blockSignals(False)
            QtCore.QTimer.singleShot(0, self._center_team_overview_split)

        if hasattr(self, "team_leave_summary_btn"):
            self.team_leave_summary_btn.setText(
                f"👥 助理登記已鎖 {locked_count}/{len(regular_assistants)} 人｜"
                f"排休 {total_sched_days} 天｜特休 {total_annual_days} 天"
            )

    def _on_team_overview_section_resized(self, logical_index: int, _old: int, _new: int) -> None:
        if not self._sizing_team_overview and logical_index == 2:
            self._team_overview_user_resized = True

    def _center_team_overview_split(self) -> None:
        if self._team_overview_user_resized or not hasattr(self, "team_leave_overview_table"):
            return
        tbl = self.team_leave_overview_table
        vp_w = tbl.viewport().width()
        if vp_w <= 200:
            return
        rem = max(0, vp_w - tbl.columnWidth(0) - tbl.columnWidth(1))
        half = max(220, rem // 2)
        self._sizing_team_overview = True
        try:
            tbl.setColumnWidth(2, half)
        finally:
            self._sizing_team_overview = False

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._center_team_overview_split()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._center_team_overview_split)

    def _on_team_overview_cell_clicked(self, row: int, _col: int) -> None:
        item = self.team_leave_overview_table.item(row, 0)
        if item is not None:
            name = item.data(QtCore.Qt.ItemDataRole.UserRole) or item.text()
            if name:
                nm_str = str(name)
                self.select_assistant(nm_str)
                state = self.get_state()
                asst = state.assistants.get(nm_str)
                if asst is not None and not getattr(asst, "is_trainee", False):
                    _d, _t, miss_wks = assistant_cycle_off_progress(state, asst, self._active_cycle)
                    if miss_wks:
                        mon_iso = (dt.date.fromisoformat(miss_wks[0]) + dt.timedelta(days=1)).isoformat()
                        self.set_selected_date(mon_iso)

    def _on_team_overview_cell_activated(self, row: int, _col: int) -> None:
        tbl = self.team_leave_overview_table
        it_name = tbl.item(row, 0)
        if it_name is None:
            return
        name = str(it_name.data(QtCore.Qt.ItemDataRole.UserRole) or it_name.text())
        self.select_assistant(name)
        status_txt = tbl.item(row, 1).text() if tbl.item(row, 1) else ""
        sched_txt = tbl.item(row, 2).text() if tbl.item(row, 2) else ""
        ann_txt = tbl.item(row, 3).text() if tbl.item(row, 3) else ""
        if popups_enabled(self):
            QtWidgets.QMessageBox.information(
                self,
                f"{name} 休假明細",
                f"助理：{name}\n狀態：{status_txt}\n排休：{sched_txt}\n特休：{ann_txt}",
            )

    def _on_assistant_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        name = self.assistant_combo.itemData(idx)
        if name:
            self.select_assistant(name)

    def _on_batch_mode_toggled(self, checked: bool) -> None:
        if not checked and self._selected_date:
            self._selected_dates = [self._selected_date]
            self._refresh_selected_highlights()
        self._update_batch_count_label()

    def _update_batch_count_label(self) -> None:
        cnt = len(self._selected_dates)
        if self.chk_batch_select.isChecked() or cnt > 1:
            self.batch_count_lbl.setText(f"已選 {cnt} 天")
        else:
            self.batch_count_lbl.setText("")

    def _update_leave_mode_ui(self) -> None:
        if not hasattr(self, "leave_mode_banner"):
            return
        st_off = LEAVE_CATEGORY_STYLES["scheduled_off"]
        st_ann = LEAVE_CATEGORY_STYLES["annual_leave"]
        if self._leave_click_mode == "annual_leave":
            self.btn_annual_leave.setText("✓ 特休日")
            self.btn_annual_leave.setStyleSheet(
                f"QPushButton {{ background:{st_ann['solid_bg']}; color:{st_ann['solid_fg']}; "
                f"border:2px solid #0F172A; font-weight:700; padding:4px 12px; border-radius:4px; }}"
                "QPushButton:hover { background:#B91C1C; }"
            )
            self.btn_scheduled_off.setText("排休日")
            self.btn_scheduled_off.setStyleSheet(
                f"QPushButton {{ background:{st_off['bg']}; color:#6D28D9; "
                f"border:1px solid {st_off['border']}; font-weight:700; padding:4px 12px; border-radius:4px; }}"
                f"QPushButton:hover {{ background:{st_off['solid_bg']}; color:#FFFFFF; }}"
            )
            self.leave_mode_banner.setText(
                "🔴 目前選擇本月特休日期 — 點選日期格子即設為「特休」（特休優先；再點一次取消；點上方「排休日」切回預設）"
            )
            self.leave_mode_banner.setStyleSheet(
                "background:#FEE2E2; color:#991B1B; border:2px solid #DC2626; "
                "font-size:8.8pt; font-weight:700; padding:2px 8px; border-radius:4px;"
            )
        else:
            self.btn_scheduled_off.setText("✓ 排休日")
            self.btn_scheduled_off.setStyleSheet(
                f"QPushButton {{ background:{st_off['solid_bg']}; color:{st_off['solid_fg']}; "
                f"border:2px solid #0F172A; font-weight:700; padding:4px 12px; border-radius:4px; }}"
                "QPushButton:hover { background:#6D28D9; }"
            )
            self.btn_annual_leave.setText("特休日")
            self.btn_annual_leave.setStyleSheet(
                f"QPushButton {{ background:{st_ann['bg']}; color:#B91C1C; "
                f"border:1px solid {st_ann['border']}; font-weight:700; padding:4px 12px; border-radius:4px; }}"
                f"QPushButton:hover {{ background:{st_ann['solid_bg']}; color:#FFFFFF; }}"
            )
            self.leave_mode_banner.setText(
                "🟣 目前選擇本月排休日期 — 點擊空白日子自動填入「排休」，再點一次取消（要設特休請先點上方「特休日」）"
            )
            self.leave_mode_banner.setStyleSheet(
                "background:#F3E8FF; color:#5B21B6; border:1px solid #D8B4FE; "
                "font-size:8.6pt; font-weight:700; padding:2px 8px; border-radius:4px;"
            )

    def _update_leave_reminder_banner(self) -> None:
        if not hasattr(self, "leave_reminder_banner"):
            return
        state = self.get_state()
        asst = state.assistants.get(self._selected_assistant_name)
        if asst is None or getattr(asst, "is_trainee", False):
            self.leave_reminder_banner.setVisible(False)
            return
        c_idx = max(1, int(self._active_cycle or 1))
        _done_wks, _total_wks, miss_wks = assistant_cycle_off_progress(state, asst, c_idx)
        warn_style = (
            "background:#FEF3C7; color:#92400E; border:1.5px solid #F59E0B; "
            "font-size:8.8pt; font-weight:700; padding:5px 10px; border-radius:4px;"
        )
        if self._leave_override_reminder:
            self.leave_reminder_banner.setText(self._leave_override_reminder)
            self.leave_reminder_banner.setStyleSheet(warn_style)
            self.leave_reminder_banner.setVisible(True)
            return
        if miss_wks:
            wks_txt = "、".join(format_week_label(w, include_cycle=False) for w in miss_wks)
            sel_wk = week_key_for_date(self._selected_date or f"{state.year:04d}-{state.month:02d}-01")
            if sel_wk in miss_wks:
                sel_lbl = format_week_label(sel_wk, include_cycle=False)
                msg = f"⚠️ 提醒：{asst.name} 於 {sel_lbl} 還有一天排休沒有選（本週期尚缺 {len(miss_wks)} 週：{wks_txt}）"
            else:
                msg = f"⚠️ 提醒：{asst.name} 本週期尚有 {len(miss_wks)} 週各還有一天排休沒有選：{wks_txt}"
            self.leave_reminder_banner.setText(msg)
            self.leave_reminder_banner.setStyleSheet(warn_style)
            self.leave_reminder_banner.setVisible(True)
        else:
            self.leave_reminder_banner.setVisible(False)

    def _on_scheduled_off_btn_clicked(self) -> None:
        if self.chk_batch_select.isChecked() or len(self._selected_dates) > 1:
            self._apply_scheduled_off()
            return
        self._leave_override_reminder = ""
        self.set_leave_click_mode("scheduled_off")
        self._update_leave_reminder_banner()

    def _on_annual_leave_btn_clicked(self) -> None:
        if self.chk_batch_select.isChecked() or len(self._selected_dates) > 1:
            self._apply_annual_leave()
            return
        self._leave_override_reminder = ""
        next_mode = "scheduled_off" if self._leave_click_mode == "annual_leave" else "annual_leave"
        self.set_leave_click_mode(next_mode)
        self._update_leave_reminder_banner()

    def _on_toggle_week_no_off(self, checked: bool) -> None:
        state = self.get_state()
        asst = state.assistants.get(self._selected_assistant_name)
        if state.finalized:
            self._render_weekly_summary_panel()
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法變更不排休特例。")
            return
        if asst is None or getattr(asst, "is_trainee", False):
            self._render_weekly_summary_panel()
            return
        date_str = self._selected_date or f"{state.year:04d}-{state.month:02d}-01"
        c_idx = cycle_index_for_date(date_str)
        if is_assistant_cycle_locked(state, asst.name, c_idx):
            self._render_weekly_summary_panel()
            if popups_enabled(self):
                QtWidgets.QMessageBox.information(
                    self, "本月排休已鎖定", f"{asst.name} 本週期排休已鎖定，請先解鎖再調整不排休特例。"
                )
            return
        wk = week_key_for_date(date_str)
        self._leave_override_reminder = ""
        set_assistant_week_no_off(state, asst.name, wk, bool(checked))
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()

    def _on_save_default_leave_template(self) -> None:
        if self.on_save_default_leave_template is None:
            return
        c_idx = max(1, int(self._active_cycle or 1))
        cs, ce = cycle_date_range(c_idx)
        _path, count = self.on_save_default_leave_template(c_idx)
        if popups_enabled(self):
            QtWidgets.QMessageBox.information(
                self,
                "已更新預設排假範本",
                f"已將第 {c_idx} 週期（{cs.month}/{cs.day}–{ce.month}/{ce.day}，共 {count} 筆排假／特例）存為預設排假範本。\n"
                "往後建立新月份或切換新週期時將自動帶入。",
            )

    def _on_apply_default_leave_template(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法帶入預設排假。")
            return
        if self.on_apply_default_leave_template is None:
            return
        c_idx = max(1, int(self._active_cycle or 1))
        cs, ce = cycle_date_range(c_idx)
        applied = self.on_apply_default_leave_template(c_idx)
        if applied <= 0 and popups_enabled(self):
            QtWidgets.QMessageBox.information(
                self,
                "尚無預設排假範本",
                "目前尚未儲存預設排假範本，或本週期全員已鎖定。\n請先在已設定好排假的週期點擊「📌 存為預設排假範本」。",
            )
            return
        self._leave_override_reminder = ""
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        if popups_enabled(self):
            QtWidgets.QMessageBox.information(
                self,
                "已帶入預設排假範本",
                f"已為第 {c_idx} 週期（{cs.month}/{cs.day}–{ce.month}/{ce.day}）帶入 {applied} 筆預設排假／特例（已鎖定助理保留原狀）。",
            )

    def _on_leave_cell_clicked(self, date_str: str, modifiers: object = None) -> None:
        is_ctrl = False
        if modifiers is not None:
            try:
                is_ctrl = bool(modifiers & QtCore.Qt.KeyboardModifier.ControlModifier)
            except Exception:
                is_ctrl = False

        if self.chk_batch_select.isChecked() or is_ctrl:
            if date_str in self._selected_dates:
                if len(self._selected_dates) > 1:
                    self._selected_dates.remove(date_str)
            else:
                self._selected_dates = sorted(set(self._selected_dates) | {date_str})
            changed = date_str != self._selected_date
            self._selected_date = date_str
            self._active_cycle = cycle_index_for_date(date_str)
            self._update_header_badges()
            self._update_batch_count_label()
            self._sync_week_lock_controls()
            self._render_leave_calendar()
            self._render_weekly_summary_panel()
            if changed:
                self.selected_date_changed.emit(date_str)
        else:
            self._selected_dates = [date_str]
            self._update_batch_count_label()
            self.set_selected_date(date_str)
            if dt.date.fromisoformat(date_str).weekday() == 6:
                return
            if self._leave_click_mode == "annual_leave":
                self._apply_annual_leave()
            else:
                self._apply_scheduled_off()

    def _refresh_selected_highlights(self) -> None:
        state = self.get_state()
        result = self.get_result()
        gap_dates: dict[str, int] = {}
        if result is not None:
            for g in result.gaps:
                gap_dates[g.date] = gap_dates.get(g.date, 0) + 1
        for d in self._doctor_cells:
            self._style_doc_cell_frame(d, state, gap_dates.get(d, 0))
        self._render_leave_calendar()

    def _target_dates_for_action(self) -> list[str]:
        if self._selected_dates:
            return list(self._selected_dates)
        if self._selected_date:
            return [self._selected_date]
        return []

    def _notify_leave_changed(self) -> None:
        if self.on_leave_changed is not None:
            self.on_leave_changed()
        else:
            self.on_state_changed(False)

    def _apply_scheduled_off(self) -> bool:
        """Apply or toggle purple 排休 on selected date(s), enforcing 特休優先 on same-day collisions."""
        self._last_leave_action_message = ""
        self._leave_override_reminder = ""
        state = self.get_state()
        if state.finalized:
            self._last_leave_action_message = "本月班表已定案鎖死，無法修改排休。"
            show_finalized_locked_info(self, "已定案鎖死", self._last_leave_action_message)
            return False
        asst = state.assistants.get(self._selected_assistant_name)
        targets = self._target_dates_for_action()
        if asst is None or not targets:
            return False

        # Pre-validate ALL targets atomically before mutating state
        sunday_hits = [d for d in targets if dt.date.fromisoformat(d).weekday() == 6]
        if sunday_hits:
            self._last_leave_action_message = (
                f"週日（{', '.join(sunday_hits)}）為診所固定休診日，請改選週一至週六作為排休日。"
            )
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "無法設為排休日", self._last_leave_action_message)
            return False

        locked_hits = [
            d
            for d in targets
            if is_assistant_cycle_locked(state, asst.name, cycle_index_for_date(d))
        ]
        if locked_hits:
            self._last_leave_action_message = (
                f"{asst.name} 於本週期（四週）的排休已鎖定，請先解鎖該助理本月排休後再修改。"
            )
            if popups_enabled(self):
                QtWidgets.QMessageBox.information(self, "本月排休已鎖定", self._last_leave_action_message)
            return False

        # 特休優先: existing 特休 on a target date keeps red 特休 and is NOT overwritten by 排休
        annual_hits = [d for d in targets if d in asst.annual_leave_dates]
        if annual_hits:
            missing_wk_labels = sorted(
                {
                    format_week_label(week_key_for_date(d), include_cycle=False)
                    for d in annual_hits
                    if not any(
                        week_key_for_date(od) == week_key_for_date(d)
                        for od in asst.scheduled_off_dates
                    )
                }
            )
            if missing_wk_labels:
                msg = (
                    f"⚠️ 特休優先：{', '.join(annual_hits)} 已設為「特休」（維持紅格，不覆蓋為排休），"
                    f"{'、'.join(missing_wk_labels)} 還有一天排休沒有選，請改選該週其他日期！"
                    "（若要取消特休，請先點「特休日」再點一次該日）"
                )
            else:
                msg = (
                    f"⚠️ 特休優先：{', '.join(annual_hits)} 已設為「特休」（維持紅格，不覆蓋為排休；"
                    "若要取消特休，請先點「特休日」再點一次該日）。"
                )
            self._last_leave_action_message = msg
            self._leave_override_reminder = msg
            self._update_leave_reminder_banner()
            return False

        all_already = all(d in asst.scheduled_off_dates for d in targets)
        if all_already:
            for d in targets:
                set_assistant_scheduled_off(asst, d, False)
            self._refresh_assistant_combo()
            self._sync_week_lock_controls()
            self._render_leave_calendar()
            self._render_weekly_summary_panel()
            self._notify_leave_changed()
            return True

        # Reject selecting >2 dates within the SAME Sun-Sat week in one batch
        by_week: dict[str, list[str]] = {}
        for d in targets:
            by_week.setdefault(week_key_for_date(d), []).append(d)
        multi_weeks = {wk: ds for wk, ds in by_week.items() if len(ds) > 2}
        if multi_weeks:
            desc = "；".join(f"{format_week_label(wk)}（{', '.join(ds)}）" for wk, ds in sorted(multi_weeks.items()))
            self._last_leave_action_message = (
                f"每人每週最多選 2 天排休，同一週不可同時選取超過 2 日：{desc}。"
            )
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "每週最多選 2 天排休", self._last_leave_action_message)
            return False

        # Only replace earliest existing off day(s) when existing + new exceeds 2 in the same week
        week_replacements: list[tuple[str, list[str], list[str]]] = []
        for wk, ds in sorted(by_week.items()):
            existing_other = sorted(
                ed for ed in asst.scheduled_off_dates if week_key_for_date(ed) == wk and ed not in ds
            )
            excess = len(existing_other) + len(ds) - 2
            if excess > 0:
                week_replacements.append((wk, existing_other[:excess], ds))

        if week_replacements and popups_enabled(self):
            lines: list[str] = []
            for _wk, old_ds, new_ds in week_replacements:
                lines.append(
                    f"• 該週已有排休，每人每週最多選 2 天排休，是否改以 {', '.join(new_ds)} 取代最早的 {', '.join(old_ds)}？"
                )
            ans = QtWidgets.QMessageBox.question(
                self,
                "確認更換排休日",
                "\n".join(lines),
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
                QtWidgets.QMessageBox.StandardButton.Cancel,
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                self._last_leave_action_message = "已取消變更排休日。"
                return False

        # Apply atomically (ensuring <= 2 排休 per week & clearing no-off override on that week)
        for _wk, old_ds, _new_ds in week_replacements:
            for old_d in old_ds:
                set_assistant_scheduled_off(asst, old_d, False)
        for d in targets:
            set_assistant_week_no_off(state, asst.name, week_key_for_date(d), False)
            set_assistant_scheduled_off(asst, d, True)

        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()

        if not getattr(asst, "is_trainee", False) and popups_enabled(self):
            overwork_triggered = False
            for wk in sorted(by_week):
                mon_sat = set(week_workdates_mon_sat(wk))
                sched_in_wk = [d for d in asst.scheduled_off_dates if d in mon_sat]
                annual_in_wk = [d for d in asst.annual_leave_dates if d in mon_sat]
                if len(sched_in_wk) >= 2 and len(annual_in_wk) == 0:
                    overwork_triggered = True
                    break
            if overwork_triggered:
                QtWidgets.QMessageBox.warning(
                    self,
                    "⚠️ 過勞風險警告",
                    "警告：連續12診 過勞！！\n\n"
                    "本週已點選 2 天排休且未請特休，將會排成「四天連上 12 診」，"
                    "請務必留意身體負荷（系統不限制，仍已為您登記；若要排滿 12 診其中 1 天需排休在週六）。",
                )
        return True

    def _apply_annual_leave(self) -> bool:
        """Apply or toggle red 特休 on selected date(s); 特休優先 replaces unlocked 排休 & reminds missing week off."""
        self._last_leave_action_message = ""
        self._leave_override_reminder = ""
        state = self.get_state()
        if state.finalized:
            self._last_leave_action_message = "本月班表已定案鎖死，無法修改特休。"
            show_finalized_locked_info(self, "已定案鎖死", self._last_leave_action_message)
            return False
        asst = state.assistants.get(self._selected_assistant_name)
        targets = self._target_dates_for_action()
        if asst is None or not targets:
            return False

        all_already = all(d in asst.annual_leave_dates for d in targets)
        if all_already:
            for d in targets:
                set_assistant_annual_leave(asst, d, False)
            self._refresh_assistant_combo()
            self._sync_week_lock_controls()
            self._render_leave_calendar()
            self._render_weekly_summary_panel()
            self._notify_leave_changed()
            return True

        # Atomic batch pre-validation BEFORE mutating ANY date
        closed_hits = [
            d
            for d in targets
            if dt.date.fromisoformat(d).weekday() == 6
            or date_data_status(state, d) in ("sunday_closed", "confirmed_closed")
        ]
        if closed_hits:
            self._last_leave_action_message = (
                f"特休不可設在週日固定休或已確認休診日（{', '.join(closed_hits)}），整批操作已取消。"
            )
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "無法設為特休日", self._last_leave_action_message)
            return False

        locked_off_hits = [
            d
            for d in targets
            if is_assistant_cycle_locked(state, asst.name, cycle_index_for_date(d))
            and d in asst.scheduled_off_dates
        ]
        if locked_off_hits:
            self._last_leave_action_message = (
                f"以下日期在已鎖定週期（四週）中已標記為「排休」：{', '.join(locked_off_hits)}。\n"
                "為避免同日重疊排休與特休，請先解鎖該助理本月排休後再改為特休，整批操作已取消。"
            )
            if popups_enabled(self):
                QtWidgets.QMessageBox.warning(self, "本月排休已鎖定衝突", self._last_leave_action_message)
            return False

        unlocked_off_hits = [
            d
            for d in targets
            if (not is_assistant_cycle_locked(state, asst.name, cycle_index_for_date(d)))
            and d in asst.scheduled_off_dates
        ]

        # All checks passed -> apply atomically (特休優先 clears unlocked same-day 排休)
        for d in targets:
            if d in asst.scheduled_off_dates:
                set_assistant_scheduled_off(asst, d, False)
            set_assistant_annual_leave(asst, d, True)

        if unlocked_off_hits:
            wk_labels = sorted(
                {format_week_label(week_key_for_date(d), include_cycle=False) for d in unlocked_off_hits}
            )
            msg = (
                f"⚠️ 特休優先：{', '.join(unlocked_off_hits)} 已改為「特休」（格子變紅，原排休已取消）— "
                f"{'、'.join(wk_labels)} 還有一天排休沒有選，請另選該週其他日期為排休！"
            )
            self._last_leave_action_message = msg
            self._leave_override_reminder = msg

        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()
        return True

    def _clear_selected_dates_leave(self) -> bool:
        """Clear 排休 & 特休 on selected date(s) for current assistant."""
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法清除假別。")
            return False
        asst = state.assistants.get(self._selected_assistant_name)
        targets = self._target_dates_for_action()
        if asst is None or not targets:
            return False

        blocked_locked = False
        for d in targets:
            if d in asst.scheduled_off_dates:
                if is_assistant_cycle_locked(state, asst.name, cycle_index_for_date(d)):
                    blocked_locked = True
                else:
                    set_assistant_scheduled_off(asst, d, False)
            set_assistant_annual_leave(asst, d, False)

        if blocked_locked and popups_enabled(self):
            QtWidgets.QMessageBox.information(
                self,
                "部分排休已鎖定",
                "已鎖定週期（四週）的排休須先解鎖才可清除；特休已清除。",
            )

        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()
        return True

    def _sync_week_lock_controls(self) -> None:
        state = self.get_state()
        c_idx = max(1, int(self._active_cycle or 1))
        asst = state.assistants.get(self._selected_assistant_name)
        asst_locked = bool(asst is not None and is_assistant_cycle_locked(state, asst.name, c_idx))
        if asst is not None:
            done_wks, total_wks, miss_wks, cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
                state, asst, c_idx
            )
        else:
            done_wks, total_wks, miss_wks, cycle_off_days, lock_progress = (0, 4, [], 0, 0)

        reg_assts = [a for a in state.active_assistants() if not getattr(a, "is_trainee", False)]
        team_locked = sum(1 for a in reg_assts if is_assistant_cycle_locked(state, a.name, c_idx))
        can_lock = (
            (not state.finalized)
            and (asst is not None)
            and (asst_locked or lock_progress >= MIN_CYCLE_OFF_DAYS_TO_LOCK)
        )

        self.lock_switch.blockSignals(True)
        self.lock_switch.setChecked(asst_locked)
        self.lock_switch.setEnabled(can_lock)
        self.lock_switch.blockSignals(False)

        self.btn_lock_week.setEnabled(can_lock)
        a_name = asst.name if asst else ""
        if asst_locked:
            lock_tip = (
                f"已鎖定｜已選 {cycle_off_days} 天排休｜涵蓋 {done_wks}/{total_wks} 週"
                f"（點擊解鎖 {a_name} 於第 {c_idx} 週期的排休設定）"
            )
            self.btn_lock_week.setText(f"🔓 解鎖本週期排休（{a_name}已鎖）")
            self.btn_lock_week.setStyleSheet(
                f"QPushButton {{ background:{COLORS['locked_bg']}; color:#C2410C; "
                f"border:1px solid {COLORS['locked_border']}; font-weight:700; padding:4px 10px; border-radius:4px; }}"
            )
        else:
            self.btn_lock_week.setText(f"🔒 鎖定本週期排休（{done_wks}/{total_wks}）")
            self.btn_lock_week.setStyleSheet("")
            if done_wks >= total_wks:
                lock_tip = (
                    f"已選滿 {cycle_off_days} 天排休（涵蓋 {done_wks}/{total_wks} 週），"
                    f"點擊鎖定 {a_name} 本週期排休"
                )
            elif lock_progress >= MIN_CYCLE_OFF_DAYS_TO_LOCK:
                lock_tip = (
                    f"已選 {cycle_off_days} 天排休（達 2 天鎖定門檻，可鎖定｜涵蓋 {done_wks}/{total_wks} 週），"
                    f"點擊鎖定 {a_name} 本週期排休"
                )
            else:
                miss_txt = "、".join(format_week_label(w, include_cycle=False) for w in miss_wks)
                lock_tip = (
                    f"至少須選滿 2 天排休才可鎖定（目前 {lock_progress}/2 天｜涵蓋 {done_wks}/{total_wks} 週"
                    f"；尚缺週次：{miss_txt}）"
                )
        self.btn_lock_week.setToolTip(lock_tip)
        self.lock_switch.setToolTip(lock_tip)

        if reg_assts and team_locked == len(reg_assts):
            self.cycle_lock_progress_lbl.setText(f"✔ 全員已鎖 {team_locked}/{len(reg_assts)}")
            self.cycle_lock_progress_lbl.setStyleSheet("font-size:8.2pt; font-weight:700; color:#047857;")
        else:
            self.cycle_lock_progress_lbl.setText(f"全員已鎖 {team_locked}/{len(reg_assts)}")
            self.cycle_lock_progress_lbl.setStyleSheet("font-size:8.2pt; font-weight:700; color:#475569;")

    def _set_selected_week_locked(self, locked: bool) -> None:
        state = self.get_state()
        asst = state.assistants.get(self._selected_assistant_name)
        c_idx = max(1, int(self._active_cycle or 1))
        if state.finalized or asst is None:
            self._sync_week_lock_controls()
            return
        if locked and not is_assistant_cycle_locked(state, asst.name, c_idx):
            _done_wks, _total_wks, miss_wks, _cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
                state, asst, c_idx
            )
            if lock_progress < MIN_CYCLE_OFF_DAYS_TO_LOCK:
                miss_txt = "、".join(format_week_label(w, include_cycle=False) for w in miss_wks)
                self._last_leave_action_message = (
                    f"{asst.name} 於第 {c_idx} 週期目前僅選了 {lock_progress} 天排休，"
                    f"至少須選滿 2 天排休才可鎖定（尚缺週次：{miss_txt}）。"
                )
                self._sync_week_lock_controls()
                if popups_enabled(self):
                    QtWidgets.QMessageBox.warning(self, "尚未選滿兩天排休", self._last_leave_action_message)
                return

        set_assistant_cycle_locked(state, asst.name, c_idx, bool(locked))
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()

    def _toggle_selected_week_lock(self) -> None:
        state = self.get_state()
        asst = state.assistants.get(self._selected_assistant_name)
        if asst is None:
            return
        c_idx = max(1, int(self._active_cycle or 1))
        self._set_selected_week_locked(not is_assistant_cycle_locked(state, asst.name, c_idx))

    def _on_lock_switch_toggled(self, checked: bool) -> None:
        self._set_selected_week_locked(bool(checked))

    def _on_load_demo_leave(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self)
            return
        load_demo_leave_data(state, weeks_in_cycle(self._active_cycle))
        self._update_header_badges()
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()

    def _on_clear_demo_leave(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self)
            return
        clear_demo_leave_data(state, weeks_in_cycle(self._active_cycle))
        self._update_header_badges()
        self._refresh_assistant_combo()
        self._sync_week_lock_controls()
        self._render_leave_calendar()
        self._render_weekly_summary_panel()
        self._notify_leave_changed()

    def _render_leave_calendar(self) -> None:
        state = self.get_state()
        sync_national_holidays(state)
        asst = state.assistants.get(self._selected_assistant_name)
        sched_set = set(asst.scheduled_off_dates) if asst else set()
        annual_set = set(asst.annual_leave_dates) if asst else set()
        hol_set = set(state.national_holidays)
        sel_set = set(self._selected_dates) | ({self._selected_date} if self._selected_date else set())
        st_off = LEAVE_CATEGORY_STYLES["scheduled_off"]
        st_ann = LEAVE_CATEGORY_STYLES["annual_leave"]
        asst_cyc_locked = bool(
            asst is not None and is_assistant_cycle_locked(state, asst.name, max(1, int(self._active_cycle or 1)))
        )

        for date_str, cell in self._leave_cells.items():
            d_obj = dt.date.fromisoformat(date_str)
            is_sun = d_obj.weekday() == 6
            is_sel = date_str in sel_set
            is_primary = date_str == self._selected_date
            wk_locked = asst_cyc_locked

            has_off = date_str in sched_set
            has_ann = date_str in annual_set
            is_hol = date_str in hol_set
            hol_name = state.holiday_dates.get(date_str, "")

            wmap = self._leave_cell_widgets[date_str]
            d_lbl = wmap["date_lbl"]
            lock_lbl = wmap["lock_lbl"]
            hol_lbl = wmap["hol_lbl"]
            badge_lbl = wmap["badge_lbl"]

            # Lock indicator kept centralized on assistant name & cycle bar (no per-cell repetition)
            lock_lbl.setVisible(False)

            # National holiday label
            if is_hol:
                hol_disp = short_holiday_label(hol_name)
                short_h = "國定假日" + (f"·{hol_disp}" if hol_disp and hol_disp != "國定假日" else "")
                hol_lbl.setText(short_h)
                hol_lbl.setStyleSheet(
                    "font-size:7pt; font-weight:700; color:#B91C1C; background:#FEF2F2; "
                    "border:1px solid #FCA5A5; border-radius:2px; padding:0px 3px;"
                )
                hol_lbl.setVisible(True)
            else:
                hol_lbl.setVisible(False)

            # Cell styling & leave badge (no cross-month gray distinction)
            if is_sun:
                bg = "#F1F5F9"
                d_fg = COLORS["primary"] if is_sel else "#64748B"
                badge_lbl.setText("🔒 固定休")
                badge_lbl.setStyleSheet(
                    "font-size:7.5pt; font-weight:700; color:#64748B; background:#E2E8F0; "
                    "border-radius:3px; padding:1px 4px; border:none;"
                )
                badge_lbl.setVisible(True)
                if has_off or has_ann:
                    badge_lbl.setText("固定休 ⚠待確認")
                    badge_lbl.setStyleSheet(
                        f"font-size:7pt; font-weight:700; color:#991B1B; background:{COLORS['danger_soft']}; "
                        "border-radius:3px; padding:1px 3px; border:none;"
                    )
            elif has_off and has_ann:
                bg = "#FEF2F2"
                d_fg = "#991B1B"
                badge_lbl.setText("⚠ 排休+特休")
                badge_lbl.setStyleSheet(
                    "font-size:7.5pt; font-weight:700; color:#FFFFFF; background:#B91C1C; "
                    "border-radius:3px; padding:1px 4px; border:none;"
                )
                badge_lbl.setVisible(True)
            elif has_ann:
                bg = st_ann["bg"]
                d_fg = st_ann["fg"]
                badge_lbl.setText("特休")
                badge_lbl.setStyleSheet(
                    f"font-size:7.8pt; font-weight:700; color:{st_ann['solid_fg']}; background:{st_ann['solid_bg']}; "
                    "border-radius:3px; padding:1px 5px; border:none;"
                )
                badge_lbl.setVisible(True)
            elif has_off:
                bg = st_off["bg"]
                d_fg = st_off["fg"]
                badge_lbl.setText("排休 🔒" if wk_locked else "排休")
                badge_lbl.setStyleSheet(
                    f"font-size:7.8pt; font-weight:700; color:{st_off['solid_fg']}; background:{st_off['solid_bg']}; "
                    "border-radius:3px; padding:1px 5px; border:none;"
                )
                badge_lbl.setVisible(True)
            else:
                bg = COLORS["today_bg"] if is_sel else COLORS["surface"]
                d_fg = COLORS["primary"] if is_sel else COLORS["text"]
                badge_lbl.setVisible(False)

            if is_primary:
                bdr = f"2px solid {COLORS['primary']}"
            elif is_sel:
                bdr = "2px dashed #3B82F6"
            elif has_ann:
                bdr = f"1px solid {st_ann['border']}"
            elif has_off:
                bdr = f"1px solid {st_off['border']}"
            else:
                bdr = "none"

            if is_sun:
                cell.setStyleSheet(f"QFrame#LeaveCell {{ background:{bg}; border:{bdr}; }}")
                cell.setToolTip("🔒 週日整天固定休診（已鎖定）")
            elif self._leave_click_mode == "annual_leave":
                cell.setStyleSheet(
                    f"QFrame#LeaveCell {{ background:{bg}; border:{bdr}; }} "
                    "QFrame#LeaveCell:hover { background:#FECACA; border:2px solid #DC2626; }"
                )
                if has_ann:
                    cell.setToolTip("再點一次取消特休")
                elif has_off:
                    cell.setToolTip("點擊設為特休（特休優先，將取消該日排休）")
                else:
                    cell.setToolTip("點擊設為特休（紅色，每日折抵 2 診）")
            else:
                cell.setStyleSheet(
                    f"QFrame#LeaveCell {{ background:{bg}; border:{bdr}; }} "
                    "QFrame#LeaveCell:hover { background:#EDE9FE; border:2px solid #7C3AED; }"
                )
                if has_off:
                    cell.setToolTip("再點一次取消排休")
                elif has_ann:
                    cell.setToolTip("此日已為特休（特休優先）；若要取消特休請先點上方「特休日」")
                else:
                    cell.setToolTip("點擊自動填入排休（紫色，每週 1 天）")
            d_lbl.setStyleSheet(f"font-size:8.5pt; font-weight:700; color:{d_fg}; border:none; background:transparent;")

    def _render_weekly_summary_panel(self) -> None:
        state = self.get_state()
        date_str = self._selected_date or f"{state.year:04d}-{state.month:02d}-01"
        wk = week_key_for_date(date_str)
        asst = state.assistants.get(self._selected_assistant_name)

        ws = dt.date.fromisoformat(wk)
        we = week_end_saturday(ws)
        c_idx = cycle_index_for_date(ws)
        c_start, c_end = cycle_date_range(c_idx)

        self.ws_title_lbl.setText(
            f"📊 週次摘要 — {asst.name if asst else '（未選助理）'}"
            + ("  [試排資料]" if state.is_trial_demo_data else "")
        )
        self.ws_cycle_lbl.setText(
            f"<b>第 {c_idx} 週期</b> ({format_cycle_date_range(c_idx)})<br>"
            f"本週（日～六）：<b>{ws.year}/{ws.month:02d}/{ws.day:02d}（日）～ {we.year}/{we.month:02d}/{we.day:02d}（六）</b>"
        )

        if asst is not None:
            q = compute_assistant_week_quota(state, asst, wk)
            cyc_locked = is_assistant_cycle_locked(state, asst.name, c_idx)
            done_wks, total_wks, _miss_wks = assistant_cycle_off_progress(state, asst, c_idx)
            if cyc_locked:
                lock_txt = f"🔒 {asst.name} 第 {c_idx} 週期（四週）排休已鎖定"
                lock_col = "#C2410C"
            elif done_wks >= total_wks:
                lock_txt = f"✔ 本週期已選滿 {done_wks}/{total_wks} 排休（尚未鎖定）"
                lock_col = "#047857"
            elif q.is_full_week_annual_leave:
                lock_txt = f"✔ 整週特休（本週期進度 {done_wks}/{total_wks}）"
                lock_col = "#065F46"
            elif q.no_off_override:
                lock_txt = f"⚡ 特例不排休（可上 6 天／三診×2，本週期 {done_wks}/{total_wks}）"
                lock_col = "#B45309"
            elif q.scheduled_off_dates:
                offs = "、".join(format_short_date(d) for d in q.scheduled_off_dates)
                lock_txt = f"🟣 排休已選：{offs}（本週期 {done_wks}/{total_wks}，未鎖定）"
                lock_col = "#5B21B6"
            else:
                lock_txt = f"⚠ 排休未選（本週期 {done_wks}/{total_wks}）"
                lock_col = COLORS["danger"]

            self.ws_status_lbl.setText(f"<span style='color:{lock_col}; font-weight:700;'>{lock_txt}</span>")

            if hasattr(self, "btn_week_no_off"):
                self.btn_week_no_off.blockSignals(True)
                self.btn_week_no_off.setChecked(bool(q.no_off_override))
                self.btn_week_no_off.setEnabled(
                    (not state.finalized) and (not cyc_locked) and (not getattr(asst, "is_trainee", False))
                )
                if q.no_off_override:
                    self.btn_week_no_off.setText("✓ 特例：本週不排休中（可上 6 天／三診×2）")
                    self.btn_week_no_off.setStyleSheet(
                        "QPushButton { background:#FEF3C7; color:#92400E; border:1.5px solid #F59E0B; "
                        "font-weight:700; padding:4px 8px; border-radius:4px; }"
                    )
                else:
                    self.btn_week_no_off.setText("⚡ 特例：本週不排休（可上 6 天）")
                    self.btn_week_no_off.setStyleSheet("")
                self.btn_week_no_off.blockSignals(False)

            hol_desc = (
                f"{q.holiday_credit} 診（{', '.join(d[5:] for d in q.national_holiday_dates)}）"
                if q.has_national_holiday
                else "0 診（無）"
            )
            self.ws_metrics_lbl.setText(
                f"• 特休天數：<b>{q.annual_leave_days} 天</b>（特休折抵 <b>{q.annual_credit} 診</b>）<br>"
                f"• 國定假日折抵：<b>{hol_desc}</b><br>"
                f"• 應排診次：<b>{q.required_clinics} 診</b>"
                + ("（<b>整週特休 0 診</b>）" if q.is_full_week_annual_leave and not q.negative_target else "")
            )
            self.ws_formula_lbl.setText(q.formula_text)
            if q.negative_target:
                self.ws_formula_lbl.setStyleSheet(
                    f"background:{COLORS['danger_soft']}; color:#991B1B; font-weight:700; padding:5px 7px; border-radius:4px;"
                )
            else:
                self.ws_formula_lbl.setStyleSheet(
                    f"background:{COLORS['primary_soft']}; color:#1E3A8A; font-weight:700; padding:5px 7px; border-radius:4px;"
                )

            if not q.data_complete:
                miss_txt = "、".join(d[5:] for d in q.missing_dates)
                self.ws_incomplete_lbl.setText(f"⚠ 本週資料未齊（待確認日期：{miss_txt}）")
                self.ws_incomplete_lbl.setVisible(True)
            else:
                self.ws_incomplete_lbl.setVisible(False)
        else:
            self.ws_status_lbl.setText("")
            self.ws_metrics_lbl.setText("")
            self.ws_formula_lbl.setText("")
            self.ws_incomplete_lbl.setVisible(False)
            if hasattr(self, "btn_week_no_off"):
                self.btn_week_no_off.blockSignals(True)
                self.btn_week_no_off.setChecked(False)
                self.btn_week_no_off.setEnabled(False)
                self.btn_week_no_off.setText("⚡ 特例：本週不排休（可上 6 天）")
                self.btn_week_no_off.setStyleSheet("")
                self.btn_week_no_off.blockSignals(False)

        self._update_leave_reminder_banner()

        # Validation warnings (資料待確認) & missing weekly offs scoped to active 4-week cycle
        cyc_week_keys = weeks_in_cycle(max(1, int(self._active_cycle or 1)))
        if hasattr(self, "overwork_warning_label"):
            has_overwork = False
            needs_sat_note = False
            if asst is not None and not getattr(asst, "is_trainee", False):
                for cyc_wk in cyc_week_keys:
                    mon_sat = set(week_workdates_mon_sat(cyc_wk))
                    sched_in_wk = [d for d in asst.scheduled_off_dates if d in mon_sat]
                    annual_in_wk = [d for d in asst.annual_leave_dates if d in mon_sat]
                    if len(sched_in_wk) >= 2 and len(annual_in_wk) == 0:
                        has_overwork = True
                        if not any(dt.date.fromisoformat(d).weekday() == 5 for d in sched_in_wk):
                            needs_sat_note = True
            if has_overwork:
                warn_txt = "⚠️ 警告：連續12診 過勞！！\n本週選 2 天排休且未請特休，將排成四天連上 12 診，請留意身體負荷！"
                if needs_sat_note:
                    warn_txt += "\n（提示：其中 1 天排休需選在週六才能排滿 12 診）"
                self.overwork_warning_label.setText(warn_txt)
                self.overwork_warning_label.setVisible(True)
            else:
                self.overwork_warning_label.setVisible(False)
        val = validate_schedule_inputs(state, week_keys=cyc_week_keys)
        if val.pending_confirmation_issues:
            lines = [f"• {iss.message}" for iss in val.pending_confirmation_issues[:8]]
            if len(val.pending_confirmation_issues) > 8:
                lines.append(f"…另計 {len(val.pending_confirmation_issues) - 8} 筆待確認")
            self.val_body_lbl.setText("\n".join(lines))
            self.validation_card.setVisible(True)
        else:
            self.validation_card.setVisible(False)

        # Missing weekly offs list (未選排休人員與週次 — active 4 weeks only)
        missing_offs = find_missing_weekly_offs(state, week_keys=cyc_week_keys)
        self.missing_off_list.clear()
        self.missing_off_title.setText(f"未選排休人員與週次（{len(missing_offs)} 筆）")
        if not missing_offs:
            ok_item = QtWidgets.QListWidgetItem("✔ 本範圍所有助理皆已完成每週排休")
            ok_item.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
            self.missing_off_list.addItem(ok_item)
        else:
            for item in missing_offs:
                txt = f"{item['assistant_name']} — {item['week_label']}"
                lw_item = QtWidgets.QListWidgetItem(txt)
                lw_item.setData(QtCore.Qt.ItemDataRole.UserRole, (item["assistant_name"], item["week_key"]))
                self.missing_off_list.addItem(lw_item)

    def _on_missing_off_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        data = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not data:
            return
        asst_name, wk = data
        self.select_assistant(asst_name)
        # Select Monday of that week so user lands right on an actionable workday
        mon_iso = (dt.date.fromisoformat(wk) + dt.timedelta(days=1)).isoformat()
        self.set_selected_date(mon_iso)

    # ------------------------------------------------------------------
    # Jump Signals & Dialog Openers
    # ------------------------------------------------------------------
    def _emit_jump_schedule(self) -> None:
        if not self._selected_date:
            return
        self.jump_to_week_schedule_requested.emit(week_key_for_date(self._selected_date))

    def _emit_jump_print(self) -> None:
        if not self._selected_date:
            return
        self.jump_to_print_preview_requested.emit(week_key_for_date(self._selected_date))

    def _open_day_dialog(self, date_str: str) -> None:
        if not date_str:
            return
        dlg = DayClinicsDialog(self, date_str, self.get_state(), self.get_result(), self.on_state_changed)
        dlg.exec()

    def _open_single_clinic_editor(self, clinic: ClinicSession) -> None:
        if self.get_state().finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，僅供查閱，無法編輯門診。")
            return
        ClinicEditorDialog(self, self.get_state(), self.get_result(), self.on_state_changed, clinic=clinic).exec()

    def _open_add_clinic_dialog(self) -> None:
        if self.get_state().finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法新增門診。")
            return
        ClinicEditorDialog(
            self,
            self.get_state(),
            self.get_result(),
            self.on_state_changed,
            clinic=None,
            default_date=self._selected_date or None,
        ).exec()
