"""Modal dialogs for day clinics management, single clinic editing/locking, and reset confirmation."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional
import uuid

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    K_PM_START_PRESETS,
    PERIODS,
    PERIOD_LABELS,
    hhmm_to_min,
    is_clinic_slot_allowed,
    min_to_hhmm,
    normalize_doctor_code,
    set_clinic_cancelled,
)
from dental_scheduler.solver import ScheduleResult, check_manual_assignment
from .theme import (
    COLORS,
    FONTS,
    ScrollableFrame,
    format_short_date,
    get_doctor_style,
    get_scale_manager,
    make_pill,
)


def _center_toplevel(win: tk.Toplevel, parent: tk.Misc, width: int, height: int) -> None:
    win.update_idletasks()
    mgr = get_scale_manager(parent)
    scr_w = max(800, win.winfo_screenwidth())
    scr_h = max(600, win.winfo_screenheight())
    if mgr is not None:
        w, h = mgr.clamp_dialog_size(width, height)
    else:
        w = min(int(scr_w * 0.90), width)
        h = min(int(scr_h * 0.88), height)

    px = parent.winfo_rootx()
    py = parent.winfo_rooty()
    pw = max(parent.winfo_width(), 800)
    ph = max(parent.winfo_height(), 580)
    x = max(16, min(scr_w - w - 16, px + (pw - w) // 2))
    y = max(16, min(scr_h - h - 24, py + (ph - h) // 2))
    win.geometry(f"{w}x{h}+{x}+{y}")
    win.minsize(min(w, 420), min(h, 280))


class ClinicEditorDialog(tk.Toplevel):
    """Add or edit a single clinic session, including real-time manual lock/conflict checking."""

    def __init__(
        self,
        parent: tk.Misc,
        state: AppState,
        result: Optional[ScheduleResult],
        on_saved: Callable[[bool], None],
        clinic: Optional[ClinicSession] = None,
        default_date: str = "2027-01-01",
    ):
        super().__init__(parent)
        self.state = state
        self.result = result
        self.on_saved = on_saved
        self.clinic = clinic
        self.is_new = clinic is None
        self.default_date = default_date

        title_text = "新增門診（加診）" if self.is_new else f"門診詳情與編輯 — {format_short_date(clinic.date)} {PERIOD_LABELS.get(clinic.period, clinic.period)} {clinic.doctor_code}"
        self.title(title_text)
        self.configure(bg=COLORS["bg"])
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        _center_toplevel(self, parent.winfo_toplevel(), 760, 680)

        self._lock_vars: dict[str, tk.BooleanVar] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        container = tk.Frame(self, bg=COLORS["bg"], padx=14, pady=12)
        container.pack(fill="both", expand=True)

        # Header
        hdr = tk.Frame(container, bg=COLORS["surface"], padx=14, pady=10, highlightbackground=COLORS["border"], highlightthickness=1)
        hdr.pack(fill="x", pady=(0, 10))
        title = "➕ 新增門診（加診）" if self.is_new else f"🩺 門診設定與人員鎖定 — {format_short_date(self.clinic.date)}"
        tk.Label(hdr, text=title, bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["subtitle"]).pack(side="left")

        if not self.is_new and self.clinic is not None:
            st = get_doctor_style(self.clinic.doctor_code)
            doc_rule = self.state.doctor_rules.get(self.clinic.doctor_code)
            doc_name = doc_rule.name if doc_rule else self.clinic.doctor_code
            make_pill(hdr, f"{self.clinic.doctor_code} {doc_name}", st["bg"], st["fg"]).pack(side="right")

        # Main scrollable body
        body_scroll = ScrollableFrame(container, bg=COLORS["bg"])
        body_scroll.pack(fill="both", expand=True)
        body = body_scroll.inner

        # Section 1: Basic Info & Times
        sec1 = tk.LabelFrame(body, text=" 基本資訊與門診時間 ", bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["section"], padx=12, pady=10)
        sec1.pack(fill="x", pady=(0, 10))

        row0 = tk.Frame(sec1, bg=COLORS["surface"])
        row0.pack(fill="x", pady=3)

        tk.Label(row0, text="日期：", bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left")
        dates = [f"2027-01-{d:02d}" for d in range(1, 32)]
        self.date_var = tk.StringVar(value=self.default_date if self.is_new else self.clinic.date)
        date_cb = ttk.Combobox(row0, textvariable=self.date_var, values=dates, width=13, state="readonly" if not self.is_new else "readonly")
        date_cb.pack(side="left", padx=(4, 14))

        tk.Label(row0, text="醫師：", bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left")
        doc_options = [f"{code} {rule.name}" for code, rule in self.state.doctor_rules.items()]
        init_doc_code = "K" if self.is_new else self.clinic.doctor_code
        init_doc_label = next((opt for opt in doc_options if opt.startswith(f"{init_doc_code} ")), doc_options[0])
        self.doc_var = tk.StringVar(value=init_doc_label)
        self.doc_cb = ttk.Combobox(row0, textvariable=self.doc_var, values=doc_options, width=14, state="readonly" if self.is_new else "disabled")
        self.doc_cb.pack(side="left", padx=(4, 14))
        self.doc_cb.bind("<<ComboboxSelected>>", self._on_doc_or_period_change)

        tk.Label(row0, text="診段：", bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left")
        period_opts = [f"{p} ({PERIOD_LABELS[p]})" for p in PERIODS]
        init_p = "AM" if self.is_new else self.clinic.period
        self.period_var = tk.StringVar(value=f"{init_p} ({PERIOD_LABELS[init_p]})")
        self.period_cb = ttk.Combobox(row0, textvariable=self.period_var, values=period_opts, width=13, state="readonly")
        self.period_cb.pack(side="left", padx=4)
        self.period_cb.bind("<<ComboboxSelected>>", self._on_doc_or_period_change)

        # Time row
        row1 = tk.Frame(sec1, bg=COLORS["surface"])
        row1.pack(fill="x", pady=(8, 3))

        init_start = DEFAULT_PERIOD_TIMES[init_p][0] if self.is_new else self.clinic.start_time
        init_end = DEFAULT_PERIOD_TIMES[init_p][1] if self.is_new else self.clinic.end_time
        tk.Label(row1, text="開始時間：", bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left")
        self.start_var = tk.StringVar(value=init_start)
        ttk.Entry(row1, textvariable=self.start_var, width=8).pack(side="left", padx=(4, 12))

        tk.Label(row1, text="結束時間：", bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left")
        self.end_var = tk.StringVar(value=init_end)
        ttk.Entry(row1, textvariable=self.end_var, width=8).pack(side="left", padx=(4, 12))

        tk.Label(row1, text="(24小時制 HH:MM，支援 16:30 無縫接班)", bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["small"]).pack(side="left")

        # K PM quick presets row
        self.preset_row = tk.Frame(sec1, bg=COLORS["surface"])
        self.preset_row.pack(fill="x", pady=(6, 2))
        tk.Label(self.preset_row, text="K 午診快速開診時間：", bg=COLORS["surface"], fg=COLORS["primary"], font=FONTS["small_bold"]).pack(side="left")
        for preset in K_PM_START_PRESETS:
            btn = tk.Button(
                self.preset_row,
                text=preset,
                bg=COLORS["primary_soft"],
                fg=COLORS["primary"],
                relief="flat",
                font=FONTS["small_bold"],
                padx=8,
                pady=2,
                cursor="hand2",
                command=lambda p=preset: self._apply_k_preset(p),
            )
            btn.pack(side="left", padx=3)
        tk.Button(
            self.preset_row,
            text="14:00 恢復標準",
            bg="#F1F5F9",
            fg=COLORS["text_muted"],
            relief="flat",
            font=FONTS["small"],
            padx=7,
            pady=2,
            cursor="hand2",
            command=lambda: self._apply_k_preset("14:00", "17:00"),
        ).pack(side="left", padx=4)

        # Section 2: Staffing rules
        sec2 = tk.LabelFrame(body, text=" 人力需求與門診屬性 ", bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["section"], padx=12, pady=10)
        sec2.pack(fill="x", pady=(0, 10))

        rule_src = self.state.doctor_rules.get(init_doc_code) if self.is_new else self.clinic
        grid2 = tk.Frame(sec2, bg=COLORS["surface"])
        grid2.pack(fill="x")

        self.min_staff_var = tk.IntVar(value=rule_src.min_staff if rule_src else 2)
        self.desired_staff_var = tk.IntVar(value=rule_src.desired_staff if rule_src else 2)
        self.min_indep_var = tk.IntVar(value=rule_src.min_independent if rule_src else 1)
        self.desig_min_var = tk.IntVar(value=rule_src.designated_min_count if rule_src else 0)
        self.extra_support_var = tk.IntVar(value=0 if self.is_new else self.clinic.extra_support)

        fields = [
            ("最低人數", self.min_staff_var, 0, 6),
            ("理想人數", self.desired_staff_var, 0, 8),
            ("最低獨立跟診", self.min_indep_var, 0, 6),
            ("指定助理最低", self.desig_min_var, 0, 4),
            ("額外支援", self.extra_support_var, 0, 4),
        ]
        for idx, (lbl, var, lo, hi) in enumerate(fields):
            f = tk.Frame(grid2, bg=COLORS["surface"])
            f.grid(row=0, column=idx, padx=(0, 12), pady=2, sticky="w")
            tk.Label(f, text=lbl, bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["small_bold"]).pack(anchor="w")
            ttk.Spinbox(f, from_=lo, to=hi, textvariable=var, width=6).pack(anchor="w", pady=(2, 0))

        flags_row = tk.Frame(sec2, bg=COLORS["surface"])
        flags_row.pack(fill="x", pady=(10, 4))
        self.high_load_var = tk.BooleanVar(value=False if self.is_new else self.clinic.is_high_load)
        self.cancelled_var = tk.BooleanVar(value=False if self.is_new else self.clinic.cancelled)
        tk.Checkbutton(
            flags_row,
            text="🔥 標記為高負荷／大診（排班時自動分散負擔）",
            variable=self.high_load_var,
            bg=COLORS["surface"],
            activebackground=COLORS["surface"],
            font=FONTS["body"],
        ).pack(side="left", padx=(0, 16))
        tk.Checkbutton(
            flags_row,
            text="⛔ 取消／停診（不列入排班）",
            variable=self.cancelled_var,
            bg=COLORS["surface"],
            activebackground=COLORS["surface"],
            fg=COLORS["danger"],
            font=FONTS["body"],
        ).pack(side="left")

        note_row = tk.Frame(sec2, bg=COLORS["surface"])
        note_row.pack(fill="x", pady=(6, 0))
        tk.Label(note_row, text="備註：", bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left")
        self.note_var = tk.StringVar(value="" if self.is_new else self.clinic.note)
        ttk.Entry(note_row, textvariable=self.note_var, width=64).pack(side="left", fill="x", expand=True, padx=4)

        # Section 3: Current assignment, gap info & manual lock (for existing clinic)
        if not self.is_new and self.clinic is not None:
            sec3 = tk.LabelFrame(body, text=" 目前排班結果與手動指定／鎖定助理 ", bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["section"], padx=12, pady=10)
            sec3.pack(fill="x", pady=(0, 8))

            assigned = []
            gap_rec = None
            if self.result is not None:
                assigned = self.result.clinic_assignments.get(self.clinic.id, [])
                gap_rec = next((g for g in self.result.gaps if g.task_id == self.clinic.id), None)

            info_line = f"目前排班結果：{'、'.join(assigned) if assigned else '尚未排入人員'}"
            tk.Label(sec3, text=info_line, bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["body_bold"]).pack(anchor="w")

            if gap_rec is not None:
                gap_box = tk.Frame(sec3, bg=COLORS["danger_soft"], padx=8, pady=5)
                gap_box.pack(fill="x", pady=(4, 6))
                tk.Label(
                    gap_box,
                    text=f"⚠ 缺口：{gap_rec.summary} ｜ 原因：{gap_rec.reason}",
                    bg=COLORS["danger_soft"],
                    fg=COLORS["danger"],
                    font=FONTS["small_bold"],
                    wraplength=680,
                    justify="left",
                ).pack(anchor="w")

            tk.Label(
                sec3,
                text="勾選欲鎖定（🔒）跟此診的助理（將即時檢查請假／時段重疊／資格衝突）：",
                bg=COLORS["surface"],
                fg=COLORS["text_muted"],
                font=FONTS["small"],
            ).pack(anchor="w", pady=(6, 4))

            chk_grid = tk.Frame(sec3, bg=COLORS["surface"])
            chk_grid.pack(fill="x")

            active_names = [name for name, a in self.state.assistants.items() if a.active]
            for idx, name in enumerate(active_names):
                asst = self.state.assistants[name]
                var = tk.BooleanVar(value=(name in self.clinic.locked_assistants))
                self._lock_vars[name] = var
                indep_tag = "獨" if asst.is_independent else "實"
                qual_ok = self.clinic.doctor_code in asst.qualified_doctors
                label_txt = f"🔒 {name} ({indep_tag})" + ("" if qual_ok else " [未認證]")
                cb = tk.Checkbutton(
                    chk_grid,
                    text=label_txt,
                    variable=var,
                    bg=COLORS["surface"],
                    activebackground=COLORS["surface"],
                    fg=COLORS["text"] if qual_ok else COLORS["text_subtle"],
                    font=FONTS["body"],
                    command=self._refresh_conflict_warning,
                )
                cb.grid(row=idx // 4, column=idx % 4, sticky="w", padx=6, pady=2)

            self.conflict_lbl = tk.Label(
                sec3,
                text="",
                bg=COLORS["warning_soft"],
                fg="#92400E",
                font=FONTS["small_bold"],
                wraplength=680,
                justify="left",
                padx=8,
                pady=5,
            )
            self._refresh_conflict_warning()

        # Footer action bar
        footer = tk.Frame(container, bg=COLORS["bg"], pady=8)
        footer.pack(fill="x")

        ttk.Button(footer, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(footer, text="💾 儲存變更", style="Primary.TButton", command=lambda: self._save(resolve=False)).pack(side="right", padx=4)
        ttk.Button(footer, text="⚡ 儲存並立即重算", style="Success.TButton", command=lambda: self._save(resolve=True)).pack(side="right", padx=4)

    def _selected_doc_code(self) -> str:
        raw = self.doc_var.get().split()[0]
        return normalize_doctor_code(raw)

    def _selected_period(self) -> str:
        return self.period_var.get().split()[0]

    def _on_doc_or_period_change(self, _event: Optional[tk.Event] = None) -> None:
        if not self.is_new:
            return
        code = self._selected_doc_code()
        period = self._selected_period()
        rule = self.state.doctor_rules.get(code)
        if rule:
            times = rule.default_times.get(period, list(DEFAULT_PERIOD_TIMES[period]))
            self.start_var.set(times[0])
            self.end_var.set(times[1])
            self.min_staff_var.set(rule.min_staff)
            self.desired_staff_var.set(rule.desired_staff)
            self.min_indep_var.set(rule.min_independent)
            self.desig_min_var.set(rule.designated_min_count)

    def _apply_k_preset(self, start_t: str, end_t: Optional[str] = None) -> None:
        self.start_var.set(start_t)
        if end_t is not None:
            self.end_var.set(end_t)
        else:
            try:
                s_min = hhmm_to_min(start_t)
                e_min = hhmm_to_min(self.end_var.get().strip())
                if e_min <= s_min:
                    self.end_var.set(min_to_hhmm(min(21 * 60, s_min + 90)))
            except Exception:
                self.end_var.set("18:00")

    def _refresh_conflict_warning(self) -> None:
        if self.is_new or self.clinic is None:
            return
        warnings: list[str] = []
        current_assignments = self.result.clinic_assignments if self.result else {}
        for name, var in self._lock_vars.items():
            if var.get():
                errs = check_manual_assignment(self.state, self.clinic.id, name, current_assignments)
                for e in errs:
                    warnings.append(f"• {name}：{e}")
        if warnings:
            self.conflict_lbl.configure(text="⚠ 即時鎖定衝突提醒：\n" + "\n".join(warnings))
            self.conflict_lbl.pack(fill="x", pady=(8, 0))
        else:
            self.conflict_lbl.pack_forget()

    def _save(self, resolve: bool) -> None:
        if self.state.finalized:
            messagebox.showerror("已定案鎖死", "本月班表已定案鎖死，無法新增或修改門診。", parent=self)
            self.destroy()
            return
        start_s = self.start_var.get().strip()
        end_s = self.end_var.get().strip()
        try:
            s_min = hhmm_to_min(start_s)
            e_min = hhmm_to_min(end_s)
            if e_min <= s_min:
                messagebox.showerror("時間格式錯誤", "結束時間必須晚於開始時間。", parent=self)
                return
        except Exception:
            messagebox.showerror("時間格式錯誤", "請輸入正確的 24 小時制時間（例如 16:30）。", parent=self)
            return

        date_s = self.date_var.get().strip()
        code = self._selected_doc_code()
        period = self._selected_period()
        is_cancelled = bool(self.cancelled_var.get())
        if not is_cancelled:
            slot_ok, slot_reason = is_clinic_slot_allowed(date_s, period)
            if not slot_ok:
                messagebox.showerror("禁止排診時段", slot_reason, parent=self)
                return
        rule = self.state.doctor_rules.get(code)

        if self.is_new:
            base_id = f"{date_s}_{period}_{code}"
            existing_ids = {c.id for c in self.state.clinics}
            cid = base_id if base_id not in existing_ids else f"{base_id}_{uuid.uuid4().hex[:4]}"
            new_clinic = ClinicSession(
                id=cid,
                date=date_s,
                period=period,
                doctor_code=code,
                start_time=start_s,
                end_time=end_s,
                min_staff=int(self.min_staff_var.get()),
                desired_staff=int(self.desired_staff_var.get()),
                min_independent=int(self.min_indep_var.get()),
                designated_candidates=list(rule.designated_candidates) if rule else [],
                designated_min_count=int(self.desig_min_var.get()),
                preferred_assistants=list(rule.preferred_assistants) if rule else [],
                extra_support=int(self.extra_support_var.get()),
                is_high_load=bool(self.high_load_var.get()),
                cancelled=bool(self.cancelled_var.get()),
                custom_rule=True,
                note=self.note_var.get().strip(),
                locked_assistants=[],
            )
            self.state.clinics.append(new_clinic)
        else:
            assert self.clinic is not None
            self.clinic.period = period
            self.clinic.start_time = start_s
            self.clinic.end_time = end_s
            self.clinic.min_staff = int(self.min_staff_var.get())
            self.clinic.desired_staff = int(self.desired_staff_var.get())
            self.clinic.min_independent = int(self.min_indep_var.get())
            self.clinic.designated_min_count = int(self.desig_min_var.get())
            self.clinic.extra_support = int(self.extra_support_var.get())
            self.clinic.is_high_load = bool(self.high_load_var.get())
            self.clinic.cancelled = bool(self.cancelled_var.get())
            self.clinic.custom_rule = True
            self.clinic.note = self.note_var.get().strip()
            self.clinic.locked_assistants = [name for name, v in self._lock_vars.items() if v.get()]

        self.destroy()
        self.on_saved(resolve)


class DayClinicsDialog(tk.Toplevel):
    """Single-day clinic management modal opened when clicking any date on the Doctor Calendar."""

    def __init__(
        self,
        parent: tk.Misc,
        date_str: str,
        state: AppState,
        result: Optional[ScheduleResult],
        on_changed: Callable[[bool], None],
    ):
        super().__init__(parent)
        self.date_str = date_str
        self.state = state
        self.result = result
        self.on_changed = on_changed

        self.title(f"單日門診管理 — {format_short_date(date_str)}")
        self.configure(bg=COLORS["bg"])
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        _center_toplevel(self, parent.winfo_toplevel(), 780, 560)

        self._build_ui()

    def _build_ui(self) -> None:
        top = tk.Frame(self, bg=COLORS["surface"], padx=14, pady=10, highlightbackground=COLORS["border"], highlightthickness=1)
        top.pack(fill="x", padx=12, pady=(12, 8))

        title_lbl = f"📅 {format_short_date(self.date_str)} 門診清單與管理"
        tk.Label(top, text=title_lbl, bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["subtitle"]).pack(side="left")

        if self.date_str in self.state.pending_dates:
            make_pill(top, "待確認日期（可點擊右側加診）", COLORS["warning_soft"], "#92400E").pack(side="left", padx=10)

        ttk.Button(top, text="➕ 新增門診（加診）", style="Primary.TButton", command=self._add_clinic).pack(side="right")

        self.list_scroll = ScrollableFrame(self, bg=COLORS["bg"])
        self.list_scroll.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        footer = tk.Frame(self, bg=COLORS["bg"], padx=12, pady=8)
        footer.pack(fill="x")
        ttk.Button(footer, text="關閉", command=self.destroy).pack(side="right")
        ttk.Button(footer, text="⚡ 立即重算班表", style="Success.TButton", command=self._trigger_solve).pack(side="right", padx=6)

        self._render_list()

    def _render_list(self) -> None:
        for w in self.list_scroll.inner.winfo_children():
            w.destroy()

        period_order = {"AM": 0, "PM": 1, "EVE": 2}
        day_clinics = sorted(
            [c for c in self.state.clinics if c.date == self.date_str],
            key=lambda c: (period_order.get(c.period, 9), c.doctor_code, c.start_time),
        )

        if not day_clinics:
            empty = tk.Frame(self.list_scroll.inner, bg=COLORS["surface"], padx=24, pady=32, highlightbackground=COLORS["border"], highlightthickness=1)
            empty.pack(fill="x", pady=12)
            msg = "此日期目前尚未排定門診（1/31 待確認），請點擊右上角「➕ 新增門診（加診）」建立門診。" if self.date_str in self.state.pending_dates else "此日期目前無門診，可點擊右上角「➕ 新增門診（加診）」建立臨時加診（例如 K 醫師週一加診）。"
            tk.Label(empty, text=msg, bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["body"], wraplength=660).pack()
            return

        gap_map = {g.task_id: g for g in (self.result.gaps if self.result else [])}

        for clinic in day_clinics:
            st = get_doctor_style(clinic.doctor_code)
            doc_rule = self.state.doctor_rules.get(clinic.doctor_code)
            doc_name = doc_rule.name if doc_rule else clinic.doctor_code

            card_bg = "#F1F5F9" if clinic.cancelled else COLORS["surface"]
            card = tk.Frame(self.list_scroll.inner, bg=card_bg, padx=12, pady=10, highlightbackground=COLORS["border"], highlightthickness=1)
            card.pack(fill="x", pady=4)

            left = tk.Frame(card, bg=card_bg)
            left.pack(side="left", fill="both", expand=True)

            line1 = tk.Frame(left, bg=card_bg)
            line1.pack(fill="x")
            make_pill(line1, f"{clinic.doctor_code} {doc_name}", st["bg"], st["fg"]).pack(side="left", padx=(0, 6))
            make_pill(line1, f"{PERIOD_LABELS.get(clinic.period, clinic.period)} {clinic.start_time}–{clinic.end_time}", "#E2E8F0", COLORS["text"]).pack(side="left", padx=(0, 6))
            if clinic.is_high_load:
                make_pill(line1, "🔥 高負荷", COLORS["warning_soft"], "#92400E").pack(side="left", padx=3)
            if clinic.cancelled:
                make_pill(line1, "⛔ 已停診", COLORS["danger_soft"], COLORS["danger"]).pack(side="left", padx=3)

            req_txt = f"需求：最低 {clinic.min_staff} / 理想 {clinic.desired_staff} 位｜獨立 ≥ {clinic.min_independent}"
            if clinic.designated_min_count > 0:
                req_txt += f"｜指定 ≥ {clinic.designated_min_count}"
            if clinic.extra_support > 0:
                req_txt += f"｜額外支援 +{clinic.extra_support}"
            tk.Label(left, text=req_txt, bg=card_bg, fg=COLORS["text_muted"], font=FONTS["small"]).pack(anchor="w", pady=(5, 2))

            assigned = self.result.clinic_assignments.get(clinic.id, []) if self.result else []
            lock_set = set(clinic.locked_assistants)
            formatted_staff = [f"🔒{n}" if n in lock_set else n for n in assigned]
            # Also show locked assistants not yet in assigned
            for n in clinic.locked_assistants:
                if n not in assigned:
                    formatted_staff.append(f"🔒{n}(鎖定)")
            staff_txt = "排班助理：" + ("、".join(formatted_staff) if formatted_staff else "尚未排入")
            tk.Label(left, text=staff_txt, bg=card_bg, fg=COLORS["text"], font=FONTS["body_bold"]).pack(anchor="w")

            if clinic.id in gap_map and not clinic.cancelled:
                g = gap_map[clinic.id]
                tk.Label(left, text=f"⚠ 缺口：{g.summary}", bg=card_bg, fg=COLORS["danger"], font=FONTS["small_bold"]).pack(anchor="w", pady=(2, 0))

            right = tk.Frame(card, bg=card_bg)
            right.pack(side="right", padx=(10, 0))
            ttk.Button(right, text="✏️ 編輯／鎖定", command=lambda c=clinic: self._edit_clinic(c)).pack(fill="x", pady=2)
            toggle_lbl = "恢復開診" if clinic.cancelled else "停診取消"
            ttk.Button(right, text=toggle_lbl, command=lambda c=clinic: self._toggle_cancel(c)).pack(fill="x", pady=2)

    def _add_clinic(self) -> None:
        if self.state.finalized:
            messagebox.showinfo("已定案鎖死", "本月班表已定案鎖死，無法新增門診。", parent=self)
            return
        ClinicEditorDialog(
            self,
            self.state,
            self.result,
            on_saved=self._after_sub_edit,
            clinic=None,
            default_date=self.date_str,
        )

    def _edit_clinic(self, clinic: ClinicSession) -> None:
        if self.state.finalized:
            messagebox.showinfo("已定案鎖死", "本月班表已定案鎖死，無法修改門診。", parent=self)
            return
        ClinicEditorDialog(
            self,
            self.state,
            self.result,
            on_saved=self._after_sub_edit,
            clinic=clinic,
            default_date=self.date_str,
        )

    def _toggle_cancel(self, clinic: ClinicSession) -> None:
        try:
            set_clinic_cancelled(self.state, clinic, not clinic.cancelled)
        except ValueError as exc:
            messagebox.showerror("禁止操作", str(exc), parent=self)
            return
        self._render_list()
        self.on_changed(False)

    def _after_sub_edit(self, resolve: bool) -> None:
        self.on_changed(resolve)
        if self.winfo_exists():
            self._render_list()

    def _trigger_solve(self) -> None:
        self.destroy()
        self.on_changed(True)


class ResetConfirmDialog(tk.Toplevel):
    """Confirmation dialog listing all modifications before resetting to clean demo data."""

    def __init__(self, parent: tk.Misc, modifications: list[str], on_confirm: Callable[[], None]):
        super().__init__(parent)
        self.on_confirm = on_confirm
        self.title("確認還原示範資料")
        self.configure(bg=COLORS["bg"])
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        _center_toplevel(self, parent.winfo_toplevel(), 540, 380)

        box = tk.Frame(self, bg=COLORS["surface"], padx=18, pady=16, highlightbackground=COLORS["border"], highlightthickness=1)
        box.pack(fill="both", expand=True, padx=14, pady=14)

        tk.Label(box, text="⚠ 確定要還原成初始示範資料嗎？", bg=COLORS["surface"], fg=COLORS["danger"], font=FONTS["subtitle"]).pack(anchor="w")
        tk.Label(
            box,
            text="還原後，以下目前已修改的資料將會全部清除並恢復為 2027 年 1 月預設試排資料（136 診）：",
            bg=COLORS["surface"],
            fg=COLORS["text_muted"],
            font=FONTS["body"],
            wraplength=470,
            justify="left",
        ).pack(anchor="w", pady=(6, 10))

        list_frame = tk.Frame(box, bg=COLORS["warning_soft"], padx=10, pady=8, highlightbackground=COLORS["warning_border"], highlightthickness=1)
        list_frame.pack(fill="both", expand=True, pady=(0, 12))

        txt = tk.Text(
            list_frame,
            height=9,
            bg=COLORS["warning_soft"],
            fg="#78350F",
            font=FONTS["body"],
            relief="flat",
            wrap="word",
        )
        items = modifications if modifications else ["（目前資料與預設示範資料相同，還原將重新整理排班結果）"]
        txt.insert("1.0", "\n".join(f"• {m}" for m in items))
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True)

        btns = tk.Frame(box, bg=COLORS["surface"])
        btns.pack(fill="x")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="確認還原示範資料", style="Danger.TButton", command=self._confirm).pack(side="right")

    def _confirm(self) -> None:
        self.destroy()
        self.on_confirm()
