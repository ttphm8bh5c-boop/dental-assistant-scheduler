"""Entry point for the Dental Assistant Smart Scheduling Desktop GUI (PySide6 Qt 6 + Tkinter fallback)."""

from __future__ import annotations

import sys
import time


def main() -> None:
    try:
        from PySide6 import QtGui, QtWidgets
        from app_startup import (
            SingleInstanceGuard,
            StartupSplashScreen,
            _find_splash_icon,
            show_already_running_warning,
        )
    except ImportError:
        from dental_scheduler.ui.main_window import DentalSchedulerApp

        app = DentalSchedulerApp(auto_solve_on_empty=True)
        app.run()
        return

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setApplicationName("智慧牙科助理排班系統")
    app.setApplicationDisplayName("智慧牙科助理排班系統")
    app.setOrganizationName("DentalScheduler")
    app.setStyle("Fusion")
    icon_path = _find_splash_icon()
    if icon_path is not None:
        app.setWindowIcon(QtGui.QIcon(str(icon_path)))

    guard = SingleInstanceGuard()
    if not guard.acquire():
        show_already_running_warning()
        raise SystemExit(0)

    try:
        start_ts = time.monotonic()
        splash = StartupSplashScreen()
        splash.show()
        app.processEvents()

        from dental_scheduler.qt_ui.main_window import run_qt_app

        raise SystemExit(
            run_qt_app(
                splash=splash,
                splash_start_ts=start_ts,
                splash_min_sec=1.0,
                instance_guard=guard,
                exec_loop=True,
            )
        )
    finally:
        guard.release()


if __name__ == "__main__":
    main()
