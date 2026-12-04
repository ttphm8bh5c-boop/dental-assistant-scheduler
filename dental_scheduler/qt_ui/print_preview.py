"""Native Qt 6 A4 Print Preview, Direct Printer Output, and Native PDF Export."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6 import QtCore, QtGui, QtPrintSupport, QtWidgets

from dental_scheduler.models import AppState, check_result_freshness, month_week_labels
from dental_scheduler.print_sheet import generate_qt_printable_html, save_printable_html
from dental_scheduler.solver import ScheduleResult
from .theme import app_export_dir


def _require_fresh_for_output(
    state: AppState,
    result: Optional[ScheduleResult],
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
) -> None:
    """Enforce verified fresh result before rendering/printing/exporting PDF unless allow_stale=True."""
    if allow_stale:
        return
    if result is None:
        if state.active_clinics():
            raise ValueError("尚未產生排班結果，無法列印或匯出 PDF。")
        return
    freshness, reason = check_result_freshness(
        state, result, adjacent_states=adjacent_states
    )
    if freshness != "fresh":
        raise ValueError(f"無法輸出列印／PDF（{reason}），請先重新排班後再輸出。")


def _configure_a4_printer(printer: QtPrintSupport.QPrinter) -> None:
    printer.setPageSize(QtGui.QPageSize(QtGui.QPageSize.PageSizeId.A4))
    printer.setPageOrientation(QtGui.QPageLayout.Orientation.Portrait)
    printer.setPageMargins(QtCore.QMarginsF(6, 6, 6, 6), QtGui.QPageLayout.Unit.Millimeter)


def render_schedule_to_printer(
    printer: QtPrintSupport.QPrinter,
    state: AppState,
    result: Optional[ScheduleResult],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
) -> None:
    """Render clinic weekly A4 sheet(s) cleanly onto a Qt QPrinter (Preview, Printer, or PDF)."""
    _require_fresh_for_output(
        state, result, allow_stale=allow_stale, adjacent_states=adjacent_states
    )
    html_str = generate_qt_printable_html(
        state,
        result,
        week_indices=week_indices,
        show_time_hints=show_time_hints,
    )
    doc = QtGui.QTextDocument()
    doc.setDocumentMargin(0)
    page_rect = printer.pageRect(QtPrintSupport.QPrinter.Unit.Point)
    doc.setPageSize(QtCore.QSizeF(page_rect.width(), page_rect.height()))
    doc.setHtml(html_str)
    doc.print_(printer)


def export_schedule_pdf(
    state: AppState,
    result: Optional[ScheduleResult],
    filepath: str,
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
) -> str:
    """Export clinic weekly roster directly to a native A4 PDF file."""
    _require_fresh_for_output(
        state, result, allow_stale=allow_stale, adjacent_states=adjacent_states
    )
    out = Path(filepath)
    out.parent.mkdir(parents=True, exist_ok=True)
    printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QtPrintSupport.QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(out))
    _configure_a4_printer(printer)
    render_schedule_to_printer(
        printer,
        state,
        result,
        week_indices=week_indices,
        show_time_hints=show_time_hints,
        allow_stale=allow_stale,
        adjacent_states=adjacent_states,
    )
    return str(out)


class PrintPreviewDialog(QtWidgets.QDialog):
    """Native Qt 6 A4 Weekly Roster Print Preview matching clinic's paper layout."""

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        state: AppState,
        result: Optional[ScheduleResult],
        allow_stale: bool = False,
        adjacent_states: Optional[list[AppState]] = None,
    ):
        _require_fresh_for_output(
            state, result, allow_stale=allow_stale, adjacent_states=adjacent_states
        )
        super().__init__(parent)
        self.state = state
        self.result = result
        self.allow_stale = allow_stale
        self.adjacent_states = adjacent_states
        self._week_labels = month_week_labels(state.year, state.month, exclude_sunday=True)
        self._week_keys = sorted(self._week_labels.keys())
        self._selected_week: Optional[int] = self._week_keys[0] if self._week_keys else None  # None = all weeks
        self._week_btns: dict[Optional[int], QtWidgets.QPushButton] = {}

        self.setWindowTitle(f"預覽列印 — {state.year} 年 {state.month} 月診所週班表 (A4)")
        self.resize(1120, 820)

        self.printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.PrinterMode.HighResolution)
        _configure_a4_printer(self.printer)

        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # Toolbar row 1: Week switcher + time hint toggle + actions
        bar = QtWidgets.QFrame()
        bar.setObjectName("Card")
        b_lay = QtWidgets.QHBoxLayout(bar)
        b_lay.setContentsMargins(10, 6, 10, 6)
        b_lay.setSpacing(6)

        prev_btn = QtWidgets.QPushButton("◀ 上一週")
        prev_btn.clicked.connect(lambda: self._step_week(-1))
        b_lay.addWidget(prev_btn)

        for w_idx in self._week_keys:
            btn = QtWidgets.QPushButton(self._week_labels[w_idx])
            btn.clicked.connect(lambda _c=False, w=w_idx: self._select_week(w))
            b_lay.addWidget(btn)
            self._week_btns[w_idx] = btn

        next_btn = QtWidgets.QPushButton("下一週 ▶")
        next_btn.clicked.connect(lambda: self._step_week(1))
        b_lay.addWidget(next_btn)

        all_btn = QtWidgets.QPushButton("全部週次（整月）")
        all_btn.clicked.connect(lambda: self._select_week(None))
        b_lay.addWidget(all_btn)
        self._week_btns[None] = all_btn

        b_lay.addStretch()

        self.time_hints_cb = QtWidgets.QCheckBox("顯示自訂時間 (▲16:30)")
        self.time_hints_cb.setChecked(True)
        self.time_hints_cb.stateChanged.connect(self._refresh_preview)
        b_lay.addWidget(self.time_hints_cb)

        lay.addWidget(bar)

        # Toolbar row 2: Zoom + Print + PDF + HTML
        bar2 = QtWidgets.QFrame()
        bar2.setObjectName("SubCard")
        b2 = QtWidgets.QHBoxLayout(bar2)
        b2.setContentsMargins(10, 5, 10, 5)
        b2.setSpacing(6)

        b2.addWidget(QtWidgets.QLabel("檢視縮放："))
        fit_w = QtWidgets.QPushButton("符合寬度")
        fit_p = QtWidgets.QPushButton("整頁預覽")
        zin = QtWidgets.QPushButton("🔍+")
        zout = QtWidgets.QPushButton("🔍-")
        b2.addWidget(fit_w)
        b2.addWidget(fit_p)
        b2.addWidget(zin)
        b2.addWidget(zout)
        b2.addStretch()

        html_btn = QtWidgets.QPushButton("💾 另存列印檔 (.html)")
        html_btn.clicked.connect(self._save_html)
        b2.addWidget(html_btn)

        pdf_btn = QtWidgets.QPushButton("📄 匯出 A4 PDF")
        pdf_btn.setObjectName("PrimaryBtn")
        pdf_btn.clicked.connect(self._export_pdf)
        b2.addWidget(pdf_btn)

        print_btn = QtWidgets.QPushButton("🖨️ 直接列印")
        print_btn.setObjectName("SuccessBtn")
        print_btn.clicked.connect(self._print_direct)
        b2.addWidget(print_btn)

        close_btn = QtWidgets.QPushButton("關閉")
        close_btn.clicked.connect(self.accept)
        b2.addWidget(close_btn)
        lay.addWidget(bar2)

        # Native Qt PrintPreviewWidget
        self.preview = QtPrintSupport.QPrintPreviewWidget(self.printer, self)
        self.preview.paintRequested.connect(self._on_paint_requested)
        lay.addWidget(self.preview, 1)

        fit_w.clicked.connect(self.preview.fitToWidth)
        fit_p.clicked.connect(self.preview.fitInView)
        zin.clicked.connect(lambda: self.preview.zoomIn(1.15))
        zout.clicked.connect(lambda: self.preview.zoomOut(1.15))

        self._update_week_btn_styles()
        self.preview.fitToWidth()

    def _target_week_indices(self) -> Optional[list[int]]:
        return None if self._selected_week is None else [self._selected_week]

    def _select_week(self, week_idx: Optional[int]) -> None:
        self._selected_week = week_idx
        self._update_week_btn_styles()
        self._refresh_preview()

    def _step_week(self, delta: int) -> None:
        if not self._week_keys:
            return
        if self._selected_week is None:
            self._selected_week = self._week_keys[0]
        else:
            pos = self._week_keys.index(self._selected_week)
            pos = max(0, min(len(self._week_keys) - 1, pos + delta))
            self._selected_week = self._week_keys[pos]
        self._update_week_btn_styles()
        self._refresh_preview()

    def _update_week_btn_styles(self) -> None:
        for key, btn in self._week_btns.items():
            btn.setObjectName("PrimaryBtn" if key == self._selected_week else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _refresh_preview(self) -> None:
        self.preview.updatePreview()

    def _on_paint_requested(self, printer: QtPrintSupport.QPrinter) -> None:
        render_schedule_to_printer(
            printer,
            self.state,
            self.result,
            week_indices=self._target_week_indices(),
            show_time_hints=self.time_hints_cb.isChecked(),
            allow_stale=self.allow_stale,
            adjacent_states=self.adjacent_states,
        )

    def _print_direct(self) -> None:
        dlg = QtPrintSupport.QPrintDialog(self.printer, self)
        dlg.setWindowTitle("列印週班表")
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self._on_paint_requested(self.printer)

    def _export_pdf(self) -> None:
        suffix = "整月" if self._selected_week is None else f"第{self._selected_week}週"
        default_name = str(app_export_dir() / f"{self.state.year}年{self.state.month}月_{suffix}_週班表.pdf")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "匯出 A4 PDF", default_name, "PDF 文件 (*.pdf)")
        if not path:
            return
        out = export_schedule_pdf(
            self.state,
            self.result,
            path,
            week_indices=self._target_week_indices(),
            show_time_hints=self.time_hints_cb.isChecked(),
            allow_stale=self.allow_stale,
            adjacent_states=self.adjacent_states,
        )
        QtWidgets.QMessageBox.information(self, "匯出成功", f"已匯出 A4 PDF：\n{out}")

    def _save_html(self) -> None:
        suffix = "整月" if self._selected_week is None else f"第{self._selected_week}週"
        default_name = str(app_export_dir() / f"{self.state.year}年{self.state.month}月_{suffix}_週班表.html")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "另存列印網頁", default_name, "HTML 列印檔 (*.html)")
        if not path:
            return
        out = save_printable_html(
            self.state,
            self.result,
            path,
            week_indices=self._target_week_indices(),
            show_time_hints=self.time_hints_cb.isChecked(),
        )
        QtWidgets.QMessageBox.information(self, "儲存成功", f"已儲存列印檔：\n{out}")
