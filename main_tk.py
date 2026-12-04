"""Legacy Tkinter fallback launcher for Dental Assistant Smart Scheduling GUI."""

from __future__ import annotations

from dental_scheduler.ui.main_window import DentalSchedulerApp


def main() -> None:
    app = DentalSchedulerApp(auto_solve_on_empty=True)
    app.run()


if __name__ == "__main__":
    main()
