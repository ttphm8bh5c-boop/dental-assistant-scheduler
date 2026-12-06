"""Main Desktop Application Window for Dental Assistant Smart Scheduler."""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from dental_scheduler.exporter import export_schedule_to_excel
from dental_scheduler.models import (
    AppState,
    clear_test_leaves,
    create_demo_state,
    describe_modifications,
    load_state,
    save_state,
)
from dental_scheduler.solver import ScheduleResult, solve_schedule
from .calendar_tab import CalendarTab
from .dialogs import ResetConfirmDialog
from .gaps_tab import GapsTab
from .schedule_tab import ScheduleTab
from .settings_tab import SettingsTab
from .theme import (
    COLORS,
    FONTS,
    ResponsiveScaleManager,
    ZOOM_CHOICES,
    apply_theme,
    enable_hidpi_awareness,
    make_pill,
)


DEFAULT_STATE_PATH = Path(__file__).resolve().parents[2] / "data" / "state.json"


class DentalSchedulerApp:
    """Main Tkinter desktop application controller with responsive HiDPI scaling."""

    def __init__(
        self,
        root: Optional[tk.Tk] = None,
        state_path: Optional[str | Path] = None,
        auto_solve_on_empty: bool = False,
    ):
        enable_hidpi_awareness()
        self.owns_root = root is None
        self.root = root if root is not None else tk.Tk()
        self.state_path = Path(state_path) if state_path is not None else DEFAULT_STATE_PATH

        self.root.title("牙科助理智慧排班系統 — 2027 年 1 月")
        icon_path = Path(__file__).resolve().parents[2] / "assets" / "app_icon.ico"
        if icon_path.exists():
            try:
                self.root.iconbitmap(str(icon_path))
            except Exception:
                pass
        self.root.configure(bg=COLORS["bg"])
        self.style, self.scale_manager = apply_theme(self.root)

        # Proportional initial geometry clamped to <= 92% screen bounds
        w, h, x, y, min_w, min_h = self.scale_manager.compute_initial_geometry()
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(min_w, min_h)

        self._resize_after_id: Optional[str] = None
        self._last_viewport: tuple[int, int] = (w, h)
        self._other_tabs_dirty: bool = False
        self._corrupt_file_guard: Optional[Path] = None
        self._last_load_error: Optional[str] = None

        self.state: AppState = self._load_or_init_state()
        self.result: Optional[ScheduleResult] = self._deserialize_result(self.state.last_result)
        self.prev_result: Optional[ScheduleResult] = self._deserialize_result(self.state.prev_result)

        self._build_ui()
        self._bind_responsive_events()
        self.refresh_all()

        if auto_solve_on_empty and self.result is None and self._corrupt_file_guard is None:
            self.run_solve(show_popup=False)

    @staticmethod
    def _deserialize_result(data: Optional[dict]) -> Optional[ScheduleResult]:
        if not data:
            return None
        try:
            return ScheduleResult.from_dict(data)
        except Exception:
            return None

    def _load_or_init_state(self) -> AppState:
        if self.state_path.exists():
            try:
                return load_state(str(self.state_path))
            except Exception as exc:
                self._corrupt_file_guard = self.state_path
                self._last_load_error = f"讀取「{self.state_path}」失敗：{exc}"
                return create_demo_state()
        st = create_demo_state()
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            save_state(st, str(self.state_path))
        except Exception:
            pass
        return st

    def save_current_state(self) -> bool:
        if self._corrupt_file_guard is not None and self._corrupt_file_guard == self.state_path:
            print(f"[warn] Refused to overwrite damaged file: {self.state_path}")
            return False
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            save_state(self.state, str(self.state_path))
            return True
        except Exception as exc:
            print(f"[warn] Failed to save state: {exc}")
            return False

    # ------------------------------------------------------------------
    # Responsive Zoom & Resize Handling
    # ------------------------------------------------------------------
    def _bind_responsive_events(self) -> None:
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.root.bind_all("<Control-plus>", lambda _e: self.step_zoom(0.10), add="+")
        self.root.bind_all("<Control-equal>", lambda _e: self.step_zoom(0.10), add="+")
        self.root.bind_all("<Control-KP_Add>", lambda _e: self.step_zoom(0.10), add="+")
        self.root.bind_all("<Control-minus>", lambda _e: self.step_zoom(-0.10), add="+")
        self.root.bind_all("<Control-KP_Subtract>", lambda _e: self.step_zoom(-0.10), add="+")
        self.root.bind_all("<Control-0>", lambda _e: self.set_zoom_mode("auto"), add="+")
        self.root.bind_all("<Control-KP_0>", lambda _e: self.set_zoom_mode("auto"), add="+")

    def _on_root_configure(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        w, h = int(event.width), int(event.height)
        if w < 300 or h < 200:
            return
        if abs(w - self._last_viewport[0]) < 12 and abs(h - self._last_viewport[1]) < 12:
            return
        self._last_viewport = (w, h)
        if self._resize_after_id is not None:
            try:
                self.root.after_cancel(self._resize_after_id)
            except Exception:
                pass
        self._resize_after_id = self.root.after(150, lambda vw=w, vh=h: self._apply_debounced_resize(vw, vh))

    def _apply_debounced_resize(self, vw: int, vh: int) -> None:
        self._resize_after_id = None
        if not self.root.winfo_exists():
            return
        changed = self.scale_manager.update_for_viewport(vw, vh)
        if changed:
            self._sync_zoom_ui()
        else:
            # Keep Tab 1 sash & left sidebar responsive to window width/height even within same scale bucket
            try:
                self.calendar_tab.apply_scale(self.scale_manager)
            except Exception:
                pass

    def set_zoom_mode(self, mode: str) -> None:
        """Apply 'auto' or fixed zoom ('0.90'/'1.00'/'1.10'/'1.20' or Chinese label) live."""
        self.scale_manager.set_mode(
            mode,
            viewport_w=max(self.root.winfo_width(), self._last_viewport[0]),
            viewport_h=max(self.root.winfo_height(), self._last_viewport[1]),
        )
        self._sync_zoom_ui()

    def step_zoom(self, delta: float) -> None:
        self.scale_manager.step_zoom(delta)
        self._sync_zoom_ui()

    def _on_zoom_combo_selected(self, _event: Optional[tk.Event] = None) -> None:
        self.set_zoom_mode(self.zoom_var.get())

    def _sync_zoom_ui(self) -> None:
        label = self.scale_manager.current_label()
        self.zoom_var.set(label)
        pct = int(round(self.scale_manager.active_font_scale * 100))
        self.zoom_info_lbl.configure(text=f"({pct}%)" if self.scale_manager.mode == "auto" else "")

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # ---- Top Dark Header Bar ----
        header = tk.Frame(self.root, bg=COLORS["header_bg"], padx=14, pady=8)
        header.pack(fill="x")

        title_area = tk.Frame(header, bg=COLORS["header_bg"])
        title_area.pack(side="left")

        tk.Label(
            title_area,
            text="🦷 牙科助理智慧排班系統 — 2027 年 1 月",
            bg=COLORS["header_bg"],
            fg=COLORS["header_fg"],
            font=FONTS["title"],
        ).pack(side="left")

        self.demo_pill = make_pill(
            title_area,
            "試排資料（預設能力／時間／工時）",
            COLORS["warning_soft"],
            "#92400E",
            font=FONTS["pill"],
            padx=8,
            pady=2,
        )
        self.demo_pill.pack(side="left", padx=(10, 0))

        # Action buttons on right side of header
        actions = tk.Frame(header, bg=COLORS["header_bg"])
        actions.pack(side="right")

        self._make_header_btn(actions, "⚡ 自動排班", COLORS["success"], "#FFFFFF", self.run_solve).pack(side="left", padx=3)
        self._make_header_btn(actions, "🚨 查看缺口", COLORS["danger"], "#FFFFFF", self.open_gaps_tab).pack(side="left", padx=3)
        self._make_header_btn(actions, "📊 匯出 Excel", COLORS["primary"], "#FFFFFF", self.export_excel).pack(side="left", padx=3)
        self._make_header_btn(actions, "🧹 清除測試請假", "#334155", "#F8FAFC", self.clear_test_leaves_action).pack(side="left", padx=3)
        self._make_header_btn(actions, "↩ 還原示範資料", "#475569", "#F8FAFC", self.reset_demo_action).pack(side="left", padx=(3, 0))

        # ---- Solver Status & Zoom Ribbon ----
        status_bar = tk.Frame(
            self.root,
            bg=COLORS["surface"],
            padx=14,
            pady=5,
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        status_bar.pack(fill="x")

        self.clinics_badge = make_pill(status_bar, "136 診已載入", COLORS["primary_soft"], COLORS["primary"])
        self.clinics_badge.pack(side="left", padx=(0, 8))

        self.optimality_badge = make_pill(status_bar, "尚未排班（點擊「自動排班」試排）", "#E2E8F0", COLORS["text_muted"])
        self.optimality_badge.pack(side="left", padx=(0, 8))

        self.summary_badge = tk.Label(
            status_bar,
            text="",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["small_bold"],
        )
        self.summary_badge.pack(side="left", padx=(4, 10))

        # Compact Zoom Controls (far right of status bar)
        zoom_box = tk.Frame(status_bar, bg=COLORS["surface"])
        zoom_box.pack(side="right", padx=(10, 0))

        tk.Label(zoom_box, text="介面比例：", bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["small_bold"]).pack(side="left")
        self.zoom_var = tk.StringVar(value="自動")
        self.zoom_cb = ttk.Combobox(
            zoom_box,
            textvariable=self.zoom_var,
            values=[lbl for _m, lbl in ZOOM_CHOICES],
            state="readonly",
            width=6,
            font=FONTS["small"],
        )
        self.zoom_cb.pack(side="left", padx=(2, 2))
        self.zoom_cb.bind("<<ComboboxSelected>>", self._on_zoom_combo_selected)

        self.zoom_info_lbl = tk.Label(
            zoom_box,
            text="",
            bg=COLORS["surface"],
            fg=COLORS["text_subtle"],
            font=FONTS["tiny"],
        )
        self.zoom_info_lbl.pack(side="left")
        self._sync_zoom_ui()

        self.diff_status_lbl = tk.Label(
            status_bar,
            text="",
            bg=COLORS["surface"],
            fg=COLORS["purple"],
            font=FONTS["small_bold"],
        )
        self.diff_status_lbl.pack(side="right")

        # ---- Main 4-Tab Notebook ----
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=6, pady=(5, 6))

        self.calendar_tab = CalendarTab(
            self.notebook,
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            on_state_changed=self._on_state_changed,
            on_solve_requested=self.run_solve,
            on_leave_changed=self._on_leave_state_changed,
        )
        self.schedule_tab = ScheduleTab(
            self.notebook,
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            on_state_changed=self._on_state_changed,
        )
        self.gaps_tab = GapsTab(
            self.notebook,
            get_state=lambda: self.state,
            get_result=lambda: self.result,
            on_state_changed=self._on_state_changed,
        )
        self.settings_tab = SettingsTab(
            self.notebook,
            get_state=lambda: self.state,
            on_state_changed=self._on_state_changed,
        )

        self.notebook.add(self.calendar_tab, text="  📅 月曆總覽與助理預約請假  ")
        self.notebook.add(self.schedule_tab, text="  📋 週班表與助理檢視  ")
        self.notebook.add(self.gaps_tab, text="  🚨 缺口與加班協調（管理者專用）  ")
        self.notebook.add(self.settings_tab, text="  ⚙️ 規則與人員設定  ")
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    @staticmethod
    def _make_header_btn(
        parent: tk.Misc,
        text: str,
        bg: str,
        fg: str,
        command,
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            font=FONTS["body_bold"],
            padx=9,
            pady=4,
            cursor="hand2",
            command=command,
        )

    # ------------------------------------------------------------------
    # State & Solver Actions
    # ------------------------------------------------------------------
    def _on_state_changed(self, should_resolve: bool = False) -> None:
        self.save_current_state()
        if should_resolve:
            self.run_solve(show_popup=False)
        else:
            self.refresh_all()

    def _on_leave_state_changed(self) -> None:
        """Persist leave/lock edits without refreshing the Top Doctor Calendar."""
        self.save_current_state()
        self._other_tabs_dirty = True

    def _on_tab_changed(self, _event: Optional[tk.Event] = None) -> None:
        if not self._other_tabs_dirty:
            return
        try:
            selected = self.notebook.select()
        except Exception:
            return
        if selected and selected != str(self.calendar_tab):
            self.schedule_tab.refresh()
            self.gaps_tab.refresh()
            self.settings_tab.refresh()
            self._other_tabs_dirty = False

    def run_solve(self, time_limit_sec: float = 10.0, show_popup: bool = False) -> ScheduleResult:
        self.optimality_badge.configure(text="⏳ 排班優化運算中...", bg=COLORS["warning_soft"], fg="#92400E")
        self.root.update_idletasks()

        prev = self.result
        new_result = solve_schedule(self.state, time_limit_sec=time_limit_sec, previous_result=prev)
        self.prev_result = prev
        self.result = new_result
        self.state.prev_result = prev.to_dict() if prev is not None else None
        self.state.last_result = new_result.to_dict()
        self.save_current_state()
        self.refresh_all()

        if show_popup:
            messagebox.showinfo(
                "排班完成",
                f"狀態：{new_result.status_label}\n"
                f"完整開診：{new_result.complete_clinics} / {new_result.total_clinics}\n"
                f"缺口數：{len(new_result.gaps)} ｜ 衝突數：{len(new_result.conflicts)}",
                parent=self.root,
            )
        return new_result

    def open_gaps_tab(self) -> None:
        self.notebook.select(self.gaps_tab)

    def export_excel(self) -> Optional[str]:
        if self.result is None:
            self.run_solve(show_popup=False)
        assert self.result is not None
        default_dir = str(Path(__file__).resolve().parents[2])
        filepath = filedialog.asksaveasfilename(
            parent=self.root,
            title="匯出班表 Excel",
            initialdir=default_dir,
            initialfile="2027年1月_牙科助理班表.xlsx",
            defaultextension=".xlsx",
            filetypes=[("Excel 活頁簿", "*.xlsx")],
        )
        if not filepath:
            return None
        try:
            out = export_schedule_to_excel(self.state, self.result, filepath)
            messagebox.showinfo("匯出成功", f"已成功匯出 Excel 班表：\n{out}", parent=self.root)
            return out
        except Exception as exc:
            messagebox.showerror("匯出失敗", f"匯出 Excel 時發生錯誤：\n{exc}", parent=self.root)
            return None

    def clear_test_leaves_action(self) -> None:
        removed = clear_test_leaves(self.state)
        self.save_current_state()
        self.refresh_all()
        if removed:
            self.run_solve(show_popup=False)

    def reset_demo_action(self) -> None:
        mods = describe_modifications(self.state)
        ResetConfirmDialog(self.root, mods, on_confirm=self._do_reset_demo)

    def _do_reset_demo(self) -> None:
        self.state = create_demo_state()
        self.result = None
        self.prev_result = None
        self.save_current_state()
        self.run_solve(show_popup=False)

    # ------------------------------------------------------------------
    # Refresh All Views
    # ------------------------------------------------------------------
    def refresh_all(self) -> None:
        if self.state.is_demo_data:
            if not self.demo_pill.winfo_ismapped():
                self.demo_pill.pack(side="left", padx=(10, 0))
        else:
            self.demo_pill.pack_forget()

        active_clinics = sum(1 for c in self.state.clinics if not c.cancelled)
        self.clinics_badge.configure(text=f"{active_clinics} 診已載入")

        if self.result is None:
            self.optimality_badge.configure(text="尚未排班（點擊「自動排班」試排）", bg="#E2E8F0", fg=COLORS["text_muted"])
            self.summary_badge.configure(text="待確認日期：1/31")
            self.diff_status_lbl.configure(text="")
        else:
            r = self.result
            opt_bg = COLORS["success_soft"] if r.is_proven_optimal else COLORS["warning_soft"]
            opt_fg = "#065F46" if r.is_proven_optimal else "#92400E"
            self.optimality_badge.configure(text=f"{r.status_label} ({r.solve_time_sec:.2f}s)", bg=opt_bg, fg=opt_fg)
            self.summary_badge.configure(
                text=(
                    f"完整：{r.complete_clinics}/{r.total_clinics} 診 ｜ "
                    f"缺口：{len(r.gaps)} ｜ 衝突：{len(r.conflicts)}"
                ),
                fg=COLORS["danger"] if (r.gaps or r.conflicts) else COLORS["success"],
            )
            if r.diff is not None:
                self.diff_status_lbl.configure(text=f"🔄 上次重算：{r.diff.summary_text}")
            else:
                self.diff_status_lbl.configure(text="")

        self.calendar_tab.refresh()
        self.schedule_tab.refresh()
        self.gaps_tab.refresh()
        self.settings_tab.refresh()
        self._other_tabs_dirty = False

    def run(self) -> None:
        self.root.mainloop()
