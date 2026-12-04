"""Main PySide6 (Qt 6) Desktop Application Window."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path
import shutil
import sys
import threading
from typing import Callable, Optional, Union

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler import __version__
from dental_scheduler.exporter import export_schedule_to_excel
from dental_scheduler.models import (
    AppState,
    HARD_DAILY_MAX_HOURS,
    HARD_WEEKLY_MAX_HOURS,
    MONTH,
    YEAR,
    add_months,
    auto_finalize_past_months,
    check_result_freshness,
    compute_carryover_from_state,
    compute_external_fingerprint,
    compute_state_fingerprint,
    create_demo_state,
    create_month_state_from_template,
    describe_modifications,
    finalize_month_state,
    is_holiday_calendar_supported,
    list_saved_months,
    load_state,
    save_state,
    state_path_for_month,
)
from dental_scheduler.solver import ScheduleResult, solve_schedule
from .calendar_tab import CalendarTab
from .dialogs import CreateFutureMonthsDialog, HolidayManagerDialog, ResetConfirmDialog
from .doctor_maint_tab import DoctorMaintenanceTab
from .gaps_tab import GapsTab
from .history_tab import HistoryTab
from .print_preview import PrintPreviewDialog
from .schedule_tab import ScheduleTab
from .settings_tab import SettingsTab
from .theme import COLORS, app_data_dir, app_export_dir, app_icon_path, build_app_stylesheet


class _SolveWorker(QtCore.QObject):
    """Background worker running CP-SAT solver off the GUI main thread."""

    finished = QtCore.Signal(int, int, str, object, object)
    failed = QtCore.Signal(int, int, str)

    def __init__(
        self,
        year: int,
        month: int,
        input_fp: str,
        state_snapshot: AppState,
        prev_snapshot: Optional[ScheduleResult],
        time_limit_sec: float,
        adjacent_states: Optional[list[AppState]] = None,
        cancel_event: Optional[threading.Event] = None,
    ):
        super().__init__()
        self.year = year
        self.month = month
        self.input_fp = input_fp
        self.state_snapshot = state_snapshot
        self.prev_snapshot = prev_snapshot
        self.time_limit_sec = time_limit_sec
        self.adjacent_states = adjacent_states
        self.cancel_event = cancel_event

    @QtCore.Slot()
    def run(self) -> None:
        try:
            res = solve_schedule(
                self.state_snapshot,
                time_limit_sec=self.time_limit_sec,
                previous_result=self.prev_snapshot,
                adjacent_states=self.adjacent_states,
                should_stop=(self.cancel_event.is_set if self.cancel_event else None),
            )
            self.finished.emit(self.year, self.month, self.input_fp, res, self.prev_snapshot)
        except Exception as exc:
            self.failed.emit(self.year, self.month, str(exc))


class MainWindow(QtWidgets.QMainWindow):
    """Cross-platform native Qt 6 Desktop Main Window with Multi-Month & Lazy Tab Refresh."""

    def __init__(
        self,
        state_dir: Optional[Union[str, Path]] = None,
        auto_solve_on_empty: bool = False,
        show_error_popup: bool = True,
    ):
        super().__init__()
        self.state_dir = Path(state_dir) if state_dir is not None else app_data_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.show_error_popup = show_error_popup

        self._corrupt_file_guard: Optional[Path] = None
        self._last_load_error: Optional[tuple[Path, str]] = None
        self._last_save_error: Optional[str] = None
        self._is_solving: bool = False
        self._solve_thread: Optional[QtCore.QThread] = None
        self._solve_worker: Optional[_SolveWorker] = None
        self._solve_done_callbacks: list[Callable[[Optional[ScheduleResult]], None]] = []
        self._solve_show_popup: bool = False
        self._last_async_error: Optional[str] = None
        self._cancel_solve_event: threading.Event = threading.Event()
        self._closing_pending: bool = False

        self.current_year: int = YEAR
        self.current_month: int = MONTH
        auto_finalize_past_months(self.state_dir)
        self.state: AppState = self._load_or_init_month(self.current_year, self.current_month)
        self.result: Optional[ScheduleResult] = self._deserialize_result(self.state.last_result)
        self.prev_result: Optional[ScheduleResult] = self._deserialize_result(self.state.prev_result)

        self._dirty_tabs: set[int] = set()
        self._zoom_scale: float = 1.0

        icon_path = app_icon_path()
        if icon_path.exists():
            self.setWindowIcon(QtGui.QIcon(str(icon_path)))

        self._build_ui()
        self._apply_initial_geometry()
        self._bind_shortcuts()
        self.refresh_all()

        if self._last_load_error is not None and self.show_error_popup:
            err_path, err_msg = self._last_load_error
            QtWidgets.QMessageBox.critical(
                self,
                "讀取排班資料失敗（已保留原檔）",
                f"檔案「{err_path}」讀取失敗：\n{err_msg}\n\n"
                "系統已保留原始檔案不覆蓋，請修復檔案或點擊上方「備份原檔並重建」。",
            )

        if auto_solve_on_empty and self._corrupt_file_guard is None and self.result is None and self.state.active_clinics():
            self.run_solve(show_popup=False)

    def _apply_initial_geometry(self) -> None:
        screen = QtGui.QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(1440, max(980, int(avail.width() * 0.90)))
            h = min(900, max(640, int(avail.height() * 0.88)))
            self.resize(w, h)
            self.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)
        else:
            self.resize(1360, 840)

    def _bind_shortcuts(self) -> None:
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+="), self, activated=lambda: self.step_zoom(0.10))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl++"), self, activated=lambda: self.step_zoom(0.10))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+-"), self, activated=lambda: self.step_zoom(-0.10))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+0"), self, activated=lambda: self.set_zoom_scale(1.0))

    @staticmethod
    def _deserialize_result(data: Optional[dict]) -> Optional[ScheduleResult]:
        if not data:
            return None
        try:
            return ScheduleResult.from_dict(data)
        except Exception:
            return None

    def _current_state_path(self) -> Path:
        return state_path_for_month(self.state_dir, self.current_year, self.current_month)

    def _load_or_init_month(self, year: int, month: int) -> AppState:
        p = state_path_for_month(self.state_dir, year, month)
        self._corrupt_file_guard = None
        self._last_load_error = None
        if p.exists():
            try:
                return load_state(str(p))
            except Exception as exc:
                # Never overwrite an existing unreadable/corrupt file!
                self._corrupt_file_guard = p
                self._last_load_error = (p, str(exc))
                if year == YEAR and month == MONTH:
                    return create_demo_state()
                base_st = getattr(self, "state", None) or create_demo_state()
                return create_month_state_from_template(base_st, year, month, copy_weekday_pattern=False)
        if year == YEAR and month == MONTH:
            st = create_demo_state()
        else:
            st = create_month_state_from_template(self.state, year, month, copy_weekday_pattern=False)
        save_state(st, str(p))
        return st

    def save_current_state(self) -> bool:
        target_path = self._current_state_path()
        if self._corrupt_file_guard is not None and self._corrupt_file_guard == target_path:
            self._last_save_error = f"原檔「{target_path.name}」尚未復原或備份重建，已阻止自動寫入以防覆蓋。"
            self._refresh_error_banner()
            return False
        try:
            save_state(self.state, str(target_path))
            self._last_save_error = None
            self._refresh_error_banner()
            return True
        except Exception as exc:
            self._last_save_error = f"儲存至「{target_path}」失敗：{exc}"
            self._refresh_error_banner()
            if self.show_error_popup:
                QtWidgets.QMessageBox.warning(self, "儲存失敗", self._last_save_error)
            return False

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root_lay = QtWidgets.QVBoxLayout(central)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # ---- Top Dark Header Bar ----
        hdr = QtWidgets.QFrame()
        hdr.setObjectName("HeaderBar")
        h_lay = QtWidgets.QHBoxLayout(hdr)
        h_lay.setContentsMargins(12, 7, 12, 7)
        h_lay.setSpacing(6)

        self.title_lbl = QtWidgets.QLabel("")
        self.title_lbl.setObjectName("HeaderTitle")
        self.title_lbl.setMinimumWidth(0)
        h_lay.addWidget(self.title_lbl)

        self.demo_pill = QtWidgets.QLabel("試排資料（預設能力／時間／工時）")
        self.demo_pill.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8.5pt; font-weight:700; padding:3px 7px; border-radius:4px;"
        )
        h_lay.addWidget(self.demo_pill)
        h_lay.addStretch(1)

        self.btn_solve = QtWidgets.QPushButton("⚡ 自動排班")
        self.btn_solve.setObjectName("SuccessBtn")
        self.btn_solve.clicked.connect(lambda: self.start_solve_async(show_popup=True))

        btn_gaps = QtWidgets.QPushButton("🚨 查看缺口")
        btn_gaps.setObjectName("DangerBtn")
        btn_gaps.clicked.connect(self.open_gaps_tab)

        btn_print = QtWidgets.QPushButton("🖨️ 預覽列印")
        btn_print.setObjectName("PrimaryBtn")
        btn_print.clicked.connect(self.open_print_preview)

        btn_excel = QtWidgets.QPushButton("📊 匯出 Excel")
        btn_excel.setObjectName("PrimaryBtn")
        btn_excel.clicked.connect(self.export_excel)

        for b in (self.btn_solve, btn_gaps, btn_print, btn_excel):
            h_lay.addWidget(b)
        root_lay.addWidget(hdr)

        # ---- Status Strip (2 compact rows to prevent horizontal overflow at 120% zoom) ----
        strip = QtWidgets.QFrame()
        strip.setObjectName("StatusStrip")
        s_outer = QtWidgets.QVBoxLayout(strip)
        s_outer.setContentsMargins(12, 4, 12, 4)
        s_outer.setSpacing(4)

        s_lay = QtWidgets.QHBoxLayout()
        s_lay.setSpacing(8)
        s_lay.addWidget(QtWidgets.QLabel("📅 月份："))
        self.month_cb = QtWidgets.QComboBox()
        self.month_cb.setMinimumWidth(116)
        self.month_cb.currentIndexChanged.connect(self._on_month_combo_changed)
        s_lay.addWidget(self.month_cb)

        add_m_btn = QtWidgets.QPushButton("＋ 預建月份")
        add_m_btn.clicked.connect(self.open_create_future_months_dialog)
        s_lay.addWidget(add_m_btn)

        self.holiday_btn = QtWidgets.QPushButton("🎌 國定假日")
        self.holiday_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.holiday_btn.clicked.connect(self.open_holiday_manager)
        s_lay.addWidget(self.holiday_btn)

        self.clinics_badge = QtWidgets.QLabel("136 診已載入")
        self.clinics_badge.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-weight:700; padding:2px 8px; border-radius:4px;"
        )
        s_lay.addWidget(self.clinics_badge)

        s_lay.addStretch(1)
        s_lay.addWidget(QtWidgets.QLabel("介面比例："))
        self.zoom_cb = QtWidgets.QComboBox()
        for val, lbl in [(0.90, "90%"), (1.00, "100%"), (1.10, "110%"), (1.20, "120%")]:
            self.zoom_cb.addItem(lbl, val)
        self.zoom_cb.setCurrentIndex(1)
        self.zoom_cb.currentIndexChanged.connect(self._on_zoom_changed)
        s_lay.addWidget(self.zoom_cb)
        s_outer.addLayout(s_lay)

        s_row2 = QtWidgets.QHBoxLayout()
        s_row2.setSpacing(8)
        self.optimality_badge = QtWidgets.QLabel("尚未排班")
        self.optimality_badge.setStyleSheet(
            f"background:#E2E8F0; color:{COLORS['text_muted']}; font-weight:700; padding:2px 8px; border-radius:4px;"
        )
        self.optimality_badge.setMinimumWidth(0)
        s_row2.addWidget(self.optimality_badge)

        self.summary_badge = QtWidgets.QLabel("")
        self.summary_badge.setStyleSheet("font-weight:700;")
        self.summary_badge.setMinimumWidth(0)
        s_row2.addWidget(self.summary_badge, 1)

        self.diff_status_lbl = QtWidgets.QLabel("")
        self.diff_status_lbl.setStyleSheet(f"color:{COLORS['purple']}; font-weight:700;")
        self.diff_status_lbl.setMinimumWidth(0)
        s_row2.addWidget(self.diff_status_lbl)
        s_outer.addLayout(s_row2)

        root_lay.addWidget(strip)

        # ---- Persistent Load/Save Error Banner (shown only on error) ----
        self.error_banner = QtWidgets.QFrame()
        self.error_banner.setStyleSheet(
            f"QFrame {{ background:{COLORS['danger_soft']}; border-bottom:1px solid {COLORS['danger']}; }}"
        )
        eb_lay = QtWidgets.QHBoxLayout(self.error_banner)
        eb_lay.setContentsMargins(14, 6, 14, 6)
        eb_lay.setSpacing(8)
        self.error_banner_lbl = QtWidgets.QLabel("")
        self.error_banner_lbl.setWordWrap(True)
        self.error_banner_lbl.setStyleSheet(f"color:#991B1B; font-weight:700; border:none; background:transparent;")
        eb_lay.addWidget(self.error_banner_lbl, 1)

        self.btn_retry_load = QtWidgets.QPushButton("🔄 重新讀取")
        self.btn_retry_load.clicked.connect(self._retry_load_current_month)
        eb_lay.addWidget(self.btn_retry_load)

        self.btn_backup_rebuild = QtWidgets.QPushButton("📦 備份原檔並重建")
        self.btn_backup_rebuild.setObjectName("DangerBtn")
        self.btn_backup_rebuild.clicked.connect(self._backup_and_rebuild_current_month)
        eb_lay.addWidget(self.btn_backup_rebuild)

        self.error_banner.setVisible(False)
        root_lay.addWidget(self.error_banner)

        # ---- Finalized (Locked Historical Month) Banner ----
        self.finalized_banner = QtWidgets.QFrame()
        self.finalized_banner.setStyleSheet(
            f"QFrame {{ background:{COLORS['purple_soft']}; border-bottom:1px solid {COLORS['purple']}; }}"
        )
        fb_lay = QtWidgets.QHBoxLayout(self.finalized_banner)
        fb_lay.setContentsMargins(14, 5, 14, 5)
        fb_lay.setSpacing(8)
        self.finalized_banner_lbl = QtWidgets.QLabel("")
        self.finalized_banner_lbl.setStyleSheet(
            f"color:#4C1D95; font-weight:700; border:none; background:transparent;"
        )
        fb_lay.addWidget(self.finalized_banner_lbl, 1)
        unlock_month_btn = QtWidgets.QPushButton("🔓 解鎖此月（允許修改）")
        unlock_month_btn.clicked.connect(self._unlock_current_month_prompt)
        fb_lay.addWidget(unlock_month_btn)
        self.finalized_banner.setVisible(False)
        root_lay.addWidget(self.finalized_banner)

        # ---- Unsupported / Unconfirmed Future Year Holiday Warning Banner ----
        self.holiday_warn_banner = QtWidgets.QFrame()
        self.holiday_warn_banner.setStyleSheet(
            f"QFrame {{ background:{COLORS['warning_soft']}; border-bottom:1px solid {COLORS['warning_border']}; }}"
        )
        hwb_lay = QtWidgets.QHBoxLayout(self.holiday_warn_banner)
        hwb_lay.setContentsMargins(12, 4, 12, 4)
        hwb_lay.setSpacing(8)
        self.holiday_warn_lbl = QtWidgets.QLabel("")
        self.holiday_warn_lbl.setWordWrap(True)
        self.holiday_warn_lbl.setStyleSheet("color:#92400E; font-weight:700; border:none; background:transparent;")
        hwb_lay.addWidget(self.holiday_warn_lbl, 1)
        btn_set_hol = QtWidgets.QPushButton("🎌 立即設定本月假日")
        btn_set_hol.clicked.connect(self.open_holiday_manager)
        hwb_lay.addWidget(btn_set_hol)
        self.holiday_warn_banner.setVisible(False)
        root_lay.addWidget(self.holiday_warn_banner)

        # ---- 6 Native Qt Tabs ----
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.calendar_tab = CalendarTab(
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            on_state_changed=self._on_state_changed,
            on_solve_requested=lambda: self.run_solve(show_popup=False),
            on_leave_changed=self._on_leave_state_changed,
        )
        self.doctor_maint_tab = DoctorMaintenanceTab(
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            get_saved_months=lambda: list_saved_months(self.state_dir),
            on_switch_month=self.switch_month,
            on_open_create_months=self.open_create_future_months_dialog,
            on_clinics_changed=self._on_maint_clinics_changed,
            on_open_day_changed=self._on_state_changed,
        )
        self.schedule_tab = ScheduleTab(
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            on_state_changed=self._on_state_changed,
            on_print_preview=self.open_print_preview,
        )
        self.gaps_tab = GapsTab(
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            on_unlock_conflict=self._unlock_conflict,
            on_apply_candidate=self._apply_candidate_action,
            on_solve_requested=lambda: self.run_solve(show_popup=False),
        )
        self.settings_tab = SettingsTab(
            get_state=lambda: self.state,
            on_state_changed=self._on_state_changed,
        )
        self.history_tab = HistoryTab(
            get_state_dir=lambda: self.state_dir,
            get_current_ym=lambda: (self.current_year, self.current_month),
            on_finalize_and_next_month=lambda: self.finalize_current_and_advance_next_month(confirm=True),
            on_set_month_finalized=self.set_month_finalized,
            on_switch_month=self.switch_month,
        )

        self.tabs.addTab(self.calendar_tab, "📅 月曆與預約請假")
        self.tabs.addTab(self.doctor_maint_tab, "🗓️ 醫師門診維護")
        self.tabs.addTab(self.schedule_tab, "📋 週班表與檢視")
        self.tabs.addTab(self.gaps_tab, "🚨 缺口與加班協調")
        self.tabs.addTab(self.settings_tab, "⚙️ 規則與人員設定")
        self.tabs.addTab(self.history_tab, "📚 歷史與年度統計")

        wrap = QtWidgets.QWidget()
        wlay = QtWidgets.QVBoxLayout(wrap)
        wlay.setContentsMargins(6, 6, 6, 6)
        wlay.addWidget(self.tabs)
        root_lay.addWidget(wrap, 1)

    # ------------------------------------------------------------------
    # Zoom & Lazy Tab Refresh
    # ------------------------------------------------------------------
    def set_zoom_scale(self, scale: float) -> None:
        self._zoom_scale = max(0.85, min(1.25, round(float(scale), 2)))
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_app_stylesheet(self._zoom_scale))
        self.calendar_tab.lock_switch.set_scale(self._zoom_scale)
        self.zoom_cb.blockSignals(True)
        idx = self.zoom_cb.findData(self._zoom_scale)
        if idx >= 0:
            self.zoom_cb.setCurrentIndex(idx)
        self.zoom_cb.blockSignals(False)

    def step_zoom(self, delta: float) -> None:
        self.set_zoom_scale(self._zoom_scale + delta)

    def _on_zoom_changed(self, idx: int) -> None:
        val = self.zoom_cb.itemData(idx)
        if val is not None:
            self.set_zoom_scale(float(val))

    def _on_state_changed(self, should_resolve: bool = False) -> None:
        self.save_current_state()
        if should_resolve:
            self.run_solve(show_popup=False)
        else:
            self.refresh_all()

    def _on_leave_state_changed(self) -> None:
        """Persist leave/lock edits without refreshing Top Doctor Calendar or hidden tabs."""
        self.save_current_state()
        self._update_status_badges()
        self._dirty_tabs.update({2, 3, 4, 5})

    def _on_maint_clinics_changed(self) -> None:
        """Persist doctor maintenance edits immediately without flickering hidden tabs."""
        self.save_current_state()
        self._update_status_badges()
        self._dirty_tabs.update({0, 2, 3, 4, 5})

    def _adjacent_month_states(
        self,
        year: Optional[int] = None,
        month: Optional[int] = None,
    ) -> list[AppState]:
        """Load saved previous/next month states around `(year, month)` for cross-month week checks."""
        y = year if year is not None else self.current_year
        m = month if month is not None else self.current_month
        prev_ym = (y - 1, 12) if m == 1 else (y, m - 1)
        next_ym = (y + 1, 1) if m == 12 else (y, m + 1)
        out: list[AppState] = []
        for ay, am in (prev_ym, next_ym):
            p = state_path_for_month(self.state_dir, ay, am)
            if not p.exists():
                continue
            try:
                out.append(load_state(str(p)))
            except Exception:
                continue
        return out

    def is_result_stale(self) -> bool:
        """Return True if a solved result exists but is stale or lacks verification fingerprint."""
        if self.result is None:
            return False
        freshness, _reason = check_result_freshness(
            self.state, self.result, adjacent_states=self._adjacent_month_states()
        )
        return freshness != "fresh"

    def _refresh_error_banner(self) -> None:
        if not hasattr(self, "error_banner"):
            return
        if self._last_load_error is not None:
            err_path, err_msg = self._last_load_error
            self.error_banner_lbl.setText(
                f"⚠️ 檔案「{err_path.name}」讀取失敗，已保留原檔並禁止自動覆蓋：{err_msg}"
            )
            self.btn_retry_load.setVisible(True)
            self.btn_backup_rebuild.setVisible(True)
            self.error_banner.setVisible(True)
        elif self._last_save_error is not None:
            self.error_banner_lbl.setText(f"⚠️ {self._last_save_error}")
            self.btn_retry_load.setVisible(False)
            self.btn_backup_rebuild.setVisible(False)
            self.error_banner.setVisible(True)
        else:
            self.error_banner.setVisible(False)

    def _retry_load_current_month(self) -> None:
        self.state = self._load_or_init_month(self.current_year, self.current_month)
        self.result = self._deserialize_result(self.state.last_result)
        self.prev_result = self._deserialize_result(self.state.prev_result)
        self.refresh_all()

    def _backup_and_rebuild_current_month(self) -> None:
        p = self._current_state_path()
        if p.exists():
            ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            bak = p.with_name(f"{p.stem}.corrupt.{ts}.bak")
            shutil.copy2(p, bak)
        self._corrupt_file_guard = None
        self._last_load_error = None
        if self.current_year == YEAR and self.current_month == MONTH:
            self.state = create_demo_state()
        else:
            self.state = create_month_state_from_template(self.state, self.current_year, self.current_month, copy_weekday_pattern=False)
        self.result = None
        self.prev_result = None
        self.save_current_state()
        self.refresh_all()

    def _on_tab_changed(self, idx: int) -> None:
        if idx in self._dirty_tabs:
            self._refresh_tab(idx)
            self._dirty_tabs.discard(idx)

    def _refresh_tab(self, idx: int) -> None:
        widgets = [
            self.calendar_tab,
            self.doctor_maint_tab,
            self.schedule_tab,
            self.gaps_tab,
            self.settings_tab,
            self.history_tab,
        ]
        if 0 <= idx < len(widgets):
            widgets[idx].refresh()

    # ------------------------------------------------------------------
    # Multi-Month Switching & Pre-Creation (1-3+ Months Ahead)
    # ------------------------------------------------------------------
    def _on_month_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        ym = self.month_cb.itemData(idx)
        if ym and (ym[0], ym[1]) != (self.current_year, self.current_month):
            self.switch_month(ym[0], ym[1])

    def switch_month(self, year: int, month: int) -> None:
        self.save_current_state()
        self.current_year = int(year)
        self.current_month = int(month)
        self.state = self._load_or_init_month(self.current_year, self.current_month)
        self.result = self._deserialize_result(self.state.last_result)
        self.prev_result = self._deserialize_result(self.state.prev_result)
        self.refresh_all()

    def create_future_months(
        self,
        months: list[tuple[int, int]],
        copy_weekday_pattern: bool = True,
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        """Pre-create 1, 2, 3+ future months without overwriting existing saved months."""
        self.save_current_state()
        created: list[tuple[int, int]] = []
        skipped: list[tuple[int, int]] = []
        target_ym: Optional[tuple[int, int]] = None

        for y, m in months:
            if not (1 <= m <= 12):
                continue
            if target_ym is None:
                target_ym = (y, m)
            p = state_path_for_month(self.state_dir, y, m)
            if p.exists():
                skipped.append((y, m))
            else:
                new_st = create_month_state_from_template(
                    self.state,
                    y,
                    m,
                    copy_weekday_pattern=copy_weekday_pattern,
                )
                save_state(new_st, str(p))
                created.append((y, m))

        if target_ym is not None:
            self.switch_month(target_ym[0], target_ym[1])
        return created, skipped

    def open_create_future_months_dialog(self) -> None:
        dlg = CreateFutureMonthsDialog(self, self.current_year, self.current_month)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted and dlg.selected_months:
            created, skipped = self.create_future_months(dlg.selected_months, dlg.copy_pattern)
            msg_parts = []
            if created:
                msg_parts.append("已建立：" + "、".join(f"{y}年{m}月" for y, m in created))
            if skipped:
                msg_parts.append("已存在（保留未覆蓋）：" + "、".join(f"{y}年{m}月" for y, m in skipped))
            if msg_parts:
                QtWidgets.QMessageBox.information(self, "未來月份已就緒", "\n".join(msg_parts))

    # ------------------------------------------------------------------
    # Solver (Background QThread), Print Preview, Export & Reset
    # ------------------------------------------------------------------
    def start_solve_async(
        self,
        time_limit_sec: float = 10.0,
        show_popup: bool = False,
        on_complete: Optional[Callable[[Optional[ScheduleResult]], None]] = None,
    ) -> bool:
        """Launch CP-SAT solver on a background QThread using a snapshot of current month."""
        if self.state.finalized:
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(
                    self,
                    "月份已定案鎖死",
                    f"{self.state.year} 年 {self.state.month} 月已定案鎖死，無法重新排班。如需調整請先解除定案。",
                )
            return False
        if self._is_solving:
            if on_complete is not None:
                self._solve_done_callbacks.append(on_complete)
            return False

        self._is_solving = True
        self._cancel_solve_event.clear()
        self._last_async_error = None
        self._solve_show_popup = show_popup
        self._solve_done_callbacks = [on_complete] if on_complete is not None else []
        if hasattr(self, "btn_solve"):
            self.btn_solve.setEnabled(False)
        self.optimality_badge.setText("⏳ 排班優化運算中...")
        self.optimality_badge.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-weight:700; padding:2px 8px; border-radius:4px;"
        )

        snapshot_year = self.current_year
        snapshot_month = self.current_month
        snapshot_fp = compute_state_fingerprint(self.state)
        state_copy = copy.deepcopy(self.state)
        prev_copy = copy.deepcopy(self.result)
        adj_copy = copy.deepcopy(self._adjacent_month_states())

        thread = QtCore.QThread(self)
        worker = _SolveWorker(
            year=snapshot_year,
            month=snapshot_month,
            input_fp=snapshot_fp,
            state_snapshot=state_copy,
            prev_snapshot=prev_copy,
            time_limit_sec=time_limit_sec,
            adjacent_states=adj_copy,
            cancel_event=self._cancel_solve_event,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_worker_finished, QtCore.Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._on_worker_failed, QtCore.Qt.ConnectionType.QueuedConnection)

        self._solve_thread = thread
        self._solve_worker = worker
        thread.start()
        return True

    def _cleanup_solve_thread(self) -> None:
        thread = self._solve_thread
        worker = self._solve_worker
        self._solve_thread = None
        self._solve_worker = None
        if thread is not None:
            if thread.isRunning():
                thread.quit()
                thread.wait()
            thread.deleteLater()
        if worker is not None:
            worker.deleteLater()

    def _on_worker_finished(
        self,
        solved_year: int,
        solved_month: int,
        snapshot_fp: str,
        new_result: ScheduleResult,
        prev_res: Optional[ScheduleResult],
    ) -> None:
        self._is_solving = False
        self._cleanup_solve_thread()
        if hasattr(self, "btn_solve"):
            self.btn_solve.setEnabled(not self.state.finalized)

        discarded = self._cancel_solve_event.is_set()
        final_out_result: Optional[ScheduleResult] = new_result

        if discarded:
            final_out_result = None
        elif (solved_year, solved_month) == (self.current_year, self.current_month):
            cur_ext_fp = compute_external_fingerprint(self.state, self._adjacent_month_states())
            if (
                self.state.finalized
                or snapshot_fp != compute_state_fingerprint(self.state)
                or not new_result.external_fingerprint
                or new_result.external_fingerprint != cur_ext_fp
            ):
                # Late worker from outdated input, changed adjacent month, or post-finalization MUST NOT overwrite state
                discarded = True
                final_out_result = None
                self._update_status_badges()
            else:
                self.prev_result = prev_res
                self.result = new_result
                self.state.prev_result = prev_res.to_dict() if prev_res is not None else None
                self.state.last_result = new_result.to_dict()
                self.save_current_state()
                self.refresh_all()
        else:
            # User switched months while solving: persist result back ONLY if not finalized & primary+external fingerprints match
            target_path = state_path_for_month(self.state_dir, solved_year, solved_month)
            if target_path.exists():
                try:
                    orig_state = load_state(str(target_path))
                    orig_ext_fp = compute_external_fingerprint(
                        orig_state, self._adjacent_month_states(solved_year, solved_month)
                    )
                    if (
                        orig_state.finalized
                        or snapshot_fp != compute_state_fingerprint(orig_state)
                        or not new_result.external_fingerprint
                        or new_result.external_fingerprint != orig_ext_fp
                    ):
                        discarded = True
                        final_out_result = None
                    else:
                        orig_state.prev_result = prev_res.to_dict() if prev_res is not None else None
                        orig_state.last_result = new_result.to_dict()
                        save_state(orig_state, str(target_path))
                except Exception as exc:
                    self._last_save_error = f"背景排班寫回 {solved_year}年{solved_month}月 失敗：{exc}"
                    self._refresh_error_banner()
            self._update_status_badges()

        if (not discarded) and self._solve_show_popup and self.show_error_popup:
            QtWidgets.QMessageBox.information(
                self,
                "排班完成",
                f"月份：{solved_year} 年 {solved_month} 月\n"
                f"狀態：{new_result.status_label}\n"
                f"完整開診：{new_result.complete_clinics} / {new_result.total_clinics}\n"
                f"缺口數：{len(new_result.gaps)} ｜ 衝突數：{len(new_result.conflicts)}",
            )

        callbacks = list(self._solve_done_callbacks)
        self._solve_done_callbacks.clear()
        for cb in callbacks:
            cb(final_out_result)

        if self._closing_pending:
            QtCore.QTimer.singleShot(0, self.close)

    def _on_worker_failed(self, solved_year: int, solved_month: int, err_msg: str) -> None:
        self._is_solving = False
        self._cleanup_solve_thread()
        self._last_async_error = err_msg
        if hasattr(self, "btn_solve"):
            self.btn_solve.setEnabled(not self.state.finalized)
        self._update_status_badges()
        if (not self._closing_pending) and self.show_error_popup:
            QtWidgets.QMessageBox.critical(
                self,
                "排班失敗",
                f"{solved_year} 年 {solved_month} 月 排班運算發生錯誤：\n{err_msg}",
            )
        callbacks = list(self._solve_done_callbacks)
        self._solve_done_callbacks.clear()
        for cb in callbacks:
            cb(None)
        if self._closing_pending:
            QtCore.QTimer.singleShot(0, self.close)

    def wait_for_solve(self, timeout_ms: int = 30000) -> bool:
        """Pump Qt events until any active background solve finishes.

        Returns True if no solve is running (or the active solve finished before timeout),
        or False if waiting timed out while the solver is still running.
        """
        if not self._is_solving:
            return True
        loop = QtCore.QEventLoop(self)
        timer = QtCore.QTimer(self)
        timer.setSingleShot(True)
        completed = [False]

        def _done(_res=None) -> None:
            completed[0] = True
            if loop.isRunning():
                loop.quit()

        def _on_timeout() -> None:
            if loop.isRunning():
                loop.quit()

        self._solve_done_callbacks.append(_done)
        timer.timeout.connect(_on_timeout)
        timer.start(timeout_ms)
        if self._is_solving:
            loop.exec()
        timer.stop()
        if _done in self._solve_done_callbacks:
            self._solve_done_callbacks.remove(_done)
        return bool(completed[0] and (not self._is_solving))

    def run_solve(
        self,
        time_limit_sec: float = 10.0,
        show_popup: bool = False,
        wait_timeout_ms: Optional[int] = None,
    ) -> Optional[ScheduleResult]:
        """Run solver on background QThread while keeping UI responsive, returning fresh result or None."""
        if self.state.finalized:
            return self.result
        eff_timeout_ms = (
            int(wait_timeout_ms)
            if wait_timeout_ms is not None
            else max(30000, int(time_limit_sec * 1000) + 20000)
        )
        if self._is_solving:
            done = self.wait_for_solve(timeout_ms=eff_timeout_ms)
            if not done:
                return None
            if (
                self.result is not None
                and check_result_freshness(
                    self.state, self.result, adjacent_states=self._adjacent_month_states()
                )[0]
                == "fresh"
            ):
                return self.result
        completed_box: list[Optional[ScheduleResult]] = []
        started = self.start_solve_async(
            time_limit_sec=time_limit_sec,
            show_popup=show_popup,
            on_complete=completed_box.append,
        )
        if not started:
            return None
        finished = self.wait_for_solve(timeout_ms=eff_timeout_ms)
        if not finished or not completed_box or completed_box[0] is None:
            return None
        if (
            check_result_freshness(
                self.state, completed_box[0], adjacent_states=self._adjacent_month_states()
            )[0]
            != "fresh"
        ):
            return None
        return completed_box[0]

    def _unlock_conflict(self, task_id: str, assistant_name: str, resolve: bool) -> None:
        if self.state.finalized:
            return
        c = self.state.get_clinic(task_id)
        if c is not None and assistant_name in c.locked_assistants:
            c.locked_assistants = [n for n in c.locked_assistants if n != assistant_name]
        elif task_id in self.state.role_locks:
            self.state.role_locks[task_id] = [n for n in self.state.role_locks[task_id] if n != assistant_name]
        self.save_current_state()
        self._update_status_badges()
        if resolve:
            self.run_solve(show_popup=False)

    def _apply_candidate_action(self, action_type: str, payload: dict) -> bool:
        if self.state.finalized:
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(self, "已定案鎖死", "本月班表已定案鎖死，無法套用修改建議。")
            return False
        asst_name = payload.get("assistant_name") or payload.get("assistant") or ""
        if action_type == "relax_weekly_hours":
            a = self.state.assistants.get(asst_name)
            new_val = payload.get("new_weekly_max_hours", payload.get("suggested_weekly_max"))
            if not a or new_val is None:
                if self.show_error_popup:
                    QtWidgets.QMessageBox.warning(self, "無法套用建議", f"找不到助理「{asst_name}」或缺少每週工時建議值。")
                return False
            if float(new_val) > HARD_WEEKLY_MAX_HOURS + 1e-6:
                if self.show_error_popup:
                    QtWidgets.QMessageBox.warning(self, "超過全域上限", f"週工時不得超過全域硬上限 {HARD_WEEKLY_MAX_HOURS:.0f}h。")
                return False
            a.weekly_max_hours = min(HARD_WEEKLY_MAX_HOURS, float(new_val))
        elif action_type == "relax_daily_hours":
            a = self.state.assistants.get(asst_name)
            new_val = payload.get("new_daily_max_hours", payload.get("suggested_daily_max"))
            if not a or new_val is None:
                if self.show_error_popup:
                    QtWidgets.QMessageBox.warning(self, "無法套用建議", f"找不到助理「{asst_name}」或缺少每日工時建議值。")
                return False
            if float(new_val) > HARD_DAILY_MAX_HOURS + 1e-6:
                if self.show_error_popup:
                    QtWidgets.QMessageBox.warning(self, "超過全域上限", f"日工時不得超過全域硬上限 {HARD_DAILY_MAX_HOURS:.0f}h。")
                return False
            a.daily_max_hours = min(HARD_DAILY_MAX_HOURS, float(new_val))
        elif action_type == "cancel_leave":
            uid = payload.get("unavailability_id")
            before_cnt = len(self.state.unavailabilities)
            self.state.unavailabilities = [u for u in self.state.unavailabilities if u.id != uid]
            if len(self.state.unavailabilities) == before_cnt:
                if self.show_error_popup:
                    QtWidgets.QMessageBox.warning(self, "無法取消請假", "找不到對應的請假紀錄。")
                return False
        else:
            return False

        self.save_current_state()
        self.run_solve(show_popup=False)
        return True

    def open_holiday_manager(self) -> None:
        if self.state.finalized:
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(self, "月份已定案鎖死", "此月份已定案鎖死，僅供查閱。")
            return
        HolidayManagerDialog(self, self.state, lambda should_re: self._on_state_changed(should_re)).exec()

    def open_gaps_tab(self) -> None:
        self.tabs.setCurrentWidget(self.gaps_tab)

    def _ensure_fresh_result_for_output(self, action_label: str) -> bool:
        """Ensure a verified fresh result exists before Print/Excel output (including blank/all-cancelled months)."""
        if self.result is not None and not self.is_result_stale():
            return True
        if not self.state.active_clinics():
            if not self.state.finalized:
                self.run_solve(show_popup=False)
                if self.result is not None and not self.is_result_stale():
                    return True
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(
                    self,
                    "本月無開診門診",
                    f"{self.state.year} 年 {self.state.month} 月目前無開診門診（或已全數停診），且已定案鎖死無最新空白結果可供{action_label}。",
                )
            return False
        if not self.show_error_popup:
            return False
        ans = QtWidgets.QMessageBox.question(
            self,
            "條件已修改或未驗證，尚未重算",
            f"目前的排班結果已過期或缺少驗證指紋，為避免{action_label}出不符合最新條件的舊班表，需要先重新排班。\n\n是否立即重新排班並繼續{action_label}？",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if ans != QtWidgets.QMessageBox.StandardButton.Yes:
            return False
        self.run_solve(show_popup=False)
        return self.result is not None and not self.is_result_stale()

    def open_print_preview(self) -> None:
        if not self._ensure_fresh_result_for_output("預覽列印"):
            return
        PrintPreviewDialog(
            self,
            self.state,
            self.result,
            adjacent_states=self._adjacent_month_states(),
        ).exec()

    def export_excel(self, filepath: Optional[str] = None) -> Optional[str]:
        if not self._ensure_fresh_result_for_output("匯出 Excel"):
            return None
        if self.result is None:
            return None
        if filepath is None:
            default_name = str(app_export_dir() / f"{self.state.year}年{self.state.month}月_牙科助理班表.xlsx")
            filepath, _ = QtWidgets.QFileDialog.getSaveFileName(self, "匯出班表 Excel", default_name, "Excel 活頁簿 (*.xlsx)")
            if not filepath:
                return None
        try:
            out = export_schedule_to_excel(
                self.state,
                self.result,
                filepath,
                adjacent_states=self._adjacent_month_states(),
            )
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(self, "匯出成功", f"已成功匯出 Excel 班表：\n{out}")
            return out
        except Exception as exc:
            if self.show_error_popup:
                QtWidgets.QMessageBox.critical(self, "匯出失敗", f"匯出 Excel 時發生錯誤：\n{exc}")
            return None

    def reset_demo_action(self) -> None:
        mods = describe_modifications(self.state)
        ResetConfirmDialog(self, mods, on_confirm=self._do_reset_demo).exec()

    def _do_reset_demo(self) -> None:
        self.current_year, self.current_month = YEAR, MONTH
        self._corrupt_file_guard = None
        self._last_load_error = None
        self.state = create_demo_state()
        self.result = None
        self.prev_result = None
        self.save_current_state()
        self.run_solve(show_popup=False)

    # ------------------------------------------------------------------
    # Refresh Status & Active Tab (Lazy Refresh for Hidden Tabs)
    # ------------------------------------------------------------------
    def _unlock_current_month_prompt(self) -> None:
        if not self.state.finalized:
            return
        ans = QtWidgets.QMessageBox.question(
            self,
            "確認解鎖歷史月份",
            f"確定要解鎖 {self.state.year} 年 {self.state.month} 月並允許重新修改與排班嗎？",
        )
        if ans == QtWidgets.QMessageBox.StandardButton.Yes:
            self.set_month_finalized(self.current_year, self.current_month, False)

    def _sync_next_month_carryover(self, source: AppState) -> None:
        """Update an existing pre-created next month's carryover balance from `source` without clobbering edits."""
        ny, nm = add_months(source.year, source.month, 1)
        next_path = state_path_for_month(self.state_dir, ny, nm)
        if not next_path.exists():
            return
        try:
            next_st = load_state(str(next_path))
        except Exception:
            return
        if next_st.finalized:
            return
        carryover, src_ym, src_fp = compute_carryover_from_state(
            source, assistants=next_st.assistants
        )
        if not src_ym:
            return
        next_st.carryover_balance = dict(carryover)
        next_st.carryover_source_ym = src_ym
        next_st.carryover_source_fp = src_fp
        save_state(next_st, str(next_path))
        if (ny, nm) == (self.current_year, self.current_month):
            self.state.carryover_balance = dict(carryover)
            self.state.carryover_source_ym = src_ym
            self.state.carryover_source_fp = src_fp

    def set_month_finalized(self, year: int, month: int, finalized: bool) -> None:
        """Lock/finalize or unlock a saved month."""
        if (year, month) == (self.current_year, self.current_month):
            if finalized:
                finalize_month_state(self.state)
            else:
                self.state.finalized = False
                self.state.finalized_at = ""
            self.save_current_state()
            if finalized:
                self._sync_next_month_carryover(self.state)
            self.refresh_all()
            return

        p = state_path_for_month(self.state_dir, year, month)
        if not p.exists():
            return
        st = load_state(str(p))
        if finalized:
            finalize_month_state(st)
        else:
            st.finalized = False
            st.finalized_at = ""
        save_state(st, str(p))
        if finalized:
            self._sync_next_month_carryover(st)
        self._dirty_tabs.add(5)

    def finalize_current_and_advance_next_month(
        self,
        copy_weekday_pattern: bool = True,
        confirm: bool = False,
    ) -> tuple[int, int]:
        """Finalize & lock current month's final schedule, create/sync next month, and switch."""
        if confirm:
            ans = QtWidgets.QMessageBox.question(
                self,
                "結算定案並進入下個月",
                f"確定要將 {self.current_year} 年 {self.current_month} 月最後一次修改的班表定案鎖死，"
                "並自動建立／更新下個月差額結轉後切換過去嗎？\n（已建立的未來月份門診與請假會完整保留；定案後仍可在「歷史班表與年度統計」查閱、列印或匯出。）",
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return (self.current_year, self.current_month)

        finalize_month_state(self.state)
        self.save_current_state()

        ny, nm = add_months(self.current_year, self.current_month, 1)
        next_path = state_path_for_month(self.state_dir, ny, nm)
        if not next_path.exists():
            next_st = create_month_state_from_template(
                self.state, ny, nm, copy_weekday_pattern=copy_weekday_pattern
            )
            save_state(next_st, str(next_path))
        else:
            self._sync_next_month_carryover(self.state)

        self.switch_month(ny, nm)
        return (ny, nm)

    def _update_status_badges(self) -> None:
        self._refresh_error_banner()
        if hasattr(self, "finalized_banner"):
            self.finalized_banner.setVisible(self.state.finalized)
            if self.state.finalized:
                ts_txt = f"（定案時間：{self.state.finalized_at}）" if self.state.finalized_at else ""
                self.finalized_banner_lbl.setText(
                    f"🔒 {self.state.year} 年 {self.state.month} 月班表已定案鎖死{ts_txt} — 僅供查閱、列印與匯出"
                )
        if hasattr(self, "holiday_warn_banner"):
            unsupported = not is_holiday_calendar_supported(self.state.year)
            needs_confirm = unsupported and (not self.state.holidays_confirmed)
            self.holiday_warn_banner.setVisible(needs_confirm)
            if needs_confirm:
                self.holiday_warn_lbl.setText(
                    f"⚠️ {self.state.year} 年官方完整國定假日／補假尚未內建（僅先帶入陽曆固定假日，春節等農曆假日需手動設定）— 請點擊右側確認假日。"
                )
        if hasattr(self, "btn_solve") and not self._is_solving:
            self.btn_solve.setEnabled(not self.state.finalized)

        title = f"牙科助理智慧排班 — {self.state.year}年{self.state.month}月"
        self.setWindowTitle(f"牙科助理智慧排班系統 — {self.state.year} 年 {self.state.month} 月")
        self.title_lbl.setText(f"🦷 {title}")
        self.demo_pill.setVisible(self.state.is_demo_data)

        saved = list_saved_months(self.state_dir)
        self.month_cb.blockSignals(True)
        self.month_cb.clear()
        cur_i = 0
        for idx, (y, m) in enumerate(saved):
            self.month_cb.addItem(f"{y} 年 {m} 月", (y, m))
            if (y, m) == (self.current_year, self.current_month):
                cur_i = idx
        self.month_cb.setCurrentIndex(cur_i)
        self.month_cb.blockSignals(False)

        active_clinics = len(self.state.active_clinics())
        self.clinics_badge.setText(f"{active_clinics} 診已載入")
        if hasattr(self, "holiday_btn"):
            adj_states = self._adjacent_month_states()
            hw = self.state.holiday_weeks(adjacent_states=adj_states)
            cap = min(10, self.state.holiday_weekly_clinic_cap)
            if hw:
                w_tags = " ".join(f"W{w}" for w in sorted(hw))
                self.holiday_btn.setText(f"🎌 假日週({w_tags}:限{cap}診)")
            elif not is_holiday_calendar_supported(self.state.year) and not self.state.holidays_confirmed:
                self.holiday_btn.setText("🎌 假日待確認")
            else:
                self.holiday_btn.setText("🎌 國定假日(本月無)")

        if self._is_solving:
            self.optimality_badge.setText("⏳ 排班優化運算中...")
            self.optimality_badge.setStyleSheet(
                f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-weight:700; padding:2px 8px; border-radius:4px;"
            )
            return

        if self.result is None:
            self.optimality_badge.setText("尚未排班（點擊「自動排班」試排）")
            self.optimality_badge.setStyleSheet(
                f"background:#E2E8F0; color:{COLORS['text_muted']}; font-weight:700; padding:2px 8px; border-radius:4px;"
            )
            self.summary_badge.setText("")
            self.diff_status_lbl.setText("")
        else:
            freshness, fresh_reason = check_result_freshness(
                self.state, self.result, adjacent_states=self._adjacent_month_states()
            )
            if freshness != "fresh":
                r = self.result
                badge_txt = (
                    "⚠️ 缺少驗證指紋，請按「⚡ 自動排班」重算"
                    if freshness == "unverified"
                    else f"⚠️ {fresh_reason}（請按「⚡ 自動排班」）"
                )
                self.optimality_badge.setText(badge_txt)
                self.optimality_badge.setStyleSheet(
                    f"background:{COLORS['danger_soft']}; color:#991B1B; font-weight:700; padding:2px 8px; border-radius:4px;"
                )
                self.summary_badge.setText(
                    f"舊版/未驗證結果：{r.complete_clinics}/{r.total_clinics} 診（禁止直接匯出）"
                )
                self.summary_badge.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
                self.diff_status_lbl.setText("")
                return
            r = self.result
            if not r.has_incumbent or r.status in ("UNKNOWN", "INFEASIBLE", "CANCELLED", "MODEL_INVALID"):
                opt_bg = COLORS["danger_soft"]
                opt_fg = "#991B1B"
            else:
                opt_bg = COLORS["success_soft"] if r.is_proven_optimal else COLORS["warning_soft"]
                opt_fg = "#065F46" if r.is_proven_optimal else "#92400E"
            self.optimality_badge.setText(f"{r.status_label} ({r.solve_time_sec:.2f}s)")
            self.optimality_badge.setStyleSheet(
                f"background:{opt_bg}; color:{opt_fg}; font-weight:700; padding:2px 8px; border-radius:4px;"
            )
            sum_fg = COLORS["danger"] if (r.gaps or r.conflicts) else COLORS["success"]
            avg_short = (
                f" ｜ 🎯均{r.avg_clinics_per_assistant:.1f}診(+{r.total_addable_clinics})"
                if r.avg_clinics_per_assistant > 0
                else ""
            )
            self.summary_badge.setText(
                f"完整：{r.complete_clinics}/{r.total_clinics} ｜ 缺口：{len(r.gaps)} ｜ 衝突：{len(r.conflicts)}{avg_short}"
            )
            self.summary_badge.setToolTip(
                f"🎯 {r.optimization_mode_label}：在職人員月均 {r.avg_clinics_per_assistant:.1f} 診 / {r.avg_hours_per_assistant:.1f}h · 全隊餘裕 +{r.total_addable_clinics} 診"
                + (f"\n{r.minimal_tradeoff_note}" if r.minimal_tradeoff_note else "")
                if r.avg_clinics_per_assistant > 0
                else ""
            )
            self.summary_badge.setStyleSheet(f"color:{sum_fg}; font-weight:700;")
            if r.diff:
                cnt_chg = len(r.diff.affected_clinics)
                self.diff_status_lbl.setText(f"🔄 異動 {cnt_chg} 診" if cnt_chg else "🔄 無異動")
                self.diff_status_lbl.setToolTip(r.diff.summary_text)
            else:
                self.diff_status_lbl.setText("")
                self.diff_status_lbl.setToolTip("")

    def refresh_all(self) -> None:
        self._update_status_badges()
        cur_idx = self.tabs.currentIndex()
        self._refresh_tab(cur_idx)
        self._dirty_tabs = {i for i in range(self.tabs.count()) if i != cur_idx}

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self._solve_thread is not None and self._solve_thread.isRunning():
            self._closing_pending = True
            self._cancel_solve_event.set()
            self._solve_thread.quit()
            # Wait briefly for cooperative exit; if >1.5s (e.g. long >5s job), defer close cleanly without destroying running QThread
            if not self._solve_thread.wait(1500):
                self.optimality_badge.setText("⏳ 正在安全中止排班運算並關閉視窗...")
                event.ignore()
                return
        self._cleanup_solve_thread()
        super().closeEvent(event)


def run_qt_app(state_dir: Optional[Union[str, Path]] = None) -> int:
    """Launch the cross-platform PySide6 native desktop application."""
    app = QtWidgets.QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("牙科助理智慧排班")
    app.setApplicationDisplayName("牙科助理智慧排班")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("DentalScheduler")
    app.setStyle("Fusion")
    app.setStyleSheet(build_app_stylesheet(1.0))

    icon_path = app_icon_path()
    if icon_path.exists():
        app.setWindowIcon(QtGui.QIcon(str(icon_path)))

    win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True)
    win.show()
    if owns_app:
        return app.exec()
    return 0
