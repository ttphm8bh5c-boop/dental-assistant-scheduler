"""Main PySide6 (Qt 6) Desktop Application Window."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path
import shutil
import sys
import threading
import time
from typing import Callable, Optional, Union

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler import __version__
from dental_scheduler.exporter import export_schedule_to_excel
from dental_scheduler.models import (
    AppState,
    HARD_DAILY_MAX_HOURS,
    HARD_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_MAX_HOURS,
    MONTH,
    YEAR,
    add_months,
    apply_assistant_leave_template_to_cycle,
    apply_doctor_schedule_template_to_cycle,
    apply_roster_and_credentials_to_state,
    auto_finalize_past_months,
    check_result_freshness,
    compute_carryover_from_state,
    compute_state_fingerprint,
    create_demo_state,
    create_month_state_from_template,
    cycle_date_range,
    cycle_index_for_date,
    default_cycle_index_for_state,
    default_cycle_index_for_ym,
    default_holidays_for_cycle,
    describe_modifications,
    finalize_month_state,
    find_unlocked_weekly_offs,
    format_cycle_date_range,
    import_adjacent_month_file,
    is_holiday_calendar_supported,
    list_saved_months,
    load_default_assistant_leave_template,
    load_default_doctor_schedule_template,
    load_roster_authority,
    load_state,
    save_default_assistant_leave_template,
    save_default_doctor_schedule_template,
    save_state,
    set_week_locked,
    state_path_for_month,
    sync_national_holidays,
    validate_schedule_inputs,
    week_key_for_date,
    weeks_in_cycle,
)
from dental_scheduler.solver import (
    ScheduleResult,
    compute_gap_shortage_totals,
    compute_shortfall_totals,
    solve_schedule,
)
from .calendar_tab import CalendarTab
from .dialogs import CreateFutureMonthsDialog, HolidayManagerDialog, ResetConfirmDialog
from .doctor_maint_tab import DoctorMaintenanceTab
from .gaps_tab import GapsTab
from .history_tab import HistoryTab
from .print_preview import PrintPreviewDialog
from .schedule_tab import ScheduleTab
from .settings_tab import SettingsTab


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
        solve_mode: str = "trial",
        target_week_keys: Optional[list[str]] = None,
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
        self.solve_mode = solve_mode
        self.target_week_keys = target_week_keys

    @QtCore.Slot()
    def run(self) -> None:
        try:
            res = solve_schedule(
                self.state_snapshot,
                time_limit_sec=self.time_limit_sec,
                previous_result=self.prev_snapshot,
                adjacent_states=self.adjacent_states,
                should_stop=(self.cancel_event.is_set if self.cancel_event else None),
                solve_mode=self.solve_mode,
                target_week_keys=self.target_week_keys,
            )
            self.finished.emit(self.year, self.month, self.input_fp, res, self.prev_snapshot)
        except Exception as exc:
            self.failed.emit(self.year, self.month, str(exc))


class _SupercomputerSolveDialog(QtWidgets.QDialog):
    """Non-blocking progress dialog displayed while the solver thread runs."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget],
        mode_zh: str = "排班",
        on_cancel: Optional[Any] = None,
    ):
        super().__init__(parent)
        self._mode_zh = mode_zh
        self._on_cancel = on_cancel
        self._allow_close = False
        self._start_ts = time.perf_counter()

        self.setWindowFlags(
            QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.CustomizeWindowHint
            | QtCore.Qt.WindowType.WindowTitleHint
        )
        self.setWindowTitle("⚡ 超級電腦排班中")
        self.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        self.setFixedWidth(400)
        self.setStyleSheet(
            f"QDialog {{ background:{COLORS['surface']}; border:2px solid {COLORS['primary']}; border-radius:8px; }}"
        )

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        self.title_lbl = QtWidgets.QLabel("🖥️ 超級電腦正在排班，請等待...")
        self.title_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setStyleSheet(
            f"font-size:13pt; font-weight:700; color:{COLORS['primary']}; border:none; background:transparent;"
        )
        lay.addWidget(self.title_lbl)

        self.detail_lbl = QtWidgets.QLabel("")
        self.detail_lbl.setWordWrap(True)
        self.detail_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.detail_lbl.setStyleSheet(
            f"font-size:9.5pt; color:{COLORS['text_subtle']}; border:none; background:transparent;"
        )
        lay.addWidget(self.detail_lbl)

        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        self.progress.setStyleSheet(
            f"QProgressBar {{ background:#E2E8F0; border:none; border-radius:5px; }}"
            f"QProgressBar::chunk {{ background:{COLORS['primary']}; border-radius:5px; }}"
        )
        lay.addWidget(self.progress)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = QtWidgets.QPushButton("⏹ 中止排班")
        self.btn_cancel.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self._handle_cancel_clicked)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._refresh_elapsed)
        self._refresh_elapsed()
        self._timer.start()

    def _handle_cancel_clicked(self) -> None:
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.setText("⏳ 正在中止...")
        if callable(self._on_cancel):
            self._on_cancel()

    def _refresh_elapsed(self) -> None:
        elapsed = max(0.0, time.perf_counter() - self._start_ts)
        self.detail_lbl.setText(
            f"正在執行【{self._mode_zh}】最佳化運算（已耗時 {elapsed:.1f} 秒）\n結果出爐後視窗將自動消失"
        )

    def dismiss(self) -> None:
        self._allow_close = True
        self._timer.stop()
        self.hide()
        self.close()
        self.deleteLater()

    def reject(self) -> None:
        if self._allow_close:
            super().reject()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self._allow_close:
            event.ignore()
            return
        self._timer.stop()
        super().closeEvent(event)


class MainWindow(QtWidgets.QMainWindow):
    """Cross-platform native Qt 6 Desktop Main Window with Multi-Month, 4-Week Cycles & Formal/Diagnostic Solve."""

    def __init__(
        self,
        state_dir: Optional[Union[str, Path]] = None,
        auto_solve_on_empty: bool = False,
        show_error_popup: bool = True,
        on_back_to_portal: Optional[Callable[[], None]] = None,
    ):
        super().__init__()
        self.state_dir = Path(state_dir) if state_dir is not None else app_data_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.show_error_popup = show_error_popup
        self._on_back_to_portal = on_back_to_portal

        self._corrupt_file_guard: Optional[Path] = None
        self._last_load_error: Optional[tuple[Path, str]] = None
        self._last_save_error: Optional[str] = None
        self._authority_load_error: Optional[str] = None
        self._is_solving: bool = False
        self._solve_thread: Optional[QtCore.QThread] = None
        self._solve_worker: Optional[_SolveWorker] = None
        self._solve_wait_dialog: Optional[_SupercomputerSolveDialog] = None
        self._solve_done_callbacks: list[Callable[[Optional[ScheduleResult]], None]] = []
        self._solve_show_popup: bool = False
        self._last_async_error: Optional[str] = None
        self._cancel_solve_event: threading.Event = threading.Event()
        self._closing_pending: bool = False

        self.current_year: int = YEAR
        self.current_month: int = MONTH
        self._selected_date: str = f"{self.current_year:04d}-{self.current_month:02d}-01"
        self._active_cycle_index: int = cycle_index_for_date(self._selected_date)
        self._auto_populated_cycles: set[int] = set()

        auto_finalize_past_months(self.state_dir)
        self.state: AppState = self._load_or_init_month(self.current_year, self.current_month)
        self.result: Optional[ScheduleResult] = self._deserialize_result(self.state.last_result)
        self.prev_result: Optional[ScheduleResult] = self._deserialize_result(self.state.prev_result)

        self._dirty_tabs: set[int] = set()
        self._dirty_widgets: set[QtWidgets.QWidget] = set()
        self._adjacent_states_cache: dict[tuple[str, int, int], AppState] = {}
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

        if (
            auto_solve_on_empty and self._corrupt_file_guard is None
            and self._active_cycle_result() is None
            and any(week_key_for_date(c.date) in self._active_cycle_week_keys() for c in self.state.active_clinics())
        ):
            self.run_solve(show_popup=False, solve_mode="trial")

    def _handle_back_to_portal(self) -> None:
        if not self.save_current_state():
            return
        if self._on_back_to_portal is not None:
            self._on_back_to_portal()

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

    def _sync_state_from_roster_authority(self, st: AppState) -> None:
        if st.finalized:
            return
        try:
            auth = load_roster_authority(self.state_dir)
            if auth is not None:
                apply_roster_and_credentials_to_state(
                    st,
                    leader_pin=auth["leader_pin"],
                    src_assistants=auth["assistants"],
                )
            self._authority_load_error = None
        except Exception as exc:
            self._authority_load_error = f"共用名單權威檔讀取失敗（已保留本月資料）：{exc}"

    def _load_or_init_month(self, year: int, month: int) -> AppState:
        p = state_path_for_month(self.state_dir, year, month)
        self._corrupt_file_guard = None
        self._last_load_error = None
        if p.exists():
            try:
                st = load_state(str(p))
            except Exception as exc:
                self._corrupt_file_guard = p
                self._last_load_error = (p, str(exc))
                if year == YEAR and month == MONTH:
                    return create_demo_state()
                base_st = getattr(self, "state", None) or create_demo_state()
                tpl = load_default_doctor_schedule_template(self.state_dir)
                leave_tpl = load_default_assistant_leave_template(self.state_dir)
                return create_month_state_from_template(
                    base_st,
                    year,
                    month,
                    copy_weekday_pattern=(tpl is not None),
                    default_template=tpl,
                    default_leave_template=leave_tpl,
                )
            self._sync_state_from_roster_authority(st)
            return st
        if year == YEAR and month == MONTH:
            st = create_demo_state()
        else:
            tpl = load_default_doctor_schedule_template(self.state_dir)
            leave_tpl = load_default_assistant_leave_template(self.state_dir)
            st = create_month_state_from_template(
                self.state,
                year,
                month,
                copy_weekday_pattern=(tpl is not None),
                default_template=tpl,
                default_leave_template=leave_tpl,
            )
        self._sync_state_from_roster_authority(st)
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

        # ---- Top Light Apple Header Bar ----
        hdr = QtWidgets.QFrame()
        hdr.setObjectName("HeaderBar")
        h_lay = QtWidgets.QHBoxLayout(hdr)
        h_lay.setContentsMargins(14, 8, 14, 8)
        h_lay.setSpacing(8)

        if self._on_back_to_portal is not None:
            self.btn_back_portal = QtWidgets.QPushButton("🏠 返回角色入口")
            self.btn_back_portal.setMinimumWidth(0)
            self.btn_back_portal.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.btn_back_portal.setStyleSheet(
                f"QPushButton {{ background:{COLORS['bg']}; color:{COLORS['text']}; border:1px solid {COLORS['grid_line']}; "
                "font-weight:600; padding:5px 11px; border-radius:8px; }"
                "QPushButton:hover { background:#E8E8ED; }"
            )
            self.btn_back_portal.clicked.connect(self._handle_back_to_portal)
            h_lay.addWidget(self.btn_back_portal)

        self.title_lbl = QtWidgets.QLabel("")
        self.title_lbl.setObjectName("HeaderTitle")
        self.title_lbl.setMinimumWidth(0)
        h_lay.addWidget(self.title_lbl)

        self.month_cb = QtWidgets.QComboBox()
        self.month_cb.setMinimumWidth(195)
        self.month_cb.setToolTip("切換已儲存之四週變形週期資料檔（跨月週期僅含標示日期範圍，非整月日曆）")
        self.month_cb.currentIndexChanged.connect(self._on_month_combo_changed)
        h_lay.addWidget(self.month_cb)

        self.demo_pill = QtWidgets.QLabel("試排資料")
        self.demo_pill.setToolTip("目前為示範／試排資料（預設能力／時間／排假），確認後可於設定頁轉為正式規則")
        self.demo_pill.setStyleSheet(
            f"background:{COLORS['warning_soft']}; color:#92400E; font-size:8.5pt; font-weight:700; padding:3px 7px; border-radius:6px;"
        )
        self.demo_pill.setVisible(False)
        h_lay.addWidget(self.demo_pill)
        h_lay.addStretch(1)

        self.btn_solve = QtWidgets.QPushButton("⚡ 正式排班")
        self.btn_solve.setObjectName("SuccessBtn")
        self.btn_solve.clicked.connect(self.request_formal_solve)

        btn_print = QtWidgets.QPushButton("🖨️ 預覽列印")
        btn_print.setObjectName("PrimaryBtn")
        btn_print.clicked.connect(lambda: self.open_print_preview())

        btn_excel = QtWidgets.QPushButton("📊 匯出 Excel")
        btn_excel.setObjectName("PrimaryBtn")
        btn_excel.clicked.connect(lambda: self.export_excel())

        self.btn_settings_gear = QtWidgets.QPushButton("⚙️ 設定")
        self.btn_settings_gear.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_settings_gear.setToolTip("開啟醫師門診、人員規則、國定假日、缺口診斷與歷史統計設定")
        self.btn_settings_gear.setStyleSheet(
            f"QPushButton {{ background:{COLORS['bg']}; color:{COLORS['text']}; border:1px solid {COLORS['grid_line']}; "
            "font-weight:600; padding:5px 12px; border-radius:8px; }"
            "QPushButton:hover { background:#E8E8ED; }"
        )
        self.btn_settings_gear.clicked.connect(lambda: self.open_settings_dialog(show_modal=False))

        for b in (self.btn_solve, btn_print, btn_excel, self.btn_settings_gear):
            h_lay.addWidget(b)
        root_lay.addWidget(hdr)

        # ---- Single-Row Sleek Status Strip ----
        strip = QtWidgets.QFrame()
        strip.setObjectName("StatusStrip")
        s_lay = QtWidgets.QHBoxLayout(strip)
        s_lay.setContentsMargins(14, 5, 14, 5)
        s_lay.setSpacing(8)

        self.optimality_badge = QtWidgets.QLabel("尚未排班")
        self.optimality_badge.setStyleSheet(
            f"background:{COLORS['bg']}; color:{COLORS['text_muted']}; font-weight:700; padding:2px 9px; border-radius:6px;"
        )
        self.optimality_badge.setMinimumWidth(0)
        s_lay.addWidget(self.optimality_badge)

        self.summary_badge = QtWidgets.QLabel("")
        self.summary_badge.setStyleSheet(f"color:{COLORS['text']}; font-weight:600;")
        self.summary_badge.setMinimumWidth(0)
        self.summary_badge.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        s_lay.addWidget(self.summary_badge, 1)

        self.btn_gap_shortcut = QtWidgets.QPushButton("缺人診次：0 診")
        self.btn_gap_shortcut.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_gap_shortcut.setToolTip("直接開啟缺口與診斷協調頁處理尚未補齊的門診")
        self.btn_gap_shortcut.clicked.connect(
            lambda: self.open_gaps_tab(
                self.schedule_tab.current_week_key() if hasattr(self, "schedule_tab") else None
            )
        )
        self.btn_gap_shortcut.setVisible(False)
        s_lay.addWidget(self.btn_gap_shortcut)

        self.clinics_badge = QtWidgets.QLabel("本週期 135 診")
        self.clinics_badge.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-weight:600; padding:2px 8px; border-radius:6px;"
        )
        s_lay.addWidget(self.clinics_badge)

        self.cycle_status_pill = QtWidgets.QLabel("🔄 第 1 週期 (12/27–1/23 四週變形)")
        self.cycle_status_pill.setStyleSheet(
            f"background:{COLORS['bg']}; color:{COLORS['text_muted']}; font-weight:600; padding:2px 8px; border-radius:6px;"
        )
        self.cycle_status_pill.setVisible(False)
        s_lay.addWidget(self.cycle_status_pill)

        self.diff_status_lbl = QtWidgets.QLabel("")
        self.diff_status_lbl.setStyleSheet(f"color:{COLORS['purple']}; font-weight:600;")
        self.diff_status_lbl.setMinimumWidth(0)
        s_lay.addWidget(self.diff_status_lbl)

        self.zoom_cb = QtWidgets.QComboBox()
        for val, lbl in [(0.90, "90%"), (1.00, "100%"), (1.10, "110%"), (1.20, "120%")]:
            self.zoom_cb.addItem(lbl, val)
        self.zoom_cb.setCurrentIndex(1)
        self.zoom_cb.currentIndexChanged.connect(self._on_zoom_changed)
        s_lay.addWidget(self.zoom_cb)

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
        self.error_banner_lbl.setStyleSheet("color:#991B1B; font-weight:700; border:none; background:transparent;")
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
        self.finalized_banner_lbl.setStyleSheet("color:#4C1D95; font-weight:700; border:none; background:transparent;")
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
            get_result=self._active_cycle_result,
            on_state_changed=self._on_state_changed,
            on_solve_requested=self.request_formal_solve,
            on_leave_changed=self._on_leave_state_changed,
            on_save_default_leave_template=self.save_current_cycle_as_default_assistant_leave,
            on_apply_default_leave_template=self.apply_default_assistant_leave_to_cycle,
        )
        if hasattr(self.calendar_tab, "selected_date_changed"):
            self.calendar_tab.selected_date_changed.connect(self._on_selected_date_changed)
        if hasattr(self.calendar_tab, "jump_to_week_schedule_requested"):
            self.calendar_tab.jump_to_week_schedule_requested.connect(self.jump_to_week_schedule)
        if hasattr(self.calendar_tab, "jump_to_print_preview_requested"):
            self.calendar_tab.jump_to_print_preview_requested.connect(self.jump_to_print_preview)

        self.doctor_maint_tab = DoctorMaintenanceTab(
            get_state=lambda: self.state,
            get_result=self._active_cycle_result,
            get_saved_months=lambda: list_saved_months(self.state_dir),
            on_switch_month=self.switch_month,
            on_open_create_months=self.open_create_future_months_dialog,
            on_clinics_changed=self._on_maint_clinics_changed,
            on_open_day_changed=self._on_state_changed,
            on_save_default_template=self.save_current_cycle_as_default_doctor_schedule,
            on_apply_default_template=self.apply_default_doctor_schedule_to_cycle,
        )
        self.schedule_tab = ScheduleTab(
            get_state=lambda: self.state,
            get_result=self._active_cycle_result,
            on_state_changed=self._on_state_changed,
            on_print_preview=None,
            on_manual_result_updated=self.apply_manual_result,
            on_open_gaps=lambda wk=None: self.open_gaps_tab(wk),
            on_coordinate_leave=self.jump_to_assistant_leave_calendar,
        )
        self.schedule_tab.print_week_requested.connect(self.jump_to_print_preview)
        if hasattr(self.calendar_tab, "cycle_changed"):
            self.calendar_tab.cycle_changed.connect(self._on_active_cycle_changed)
        if hasattr(self.doctor_maint_tab, "cycle_changed"):
            self.doctor_maint_tab.cycle_changed.connect(self._on_active_cycle_changed)
        if hasattr(self.schedule_tab, "cycle_changed"):
            self.schedule_tab.cycle_changed.connect(self._on_active_cycle_changed)

        self.gaps_tab = GapsTab(
            get_state=lambda: self.state,
            get_result=self._active_cycle_result,
            on_unlock_conflict=self._unlock_conflict,
            on_apply_candidate=self._apply_candidate_action,
            on_solve_requested=lambda: self.run_solve(show_popup=False),
            on_locate_gap_clinic=self._locate_and_open_gap_clinic,
        )
        self.gaps_tab.diagnostic_solve_requested.connect(self.run_diagnostic_solve)

        self.settings_tab = SettingsTab(
            get_state=lambda: self.state,
            on_state_changed=self._on_state_changed,
            get_state_dir=lambda: self.state_dir,
        )
        self.history_tab = HistoryTab(
            get_state_dir=lambda: self.state_dir,
            get_current_ym=lambda: (self.current_year, self.current_month),
            on_finalize_and_next_month=lambda: self.finalize_current_and_advance_next_month(confirm=True),
            on_set_month_finalized=self.set_month_finalized,
            on_switch_month=self.switch_month,
            get_state=lambda: self.state,
        )

        self.tabs.addTab(self.schedule_tab, "📋 週班表與調班")
        self.tabs.addTab(self.calendar_tab, "🗓️ 助理排假月曆")

        wrap = QtWidgets.QWidget()
        wlay = QtWidgets.QVBoxLayout(wrap)
        wlay.setContentsMargins(6, 6, 6, 6)
        wlay.addWidget(self.tabs)
        root_lay.addWidget(wrap, 1)

        # ---- Gear Settings Dialog (tucks all setup/admin tabs cleanly out of the everyday 2-tab workspace) ----
        self.settings_dialog = QtWidgets.QDialog(self)
        self.settings_dialog.show_error_popup = self.show_error_popup
        self.settings_dialog.state_dir = self.state_dir
        self.settings_dialog.calendar_tab = self.calendar_tab
        self.settings_dialog.get_active_cycle_index = self.get_active_cycle_index
        self.settings_dialog._adjacent_month_states = self._adjacent_month_states
        self.settings_dialog._active_cycle_week_keys = self._active_cycle_week_keys
        self.settings_dialog.setWindowTitle("⚙️ 系統與排班設定")
        self.settings_dialog.resize(1180, 760)
        sd_lay = QtWidgets.QVBoxLayout(self.settings_dialog)
        sd_lay.setContentsMargins(10, 10, 10, 10)
        sd_lay.setSpacing(8)

        sd_bar = QtWidgets.QHBoxLayout()
        sd_bar.setSpacing(6)
        self.holiday_btn = QtWidgets.QPushButton("🎌 國定假日")
        self.holiday_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.holiday_btn.clicked.connect(self.open_holiday_manager)
        sd_bar.addWidget(self.holiday_btn)

        self.btn_add_month = QtWidgets.QPushButton("＋預建月份")
        self.btn_add_month.clicked.connect(self.open_create_future_months_dialog)
        sd_bar.addWidget(self.btn_add_month)

        self.btn_import_adjacent = QtWidgets.QPushButton("📥 匯入他期資料")
        self.btn_import_adjacent.setToolTip("匯入相鄰四週週期排班資料（JSON），合併診次並鎖定既有跟診班次不重排")
        self.btn_import_adjacent.clicked.connect(lambda: self.import_adjacent_month())
        sd_bar.addWidget(self.btn_import_adjacent)

        sd_bar.addStretch(1)
        sd_close_btn = QtWidgets.QPushButton("完成關閉")
        sd_close_btn.setObjectName("PrimaryBtn")
        sd_close_btn.clicked.connect(self.settings_dialog.close)
        sd_bar.addWidget(sd_close_btn)
        sd_lay.addLayout(sd_bar)

        self.settings_tabs = QtWidgets.QTabWidget()
        self.settings_tabs.setDocumentMode(False)
        self.settings_tabs.addTab(self.doctor_maint_tab, "🩺 醫師門診維護")
        self.settings_tabs.addTab(self.settings_tab, "⚙️ 規則與人員設定")
        self.settings_tabs.addTab(self.gaps_tab, "🚨 缺口與診斷協調")
        self.settings_tabs.addTab(self.history_tab, "📚 歷史與年度統計")
        self.settings_tabs.currentChanged.connect(self._on_settings_tab_changed)
        sd_lay.addWidget(self.settings_tabs, 1)

    # ------------------------------------------------------------------
    # Date/Cycle Preservation & Cross-Tab Jump Handlers
    # ------------------------------------------------------------------
    def _on_selected_date_changed(self, date_str: str) -> None:
        if not date_str:
            return
        try:
            self._selected_date = date_str
            self._active_cycle_index = cycle_index_for_date(date_str)
        except Exception:
            pass

    def get_selected_date(self) -> str:
        if hasattr(self.calendar_tab, "get_selected_date"):
            d = self.calendar_tab.get_selected_date()
            if d:
                self._selected_date = d
        return self._selected_date

    def get_active_cycle_index(self) -> int:
        if hasattr(self.calendar_tab, "get_active_cycle"):
            try:
                self._active_cycle_index = int(self.calendar_tab.get_active_cycle())
            except Exception:
                pass
        return self._active_cycle_index

    def _maybe_populate_cycle_from_default_template(self, cycle_idx: int) -> int:
        c_idx = max(1, int(cycle_idx))
        if self.state.finalized or c_idx in self._auto_populated_cycles:
            return 0
        cs, ce = cycle_date_range(c_idx)
        c_wks = weeks_in_cycle(c_idx)
        has_result = bool(c_wks and c_wks[0] in self.state.cycle_results)
        has_existing = any(
            cs <= dt.date.fromisoformat(c.date) <= ce
            for c in self.state.clinics
        )
        added = 0
        if (not has_existing) and (not has_result):
            tpl = load_default_doctor_schedule_template(self.state_dir)
            if tpl is not None:
                added += apply_doctor_schedule_template_to_cycle(
                    self.state, tpl, c_idx, replace_existing=False
                )
        leave_added = 0
        if not has_result:
            leave_tpl = load_default_assistant_leave_template(self.state_dir)
            if leave_tpl is not None:
                leave_added += apply_assistant_leave_template_to_cycle(
                    self.state, leave_tpl, c_idx, replace_existing=False
                )
        hol_added = 0
        if c_idx >= 2 and not has_result:
            cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
            has_cyc_hol = any(cs_iso <= d <= ce_iso for d in self.state.holiday_dates)
            if not has_cyc_hol:
                cyc_hols = default_holidays_for_cycle(c_idx)
                if cyc_hols:
                    self.state.holiday_dates.update(cyc_hols)
                    sync_national_holidays(self.state)
                    hol_added = len(cyc_hols)
        self._auto_populated_cycles.add(c_idx)
        total_added = added + leave_added + hol_added
        if total_added > 0:
            self.save_current_state()
        return total_added

    def save_current_cycle_as_default_assistant_leave(
        self, cycle_index: Optional[int] = None
    ) -> tuple[Path, int]:
        c_idx = max(1, int(cycle_index)) if cycle_index is not None else self.get_active_cycle_index()
        return save_default_assistant_leave_template(self.state, self.state_dir, cycle_index=c_idx)

    def apply_default_assistant_leave_to_cycle(
        self,
        cycle_index: Optional[int] = None,
        replace_existing: bool = True,
    ) -> int:
        c_idx = max(1, int(cycle_index)) if cycle_index is not None else self.get_active_cycle_index()
        leave_tpl = load_default_assistant_leave_template(self.state_dir)
        if leave_tpl is None:
            return 0
        applied = apply_assistant_leave_template_to_cycle(
            self.state, leave_tpl, c_idx, replace_existing=replace_existing
        )
        self._auto_populated_cycles.add(c_idx)
        if applied > 0:
            self._on_leave_state_changed()
        return applied

    def save_current_cycle_as_default_doctor_schedule(
        self, cycle_index: Optional[int] = None
    ) -> tuple[Path, int]:
        c_idx = max(1, int(cycle_index)) if cycle_index is not None else self.get_active_cycle_index()
        return save_default_doctor_schedule_template(self.state, self.state_dir, cycle_index=c_idx)

    def apply_default_doctor_schedule_to_cycle(
        self,
        cycle_index: Optional[int] = None,
        replace_existing: bool = True,
    ) -> int:
        c_idx = max(1, int(cycle_index)) if cycle_index is not None else self.get_active_cycle_index()
        tpl = load_default_doctor_schedule_template(self.state_dir)
        if tpl is None:
            return 0
        added = apply_doctor_schedule_template_to_cycle(
            self.state, tpl, c_idx, replace_existing=replace_existing
        )
        self._auto_populated_cycles.add(c_idx)
        if added > 0:
            self._on_maint_clinics_changed()
        return added

    def _on_active_cycle_changed(self, cycle_idx: int) -> None:
        c_idx = max(1, int(cycle_idx))
        if getattr(self, "_syncing_cycle", False):
            return
        _cs, ce = cycle_date_range(c_idx)
        target_ym = (ce.year, ce.month)
        if target_ym != (self.current_year, self.current_month):
            target_path = state_path_for_month(self.state_dir, target_ym[0], target_ym[1])
            if target_path.exists():
                self.switch_month(target_ym[0], target_ym[1], target_cycle=c_idx)
                return
        self._syncing_cycle = True
        try:
            populated = self._maybe_populate_cycle_from_default_template(c_idx)
            self._active_cycle_index = c_idx
            if hasattr(self.calendar_tab, "get_active_cycle") and self.calendar_tab.get_active_cycle() != c_idx:
                self.calendar_tab.select_cycle(c_idx)
            if hasattr(self.doctor_maint_tab, "get_active_cycle") and self.doctor_maint_tab.get_active_cycle() != c_idx:
                self.doctor_maint_tab.set_active_cycle(c_idx, emit_signal=False)
            if hasattr(self.schedule_tab, "current_cycle_index") and self.schedule_tab.current_cycle_index() != c_idx:
                self.schedule_tab.set_active_cycle(c_idx)
            if populated > 0:
                self._mark_all_widgets_dirty()
                cur_w = self.tabs.currentWidget()
                if cur_w in (self.schedule_tab, self.calendar_tab):
                    self._refresh_widget(cur_w)
                    self._dirty_widgets.discard(cur_w)
            self._update_status_badges()
            for t_w in (self.gaps_tab, self.settings_tab):
                self._dirty_widgets.add(t_w)
            if self.settings_dialog.isVisible():
                cur_sw = self.settings_tabs.currentWidget()
                if cur_sw in (self.gaps_tab, self.settings_tab):
                    self._refresh_widget(cur_sw)
                    self._dirty_widgets.discard(cur_sw)
        finally:
            self._syncing_cycle = False

    def jump_to_week_schedule(self, week_key: str) -> None:
        """Switch to Weekly Schedule Tab and focus directly on `week_key`."""
        wk = week_key_for_date(week_key)
        self._on_active_cycle_changed(cycle_index_for_date(wk))
        self.tabs.setCurrentWidget(self.schedule_tab)
        self.schedule_tab.focus_week(wk)

    def jump_to_print_preview(self, week_key: str) -> None:
        """Open Print Preview focused directly on `week_key` within its 4-week rolling cycle."""
        wk = week_key_for_date(week_key)
        c_idx = cycle_index_for_date(wk)
        self.open_print_preview(focus_week_key=wk, week_keys=weeks_in_cycle(c_idx))

    def jump_to_assistant_leave_calendar(self, assistant_name: str, date_str: str) -> None:
        """Switch to CalendarTab focused on `assistant_name` and `date_str` to coordinate leave."""
        d_iso = ""
        if date_str:
            try:
                d_iso = dt.date.fromisoformat(str(date_str).strip()).isoformat()
            except ValueError:
                d_iso = ""
        if not d_iso:
            d_iso = str(self._selected_date or "")
        if hasattr(self, "settings_dialog") and self.settings_dialog.isVisible():
            self.settings_dialog.hide()
        if d_iso:
            c_idx = cycle_index_for_date(d_iso)
            self._selected_date = d_iso
            self._on_active_cycle_changed(c_idx)
        self.tabs.setCurrentWidget(self.calendar_tab)
        self.calendar_tab.focus_assistant_leave_date(assistant_name, d_iso)
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------
    # Cross-Month Data Import (12月 / 2月)
    # ------------------------------------------------------------------
    def import_adjacent_month(self, filepath: Optional[str] = None) -> Optional[dict]:
        """Import adjacent cycle/month clinics & worked shifts (merged & locked without rescheduling prior shifts)."""
        if self.state.finalized:
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(
                    self,
                    "週期已定案鎖死",
                    f"第 {self.get_active_cycle_index()} 週期已定案鎖死，無法匯入相鄰週期資料。",
                )
            return None

        if filepath is None:
            filepath, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "匯入相鄰週期資料（排班 JSON）",
                str(self.state_dir),
                "排班資料檔 (*.json)",
            )
            if not filepath:
                return None

        try:
            summary = import_adjacent_month_file(self.state, filepath)
            self.save_current_state()
            self.refresh_all()
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(
                    self,
                    "相鄰週期資料匯入完成",
                    f"來源資料：{summary['source_ym']}\n"
                    f"新增合併診次：{summary['imported_clinics']} 診\n"
                    f"保留並鎖定既有跟診班次：{summary['locked_clinics']} 診（不會重排先前已上班次）\n"
                    f"唯讀封存舊版櫃檯紀錄：{summary['archived_counter_records']} 筆",
                )
            return summary
        except Exception as exc:
            if self.show_error_popup:
                QtWidgets.QMessageBox.critical(self, "匯入相鄰週期資料失敗", f"無法匯入檔案：\n{exc}")
            return None

    # ------------------------------------------------------------------
    # Zoom & Lazy Tab Refresh
    # ------------------------------------------------------------------
    def set_zoom_scale(self, scale: float) -> None:
        self._zoom_scale = max(0.85, min(1.25, round(float(scale), 2)))
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_app_stylesheet(self._zoom_scale))
        if hasattr(self.calendar_tab, "lock_switch") and hasattr(self.calendar_tab.lock_switch, "set_scale"):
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

    def _on_state_changed(self, should_resolve: bool = False) -> bool:
        if not self.save_current_state():
            return False
        if should_resolve:
            self.run_solve(show_popup=False)
        else:
            self.refresh_all()
        return True

    def _all_page_widgets(self) -> tuple[QtWidgets.QWidget, ...]:
        return (
            self.schedule_tab,
            self.calendar_tab,
            self.doctor_maint_tab,
            self.settings_tab,
            self.gaps_tab,
            self.history_tab,
        )

    def _mark_all_widgets_dirty(self, exclude: Optional[QtWidgets.QWidget] = None) -> None:
        for w in self._all_page_widgets():
            if w is not exclude:
                self._dirty_widgets.add(w)

    def _refresh_widget(self, w: Optional[QtWidgets.QWidget]) -> None:
        if w is not None and hasattr(w, "refresh"):
            w.refresh()

    def _on_leave_state_changed(self) -> None:
        """Persist leave/lock edits without flickering hidden tabs."""
        self.save_current_state()
        self._update_status_badges()
        self._mark_all_widgets_dirty(exclude=self.calendar_tab)
        cur_w = self.tabs.currentWidget()
        if cur_w is self.schedule_tab:
            self._refresh_widget(cur_w)
            self._dirty_widgets.discard(cur_w)

    def _on_maint_clinics_changed(self) -> None:
        """Persist doctor maintenance edits immediately without flickering hidden tabs."""
        self.save_current_state()
        self._update_status_badges()
        self._mark_all_widgets_dirty(exclude=self.doctor_maint_tab)
        cur_w = self.tabs.currentWidget()
        if cur_w is not None:
            self._refresh_widget(cur_w)
            self._dirty_widgets.discard(cur_w)

    def _refresh_after_manual_result(self) -> None:
        self._update_status_badges()
        self._refresh_widget(self.schedule_tab)
        if hasattr(self, "gaps_tab"):
            self._refresh_widget(self.gaps_tab)
        self._mark_all_widgets_dirty(exclude=None)
        self._dirty_widgets.discard(self.schedule_tab)
        if hasattr(self, "gaps_tab"):
            self._dirty_widgets.discard(self.gaps_tab)
        if hasattr(self, "settings_dialog") and self.settings_dialog.isVisible():
            cur_sw = self.settings_tabs.currentWidget()
            if cur_sw in self._dirty_widgets:
                self._refresh_widget(cur_sw)
                self._dirty_widgets.discard(cur_sw)

    def apply_manual_result(self, new_result: ScheduleResult) -> bool:
        """Persist manually edited/confirmed weekly schedule result and refresh visible views."""
        if self.state.finalized:
            return False
        old_prev_res = self.prev_result
        old_res = self.result
        old_state_prev = self.state.prev_result
        old_state_last = self.state.last_result
        old_state_cycles = dict(self.state.cycle_results)

        self.prev_result = old_res
        self.result = new_result
        self._store_result(self.state, new_result, old_res)
        if not self.save_current_state():
            self.prev_result = old_prev_res
            self.result = old_res
            self.state.prev_result = old_state_prev
            self.state.last_result = old_state_last
            self.state.cycle_results = old_state_cycles
            self._refresh_after_manual_result()
            return False
        self._refresh_after_manual_result()
        return True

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
                st = p.stat()
                key = (str(p), st.st_mtime_ns, st.st_size)
                cached = self._adjacent_states_cache.get(key)
                if cached is None:
                    cached = load_state(str(p))
                    if len(self._adjacent_states_cache) >= 32:
                        self._adjacent_states_cache.clear()
                    self._adjacent_states_cache[key] = cached
                out.append(cached)
            except Exception:
                continue
        return out

    def is_result_stale(self) -> bool:
        """Return True if a solved result exists but is stale or lacks verification fingerprint."""
        result = self._active_cycle_result()
        if result is None:
            return False
        freshness, _reason = check_result_freshness(
            self.state, result, adjacent_states=self._adjacent_month_states()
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
        elif self._authority_load_error is not None:
            self.error_banner_lbl.setText(f"⚠️ {self._authority_load_error}")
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
            tpl = load_default_doctor_schedule_template(self.state_dir)
            leave_tpl = load_default_assistant_leave_template(self.state_dir)
            self.state = create_month_state_from_template(
                self.state,
                self.current_year,
                self.current_month,
                copy_weekday_pattern=(tpl is not None),
                default_template=tpl,
                default_leave_template=leave_tpl,
            )
        self.result = None
        self.prev_result = None
        self.save_current_state()
        self.refresh_all()

    def _active_cycle_week_keys(self) -> list[str]:
        """Return the selected four-week cycle even before any clinics are entered."""
        return weeks_in_cycle(self.get_active_cycle_index())

    def _active_cycle_result(self) -> Optional[ScheduleResult]:
        weeks = self._active_cycle_week_keys()
        if (
            self.result is not None and self.result.target_week_keys
            and set(self.result.target_week_keys).issubset(weeks)
        ):
            return self.result
        return self._deserialize_result(self.state.cycle_results.get(weeks[0]))

    def _result_for_weeks(self, week_keys: list[str]) -> Optional[ScheduleResult]:
        if not week_keys:
            return None
        if self.result is not None and set(week_keys).issubset(self.result.target_week_keys):
            return self.result
        cycle_weeks = weeks_in_cycle(cycle_index_for_date(week_keys[0]))
        if set(week_keys).issubset(cycle_weeks):
            return self._deserialize_result(self.state.cycle_results.get(cycle_weeks[0]))
        return None

    @staticmethod
    def _store_result(state: AppState, result: ScheduleResult, previous: Optional[ScheduleResult]) -> None:
        state.prev_result = previous.to_dict() if previous is not None else None
        state.last_result = result.to_dict()
        weeks = result.target_week_keys
        if weeks and weeks == weeks_in_cycle(cycle_index_for_date(weeks[0])):
            state.cycle_results[weeks[0]] = state.last_result

    def _on_tab_changed(self, idx: int) -> None:
        c_idx = self.get_active_cycle_index()
        w = self.tabs.widget(idx)
        if w is self.schedule_tab and hasattr(self.schedule_tab, "set_active_cycle"):
            try:
                self.schedule_tab.set_active_cycle(c_idx)
            except Exception:
                pass
        if w in self._dirty_widgets:
            self._refresh_widget(w)
            self._dirty_widgets.discard(w)
        # Preserve selected date / cycle across tab switches
        if w is self.calendar_tab and self._selected_date and hasattr(self.calendar_tab, "set_selected_date"):
            cur_d = self.calendar_tab.get_selected_date() if hasattr(self.calendar_tab, "get_selected_date") else ""
            if cur_d != self._selected_date:
                self.calendar_tab.set_selected_date(self._selected_date)

    def _on_settings_tab_changed(self, idx: int) -> None:
        c_idx = self.get_active_cycle_index()
        w = self.settings_tabs.widget(idx)
        if w is self.doctor_maint_tab and hasattr(self.doctor_maint_tab, "set_active_cycle"):
            try:
                if self.doctor_maint_tab.get_active_cycle() != c_idx:
                    self.doctor_maint_tab.set_active_cycle(c_idx, emit_signal=False)
            except Exception:
                pass
        if w in self._dirty_widgets:
            self._refresh_widget(w)
            self._dirty_widgets.discard(w)

    def _refresh_tab(self, idx: int) -> None:
        self._refresh_widget(self.tabs.widget(idx))

    # ------------------------------------------------------------------
    # Multi-Month Switching & Pre-Creation (1-3+ Months Ahead)
    # ------------------------------------------------------------------
    def _on_month_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        ym = self.month_cb.itemData(idx)
        if ym and (ym[0], ym[1]) != (self.current_year, self.current_month):
            self.switch_month(ym[0], ym[1])

    def switch_month(self, year: int, month: int, *, target_cycle: Optional[int] = None) -> None:
        self.save_current_state()
        self.current_year = int(year)
        self.current_month = int(month)
        self._auto_populated_cycles.clear()
        self.state = self._load_or_init_month(self.current_year, self.current_month)
        self.result = self._deserialize_result(self.state.last_result)
        self.prev_result = self._deserialize_result(self.state.prev_result)
        next_cycle = target_cycle if target_cycle is not None else default_cycle_index_for_state(self.state)
        self._on_active_cycle_changed(next_cycle)
        if hasattr(self, "schedule_tab"):
            self.schedule_tab.clear_manual_undo_stack()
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

        tpl = load_default_doctor_schedule_template(self.state_dir)
        leave_tpl = load_default_assistant_leave_template(self.state_dir)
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
                    source_cycle_index=self.get_active_cycle_index(),
                    default_template=tpl,
                    default_leave_template=leave_tpl,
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
    # Formal & Diagnostic Solve Flows + Background QThread Runner
    # ------------------------------------------------------------------
    def request_formal_solve(self) -> bool:
        """Interactive Formal Solve workflow: strictly enforce formal preconditions before formal solve."""
        if self.state.finalized:
            if self.show_error_popup:
                QtWidgets.QMessageBox.information(
                    self,
                    "月份已定案鎖死",
                    f"{self.state.year} 年 {self.state.month} 月已定案鎖死，無法重新排班。",
                )
            return False

        # Headless mode still delegates to solve_mode="formal" where solver enforces all formal preconditions.
        active_wks = self._active_cycle_week_keys()
        if not self.show_error_popup:
            return self.start_solve_async(show_popup=False, solve_mode="formal", target_week_keys=active_wks)

        val = validate_schedule_inputs(self.state, week_keys=active_wks)
        unlocked = list(val.unlocked_weeks) if val.unlocked_weeks else find_unlocked_weekly_offs(self.state, week_keys=active_wks)
        has_non_lock_blockers = bool(
            val.pending_confirmation_issues
            or val.missing_weekly_offs
            or val.incomplete_weeks
            or val.unconfirmed_counting_rules
        )

        if has_non_lock_blockers:
            parts: list[str] = []
            if val.pending_confirmation_issues:
                iss_lines = "\n".join(f"  - {iss.message}" for iss in val.pending_confirmation_issues[:6])
                more = f"\n  - ...（另有 {len(val.pending_confirmation_issues) - 6} 筆）" if len(val.pending_confirmation_issues) > 6 else ""
                parts.append(f"• 資料待確認（{len(val.pending_confirmation_issues)} 筆）：\n{iss_lines}{more}")
            if val.missing_weekly_offs:
                miss_preview = "、".join(
                    f"{m['assistant_name']}({m['week_key']})" for m in val.missing_weekly_offs[:6]
                )
                more = f" 等共 {len(val.missing_weekly_offs)} 筆" if len(val.missing_weekly_offs) > 6 else ""
                parts.append(f"• 尚有未選排休：{miss_preview}{more}")
            if val.incomplete_weeks:
                inc_preview = "、".join(w["week_label"] for w in val.incomplete_weeks[:5])
                parts.append(f"• 週次資料未齊（{len(val.incomplete_weeks)} 週）：{inc_preview}")
            if val.unconfirmed_counting_rules:
                cr_preview = "、".join(r["label"] for r in val.unconfirmed_counting_rules[:5])
                parts.append(f"• 尚待診所確認計次口徑（{len(val.unconfirmed_counting_rules)} 項）：{cr_preview}")
            if unlocked:
                wk_preview = "、".join(u["week_label"] for u in unlocked[:5])
                parts.append(f"• 尚未鎖定排休週次（{len(unlocked)} 週）：{wk_preview}")

            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            box.setWindowTitle("無法執行正式排班（前置條件尚未補齊）")
            box.setText(
                "以下正式排班前置條件尚未完成，無法直接鎖定並產生正式班表：\n\n"
                + "\n".join(parts)
                + "\n\n請先補齊排休／資料並確認計次規則，或先以試排模式試算："
            )
            btn_trial = box.addButton("🧪 改以試排模式計算", QtWidgets.QMessageBox.ButtonRole.ActionRole)
            btn_cancel = box.addButton("取消（返回補齊）", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cancel)
            box.exec()

            clicked = box.clickedButton()
            if clicked == btn_trial:
                return self.start_solve_async(show_popup=True, solve_mode="trial", target_week_keys=active_wks)
            return False

        if unlocked:
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Icon.Question)
            box.setWindowTitle("正式排班前需鎖定各週排休")
            wk_preview = "、".join(u["week_label"] for u in unlocked[:5])
            box.setText(
                f"所有助理排休、資料完整度與計次規則皆已就緒，僅剩 {len(unlocked)} 週排休尚未鎖定：\n"
                f"• {wk_preview}\n\n"
                "正式求解前需先鎖定涵蓋各週的排休設定。請選擇操作："
            )
            btn_lock_formal = box.addButton("🔒 一鍵鎖定各週排休並正式排班", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            btn_trial = box.addButton("🧪 改以試排模式計算", QtWidgets.QMessageBox.ButtonRole.ActionRole)
            btn_cancel = box.addButton("取消（返回檢查）", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_lock_formal)
            box.exec()

            clicked = box.clickedButton()
            if clicked == btn_trial:
                return self.start_solve_async(show_popup=True, solve_mode="trial", target_week_keys=active_wks)
            elif clicked == btn_lock_formal:
                for u in unlocked:
                    set_week_locked(self.state, u["week_key"], True)
                self.save_current_state()
                self.refresh_all()
            else:
                return False

        return self.start_solve_async(show_popup=True, solve_mode="formal", target_week_keys=active_wks)

    def run_diagnostic_solve(self, show_popup: Optional[bool] = None) -> bool:
        """Run 協調診斷試算 (relaxes weekly clinic equality only, keeping leaves/quals/hours hard)."""
        popup = self.show_error_popup if show_popup is None else show_popup
        return self.start_solve_async(show_popup=popup, solve_mode="diagnostic")

    def start_solve_async(
        self,
        time_limit_sec: float = 10.0,
        show_popup: bool = False,
        on_complete: Optional[Callable[[Optional[ScheduleResult]], None]] = None,
        solve_mode: str = "trial",
        target_week_keys: Optional[list[str]] = None,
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
        eff_target_weeks = (
            sorted({week_key_for_date(wk) for wk in target_week_keys})
            if target_week_keys is not None else self._active_cycle_week_keys()
        )
        if self._is_solving:
            worker = self._solve_worker
            if (
                on_complete is not None and worker is not None
                and (worker.year, worker.month) == (self.current_year, self.current_month)
                and worker.solve_mode == solve_mode and worker.target_week_keys == eff_target_weeks
            ):
                self._solve_done_callbacks.append(on_complete)
            return False

        self._is_solving = True
        self._cancel_solve_event.clear()
        self._last_async_error = None
        self._solve_show_popup = show_popup
        self._solve_done_callbacks = [on_complete] if on_complete is not None else []
        if hasattr(self, "btn_solve"):
            self.btn_solve.setEnabled(False)
        mode_zh = {"formal": "正式排班", "diagnostic": "協調診斷試算", "trial": "試排優化"}.get(solve_mode, "排班")
        self.optimality_badge.setText(f"⏳ {mode_zh}運算中...")
        self.optimality_badge.setStyleSheet(
            f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-weight:700; padding:2px 8px; border-radius:4px;"
        )

        snapshot_year = self.current_year
        snapshot_month = self.current_month
        state_copy = copy.deepcopy(self.state)
        adj_copy = copy.deepcopy(self._adjacent_month_states())
        prev_copy = copy.deepcopy(self._result_for_weeks(eff_target_weeks))

        thread = QtCore.QThread(self)
        worker = _SolveWorker(
            year=snapshot_year,
            month=snapshot_month,
            input_fp=compute_state_fingerprint(state_copy, eff_target_weeks),
            state_snapshot=state_copy,
            prev_snapshot=prev_copy,
            time_limit_sec=time_limit_sec,
            adjacent_states=adj_copy,
            cancel_event=self._cancel_solve_event,
            solve_mode=solve_mode,
            target_week_keys=eff_target_weeks,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_worker_finished, QtCore.Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._on_worker_failed, QtCore.Qt.ConnectionType.QueuedConnection)

        self._solve_thread = thread
        self._solve_worker = worker
        self._show_solve_wait_dialog(mode_zh)
        thread.start()
        return True

    def _cancel_active_solve(self) -> None:
        if not self._is_solving:
            return
        self._cancel_solve_event.set()
        if hasattr(self, "optimality_badge"):
            self.optimality_badge.setText("⏳ 正在中止排班運算...")

    def _show_solve_wait_dialog(self, mode_zh: str) -> None:
        self._hide_solve_wait_dialog()
        if self._closing_pending or not (self.show_error_popup or self.isVisible()):
            return
        dlg = _SupercomputerSolveDialog(
            self, mode_zh=mode_zh, on_cancel=self._cancel_active_solve
        )
        self._solve_wait_dialog = dlg
        if self.isVisible():
            center = self.frameGeometry().center()
            dlg.adjustSize()
            dlg.move(center - QtCore.QPoint(dlg.width() // 2, dlg.height() // 2))
        dlg.show()
        QtWidgets.QApplication.processEvents()

    def _hide_solve_wait_dialog(self) -> None:
        dlg = self._solve_wait_dialog
        self._solve_wait_dialog = None
        if dlg is not None:
            dlg.dismiss()

    def _cleanup_solve_thread(self) -> None:
        self._hide_solve_wait_dialog()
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
        self._hide_solve_wait_dialog()
        self._is_solving = False
        self._cleanup_solve_thread()
        if hasattr(self, "btn_solve"):
            self.btn_solve.setEnabled(not self.state.finalized)

        discarded = self._cancel_solve_event.is_set()
        final_out_result: Optional[ScheduleResult] = new_result

        if discarded:
            final_out_result = None
        elif (solved_year, solved_month) == (self.current_year, self.current_month):
            if (
                self.state.finalized
                or snapshot_fp != new_result.input_fingerprint
                or check_result_freshness(
                    self.state, new_result, adjacent_states=self._adjacent_month_states()
                )[0] != "fresh"
            ):
                discarded = True
                final_out_result = None
                self._update_status_badges()
            else:
                self.prev_result = prev_res
                self.result = new_result
                self._store_result(self.state, new_result, prev_res)
                if hasattr(self, "schedule_tab"):
                    self.schedule_tab.clear_manual_undo_stack()
                self.save_current_state()
                self.refresh_all()
        else:
            target_path = state_path_for_month(self.state_dir, solved_year, solved_month)
            if target_path.exists():
                try:
                    orig_state = load_state(str(target_path))
                    if (
                        orig_state.finalized
                        or snapshot_fp != new_result.input_fingerprint
                        or check_result_freshness(
                            orig_state, new_result,
                            adjacent_states=self._adjacent_month_states(solved_year, solved_month),
                        )[0] != "fresh"
                    ):
                        discarded = True
                        final_out_result = None
                    else:
                        self._store_result(orig_state, new_result, prev_res)
                        save_state(orig_state, str(target_path))
                except Exception as exc:
                    self._last_save_error = f"背景排班寫回 {solved_year}年{solved_month}月 失敗：{exc}"
                    self._refresh_error_banner()
            self._update_status_badges()

        visible_scope = (
            (solved_year, solved_month) == (self.current_year, self.current_month)
            and bool(new_result.target_week_keys)
            and set(new_result.target_week_keys).issubset(self._active_cycle_week_keys())
        )
        if not discarded and visible_scope and self._solve_show_popup and self.show_error_popup:
            if new_result.has_incumbent:
                msg = "AI 已完成初步排班，請開始人工微調，AI 不會介入。"
                target_wks = set(new_result.target_week_keys or [])
                in_scope_rows = [
                    r for r in (new_result.weekly_quota_rows or [])
                    if not target_wks or r.get("week_key") in target_wks
                ]
                has_under12 = any(
                    bool(r.get("proviso_11_applied", False))
                    or (
                        r.get("required_clinics") == HARD_WEEKLY_CLINIC_CAP
                        and int(r.get("actual_clinics", 0)) < HARD_WEEKLY_CLINIC_CAP
                    )
                    for r in in_scope_rows
                )
                has_neg_target = any(bool(r.get("negative_target", False)) for r in in_scope_rows)
                if has_under12:
                    msg += "\n\n⚠ 提示：人力過剩，部分助理本週 12 診未排滿（已放行，請人工微調）。"
                if has_neg_target:
                    msg += "\n\n⚠ 提示：部分助理因休假／國假折抵後小於 0（已歸 0 不排診），請人工處理。"
                QtWidgets.QMessageBox.information(
                    self,
                    "排班完成",
                    msg,
                )
            elif new_result.status == "CANCELLED":
                pass
            elif new_result.solve_mode == "formal":
                box = QtWidgets.QMessageBox(self)
                box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
                box.setWindowTitle("無法產生符合規則的正式班表")
                box.setText("嚴格正式規則下無法直接排滿，是否改以試算模式產生初步班表供人工微調？")
                btn_diag = box.addButton("🔍 執行協調診斷試算", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
                box.addButton("關閉", QtWidgets.QMessageBox.ButtonRole.RejectRole)
                box.setDefaultButton(btn_diag)
                box.exec()
                if box.clickedButton() == btn_diag:
                    QtCore.QTimer.singleShot(0, lambda: self.run_diagnostic_solve(show_popup=True))
            else:
                QtWidgets.QMessageBox.warning(
                    self,
                    "尚無可行初步班表",
                    "目前條件下無法產生初步班表，請先檢查休假或門診衝突後再試。",
                )

        callbacks = list(self._solve_done_callbacks)
        self._solve_done_callbacks.clear()
        for cb in callbacks:
            cb(final_out_result)

        if self._closing_pending:
            QtCore.QTimer.singleShot(0, self.close)

    def _on_worker_failed(self, solved_year: int, solved_month: int, err_msg: str) -> None:
        self._hide_solve_wait_dialog()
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
        """Pump Qt events until any active background solve finishes."""
        if not self._is_solving:
            return True
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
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
        try:
            timer.start(timeout_ms)
            if self._is_solving:
                loop.exec()
        finally:
            timer.stop()
            if _done in self._solve_done_callbacks:
                self._solve_done_callbacks.remove(_done)
            timer.deleteLater()
            loop.deleteLater()
        return bool(completed[0] and (not self._is_solving))

    def run_solve(
        self,
        time_limit_sec: float = 10.0,
        show_popup: bool = False,
        wait_timeout_ms: Optional[int] = None,
        solve_mode: str = "trial",
        target_week_keys: Optional[list[str]] = None,
    ) -> Optional[ScheduleResult]:
        """Run solver on background QThread (supports 'formal' | 'diagnostic' | 'trial'), returning fresh result or None."""
        if self.state.finalized:
            return self.result
        eff_timeout_ms = (
            int(wait_timeout_ms)
            if wait_timeout_ms is not None
            else max(30000, int(time_limit_sec * 1000) + 20000)
        )
        eff_target_weeks = (
            list(target_week_keys) if target_week_keys is not None else self._active_cycle_week_keys()
        )
        if self._is_solving:
            done = self.wait_for_solve(timeout_ms=eff_timeout_ms)
            if not done:
                return None
            if (
                self.result is not None
                and self.result.solve_mode == solve_mode
                and check_result_freshness(
                    self.state, self.result, adjacent_states=self._adjacent_month_states(),
                    target_week_keys=eff_target_weeks,
                )[0]
                == "fresh"
            ):
                return self.result
        completed_box: list[Optional[ScheduleResult]] = []
        started = self.start_solve_async(
            time_limit_sec=time_limit_sec,
            show_popup=show_popup,
            on_complete=completed_box.append,
            solve_mode=solve_mode,
            target_week_keys=eff_target_weeks,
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

    def open_settings_dialog(
        self,
        initial_tab: Optional[QtWidgets.QWidget] = None,
        show_modal: bool = False,
    ) -> QtWidgets.QDialog:
        c_idx = self.get_active_cycle_index()
        if hasattr(self.doctor_maint_tab, "set_active_cycle"):
            try:
                if self.doctor_maint_tab.get_active_cycle() != c_idx:
                    self.doctor_maint_tab.set_active_cycle(c_idx, emit_signal=False)
            except Exception:
                pass
        if initial_tab is not None and self.settings_tabs.indexOf(initial_tab) >= 0:
            self.settings_tabs.setCurrentWidget(initial_tab)
        cur_sw = self.settings_tabs.currentWidget()
        self._refresh_widget(cur_sw)
        self._dirty_widgets.discard(cur_sw)
        if show_modal:
            self.settings_dialog.exec()
        else:
            self.settings_dialog.show()
            self.settings_dialog.raise_()
            self.settings_dialog.activateWindow()
        return self.settings_dialog

    def open_gaps_tab(self, week_key: Optional[str] = None) -> None:
        if hasattr(self.gaps_tab, "set_focus_week"):
            eff_wk = week_key or (self.schedule_tab.current_week_key() if hasattr(self, "schedule_tab") else None)
            self.gaps_tab.set_focus_week(eff_wk)
        self.open_settings_dialog(initial_tab=self.gaps_tab, show_modal=False)

    def _locate_and_open_gap_clinic(self, clinic_id: str):
        clinic = self.state.get_clinic(clinic_id)
        if clinic is None:
            return None
        if hasattr(self, "tabs") and hasattr(self, "schedule_tab"):
            self.tabs.setCurrentWidget(self.schedule_tab)
            self.schedule_tab.focus_week(clinic.date)
            dlg = self.schedule_tab.open_clinic_cell_editor(clinic_id, show_modal=False)
            if dlg is not None:
                dlg.show()
                dlg.raise_()
                dlg.activateWindow()
            return dlg
        return None

    def _ensure_fresh_result_for_output(
        self, action_label: str, week_keys: Optional[list[str]] = None
    ) -> bool:
        """Ensure a verified fresh result exists before Print/Excel output (never silently running trial)."""
        if week_keys is None:
            week_keys = self._active_cycle_week_keys()
        if check_result_freshness(
            self.state, self._result_for_weeks(week_keys), adjacent_states=self._adjacent_month_states(),
            target_week_keys=week_keys,
        )[0] == "fresh":
            return True
        if not self.show_error_popup:
            return False

        if not any(week_key_for_date(c.date) in week_keys for c in self.state.active_clinics()):
            if self.state.finalized:
                QtWidgets.QMessageBox.information(
                    self,
                    "本週期無開診門診",
                    f"所選週次無開診門診（或已全數停診），且已定案鎖死無最新空白結果可供{action_label}。",
                )
                return False
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Icon.Question)
            box.setWindowTitle("本週期無開診門診")
            box.setText(
                f"所選週次無開診門診（或已全數停診），尚未產生對應的試排空白結果。\n"
                f"是否要建立「試排空白預覽」後繼續{action_label}？"
            )
            btn_blank_trial = box.addButton("🧪 試排空白預覽", QtWidgets.QMessageBox.ButtonRole.ActionRole)
            btn_cancel = box.addButton("取消", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cancel)
            box.exec()
            if box.clickedButton() == btn_blank_trial:
                res = self.run_solve(show_popup=False, solve_mode="trial", target_week_keys=week_keys)
                return res is not None
            return False

        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Icon.Question)
        box.setWindowTitle("班表尚未重算或已過期")
        box.setText(
            f"目前的排班結果已過期、未產生或缺少驗證指紋，無法直接{action_label}。\n"
            "請選擇要重新執行的排班模式（試排輸出將明確標示「試排試算」）："
        )
        btn_formal = box.addButton("⚡ 執行正式排班後輸出", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        btn_trial = box.addButton("🧪 以試排試算後輸出", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        btn_cancel = box.addButton("取消", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_formal)
        box.exec()

        clicked = box.clickedButton()
        if clicked == btn_formal:
            res = self.run_solve(show_popup=False, solve_mode="formal", target_week_keys=week_keys)
            if res is None or not res.has_incumbent:
                if res is not None:
                    QtWidgets.QMessageBox.warning(
                        self,
                        "無法產生符合規則的正式班表",
                        f"{res.formal_status_message or res.status_label}\n\n請先補齊條件或改用協調診斷／試排模式檢視。",
                    )
                return False
            return True
        elif clicked == btn_trial:
            res = self.run_solve(show_popup=False, solve_mode="trial", target_week_keys=week_keys)
            return res is not None
        return False

    def open_print_preview(self, focus_week_key: Optional[str] = None, week_keys: Optional[list[str]] = None) -> None:
        active_wks = sorted({week_key_for_date(wk) for wk in week_keys}) if week_keys is not None else self._active_cycle_week_keys()
        if not self._ensure_fresh_result_for_output("預覽列印", active_wks):
            return
        init_wk = week_key_for_date(focus_week_key) if focus_week_key else None
        dlg_kwargs = {
            "adjacent_states": self._adjacent_month_states(),
            "initial_week_key": init_wk,
            "week_keys": active_wks,
        }
        dlg = PrintPreviewDialog(
            self,
            self.state,
            self._result_for_weeks(active_wks),
            **dlg_kwargs,
        )
        dlg.exec()

    def export_excel(self, filepath: Optional[str] = None, week_keys: Optional[list[str]] = None) -> Optional[str]:
        eff_wks = sorted({week_key_for_date(wk) for wk in week_keys}) if week_keys is not None else self._active_cycle_week_keys()
        if not self._ensure_fresh_result_for_output("匯出 Excel", eff_wks):
            return None
        result = self._result_for_weeks(eff_wks)
        if result is None:
            return None
        if filepath is None:
            c_idx = cycle_index_for_date(eff_wks[0]) if eff_wks else self.get_active_cycle_index()
            cs, ce = cycle_date_range(c_idx)
            default_name = str(
                app_export_dir() / f"第{c_idx}週期_{cs.strftime('%Y%m%d')}-{ce.strftime('%Y%m%d')}_牙科助理變形班表.xlsx"
            )
            filepath, _ = QtWidgets.QFileDialog.getSaveFileName(self, "匯出班表 Excel", default_name, "Excel 活頁簿 (*.xlsx)")
            if not filepath:
                return None
        try:
            out = export_schedule_to_excel(
                self.state,
                result,
                filepath,
                adjacent_states=self._adjacent_month_states(),
                week_keys=eff_wks,
            )
            if self.show_error_popup:
                if result.solve_mode == "manual":
                    status_tag = "人工確認班表（手動調整）"
                elif result.formal_passed:
                    status_tag = "正式班表（已通過）"
                elif result.is_diagnostic:
                    status_tag = "協調診斷試算（未通過正式規則）"
                else:
                    status_tag = "試排試算（未經正式驗證）"
                QtWidgets.QMessageBox.information(
                    self,
                    "匯出成功",
                    f"已成功匯出 Excel 班表（{status_tag}）：\n{out}",
                )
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
        self._auto_populated_cycles.clear()
        self.state = create_demo_state()
        self.result = None
        self.prev_result = None
        self._on_active_cycle_changed(default_cycle_index_for_state(self.state))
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

    def set_month_finalized(self, year: int, month: int, finalized: bool) -> bool:
        """Lock/finalize (requiring formal_passed + full-month coverage + cross-month freshness) or unlock."""
        if (year, month) == (self.current_year, self.current_month):
            if finalized:
                try:
                    finalize_month_state(
                        self.state,
                        require_formal_result=True,
                        adjacent_states=self._adjacent_month_states(year, month),
                    )
                except ValueError as exc:
                    if self.show_error_popup:
                        QtWidgets.QMessageBox.warning(self, "無法定案鎖死", str(exc))
                    return False
            else:
                self.state.finalized = False
                self.state.finalized_at = ""
            self.save_current_state()
            if finalized:
                self._sync_next_month_carryover(self.state)
            self.refresh_all()
            return True

        p = state_path_for_month(self.state_dir, year, month)
        if not p.exists():
            return False
        st = load_state(str(p))
        if finalized:
            try:
                finalize_month_state(
                    st,
                    require_formal_result=True,
                    adjacent_states=self._adjacent_month_states(year, month),
                )
            except ValueError as exc:
                if self.show_error_popup:
                    QtWidgets.QMessageBox.warning(self, "無法定案鎖死", str(exc))
                return False
        else:
            st.finalized = False
            st.finalized_at = ""
        save_state(st, str(p))
        if finalized:
            self._sync_next_month_carryover(st)
        self._dirty_widgets.add(self.history_tab)
        return True

    def finalize_current_and_advance_next_month(
        self,
        copy_weekday_pattern: bool = True,
        confirm: bool = False,
    ) -> tuple[int, int]:
        """Finalize & lock current month's formal-passed schedule, create/sync next month, and switch."""
        if confirm:
            ans = QtWidgets.QMessageBox.question(
                self,
                "結算定案並進入下個月",
                f"確定要將 {self.current_year} 年 {self.current_month} 月正式通過的班表定案鎖死，"
                "並自動建立／更新下個月差額結轉後切換過去嗎？\n（已建立的未來月份門診與請假會完整保留；定案後仍可在「歷史班表與年度統計」查閱、列印或匯出。）",
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return (self.current_year, self.current_month)

        try:
            finalize_month_state(
                self.state,
                require_formal_result=True,
                adjacent_states=self._adjacent_month_states(self.current_year, self.current_month),
            )
        except ValueError as exc:
            if self.show_error_popup:
                QtWidgets.QMessageBox.warning(self, "無法結算定案", str(exc))
            return (self.current_year, self.current_month)

        self.save_current_state()

        ny, nm = add_months(self.current_year, self.current_month, 1)
        next_path = state_path_for_month(self.state_dir, ny, nm)
        if not next_path.exists():
            tpl = load_default_doctor_schedule_template(self.state_dir)
            leave_tpl = load_default_assistant_leave_template(self.state_dir)
            next_st = create_month_state_from_template(
                self.state,
                ny,
                nm,
                copy_weekday_pattern=copy_weekday_pattern,
                source_cycle_index=self.get_active_cycle_index(),
                default_template=tpl,
                default_leave_template=leave_tpl,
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
                    f"⚠️ {self.state.year} 年官方完整國定假日／補假尚未內建（春節等農曆假日需手動設定）— 請點擊右側確認假日。"
                )
        if hasattr(self, "btn_solve") and not self._is_solving:
            self.btn_solve.setEnabled(not self.state.finalized)

        active_wks = self._active_cycle_week_keys()
        cyc_set = set(active_wks)
        c_idx = cycle_index_for_date(active_wks[0]) if active_wks else self.get_active_cycle_index()
        cyc_range_str = format_cycle_date_range(c_idx)
        title = f"牙科助理智慧排班 v{__version__}"
        self.setWindowTitle(f"牙科助理智慧排班系統 v{__version__} — 第 {c_idx} 週期 ({cyc_range_str} 四週變形)")
        self.title_lbl.setText(f"🦷 {title}")
        self.demo_pill.setVisible(False)

        saved = list_saved_months(self.state_dir)
        self.month_cb.blockSignals(True)
        self.month_cb.clear()
        cur_i = 0
        for idx, (y, m) in enumerate(saved):
            item_c = default_cycle_index_for_ym(y, m)
            self.month_cb.addItem(f"第 {item_c} 週期｜{format_cycle_date_range(item_c)}", (y, m))
            if (y, m) == (self.current_year, self.current_month):
                cur_i = idx
        self.month_cb.setCurrentIndex(cur_i)
        self.month_cb.blockSignals(False)

        cyc_clinic_cnt = sum(
            1 for c in self.state.active_clinics() if week_key_for_date(c.date) in cyc_set
        )
        self.clinics_badge.setText(f"本週期 {cyc_clinic_cnt} 診")
        if hasattr(self, "cycle_status_pill"):
            self.cycle_status_pill.setText(f"🔄 第 {c_idx} 週期 ({cyc_range_str} 四週變形)")
        if hasattr(self, "holiday_btn"):
            nat_hols = [d for d in sync_national_holidays(self.state) if week_key_for_date(d) in cyc_set]
            if nat_hols:
                self.holiday_btn.setText(f"🎌 國定假日({len(nat_hols)}日)")
            elif not is_holiday_calendar_supported(self.state.year) and not self.state.holidays_confirmed:
                self.holiday_btn.setText("🎌 假日待確認")
            else:
                self.holiday_btn.setText("🎌 國定假日(無)")

        if self._is_solving:
            self.optimality_badge.setText("⏳ 排班運算中...")
            self.optimality_badge.setStyleSheet(
                f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-weight:700; padding:2px 9px; border-radius:6px;"
            )
            return

        cycle_result = self._active_cycle_result()
        if cycle_result is None:
            self.optimality_badge.setText("尚未排班（點擊「⚡ 正式排班」）")
            self.optimality_badge.setStyleSheet(
                f"background:{COLORS['bg']}; color:{COLORS['text_muted']}; font-weight:700; padding:2px 9px; border-radius:6px;"
            )
            self.summary_badge.setText("")
            self.diff_status_lbl.setText("")
            if hasattr(self, "btn_gap_shortcut"):
                self.btn_gap_shortcut.setVisible(False)
        else:
            freshness, fresh_reason = check_result_freshness(
                self.state, cycle_result, adjacent_states=self._adjacent_month_states()
            )
            if freshness != "fresh":
                r = cycle_result
                badge_txt = (
                    "⚠️ 缺少驗證指紋，請重新排班"
                    if freshness == "unverified"
                    else f"⚠️ {fresh_reason}（請重新排班）"
                )
                self.optimality_badge.setText(badge_txt)
                self.optimality_badge.setStyleSheet(
                    f"background:{COLORS['danger_soft']}; color:#991B1B; font-weight:700; padding:2px 9px; border-radius:6px;"
                )
                self.summary_badge.setText(
                    f"舊版/未驗證結果：{r.complete_clinics}/{r.total_clinics} 診（禁止直接匯出）"
                )
                self.summary_badge.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
                self.diff_status_lbl.setText("")
                if hasattr(self, "btn_gap_shortcut"):
                    self.btn_gap_shortcut.setVisible(False)
                return
            r = cycle_result
            cyc_quota_rows = [
                row for row in r.weekly_quota_rows if row.get("week_key") in cyc_set
            ]
            sf_clinics, sf_rows = compute_shortfall_totals(cyc_quota_rows)
            gap_clinics, gap_seats = compute_gap_shortage_totals(r.gaps)

            if r.solve_mode == "formal" and r.formal_passed:
                if gap_clinics > 0:
                    opt_bg, opt_fg = COLORS["warning_soft"], "#92400E"
                    badge_lbl = f"⚠ 初版已排（仍有門診待補人）"
                else:
                    opt_bg, opt_fg = COLORS["success_soft"], "#065F46"
                    badge_lbl = f"✅ 正式班表通過 ({r.solve_time_sec:.2f}s)"
            elif r.solve_mode == "manual":
                if gap_clinics > 0:
                    opt_bg, opt_fg = COLORS["warning_soft"], "#92400E"
                    badge_lbl = "📝 已人工調整（仍有門診缺口）"
                elif sf_clinics > 0 or len(r.conflicts) > 0:
                    opt_bg, opt_fg = COLORS["warning_soft"], "#92400E"
                    badge_lbl = "📝 已人工調整（尚有目標差額／衝突）"
                else:
                    opt_bg, opt_fg = "#EFF6FF", "#1D4ED8"
                    badge_lbl = "📝 已人工調整（無缺口）"
            elif r.is_diagnostic or r.solve_mode == "diagnostic":
                opt_bg, opt_fg = COLORS["warning_soft"], "#92400E"
                badge_lbl = f"🔍 協調診斷試算（非正式）({r.solve_time_sec:.2f}s)"
            elif r.solve_mode == "formal" and not r.formal_passed:
                opt_bg, opt_fg = COLORS["danger_soft"], "#991B1B"
                badge_lbl = "⛔ 無法產生符合規則的正式班表"
            elif not r.has_incumbent or r.status in ("UNKNOWN", "INFEASIBLE", "CANCELLED", "MODEL_INVALID"):
                opt_bg, opt_fg = COLORS["danger_soft"], "#991B1B"
                badge_lbl = f"{r.status_label} ({r.solve_time_sec:.2f}s)"
            else:
                opt_bg = COLORS["success_soft"] if r.is_proven_optimal else COLORS["warning_soft"]
                opt_fg = "#065F46" if r.is_proven_optimal else "#92400E"
                badge_lbl = f"{r.status_label} ({r.solve_time_sec:.2f}s)"

            is_full_scope = set(r.target_week_keys) == cyc_set
            scope_tag = "整週期 4週" if is_full_scope else "部分週次"
            if not is_full_scope:
                badge_lbl += "（部分週次）"
            self.optimality_badge.setText(badge_lbl)
            self.optimality_badge.setStyleSheet(
                f"background:{opt_bg}; color:{opt_fg}; font-weight:700; padding:2px 9px; border-radius:6px;"
            )

            sum_fg = COLORS["danger"] if (gap_clinics > 0 or r.conflicts or sf_clinics > 0) else COLORS["success"]
            gap_part = f"缺人診次：{gap_clinics} 診" + (f"（缺 {gap_seats} 人次）" if gap_seats > 0 else "")
            if sf_clinics > 0:
                sf_str = f" ｜ 週差額：{sf_clinics} 班（{sf_rows} 人週）"
            elif r.solve_mode == "manual" or r.is_diagnostic:
                sf_str = " ｜ 週差額：0 班"
            else:
                sf_str = ""
            self.summary_badge.setText(
                f"[{scope_tag}] 完整：{r.complete_clinics}/{r.total_clinics} 診 ｜ {gap_part} ｜ 衝突：{len(r.conflicts)}{sf_str}"
            )
            self.summary_badge.setStyleSheet(f"color:{sum_fg}; font-weight:700;")

            if hasattr(self, "btn_gap_shortcut"):
                self.btn_gap_shortcut.setVisible(True)
                if gap_clinics > 0:
                    seat_tail = f"（缺 {gap_seats} 人次）" if gap_seats > 0 else ""
                    self.btn_gap_shortcut.setText(f"🚨 缺人診次：{gap_clinics} 診{seat_tail} · 點此處理")
                    self.btn_gap_shortcut.setStyleSheet(
                        "QPushButton { background:#FEE2E2; color:#B91C1C; border:1px solid #FCA5A5; "
                        "font-weight:700; padding:2px 9px; border-radius:6px; }"
                        "QPushButton:hover { background:#FECACA; }"
                    )
                else:
                    self.btn_gap_shortcut.setText("✅ 缺人診次：0 診")
                    self.btn_gap_shortcut.setStyleSheet(
                        "QPushButton { background:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; "
                        "font-weight:700; padding:2px 9px; border-radius:6px; }"
                        "QPushButton:hover { background:#D1FAE5; }"
                    )
            if r.diff:
                cnt_chg = len(r.diff.affected_clinics)
                self.diff_status_lbl.setText(f"🔄 異動 {cnt_chg} 診" if cnt_chg else "🔄 無異動")
                self.diff_status_lbl.setToolTip(r.diff.summary_text)
            else:
                self.diff_status_lbl.setText("")
                self.diff_status_lbl.setToolTip("")

    def refresh_all(self) -> None:
        self._update_status_badges()
        self._refresh_widget(self.schedule_tab)
        self._refresh_widget(self.calendar_tab)
        self._refresh_widget(self.doctor_maint_tab)
        self._refresh_widget(self.gaps_tab)
        self._mark_all_widgets_dirty(exclude=None)
        self._dirty_widgets.discard(self.schedule_tab)
        self._dirty_widgets.discard(self.calendar_tab)
        self._dirty_widgets.discard(self.doctor_maint_tab)
        self._dirty_widgets.discard(self.gaps_tab)
        if self.settings_dialog.isVisible():
            cur_sw = self.settings_tabs.currentWidget()
            self._refresh_widget(cur_sw)
            self._dirty_widgets.discard(cur_sw)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if hasattr(self, "settings_dialog") and self.settings_dialog.isVisible():
            self.settings_dialog.close()
        self._hide_solve_wait_dialog()
        if self._solve_thread is not None and self._solve_thread.isRunning():
            self._closing_pending = True
            self._cancel_solve_event.set()
            self._solve_thread.quit()
            if not self._solve_thread.wait(1500):
                self.optimality_badge.setText("⏳ 正在安全中止排班運算並關閉視窗...")
                event.ignore()
                return
        self._cleanup_solve_thread()
        super().closeEvent(event)


def run_qt_app(
    state_dir: Optional[Union[str, Path]] = None,
    *,
    splash: Optional[QtWidgets.QWidget] = None,
    splash_start_ts: Optional[float] = None,
    splash_min_sec: float = 1.0,
    instance_guard: Optional[object] = None,
    enforce_single_instance: bool = True,
    show_splash: bool = True,
    require_start_click: bool = True,
    exec_loop: Optional[bool] = None,
    use_guided_portal: bool = False,
) -> int:
    """Launch the cross-platform PySide6 native desktop application."""
    from app_startup import (
        SingleInstanceGuard,
        StartupSplashScreen,
        show_already_running_warning,
        wait_remaining_splash,
    )

    app = QtWidgets.QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("智慧牙科助理排班系統")
    app.setApplicationDisplayName("智慧牙科助理排班系統")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("DentalScheduler")
    app.setStyle("Fusion")
    app.setStyleSheet(build_app_stylesheet(1.0))

    icon_path = app_icon_path()
    if icon_path.exists():
        app.setWindowIcon(QtGui.QIcon(str(icon_path)))

    owned_guard: Optional[SingleInstanceGuard] = None
    if instance_guard is None and enforce_single_instance:
        owned_guard = SingleInstanceGuard()
        if not owned_guard.acquire():
            show_already_running_warning()
            return 0

    try:
        if splash is None and show_splash:
            splash_start_ts = time.monotonic()
            splash = StartupSplashScreen()
            splash.show()
            app.processEvents()

        if use_guided_portal:
            from .guided_portal import GuidedPortalWindow

            win: QtWidgets.QWidget = GuidedPortalWindow(state_dir=state_dir)
        else:
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True)
        if splash is not None:
            wait_remaining_splash(
                splash_start_ts if splash_start_ts is not None else time.monotonic(),
                min_seconds=splash_min_sec,
            )
            if hasattr(splash, "set_ready"):
                splash.set_ready(True)
            if require_start_click and hasattr(splash, "wait_for_start"):
                proceed = splash.wait_for_start()
                if not proceed:
                    splash.close()
                    splash.deleteLater()
                    win.close()
                    return 0
            splash.close()
            splash.deleteLater()

        win.show()
        win.raise_()
        win.activateWindow()

        should_exec = owns_app if exec_loop is None else exec_loop
        if should_exec:
            return app.exec()
        return 0
    finally:
        if owned_guard is not None:
            owned_guard.release()
