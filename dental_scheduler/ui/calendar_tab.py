"""Tab 1: Compact Doctor Multi-Overlay Calendar (Top) + Assistant Leave Booking Calendar & Lock Switch (Bottom)."""

from __future__ import annotations

import calendar
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional
import uuid

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    MONTH,
    PERIOD_LABELS,
    Unavailability,
    YEAR,
    add_test_preset_aria,
    add_test_preset_mia,
    hhmm_to_min,
)
from dental_scheduler.solver import ScheduleResult
from .dialogs import ClinicEditorDialog, DayClinicsDialog
from .theme import (
    COLORS,
    FONTS,
    LEAVE_SCOPE_STYLES,
    ResponsiveScaleManager,
    ScrollableFrame,
    ToggleSwitch,
    format_short_date,
    get_doctor_style,
    get_scale_manager,
)


WEEKDAY_HEADERS = ["週一", "週二", "週三", "週四", "週五", "週六"]
GRID_LINE_COLOR = "#94A3B8"

LEAVE_BADGE_SHORT = {
    "ALL_DAY": "全天",
    "AM": "早",
    "PM": "午",
    "EVE": "晚",
    "CUSTOM": "自訂",
}


def _compact_periods_label(periods: set[str]) -> str:
    if periods == {"AM", "PM", "EVE"}:
        return "全天"
    mapping = {"AM": "早", "PM": "午", "EVE": "晚"}
    return "".join(mapping[p] for p in ("AM", "PM", "EVE") if p in periods)


def _jan_2027_weeks() -> list[list[int]]:
    cal = calendar.Calendar(firstweekday=0)  # Monday first
    return [w[:6] for w in cal.monthdayscalendar(YEAR, MONTH) if any(w[:6])]


class CalendarTab(tk.Frame):
    """Primary landing tab with compact Doctor Overlay Calendar and compact Assistant Leave Calendar."""

    def __init__(
        self,
        parent: tk.Misc,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_state_changed: Callable[[bool], None],
        on_solve_requested: Callable[[], None],
        on_leave_changed: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent, bg=COLORS["bg"])
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed
        self.on_solve_requested = on_solve_requested
        self.on_leave_changed = on_leave_changed

        self._weeks = _jan_2027_weeks()
        self.doctor_filter_vars: dict[str, tk.BooleanVar] = {}
        self._doctor_cells: dict[str, tk.Frame] = {}
        self._leave_cells: dict[str, tk.Frame] = {}
        self._assistant_chips: dict[str, tk.Label] = {}
        self._selected_assistant_name: str = ""
        self._selected_doc_date: str = "2027-01-01"

        self._build_ui()

        mgr = get_scale_manager(self)
        if mgr is not None:
            mgr.register_listener(self.apply_scale)
            self.apply_scale(mgr)

    def _build_ui(self) -> None:
        self.paned = ttk.PanedWindow(self, orient=tk.VERTICAL)
        self.paned.pack(fill="both", expand=True, padx=8, pady=6)

        # ---- TOP HALF: Compact Doctor Multi-Calendar Overlay + Day Inspector ----
        self.top_card = tk.Frame(
            self.paned,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        self.paned.add(self.top_card, weight=52)
        self._build_doctor_calendar_section(self.top_card)

        # ---- BOTTOM HALF: 3-Column Assistant Leave Controls + Mini Calendar + Leave List ----
        self.bottom_card = tk.Frame(
            self.paned,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        self.paned.add(self.bottom_card, weight=48)
        self._build_assistant_leave_section(self.bottom_card)
        self.after(80, self._set_initial_sash)

    def _set_initial_sash(self) -> None:
        try:
            total_h = self.paned.winfo_height()
            if total_h > 360:
                mgr = get_scale_manager(self)
                cap_h = mgr.px(395, minimum=330) if mgr is not None else 395
                self.paned.sashpos(0, min(int(total_h * 0.54), cap_h))
        except Exception:
            pass

    def apply_scale(self, mgr: ResponsiveScaleManager) -> None:
        """Keep both calendars sleek, compact, and proportional across resolutions."""
        self.lock_switch.set_scale(mgr.px_scale)

        # Compact Top Doctor Calendar dimensions (bounded, never stretched into giant boxes)
        doc_col_w = mgr.px(116, minimum=96)
        doc_row_h = mgr.px(62, minimum=52)
        for col in range(6):
            self.doc_cal_wrap.grid_columnconfigure(col, weight=0, minsize=doc_col_w, uniform="doc_col")
        for r_idx in range(1, len(self._weeks) + 1):
            self.doc_cal_wrap.grid_rowconfigure(r_idx, weight=0, minsize=doc_row_h, uniform="doc_row")
        for cell in self._doctor_cells.values():
            cell.configure(width=doc_col_w - 2, height=doc_row_h - 2)
        for blank in self._doc_blanks:
            blank.configure(width=doc_col_w - 2, height=doc_row_h - 2)

        # Compact Bottom Leave Mini-Calendar dimensions (Apple-style mini tiles)
        lv_col_w = mgr.px(66, minimum=52)
        lv_row_h = mgr.px(35, minimum=28)
        for col in range(6):
            self.leave_grid.grid_columnconfigure(col, weight=0, minsize=lv_col_w, uniform="lv_col")
        for r_idx in range(1, len(self._weeks) + 1):
            self.leave_grid.grid_rowconfigure(r_idx, weight=0, minsize=lv_row_h, uniform="lv_row")
        for cell in self._leave_cells.values():
            cell.configure(width=lv_col_w - 2, height=lv_row_h - 2)
        for blank in self._leave_blanks:
            blank.configure(width=lv_col_w - 2, height=lv_row_h - 2)

        # Bottom-Left control panel width (compact & balanced)
        target_left_w = mgr.px(365, minimum=305)
        self.left_panel_host.configure(width=target_left_w)

        self.leave_tree.column("date", width=mgr.px(94, minimum=78), anchor="center")
        self.leave_tree.column("scope", width=mgr.px(66, minimum=54), anchor="center")
        self.leave_tree.column("time", width=mgr.px(102, minimum=82), anchor="center")
        self.after_idle(self._set_initial_sash)

    # ------------------------------------------------------------------
    # Top Section: Compact Doctor Overlay Calendar + Right Day Inspector
    # ------------------------------------------------------------------
    def _build_doctor_calendar_section(self, parent: tk.Frame) -> None:
        header = tk.Frame(
            parent,
            bg=COLORS["surface_alt"],
            padx=10,
            pady=4,
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        header.pack(fill="x")

        tk.Label(
            header,
            text="🩺 醫師班表月曆：",
            bg=COLORS["surface_alt"],
            fg=COLORS["text"],
            font=FONTS["section"],
        ).pack(side="left", padx=(0, 4))

        self.doc_filter_bar = tk.Frame(header, bg=COLORS["surface_alt"])
        self.doc_filter_bar.pack(side="left", fill="x", expand=True)

        btn_bar = tk.Frame(header, bg=COLORS["surface_alt"])
        btn_bar.pack(side="right")

        ttk.Button(btn_bar, text="全選", width=5, command=lambda: self._set_all_doctors(True)).pack(side="left", padx=2)
        ttk.Button(btn_bar, text="取消全選", width=8, command=lambda: self._set_all_doctors(False)).pack(side="left", padx=2)
        ttk.Button(
            btn_bar,
            text="➕ 新增門診（加診）",
            style="Primary.TButton",
            command=self._open_add_clinic_dialog,
        ).pack(side="left", padx=(6, 0))

        # Horizontal split: Compact Bounded Calendar (Left) + Day Inspector & Summary (Right)
        top_body = tk.Frame(parent, bg=COLORS["surface"])
        top_body.pack(fill="both", expand=True, padx=6, pady=4)

        self.doc_cal_host = tk.Frame(top_body, bg=COLORS["surface"])
        self.doc_cal_host.pack(side="left", anchor="nw", padx=(2, 6), pady=1)

        self.doc_cal_wrap = tk.Frame(self.doc_cal_host, bg=GRID_LINE_COLOR)
        self.doc_cal_wrap.pack(anchor="nw")

        self._doc_blanks: list[tk.Frame] = []
        for col in range(6):
            self.doc_cal_wrap.grid_columnconfigure(col, weight=0, minsize=108, uniform="doc_col")
            is_wknd = col == 5
            hdr_lbl = tk.Label(
                self.doc_cal_wrap,
                text=WEEKDAY_HEADERS[col],
                bg="#E2E8F0" if not is_wknd else "#FEE2E2",
                fg=COLORS["text"] if not is_wknd else "#B91C1C",
                font=FONTS["small_bold"],
                pady=3,
            )
            hdr_lbl.grid(row=0, column=col, sticky="nsew", padx=(1 if col == 0 else 0, 1), pady=(1, 1))

        for r_idx, week in enumerate(self._weeks, start=1):
            self.doc_cal_wrap.grid_rowconfigure(r_idx, weight=0, minsize=44, uniform="doc_row")
            for c_idx, day in enumerate(week):
                pad_x = (1 if c_idx == 0 else 0, 1)
                pad_y = (0, 1)
                if day == 0:
                    blank = tk.Frame(
                        self.doc_cal_wrap,
                        bg="#F1F5F9",
                        highlightthickness=0,
                        width=106,
                        height=42,
                    )
                    blank.pack_propagate(False)
                    blank.grid(row=r_idx, column=c_idx, sticky="nsew", padx=pad_x, pady=pad_y)
                    self._doc_blanks.append(blank)
                else:
                    date_str = f"{YEAR:04d}-{MONTH:02d}-{day:02d}"
                    cell = tk.Frame(
                        self.doc_cal_wrap,
                        bg=COLORS["surface"],
                        highlightthickness=0,
                        cursor="hand2",
                        width=106,
                        height=42,
                    )
                    cell.pack_propagate(False)
                    cell.grid(row=r_idx, column=c_idx, sticky="nsew", padx=pad_x, pady=pad_y)
                    self._doctor_cells[date_str] = cell

        # Vertical hairline divider
        tk.Frame(top_body, bg=COLORS["border"], width=1).pack(side="left", fill="y", padx=4, pady=2)

        # Right side: Monthly doctor count summary + Selected Day Clinic Inspector
        self.doc_side_panel = tk.Frame(top_body, bg=COLORS["surface"])
        self.doc_side_panel.pack(side="left", fill="both", expand=True, padx=(4, 2))

        self.doc_summary_bar = tk.Frame(
            self.doc_side_panel,
            bg=COLORS["surface_alt"],
            padx=8,
            pady=4,
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        self.doc_summary_bar.pack(fill="x", pady=(0, 4))

        day_hdr = tk.Frame(self.doc_side_panel, bg=COLORS["surface"])
        day_hdr.pack(fill="x", pady=(0, 3))
        self.day_detail_title = tk.Label(
            day_hdr,
            text="📅 1/1（週五）門診明細",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        )
        self.day_detail_title.pack(side="left")

        ttk.Button(
            day_hdr,
            text="✏️ 編輯／加診",
            command=lambda: self._open_day_dialog(self._selected_doc_date),
        ).pack(side="right")

        self.day_detail_scroll = ScrollableFrame(
            self.doc_side_panel,
            bg=COLORS["surface_alt"],
            auto_hide_scrollbar=True,
        )
        self.day_detail_scroll.pack(fill="both", expand=True)

    def _rebuild_doctor_filter_bar(self) -> None:
        state = self.get_state()
        for w in self.doc_filter_bar.winfo_children():
            w.destroy()

        for code, rule in state.doctor_rules.items():
            if code not in self.doctor_filter_vars:
                self.doctor_filter_vars[code] = tk.BooleanVar(value=True)
            st = get_doctor_style(code)
            pill_wrap = tk.Frame(
                self.doc_filter_bar,
                bg=st["solid_bg"],
                padx=5,
                pady=0,
                highlightbackground=st["accent"],
                highlightthickness=1,
            )
            pill_wrap.pack(side="left", padx=2)
            cb = tk.Checkbutton(
                pill_wrap,
                text=f"{code} {rule.name}",
                variable=self.doctor_filter_vars[code],
                bg=st["solid_bg"],
                activebackground=st["solid_bg"],
                fg=st["solid_fg"],
                activeforeground=st["solid_fg"],
                selectcolor="#FFFFFF" if code == "P" else "#0F172A",
                font=FONTS["small_bold"],
                cursor="hand2",
                command=self._render_doctor_calendar,
            )
            cb.pack(side="left")

        tk.Label(
            self.doc_filter_bar,
            text="（點選看明細／雙擊編輯）",
            bg=COLORS["surface_alt"],
            fg=COLORS["text_subtle"],
            font=FONTS["small"],
        ).pack(side="left", padx=(6, 0))

    def set_doctor_filter(self, code: str, enabled: bool) -> None:
        if code in self.doctor_filter_vars:
            self.doctor_filter_vars[code].set(enabled)
            self._render_doctor_calendar()

    def _set_all_doctors(self, enabled: bool) -> None:
        for var in self.doctor_filter_vars.values():
            var.set(enabled)
        self._render_doctor_calendar()

    def _select_doc_date(self, date_str: str) -> None:
        self._selected_doc_date = date_str
        self._render_doctor_calendar()

    def _render_doctor_calendar(self) -> None:
        state = self.get_state()
        result = self.get_result()

        clinics_by_date: dict[str, dict[str, set[str]]] = {}
        doc_counts: dict[str, int] = {code: 0 for code in state.doctor_rules}
        total_active_clinics = 0
        for c in state.clinics:
            if c.cancelled:
                continue
            total_active_clinics += 1
            doc_counts[c.doctor_code] = doc_counts.get(c.doctor_code, 0) + 1
            clinics_by_date.setdefault(c.date, {}).setdefault(c.doctor_code, set()).add(c.period)

        gap_dates: dict[str, int] = {}
        if result is not None:
            for g in result.gaps:
                gap_dates[g.date] = gap_dates.get(g.date, 0) + 1

        visible_docs = [code for code, var in self.doctor_filter_vars.items() if var.get()]

        for date_str, cell in self._doctor_cells.items():
            for w in cell.winfo_children():
                w.destroy()

            day_num = int(date_str.split("-")[2])
            is_selected = date_str == self._selected_doc_date
            is_pending = date_str in state.pending_dates and not clinics_by_date.get(date_str)
            has_gap = gap_dates.get(date_str, 0) > 0

            if is_selected:
                bg_color = COLORS["today_bg"]
                border_color = COLORS["primary"]
                thick = 2
            elif is_pending:
                bg_color = COLORS["warning_soft"]
                border_color = COLORS["warning_border"]
                thick = 1
            elif has_gap:
                bg_color = COLORS["surface"]
                border_color = COLORS["danger"]
                thick = 2
            else:
                bg_color = COLORS["surface"]
                border_color = GRID_LINE_COLOR
                thick = 0

            cell.configure(bg=bg_color, highlightbackground=border_color, highlightthickness=thick)

            top_row = tk.Frame(cell, bg=bg_color, cursor="hand2")
            top_row.pack(fill="x", padx=2, pady=(1, 0))

            day_lbl = tk.Label(
                top_row,
                text=f"1/{day_num}",
                bg=bg_color,
                fg=COLORS["primary"] if is_selected else ("#92400E" if is_pending else COLORS["text"]),
                font=FONTS["day_num"] if is_selected else FONTS["tiny"],
                cursor="hand2",
            )
            day_lbl.pack(side="left")

            if has_gap:
                tk.Label(
                    top_row,
                    text=f"缺{gap_dates[date_str]}",
                    bg=COLORS["danger_soft"],
                    fg=COLORS["danger"],
                    font=FONTS["tiny"],
                    padx=2,
                    cursor="hand2",
                ).pack(side="right")

            bars_frame = tk.Frame(cell, bg=bg_color, cursor="hand2")
            bars_frame.pack(fill="both", expand=True, padx=2, pady=(0, 1))

            doc_map = clinics_by_date.get(date_str, {})
            shown_docs = [code for code in visible_docs if code in doc_map]
            ncols = 3 if len(shown_docs) >= 5 else 2
            for c_col in range(ncols):
                bars_frame.grid_columnconfigure(c_col, weight=1, uniform="doc_chip")
            for idx, code in enumerate(shown_docs):
                st = get_doctor_style(code)
                p_txt = _compact_periods_label(doc_map[code])
                chip = tk.Label(
                    bars_frame,
                    text=f"{code} {p_txt}",
                    bg=st["solid_bg"],
                    fg=st["solid_fg"],
                    font=FONTS["tiny"],
                    padx=2,
                    pady=0,
                    anchor="w",
                    cursor="hand2",
                )
                chip.grid(row=idx // ncols, column=idx % ncols, sticky="ew", padx=1, pady=0)

            self._bind_recursive_click(cell, lambda _e, d=date_str: self._select_doc_date(d))
            self._bind_recursive_double_click(cell, lambda _e, d=date_str: self._open_day_dialog(d))

        self._render_doc_side_panel(state, result, doc_counts, total_active_clinics)

    def _render_doc_side_panel(
        self,
        state: AppState,
        result: Optional[ScheduleResult],
        doc_counts: dict[str, int],
        total_active_clinics: int,
    ) -> None:
        # 1) Monthly summary pills
        for w in self.doc_summary_bar.winfo_children():
            w.destroy()
        tk.Label(
            self.doc_summary_bar,
            text=f"本月共 {total_active_clinics} 診：",
            bg=COLORS["surface_alt"],
            fg=COLORS["text"],
            font=FONTS["small_bold"],
        ).pack(side="left", padx=(0, 4))
        for code, rule in state.doctor_rules.items():
            st = get_doctor_style(code)
            tk.Label(
                self.doc_summary_bar,
                text=f"{code} {doc_counts.get(code, 0)}",
                bg=st["solid_bg"],
                fg=st["solid_fg"],
                font=FONTS["tiny"],
                padx=5,
                pady=1,
            ).pack(side="left", padx=2)

        # 2) Selected day clinic inspector
        date_str = self._selected_doc_date
        self.day_detail_title.configure(text=f"📅 {format_short_date(date_str)} 門診明細")

        inner = self.day_detail_scroll.inner
        for w in inner.winfo_children():
            w.destroy()

        day_clinics = sorted(
            [c for c in state.clinics if c.date == date_str and not c.cancelled],
            key=lambda c: ({"AM": 0, "PM": 1, "EVE": 2}.get(c.period, 9), c.start_time, c.doctor_code),
        )
        if not day_clinics:
            tk.Label(
                inner,
                text="當日目前無門診，可點右上角「✏️ 編輯／加診」新增。",
                bg=COLORS["surface_alt"],
                fg=COLORS["text_muted"],
                font=FONTS["small"],
                pady=12,
            ).pack(anchor="center")
            return

        gap_map = {g.task_id: g for g in (result.gaps if result else [])}
        mgr = get_scale_manager(self)
        period_gap_h = mgr.px(16, minimum=12) if mgr is not None else 16
        prev_period: Optional[str] = None
        for c in day_clinics:
            if prev_period is not None and c.period != prev_period:
                tk.Frame(inner, bg=COLORS["surface_alt"], height=period_gap_h).pack(fill="x")
            prev_period = c.period
            st = get_doctor_style(c.doctor_code)
            has_gap = c.id in gap_map
            card_bg = COLORS["danger_soft"] if has_gap else st["bg"]
            border_col = COLORS["danger"] if has_gap else st["accent"]

            row = tk.Frame(
                inner,
                bg=card_bg,
                highlightbackground=border_col,
                highlightthickness=1,
                padx=7,
                pady=4,
                cursor="hand2",
            )
            row.pack(fill="x", padx=4, pady=2)

            doc_rule = state.doctor_rules.get(c.doctor_code)
            doc_name = doc_rule.name if doc_rule else c.doctor_code
            tk.Label(
                row,
                text=f"{c.doctor_code} {doc_name}",
                bg=st["solid_bg"],
                fg=st["solid_fg"],
                font=FONTS["tiny"],
                padx=5,
                pady=1,
                cursor="hand2",
            ).pack(side="left", padx=(0, 6))

            p_lbl = PERIOD_LABELS.get(c.period, c.period)
            tk.Label(
                row,
                text=f"{p_lbl} {c.start_time}–{c.end_time}",
                bg=card_bg,
                fg=st["fg"],
                font=FONTS["small_bold"],
                cursor="hand2",
            ).pack(side="left", padx=(0, 6))

            assigned = result.clinic_assignments.get(c.id, []) if result else []
            lock_set = set(c.locked_assistants)
            if assigned:
                asst_txt = "、".join(f"🔒{n}" if n in lock_set else n for n in assigned)
            elif c.locked_assistants:
                asst_txt = "🔒" + "、".join(c.locked_assistants)
            else:
                asst_txt = f"需求 {c.min_staff + c.extra_support} 人（尚未排班）"

            tk.Label(
                row,
                text=asst_txt,
                bg=card_bg,
                fg=COLORS["text"],
                font=FONTS["small"],
                cursor="hand2",
            ).pack(side="left", fill="x", expand=True)

            if has_gap:
                tk.Label(
                    row,
                    text=f"⚠ {gap_map[c.id].summary}",
                    bg=COLORS["danger"],
                    fg="#FFFFFF",
                    font=FONTS["tiny"],
                    padx=4,
                    cursor="hand2",
                ).pack(side="right")

            self._bind_recursive_click(row, lambda _e, cl=c: self._open_single_clinic_editor(cl))

    def _bind_recursive_click(self, widget: tk.Widget, callback: Callable[[tk.Event], None]) -> None:
        widget.bind("<Button-1>", callback)
        for child in widget.winfo_children():
            self._bind_recursive_click(child, callback)

    def _bind_recursive_double_click(self, widget: tk.Widget, callback: Callable[[tk.Event], None]) -> None:
        widget.bind("<Double-Button-1>", callback)
        for child in widget.winfo_children():
            self._bind_recursive_double_click(child, callback)

    def _open_day_dialog(self, date_str: str) -> None:
        DayClinicsDialog(
            self,
            date_str=date_str,
            state=self.get_state(),
            result=self.get_result(),
            on_changed=self.on_state_changed,
        )

    def _open_single_clinic_editor(self, clinic: ClinicSession) -> None:
        state = self.get_state()
        if state.finalized:
            messagebox.showinfo("已定案鎖死", "本月班表已定案鎖死，無法修改門診。", parent=self)
            return
        ClinicEditorDialog(
            self,
            state=state,
            result=self.get_result(),
            on_saved=self.on_state_changed,
            clinic=clinic,
        )

    def _open_add_clinic_dialog(self) -> None:
        state = self.get_state()
        if state.finalized:
            messagebox.showinfo("已定案鎖死", "本月班表已定案鎖死，無法新增門診。", parent=self)
            return
        ClinicEditorDialog(
            self,
            state=state,
            result=self.get_result(),
            on_saved=self.on_state_changed,
            clinic=None,
            default_date="2027-01-04",
        )

    # ------------------------------------------------------------------
    # Bottom Section: 3-Column Balanced Leave Controls + Mini Calendar + Leave List
    # ------------------------------------------------------------------
    def _build_assistant_leave_section(self, parent: tk.Frame) -> None:
        outer = tk.Frame(parent, bg=COLORS["surface"])
        outer.pack(fill="both", expand=True)

        # 1) Bottom-Left Panel: Assistant Selector, Lock Switch, Chips, Optimize CTA, Scope & Presets
        self.left_panel_host = tk.Frame(outer, bg=COLORS["surface"], width=365)
        self.left_panel_host.pack(side="left", fill="y", expand=False)
        self.left_panel_host.pack_propagate(False)

        self.left_scroll = ScrollableFrame(self.left_panel_host, bg=COLORS["surface"], auto_hide_scrollbar=True)
        self.left_scroll.pack(fill="both", expand=True)
        left_panel = tk.Frame(self.left_scroll.inner, bg=COLORS["surface"], padx=8, pady=5)
        left_panel.pack(fill="both", expand=True)

        tk.Frame(outer, bg=COLORS["border"], width=1).pack(side="left", fill="y", pady=4)

        # 2) Bottom-Center Panel: Compact Apple-style Mini Leave Calendar (bounded, never stretched)
        self.leave_cal_host = tk.Frame(outer, bg=COLORS["surface"], padx=8, pady=5)
        self.leave_cal_host.pack(side="left", fill="y", expand=False)

        tk.Frame(outer, bg=COLORS["border"], width=1).pack(side="left", fill="y", pady=4)

        # 3) Bottom-Right Panel: Full-height Leave List for Selected Assistant
        self.leave_list_host = tk.Frame(outer, bg=COLORS["surface"], padx=8, pady=5)
        self.leave_list_host.pack(side="left", fill="both", expand=True)

        # ---- Build Left Panel ----
        sel_row = tk.Frame(left_panel, bg=COLORS["surface"])
        sel_row.pack(fill="x", pady=(0, 4))

        tk.Label(
            sel_row,
            text="🗓️ 助理：",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        ).pack(side="left")
        self.assistant_var = tk.StringVar()
        self.assistant_cb = ttk.Combobox(sel_row, textvariable=self.assistant_var, state="readonly", width=11)
        self.assistant_cb.pack(side="left", padx=(2, 6))
        self.assistant_cb.bind("<<ComboboxSelected>>", self._on_assistant_combobox_selected)

        self.lock_switch = ToggleSwitch(
            sel_row,
            initial=False,
            command=self._on_lock_switch_toggled,
            on_text="已鎖定 🔒",
            off_text="未鎖定 🔓",
            width=106,
            height=24,
            bg=COLORS["surface"],
        )
        self.lock_switch.pack(side="left")

        prog_box = tk.Frame(
            left_panel,
            bg=COLORS["surface_alt"],
            padx=7,
            pady=4,
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        prog_box.pack(fill="x", pady=(0, 4))

        prog_top = tk.Frame(prog_box, bg=COLORS["surface_alt"])
        prog_top.pack(fill="x")
        self.lock_progress_lbl = tk.Label(
            prog_top,
            text="休假已鎖定：0 / 11 位",
            bg=COLORS["surface_alt"],
            fg=COLORS["text"],
            font=FONTS["small_bold"],
        )
        self.lock_progress_lbl.pack(side="left")

        tk.Button(
            prog_top,
            text="全部鎖定",
            bg="#E2E8F0",
            fg=COLORS["text"],
            relief="flat",
            font=FONTS["tiny"],
            padx=6,
            pady=1,
            cursor="hand2",
            command=self._lock_all_assistants,
        ).pack(side="right", padx=(3, 0))

        tk.Button(
            prog_top,
            text="全部解鎖",
            bg="#F1F5F9",
            fg=COLORS["text_muted"],
            relief="flat",
            font=FONTS["tiny"],
            padx=5,
            pady=1,
            cursor="hand2",
            command=self._unlock_all_assistants,
        ).pack(side="right")

        self.chips_frame = tk.Frame(prog_box, bg=COLORS["surface_alt"])
        self.chips_frame.pack(fill="x", pady=(3, 2))

        tk.Label(
            prog_box,
            text="未鎖=灰｜鎖定無休=綠｜鎖定有假=紅",
            bg=COLORS["surface_alt"],
            fg=COLORS["text_subtle"],
            font=FONTS["tiny"],
        ).pack(anchor="w", pady=(0, 3))

        self.optimize_btn = tk.Button(
            prog_box,
            text="🚀 一鍵啟動排班優化",
            bg=COLORS["primary"],
            fg="#FFFFFF",
            activebackground=COLORS["primary_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            font=FONTS["body_bold"],
            pady=4,
            cursor="hand2",
            command=self.on_solve_requested,
        )
        self.optimize_btn.pack(fill="x")

        # Scope radios
        scope_box = tk.Frame(left_panel, bg=COLORS["surface"], pady=2)
        scope_box.pack(fill="x")

        self.leave_scope_var = tk.StringVar(value="ALL_DAY")
        radio_row = tk.Frame(scope_box, bg=COLORS["surface"])
        radio_row.pack(fill="x")
        tk.Label(
            radio_row,
            text="時段：",
            bg=COLORS["surface"],
            fg=COLORS["text_muted"],
            font=FONTS["small_bold"],
        ).pack(side="left", padx=(0, 2))
        for val, lbl in [("ALL_DAY", "全天"), ("AM", "早"), ("PM", "午"), ("EVE", "晚"), ("CUSTOM", "自訂")]:
            tk.Radiobutton(
                radio_row,
                text=lbl,
                variable=self.leave_scope_var,
                value=val,
                bg=COLORS["surface"],
                activebackground=COLORS["surface"],
                font=FONTS["small_bold"],
                command=self._on_scope_changed,
            ).pack(side="left", padx=(0, 2))

        self.custom_time_row = tk.Frame(scope_box, bg=COLORS["surface"])
        tk.Label(self.custom_time_row, text="自訂時間：", bg=COLORS["surface"], font=FONTS["small"]).pack(side="left")
        self.custom_start_var = tk.StringVar(value="14:00")
        self.custom_end_var = tk.StringVar(value="18:00")
        ttk.Entry(self.custom_time_row, textvariable=self.custom_start_var, width=6).pack(side="left", padx=2)
        tk.Label(self.custom_time_row, text="–", bg=COLORS["surface"]).pack(side="left")
        ttk.Entry(self.custom_time_row, textvariable=self.custom_end_var, width=6).pack(side="left", padx=2)

        # ---- Build Center Panel: Compact Mini Leave Calendar ----
        rhdr = tk.Frame(self.leave_cal_host, bg=COLORS["surface"])
        rhdr.pack(fill="x", pady=(0, 3))
        self.leave_cal_title = tk.Label(
            rhdr,
            text="📅 預約休假月曆（點選切換）",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        )
        self.leave_cal_title.pack(side="left")

        self.locked_banner = tk.Label(
            self.leave_cal_host,
            text="🔒 已鎖定，切回解鎖才可修改此助理的休假日期",
            bg=COLORS["locked_bg"],
            fg="#C2410C",
            font=FONTS["tiny"],
            pady=2,
            highlightbackground=COLORS["locked_border"],
            highlightthickness=1,
        )

        # Interactive 6-column (Mon-Sat) compact mini-calendar grid with 1px solid grid lines
        self.leave_grid = tk.Frame(self.leave_cal_host, bg=GRID_LINE_COLOR)
        self.leave_grid.pack(anchor="nw", pady=(2, 0))

        self._leave_blanks: list[tk.Frame] = []
        for col in range(6):
            self.leave_grid.grid_columnconfigure(col, weight=0, minsize=64, uniform="lv_col")
            is_wknd = col == 5
            tk.Label(
                self.leave_grid,
                text=WEEKDAY_HEADERS[col],
                bg="#E2E8F0" if not is_wknd else "#FEE2E2",
                fg=COLORS["text"] if not is_wknd else "#B91C1C",
                font=FONTS["small_bold"],
                pady=2,
            ).grid(row=0, column=col, sticky="nsew", padx=(1 if col == 0 else 0, 1), pady=(1, 1))

        for r_idx, week in enumerate(self._weeks, start=1):
            self.leave_grid.grid_rowconfigure(r_idx, weight=0, minsize=34, uniform="lv_row")
            for c_idx, day in enumerate(week):
                pad_x = (1 if c_idx == 0 else 0, 1)
                pad_y = (0, 1)
                if day == 0:
                    blank = tk.Frame(
                        self.leave_grid,
                        bg="#F1F5F9",
                        highlightthickness=0,
                        width=62,
                        height=32,
                    )
                    blank.pack_propagate(False)
                    blank.grid(row=r_idx, column=c_idx, sticky="nsew", padx=pad_x, pady=pad_y)
                    self._leave_blanks.append(blank)
                else:
                    date_str = f"{YEAR:04d}-{MONTH:02d}-{day:02d}"
                    cell = tk.Frame(
                        self.leave_grid,
                        bg=COLORS["surface"],
                        highlightthickness=0,
                        cursor="hand2",
                        width=62,
                        height=32,
                    )
                    cell.pack_propagate(False)
                    cell.grid(row=r_idx, column=c_idx, sticky="nsew", padx=pad_x, pady=pad_y)
                    self._leave_cells[date_str] = cell

        # ---- Build Right Panel: Leave List ----
        list_hdr = tk.Frame(self.leave_list_host, bg=COLORS["surface"])
        list_hdr.pack(fill="x", pady=(0, 4))
        self.leave_list_lbl = tk.Label(
            list_hdr,
            text="已登記休假清單：",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        )
        self.leave_list_lbl.pack(side="left")

        tk.Button(
            list_hdr,
            text="清除",
            bg=COLORS["danger_soft"],
            fg=COLORS["danger"],
            relief="flat",
            font=FONTS["tiny"],
            padx=5,
            pady=1,
            cursor="hand2",
            command=self._clear_current_assistant_leaves,
        ).pack(side="right", padx=(3, 0))
        tk.Button(
            list_hdr,
            text="🗑 刪除",
            bg="#F1F5F9",
            fg=COLORS["text"],
            relief="flat",
            font=FONTS["tiny"],
            padx=5,
            pady=1,
            cursor="hand2",
            command=self._delete_selected_leave,
        ).pack(side="right", padx=(3, 0))
        tk.Button(
            list_hdr,
            text="✏️ 編輯",
            bg="#F1F5F9",
            fg=COLORS["text"],
            relief="flat",
            font=FONTS["tiny"],
            padx=5,
            pady=1,
            cursor="hand2",
            command=self._edit_selected_leave,
        ).pack(side="right")

        list_wrap = tk.Frame(self.leave_list_host, bg=COLORS["surface"])
        list_wrap.pack(fill="both", expand=True)

        cols = ("date", "scope", "time")
        self.leave_tree = ttk.Treeview(list_wrap, columns=cols, show="headings", height=6)
        self.leave_tree.heading("date", text="日期")
        self.leave_tree.heading("scope", text="時段")
        self.leave_tree.heading("time", text="起訖時間")
        self.leave_tree.column("date", width=96, anchor="center")
        self.leave_tree.column("scope", width=66, anchor="center")
        self.leave_tree.column("time", width=106, anchor="center")
        tree_scroll = ttk.Scrollbar(list_wrap, orient="vertical", command=self.leave_tree.yview)
        self.leave_tree.configure(yscrollcommand=tree_scroll.set)
        self.leave_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------
    # Refresh & State Helpers
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        state = self.get_state()
        self._rebuild_doctor_filter_bar()
        self._render_doctor_calendar()

        active_assistants = [name for name, a in state.assistants.items() if a.active]
        if not self._selected_assistant_name or self._selected_assistant_name not in active_assistants:
            self._selected_assistant_name = active_assistants[0] if active_assistants else ""

        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_tree()

    def select_assistant(self, name: str) -> None:
        state = self.get_state()
        if name in state.assistants:
            self._selected_assistant_name = name
            self._refresh_assistant_controls()
            self._render_leave_calendar()
            self._refresh_leave_tree()

    def _refresh_assistant_controls(self) -> None:
        state = self.get_state()
        active_list = [a for a in state.assistants.values() if a.active]
        options = [f"{'🔒' if a.leave_locked else '🔓'} {a.name}" for a in active_list]
        self.assistant_cb.configure(values=options)

        cur = state.assistants.get(self._selected_assistant_name)
        if cur is not None:
            self.assistant_var.set(f"{'🔒' if cur.leave_locked else '🔓'} {cur.name}")
            self.lock_switch.set(cur.leave_locked, trigger=False)
            self.leave_cal_title.configure(text=f"📅 {cur.name} — 預約休假月曆（點選切換）")
            if cur.leave_locked:
                self.locked_banner.pack(fill="x", pady=(0, 3), before=self.leave_grid)
            else:
                self.locked_banner.pack_forget()

        locked_count = sum(1 for a in active_list if a.leave_locked)
        total_active = len(active_list)
        self.lock_progress_lbl.configure(text=f"休假已鎖定：{locked_count} / {total_active} 位")

        if total_active > 0 and locked_count == total_active:
            self.optimize_btn.configure(
                text="🚀 全員已鎖定！一鍵啟動排班優化",
                bg=COLORS["success"],
                activebackground=COLORS["success_hover"],
            )
        else:
            self.optimize_btn.configure(
                text="🚀 一鍵啟動排班優化（可隨時試排）",
                bg=COLORS["primary"],
                activebackground=COLORS["primary_hover"],
            )

        for w in self.chips_frame.winfo_children():
            w.destroy()
        self._assistant_chips.clear()
        assistants_with_leave = {u.assistant_name for u in state.unavailabilities}
        for col in range(6):
            self.chips_frame.grid_columnconfigure(col, weight=1)
        for idx, a in enumerate(active_list):
            is_sel = a.name == self._selected_assistant_name
            if not a.leave_locked:
                bg = "#E5E7EB"
                fg = "#64748B"
                default_border = "#CBD5E1"
            elif a.name in assistants_with_leave:
                bg = "#FEE2E2"
                fg = "#DC2626"
                default_border = "#EF4444"
            else:
                bg = "#D1FAE5"
                fg = "#047857"
                default_border = "#10B981"
            border = COLORS["primary"] if is_sel else default_border
            chip = tk.Label(
                self.chips_frame,
                text=f"{'🔒' if a.leave_locked else '🔓'}{a.name}",
                bg=bg,
                fg=fg,
                font=FONTS["tiny"],
                padx=2,
                pady=1,
                cursor="hand2",
                highlightbackground=border,
                highlightthickness=2 if is_sel else 1,
            )
            chip.grid(row=idx // 6, column=idx % 6, padx=1, pady=1, sticky="ew")
            chip.bind("<Button-1>", lambda _e, n=a.name: self.select_assistant(n))
            self._assistant_chips[a.name] = chip

    def _on_assistant_combobox_selected(self, _event: Optional[tk.Event] = None) -> None:
        raw = self.assistant_var.get().strip()
        parts = raw.split(maxsplit=1)
        name = parts[1] if len(parts) == 2 else raw
        self.select_assistant(name)

    def _notify_leave_changed(self) -> None:
        if self.on_leave_changed is not None:
            self.on_leave_changed()
        else:
            self.on_state_changed(False)

    def _on_lock_switch_toggled(self, is_locked: bool) -> None:
        state = self.get_state()
        asst = state.assistants.get(self._selected_assistant_name)
        if asst is None:
            return
        asst.leave_locked = bool(is_locked)
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._notify_leave_changed()

    def _lock_all_assistants(self) -> None:
        state = self.get_state()
        for a in state.assistants.values():
            if a.active:
                a.leave_locked = True
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._notify_leave_changed()

    def _unlock_all_assistants(self) -> None:
        state = self.get_state()
        for a in state.assistants.values():
            if a.active:
                a.leave_locked = False
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._notify_leave_changed()

    def _on_scope_changed(self) -> None:
        if self.leave_scope_var.get() == "CUSTOM":
            self.custom_time_row.pack(fill="x", pady=(2, 0))
        else:
            self.custom_time_row.pack_forget()

    def _scope_times(self, scope: str) -> tuple[str, str]:
        if scope == "ALL_DAY":
            return ("00:00", "23:59")
        if scope in DEFAULT_PERIOD_TIMES:
            return DEFAULT_PERIOD_TIMES[scope]
        s = self.custom_start_var.get().strip()
        e = self.custom_end_var.get().strip()
        s_min = hhmm_to_min(s)
        e_min = hhmm_to_min(e)
        if e_min <= s_min:
            raise ValueError("結束時間必須晚於開始時間")
        return (s, e)

    def toggle_leave_date(self, date_str: str) -> bool:
        """Toggle leave on a date for the currently selected assistant. Returns False if locked."""
        state = self.get_state()
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst is None:
            return False
        if asst.leave_locked:
            return False

        scope = self.leave_scope_var.get()
        existing_on_date = [u for u in state.unavailabilities if u.assistant_name == name and u.date == date_str]

        if existing_on_date:
            same_scope = [u for u in existing_on_date if u.scope == scope]
            if same_scope or scope == "ALL_DAY":
                state.unavailabilities = [
                    u for u in state.unavailabilities if not (u.assistant_name == name and u.date == date_str)
                ]
            else:
                try:
                    start_t, end_t = self._scope_times(scope)
                except Exception as exc:
                    messagebox.showerror("自訂時間錯誤", f"請輸入正確時間（HH:MM）：{exc}", parent=self)
                    return False
                state.unavailabilities = [
                    u for u in state.unavailabilities if not (u.assistant_name == name and u.date == date_str and u.scope == "ALL_DAY")
                ]
                state.unavailabilities.append(
                    Unavailability(
                        id=f"u_{uuid.uuid4().hex[:8]}",
                        assistant_name=name,
                        date=date_str,
                        scope=scope,
                        start_time=start_t,
                        end_time=end_t,
                        is_test_preset=False,
                        note="月曆點選預約",
                    )
                )
        else:
            try:
                start_t, end_t = self._scope_times(scope)
            except Exception as exc:
                messagebox.showerror("自訂時間錯誤", f"請輸入正確時間（HH:MM）：{exc}", parent=self)
                return False
            state.unavailabilities.append(
                Unavailability(
                    id=f"u_{uuid.uuid4().hex[:8]}",
                    assistant_name=name,
                    date=date_str,
                    scope=scope,
                    start_time=start_t,
                    end_time=end_t,
                    is_test_preset=False,
                    note="月曆點選預約",
                )
            )

        day_leaves = [u for u in state.unavailabilities if u.assistant_name == name and u.date == date_str]
        self._refresh_assistant_controls()
        self._render_single_leave_cell(date_str, day_leaves, bool(asst.leave_locked))
        self._refresh_leave_tree()
        self._notify_leave_changed()
        return True

    def _render_single_leave_cell(self, date_str: str, day_leaves: list[Unavailability], is_locked: bool) -> None:
        cell = self._leave_cells.get(date_str)
        if cell is None:
            return
        for w in cell.winfo_children():
            w.destroy()

        day_num = int(date_str.split("-")[2])

        if day_leaves:
            first_scope = day_leaves[0].scope
            st = LEAVE_SCOPE_STYLES.get(first_scope, LEAVE_SCOPE_STYLES["ALL_DAY"])
            bg = st["bg"] if not is_locked else "#FEE2E2"
            fg = st["fg"] if not is_locked else "#991B1B"
            border = st["border"] if not is_locked else "#FCA5A5"
            labels = [LEAVE_BADGE_SHORT.get(u.scope, u.scope) for u in day_leaves]
            badge_txt = f"✓{'+'.join(labels)}"
            thick = 1
        else:
            bg = "#F8FAFC" if is_locked else COLORS["surface"]
            fg = COLORS["text_subtle"] if is_locked else COLORS["text"]
            border = GRID_LINE_COLOR
            badge_txt = ""
            thick = 0

        cell.configure(
            bg=bg,
            highlightbackground=border,
            highlightthickness=thick,
            cursor="arrow" if is_locked else "hand2",
        )

        inner = tk.Frame(cell, bg=bg, cursor="arrow" if is_locked else "hand2")
        inner.pack(expand=True)

        tk.Label(
            inner,
            text=f"1/{day_num}",
            bg=bg,
            fg=fg,
            font=FONTS["small_bold"] if day_leaves else FONTS["small"],
            cursor="arrow" if is_locked else "hand2",
        ).pack()

        if badge_txt:
            tk.Label(
                inner,
                text=badge_txt,
                bg=bg,
                fg=fg,
                font=FONTS["tiny"],
                cursor="arrow" if is_locked else "hand2",
            ).pack()

        if not is_locked:
            self._bind_recursive_click(cell, lambda _e, d=date_str: self.toggle_leave_date(d))

    def _render_leave_calendar(self) -> None:
        state = self.get_state()
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        is_locked = bool(asst.leave_locked) if asst else False

        leaves_by_date: dict[str, list[Unavailability]] = {}
        for u in state.unavailabilities:
            if u.assistant_name == name:
                leaves_by_date.setdefault(u.date, []).append(u)

        for date_str in self._leave_cells:
            self._render_single_leave_cell(date_str, leaves_by_date.get(date_str, []), is_locked)

    def _refresh_leave_tree(self) -> None:
        state = self.get_state()
        name = self._selected_assistant_name
        for item in self.leave_tree.get_children():
            self.leave_tree.delete(item)

        items = sorted(
            [u for u in state.unavailabilities if u.assistant_name == name],
            key=lambda u: (u.date, u.start_time),
        )
        self.leave_list_lbl.configure(text=f"{name} 已登記休假（共 {len(items)} 筆）")
        for u in items:
            scope_zh = LEAVE_SCOPE_STYLES.get(u.scope, {"short": u.scope})["short"]
            time_txt = "全天" if u.scope == "ALL_DAY" else f"{u.start_time}–{u.end_time}"
            if u.is_test_preset:
                scope_zh += " 🧪"
            self.leave_tree.insert("", "end", iid=u.id, values=(format_short_date(u.date), scope_zh, time_txt))

    def _apply_preset_aria(self) -> None:
        state = self.get_state()
        if "Aria" in state.assistants and state.assistants["Aria"].leave_locked:
            state.assistants["Aria"].leave_locked = False
        add_test_preset_aria(state)
        self._selected_assistant_name = "Aria"
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_tree()
        self._notify_leave_changed()

    def _apply_preset_mia(self) -> None:
        state = self.get_state()
        if "Mia" in state.assistants and state.assistants["Mia"].leave_locked:
            state.assistants["Mia"].leave_locked = False
        add_test_preset_mia(state)
        self._selected_assistant_name = "Mia"
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_tree()
        self._notify_leave_changed()

    def _clear_current_assistant_leaves(self) -> None:
        state = self.get_state()
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst and asst.leave_locked:
            messagebox.showinfo("已鎖定", f"{name} 的休假已鎖定，請先切換開關解鎖後再修改。", parent=self)
            return
        state.unavailabilities = [u for u in state.unavailabilities if u.assistant_name != name]
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_tree()
        self._notify_leave_changed()

    def _delete_selected_leave(self) -> None:
        state = self.get_state()
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst and asst.leave_locked:
            messagebox.showinfo("已鎖定", f"{name} 的休假已鎖定，請先解鎖後再刪除。", parent=self)
            return
        sel = self.leave_tree.selection()
        if not sel:
            return
        del_ids = set(sel)
        state.unavailabilities = [u for u in state.unavailabilities if u.id not in del_ids]
        self._refresh_assistant_controls()
        self._render_leave_calendar()
        self._refresh_leave_tree()
        self._notify_leave_changed()

    def _edit_selected_leave(self) -> None:
        state = self.get_state()
        if state.finalized:
            messagebox.showinfo("已定案鎖死", "本月班表已定案鎖死，無法編輯休假。", parent=self)
            return
        name = self._selected_assistant_name
        asst = state.assistants.get(name)
        if asst and asst.leave_locked:
            messagebox.showinfo("已鎖定", f"{name} 的休假已鎖定，請先解鎖後再編輯。", parent=self)
            return
        sel = self.leave_tree.selection()
        if not sel:
            return
        target = next((u for u in state.unavailabilities if u.id == sel[0]), None)
        if target is None:
            return

        dlg = tk.Toplevel(self)
        dlg.title(f"編輯休假 — {name} {format_short_date(target.date)}")
        dlg.configure(bg=COLORS["surface"])
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()
        dlg.geometry("360x210")

        frm = tk.Frame(dlg, bg=COLORS["surface"], padx=16, pady=14)
        frm.pack(fill="both", expand=True)

        tk.Label(frm, text=f"{name}｜{format_short_date(target.date)}", bg=COLORS["surface"], font=FONTS["section"]).pack(anchor="w", pady=(0, 8))

        sc_var = tk.StringVar(value=target.scope)
        s_var = tk.StringVar(value=target.start_time)
        e_var = tk.StringVar(value=target.end_time)

        row1 = tk.Frame(frm, bg=COLORS["surface"])
        row1.pack(fill="x", pady=4)
        tk.Label(row1, text="時段：", bg=COLORS["surface"]).pack(side="left")
        sc_cb = ttk.Combobox(row1, textvariable=sc_var, values=["ALL_DAY", "AM", "PM", "EVE", "CUSTOM"], state="readonly", width=12)
        sc_cb.pack(side="left", padx=6)

        row2 = tk.Frame(frm, bg=COLORS["surface"])
        row2.pack(fill="x", pady=4)
        tk.Label(row2, text="時間：", bg=COLORS["surface"]).pack(side="left")
        ttk.Entry(row2, textvariable=s_var, width=8).pack(side="left", padx=4)
        tk.Label(row2, text="–", bg=COLORS["surface"]).pack(side="left")
        ttk.Entry(row2, textvariable=e_var, width=8).pack(side="left", padx=4)

        def on_sc(_e=None):
            sc = sc_var.get()
            if sc == "ALL_DAY":
                s_var.set("00:00")
                e_var.set("23:59")
            elif sc in DEFAULT_PERIOD_TIMES:
                s_var.set(DEFAULT_PERIOD_TIMES[sc][0])
                e_var.set(DEFAULT_PERIOD_TIMES[sc][1])

        sc_cb.bind("<<ComboboxSelected>>", on_sc)

        def save():
            try:
                if hhmm_to_min(e_var.get().strip()) <= hhmm_to_min(s_var.get().strip()):
                    raise ValueError("結束時間需晚於開始時間")
            except Exception as exc:
                messagebox.showerror("時間錯誤", str(exc), parent=dlg)
                return
            target.scope = sc_var.get()
            target.start_time = s_var.get().strip()
            target.end_time = e_var.get().strip()
            dlg.destroy()
            self._refresh_assistant_controls()
            self._render_leave_calendar()
            self._refresh_leave_tree()
            self._notify_leave_changed()

        btns = tk.Frame(frm, bg=COLORS["surface"], pady=10)
        btns.pack(fill="x")
        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="儲存", style="Primary.TButton", command=save).pack(side="right")
