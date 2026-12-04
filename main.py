"""Entry point for the Dental Assistant Smart Scheduling Desktop GUI (PySide6 Qt 6 + Tkinter fallback)."""

from __future__ import annotations


def main() -> None:
    try:
        from dental_scheduler.qt_ui import run_qt_app

        raise SystemExit(run_qt_app())
    except ImportError:
        from dental_scheduler.ui.main_window import DentalSchedulerApp

        app = DentalSchedulerApp(auto_solve_on_empty=True)
        app.run()


if __name__ == "__main__":
    main()
