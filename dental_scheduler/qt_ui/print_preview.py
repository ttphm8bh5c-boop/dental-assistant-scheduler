"""Native Qt 6 A4 Print Preview, Direct Printer Output, and Native PDF Export."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Iterable, Optional, Union

from PySide6 import QtCore, QtGui, QtPrintSupport, QtWidgets

from dental_scheduler.models import (
    AppState,
    check_result_freshness,
    cycle_date_range,
    cycle_index_for_date,
    format_week_label,
    week_key_for_date,
)
from dental_scheduler.print_sheet import (
    export_weeks_pdf as _export_weeks_pdf_core,
    format_result_status_badge,
    render_weeks_to_painter_device,
    resolve_week_keys,
    save_printable_html,
)
from dental_scheduler.solver import ScheduleResult
from .theme import app_export_dir


def _require_fresh_for_output(
    state: AppState,
    result: Optional[ScheduleResult],
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[list[str]] = None,
) -> None:
    """Enforce verified fresh result before rendering/printing/exporting PDF unless allow_stale=True."""
    if allow_stale:
        return
    if result is None:
        if state.active_clinics():
            raise ValueError("尚未產生排班結果，無法列印或匯出 PDF。")
        return
    freshness, reason = check_result_freshness(
        state, result, adjacent_states=adjacent_states, target_week_keys=target_week_keys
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
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
) -> None:
    """Render clinic weekly A4 sheet(s) strictly 1 week per page onto a Qt QPrinter."""
    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices, result=result)
    _require_fresh_for_output(
        state, result, allow_stale=allow_stale, adjacent_states=adjacent_states,
        target_week_keys=target_weeks,
    )
    render_weeks_to_painter_device(
        printer,
        state,
        result,
        week_keys=target_weeks,
        show_time_hints=show_time_hints,
        adjacent_states=adjacent_states,
    )


def export_schedule_pdf(
    state: AppState,
    result: Optional[ScheduleResult],
    filepath: Union[str, Path],
    week_indices: Optional[list[int]] = None,
    show_time_hints: bool = True,
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
) -> str:
    """Export clinic weekly roster directly to a native A4 portrait PDF file (strictly 1 week per page)."""
    target_weeks = resolve_week_keys(state, week_keys=week_keys, week_indices=week_indices, result=result)
    _require_fresh_for_output(
        state, result, allow_stale=allow_stale, adjacent_states=adjacent_states,
        target_week_keys=target_weeks,
    )
    return _export_weeks_pdf_core(
        state,
        result,
        output_path=filepath,
        week_keys=target_weeks,
        show_time_hints=show_time_hints,
        allow_stale=True,  # already checked above
        adjacent_states=adjacent_states,
    )


def export_weeks_pdf(
    state: AppState,
    result: Optional[ScheduleResult],
    output_path: Union[str, Path],
    week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    show_time_hints: bool = True,
    allow_stale: bool = False,
    adjacent_states: Optional[list[AppState]] = None,
) -> str:
    """Export specified Sun-Sat week_keys (or all month weeks) to A4 portrait PDF (1 week per page)."""
    return export_schedule_pdf(
        state,
        result,
        filepath=output_path,
        week_keys=week_keys,
        show_time_hints=show_time_hints,
        allow_stale=allow_stale,
        adjacent_states=adjacent_states,
    )


class _FlowLayout(QtWidgets.QLayout):
    """Responsive wrapping flow layout so toolbar controls wrap cleanly on narrower/HiDPI screens."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget] = None,
        margin: int = 0,
        h_spacing: int = 6,
        v_spacing: int = 4,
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
            w = item.widget()
            if w is not None and w.isHidden():
                continue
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
        row: list[tuple[QtWidgets.QLayoutItem, int, QtCore.QSize]] = []

        def _flush_row(row_y: int, row_h: int) -> None:
            if test_only or not row:
                return
            for r_item, r_x, r_sz in row:
                offset_y = max(0, (row_h - r_sz.height()) // 2)
                r_item.setGeometry(QtCore.QRect(QtCore.QPoint(r_x, row_y + offset_y), r_sz))

        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h_space
            if next_x - self._h_space > eff.right() and line_height > 0:
                _flush_row(y, line_height)
                row.clear()
                x = eff.x()
                y += line_height + self._v_space
                next_x = x + sz.width() + self._h_space
                line_height = 0
            row.append((item, x, sz))
            x = next_x
            line_height = max(line_height, sz.height())

        _flush_row(y, line_height)
        return y + line_height - rect.y() + m.bottom()


class PrintPreviewDialog(QtWidgets.QDialog):
    """Native Qt 6 A4 Weekly Roster Print Preview matching the clinic's paper layout."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget],
        state: AppState,
        result: Optional[ScheduleResult],
        allow_stale: bool = False,
        adjacent_states: Optional[list[AppState]] = None,
        initial_week_key: Optional[str] = None,
        week_keys: Optional[Iterable[Union[str, dt.date]]] = None,
    ):
        target_weeks = resolve_week_keys(state, week_keys=week_keys, result=result)
        _require_fresh_for_output(
            state, result, allow_stale=allow_stale, adjacent_states=adjacent_states,
            target_week_keys=target_weeks,
        )
        super().__init__(parent)
        self.state = state
        self.result = result
        self.allow_stale = allow_stale
        self.adjacent_states = adjacent_states

        self._week_keys = target_weeks
        self._week_labels: dict[str, str] = {
            wk: format_week_label(wk, include_cycle=True) for wk in self._week_keys
        }
        self._cycle_index: int = (
            cycle_index_for_date(self._week_keys[0]) if self._week_keys else 1
        )
        cs_d, ce_d = cycle_date_range(self._cycle_index)
        self._cycle_start: dt.date = cs_d
        self._cycle_end: dt.date = ce_d
        self._selected_week: Optional[str] = None  # Default: show full 4-week rolling cycle (4 pages)
        self._week_btns: dict[Optional[str], QtWidgets.QPushButton] = {}

        self._status_badge = format_result_status_badge(result)
        badge_suffix = f" 【{self._status_badge['text']}】" if self._status_badge else ""
        self.setWindowTitle(
            f"預覽列印 — 第 {self._cycle_index} 週期 ({cs_d.month}/{cs_d.day}–{ce_d.month}/{ce_d.day} 四週變形班表) (A4 直式){badge_suffix}"
        )
        self.setWindowFlags(
            self.windowFlags()
            | QtCore.Qt.WindowType.WindowMinMaxButtonsHint
            | QtCore.Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumSize(0, 0)
        self._initial_frame_clamped = False

        self.printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.PrinterMode.HighResolution)
        _configure_a4_printer(self.printer)

        self._build_ui()
        self._apply_initial_geometry(parent)

        if initial_week_key:
            self.focus_week(initial_week_key)

    def _apply_initial_geometry(self, parent: Optional[QtWidgets.QWidget]) -> None:
        host_win = parent.window() if parent is not None else None
        screen: Optional[QtGui.QScreen] = None
        if host_win is not None:
            screen = host_win.screen()
            if screen is None:
                screen = QtGui.QGuiApplication.screenAt(host_win.frameGeometry().center())
        if screen is None:
            screen = QtGui.QGuiApplication.primaryScreen()

        if screen is None:
            self.resize(1120, 760)
            QtCore.QTimer.singleShot(0, self, self.preview.fitToWidth)
            return

        avail = screen.availableGeometry()
        max_w = max(560, avail.width() - 16)
        max_h = max(420, avail.height() - 40)
        fallback_w = min(1440, max_w, max(min(980, max_w), int(avail.width() * 0.90)))
        fallback_h = min(900, max_h, max(min(640, max_h), int(avail.height() * 0.88)))

        is_app_window = host_win is not None and (
            isinstance(host_win, QtWidgets.QMainWindow)
            or (host_win.width() >= 500 and host_win.height() >= 400)
        )
        if is_app_window:
            assert host_win is not None
            if host_win.isMaximized():
                norm_sz = host_win.normalGeometry().size()
                if norm_sz.isValid() and norm_sz.width() >= 500 and norm_sz.height() >= 400:
                    nw = min(max_w, max(min(640, max_w), norm_sz.width()))
                    nh = min(max_h, max(min(480, max_h), norm_sz.height()))
                else:
                    nw, nh = fallback_w, fallback_h
                self.resize(nw, nh)
                nx = avail.x() + max(0, (avail.width() - nw) // 2)
                ny = avail.y() + max(0, (avail.height() - nh) // 2)
                self.move(nx, ny)
                self.setWindowState(self.windowState() | QtCore.Qt.WindowState.WindowMaximized)
            else:
                target_w = min(max_w, max(min(640, max_w), host_win.width()))
                target_h = min(max_h, max(min(480, max_h), host_win.height()))
                self.resize(target_w, target_h)
                if host_win.isVisible():
                    center = host_win.frameGeometry().center()
                    tx = center.x() - target_w // 2
                    ty = center.y() - target_h // 2
                    tx = max(avail.x(), min(tx, avail.x() + avail.width() - target_w))
                    ty = max(avail.y(), min(ty, avail.y() + avail.height() - target_h))
                else:
                    tx = avail.x() + max(0, (avail.width() - target_w) // 2)
                    ty = avail.y() + max(0, (avail.height() - target_h) // 2)
                self.move(tx, ty)
        else:
            self.resize(fallback_w, fallback_h)
            fx = avail.x() + max(0, (avail.width() - fallback_w) // 2)
            fy = avail.y() + max(0, (avail.height() - fallback_h) // 2)
            self.move(fx, fy)

        QtCore.QTimer.singleShot(0, self, self.preview.fitToWidth)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if not self._initial_frame_clamped:
            self._initial_frame_clamped = True
            QtCore.QTimer.singleShot(0, self, self._clamp_frame_to_screen)

    def _clamp_frame_to_screen(self) -> None:
        if self.isMaximized() or not self.isVisible():
            return
        screen = (
            self.screen()
            or QtGui.QGuiApplication.screenAt(self.frameGeometry().center())
            or QtGui.QGuiApplication.primaryScreen()
        )
        if screen is None:
            return
        avail = screen.availableGeometry()
        fg = self.frameGeometry()
        dx = 0
        dy = 0
        if fg.right() > avail.right():
            dx = avail.right() - fg.right()
        if fg.left() + dx < avail.left():
            dx = avail.left() - fg.left()
        if fg.bottom() > avail.bottom():
            dy = avail.bottom() - fg.bottom()
        if fg.top() + dy < avail.top():
            dy = avail.top() - fg.top()
        if dx or dy:
            self.move(self.x() + dx, self.y() + dy)

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # Toolbar row 1: Week switcher + special start-time toggle (responsive wrapping)
        bar = QtWidgets.QFrame()
        bar.setObjectName("Card")
        bar_sp = QtWidgets.QSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        bar_sp.setHeightForWidth(True)
        bar.setSizePolicy(bar_sp)
        self._week_bar_layout = _FlowLayout(bar, margin=8, h_spacing=6, v_spacing=4)

        self.cycle_badge_lbl = QtWidgets.QLabel(
            f"🔄 第 {self._cycle_index} 週期 ({self._cycle_start.month}/{self._cycle_start.day}–{self._cycle_end.month}/{self._cycle_end.day}｜四週變形)"
        )
        self.cycle_badge_lbl.setParent(bar)
        self.cycle_badge_lbl.setStyleSheet(
            "background:#EDE9FE; color:#5B21B6; font-weight:700; padding:3px 7px; border-radius:4px;"
        )

        self.prev_btn = QtWidgets.QPushButton("◀ 上一週", bar)
        self.prev_btn.clicked.connect(lambda: self._step_week(-1))

        self.next_btn = QtWidgets.QPushButton("下一週 ▶", bar)
        self.next_btn.clicked.connect(lambda: self._step_week(1))

        self.all_btn = QtWidgets.QPushButton(
            f"本週期全部 {len(self._week_keys)} 週（{len(self._week_keys)} 頁）",
            bar,
        )
        self.all_btn.clicked.connect(lambda: self._select_week(None))

        self.time_hints_cb = QtWidgets.QCheckBox("顯示特殊起始時間 (如 16:30)", bar)
        self.time_hints_cb.setChecked(True)
        self.time_hints_cb.stateChanged.connect(self._refresh_preview)

        self._bar_frame = bar
        lay.addWidget(bar)
        self._rebuild_week_buttons()

        # Toolbar row 2: Zoom + Print + PDF (1-week & multi-week) + HTML (responsive wrapping)
        bar2 = QtWidgets.QFrame()
        bar2.setObjectName("SubCard")
        bar2_sp = QtWidgets.QSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        bar2_sp.setHeightForWidth(True)
        bar2.setSizePolicy(bar2_sp)
        b2 = _FlowLayout(bar2, margin=8, h_spacing=6, v_spacing=4)

        b2.addWidget(QtWidgets.QLabel("檢視縮放："))
        fit_w = QtWidgets.QPushButton("符合寬度")
        fit_p = QtWidgets.QPushButton("整頁預覽")
        zin = QtWidgets.QPushButton("放大")
        zout = QtWidgets.QPushButton("縮小")
        b2.addWidget(fit_w)
        b2.addWidget(fit_p)
        b2.addWidget(zin)
        b2.addWidget(zout)
        if self._status_badge:
            self.status_badge_lbl = QtWidgets.QLabel(f"【{self._status_badge['text']}】")
            kind_colors = {
                "formal": ("#DCFCE7", "#166534"),
                "diagnostic": ("#EDE9FE", "#5B21B6"),
                "trial": ("#FEF3C7", "#92400E"),
                "warn": ("#FEE2E2", "#991B1B"),
            }
            bg_c, fg_c = kind_colors.get(self._status_badge["kind"], ("#F1F5F9", "#0F172A"))
            self.status_badge_lbl.setStyleSheet(
                f"background:{bg_c}; color:{fg_c}; font-weight:700; padding:2px 6px; border-radius:4px;"
            )
            b2.addWidget(self.status_badge_lbl)

        html_btn = QtWidgets.QPushButton("另存列印檔 (.html)")
        html_btn.clicked.connect(self._save_html)
        b2.addWidget(html_btn)

        self.pdf_btn = QtWidgets.QPushButton("匯出目前預覽 PDF")
        self.pdf_btn.setObjectName("PrimaryBtn")
        self.pdf_btn.clicked.connect(self._export_pdf)
        b2.addWidget(self.pdf_btn)

        self.pdf_all_btn = QtWidgets.QPushButton(f"匯出本週期 {len(self._week_keys)} 週 A4 PDF")
        self.pdf_all_btn.clicked.connect(self._export_all_weeks_pdf)
        b2.addWidget(self.pdf_all_btn)

        print_btn = QtWidgets.QPushButton("直接列印")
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

    def _rebuild_week_buttons(self) -> None:
        static_widgets = {
            self.cycle_badge_lbl,
            self.prev_btn,
            self.next_btn,
            self.all_btn,
            self.time_hints_cb,
        }
        while self._week_bar_layout.count():
            item = self._week_bar_layout.takeAt(0)
            w = item.widget()
            if w is not None and w not in static_widgets:
                w.setParent(None)
                w.deleteLater()

        self._week_btns = {None: self.all_btn}
        self._week_bar_layout.addWidget(self.cycle_badge_lbl)
        self._week_bar_layout.addWidget(self.prev_btn)
        for wk in self._week_keys:
            lbl = self._week_labels.get(wk, format_week_label(wk, include_cycle=True))
            btn = QtWidgets.QPushButton(lbl, self._bar_frame)
            btn.clicked.connect(lambda _c=False, k=wk: self._select_week(k))
            self._week_bar_layout.addWidget(btn)
            self._week_btns[wk] = btn
        self._week_bar_layout.addWidget(self.next_btn)
        self._week_bar_layout.addWidget(self.all_btn)
        self._week_bar_layout.addWidget(self.time_hints_cb)
        self._week_bar_layout.invalidate()
        self._bar_frame.updateGeometry()

    @property
    def selected_week_key(self) -> Optional[str]:
        """Currently focused Sunday week_key, or None when showing all weeks."""
        return self._selected_week

    def focus_week(self, week_key: Union[str, int, dt.date]) -> None:
        """Jump directly to a specific Sun-Sat week (by Sunday week_key, any date, or legacy week index)."""
        resolved = resolve_week_keys(self.state, week_keys=[week_key])
        if not resolved:
            return
        wk = resolved[0]
        if wk not in self._week_keys:
            self._week_keys = sorted(set(self._week_keys) | {wk})
            self._week_labels[wk] = format_week_label(wk, include_cycle=True)
            self._rebuild_week_buttons()
        self._select_week(wk)

    def _target_week_keys(self) -> list[str]:
        if self._selected_week is None:
            return list(self._week_keys)
        return [self._selected_week]

    def _select_week(self, week_key: Optional[str]) -> None:
        self._selected_week = week_key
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
            week_keys=self._target_week_keys(),
            show_time_hints=self.time_hints_cb.isChecked(),
            allow_stale=self.allow_stale,
            adjacent_states=self.adjacent_states,
        )

    def _print_direct(self) -> None:
        dlg = QtPrintSupport.QPrintDialog(self.printer, self)
        dlg.setWindowTitle("列印診所紙本週班表")
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self._on_paint_requested(self.printer)

    def _export_pdf(self) -> None:
        weeks = self._target_week_keys()
        suffix = f"全部{len(weeks)}週" if self._selected_week is None else f"週_{self._selected_week}"
        default_name = str(
            app_export_dir()
            / f"第{self._cycle_index}週期_{self._cycle_start.strftime('%Y%m%d')}-{self._cycle_end.strftime('%Y%m%d')}_{suffix}_變形週班表.pdf"
        )
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "匯出 A4 PDF", default_name, "PDF 文件 (*.pdf)")
        if not path:
            return
        out = export_schedule_pdf(
            self.state,
            self.result,
            path,
            week_keys=weeks,
            show_time_hints=self.time_hints_cb.isChecked(),
            allow_stale=self.allow_stale,
            adjacent_states=self.adjacent_states,
        )
        QtWidgets.QMessageBox.information(
            self,
            "匯出成功",
            f"已匯出 A4 直式 PDF（共 {len(weeks)} 頁）：\n{out}",
        )

    def _export_all_weeks_pdf(self) -> None:
        weeks = list(self._week_keys)
        default_name = str(
            app_export_dir()
            / f"第{self._cycle_index}週期_{self._cycle_start.strftime('%Y%m%d')}-{self._cycle_end.strftime('%Y%m%d')}_全部{len(weeks)}週_變形週班表.pdf"
        )
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "匯出本週期全部週次 A4 PDF", default_name, "PDF 文件 (*.pdf)"
        )
        if not path:
            return
        out = export_schedule_pdf(
            self.state,
            self.result,
            path,
            week_keys=weeks,
            show_time_hints=self.time_hints_cb.isChecked(),
            allow_stale=self.allow_stale,
            adjacent_states=self.adjacent_states,
        )
        QtWidgets.QMessageBox.information(
            self,
            "匯出成功",
            f"已匯出本週期全部週次 A4 直式 PDF（共 {len(weeks)} 頁）：\n{out}",
        )

    def _save_html(self) -> None:
        weeks = self._target_week_keys()
        suffix = f"全部{len(weeks)}週" if self._selected_week is None else f"週_{self._selected_week}"
        default_name = str(
            app_export_dir()
            / f"第{self._cycle_index}週期_{self._cycle_start.strftime('%Y%m%d')}-{self._cycle_end.strftime('%Y%m%d')}_{suffix}_變形週班表.html"
        )
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "另存列印網頁", default_name, "HTML 列印檔 (*.html)")
        if not path:
            return
        out = save_printable_html(
            self.state,
            self.result,
            path,
            week_keys=weeks,
            show_time_hints=self.time_hints_cb.isChecked(),
            allow_stale=self.allow_stale,
            adjacent_states=self.adjacent_states,
        )
        QtWidgets.QMessageBox.information(self, "儲存成功", f"已儲存列印檔：\n{out}")
