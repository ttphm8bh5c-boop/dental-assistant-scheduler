"""Tab 1 (Qt 6): Compact 6-Col Doctor Overlay Calendar + 3-Col Assistant Leave Calendar & Red Lock Switch."""

from __future__ import annotations

from typing import Callable, Optional
import uuid

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    PERIOD_LABELS,
    Unavailability,
    hhmm_to_min,
    month_weeks_mon_sat,
)
from dental_scheduler.solver import ScheduleResult
from .dialogs import ClinicEditorDialog, DayClinicsDialog
from .theme import (
    clear_layout,
    COLORS,
    LEAVE_SCOPE_STYLES,
    ToggleSwitch,
    format_short_date,
    get_doctor_style,
    popups_enabled,
    show_finalized_locked_info,
)


WEEKDAY_HEADERS = ["週一", "週二", "週三", "週四", "週五", "週六"]


def _compact_periods_label(periods: set[str]) -> str:
    if periods == {"AM", "PM", "EVE"}:
        return "全天"
    mapping = {"AM": "早", "PM": "午", "EVE": "晚"}
    return "".join(mapping[p] for p in ("AM", "PM", "EVE") if p in periods)


class _ClickableFrame(QtWidgets.QFrame):
    clicked = QtCore.Signal()
    double_clicked = QtCore.Signal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CalendarTab(QtWidgets.QWidget):
    """Primary landing tab with zero-flicker in-place updates and 1px solid grid lines."""

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_state_changed: Callable[[bool], None],
        on_solve_requested: Callable[[], None],
        on_leave_changed: Optional[Callable[[], None]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed
        self.on_solve_requested = on_solve_requested
        self.on_leave_changed = on_leave_changed

        self._loaded_ym: tuple[int, int] = (0, 0)
        self._selected_doc_date: str = ""
        self._selected_assistant_name: str = ""

        self.doctor_filter_checks: dict[str, QtWidgets.QCheckBox] = {}
        self._doctor_cells: dict[str, _ClickableFrame] = {}
        self._doc_cell_info: dict[str, tuple[QtWidgets.QLabel, QtWidgets.QLabel, QtWidgets.QGridLayout]] = {}

        self._leave_cells: dict[str, _ClickableFrame] = {}
        self._leave_cell_labels: dict[str, tuple[QtWidgets.QLabel, QtWidgets.QLabel]] = {}
        self._assistant_chips: dict[str, QtWidgets.QPushButton] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        outer.addWidget(self.splitter)

        # ---- TOP CARD: Compact Doctor Calendar + Day Detail ----
        top_card = QtWidgets.QFrame()
        top_card.setObjectName("Card")
        top_lay = QtWidgets.QVBoxLayout(top_card)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(0)

        hdr = QtWidgets.QFrame()
        hdr.setObjectName("StatusStrip")
        h_lay = QtWidgets.QHBoxLayout(hdr)
        h_lay.setContentsMargins(10, 5, 10, 5)
        h_lay.setSpacing(6)

        t_lbl = QtWidgets.QLabel("🩺 醫師班表月曆：")
        t_lbl.setObjectName("SectionTitle")
        h_lay.addWidget(t_lbl)

        self.doc_filter_lay = QtWidgets.QHBoxLayout()
        self.doc_filter_lay.setSpacing(4)
        h_lay.addLayout(self.doc_filter_lay)

        hint_lbl = QtWidgets.QLabel("（點選看明細／雙擊編輯）")
        hint_lbl.setObjectName("MutedText")
        h_lay.addWidget(hint_lbl)
        h_lay.addStretch()

        btn_all = QtWidgets.QPushButton("全選")
        btn_all.clicked.connect(lambda: self._set_all_doctors(True))
        btn_none = QtWidgets.QPushButton("取消全選")
        btn_none.clicked.connect(lambda: self._set_all_doctors(False))
        btn_add = QtWidgets.QPushButton("➕ 新增門診（加診）")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self._open_add_clinic_dialog)
        h_lay.addWidget(btn_all)
        h_lay.addWidget(btn_none)
        h_lay.addWidget(btn_add)
        top_lay.addWidget(hdr)

        top_body = QtWidgets.QWidget()
        tb_lay = QtWidgets.QHBoxLayout(top_body)
        tb_lay.setContentsMargins(8, 6, 8, 6)
        tb_lay.setSpacing(10)

        # Left bounded calendar container
        self.doc_grid_frame = QtWidgets.QFrame()
        self.doc_grid_frame.setStyleSheet(f"QFrame {{ background-color: {COLORS['grid_line']}; border: none; }}")
        self.doc_grid = QtWidgets.QGridLayout(self.doc_grid_frame)
        self.doc_grid.setContentsMargins(1, 1, 1, 1)
        self.doc_grid.setSpacing(1)
        tb_lay.addWidget(self.doc_grid_frame, 0, QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)

        # Right side: monthly counts + Day Detail with blank spacer between periods
        right_top = QtWidgets.QWidget()
        rt_lay = QtWidgets.QVBoxLayout(right_top)
        rt_lay.setContentsMargins(0, 0, 0, 0)
        rt_lay.setSpacing(6)

        self.summary_bar = QtWidgets.QFrame()
        self.summary_bar.setObjectName("SubCard")
        self.summary_lay = QtWidgets.QHBoxLayout(self.summary_bar)
        self.summary_lay.setContentsMargins(8, 4, 8, 4)
        self.summary_lay.setSpacing(5)
        rt_lay.addWidget(self.summary_bar)

        detail_hdr = QtWidgets.QHBoxLayout()
        self.day_detail_title = QtWidgets.QLabel("📅 門診明細")
        self.day_detail_title.setObjectName("SectionTitle")
        detail_hdr.addWidget(self.day_detail_title)
        detail_hdr.addStretch()
        edit_day_btn = QtWidgets.QPushButton("✏️ 編輯／加診")
        edit_day_btn.clicked.connect(lambda: self._open_day_dialog(self._selected_doc_date))
        detail_hdr.addWidget(edit_day_btn)
        rt_lay.addLayout(detail_hdr)

        self.detail_scroll = QtWidgets.QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setStyleSheet(f"QScrollArea {{ background:{COLORS['surface_alt']}; border:1px solid {COLORS['border']}; border-radius:4px; }}")
        self.detail_inner = QtWidgets.QWidget()
        self.detail_inner.setStyleSheet(f"background:{COLORS['surface_alt']};")
        self.detail_lay = QtWidgets.QVBoxLayout(self.detail_inner)
        self.detail_lay.setContentsMargins(6, 6, 6, 6)
        self.detail_lay.setSpacing(3)
        self.detail_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.detail_scroll.setWidget(self.detail_inner)
        rt_lay.addWidget(self.detail_scroll, 1)

        tb_lay.addWidget(right_top, 1)
        top_lay.addWidget(top_body, 1)
        self.splitter.addWidget(top_card)

        # ---- BOTTOM CARD: 3-Column Assistant Leave Controls + Mini Calendar + Leave List ----
        bot_card = QtWidgets.QFrame()
        bot_card.setObjectName("Card")
        bot_lay = QtWidgets.QHBoxLayout(bot_card)
        bot_lay.setContentsMargins(8, 6, 8, 6)
        bot_lay.setSpacing(10)

        # Col 1: Controls
        left_scroll = QtWidgets.QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFixedWidth(365)
        left_w = QtWidgets.QWidget()
        l_lay = QtWidgets.QVBoxLayout(left_w)
        l_lay.setContentsMargins(0, 0, 4, 0)
        l_lay.setSpacing(6)
        l_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        left_scroll.setWidget(left_w)

        sel_row = QtWidgets.QHBoxLayout()
        lbl_a = QtWidgets.QLabel("🗓️ 助理：")
        lbl_a.setObjectName("SectionTitle")
        sel_row.addWidget(lbl_a)
        self.assistant_cb = QtWidgets.QComboBox()
        self.assistant_cb.setMinimumWidth(118)
        self.assistant_cb.currentIndexChanged.connect(self._on_assistant_selected)
        sel_row.addWidget(self.assistant_cb, 1)

        self.lock_switch = ToggleSwitch(initial=False, on_text="已鎖定 🔒", off_text="未鎖定 🔓", on_color=COLORS["danger"])
        self.lock_switch.toggled.connect(self._on_lock_switch_toggled)
        sel_row.addWidget(self.lock_switch)
        l_lay.addLayout(sel_row)

        prog_box = QtWidgets.QFrame()
        prog_box.setObjectName("SubCard")
        p_lay = QtWidgets.QVBoxLayout(prog_box)
        p_lay.setContentsMargins(8, 6, 8, 6)
        p_lay.setSpacing(4)

        ptop = QtWidgets.QHBoxLayout()
        self.lock_progress_lbl = QtWidgets.QLabel("休假已鎖定：0 / 11 位")
        self.lock_progress_lbl.setStyleSheet("font-weight:700;")
        ptop.addWidget(self.lock_progress_lbl)
        ptop.addStretch()
        btn_unall = QtWidgets.QPushButton("全部解鎖")
        btn_unall.clicked.connect(lambda: self._set_all_locks(False))
        btn_lkall = QtWidgets.QPushButton("全部鎖定")
        btn_lkall.clicked.connect(lambda: self._set_all_locks(True))
        ptop.addWidget(btn_unall)
        ptop.addWidget(btn_lkall)
        p_lay.addLayout(ptop)

        self.chips_grid_w = QtWidgets.QWidget()
        self.chips_grid = QtWidgets.QGridLayout(self.chips_grid_w)
        self.chips_grid.setContentsMargins(0, 2, 0, 2)
        self.chips_grid.setSpacing(3)
        p_lay.addWidget(self.chips_grid_w)

        legend = QtWidgets.QLabel("未鎖=灰｜鎖定無休=綠｜鎖定有假=紅")
        legend.setObjectName("MutedText")
        p_lay.addWidget(legend)

        self.optimize_btn = QtWidgets.QPushButton("🚀 一鍵啟動排班優化（可隨時試排）")
        self.optimize_btn.setObjectName("PrimaryBtn")
        self.optimize_btn.setMinimumHeight(30)
        self.optimize_btn.clicked.connect(self.on_solve_requested)
        p_lay.addWidget(self.optimize_btn)
        l_lay.addWidget(prog_box)

        # Scope radios (NO test preset buttons)
        scope_row = QtWidgets.QHBoxLayout()
        scope_row.addWidget(QtWidgets.QLabel("時段："))
        self.scope_group = QtWidgets.QButtonGroup(self)
        self.scope_radios: dict[str, QtWidgets.QRadioButton] = {}
        for val, lbl in [("ALL_DAY", "全天"), ("AM", "早"), ("PM", "午"), ("EVE", "晚"), ("CUSTOM", "自訂")]:
            rb = QtWidgets.QRadioButton(lbl)
            if val == "ALL_DAY":
                rb.setChecked(True)
            rb.toggled.connect(self._on_scope_changed)
            self.scope_group.addButton(rb)
            self.scope_radios[val] = rb
            scope_row.addWidget(rb)
        scope_row.addStretch()
        l_lay.addLayout(scope_row)

        self.custom_time_w = QtWidgets.QWidget()
        ct_lay = QtWidgets.QHBoxLayout(self.custom_time_w)
        ct_lay.setContentsMargins(0, 0, 0, 0)
        ct_lay.addWidget(QtWidgets.QLabel("自訂時間："))
        self.custom_start_edit = QtWidgets.QLineEdit("14:00")
        self.custom_start_edit.setFixedWidth(64)
        self.custom_end_edit = QtWidgets.QLineEdit("18:00")
        self.custom_end_edit.setFixedWidth(64)
        ct_lay.addWidget(self.custom_start_edit)
        ct_lay.addWidget(QtWidgets.QLabel("–"))
        ct_lay.addWidget(self.custom_end_edit)
        ct_lay.addStretch()
        self.custom_time_w.setVisible(False)
        l_lay.addWidget(self.custom_time_w)
        bot_lay.addWidget(left_scroll)

        # Col 2: Compact Mini Leave Calendar with 1px solid grid lines
        center_w = QtWidgets.QWidget()
        c_lay = QtWidgets.QVBoxLayout(center_w)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(4)
        c_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        self.leave_cal_title = QtWidgets.QLabel("📅 預約休假月曆（點選切換）")
        self.leave_cal_title.setObjectName("SectionTitle")
        c_lay.addWidget(self.leave_cal_title)

        self.locked_banner = QtWidgets.QLabel("🔒 已鎖定，切回解鎖才可修改此助理的休假日期")
        self.locked_banner.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.locked_banner.setStyleSheet(
            f"background:{COLORS['locked_bg']}; color:#C2410C; border:1px solid {COLORS['locked_border']}; "
            "font-weight:700; padding:3px 6px; border-radius:3px;"
        )
        self.locked_banner.setVisible(False)
        c_lay.addWidget(self.locked_banner)

        self.leave_grid_frame = QtWidgets.QFrame()
        self.leave_grid_frame.setStyleSheet(f"QFrame {{ background-color: {COLORS['grid_line']}; border: none; }}")
        self.leave_grid = QtWidgets.QGridLayout(self.leave_grid_frame)
        self.leave_grid.setContentsMargins(1, 1, 1, 1)
        self.leave_grid.setSpacing(1)
        c_lay.addWidget(self.leave_grid_frame, 0, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        bot_lay.addWidget(center_w)

        # Col 3: Leave List Table
        right_bot = QtWidgets.QWidget()
        rb_lay = QtWidgets.QVBoxLayout(right_bot)
        rb_lay.setContentsMargins(0, 0, 0, 0)
        rb_lay.setSpacing(4)

        lhdr = QtWidgets.QHBoxLayout()
        self.leave_list_lbl = QtWidgets.QLabel("已登記休假清單：")
        self.leave_list_lbl.setObjectName("SectionTitle")
        lhdr.addWidget(self.leave_list_lbl)
        lhdr.addStretch()
        btn_edit_lv = QtWidgets.QPushButton("✏️ 編輯")
        btn_edit_lv.clicked.connect(self._edit_selected_leave)
        btn_del_lv = QtWidgets.QPushButton("🗑 刪除")
        btn_del_lv.clicked.connect(self._delete_selected_leave)
        btn_clr_lv = QtWidgets.QPushButton("清除")
        btn_clr_lv.setStyleSheet(f"background:{COLORS['danger_soft']}; color:{COLORS['danger']};")
        btn_clr_lv.clicked.connect(self._clear_current_assistant_leaves)
        lhdr.addWidget(btn_edit_lv)
        lhdr.addWidget(btn_del_lv)
        lhdr.addWidget(btn_clr_lv)
        rb_lay.addLayout(lhdr)

        self.leave_table = QtWidgets.QTableWidget(0, 3)
        self.leave_table.setHorizontalHeaderLabels(["日期", "時段", "起訖時間"])
        self.leave_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.leave_table.verticalHeader().setVisible(False)
        self.leave_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.leave_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        rb_lay.addWidget(self.leave_table, 1)
        bot_lay.addWidget(right_bot, 1)

        self.splitter.addWidget(bot_card)
        self.splitter.setSizes([430, 340])

    # ------------------------------------------------------------------
    # Month Grid Builder (rebuilt only when year/month changes)
    # ------------------------------------------------------------------
    def _rebuild_month_grids(self, year: int, month: int) -> None:
        self._loaded_ym = (year, month)
        weeks = month_weeks_mon_sat(year, month)

        # Clear Top Doctor Grid
        clear_layout(self.doc_grid)
        self._doctor_cells.clear()
        self._doc_cell_info.clear()

        for col, wd in enumerate(WEEKDAY_HEADERS):
            lbl = QtWidgets.QLabel(wd)
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedWidth(112)
            lbl.setFixedHeight(24)
            is_sat = col == 5
            lbl.setStyleSheet(
                f"background:{'#FEE2E2' if is_sat else '#E2E8F0'}; "
                f"color:{'#B91C1C' if is_sat else COLORS['text']}; font-weight:700; border:none;"
            )
            self.doc_grid.addWidget(lbl, 0, col)

        first_valid_date = ""
        for r_idx, week in enumerate(weeks, start=1):
            for c_idx, day in enumerate(week):
                if day == 0:
                    blank = QtWidgets.QFrame()
                    blank.setFixedSize(112, 56)
                    blank.setStyleSheet("background:#F1F5F9; border:none;")
                    self.doc_grid.addWidget(blank, r_idx, c_idx)
                else:
                    date_str = f"{year:04d}-{month:02d}-{day:02d}"
                    if not first_valid_date:
                        first_valid_date = date_str
                    cell = _ClickableFrame()
                    cell.setFixedSize(112, 56)
                    cell.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                    clay = QtWidgets.QVBoxLayout(cell)
                    clay.setContentsMargins(3, 2, 3, 2)
                    clay.setSpacing(1)

                    top_r = QtWidgets.QHBoxLayout()
                    top_r.setContentsMargins(0, 0, 0, 0)
                    d_lbl = QtWidgets.QLabel(f"{month}/{day}")
                    d_lbl.setStyleSheet("font-size:8pt; border:none; background:transparent;")
                    g_lbl = QtWidgets.QLabel("")
                    g_lbl.setStyleSheet(f"font-size:7.5pt; color:{COLORS['danger']}; background:{COLORS['danger_soft']}; padding:0 2px; border:none;")
                    g_lbl.setVisible(False)
                    top_r.addWidget(d_lbl)
                    top_r.addStretch()
                    top_r.addWidget(g_lbl)
                    clay.addLayout(top_r)

                    chips_lay = QtWidgets.QGridLayout()
                    chips_lay.setContentsMargins(0, 0, 0, 0)
                    chips_lay.setSpacing(1)
                    clay.addLayout(chips_lay)
                    clay.addStretch()

                    cell.clicked.connect(lambda d=date_str: self._select_doc_date(d))
                    cell.double_clicked.connect(lambda d=date_str: self._open_day_dialog(d))
                    self.doc_grid.addWidget(cell, r_idx, c_idx)
                    self._doctor_cells[date_str] = cell
                    self._doc_cell_info[date_str] = (d_lbl, g_lbl, chips_lay)

        if not self._selected_doc_date or self._selected_doc_date not in self._doctor_cells:
            self._selected_doc_date = first_valid_date

        # Clear Bottom Leave Grid (pre-create 2 fixed labels per cell for zero-destroy updates!)
        clear_layout(self.leave_grid)
        self._leave_cells.clear()
        self._leave_cell_labels.clear()

        for col, wd in enumerate(WEEKDAY_HEADERS):
            lbl = QtWidgets.QLabel(wd)
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedWidth(66)
            lbl.setFixedHeight(22)
            is_sat = col == 5
            lbl.setStyleSheet(
                f"background:{'#FEE2E2' if is_sat else '#E2E8F0'}; "
                f"color:{'#B91C1C' if is_sat else COLORS['text']}; font-weight:700; border:none;"
            )
            self.leave_grid.addWidget(lbl, 0, col)

        for r_idx, week in enumerate(weeks, start=1):
            for c_idx, day in enumerate(week):
                if day == 0:
                    blank = QtWidgets.QFrame()
                    blank.setFixedSize(66, 36)
                    blank.setStyleSheet("background:#F1F5F9; border:none;")
                    self.leave_grid.addWidget(blank, r_idx, c_idx)
                else:
                    date_str = f"{year:04d}-{month:02d}-{day:02d}"
                    cell = _ClickableFrame()
                    cell.setFixedSize(66, 36)
                    clay = QtWidgets.QVBoxLayout(cell)
                    clay.setContentsMargins(2, 1, 2, 1)
                    clay.setSpacing(0)
                    clay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

                    d_lbl = QtWidgets.QLabel(f"{month}/{day}")
                    d_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    b_lbl = QtWidgets.QLabel("")
                    b_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    b_lbl.setVisible(False)
                    clay.addWidget(d_lbl)
                    clay.addWidget(b_lbl)

                    cell.clicked.connect(lambda d=date_str: self.toggle_leave_date(d))
                    self.leave_grid.addWidget(cell, r_idx, c_idx)
                    self._leave_cells[date_str] = cell
                    self._leave_cell_labels[date_str] = (d_lbl, b_lbl)

    # ------------------------------------------------------------------
    # Refresh & In-Place Updates
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        state = self.get_state()
        if self._loaded_ym != (state.year, state.month):
            self._rebuild_month_grids(state.year, state.month)

        self._rebuild_doctor_filter_bar()
        self._render_doctor_calendar()

        active_names = [a.name for a in state.active_assistants()]
        if not self._selected_assistant_name or self._selected_assistant_name not in active_names:
            self._selected_assistant_name = active_names[0] if active_names else ""

        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_table()

    def _rebuild_doctor_filter_bar(self) -> None:
        state = self.get_state()
        prev_checked = {k: cb.isChecked() for k, cb in self.doctor_filter_checks.items()}
        clear_layout(self.doc_filter_lay)
        self.doctor_filter_checks.clear()

        for code in state.active_doctor_codes():
            rule = state.doctor_rules[code]
            st = get_doctor_style(code, rule.color)
            cb = QtWidgets.QCheckBox(f"{code} {rule.name}")
            cb.setChecked(prev_checked.get(code, True))
            cb.setStyleSheet(
                f"QCheckBox {{ background:{st['solid_bg']}; color:{st['solid_fg']}; "
                f"font-weight:700; padding:2px 6px; border-radius:4px; border:1px solid {st['accent']}; }}"
            )
            cb.stateChanged.connect(self._render_doctor_calendar)
            self.doc_filter_lay.addWidget(cb)
            self.doctor_filter_checks[code] = cb

    def set_doctor_filter(self, code: str, enabled: bool) -> None:
        if code in self.doctor_filter_checks:
            self.doctor_filter_checks[code].setChecked(enabled)

    def _set_all_doctors(self, enabled: bool) -> None:
        for cb in self.doctor_filter_checks.values():
            cb.blockSignals(True)
            cb.setChecked(enabled)
            cb.blockSignals(False)
        self._render_doctor_calendar()

    def _select_doc_date(self, date_str: str) -> None:
        old = self._selected_doc_date
        if old == date_str:
            return
        self._selected_doc_date = date_str
        state = self.get_state()
        result = self.get_result()
        gap_dates = {g.date: 0 for g in (result.gaps if result else [])}
        for g in (result.gaps if result else []):
            gap_dates[g.date] += 1
        for d in (old, date_str):
            if d in self._doctor_cells:
                self._style_doc_cell_frame(d, state, gap_dates.get(d, 0))
        self._render_doc_side_panel()

    def _style_doc_cell_frame(self, date_str: str, state: AppState, gap_count: int) -> None:
        cell = self._doctor_cells[date_str]
        d_lbl, g_lbl, _ = self._doc_cell_info[date_str]
        is_sel = date_str == self._selected_doc_date
        has_clinics = any(c.date == date_str for c in state.active_clinics())
        is_pending = date_str in state.pending_dates and not has_clinics
        hol_name = state.holiday_dates.get(date_str, "")

        if is_sel:
            cell.setStyleSheet(f"QFrame {{ background:{COLORS['today_bg']}; border:2px solid {COLORS['primary']}; }}")
            d_color = COLORS["danger"] if hol_name else COLORS["primary"]
            d_lbl.setStyleSheet(f"font-size:8pt; font-weight:700; color:{d_color}; border:none; background:transparent;")
        elif is_pending:
            cell.setStyleSheet(f"QFrame {{ background:{COLORS['warning_soft']}; border:1px solid {COLORS['warning_border']}; }}")
            d_color = COLORS["danger"] if hol_name else "#92400E"
            d_lbl.setStyleSheet(f"font-size:8pt; font-weight:{'700' if hol_name else '400'}; color:{d_color}; border:none; background:transparent;")
        elif gap_count > 0:
            bg_col = "#FFF1F2" if hol_name else COLORS["surface"]
            cell.setStyleSheet(f"QFrame {{ background:{bg_col}; border:2px solid {COLORS['danger']}; }}")
            d_color = COLORS["danger"] if hol_name else COLORS["text"]
            d_lbl.setStyleSheet(f"font-size:8pt; font-weight:{'700' if hol_name else '400'}; color:{d_color}; border:none; background:transparent;")
        elif hol_name:
            cell.setStyleSheet("QFrame { background:#FEE2E2; border:1px solid #FCA5A5; }")
            d_lbl.setStyleSheet("font-size:8pt; font-weight:700; color:#B91C1C; border:none; background:transparent;")
        else:
            cell.setStyleSheet(f"QFrame {{ background:{COLORS['surface']}; border:none; }}")
            d_lbl.setStyleSheet(f"font-size:8pt; color:{COLORS['text']}; border:none; background:transparent;")

        if hol_name:
            cell.setToolTip(f"🎌 國定假日：{hol_name}（該週每位助理上限 {state.holiday_weekly_clinic_cap} 診）")
        else:
            cell.setToolTip("")

        if gap_count > 0:
            g_lbl.setText(f"缺{gap_count}")
            g_lbl.setVisible(True)
        elif hol_name:
            g_lbl.setText(f"🎌{hol_name[:3]}")
            g_lbl.setVisible(True)
        else:
            g_lbl.setVisible(False)

    def _render_doctor_calendar(self) -> None:
        state = self.get_state()
        result = self.get_result()

        clinics_by_date: dict[str, dict[str, set[str]]] = {}
        for c in state.active_clinics():
            clinics_by_date.setdefault(c.date, {}).setdefault(c.doctor_code, set()).add(c.period)

        gap_dates: dict[str, int] = {}
        if result is not None:
            for g in result.gaps:
                gap_dates[g.date] = gap_dates.get(g.date, 0) + 1

        visible_docs = [code for code, cb in self.doctor_filter_checks.items() if cb.isChecked()]

        for date_str in self._doctor_cells:
            self._style_doc_cell_frame(date_str, state, gap_dates.get(date_str, 0))
            _, _, chips_lay = self._doc_cell_info[date_str]
            clear_layout(chips_lay)

            doc_map = clinics_by_date.get(date_str, {})
            shown = [code for code in visible_docs if code in doc_map]
            ncols = 3 if len(shown) >= 5 else 2
            for idx, code in enumerate(shown):
                rule = state.doctor_rules.get(code)
                st = get_doctor_style(code, rule.color if rule else None)
                lbl = QtWidgets.QLabel(f"{code} {_compact_periods_label(doc_map[code])}")
                lbl.setStyleSheet(
                    f"background:{st['solid_bg']}; color:{st['solid_fg']}; font-size:7.5pt; "
                    "padding:0px 2px; border-radius:2px; border:none;"
                )
                chips_lay.addWidget(lbl, idx // ncols, idx % ncols)

        self._render_doc_side_panel()

    def _render_doc_side_panel(self) -> None:
        state = self.get_state()
        result = self.get_result()

        # Monthly count pills
        active_codes = state.active_doctor_codes()
        doc_counts: dict[str, int] = {code: 0 for code in active_codes}
        total = 0
        for c in state.active_clinics():
            total += 1
            doc_counts[c.doctor_code] = doc_counts.get(c.doctor_code, 0) + 1

        clear_layout(self.summary_lay)

        self.summary_lay.addWidget(QtWidgets.QLabel(f"<b>本月共 {total} 診：</b>"))
        for code in active_codes:
            rule = state.doctor_rules.get(code)
            st = get_doctor_style(code, rule.color if rule else None)
            p = QtWidgets.QLabel(f" {code} {doc_counts.get(code, 0)} ")
            p.setStyleSheet(f"background:{st['solid_bg']}; color:{st['solid_fg']}; font-size:8pt; font-weight:700; padding:1px 5px; border-radius:3px;")
            self.summary_lay.addWidget(p)
        self.summary_lay.addStretch()

        # Selected day clinics with 14px blank spacer between AM / PM / EVE!
        date_str = self._selected_doc_date
        if date_str:
            self.day_detail_title.setText(f"📅 {format_short_date(date_str)} 門診明細")

        clear_layout(self.detail_lay)

        day_clinics = sorted(
            [c for c in state.active_clinics() if c.date == date_str],
            key=lambda c: ({"AM": 0, "PM": 1, "EVE": 2}.get(c.period, 9), c.start_time, c.doctor_code),
        )
        if not day_clinics:
            lbl = QtWidgets.QLabel("當日目前無門診，可點右上角「✏️ 編輯／加診」新增。")
            lbl.setObjectName("MutedText")
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.detail_lay.addWidget(lbl)
            return

        gap_map = {g.task_id: g for g in (result.gaps if result else [])}
        prev_period: Optional[str] = None
        for c in day_clinics:
            if prev_period is not None and c.period != prev_period:
                spacer = QtWidgets.QWidget()
                spacer.setFixedHeight(14)
                spacer.setStyleSheet("background:transparent;")
                self.detail_lay.addWidget(spacer)
            prev_period = c.period

            doc_rule = state.doctor_rules.get(c.doctor_code)
            st = get_doctor_style(c.doctor_code, doc_rule.color if doc_rule else None)
            has_gap = c.id in gap_map
            card_bg = COLORS["danger_soft"] if has_gap else st["bg"]
            border_col = COLORS["danger"] if has_gap else st["accent"]

            row = _ClickableFrame()
            row.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            row.setStyleSheet(f"QFrame {{ background:{card_bg}; border:1px solid {border_col}; border-radius:4px; }}")
            rlay = QtWidgets.QHBoxLayout(row)
            rlay.setContentsMargins(7, 4, 7, 4)
            rlay.setSpacing(6)

            doc_rule = state.doctor_rules.get(c.doctor_code)
            doc_name = doc_rule.name if doc_rule else c.doctor_code
            pill = QtWidgets.QLabel(f" {c.doctor_code} {doc_name} ")
            pill.setStyleSheet(f"background:{st['solid_bg']}; color:{st['solid_fg']}; font-size:8pt; font-weight:700; padding:1px 5px; border-radius:3px; border:none;")
            rlay.addWidget(pill)

            p_lbl = QtWidgets.QLabel(f"{PERIOD_LABELS.get(c.period, c.period)} {c.start_time}–{c.end_time}")
            p_lbl.setStyleSheet(f"color:{st['fg']}; font-weight:700; border:none; background:transparent;")
            rlay.addWidget(p_lbl)

            assigned = result.clinic_assignments.get(c.id, []) if result else []
            lock_set = set(c.locked_assistants)
            if assigned:
                asst_txt = "、".join(f"🔒{n}" if n in lock_set else n for n in assigned)
            elif c.locked_assistants:
                asst_txt = "🔒" + "、".join(c.locked_assistants)
            else:
                asst_txt = f"需求 {c.min_staff + c.extra_support} 人（尚未排班）"

            a_lbl = QtWidgets.QLabel(asst_txt)
            a_lbl.setStyleSheet("border:none; background:transparent;")
            rlay.addWidget(a_lbl, 1)

            if has_gap:
                g_lbl = QtWidgets.QLabel(f"⚠ {gap_map[c.id].summary}")
                g_lbl.setStyleSheet(f"background:{COLORS['danger']}; color:#FFFFFF; font-size:8pt; font-weight:700; padding:1px 5px; border-radius:3px; border:none;")
                rlay.addWidget(g_lbl)

            row.clicked.connect(lambda cl=c: self._open_single_clinic_editor(cl))
            self.detail_lay.addWidget(row)

    # ------------------------------------------------------------------
    # Assistant Controls & Leave Calendar (Zero Top-Calendar Refresh!)
    # ------------------------------------------------------------------
    def _notify_leave_changed(self) -> None:
        if self.on_leave_changed is not None:
            self.on_leave_changed()
        else:
            self.on_state_changed(False)

    def select_assistant(self, name: str) -> None:
        state = self.get_state()
        if name in state.assistants:
            self._selected_assistant_name = name
            self._refresh_assistant_controls()
            self._render_leave_calendar()
            self._refresh_leave_table()

    def _on_assistant_selected(self, idx: int) -> None:
        if idx < 0:
            return
        name = self.assistant_cb.itemData(idx)
        if name:
            self.select_assistant(name)

    def _refresh_assistant_controls(self) -> None:
        state = self.get_state()
        active_list = state.active_assistants()
        active_names = [a.name for a in active_list]

        self.assistant_cb.blockSignals(True)
        self.assistant_cb.clear()
        for a in active_list:
            self.assistant_cb.addItem(f"{'🔒' if a.leave_locked else '🔓'} {a.name}", a.name)
        if self._selected_assistant_name in active_names:
            self.assistant_cb.setCurrentIndex(active_names.index(self._selected_assistant_name))
        self.assistant_cb.blockSignals(False)

        with_leave = {u.assistant_name for u in state.unavailabilities}
        cur = state.assistants.get(self._selected_assistant_name)
        if cur is not None:
            self.lock_switch.blockSignals(True)
            self.lock_switch.setChecked(cur.leave_locked)
            self.lock_switch.set_on_color(COLORS["danger"] if cur.name in with_leave else COLORS["success"])
            self.lock_switch.blockSignals(False)
            self.leave_cal_title.setText(f"📅 {cur.name} — {state.month} 月預約休假月曆（點選切換）")
            self.locked_banner.setVisible(cur.leave_locked)

        locked_cnt = sum(1 for a in active_list if a.leave_locked)
        total_cnt = len(active_list)
        self.lock_progress_lbl.setText(f"休假已鎖定：{locked_cnt} / {total_cnt} 位")

        if total_cnt > 0 and locked_cnt == total_cnt:
            self.optimize_btn.setText("🚀 全員已鎖定！一鍵啟動排班優化")
            self.optimize_btn.setObjectName("SuccessBtn")
        else:
            self.optimize_btn.setText("🚀 一鍵啟動排班優化（可隨時試排）")
            self.optimize_btn.setObjectName("PrimaryBtn")
        self.optimize_btn.style().unpolish(self.optimize_btn)
        self.optimize_btn.style().polish(self.optimize_btn)

        # In-place 3-state chip updates (or build once if active set changed)
        if set(self._assistant_chips.keys()) != set(active_names):
            clear_layout(self.chips_grid)
            self._assistant_chips.clear()
            for idx, a in enumerate(active_list):
                btn = QtWidgets.QPushButton()
                btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _c=False, n=a.name: self.select_assistant(n))
                self.chips_grid.addWidget(btn, idx // 6, idx % 6)
                self._assistant_chips[a.name] = btn

        for a in active_list:
            btn = self._assistant_chips[a.name]
            is_sel = a.name == self._selected_assistant_name
            if not a.leave_locked:
                bg, fg, bdr = "#E5E7EB", "#64748B", "#CBD5E1"
            elif a.name in with_leave:
                bg, fg, bdr = "#FEE2E2", "#DC2626", "#EF4444"
            else:
                bg, fg, bdr = "#D1FAE5", "#047857", "#10B981"
            border_css = f"2px solid {COLORS['primary']}" if is_sel else f"1px solid {bdr}"
            btn.setText(f"{'🔒' if a.leave_locked else '🔓'}{a.name}")
            btn.setStyleSheet(
                f"QPushButton {{ background:{bg}; color:{fg}; border:{border_css}; "
                "font-size:8pt; font-weight:700; padding:2px 3px; border-radius:3px; }}"
            )

    def _on_lock_switch_toggled(self, checked: bool) -> None:
        state = self.get_state()
        if state.finalized:
            self._refresh_assistant_controls()
            return
        asst = state.assistants.get(self._selected_assistant_name)
        if asst is None:
            return
        asst.leave_locked = bool(checked)
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._notify_leave_changed()

    def _set_all_locks(self, locked: bool) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法調整休假鎖定。")
            return
        for a in state.active_assistants():
            a.leave_locked = bool(locked)
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._notify_leave_changed()

    def _on_scope_changed(self) -> None:
        self.custom_time_w.setVisible(self._current_scope() == "CUSTOM")

    def _current_scope(self) -> str:
        for val, rb in self.scope_radios.items():
            if rb.isChecked():
                return val
        return "ALL_DAY"

    def _scope_times(self, scope: str) -> tuple[str, str]:
        if scope == "ALL_DAY":
            return ("00:00", "23:59")
        if scope in DEFAULT_PERIOD_TIMES:
            return DEFAULT_PERIOD_TIMES[scope]
        s = self.custom_start_edit.text().strip()
        e = self.custom_end_edit.text().strip()
        if hhmm_to_min(e) <= hhmm_to_min(s):
            raise ValueError("結束時間必須晚於開始時間")
        return (s, e)

    def toggle_leave_date(self, date_str: str) -> bool:
        """Toggle leave on one date; updates ONLY that cell + chips + table (zero top-calendar refresh!)."""
        state = self.get_state()
        if state.finalized:
            return False
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst is None or asst.leave_locked:
            return False

        scope = self._current_scope()
        existing = [u for u in state.unavailabilities if u.assistant_name == name and u.date == date_str]
        if existing:
            same = [u for u in existing if u.scope == scope]
            if same or scope == "ALL_DAY":
                state.unavailabilities = [
                    u for u in state.unavailabilities if not (u.assistant_name == name and u.date == date_str)
                ]
            else:
                try:
                    st_t, en_t = self._scope_times(scope)
                except Exception as exc:
                    QtWidgets.QMessageBox.critical(self, "自訂時間錯誤", str(exc))
                    return False
                state.unavailabilities = [
                    u for u in state.unavailabilities
                    if not (u.assistant_name == name and u.date == date_str and u.scope == "ALL_DAY")
                ]
                state.unavailabilities.append(
                    Unavailability(
                        id=f"u_{uuid.uuid4().hex[:8]}",
                        assistant_name=name,
                        date=date_str,
                        scope=scope,
                        start_time=st_t,
                        end_time=en_t,
                        is_test_preset=False,
                        note="月曆點選預約",
                    )
                )
        else:
            try:
                st_t, en_t = self._scope_times(scope)
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, "自訂時間錯誤", str(exc))
                return False
            state.unavailabilities.append(
                Unavailability(
                    id=f"u_{uuid.uuid4().hex[:8]}",
                    assistant_name=name,
                    date=date_str,
                    scope=scope,
                    start_time=st_t,
                    end_time=en_t,
                    is_test_preset=False,
                    note="月曆點選預約",
                )
            )

        day_leaves = [u for u in state.unavailabilities if u.assistant_name == name and u.date == date_str]
        self._render_single_leave_cell(date_str, day_leaves, bool(asst.leave_locked))
        self._refresh_assistant_controls()
        self._refresh_leave_table()
        self._notify_leave_changed()
        return True

    def _render_single_leave_cell(self, date_str: str, day_leaves: list[Unavailability], is_locked: bool) -> None:
        cell = self._leave_cells.get(date_str)
        if cell is None:
            return
        state = self.get_state()
        hol_name = state.holiday_dates.get(date_str, "")
        d_lbl, b_lbl = self._leave_cell_labels[date_str]
        cell.setCursor(QtCore.Qt.CursorShape.ArrowCursor if is_locked else QtCore.Qt.CursorShape.PointingHandCursor)
        if hol_name:
            cell.setToolTip(f"🎌 國定假日：{hol_name}（該週上限 {state.holiday_weekly_clinic_cap} 診）")
        else:
            cell.setToolTip("")

        if day_leaves:
            st = LEAVE_SCOPE_STYLES.get(day_leaves[0].scope, LEAVE_SCOPE_STYLES["ALL_DAY"])
            bg = "#FEE2E2" if is_locked else st["bg"]
            fg = "#991B1B" if is_locked else st["fg"]
            bdr = "#DC2626" if hol_name else ("#FCA5A5" if is_locked else st["border"])
            labels = [LEAVE_SCOPE_STYLES.get(u.scope, {"badge": u.scope})["badge"] for u in day_leaves]
            cell.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid {bdr}; }}")
            d_fg = "#DC2626" if hol_name else fg
            d_lbl.setStyleSheet(f"color:{d_fg}; font-size:8pt; font-weight:700; border:none; background:transparent;")
            prefix = f"🎌" if hol_name else ""
            b_lbl.setText(f"{prefix}✓{'+'.join(labels)}")
            b_lbl.setStyleSheet(f"color:{fg}; font-size:7.5pt; font-weight:700; border:none; background:transparent;")
            b_lbl.setVisible(True)
        elif hol_name:
            bg = "#FEE2E2" if not is_locked else "#FFF1F2"
            cell.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid #FCA5A5; }}")
            d_lbl.setStyleSheet("color:#B91C1C; font-size:8.5pt; font-weight:700; border:none; background:transparent;")
            b_lbl.setText(f"🎌{hol_name[:3]}")
            b_lbl.setStyleSheet("color:#DC2626; font-size:7pt; font-weight:700; border:none; background:transparent;")
            b_lbl.setVisible(True)
        else:
            bg = "#F8FAFC" if is_locked else COLORS["surface"]
            fg = COLORS["text_subtle"] if is_locked else COLORS["text"]
            cell.setStyleSheet(f"QFrame {{ background:{bg}; border:none; }}")
            d_lbl.setStyleSheet(f"color:{fg}; font-size:8.5pt; border:none; background:transparent;")
            b_lbl.setVisible(False)

    def _render_leave_calendar(self) -> None:
        state = self.get_state()
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        is_locked = bool(asst.leave_locked) if asst else False
        by_date: dict[str, list[Unavailability]] = {}
        for u in state.unavailabilities:
            if u.assistant_name == name:
                by_date.setdefault(u.date, []).append(u)
        for date_str in self._leave_cells:
            self._render_single_leave_cell(date_str, by_date.get(date_str, []), is_locked)

    def _refresh_leave_table(self) -> None:
        state = self.get_state()
        name = self._selected_assistant_name
        items = sorted(
            [u for u in state.unavailabilities if u.assistant_name == name],
            key=lambda u: (u.date, u.start_time),
        )
        self.leave_list_lbl.setText(f"{name} 已登記休假（共 {len(items)} 筆）")
        self.leave_table.setRowCount(len(items))
        for r, u in enumerate(items):
            sc = LEAVE_SCOPE_STYLES.get(u.scope, {"short": u.scope})["short"]
            t_txt = "全天" if u.scope == "ALL_DAY" else f"{u.start_time}–{u.end_time}"
            it0 = QtWidgets.QTableWidgetItem(format_short_date(u.date))
            it0.setData(QtCore.Qt.ItemDataRole.UserRole, u.id)
            it0.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            it1 = QtWidgets.QTableWidgetItem(sc)
            it1.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            it2 = QtWidgets.QTableWidgetItem(t_txt)
            it2.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.leave_table.setItem(r, 0, it0)
            self.leave_table.setItem(r, 1, it1)
            self.leave_table.setItem(r, 2, it2)

    def _selected_leave_id(self) -> Optional[str]:
        row = self.leave_table.currentRow()
        if row < 0:
            return None
        it = self.leave_table.item(row, 0)
        return it.data(QtCore.Qt.ItemDataRole.UserRole) if it else None

    def _clear_current_assistant_leaves(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法清除請假。")
            return
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst and asst.leave_locked:
            QtWidgets.QMessageBox.information(self, "已鎖定", f"{name} 的休假已鎖定，請先解鎖。")
            return
        state.unavailabilities = [u for u in state.unavailabilities if u.assistant_name != name]
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_table()
        self._notify_leave_changed()

    def _delete_selected_leave(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法刪除請假。")
            return
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst and asst.leave_locked:
            QtWidgets.QMessageBox.information(self, "已鎖定", f"{name} 的休假已鎖定，請先解鎖。")
            return
        lid = self._selected_leave_id()
        if not lid:
            return
        state.unavailabilities = [u for u in state.unavailabilities if u.id != lid]
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_table()
        self._notify_leave_changed()

    def _edit_selected_leave(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法修改請假。")
            return
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst and asst.leave_locked:
            QtWidgets.QMessageBox.information(self, "已鎖定", f"{name} 的休假已鎖定，請先解鎖。")
            return
        lid = self._selected_leave_id()
        target = next((u for u in state.unavailabilities if u.id == lid), None) if lid else None
        if target is None:
            return

        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(f"編輯休假 — {name} {format_short_date(target.date)}")
        dlg.resize(340, 170)
        lay = QtWidgets.QVBoxLayout(dlg)
        sc_cb = QtWidgets.QComboBox()
        sc_cb.addItems(["ALL_DAY", "AM", "PM", "EVE", "CUSTOM"])
        sc_cb.setCurrentText(target.scope)
        s_ed = QtWidgets.QLineEdit(target.start_time)
        e_ed = QtWidgets.QLineEdit(target.end_time)

        def on_sc():
            sc = sc_cb.currentText()
            if sc == "ALL_DAY":
                s_ed.setText("00:00")
                e_ed.setText("23:59")
            elif sc in DEFAULT_PERIOD_TIMES:
                s_ed.setText(DEFAULT_PERIOD_TIMES[sc][0])
                e_ed.setText(DEFAULT_PERIOD_TIMES[sc][1])

        sc_cb.currentIndexChanged.connect(on_sc)
        form = QtWidgets.QFormLayout()
        form.addRow("時段：", sc_cb)
        t_row = QtWidgets.QHBoxLayout()
        t_row.addWidget(s_ed)
        t_row.addWidget(QtWidgets.QLabel("–"))
        t_row.addWidget(e_ed)
        form.addRow("時間：", t_row)
        lay.addLayout(form)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        cancel = QtWidgets.QPushButton("取消")
        cancel.clicked.connect(dlg.reject)
        ok = QtWidgets.QPushButton("儲存")
        ok.setObjectName("PrimaryBtn")

        opened_ym = (state.year, state.month)
        opened_uid = target.id

        def save():
            cur_state = self.get_state()
            if cur_state is not state or (cur_state.year, cur_state.month) != opened_ym:
                dlg.reject()
                return
            if cur_state.finalized:
                show_finalized_locked_info(dlg, "已定案鎖死", "本月班表已於對話框開啟期間定案鎖死，無法儲存請假修改。")
                dlg.reject()
                return
            cur_asst = cur_state.assistants.get(name)
            if cur_asst and cur_asst.leave_locked:
                if popups_enabled(self):
                    QtWidgets.QMessageBox.information(dlg, "已鎖定", f"{name} 的休假已鎖定，請先解鎖。")
                dlg.reject()
                return
            live_target = next((u for u in cur_state.unavailabilities if u.id == opened_uid), None)
            if live_target is None:
                dlg.reject()
                return
            try:
                if hhmm_to_min(e_ed.text().strip()) <= hhmm_to_min(s_ed.text().strip()):
                    raise ValueError("結束時間需晚於開始時間")
            except Exception as exc:
                if popups_enabled(self):
                    QtWidgets.QMessageBox.critical(dlg, "時間錯誤", str(exc))
                return
            live_target.scope = sc_cb.currentText()
            live_target.start_time = s_ed.text().strip()
            live_target.end_time = e_ed.text().strip()
            dlg.accept()
            self._refresh_assistant_controls()
            self._render_leave_calendar()
            self._refresh_leave_table()
            self._notify_leave_changed()

        ok.clicked.connect(save)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)
        dlg.exec()

    # ------------------------------------------------------------------
    # Clinic Dialog Openers
    # ------------------------------------------------------------------
    def _open_day_dialog(self, date_str: str) -> None:
        if not date_str:
            return
        DayClinicsDialog(self, date_str, self.get_state(), self.get_result(), self.on_state_changed).exec()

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
            default_date=self._selected_doc_date or None,
        ).exec()
