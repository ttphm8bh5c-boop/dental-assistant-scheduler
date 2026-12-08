"""Lightweight single-instance guard and instant startup splash screen.

This module intentionally imports ONLY Python standard library modules and
PySide6 QtWidgets/QtGui/QtCore (never dental_scheduler, ortools, or openpyxl)
so the splash screen renders immediately on launch before heavy imports load.
"""

from __future__ import annotations

import ctypes
import html
from pathlib import Path
import re
import sys
import time
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

ERROR_ALREADY_EXISTS = 183
DEFAULT_MUTEX_NAME = "Local\\DentalAssistantScheduler_SingleInstance_v1"

CHANGELOG_BULLETS: tuple[str, ...] = (
    "一、排班基本規則",
    "• 一週七天（週日～週六）：週日不開診、週六無夜診",
    "• 標準 5 天內上滿 12 診（Ruby／Lily 10 診），全日三診隔天盡量不接早診",
    "• 該週每一個國定假日減排 2 診；每選一天特休減排 2 診",
    "• 每週排休 1 天（最多可選 2 天；送出鎖定後可再按一次解鎖後悔）",
    "• ⚠️ 不請特休卻排休 2 天：一週扣掉週日和 2 天排休，只剩 4 天可以上班，卻一樣要上滿 12 診（其中 1 天排休一定得選週六，不然上不滿）＝ 連續 4 天從早上到晚上、連續12診 過勞！！對身體非常不健康，真的不建議！",
    "二、AI 同步算最優解（沒有先選先贏）",
    "• CP-SAT 從約 2^324 組合同步計算最優解，與助理選排休順序無關（沒有先選先贏）",
    "三、AI 排完交還人工微調",
    "• 解完後 AI 不再介入，由「我是老闆」點格子調班補人，系統即時算出目前排班情形並溫馨提醒（週日／週六晚診除外）",
    "—",
    "• v1.4.1 紫色排休協調引導：單診格調班點選紫色排休／請假助理時，改為提示並一鍵跳轉至「助理排假月曆」聚焦該助理與日期，不再直接刪除排休或硬排。",
    "• v1.4 人工點格調班與即時復原：點選任一門診格即可填入／移人／換人，附復原鍵與 A4 直式每週一頁 PDF／Excel 預覽列印。",
    "• v1.2 導引式入口與密碼驗證：首頁「我是助理／我是老闆」分流、4/8 位數密碼登入、助理選單黑／灰顏色提示已鎖狀態與跨月名單密碼自動同步。",
    "• v1.1 人性化排休、特休與值日生：強制每週必留至少 1 天排休（0 早＋晚拆班）、特休固定折抵 2 診，並於班表與 A4 直式 PDF／Excel 最底列保留「值日生：」手寫格。",
)


class SingleInstanceGuard:
    """Prevent launching a second instance of the application."""

    def __init__(self, mutex_name: str = DEFAULT_MUTEX_NAME) -> None:
        self.mutex_name = mutex_name
        self.acquired = False
        self._handle: Optional[int] = None
        self._kernel32 = None
        self._lock_file: Optional[QtCore.QLockFile] = None

    def acquire(self) -> bool:
        if self.acquired:
            return True
        if sys.platform.startswith("win"):
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int

            handle = kernel32.CreateMutexW(None, False, self.mutex_name)
            last_err = ctypes.get_last_error()
            if not handle:
                self.acquired = False
                return False
            if last_err == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                self._handle = None
                self.acquired = False
                return False
            self._kernel32 = kernel32
            self._handle = int(handle)
            self.acquired = True
            return True

        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", self.mutex_name)
        lock_path = Path(QtCore.QDir.tempPath()) / f"{safe_name}.lock"
        lock = QtCore.QLockFile(str(lock_path))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            self.acquired = False
            return False
        self._lock_file = lock
        self.acquired = True
        return True

    def release(self) -> None:
        if sys.platform.startswith("win"):
            if self._handle is not None and self._kernel32 is not None:
                try:
                    self._kernel32.CloseHandle(ctypes.c_void_p(self._handle))
                finally:
                    self._handle = None
                    self._kernel32 = None
            self.acquired = False
            return

        if self._lock_file is not None:
            try:
                self._lock_file.unlock()
            finally:
                self._lock_file = None
        self.acquired = False


def show_already_running_warning(parent: Optional[QtWidgets.QWidget] = None) -> None:
    """Display a clear Traditional Chinese warning when a second instance is launched."""
    QtWidgets.QMessageBox.warning(
        parent,
        "程式已在執行中",
        "「智慧牙科助理排班系統」已經開啟，請勿重複啟動。\n\n請切回已開啟的視窗使用。",
    )


def _find_splash_icon() -> Optional[Path]:
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        root = Path(meipass)
    else:
        root = Path(__file__).resolve().parent
    assets_dir = root / "assets"
    for candidate in ("AppIcon_1024.png", "app_icon.ico"):
        p = assets_dir / candidate
        if p.exists():
            return p
    return None


def _splash_font_family() -> str:
    if sys.platform == "darwin":
        return "PingFang TC"
    if sys.platform.startswith("win"):
        return "Microsoft JhengHei UI"
    return "Noto Sans CJK TC"


class StartupSplashScreen(QtWidgets.QWidget):
    """Frameless centered startup splash screen with version changelog and '開始排班' button."""

    start_requested = QtCore.Signal()

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        flags = (
            QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        super().__init__(parent, flags)
        self.setFixedSize(600, 560)
        self.setWindowTitle("智慧牙科助理排班系統")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)

        self._is_ready: bool = False
        self._start_clicked: bool = False
        self._closed_without_start: bool = False
        self._wait_loop: Optional[QtCore.QEventLoop] = None

        font_family = _splash_font_family()
        self.setStyleSheet(
            f"""
            StartupSplashScreen {{
                background-color: #FFFFFF;
                border: 1.5px solid #CBD5E1;
                font-family: "{font_family}", "Segoe UI", sans-serif;
            }}
            """
        )

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        accent_bar = QtWidgets.QFrame()
        accent_bar.setFixedHeight(8)
        accent_bar.setStyleSheet("background-color: #1D4ED8; border: none;")
        outer.addWidget(accent_bar)

        body = QtWidgets.QWidget()
        body_lay = QtWidgets.QVBoxLayout(body)
        body_lay.setContentsMargins(24, 16, 24, 16)
        body_lay.setSpacing(8)

        # ---- Header block (Icon + Title + Edition + Subtitle + Meta) ----
        icon_path = _find_splash_icon()
        if icon_path is not None:
            pix = QtGui.QPixmap(str(icon_path))
            if not pix.isNull():
                icon_lbl = QtWidgets.QLabel()
                icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                icon_lbl.setPixmap(
                    pix.scaled(
                        58,
                        58,
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                        QtCore.Qt.TransformationMode.SmoothTransformation,
                    )
                )
                body_lay.addWidget(icon_lbl)

        self.title_label = QtWidgets.QLabel("智慧牙科助理排班系統")
        self.title_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.title_label.setStyleSheet(
            f'font-family: "{font_family}"; font-size: 16.5pt; font-weight: 700; color: #0F172A;'
        )
        body_lay.addWidget(self.title_label)

        self.edition_label = QtWidgets.QLabel("佳禾牙醫體系特供版")
        self.edition_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.edition_label.setStyleSheet(
            f'font-family: "{font_family}"; font-size: 10.5pt; font-weight: 700; color: #047857;'
        )
        body_lay.addWidget(self.edition_label)

        self.subtitle_label = QtWidgets.QLabel("Windows 專用・不需聯網・不會外泄隱私")
        self.subtitle_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setStyleSheet(
            f'font-family: "{font_family}"; font-size: 9.5pt; font-weight: 700; '
            "color: #1D4ED8; background-color: #EFF6FF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 4px 12px;"
        )
        body_lay.addWidget(self.subtitle_label, 0, QtCore.Qt.AlignmentFlag.AlignCenter)

        self.meta_label = QtWidgets.QLabel("版本 1.4.1  ｜  作者：羅崇晉")
        self.meta_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.meta_label.setStyleSheet(
            f'font-family: "{font_family}"; font-size: 9pt; color: #475569;'
        )
        body_lay.addWidget(self.meta_label)

        # ---- Changelog Panel (版本修改內容) ----
        changelog_card = QtWidgets.QFrame()
        changelog_card.setStyleSheet(
            "QFrame { background-color: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 8px; }"
        )
        cl_lay = QtWidgets.QVBoxLayout(changelog_card)
        cl_lay.setContentsMargins(12, 8, 12, 8)
        cl_lay.setSpacing(4)

        self.changelog_title_label = QtWidgets.QLabel("📋 排班規則開宗明義（v1.4.1）")
        self.changelog_title_label.setStyleSheet(
            f'font-family: "{font_family}"; font-size: 9.5pt; font-weight: 700; color: #0F172A; '
            "border: none; background: transparent;"
        )
        cl_lay.addWidget(self.changelog_title_label)

        self.changelog_box = QtWidgets.QTextEdit()
        self.changelog_box.setReadOnly(True)
        self.changelog_box.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        warn_phrase = "• ⚠️ 不請特休卻排休 2 天：一週扣掉週日和 2 天排休，只剩 4 天可以上班，卻一樣要上滿 12 診（其中 1 天排休一定得選週六，不然上不滿）＝ 連續 4 天從早上到晚上、連續12診 過勞！！對身體非常不健康，真的不建議！"
        html_lines: list[str] = []
        for line in CHANGELOG_BULLETS:
            if not line:
                html_lines.append('<div style="height:4px;"></div>')
                continue
            if line == "—":
                html_lines.append('<hr style="border:none; border-top:1px solid #CBD5E1; margin:6px 0;">')
                continue
            escaped = html.escape(line)
            if line in (
                "一、排班基本規則",
                "二、AI 同步算最優解（沒有先選先贏）",
                "三、AI 排完交還人工微調",
            ):
                html_lines.append(
                    f'<p style="margin:4px 0 2px 0; font-weight:800; color:#0F172A;">{escaped}</p>'
                )
            elif line == warn_phrase:
                html_lines.append(
                    f'<p style="margin:0 0 3px 0; line-height:1.4;"><span style="color:#DC2626; font-weight:800;">{escaped}</span></p>'
                )
            else:
                html_lines.append(f'<p style="margin:0 0 2px 0; line-height:1.4;">{escaped}</p>')
        self.changelog_box.setHtml("".join(html_lines))
        self.changelog_box.setStyleSheet(
            f'QTextEdit {{ font-family: "{font_family}"; font-size: 8.8pt; color: #334155; '
            "background-color: transparent; border: none; }"
        )
        cl_lay.addWidget(self.changelog_box, 1)
        body_lay.addWidget(changelog_card, 1)

        # ---- Footer Row: Status (Left) + Start Button (Bottom-Right) ----
        footer = QtWidgets.QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.setSpacing(10)

        self.status_label = QtWidgets.QLabel("正在載入系統，請稍候...")
        self.status_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.status_label.setStyleSheet(
            f'font-family: "{font_family}"; font-size: 9pt; color: #64748B;'
        )
        footer.addWidget(self.status_label, 1)

        self.btn_start = QtWidgets.QPushButton("我知道了")
        self.btn_start.setEnabled(False)
        self.btn_start.setDefault(True)
        self.btn_start.setAutoDefault(True)
        self.btn_start.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_start.setFixedHeight(32)
        self.btn_start.setMinimumWidth(96)
        self.btn_start.setStyleSheet(
            f"""
            QPushButton {{
                font-family: "{font_family}";
                font-size: 9.5pt;
                font-weight: 700;
                color: #FFFFFF;
                background-color: #1D4ED8;
                border: 1px solid #1D4ED8;
                border-radius: 6px;
                padding: 4px 16px;
            }}
            QPushButton:hover:enabled {{
                background-color: #1E40AF;
                border-color: #1E40AF;
            }}
            QPushButton:pressed:enabled {{
                background-color: #1E3A8A;
            }}
            QPushButton:disabled {{
                background-color: #CBD5E1;
                border-color: #CBD5E1;
                color: #64748B;
            }}
            """
        )
        self.btn_start.clicked.connect(self._on_start_clicked)
        footer.addWidget(self.btn_start, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        body_lay.addLayout(footer)

        outer.addWidget(body, 1)
        self._center_on_screen()

    def set_ready(self, ready: bool = True) -> None:
        """Enable the '開始排班' button and prompt the user when initialization finishes."""
        self._is_ready = bool(ready)
        self.btn_start.setEnabled(self._is_ready)
        if self._is_ready:
            self.status_label.setText("已準備完成，閱讀完規則後請點擊「我知道了」進入")
            self.status_label.setStyleSheet(
                f'font-family: "{_splash_font_family()}"; font-size: 9pt; font-weight: 600; color: #047857;'
            )
            self.btn_start.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)
        else:
            self.status_label.setText("正在載入系統，請稍候...")
            self.status_label.setStyleSheet(
                f'font-family: "{_splash_font_family()}"; font-size: 9pt; color: #64748B;'
            )

    def _on_start_clicked(self) -> None:
        if not self._is_ready:
            return
        self._start_clicked = True
        self.start_requested.emit()
        if self._wait_loop is not None and self._wait_loop.isRunning():
            self._wait_loop.quit()

    def wait_for_start(self) -> bool:
        """Block cleanly in a Qt event loop until '開始排班' is clicked (True) or splash closed (False)."""
        if self._start_clicked:
            return True
        if self._closed_without_start or not self.isVisible():
            if not self.isVisible():
                self.show()
                self.raise_()
                self.activateWindow()
        if not self._is_ready:
            self.set_ready(True)
        loop = QtCore.QEventLoop(self)
        self._wait_loop = loop
        try:
            loop.exec()
        finally:
            self._wait_loop = None
        return bool(self._start_clicked)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Space):
            if self._is_ready and self.btn_start.isEnabled():
                self._on_start_clicked()
                event.accept()
                return
        elif event.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self._start_clicked:
            self._closed_without_start = True
        if self._wait_loop is not None and self._wait_loop.isRunning():
            self._wait_loop.quit()
        super().closeEvent(event)

    def _center_on_screen(self) -> None:
        screen = QtWidgets.QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + (geo.height() - self.height()) // 2
        self.move(x, y)


def wait_remaining_splash(start_ts: float, min_seconds: float = 1.0) -> None:
    """Keep the splash screen responsive until at least `min_seconds` have elapsed."""
    elapsed = time.monotonic() - start_ts
    remaining_ms = int(round((min_seconds - elapsed) * 1000))
    if remaining_ms <= 0:
        return
    loop = QtCore.QEventLoop()
    QtCore.QTimer.singleShot(remaining_ms, loop.quit)
    loop.exec()
