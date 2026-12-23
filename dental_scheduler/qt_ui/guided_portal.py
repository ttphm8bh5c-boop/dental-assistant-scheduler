"""Guided Role Portal (Qt 6): Home -> Assistant Picker / Single-Assistant 4-Week Leave -> Leader Mode."""

from __future__ import annotations

import calendar
import copy
import datetime as dt
import inspect
from pathlib import Path
from typing import Any, Callable, Optional, Union

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    Assistant,
    MONTH,
    YEAR,
    _cycle_has_clinics,
    _cycle_has_leave_or_locks,
    apply_assistant_leave_template_to_cycle,
    apply_doctor_schedule_template_to_cycle,
    apply_roster_and_credentials_to_state,
    assistant_cycle_off_progress,
    assistant_week_off_status,
    auto_finalize_past_months,
    copy_cycle_clinics,
    copy_cycle_leave_and_locks,
    create_demo_state,
    create_month_state_from_template,
    cycle_date_range,
    cycle_index_for_date,
    date_data_status,
    default_cycle_index_for_state,
    default_holidays_for_cycle,
    format_week_label,
    is_assistant_cycle_locked,
    load_default_assistant_leave_template,
    load_default_doctor_schedule_template,
    load_roster_authority,
    load_state,
    save_state,
    set_assistant_annual_leave,
    set_assistant_cycle_locked,
    set_assistant_scheduled_off,
    set_assistant_week_no_off,
    short_holiday_label,
    state_path_for_month,
    sync_national_holidays,
    verify_assistant_pin,
    verify_leader_pin,
    week_key_for_date,
    weeks_in_cycle,
)
from .theme import (
    COLORS,
    LEAVE_CATEGORY_STYLES,
    app_data_dir,
    app_icon_path,
    build_app_stylesheet,
    clear_layout,
    format_short_date,
)


PAGE_HOME = 0
PAGE_PICKER = 1
PAGE_ASSISTANT = 2

WEEKDAY_HEADERS = ["日", "一", "二", "三", "四", "五", "六"]
MIN_CYCLE_OFF_DAYS_TO_LOCK = 2


def _assistant_cycle_lock_progress(
    state: AppState, asst: Assistant, cycle_idx: int
) -> tuple[int, int, list[str], int, int]:
    """Return (done_wks, total_wks, miss_wks, cycle_off_days, lock_progress) for `cycle_idx`."""
    c_idx = max(1, int(cycle_idx or 1))
    cs, ce = cycle_date_range(c_idx)
    cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
    cycle_off_days = sum(1 for d in set(asst.scheduled_off_dates) if cs_iso <= d <= ce_iso)
    done_wks, total_wks, miss_wks = assistant_cycle_off_progress(state, asst, c_idx)
    lock_progress = max(done_wks, cycle_off_days)
    return done_wks, total_wks, miss_wks, cycle_off_days, lock_progress


def _cycle_grid_sun_sat(cycle_idx: int) -> list[list[str]]:
    """Return 4x7 Sun..Sat ISO date grid for 4-week `cycle_idx`."""
    c_start, _c_end = cycle_date_range(max(1, int(cycle_idx)))
    return [[(c_start + dt.timedelta(days=w * 7 + d)).isoformat() for d in range(7)] for w in range(4)]


class _PortalCellFrame(QtWidgets.QFrame):
    """Clickable & keyboard-accessible calendar cell frame."""

    clicked = QtCore.Signal()
    navigateRequested = QtCore.Signal(int, int)

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
            self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key in (QtCore.Qt.Key.Key_Space, QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            self.clicked.emit()
            event.accept()
            return
        if key == QtCore.Qt.Key.Key_Left:
            self.navigateRequested.emit(0, -1)
            event.accept()
            return
        if key == QtCore.Qt.Key.Key_Right:
            self.navigateRequested.emit(0, 1)
            event.accept()
            return
        if key == QtCore.Qt.Key.Key_Up:
            self.navigateRequested.emit(-1, 0)
            event.accept()
            return
        if key == QtCore.Qt.Key.Key_Down:
            self.navigateRequested.emit(1, 0)
            event.accept()
            return
        super().keyPressEvent(event)


class _PinPromptDialog(QtWidgets.QDialog):
    """Clean numeric PIN authentication modal with keypad and inline error feedback."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget],
        *,
        title: str,
        subtitle: str,
        expected_len: int,
        verify_fn: Callable[[str], bool],
        accent_color: str = "#7C3AED",
    ):
        super().__init__(parent)
        self._expected_len = int(expected_len)
        self._verify_fn = verify_fn
        self.setWindowTitle(title)
        self.setModal(True)
        self.setFixedWidth(360)
        self.setStyleSheet("QDialog { background:#FFFFFF; }")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)

        hdr = QtWidgets.QLabel(f"🔐 {title}")
        hdr.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        hdr.setStyleSheet(f"font-size:13.5pt; font-weight:800; color:{COLORS['text']};")
        lay.addWidget(hdr)

        sub = QtWidgets.QLabel(subtitle)
        sub.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size:9.2pt; color:{COLORS['text_muted']};")
        lay.addWidget(sub)

        self.pin_edit = QtWidgets.QLineEdit()
        self.pin_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.pin_edit.setMaxLength(self._expected_len)
        self.pin_edit.setValidator(
            QtGui.QRegularExpressionValidator(QtCore.QRegularExpression(rf"^\d{{0,{self._expected_len}}}$"))
        )
        self.pin_edit.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.pin_edit.setPlaceholderText(f"請輸入 {self._expected_len} 位數字密碼")
        self.pin_edit.setMinimumHeight(46)
        self.pin_edit.setStyleSheet(
            f"QLineEdit {{ font-size:18pt; font-weight:800; letter-spacing:6px; "
            f"border:2px solid {accent_color}; border-radius:10px; background:#F8FAFC; color:{COLORS['text']}; }}"
        )
        self.pin_edit.returnPressed.connect(self.try_accept)
        lay.addWidget(self.pin_edit)

        self.err_lbl = QtWidgets.QLabel("")
        self.err_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.err_lbl.setVisible(False)
        self.err_lbl.setStyleSheet("font-size:9pt; font-weight:700; color:#DC2626;")
        lay.addWidget(self.err_lbl)

        pad = QtWidgets.QGridLayout()
        pad.setSpacing(8)
        keys = [
            ("1", "1"), ("2", "2"), ("3", "3"),
            ("4", "4"), ("5", "5"), ("6", "6"),
            ("7", "7"), ("8", "8"), ("9", "9"),
            ("清除", "CLEAR"), ("0", "0"), ("⌫", "BACK"),
        ]
        for idx, (lbl, act) in enumerate(keys):
            btn = QtWidgets.QPushButton(lbl)
            btn.setMinimumHeight(42)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet(
                "QPushButton { background:#F1F5F9; color:#0F172A; border:1px solid #CBD5E1; "
                "border-radius:8px; font-size:11.5pt; font-weight:700; }"
                "QPushButton:hover { background:#E2E8F0; }"
            )
            btn.clicked.connect(lambda _c=False, a=act: self._on_keypad(a))
            pad.addWidget(btn, idx // 3, idx % 3)
        lay.addLayout(pad)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(10)
        self.btn_cancel = QtWidgets.QPushButton("取消")
        self.btn_cancel.setMinimumHeight(40)
        self.btn_cancel.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setStyleSheet(
            "QPushButton { background:#FFFFFF; color:#334155; border:1px solid #CBD5E1; "
            "border-radius:8px; font-weight:700; }"
            "QPushButton:hover { background:#F8FAFC; }"
        )
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_ok = QtWidgets.QPushButton("確認進入")
        self.btn_ok.setMinimumHeight(40)
        self.btn_ok.setDefault(True)
        self.btn_ok.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_ok.setStyleSheet(
            f"QPushButton {{ background:{accent_color}; color:#FFFFFF; border:none; "
            "border-radius:8px; font-weight:800; }"
        )
        self.btn_ok.clicked.connect(self.try_accept)
        btns.addWidget(self.btn_cancel, 1)
        btns.addWidget(self.btn_ok, 2)
        lay.addLayout(btns)

        self.pin_edit.setFocus()

    def _on_keypad(self, action: str) -> None:
        self.err_lbl.setVisible(False)
        cur = self.pin_edit.text()
        if action == "CLEAR":
            self.pin_edit.clear()
        elif action == "BACK":
            self.pin_edit.setText(cur[:-1])
        elif len(cur) < self._expected_len:
            self.pin_edit.setText(cur + action)

    def try_accept(self) -> bool:
        entered = self.pin_edit.text().strip()
        if len(entered) == self._expected_len and self._verify_fn(entered):
            self.accept()
            return True
        self.err_lbl.setText(f"❌ 密碼錯誤，請輸入正確的 {self._expected_len} 位數密碼")
        self.err_lbl.setVisible(True)
        self.pin_edit.clear()
        self.pin_edit.setFocus()
        return False


class GuidedPortalWindow(QtWidgets.QMainWindow):
    """Role-guided entry portal for assistants (single-person 4-week leave) and排班 Leader."""

    PAGE_HOME = PAGE_HOME
    PAGE_PICKER = PAGE_PICKER
    PAGE_ASSISTANT = PAGE_ASSISTANT

    def __init__(
        self,
        state_dir: Optional[Union[str, Path]] = None,
        show_popups: bool = True,
    ):
        super().__init__()
        self.state_dir = Path(state_dir) if state_dir is not None else app_data_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.show_popups = bool(show_popups)
        self.show_error_popup = self.show_popups

        self._active_assistant_name: str = ""
        self._click_mode: str = "scheduled_off"
        self._override_reminder: str = ""
        self._leader_window: Optional[QtWidgets.QMainWindow] = None
        self._picker_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._cal_cells: dict[str, _PortalCellFrame] = {}
        self._cal_cell_widgets: dict[str, dict[str, QtWidgets.QLabel]] = {}
        self._cal_grid_coords: dict[tuple[int, int], _PortalCellFrame] = {}
        self._week_status_badges: list[QtWidgets.QLabel] = []
        self._cal_grid_cycle: int = 0
        self._corrupt_file_guard: Optional[Path] = None
        self._last_load_error: Optional[tuple[Path, str]] = None
        self._authority_load_error: Optional[str] = None
        self._dirty_unsaved: bool = False
        self._last_save_error: Optional[str] = None
        self._active_cycle: int = 1

        auto_finalize_past_months(self.state_dir)
        self.state: AppState = self._load_or_init_state()
        self._active_cycle = default_cycle_index_for_state(self.state)

        self.setWindowTitle("牙科助理智慧排班 — 角色入口")
        icon_path = app_icon_path()
        if icon_path.exists():
            self.setWindowIcon(QtGui.QIcon(str(icon_path)))
        self.setStyleSheet(
            build_app_stylesheet(1.0)
            + "\nQMainWindow, QStackedWidget { background:#F4F7FB; }"
        )

        self.stack = QtWidgets.QStackedWidget()
        self.setCentralWidget(self.stack)

        self.page_home = self._build_home_page()
        self.page_picker = self._build_picker_page()
        self.page_assistant = self._build_assistant_page()

        self.stack.addWidget(self.page_home)
        self.stack.addWidget(self.page_picker)
        self.stack.addWidget(self.page_assistant)

        self._apply_initial_geometry()
        self._refresh_picker_page()
        self.open_home()
        if self._corrupt_file_guard is not None and self.show_popups:
            err_path, err_msg = self._last_load_error or (self._corrupt_file_guard, "檔案讀取失敗")
            QtWidgets.QMessageBox.critical(
                self,
                "排班檔案讀取失敗（已保護原檔）",
                f"無法讀取「{err_path.name}」：{err_msg}\n\n系統已保留原檔且鎖定自動寫入，請先復原或修復檔案後再繼續。",
            )
        if self._authority_load_error is not None and self.show_popups:
            QtWidgets.QMessageBox.warning(
                self,
                "權威名單檔讀取失敗",
                f"無法讀取「portal_authority.json」：{self._authority_load_error}\n\n已改用目前月份排班檔的資料顯示。",
            )

    def _apply_initial_geometry(self) -> None:
        self.setMinimumSize(0, 0)
        screen = QtGui.QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            min_w = min(800, avail.width())
            min_h = min(600, avail.height())
            w = min(1180, avail.width(), max(min_w, int(avail.width() * 0.80)))
            h = min(820, avail.height(), max(min_h, int(avail.height() * 0.82)))
            self.resize(w, h)
            self.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)
        else:
            self.resize(1060, 740)

    def _target_year_month_for_cycle(self, cycle_idx: Optional[int] = None) -> tuple[int, int]:
        c_idx = max(1, int(cycle_idx or getattr(self, "_active_cycle", 1) or 1))
        _cs, ce = cycle_date_range(c_idx)
        return (ce.year, ce.month)

    def _state_file_path(self, cycle_idx: Optional[int] = None) -> Path:
        year, month = self._target_year_month_for_cycle(cycle_idx)
        return state_path_for_month(self.state_dir, year, month)

    def _scheduling_assistants(self, state: Optional[AppState] = None) -> list[Assistant]:
        """Return only active, non-archived, non-trainee assistants who participate in scheduling."""
        st = state or self.state
        eligible = [a for a in st.active_assistants() if not getattr(a, "is_trainee", False)]
        if state is None:
            resolved = self._resolve_authoritative_roster_and_credentials(exclude_path=self._state_file_path())
            if resolved is not None:
                _leader_pin, auth_assts = resolved
                auth_names = {
                    n
                    for n, a in auth_assts.items()
                    if a.active and not a.archived and not getattr(a, "is_trainee", False)
                }
                eligible = [a for a in eligible if a.name in auth_names]
        return eligible

    def _resolve_authoritative_roster_and_credentials(
        self,
        *,
        exclude_path: Optional[Path] = None,
    ) -> Optional[tuple[str, dict[str, Assistant]]]:
        """Return (leader_pin, assistants_map) from authoritative shared record, or newest valid state fallback."""
        try:
            auth = load_roster_authority(self.state_dir)
            self._authority_load_error = None
            if auth is not None:
                return (auth["leader_pin"], auth["assistants"])
        except Exception as exc:
            self._authority_load_error = str(exc)
            return None

        candidates: list[tuple[int, Path, AppState]] = []
        for pattern in ("state.json", "state_*.json"):
            for p in self.state_dir.glob(pattern):
                if not p.is_file():
                    continue
                try:
                    mtime_ns = p.stat().st_mtime_ns
                    st = load_state(str(p))
                except Exception:
                    continue
                candidates.append((mtime_ns, p, st))

        if not candidates:
            return None

        candidates.sort(key=lambda item: item[0], reverse=True)
        _mtime, latest_path, latest_state = candidates[0]
        if exclude_path is not None:
            try:
                if latest_path.resolve() == exclude_path.resolve():
                    return None
            except Exception:
                if str(latest_path) == str(exclude_path):
                    return None
        return (latest_state.leader_pin, latest_state.assistants)

    def _sync_roster_from_latest_saved(self, target_state: AppState, target_path: Path) -> bool:
        """Sync scheduling assistant roster & PINs onto non-finalized `target_state` safely."""
        if target_state.finalized:
            return False

        resolved = self._resolve_authoritative_roster_and_credentials(exclude_path=target_path)
        if resolved is None:
            return False

        leader_pin, src_assistants = resolved
        changed = apply_roster_and_credentials_to_state(
            target_state,
            leader_pin=leader_pin,
            src_assistants=src_assistants,
        )
        if changed:
            save_state(target_state, str(target_path))
        return changed

    def _resolve_base_state_for_new_month(self) -> AppState:
        cur = getattr(self, "state", None)
        if isinstance(cur, AppState):
            return cur
        base_path = state_path_for_month(self.state_dir, YEAR, MONTH)
        if base_path.exists():
            try:
                return load_state(str(base_path))
            except Exception:
                pass
        return create_demo_state()

    def _find_cycle_data_source_state(
        self,
        cycle_idx: int,
        *,
        exclude_path: Optional[Path] = None,
        predicate=None,
    ) -> Optional[AppState]:
        """Return the newest readable saved state matching `predicate` (default: leave/no-off/lock data) for `cycle_idx`."""
        has_data = predicate or _cycle_has_leave_or_locks
        candidates: list[tuple[int, AppState]] = []
        seen: set[str] = set()
        for pattern in ("state.json", "state_*.json"):
            for p in self.state_dir.glob(pattern):
                if not p.is_file():
                    continue
                key = str(p.resolve())
                if key in seen:
                    continue
                seen.add(key)
                if exclude_path is not None:
                    try:
                        if p.resolve() == exclude_path.resolve():
                            continue
                    except Exception:
                        pass
                try:
                    mtime_ns = p.stat().st_mtime_ns
                    st = load_state(str(p))
                except Exception:
                    continue
                if has_data(st, cycle_idx):
                    candidates.append((mtime_ns, st))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _base_state_with_cycle_data(self, cycle_idx: int, target_path: Path) -> AppState:
        """Base for a new month file; cycle data comes from whichever saved file actually holds it."""
        base_st = self._resolve_base_state_for_new_month()
        if _cycle_has_leave_or_locks(base_st, cycle_idx):
            return base_st
        src = self._find_cycle_data_source_state(cycle_idx, exclude_path=target_path)
        if src is None:
            return base_st
        merged = copy.deepcopy(base_st)
        copy_cycle_leave_and_locks(src, merged, cycle_idx)
        return merged

    def _carry_cycle_clinics_into_new_month(self, st: AppState, cycle_idx: int, target_path: Path) -> int:
        """Carry clinics already saved for `cycle_idx` in another file into the freshly created `st`.

        Saved clinics take precedence over any doctor-template clinics for the cycle (the template
        only fills a cycle that has no saved clinics anywhere). Sources are never mutated.
        """
        c_idx = max(1, int(cycle_idx))
        base_st = self._resolve_base_state_for_new_month()
        if _cycle_has_clinics(base_st, c_idx):
            src: Optional[AppState] = base_st
        else:
            src = self._find_cycle_data_source_state(
                c_idx, exclude_path=target_path, predicate=_cycle_has_clinics
            )
        if src is None:
            return 0
        cs, ce = cycle_date_range(c_idx)
        cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
        st.clinics = [c for c in st.clinics if not (cs_iso <= c.date <= ce_iso)]
        return copy_cycle_clinics(src, st, c_idx)

    def _maybe_populate_cycle_from_templates(self, st: AppState, cycle_idx: int) -> bool:
        if st.finalized:
            return False
        c_idx = max(1, int(cycle_idx))
        cs, ce = cycle_date_range(c_idx)
        cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
        last_ca = (st.last_result or {}).get("clinic_assignments") or {}
        if isinstance(last_ca, dict) and any(
            cs_iso <= str(cid).split("_", 1)[0] <= ce_iso for cid in last_ca
        ):
            return False
        cyc_results = st.cycle_results or {}
        for res_key in (weeks_in_cycle(c_idx)[0], str(c_idx)):
            if res_key in cyc_results:
                # Any saved result for this cycle (keyed by first week, as MainWindow stores it,
                # or legacy cycle index) means it was already solved -> never inject templates.
                return False
        changed = False

        has_clinics = any(cs_iso <= c.date <= ce_iso for c in st.active_clinics())
        if not has_clinics:
            tpl = load_default_doctor_schedule_template(self.state_dir)
            if tpl is not None and apply_doctor_schedule_template_to_cycle(st, tpl, c_idx, replace_existing=False) > 0:
                changed = True

        has_leave_or_lock = any(
            any(cs_iso <= d <= ce_iso for d in a.scheduled_off_dates)
            or any(cs_iso <= d <= ce_iso for d in a.annual_leave_dates)
            for a in st.assistants.values()
        ) or any(c_idx in (wks or []) for wks in (st.assistant_cycle_locks or {}).values())
        if not has_leave_or_lock:
            leave_tpl = load_default_assistant_leave_template(self.state_dir)
            if leave_tpl is not None and apply_assistant_leave_template_to_cycle(st, leave_tpl, c_idx, replace_existing=False) > 0:
                changed = True

        if c_idx >= 2 and not any(cs_iso <= d <= ce_iso for d in st.holiday_dates):
            cyc_hols = default_holidays_for_cycle(c_idx)
            if cyc_hols:
                st.holiday_dates.update(cyc_hols)
                sync_national_holidays(st)
                changed = True
        return changed

    def _load_or_init_state(self) -> AppState:
        c_idx = max(1, int(getattr(self, "_active_cycle", 1) or 1))
        target_year, target_month = self._target_year_month_for_cycle()
        p = state_path_for_month(self.state_dir, target_year, target_month)
        self._corrupt_file_guard = None
        self._last_load_error = None
        if p.exists():
            try:
                st = load_state(str(p))
                sync_national_holidays(st)
                roster_changed = self._sync_roster_from_latest_saved(st, p)
                tpl_changed = self._maybe_populate_cycle_from_templates(st, c_idx)
                if tpl_changed:
                    save_state(st, str(p))
                return st
            except Exception as exc:
                self._corrupt_file_guard = p
                self._last_load_error = (p, str(exc))
                if (target_year, target_month) == (YEAR, MONTH):
                    st_fallback = create_demo_state()
                else:
                    base_st = self._base_state_with_cycle_data(c_idx, p)
                    tpl = load_default_doctor_schedule_template(self.state_dir)
                    leave_tpl = load_default_assistant_leave_template(self.state_dir)
                    st_fallback = create_month_state_from_template(
                        base_st,
                        target_year,
                        target_month,
                        copy_weekday_pattern=(tpl is not None),
                        default_template=tpl,
                        default_leave_template=leave_tpl,
                        target_cycle_index=c_idx,
                    )
                    self._carry_cycle_clinics_into_new_month(st_fallback, c_idx, p)
                sync_national_holidays(st_fallback)
                return st_fallback
        if (target_year, target_month) == (YEAR, MONTH):
            st = create_demo_state()
        else:
            base_st = self._base_state_with_cycle_data(c_idx, p)
            tpl = load_default_doctor_schedule_template(self.state_dir)
            leave_tpl = load_default_assistant_leave_template(self.state_dir)
            st = create_month_state_from_template(
                base_st,
                target_year,
                target_month,
                copy_weekday_pattern=(tpl is not None),
                default_template=tpl,
                default_leave_template=leave_tpl,
                target_cycle_index=c_idx,
            )
            self._carry_cycle_clinics_into_new_month(st, c_idx, p)
        sync_national_holidays(st)
        self._sync_roster_from_latest_saved(st, p)
        save_state(st, str(p))
        return st

    def _reload_state(self) -> None:
        if self._dirty_unsaved:
            return
        self.state = self._load_or_init_state()

    def _guard_unsaved_navigation(self) -> bool:
        if not self._dirty_unsaved:
            return True
        if self.show_popups:
            QtWidgets.QMessageBox.warning(
                self,
                "尚有未儲存變更",
                self._last_save_error
                or "目前有尚未成功寫入磁碟的排休／鎖定變更，請先重試儲存成功後再切換畫面。",
            )
        return False

    def _save_current_state(self) -> bool:
        target_path = self._state_file_path()
        if self._corrupt_file_guard is not None and self._corrupt_file_guard == target_path:
            if self.show_popups:
                QtWidgets.QMessageBox.warning(
                    self,
                    "已阻止寫入",
                    f"原檔「{target_path.name}」讀取失敗尚未復原，已阻止寫入以免覆蓋原有資料。",
                )
            return False
        try:
            save_state(self.state, str(target_path))
            self._dirty_unsaved = False
            self._last_save_error = None
            return True
        except Exception as exc:
            self._dirty_unsaved = True
            self._last_save_error = f"儲存失敗，變更尚未寫入磁碟（{exc}），請重試儲存。"
            if self.show_popups:
                QtWidgets.QMessageBox.warning(self, "儲存失敗", self._last_save_error)
            return False

    # ------------------------------------------------------------------
    # Page 0: Role Home
    # ------------------------------------------------------------------
    def _build_home_page(self) -> QtWidgets.QWidget:
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)
        outer.setContentsMargins(36, 20, 36, 20)
        outer.setSpacing(12)

        outer.addStretch(1)

        title = QtWidgets.QLabel("🦷 牙科助理智慧排班系統")
        title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            f"font-size:21pt; font-weight:800; color:{COLORS['text']}; background:transparent;"
        )
        outer.addWidget(title)

        subtitle = QtWidgets.QLabel(
            "歡迎使用！AI 幫大家先把耗時的班表初稿算好，最後的彈性微調一樣交給現場安心決定。"
        )
        subtitle.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(
            f"font-size:10.5pt; color:{COLORS['text_muted']}; background:transparent; margin-bottom:4px;"
        )
        outer.addWidget(subtitle)

        center_wrap = QtWidgets.QWidget()
        center_wrap.setMaximumWidth(680)
        center_lay = QtWidgets.QVBoxLayout(center_wrap)
        center_lay.setContentsMargins(0, 4, 0, 4)
        center_lay.setSpacing(14)

        self.home_rules_card = QtWidgets.QFrame()
        self.home_rules_card.setStyleSheet(
            "QFrame { background:#FFFBEB; border:1px solid #FDE68A; border-radius:12px; }"
        )
        rc_lay = QtWidgets.QVBoxLayout(self.home_rules_card)
        rc_lay.setContentsMargins(16, 12, 16, 12)
        rc_lay.setSpacing(6)

        rc_title = QtWidgets.QLabel("📋 排班規則開宗明義（先看懂再出發）")
        rc_title.setStyleSheet(
            "font-size:10.5pt; font-weight:800; color:#92400E; background:transparent; border:none;"
        )
        rc_lay.addWidget(rc_title)

        rc_body = QtWidgets.QLabel(
            "<b>一、排班基本規則</b><br>"
            "• 一週七天（週日～週六）：週日不開診、週六無夜診<br>"
            "• 標準 5 天內上滿 12 診（Ruby／Lily 10 診），全日三診隔天盡量不接早診<br>"
            "• 該週每一個國定假日減排 2 診；每選一天特休減排 2 診<br>"
            "• 每週排休 1 天（最多可選 2 天；送出鎖定後可再按一次解鎖後悔）<br>"
            "• <span style=\"color:#DC2626; font-weight:800;\">⚠️ 不請特休卻排休 2 天：一週扣掉週日和 2 天排休，只剩 4 天可以上班，卻一樣要上滿 12 診（其中 1 天排休一定得選週六，不然上不滿）＝ 連續 4 天從早上到晚上、連續12診 過勞！！對身體非常不健康，真的不建議！</span><br>"
            "<b>二、AI 同步算最優解（沒有先選先贏）</b><br>"
            "• CP-SAT 從約 2^324 組合同步計算最優解，與助理選排休順序無關（沒有先選先贏）<br>"
            "<b>三、AI 排完交還人工微調</b><br>"
            "• 解完後 AI 不再介入，由「我是老闆」點格子調班補人，系統即時算出目前排班情形並溫馨提醒（週日／週六晚診除外）"
        )
        rc_body.setTextFormat(QtCore.Qt.TextFormat.RichText)
        rc_body.setWordWrap(True)
        rc_body.setStyleSheet(
            "font-size:9pt; line-height:1.45; color:#78350F; background:transparent; border:none;"
        )
        rc_lay.addWidget(rc_body)
        center_lay.addWidget(self.home_rules_card)

        # TOP: Assistant role button (Purple theme)
        self.btn_role_assistant = QtWidgets.QPushButton(
            "🙋 我是助理\n"
            "點選自己的名字 → 輕鬆勾選四週排休與特休 → 送出保存"
        )
        self.btn_role_assistant.setMinimumHeight(104)
        self.btn_role_assistant.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_role_assistant.setStyleSheet(
            "QPushButton {"
            "  background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #7C3AED, stop:1 #5B21B6);"
            "  color: #FFFFFF; border: 2px solid #A78BFA; border-radius: 14px;"
            "  font-size: 12.5pt; font-weight: 800; padding: 14px 22px; text-align: left;"
            "}"
            "QPushButton:hover {"
            "  background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6D28D9, stop:1 #4C1D95);"
            "  border: 2px solid #DDD6FE;"
            "}"
        )
        self.btn_role_assistant.clicked.connect(self.open_assistant_picker)
        center_lay.addWidget(self.btn_role_assistant)

        # BOTTOM: God's Eye role button (Deep Blue / Emerald theme)
        self.btn_role_leader = QtWidgets.QPushButton(
            "💼 我是老闆\n"
            "進入 v1.4.1 全診所班表總覽與彈性調度畫面，AI 排完後自由點格微調"
        )
        self.btn_role_leader.setMinimumHeight(104)
        self.btn_role_leader.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_role_leader.setStyleSheet(
            "QPushButton {"
            "  background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0F172A, stop:1 #047857);"
            "  color: #FFFFFF; border: 2px solid #34D399; border-radius: 14px;"
            "  font-size: 12.5pt; font-weight: 800; padding: 14px 22px; text-align: left;"
            "}"
            "QPushButton:hover {"
            "  background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1E293B, stop:1 #065F46);"
            "  border: 2px solid #6EE7B7;"
            "}"
        )
        self.btn_role_leader.clicked.connect(self._prompt_and_open_leader)
        center_lay.addWidget(self.btn_role_leader)

        center_row = QtWidgets.QHBoxLayout()
        center_row.addStretch(1)
        center_row.addWidget(center_wrap, 2)
        center_row.addStretch(1)
        outer.addLayout(center_row)

        outer.addStretch(1)
        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------
    # Page 1: Assistant Picker
    # ------------------------------------------------------------------
    def _build_picker_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)

        top = QtWidgets.QHBoxLayout()
        self.btn_picker_back = QtWidgets.QPushButton("← 返回角色選擇")
        self.btn_picker_back.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_picker_back.setStyleSheet(
            f"QPushButton {{ background:{COLORS['surface']}; color:{COLORS['text']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:7px 14px; font-weight:700; }}"
            f"QPushButton:hover {{ background:{COLORS['surface_alt']}; }}"
        )
        self.btn_picker_back.clicked.connect(self.open_home)
        top.addWidget(self.btn_picker_back)

        top.addSpacing(12)
        title = QtWidgets.QLabel("請問您是哪位助理？")
        title.setStyleSheet(f"font-size:16pt; font-weight:800; color:{COLORS['text']};")
        top.addWidget(title)
        top.addStretch()

        cyc_lbl = QtWidgets.QLabel("四週週期：")
        cyc_lbl.setStyleSheet(f"font-weight:700; color:{COLORS['text_muted']};")
        top.addWidget(cyc_lbl)

        self.picker_cycle_cb = QtWidgets.QComboBox()
        self.picker_cycle_cb.setMinimumWidth(180)
        self.picker_cycle_cb.currentIndexChanged.connect(self._on_picker_cycle_changed)
        top.addWidget(self.picker_cycle_cb)

        lay.addLayout(top)

        hint = QtWidgets.QLabel("點擊您的姓名卡片並輸入 4 位數密碼，即可進入個人四週排休與特休登記畫面。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"font-size:9.5pt; color:{COLORS['text_subtle']};")
        lay.addWidget(hint)

        self.picker_rules_card = QtWidgets.QFrame()
        self.picker_rules_card.setStyleSheet(
            "QFrame { background:#FFFBEB; border:1px solid #FDE68A; border-radius:10px; }"
        )
        pr_lay = QtWidgets.QVBoxLayout(self.picker_rules_card)
        pr_lay.setContentsMargins(14, 10, 14, 10)
        pr_lay.setSpacing(4)
        pr_title = QtWidgets.QLabel("📋 填寫前小提醒（開宗明義 3 原則）")
        pr_title.setStyleSheet(
            "font-size:9.8pt; font-weight:800; color:#92400E; background:transparent; border:none;"
        )
        pr_lay.addWidget(pr_title)
        pr_body = QtWidgets.QLabel(
            "<b>一、排班基本規則</b>：週日不開診、週六無夜診；標準 5 天 12 診（Ruby／Lily 10 診）；該週每一個國定假日減排 2 診、每選一天特休減排 2 診；每週排休 1 天（最多 2 天；鎖定後可再按一次解鎖後悔）<br>"
            "• <span style=\"color:#DC2626; font-weight:800;\">⚠️ 不請特休卻排休 2 天：一週扣掉週日和 2 天排休，只剩 4 天可以上班，卻一樣要上滿 12 診（其中 1 天排休一定得選週六，不然上不滿）＝ 連續 4 天從早上到晚上、連續12診 過勞！！對身體非常不健康，真的不建議！</span><br>"
            "<b>二、沒有先選先贏</b>：CP-SAT 從約 2^324 組合同步計算最優解，與助理選排休順序無關（沒有先選先贏）<br>"
            "<b>三、AI 排完交還人工微調</b>：解完後 AI 不再介入，由「我是老闆」點格子調班補人，系統即時算出目前排班情形並溫馨提醒"
        )
        pr_body.setTextFormat(QtCore.Qt.TextFormat.RichText)
        pr_body.setWordWrap(True)
        pr_body.setStyleSheet(
            "font-size:8.5pt; line-height:1.4; color:#78350F; background:transparent; border:none;"
        )
        pr_lay.addWidget(pr_body)
        lay.addWidget(self.picker_rules_card)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        container = QtWidgets.QWidget()
        self.picker_grid = QtWidgets.QGridLayout(container)
        self.picker_grid.setContentsMargins(4, 4, 4, 4)
        self.picker_grid.setSpacing(14)
        scroll.setWidget(container)
        self.picker_scroll = scroll
        lay.addWidget(scroll, 1)

        legend_box = QtWidgets.QFrame()
        legend_box.setStyleSheet(
            "QFrame { background:#F8FAFC; border:1px solid #E2E8F0; border-radius:8px; padding:8px 12px; }"
        )
        legend_lay = QtWidgets.QHBoxLayout(legend_box)
        legend_lay.setContentsMargins(0, 0, 0, 0)
        self.picker_color_legend_lbl = QtWidgets.QLabel(
            "<span style='color:#111827; font-weight:800;'>● 黑色</span>：未選擇排休"
            "　｜　<span style='color:#94A3B8; font-weight:800;'>● 灰色</span>：已完成選擇"
        )
        self.picker_color_legend_lbl.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.picker_color_legend_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.picker_color_legend_lbl.setWordWrap(True)
        self.picker_color_legend_lbl.setStyleSheet("font-size:10pt; color:#475569; border:none; background:transparent;")
        legend_lay.addWidget(self.picker_color_legend_lbl, 1)
        self.picker_legend_box = legend_box
        lay.addWidget(legend_box)

        return page

    def _sync_picker_cycle_combo(self) -> None:
        first_c = cycle_index_for_date(f"{self.state.year:04d}-{self.state.month:02d}-01")
        last_d = dt.date(self.state.year, self.state.month, calendar.monthrange(self.state.year, self.state.month)[1])
        last_c = cycle_index_for_date(last_d)
        c_idxs = sorted(
            {
                c
                for c in range(max(1, min(first_c, self._active_cycle) - 1), max(last_c, self._active_cycle) + 2)
                if c >= 1
            }
        )
        self.picker_cycle_cb.blockSignals(True)
        self.picker_cycle_cb.clear()
        sel_pos = 0
        for idx, c_i in enumerate(c_idxs):
            cs, ce = cycle_date_range(c_i)
            self.picker_cycle_cb.addItem(f"第 {c_i} 週期 ({cs.month}/{cs.day}–{ce.month}/{ce.day})", c_i)
            if c_i == self._active_cycle:
                sel_pos = idx
        self.picker_cycle_cb.setCurrentIndex(sel_pos)
        self.picker_cycle_cb.blockSignals(False)

    def _on_picker_cycle_changed(self, idx: int) -> None:
        c_data = self.picker_cycle_cb.itemData(idx)
        if c_data is None:
            return
        new_cycle = max(1, int(c_data))
        if new_cycle == self._active_cycle:
            return
        if not self._guard_unsaved_navigation():
            self.picker_cycle_cb.blockSignals(True)
            for i in range(self.picker_cycle_cb.count()):
                if self.picker_cycle_cb.itemData(i) == self._active_cycle:
                    self.picker_cycle_cb.setCurrentIndex(i)
                    break
            self.picker_cycle_cb.blockSignals(False)
            return
        self._active_cycle = new_cycle
        self._reload_state()
        self._refresh_picker_page()

    def _count_cycle_annual_leave(self, assistant_name: str, cycle_idx: int) -> int:
        asst = self.state.assistants.get(assistant_name)
        if asst is None:
            return 0
        c_start, c_end = cycle_date_range(max(1, int(cycle_idx)))
        s_iso, e_iso = c_start.isoformat(), c_end.isoformat()
        return sum(1 for d in asst.annual_leave_dates if s_iso <= d <= e_iso)

    def _refresh_picker_page(self) -> None:
        self._sync_picker_cycle_combo()
        clear_layout(self.picker_grid)
        self._picker_buttons.clear()

        assistants = self._scheduling_assistants()
        c_idx = max(1, int(self._active_cycle or 1))
        cols = 3
        for idx, asst in enumerate(assistants):
            is_done = is_assistant_cycle_locked(self.state, asst.name, c_idx)
            if is_done:
                style = (
                    "QPushButton { background:#F8FAFC; color:#94A3B8; "
                    "border:1.5px solid #E2E8F0; border-radius:12px; "
                    "font-size:11.5pt; font-weight:700; padding:16px 18px; text-align:left; }"
                    "QPushButton:hover { background:#F1F5F9; color:#64748B; border:1.5px solid #CBD5E1; }"
                )
            else:
                style = (
                    "QPushButton { background:#FFFFFF; color:#111827; "
                    "border:1.5px solid #DDD6FE; border-radius:12px; "
                    "font-size:11.5pt; font-weight:700; padding:16px 18px; text-align:left; }"
                    f"QPushButton:hover {{ background:#F5F3FF; color:#111827; border:2px solid {COLORS['purple']}; }}"
                )

            btn = QtWidgets.QPushButton(f"{asst.name}\n🔐 點擊輸入 4 位數密碼登入")
            btn.setMinimumHeight(88)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(style)
            btn.setProperty("off_completed", is_done)
            if is_done:
                btn.setToolTip(f"{asst.name}：已完成選擇（點擊輸入密碼可查看）")
                btn.setAccessibleDescription("已完成選擇")
            else:
                btn.setToolTip(f"{asst.name}：未選擇排休（點擊輸入密碼開始登記）")
                btn.setAccessibleDescription("未選擇排休")
            btn.clicked.connect(lambda _chk=False, n=asst.name: self._prompt_and_open_assistant(n))
            self.picker_grid.addWidget(btn, idx // cols, idx % cols)
            self._picker_buttons[asst.name] = btn

        self.picker_grid.setRowStretch((len(assistants) + cols - 1) // cols + 1, 1)

    # ------------------------------------------------------------------
    # Page 2: Single-Assistant 4-Week Calendar
    # ------------------------------------------------------------------
    def _build_assistant_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        # Header & action bar (2 compact rows so 800px / 900px viewports fit cleanly)
        hdr_box = QtWidgets.QVBoxLayout()
        hdr_box.setSpacing(8)

        top_identity = QtWidgets.QHBoxLayout()
        top_identity.setSpacing(10)

        self.btn_asst_back = QtWidgets.QPushButton("← 返回選擇助理")
        self.btn_asst_back.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_asst_back.setStyleSheet(
            f"QPushButton {{ background:#FFFFFF; color:{COLORS['text']}; "
            f"border:1px solid {COLORS['border']}; border-radius:8px; padding:7px 14px; font-weight:700; }}"
            "QPushButton:hover { background:#F1F5F9; border:1px solid #94A3B8; }"
        )
        self.btn_asst_back.clicked.connect(self.open_assistant_picker)
        top_identity.addWidget(self.btn_asst_back)

        self.asst_avatar_lbl = QtWidgets.QLabel("A")
        self.asst_avatar_lbl.setFixedSize(36, 36)
        self.asst_avatar_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.asst_avatar_lbl.setStyleSheet(
            "background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #7C3AED,stop:1 #5B21B6);"
            "color:#FFFFFF; font-size:13pt; font-weight:800; border-radius:18px;"
        )
        top_identity.addWidget(self.asst_avatar_lbl)

        self.asst_header_lbl = QtWidgets.QLabel("")
        self.asst_header_lbl.setStyleSheet(f"font-size:14pt; font-weight:800; color:{COLORS['text']};")
        top_identity.addWidget(self.asst_header_lbl)

        self.asst_cycle_pill = QtWidgets.QLabel("")
        self.asst_cycle_pill.setStyleSheet(
            "background:#EEF2FF; color:#4338CA; border:1px solid #C7D2FE; "
            "border-radius:12px; padding:4px 12px; font-size:9pt; font-weight:700;"
        )
        top_identity.addWidget(self.asst_cycle_pill)
        top_identity.addStretch()
        hdr_box.addLayout(top_identity)

        top_actions = QtWidgets.QHBoxLayout()
        top_actions.setSpacing(10)

        self.btn_mode_off = QtWidgets.QPushButton("✓ 排休日")
        self.btn_mode_off.setCheckable(True)
        self.btn_mode_off.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_off.clicked.connect(lambda: self.set_click_mode("scheduled_off"))
        top_actions.addWidget(self.btn_mode_off)

        self.btn_mode_annual = QtWidgets.QPushButton("特休日")
        self.btn_mode_annual.setCheckable(True)
        self.btn_mode_annual.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_annual.clicked.connect(
            lambda: self.set_click_mode("scheduled_off" if self._click_mode == "annual_leave" else "annual_leave")
        )
        top_actions.addWidget(self.btn_mode_annual)

        top_actions.addStretch()

        self.btn_submit_lock = QtWidgets.QPushButton("💾 儲存送出並鎖定")
        self.btn_submit_lock.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_submit_lock.setStyleSheet(
            f"QPushButton {{ background:{COLORS['success']}; color:#FFFFFF; border:none; "
            "border-radius:6px; padding:7px 14px; font-weight:800; font-size:9.5pt; }}"
            f"QPushButton:hover {{ background:{COLORS['success_hover']}; }}"
            "QPushButton:disabled { background:#CBD5E1; color:#64748B; }"
        )
        self.btn_submit_lock.clicked.connect(self._on_submit_or_unlock_clicked)
        top_actions.addWidget(self.btn_submit_lock)
        hdr_box.addLayout(top_actions)

        lay.addLayout(hdr_box)

        # Locked banner
        self.locked_banner = QtWidgets.QLabel("")
        self.locked_banner.setWordWrap(True)
        self.locked_banner.setVisible(False)
        self.locked_banner.setStyleSheet(
            f"background:{COLORS['locked_bg']}; color:#C2410C; border:1.5px solid {COLORS['locked_border']}; "
            "font-size:9.5pt; font-weight:700; padding:7px 12px; border-radius:6px;"
        )
        lay.addWidget(self.locked_banner)

        # Reminder banner
        self.reminder_banner = QtWidgets.QLabel("")
        self.reminder_banner.setWordWrap(True)
        self.reminder_banner.setVisible(False)
        self.reminder_banner.setStyleSheet(
            "background:#FEF3C7; color:#92400E; border:1.5px solid #F59E0B; "
            "font-size:9pt; font-weight:700; padding:6px 12px; border-radius:6px;"
        )
        lay.addWidget(self.reminder_banner)

        # Body: Left 4-week calendar + Right concise 4-week summary inside a vertical-safe scroll container
        self._asst_body_scroll = QtWidgets.QScrollArea()
        self._asst_body_scroll.setWidgetResizable(True)
        self._asst_body_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._asst_body_scroll.setMinimumHeight(0)
        self._asst_body_scroll.setMinimumWidth(0)

        body_host = QtWidgets.QWidget()
        body_host.setMinimumHeight(0)
        body_host.setStyleSheet("background:transparent;")
        self._asst_body_layout = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight, body_host)
        self._asst_body_layout.setContentsMargins(0, 0, 0, 0)
        self._asst_body_layout.setSpacing(16)

        self.cal_scroll = QtWidgets.QScrollArea()
        self.cal_scroll.setWidgetResizable(True)
        self.cal_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.cal_scroll.setMinimumWidth(0)
        self.cal_scroll.setMinimumHeight(0)
        self.cal_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.cal_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        cal_card = QtWidgets.QFrame()
        cal_card.setStyleSheet(
            "QFrame { background:#FFFFFF; border:1px solid #E2E8F0; border-radius:14px; }"
        )
        cal_wrap = QtWidgets.QVBoxLayout(cal_card)
        cal_wrap.setContentsMargins(14, 14, 14, 14)
        self.cal_grid = QtWidgets.QGridLayout()
        self.cal_grid.setSpacing(7)
        cal_wrap.addLayout(self.cal_grid)
        self.cal_scroll.setWidget(cal_card)
        self._asst_body_layout.addWidget(self.cal_scroll, 3)

        self.summary_card = QtWidgets.QFrame()
        self.summary_card.setMinimumWidth(0)
        self.summary_card.setMaximumWidth(330)
        self.summary_card.setStyleSheet(
            "QFrame { background:#FFFFFF; border:1px solid #E2E8F0; border-radius:14px; }"
        )
        sum_card_outer = QtWidgets.QVBoxLayout(self.summary_card)
        sum_card_outer.setContentsMargins(0, 0, 0, 0)
        sum_card_outer.setSpacing(0)

        sum_scroll = QtWidgets.QScrollArea()
        sum_scroll.setWidgetResizable(True)
        sum_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        sum_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        sum_body = QtWidgets.QWidget()
        sum_body.setStyleSheet("background: transparent;")
        sum_lay = QtWidgets.QVBoxLayout(sum_body)
        sum_lay.setContentsMargins(16, 16, 16, 16)
        sum_lay.setSpacing(10)

        sum_title = QtWidgets.QLabel("📋 四週排休／特休摘要")
        sum_title.setStyleSheet(f"font-size:11.5pt; font-weight:800; color:{COLORS['text']}; border:none;")
        sum_lay.addWidget(sum_title)

        self.summary_progress_lbl = QtWidgets.QLabel("")
        self.summary_progress_lbl.setWordWrap(True)
        self.summary_progress_lbl.setStyleSheet("font-size:9.5pt; font-weight:700; border:none;")
        sum_lay.addWidget(self.summary_progress_lbl)

        # 4-segment visual week progress bar
        seg_row = QtWidgets.QHBoxLayout()
        seg_row.setSpacing(6)
        self._progress_segs: list[QtWidgets.QFrame] = []
        for _ in range(4):
            seg = QtWidgets.QFrame()
            seg.setFixedHeight(8)
            seg.setStyleSheet("background:#E2E8F0; border-radius:4px; border:none;")
            seg_row.addWidget(seg, 1)
            self._progress_segs.append(seg)
        sum_lay.addLayout(seg_row)

        # 4 rounded week mini-cards
        self._week_cards: list[QtWidgets.QFrame] = []
        self._week_card_titles: list[QtWidgets.QLabel] = []
        self._week_card_bodies: list[QtWidgets.QLabel] = []
        for _ in range(4):
            wcard = QtWidgets.QFrame()
            wcard.setStyleSheet("QFrame { background:#F8FAFC; border:1px solid #E2E8F0; border-radius:10px; }")
            wlay = QtWidgets.QVBoxLayout(wcard)
            wlay.setContentsMargins(10, 8, 10, 8)
            wlay.setSpacing(3)
            wt = QtWidgets.QLabel("")
            wt.setStyleSheet(f"font-size:9pt; font-weight:800; color:{COLORS['text']}; border:none; background:transparent;")
            wb = QtWidgets.QLabel("")
            wb.setWordWrap(True)
            wb.setTextFormat(QtCore.Qt.TextFormat.RichText)
            wb.setStyleSheet(f"font-size:8.8pt; color:{COLORS['text_muted']}; border:none; background:transparent;")
            wlay.addWidget(wt)
            wlay.addWidget(wb)
            sum_lay.addWidget(wcard)
            self._week_cards.append(wcard)
            self._week_card_titles.append(wt)
            self._week_card_bodies.append(wb)

        self.summary_weeks_lbl = QtWidgets.QLabel("")
        self.summary_weeks_lbl.setVisible(False)
        sum_lay.addWidget(self.summary_weeks_lbl)

        sum_lay.addStretch()

        self.overwork_warning_label = QtWidgets.QLabel(
            "⚠️ 警告：連續12診 過勞！！\n"
            "這週沒請特休卻排了 2 天排休，扣掉週日只剩 4 天上班卻要上滿 12 診 ＝ 連上 4 天從早到晚全天班！對身體非常不健康，請再三考慮！"
        )
        self.overwork_warning_label.setWordWrap(True)
        self.overwork_warning_label.setStyleSheet(
            "font-size: 16pt; font-weight: 900; color: #DC2626; background: #FEF2F2; "
            "border: 2px solid #DC2626; border-radius: 10px; padding: 10px 12px;"
        )
        self.overwork_warning_label.setVisible(False)
        sum_lay.addWidget(self.overwork_warning_label)

        legend_lbl = QtWidgets.QLabel(
            "• 🟣 排休：每週日～六最多可選 2 天（選 2 天且不請特休會跳出過勞警告，並顯示紅字「<span style=\"color:#DC2626; font-weight:800;\">連續12診 過勞（對身體不健康）</span>」）<br>"
            "• 🔴 特休：特休優先，同日會取消排休<br>"
            "• 🔒 週日固定休診，不可選假；送出鎖定後可隨時再按一次解鎖後悔修改"
        )
        legend_lbl.setTextFormat(QtCore.Qt.TextFormat.RichText)
        legend_lbl.setWordWrap(True)
        legend_lbl.setStyleSheet(
            f"font-size:8.4pt; color:{COLORS['text_subtle']}; background:#F8FAFC; "
            "padding:9px 10px; border-radius:8px; border:1px solid #E2E8F0;"
        )
        sum_lay.addWidget(legend_lbl)

        sum_scroll.setWidget(sum_body)
        sum_card_outer.addWidget(sum_scroll)

        self._asst_body_layout.addWidget(self.summary_card, 1)
        self._asst_body_scroll.setWidget(body_host)
        lay.addWidget(self._asst_body_scroll, 1)

        self._update_mode_buttons_ui()
        return page

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self._dirty_unsaved:
            if self._save_current_state():
                super().closeEvent(event)
                return
            self._refresh_assistant_page()
            event.ignore()
            return
        super().closeEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_responsive_assistant_layout()

    def _update_responsive_assistant_layout(self) -> None:
        if not hasattr(self, "_asst_body_layout") or not hasattr(self, "summary_card"):
            return
        if self.width() < 960:
            if self._asst_body_layout.direction() != QtWidgets.QBoxLayout.Direction.TopToBottom:
                self._asst_body_layout.setDirection(QtWidgets.QBoxLayout.Direction.TopToBottom)
            self.summary_card.setMaximumWidth(16777215)
            self.cal_scroll.setMinimumHeight(340)
        else:
            if self._asst_body_layout.direction() != QtWidgets.QBoxLayout.Direction.LeftToRight:
                self._asst_body_layout.setDirection(QtWidgets.QBoxLayout.Direction.LeftToRight)
            self.summary_card.setMaximumWidth(330)
            self.cal_scroll.setMinimumHeight(0)

    def _move_calendar_focus(self, row: int, col: int, d_row: int, d_col: int) -> None:
        nr = max(0, min(3, row + d_row))
        nc = max(0, min(6, col + d_col))
        target = self._cal_grid_coords.get((nr, nc))
        if target is not None:
            target.setFocus(QtCore.Qt.FocusReason.TabFocusReason)

    def _rebuild_calendar_grid(self, cycle_idx: int) -> None:
        self._cal_grid_cycle = int(cycle_idx)
        cyc_weeks = _cycle_grid_sun_sat(self._cal_grid_cycle)

        clear_layout(self.cal_grid)
        self._cal_cells.clear()
        self._cal_cell_widgets.clear()
        self._cal_grid_coords.clear()
        self._week_status_badges.clear()

        # Col 0: Week status label column
        wk_hdr = QtWidgets.QLabel("週次")
        wk_hdr.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        wk_hdr.setFixedHeight(34)
        wk_hdr.setFixedWidth(54)
        wk_hdr.setStyleSheet(
            "background:#F1F5F9; color:#475569; font-size:9pt; font-weight:800; border:none; border-radius:8px;"
        )
        self.cal_grid.addWidget(wk_hdr, 0, 0)
        self.cal_grid.setColumnStretch(0, 0)

        for col_offset, wd in enumerate(WEEKDAY_HEADERS):
            col = col_offset + 1
            lbl = QtWidgets.QLabel(f"週{wd}")
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedHeight(34)
            is_sun = col_offset == 0
            is_sat = col_offset == 6
            bg = "#F1F5F9" if is_sun else ("#FFF1F2" if is_sat else "#F1F5F9")
            fg = "#64748B" if is_sun else ("#E11D48" if is_sat else "#1E293B")
            lbl.setStyleSheet(
                f"background:{bg}; color:{fg}; font-size:9.5pt; font-weight:800; border:none; border-radius:8px;"
            )
            self.cal_grid.addWidget(lbl, 0, col)
            self.cal_grid.setColumnStretch(col, 1)

        for r_idx, week in enumerate(cyc_weeks, start=1):
            self.cal_grid.setRowStretch(r_idx, 1)
            w_badge = QtWidgets.QLabel(f"第{r_idx}週\n•")
            w_badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            w_badge.setFixedWidth(54)
            w_badge.setStyleSheet(
                "background:#F8FAFC; color:#64748B; font-size:8.5pt; font-weight:800; "
                "border:1px solid #E2E8F0; border-radius:10px; padding:4px;"
            )
            self.cal_grid.addWidget(w_badge, r_idx, 0)
            self._week_status_badges.append(w_badge)

            for c_offset, date_str in enumerate(week):
                col = c_offset + 1
                d_obj = dt.date.fromisoformat(date_str)
                cell = _PortalCellFrame()
                cell.setMinimumHeight(78)
                cell.setMinimumWidth(56)
                cell.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                cell.setObjectName("PortalCalCell")
                cell.clicked.connect(lambda d=date_str: self.click_date(d))
                cell.navigateRequested.connect(
                    lambda dr, dc, rr=r_idx - 1, cc=c_offset: self._move_calendar_focus(rr, cc, dr, dc)
                )
                self._cal_grid_coords[(r_idx - 1, c_offset)] = cell

                clay = QtWidgets.QVBoxLayout(cell)
                clay.setContentsMargins(8, 7, 8, 7)
                clay.setSpacing(4)

                top_r = QtWidgets.QHBoxLayout()
                top_r.setContentsMargins(0, 0, 0, 0)
                top_r.setSpacing(4)
                show_month = (r_idx == 1 and c_offset == 0) or d_obj.day == 1
                day_txt = f"{d_obj.day}"
                d_lbl = QtWidgets.QLabel(day_txt)
                d_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

                month_tag = QtWidgets.QLabel(f"{d_obj.month}月" if show_month else "")
                month_tag.setVisible(show_month)
                month_tag.setStyleSheet(
                    "font-size:7pt; font-weight:700; color:#64748B; background:#F1F5F9; "
                    "border-radius:4px; padding:1px 4px; border:none;"
                )
                month_tag.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

                hol_lbl = QtWidgets.QLabel("")
                hol_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                hol_lbl.setVisible(False)
                hol_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

                lock_lbl = QtWidgets.QLabel("")
                lock_lbl.setVisible(False)
                lock_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

                top_r.addWidget(d_lbl)
                if show_month:
                    top_r.addWidget(month_tag)
                top_r.addStretch()
                top_r.addWidget(hol_lbl)
                top_r.addWidget(lock_lbl)
                clay.addLayout(top_r)

                clay.addStretch(1)

                badge_lbl = QtWidgets.QLabel("")
                badge_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                badge_lbl.setWordWrap(True)
                badge_lbl.setVisible(False)
                badge_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                clay.addWidget(badge_lbl)

                clay.addStretch(1)

                self.cal_grid.addWidget(cell, r_idx, col)
                self._cal_cells[date_str] = cell
                self._cal_cell_widgets[date_str] = {
                    "date_lbl": d_lbl,
                    "lock_lbl": lock_lbl,
                    "hol_lbl": hol_lbl,
                    "badge_lbl": badge_lbl,
                }

    def _update_mode_buttons_ui(self) -> None:
        st_off = LEAVE_CATEGORY_STYLES["scheduled_off"]
        st_ann = LEAVE_CATEGORY_STYLES["annual_leave"]
        is_off = self._click_mode == "scheduled_off"

        self.btn_mode_off.blockSignals(True)
        self.btn_mode_off.setChecked(is_off)
        self.btn_mode_off.blockSignals(False)
        if is_off:
            self.btn_mode_off.setStyleSheet(
                f"QPushButton {{ background:{st_off['solid_bg']}; color:{st_off['solid_fg']}; "
                "border:2px solid #5B21B6; border-radius:6px; padding:7px 14px; font-weight:800; }"
            )
        else:
            self.btn_mode_off.setStyleSheet(
                f"QPushButton {{ background:{st_off['bg']}; color:{st_off['fg']}; "
                f"border:1px solid {st_off['border']}; border-radius:6px; padding:7px 14px; font-weight:700; }}"
            )

        self.btn_mode_annual.blockSignals(True)
        self.btn_mode_annual.setChecked(not is_off)
        self.btn_mode_annual.blockSignals(False)
        if not is_off:
            self.btn_mode_annual.setStyleSheet(
                f"QPushButton {{ background:{st_ann['solid_bg']}; color:{st_ann['solid_fg']}; "
                "border:2px solid #991B1B; border-radius:6px; padding:7px 14px; font-weight:800; }"
            )
        else:
            self.btn_mode_annual.setStyleSheet(
                f"QPushButton {{ background:{st_ann['bg']}; color:{st_ann['fg']}; "
                f"border:1px solid {st_ann['border']}; border-radius:6px; padding:7px 14px; font-weight:700; }}"
            )

    def _refresh_assistant_page(self) -> None:
        c_idx = max(1, int(self._active_cycle or 1))
        if self._cal_grid_cycle != c_idx:
            self._rebuild_calendar_grid(c_idx)

        asst = self.state.assistants.get(self._active_assistant_name)
        cs, ce = cycle_date_range(c_idx)
        a_name = asst.name if asst else ""
        self.asst_avatar_lbl.setText(a_name[:1].upper() if a_name else "?")
        self.asst_header_lbl.setText(f"{a_name}")
        self.asst_cycle_pill.setText(f"第 {c_idx} 週期 · {cs.month}/{cs.day} – {ce.month}/{ce.day}")

        locked = bool(asst is not None and is_assistant_cycle_locked(self.state, asst.name, c_idx))
        finalized = bool(self.state.finalized)
        effective_locked = (locked or finalized) and not self._dirty_unsaved

        default_submit_style = (
            f"QPushButton {{ background:{COLORS['success']}; color:#FFFFFF; border:none; "
            "border-radius:6px; padding:7px 14px; font-weight:800; font-size:9.5pt; }}"
            f"QPushButton:hover {{ background:{COLORS['success_hover']}; }}"
            "QPushButton:disabled { background:#CBD5E1; color:#64748B; }"
        )
        unlock_amber_style = (
            "QPushButton { background:#D97706; color:#FFFFFF; border:none; "
            "border-radius:6px; padding:7px 14px; font-weight:800; font-size:9.5pt; }"
            "QPushButton:hover { background:#B45309; }"
            "QPushButton:disabled { background:#CBD5E1; color:#64748B; }"
        )

        if asst is not None:
            done_wks, total_wks, _miss_wks, cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
                self.state, asst, c_idx
            )
        else:
            done_wks, total_wks, cycle_off_days, lock_progress = (0, 4, 0, 0)

        if finalized:
            self.locked_banner.setText("🔒 本月班表已定案鎖死，無法修改排休或特休。")
            self.locked_banner.setVisible(True)
            self.btn_submit_lock.setEnabled(False)
            self.btn_submit_lock.setStyleSheet(default_submit_style)
            self.btn_submit_lock.setText("🔒 本月已定案鎖死")
            self.btn_submit_lock.setToolTip("本月班表已定案鎖死，無法修改排休或特休。")
        elif locked and not self._dirty_unsaved:
            self.locked_banner.setText(
                "🔒 本週期排休與特休已儲存送出並鎖定；若後悔想修改，直接按下方「🔓 再按一次解鎖後悔（重新修改）」即可立刻解鎖重填！"
            )
            self.locked_banner.setVisible(True)
            self.btn_submit_lock.setEnabled(True)
            self.btn_submit_lock.setStyleSheet(unlock_amber_style)
            self.btn_submit_lock.setText("🔓 再按一次解鎖後悔（重新修改）")
            self.btn_submit_lock.setToolTip(
                f"目前鎖定中（已選排休 {cycle_off_days} 天｜涵蓋 {done_wks}/{total_wks} 週），點擊可解鎖重新修改。"
            )
        else:
            self.locked_banner.setVisible(False)
            can_submit = (asst is not None) and (
                lock_progress >= MIN_CYCLE_OFF_DAYS_TO_LOCK or self._dirty_unsaved
            )
            self.btn_submit_lock.setEnabled(can_submit)
            self.btn_submit_lock.setStyleSheet(default_submit_style)
            self.btn_submit_lock.setText("💾 重試儲存並鎖定" if self._dirty_unsaved else "💾 儲存送出並鎖定")
            if lock_progress < MIN_CYCLE_OFF_DAYS_TO_LOCK and not self._dirty_unsaved:
                self.btn_submit_lock.setToolTip(
                    f"至少須選滿 {MIN_CYCLE_OFF_DAYS_TO_LOCK} 天排休才可儲存送出並鎖定"
                    f"（目前 {lock_progress}/{MIN_CYCLE_OFF_DAYS_TO_LOCK} 天）"
                )
            else:
                self.btn_submit_lock.setToolTip(
                    f"已選排休 {cycle_off_days} 天（涵蓋 {done_wks}/{total_wks} 週），點擊儲存送出並鎖定"
                )

        self._update_mode_buttons_ui()
        self._render_assistant_calendar(locked=effective_locked)
        self._render_assistant_summary(locked=effective_locked)
        self._update_reminder_banner(locked=effective_locked)

    def _render_assistant_calendar(self, locked: bool) -> None:
        sync_national_holidays(self.state)
        asst = self.state.assistants.get(self._active_assistant_name)
        sched_set = set(asst.scheduled_off_dates) if asst else set()
        annual_set = set(asst.annual_leave_dates) if asst else set()
        hol_set = set(self.state.national_holidays)
        st_off = LEAVE_CATEGORY_STYLES["scheduled_off"]
        st_ann = LEAVE_CATEGORY_STYLES["annual_leave"]

        for date_str, cell in self._cal_cells.items():
            d_obj = dt.date.fromisoformat(date_str)
            is_sun = d_obj.weekday() == 6
            has_off = date_str in sched_set
            has_ann = date_str in annual_set
            is_hol = date_str in hol_set
            hol_name = self.state.holiday_dates.get(date_str, "")

            wmap = self._cal_cell_widgets[date_str]
            d_lbl = wmap["date_lbl"]
            lock_lbl = wmap["lock_lbl"]
            hol_lbl = wmap["hol_lbl"]
            badge_lbl = wmap["badge_lbl"]

            if locked and not is_sun:
                lock_lbl.setText("已鎖定")
                lock_lbl.setStyleSheet(
                    f"font-size:7pt; font-weight:700; color:#C2410C; background:{COLORS['locked_bg']}; "
                    f"border:1px solid {COLORS['locked_border']}; border-radius:2px; padding:0px 3px;"
                )
                lock_lbl.setVisible(True)
            else:
                lock_lbl.setVisible(False)

            if is_hol:
                hol_disp = short_holiday_label(hol_name)
                short_h = hol_disp if hol_disp else "國定假日"
                hol_lbl.setText(short_h)
                hol_lbl.setStyleSheet(
                    "font-size:7pt; font-weight:700; color:#B91C1C; background:#FEF2F2; "
                    "border:1px solid #FCA5A5; border-radius:2px; padding:0px 3px;"
                )
                hol_lbl.setVisible(True)
            else:
                hol_lbl.setVisible(False)

            if is_sun:
                bg = "#F1F5F9"
                d_fg = "#94A3B8"
                bdr = "1px solid #E2E8F0"
                badge_lbl.setText("固定休診")
                badge_lbl.setStyleSheet(
                    "font-size:7.8pt; font-weight:700; color:#64748B; background:#E2E8F0; "
                    "border-radius:8px; padding:3px 8px; border:none;"
                )
                badge_lbl.setVisible(True)
            elif has_ann:
                bg = "#FEF2F2"
                d_fg = "#991B1B"
                bdr = "2px solid #DC2626"
                badge_lbl.setText("🔴 特休日 🔒" if locked else "🔴 特休日")
                badge_lbl.setStyleSheet(
                    f"font-size:8.8pt; font-weight:800; color:#FFFFFF; background:{st_ann['solid_bg']}; "
                    "border-radius:10px; padding:5px 10px; border:none;"
                )
                badge_lbl.setVisible(True)
            elif has_off:
                bg = "#F5F3FF"
                d_fg = "#5B21B6"
                bdr = "2px solid #7C3AED"
                badge_lbl.setText("🟣 排休日 🔒" if locked else "🟣 排休日")
                badge_lbl.setStyleSheet(
                    f"font-size:8.8pt; font-weight:800; color:#FFFFFF; background:{st_off['solid_bg']}; "
                    "border-radius:10px; padding:5px 10px; border:none;"
                )
                badge_lbl.setVisible(True)
            else:
                bg = "#FFFFFF"
                d_fg = COLORS["text"]
                bdr = "1px solid #E2E8F0"
                badge_lbl.setVisible(False)

            if is_sun:
                status_desc = "週日固定休診"
            elif has_ann:
                status_desc = "特休日"
            elif has_off:
                status_desc = "排休日"
            else:
                status_desc = "未排休"
            lock_desc = "已鎖定" if (locked or is_sun) else "可編輯"
            cell.setAccessibleName(f"{date_str} {status_desc}")
            cell.setAccessibleDescription(f"{status_desc}，{lock_desc}")
            cell.setToolTip(f"{date_str}｜{status_desc}（{lock_desc}）")

            if is_sun or locked:
                cell.setStyleSheet(
                    f"QFrame#PortalCalCell {{ background:{bg}; border:{bdr}; border-radius:10px; }} "
                    "QFrame#PortalCalCell:focus { border:2px solid #0F172A; }"
                )
            elif self._click_mode == "annual_leave":
                cell.setStyleSheet(
                    f"QFrame#PortalCalCell {{ background:{bg}; border:{bdr}; border-radius:10px; }} "
                    "QFrame#PortalCalCell:hover { background:#FEF2F2; border:2px solid #EF4444; } "
                    "QFrame#PortalCalCell:focus { border:2px solid #DC2626; }"
                )
            else:
                cell.setStyleSheet(
                    f"QFrame#PortalCalCell {{ background:{bg}; border:{bdr}; border-radius:10px; }} "
                    "QFrame#PortalCalCell:hover { background:#F5F3FF; border:2px solid #8B5CF6; } "
                    "QFrame#PortalCalCell:focus { border:2px solid #7C3AED; }"
                )
            d_lbl.setStyleSheet(f"font-size:13.5pt; font-weight:800; color:{d_fg}; border:none; background:transparent;")

    def _render_assistant_summary(self, locked: bool) -> None:
        asst = self.state.assistants.get(self._active_assistant_name)
        c_idx = max(1, int(self._active_cycle or 1))
        if asst is None:
            self.summary_progress_lbl.setText("")
            self.summary_weeks_lbl.setText("")
            if hasattr(self, "overwork_warning_label"):
                self.overwork_warning_label.setVisible(False)
            return

        done_wks, total_wks, _miss_wks, cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
            self.state, asst, c_idx
        )
        ann_cnt = self._count_cycle_annual_leave(asst.name, c_idx)
        if locked:
            self.summary_progress_lbl.setText(
                f"🔒 已鎖定 · 已選排休 {cycle_off_days} 天（涵蓋 {done_wks}/{total_wks} 週）· 特休 {ann_cnt} 天"
            )
            self.summary_progress_lbl.setStyleSheet("font-size:9.5pt; font-weight:800; color:#C2410C; border:none;")
        elif done_wks >= total_wks:
            self.summary_progress_lbl.setText(
                f"✔ 已選滿排休 {cycle_off_days} 天（涵蓋 {done_wks}/{total_wks} 週）· 特休 {ann_cnt} 天"
            )
            self.summary_progress_lbl.setStyleSheet("font-size:9.5pt; font-weight:800; color:#047857; border:none;")
        elif lock_progress >= MIN_CYCLE_OFF_DAYS_TO_LOCK:
            self.summary_progress_lbl.setText(
                f"✔ 已選排休 {cycle_off_days} 天（可鎖定｜涵蓋 {done_wks}/{total_wks} 週）· 特休 {ann_cnt} 天"
            )
            self.summary_progress_lbl.setStyleSheet("font-size:9.5pt; font-weight:800; color:#047857; border:none;")
        else:
            self.summary_progress_lbl.setText(
                f"目前排休 {cycle_off_days}/{MIN_CYCLE_OFF_DAYS_TO_LOCK} 天（涵蓋 {done_wks}/{total_wks} 週）· 特休 {ann_cnt} 天"
            )
            self.summary_progress_lbl.setStyleSheet(f"font-size:9.5pt; font-weight:800; color:{COLORS['purple']}; border:none;")

        cyc_weeks = weeks_in_cycle(c_idx)
        sched_set = set(asst.scheduled_off_dates)
        annual_set = set(asst.annual_leave_dates)
        lines: list[str] = []
        overwork_weeks: list[str] = []
        missing_sat_in_overwork = False
        for idx, wk in enumerate(cyc_weeks):
            ws = dt.date.fromisoformat(wk)
            we = ws + dt.timedelta(days=6)
            week_dates = [(ws + dt.timedelta(days=i)).isoformat() for i in range(7)]
            wk_offs = [d for d in week_dates if d in sched_set]
            wk_anns = [d for d in week_dates if d in annual_set]
            if len(wk_offs) >= 2 and len(wk_anns) == 0:
                overwork_weeks.append(wk)
                if not any(dt.date.fromisoformat(d).weekday() == 5 for d in wk_offs):
                    missing_sat_in_overwork = True
            wk_status = assistant_week_off_status(self.state, asst, wk)
            has_off = wk_status != "missing"

            if idx < len(self._progress_segs):
                seg_color = "#059669" if (has_off and locked) else ("#7C3AED" if has_off else "#E2E8F0")
                self._progress_segs[idx].setStyleSheet(f"background:{seg_color}; border-radius:4px; border:none;")

            if idx < len(self._week_status_badges):
                if has_off:
                    self._week_status_badges[idx].setText(f"第{idx + 1}週\n✔")
                    self._week_status_badges[idx].setStyleSheet(
                        "background:#ECFDF5; color:#047857; font-size:8.5pt; font-weight:800; "
                        "border:1px solid #A7F3D0; border-radius:10px; padding:4px;"
                    )
                else:
                    self._week_status_badges[idx].setText(f"第{idx + 1}週\n•")
                    self._week_status_badges[idx].setStyleSheet(
                        "background:#FFFBEB; color:#B45309; font-size:8.5pt; font-weight:800; "
                        "border:1px solid #FDE68A; border-radius:10px; padding:4px;"
                    )

            date_span = f"{ws.month}/{ws.day}–{we.month}/{we.day}"
            if wk_offs:
                off_txt = "、".join(format_short_date(d) for d in wk_offs)
            elif wk_status == "no_off":
                off_txt = "<span style='color:#0F766E;font-weight:700;'>特例不排休</span>"
            elif wk_status == "full_annual":
                off_txt = "<span style='color:#DC2626;font-weight:700;'>整週特休</span>"
            else:
                off_txt = "<span style='color:#D97706;font-weight:700;'>尚未選擇</span>"
            ann_txt = f"<br><span style='color:#DC2626;font-weight:700;'>特休：{'、'.join(format_short_date(d) for d in wk_anns)}</span>" if wk_anns else ""

            if idx < len(self._week_cards):
                self._week_card_titles[idx].setText(f"第 {idx + 1} 週（{date_span}）")
                self._week_card_bodies[idx].setText(f"排休：{off_txt}{ann_txt}")
                if has_off:
                    self._week_cards[idx].setStyleSheet(
                        "QFrame { background:#F5F3FF; border:1px solid #DDD6FE; border-radius:10px; }"
                    )
                else:
                    self._week_cards[idx].setStyleSheet(
                        "QFrame { background:#FFFBEB; border:1px solid #FDE68A; border-radius:10px; }"
                    )
            lines.append(f"<b>第 {idx + 1} 週</b>（{date_span}）<br>排休：{off_txt}{ann_txt}")

        self.summary_weeks_lbl.setText("<br><br>".join(lines))

        if hasattr(self, "overwork_warning_label"):
            if overwork_weeks:
                warn_txt = (
                    "⚠️ 警告：連續12診 過勞！！\n"
                    "這週沒請特休卻排了 2 天排休，扣掉週日只剩 4 天上班卻要上滿 12 診 ＝ 連上 4 天從早到晚全天班！對身體非常不健康，請再三考慮！"
                )
                if missing_sat_in_overwork:
                    warn_txt += "\n（提醒：週六沒晚診，其中 1 天排休得選週六才上得滿 12 診）"
                self.overwork_warning_label.setText(warn_txt)
                self.overwork_warning_label.setVisible(True)
            else:
                self.overwork_warning_label.setVisible(False)

    def _update_reminder_banner(self, locked: bool) -> None:
        if self._last_save_error:
            self.reminder_banner.setText(f"⚠️ {self._last_save_error}")
            self.reminder_banner.setVisible(True)
            return
        asst = self.state.assistants.get(self._active_assistant_name)
        if asst is None or locked:
            self.reminder_banner.setVisible(False)
            return
        if self._override_reminder:
            self.reminder_banner.setText(self._override_reminder)
            self.reminder_banner.setVisible(True)
            return
        c_idx = max(1, int(self._active_cycle or 1))
        done_wks, _total_wks, miss_wks, _cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
            self.state, asst, c_idx
        )
        if miss_wks:
            wks_txt = "、".join(format_week_label(w, include_cycle=False) for w in miss_wks)
            if lock_progress >= MIN_CYCLE_OFF_DAYS_TO_LOCK:
                self.reminder_banner.setText(
                    f"⚠️ 提醒：目前排休 {done_wks}/4 週（已達 2 天鎖定門檻，可直接送出鎖定；尚有 {len(miss_wks)} 週未選：{wks_txt}）"
                )
            else:
                self.reminder_banner.setText(
                    f"⚠️ 提醒：目前排休 {lock_progress}/2 天（選滿 2 天即可鎖定；尚缺：{wks_txt}）"
                )
            self.reminder_banner.setVisible(True)
        else:
            self.reminder_banner.setVisible(False)

    # ------------------------------------------------------------------
    # Public Navigation & Editing API
    # ------------------------------------------------------------------
    def open_home(self) -> None:
        if not self._guard_unsaved_navigation():
            return
        self._reload_state()
        self.stack.setCurrentIndex(PAGE_HOME)

    def open_assistant_picker(self) -> None:
        if not self._guard_unsaved_navigation():
            return
        self._reload_state()
        self._refresh_picker_page()
        self.stack.setCurrentIndex(PAGE_PICKER)

    def open_assistant(self, name: str) -> None:
        if not self._guard_unsaved_navigation():
            return
        self._reload_state()
        allowed = {a.name for a in self._scheduling_assistants()}
        if name not in allowed:
            return
        self._active_assistant_name = name
        self._click_mode = "scheduled_off"
        self._override_reminder = ""
        self._refresh_assistant_page()
        self.stack.setCurrentIndex(PAGE_ASSISTANT)

    def _verify_assistant_credential(self, name: str, pin: str) -> bool:
        resolved = self._resolve_authoritative_roster_and_credentials(exclude_path=self._state_file_path())
        if resolved is not None:
            _leader_pin, auth_assts = resolved
            asst = auth_assts.get(name)
            if asst is None:
                return False
            if not asst.active or asst.archived or getattr(asst, "is_trainee", False):
                return False
            return pin.strip() == asst.pin
        return verify_assistant_pin(self.state, name, pin)

    def _verify_leader_credential(self, pin: str) -> bool:
        resolved = self._resolve_authoritative_roster_and_credentials(exclude_path=self._state_file_path())
        if resolved is not None:
            leader_pin, _auth_assts = resolved
            return pin.strip() == leader_pin
        return verify_leader_pin(self.state, pin)

    def verify_and_open_assistant(self, name: str, pin: str) -> bool:
        if not self._guard_unsaved_navigation():
            return False
        self._reload_state()
        allowed = {a.name for a in self._scheduling_assistants()}
        if name not in allowed:
            return False
        if not self._verify_assistant_credential(name, pin):
            return False
        self.open_assistant(name)
        return True

    def _prompt_and_open_assistant(self, name: str) -> None:
        self._reload_state()
        if name not in {a.name for a in self._scheduling_assistants()}:
            return
        dlg = _PinPromptDialog(
            self,
            title=f"{name} 身份驗證",
            subtitle=f"請輸入「{name}」的 4 位數密碼，驗證成功後即可進入個人排診日曆。",
            expected_len=4,
            verify_fn=lambda p: self._verify_assistant_credential(name, p),
            accent_color="#7C3AED",
        )
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.open_assistant(name)

    def verify_and_open_leader(self, pin: str) -> Optional[Any]:
        self._reload_state()
        if not self._verify_leader_credential(pin):
            return None
        return self.open_leader_mode()

    def _prompt_and_open_leader(self) -> None:
        self._reload_state()
        dlg = _PinPromptDialog(
            self,
            title="老闆身份驗證",
            subtitle="請輸入老闆 8 位數密碼，驗證成功後即可進入 v1.4.1 完整排班畫面。",
            expected_len=8,
            verify_fn=self._verify_leader_credential,
            accent_color="#047857",
        )
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.open_leader_mode()

    def set_click_mode(self, mode: str) -> None:
        if mode in ("scheduled_off", "annual_leave"):
            self._click_mode = mode
            self._update_mode_buttons_ui()
            asst = self.state.assistants.get(self._active_assistant_name)
            c_idx = max(1, int(self._active_cycle or 1))
            locked = bool(self.state.finalized or (asst is not None and is_assistant_cycle_locked(self.state, asst.name, c_idx)))
            self._render_assistant_calendar(locked=locked)

    def click_date(self, date_str: str) -> bool:
        if self._corrupt_file_guard is not None:
            return False
        asst = self.state.assistants.get(self._active_assistant_name)
        if asst is None or date_str not in self._cal_cells:
            return False

        if self.state.finalized:
            if self.show_popups:
                QtWidgets.QMessageBox.information(self, "已定案鎖死", "本月班表已定案鎖死，無法修改假別。")
            return False

        c_idx = cycle_index_for_date(date_str)
        if is_assistant_cycle_locked(self.state, asst.name, c_idx):
            self.locked_banner.setText("🔒 本週期排休與特休已送出保存，如需修改請透過「我是老闆」協助解鎖")
            self.locked_banner.setVisible(True)
            if self.show_popups:
                QtWidgets.QMessageBox.information(
                    self,
                    "本週期已鎖定",
                    "🔒 本週期排休與特休已送出保存，如需修改請透過「我是老闆」協助解鎖",
                )
            return False

        d_obj = dt.date.fromisoformat(date_str)
        is_sun = d_obj.weekday() == 6

        if self._click_mode == "annual_leave":
            if date_str in asst.annual_leave_dates:
                set_assistant_annual_leave(asst, date_str, False)
                self._override_reminder = ""
                saved = self._save_current_state()
                self._refresh_assistant_page()
                return saved

            if is_sun or date_data_status(self.state, date_str) in ("sunday_closed", "confirmed_closed"):
                if self.show_popups:
                    QtWidgets.QMessageBox.warning(
                        self,
                        "無法設為特休日",
                        f"特休不可設在週日固定休或已確認休診日（{date_str}）。",
                    )
                return False

            had_off = date_str in asst.scheduled_off_dates
            if had_off:
                set_assistant_scheduled_off(asst, date_str, False)
            set_assistant_annual_leave(asst, date_str, True)

            if had_off:
                done_wks, total_wks, miss_wks, cycle_off_days, _lock_progress = _assistant_cycle_lock_progress(
                    self.state, asst, self._active_cycle
                )
                wks_txt = "、".join(format_week_label(w, include_cycle=False) for w in miss_wks)
                self._override_reminder = (
                    f"⚠️ 特休優先：{date_str} 已改為「特休」（原排休已取消）。"
                    f"目前已選排休 {cycle_off_days} 天（涵蓋 {done_wks}/{total_wks} 週）"
                    + (f"，尚有 {len(miss_wks)} 週未選（{wks_txt}）。" if miss_wks else "。")
                )
            else:
                self._override_reminder = ""

            saved = self._save_current_state()
            self._refresh_assistant_page()
            return saved

        # Default mode: "scheduled_off"
        if is_sun:
            if self.show_popups:
                QtWidgets.QMessageBox.warning(
                    self,
                    "無法設為排休日",
                    f"週日（{date_str}）為診所固定休診日，請改選週一至週六作為排休日。",
                )
            return False

        if date_str in asst.annual_leave_dates:
            done_wks, total_wks, miss_wks, cycle_off_days, _lock_progress = _assistant_cycle_lock_progress(
                self.state, asst, self._active_cycle
            )
            wks_txt = "、".join(format_week_label(w, include_cycle=False) for w in miss_wks)
            self._override_reminder = (
                f"⚠️ 特休優先：{date_str} 已設為「特休」（維持紅格，不覆蓋為排休）。"
                + (
                    f"目前已選排休 {cycle_off_days} 天（涵蓋 {done_wks}/{total_wks} 週），尚有 {len(miss_wks)} 週未選（{wks_txt}）。"
                    if miss_wks
                    else "（若要取消特休，請先點上方「特休日」再點一次該日）"
                )
            )
            self._update_reminder_banner(locked=False)
            return False

        if date_str in asst.scheduled_off_dates:
            set_assistant_scheduled_off(asst, date_str, False)
            self._override_reminder = ""
            saved = self._save_current_state()
            self._refresh_assistant_page()
            return saved

        wk = week_key_for_date(date_str)
        existing_other = sorted(
            ed for ed in asst.scheduled_off_dates if week_key_for_date(ed) == wk and ed != date_str
        )
        if len(existing_other) >= 2:
            oldest_d = existing_other[0]
            if self.show_popups:
                ans = QtWidgets.QMessageBox.question(
                    self,
                    "確認更換排休日",
                    f"該週已達排休上限 2 天（{', '.join(existing_other)}），是否將最早的 {oldest_d} 改為 {date_str}？",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
                    QtWidgets.QMessageBox.StandardButton.Cancel,
                )
                if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                    return False
            set_assistant_scheduled_off(asst, oldest_d, False)

        # Mirror CalendarTab: choosing a 排休 day clears this week's 特例不排休 override.
        set_assistant_week_no_off(self.state, asst.name, wk, False)
        set_assistant_scheduled_off(asst, date_str, True)
        self._override_reminder = ""
        saved = self._save_current_state()
        self._refresh_assistant_page()

        if len(existing_other) == 1:
            ws = dt.date.fromisoformat(wk)
            week_dates = [(ws + dt.timedelta(days=i)).isoformat() for i in range(7)]
            has_annual_in_wk = any(d in asst.annual_leave_dates for d in week_dates)
            if not has_annual_in_wk and self.show_popups:
                QtWidgets.QMessageBox.warning(
                    self,
                    "⚠️ 過勞風險警告",
                    "警告：連續12診 過勞！！\n\n"
                    "本週已點選 2 天排休且未請特休，將會排成「四天連上 12 診」，"
                    "請務必留意身體負荷（系統不限制，仍已為您登記；若要排滿 12 診其中 1 天需排休在週六）。",
                )
        return saved

    def submit_and_lock(self, confirm_partial: bool = True) -> bool:
        if self._corrupt_file_guard is not None:
            return False
        asst = self.state.assistants.get(self._active_assistant_name)
        if asst is None:
            return False
        if self.state.finalized:
            if self.show_popups:
                QtWidgets.QMessageBox.information(self, "已定案鎖死", "本月班表已定案鎖死。")
            return False

        c_idx = max(1, int(self._active_cycle or 1))
        if is_assistant_cycle_locked(self.state, asst.name, c_idx) and not self._dirty_unsaved:
            self._refresh_assistant_page()
            return True

        if not is_assistant_cycle_locked(self.state, asst.name, c_idx):
            _done_wks, _total_wks, _miss_wks, _cycle_off_days, lock_progress = _assistant_cycle_lock_progress(
                self.state, asst, c_idx
            )
            if lock_progress < MIN_CYCLE_OFF_DAYS_TO_LOCK:
                if self.show_popups:
                    QtWidgets.QMessageBox.warning(
                        self,
                        "尚未選滿兩天排休",
                        f"{asst.name} 目前僅選了 {lock_progress}/{MIN_CYCLE_OFF_DAYS_TO_LOCK} 天排休，"
                        f"至少須選滿 {MIN_CYCLE_OFF_DAYS_TO_LOCK} 天排休才可儲存送出並鎖定。",
                    )
                return False

            set_assistant_cycle_locked(self.state, asst.name, c_idx, True)

        self._override_reminder = ""
        if not self._save_current_state():
            self._dirty_unsaved = True
            self._refresh_assistant_page()
            return False

        self._refresh_assistant_page()
        self._refresh_picker_page()

        if self.show_popups:
            QtWidgets.QMessageBox.information(
                self,
                "已儲存並鎖定",
                f"🔒 {asst.name} 第 {c_idx} 週期排休與特休已儲存送出並鎖定！\n即將返回主畫面。",
            )
        self.open_home()
        return True

    def unlock_self(self) -> bool:
        if self._corrupt_file_guard is not None:
            return False
        asst = self.state.assistants.get(self._active_assistant_name)
        if asst is None or self.state.finalized:
            return False
        c_idx = max(1, int(self._active_cycle or 1))
        if not is_assistant_cycle_locked(self.state, asst.name, c_idx):
            self._refresh_assistant_page()
            return True
        prev_weekly_locks = copy.deepcopy(self.state.weekly_off_locks)
        prev_cycle_locks = copy.deepcopy(self.state.assistant_cycle_locks)
        prev_leave_locked = asst.leave_locked
        prev_dirty = self._dirty_unsaved
        prev_override = self._override_reminder
        set_assistant_cycle_locked(self.state, asst.name, c_idx, False)
        if not self._save_current_state():
            self.state.weekly_off_locks = prev_weekly_locks
            self.state.assistant_cycle_locks = prev_cycle_locks
            asst.leave_locked = prev_leave_locked
            self._dirty_unsaved = prev_dirty
            self._override_reminder = prev_override
            self._refresh_assistant_page()
            return False
        self._override_reminder = "🔓 已解鎖！您可以安心重新修改排休與特休，改完後再按一次「💾 儲存送出並鎖定」即可。"
        self._refresh_assistant_page()
        self._refresh_picker_page()
        return True

    def _on_submit_or_unlock_clicked(self) -> None:
        asst = self.state.assistants.get(self._active_assistant_name)
        c_idx = max(1, int(self._active_cycle or 1))
        locked = bool(asst is not None and is_assistant_cycle_locked(self.state, asst.name, c_idx))
        if locked and not self._dirty_unsaved and not self.state.finalized:
            self.unlock_self()
        else:
            self.submit_and_lock(confirm_partial=True)

    def open_leader_mode(self) -> Any:
        if not self._guard_unsaved_navigation():
            return None
        from .main_window import MainWindow

        self.hide()
        kwargs: dict[str, Any] = {
            "state_dir": self.state_dir,
            "auto_solve_on_empty": False,
            "show_error_popup": self.show_popups,
        }
        if "on_back_to_portal" in inspect.signature(MainWindow.__init__).parameters:
            kwargs["on_back_to_portal"] = self._return_from_leader

        mw = MainWindow(**kwargs)
        self._leader_window = mw
        c_idx = max(1, int(self._active_cycle or 1))
        ty, tm = self._target_year_month_for_cycle(c_idx)
        if (ty, tm) != (mw.current_year, mw.current_month) and state_path_for_month(self.state_dir, ty, tm).exists():
            mw.switch_month(ty, tm, target_cycle=c_idx)
        elif mw.get_active_cycle_index() != c_idx:
            mw._on_active_cycle_changed(c_idx)
        mw.show()
        return mw

    def _return_from_leader(self) -> None:
        mw = self._leader_window
        self._leader_window = None
        if mw is not None:
            mw.hide()
            mw.deleteLater()
        self.open_home()
        self.show()
        self.raise_()
        self.activateWindow()
