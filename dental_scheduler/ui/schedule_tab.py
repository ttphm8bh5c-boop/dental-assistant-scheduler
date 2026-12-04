"""Tab 2: Weekly Schedule Matrix, Assistant Workload View, and Re-solve Diff View."""

from __future__ import annotations

from datetime import date
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from dental_scheduler.models import (
    AppState,
    ClinicSession,
    MONTH,
    PERIODS,
    PERIOD_LABELS,
    YEAR,
    hhmm_to_min,
    week_index_for_date,
)
from dental_scheduler.solver import ScheduleResult
from .dialogs import ClinicEditorDialog
from .theme import (
    COLORS,
    FONTS,
    ResponsiveScaleManager,
    ScrollableFrame,
    format_short_date,
    get_doctor_style,
    get_scale_manager,
    make_pill,
)


WEEK_FILTER_OPTIONS = [
    ("ALL", "全部 (1/1–1/30)"),
    ("1", "第1週 (1/1–1/2)"),
    ("2", "第2週 (1/4–1/9)"),
    ("3", "第3週 (1/11–1/16)"),
    ("4", "第4週 (1/18–1/23)"),
    ("5", "第5週 (1/25–1/30)"),
]


class ScheduleTab(tk.Frame):
    """Tab 2 housing Weekly Schedule Grid, By-Assistant View, and Last Re-solve Diff."""

    def __init__(
        self,
        parent: tk.Misc,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_state_changed: Callable[[bool], None],
    ):
        super().__init__(parent, bg=COLORS["bg"])
        self.get_state = get_state
        self.get_result = get_result
        self.on_state_changed = on_state_changed

        self._active_subview = "weekly"
        self._week_filter_code = "2"  # Default to full week W2 (or ALL); let's default to ALL so 1/1 is immediately visible
        self._week_filter_code = "ALL"
        self._subview_buttons: dict[str, tk.Button] = {}
        self._week_buttons: dict[str, tk.Button] = {}

        self._build_ui()

        mgr = get_scale_manager(self)
        if mgr is not None:
            mgr.register_listener(self.apply_scale)
            self.apply_scale(mgr)

    def apply_scale(self, mgr: ResponsiveScaleManager) -> None:
        self.col_hdr.grid_columnconfigure(0, weight=0, minsize=mgr.px(108, minimum=92))
        self.weekly_scroll.inner.grid_columnconfigure(0, weight=0, minsize=mgr.px(108, minimum=92))
        for col, base_w in [
            ("name", 80),
            ("status", 105),
            ("clinics", 70),
            ("hours", 75),
            ("weekly_clinics", 210),
            ("weekly_hours", 230),
            ("eve", 60),
            ("high", 60),
            ("leaves", 65),
        ]:
            self.asst_tree.column(col, width=mgr.px(base_w, minimum=50))
        for col, base_w in [
            ("date", 110),
            ("period", 70),
            ("target", 170),
            ("time", 110),
            ("hours", 65),
            ("handoff", 260),
        ]:
            self.shift_tree.column(col, width=mgr.px(base_w, minimum=50))
        self.new_gaps_lbl.configure(wraplength=mgr.px(480, minimum=260))
        self.resolved_gaps_lbl.configure(wraplength=mgr.px(480, minimum=260))

    def _build_ui(self) -> None:
        # Top subview toggle bar
        nav = tk.Frame(self, bg=COLORS["surface"], padx=12, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        nav.pack(fill="x", padx=10, pady=(8, 6))

        for key, label in [
            ("weekly", "📅 週班表"),
            ("assistant", "👩‍⚕️ 依助理查看"),
            ("diff", "🔄 上次重算差異"),
        ]:
            btn = tk.Button(
                nav,
                text=label,
                relief="flat",
                font=FONTS["body_bold"],
                padx=14,
                pady=5,
                cursor="hand2",
                command=lambda k=key: self.show_subview(k),
            )
            btn.pack(side="left", padx=(0, 6))
            self._subview_buttons[key] = btn

        self.diff_pill = make_pill(nav, "尚無重算差異", "#E2E8F0", COLORS["text_muted"])
        self.diff_pill.pack(side="right")

        # Container holding the 3 subviews
        self.body = tk.Frame(self, bg=COLORS["bg"])
        self.body.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        self.weekly_frame = tk.Frame(self.body, bg=COLORS["bg"])
        self.assistant_frame = tk.Frame(self.body, bg=COLORS["bg"])
        self.diff_frame = tk.Frame(self.body, bg=COLORS["bg"])

        self._build_weekly_view()
        self._build_assistant_view()
        self._build_diff_view()

        self.show_subview("weekly")

    def show_subview(self, key: str) -> None:
        self._active_subview = key
        for k, btn in self._subview_buttons.items():
            if k == key:
                btn.configure(bg=COLORS["primary"], fg="#FFFFFF", activebackground=COLORS["primary_hover"])
            else:
                btn.configure(bg="#E2E8F0", fg=COLORS["text"], activebackground="#CBD5E1")

        self.weekly_frame.pack_forget()
        self.assistant_frame.pack_forget()
        self.diff_frame.pack_forget()

        if key == "weekly":
            self.weekly_frame.pack(fill="both", expand=True)
        elif key == "assistant":
            self.assistant_frame.pack(fill="both", expand=True)
        else:
            self.diff_frame.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Subview 1: Weekly Matrix
    # ------------------------------------------------------------------
    def _build_weekly_view(self) -> None:
        bar = tk.Frame(self.weekly_frame, bg=COLORS["surface"], padx=10, pady=6, highlightbackground=COLORS["border"], highlightthickness=1)
        bar.pack(fill="x", pady=(0, 6))

        tk.Label(bar, text="週別篩選：", bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["small_bold"]).pack(side="left", padx=(0, 6))
        for code, lbl in WEEK_FILTER_OPTIONS:
            b = tk.Button(
                bar,
                text=lbl,
                relief="flat",
                font=FONTS["small_bold"],
                padx=9,
                pady=3,
                cursor="hand2",
                command=lambda c=code: self._set_week_filter(c),
            )
            b.pack(side="left", padx=2)
            self._week_buttons[code] = b

        tk.Label(
            bar,
            text="💡 點擊任一門診卡片可編輯時間或鎖定助理",
            bg=COLORS["surface"],
            fg=COLORS["text_subtle"],
            font=FONTS["small"],
        ).pack(side="right")

        # Column header row (fixed above scrollable body)
        self.col_hdr = tk.Frame(self.weekly_frame, bg="#E2E8F0", padx=2, pady=4)
        self.col_hdr.pack(fill="x")
        self.col_hdr.grid_columnconfigure(0, weight=0, minsize=108)
        for idx, p in enumerate(PERIODS, start=1):
            self.col_hdr.grid_columnconfigure(idx, weight=1, uniform="wk_col")
        tk.Label(self.col_hdr, text="日期", bg="#E2E8F0", fg=COLORS["text"], font=FONTS["body_bold"]).grid(row=0, column=0, sticky="ew")
        for idx, p in enumerate(PERIODS, start=1):
            tk.Label(self.col_hdr, text=f"{PERIOD_LABELS[p]} ({p})", bg="#E2E8F0", fg=COLORS["text"], font=FONTS["body_bold"]).grid(row=0, column=idx, sticky="ew")

        self.weekly_scroll = ScrollableFrame(self.weekly_frame, bg=COLORS["bg"])
        self.weekly_scroll.pack(fill="both", expand=True)

        self._update_week_button_styles()

    def _set_week_filter(self, code: str) -> None:
        self._week_filter_code = code
        self._update_week_button_styles()
        self._render_weekly_matrix()

    def _update_week_button_styles(self) -> None:
        for code, b in self._week_buttons.items():
            if code == self._week_filter_code:
                b.configure(bg=COLORS["primary_soft"], fg=COLORS["primary"])
            else:
                b.configure(bg="#F1F5F9", fg=COLORS["text_muted"])

    def _render_weekly_matrix(self) -> None:
        state = self.get_state()
        result = self.get_result()

        inner = self.weekly_scroll.inner
        for w in inner.winfo_children():
            w.destroy()

        inner.grid_columnconfigure(0, weight=0, minsize=108)
        for idx in range(1, 4):
            inner.grid_columnconfigure(idx, weight=1, uniform="wk_body")

        # Index clinics by (date, period)
        clinics_map: dict[tuple[str, str], list[ClinicSession]] = {}
        for c in state.clinics:
            if c.cancelled:
                continue
            clinics_map.setdefault((c.date, c.period), []).append(c)

        gap_map = {g.task_id: g for g in (result.gaps if result else [])}
        dates = [
            f"{YEAR:04d}-{MONTH:02d}-{d:02d}"
            for d in range(1, 32)
            if date(YEAR, MONTH, d).weekday() != 6
            or any((f"{YEAR:04d}-{MONTH:02d}-{d:02d}", p) in clinics_map for p in PERIODS)
        ]
        if self._week_filter_code != "ALL":
            target_wk = int(self._week_filter_code)
            dates = [d for d in dates if week_index_for_date(d) == target_wk]

        for r_idx, date_str in enumerate(dates):
            row_bg = COLORS["surface"] if r_idx % 2 == 0 else COLORS["surface_alt"]
            is_pending = date_str in state.pending_dates and not any((date_str, p) in clinics_map for p in PERIODS)

            # Date cell
            dcell = tk.Frame(inner, bg=COLORS["warning_soft"] if is_pending else row_bg, highlightbackground=COLORS["border"], highlightthickness=1, padx=6, pady=6)
            dcell.grid(row=r_idx, column=0, sticky="nsew", padx=1, pady=1)
            tk.Label(dcell, text=format_short_date(date_str), bg=dcell["bg"], fg=COLORS["text"], font=FONTS["body_bold"]).pack(anchor="w")
            wk = week_index_for_date(date_str)
            tk.Label(dcell, text=f"第{wk}週" + ("｜待確認" if is_pending else ""), bg=dcell["bg"], fg=COLORS["text_muted"], font=FONTS["tiny"]).pack(anchor="w")

            for c_idx, period in enumerate(PERIODS, start=1):
                slot = tk.Frame(inner, bg=row_bg, highlightbackground=COLORS["border"], highlightthickness=1, padx=5, pady=4)
                slot.grid(row=r_idx, column=c_idx, sticky="nsew", padx=1, pady=1)

                day_p_clinics = sorted(clinics_map.get((date_str, period), []), key=lambda x: (x.start_time, x.doctor_code))
                if not day_p_clinics:
                    tk.Label(slot, text="—", bg=row_bg, fg="#CBD5E1", font=FONTS["small"]).pack(anchor="w")
                else:
                    for clinic in day_p_clinics:
                        self._render_clinic_card(slot, clinic, state, result, gap_map)

                # Counter & Duty role strip for this date + period (only if any clinic exists or role enabled)
                if day_p_clinics or any(
                    state.role_rules.get(f"{period}_{rt}") and state.role_rules[f"{period}_{rt}"].status == "enabled"
                    for rt in ("counter", "duty")
                ):
                    self._render_role_strip(slot, date_str, period, state, result, gap_map, row_bg)

    def _render_clinic_card(
        self,
        parent: tk.Frame,
        clinic: ClinicSession,
        state: AppState,
        result: Optional[ScheduleResult],
        gap_map: dict,
    ) -> None:
        st = get_doctor_style(clinic.doctor_code)
        has_gap = clinic.id in gap_map
        card_bg = COLORS["danger_soft"] if has_gap else st["bg"]
        border_col = COLORS["danger"] if has_gap else st["accent"]

        card = tk.Frame(parent, bg=card_bg, highlightbackground=border_col, highlightthickness=1, padx=6, pady=3, cursor="hand2")
        card.pack(fill="x", pady=2)

        top = tk.Frame(card, bg=card_bg, cursor="hand2")
        top.pack(fill="x")
        doc_rule = state.doctor_rules.get(clinic.doctor_code)
        doc_name = doc_rule.name if doc_rule else clinic.doctor_code
        tk.Label(
            top,
            text=f"{clinic.doctor_code} {doc_name}",
            bg=st["solid_bg"],
            fg=st["solid_fg"],
            font=FONTS["tiny"],
            padx=5,
            pady=0,
            cursor="hand2",
        ).pack(side="left", padx=(0, 5))
        time_txt = f"{clinic.start_time}–{clinic.end_time}" + (" 🔥" if clinic.is_high_load else "")
        tk.Label(top, text=time_txt, bg=card_bg, fg=st["fg"], font=FONTS["small_bold"], cursor="hand2").pack(side="left")

        if has_gap:
            tk.Label(top, text="⚠ 缺口", bg=COLORS["danger"], fg="#FFFFFF", font=FONTS["tiny"], padx=4, cursor="hand2").pack(side="right")

        assigned = result.clinic_assignments.get(clinic.id, []) if result else []
        lock_set = set(clinic.locked_assistants)
        display_names = [f"🔒{n}" if n in lock_set else n for n in assigned]
        for n in clinic.locked_assistants:
            if n not in assigned:
                display_names.append(f"🔒{n}(衝突/鎖定)")

        staff_line = "、".join(display_names) if display_names else "（尚未排班）"
        tk.Label(
            card,
            text=staff_line,
            bg=card_bg,
            fg=COLORS["text"],
            font=FONTS["body"],
            anchor="w",
            justify="left",
            cursor="hand2",
        ).pack(fill="x", pady=(1, 0))

        if has_gap:
            g = gap_map[clinic.id]
            tk.Label(
                card,
                text=g.summary,
                bg=card_bg,
                fg=COLORS["danger"],
                font=FONTS["tiny"],
                anchor="w",
                cursor="hand2",
            ).pack(fill="x")

        def open_edit(_e=None, c=clinic):
            ClinicEditorDialog(
                self,
                state=self.get_state(),
                result=self.get_result(),
                on_saved=self.on_state_changed,
                clinic=c,
                default_date=c.date,
            )

        card.bind("<Button-1>", open_edit)
        for child in card.winfo_children():
            child.bind("<Button-1>", open_edit)
            for grand in child.winfo_children():
                grand.bind("<Button-1>", open_edit)

    def _render_role_strip(
        self,
        parent: tk.Frame,
        date_str: str,
        period: str,
        state: AppState,
        result: Optional[ScheduleResult],
        gap_map: dict,
        bg: str,
    ) -> None:
        parts = []
        any_gap = False
        for rt, zh in [("counter", "櫃台"), ("duty", "值日生")]:
            rule = state.role_rules.get(f"{period}_{rt}")
            if rule is None or rule.status == "unset":
                parts.append(f"{zh}：未設定")
            elif rule.status == "disabled":
                parts.append(f"{zh}：不需要")
            else:
                slot_id = f"{date_str}_{period}_{rt}"
                assigned = result.role_assignments.get(slot_id, []) if result else []
                if slot_id in gap_map:
                    any_gap = True
                    parts.append(f"{zh}：{'、'.join(assigned) or '無'} ⚠缺口")
                else:
                    parts.append(f"{zh}：{'、'.join(assigned) or '待排'}")

        tk.Label(
            parent,
            text=" ｜ ".join(parts),
            bg=bg,
            fg=COLORS["danger"] if any_gap else COLORS["text_subtle"],
            font=FONTS["tiny"],
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

    # ------------------------------------------------------------------
    # Subview 2: By Assistant View
    # ------------------------------------------------------------------
    def _build_assistant_view(self) -> None:
        paned = tk.PanedWindow(self.assistant_frame, orient="vertical", bg=COLORS["bg"], sashwidth=6, bd=0)
        paned.pack(fill="both", expand=True)

        top = tk.Frame(paned, bg=COLORS["surface"], padx=10, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        paned.add(top, minsize=240, stretch="always")

        tk.Label(top, text="👩‍⚕️ 助理總覽與工時平衡統計（點選助理查看逐日班表與接班明細）", bg=COLORS["surface"], font=FONTS["section"]).pack(anchor="w", pady=(0, 6))

        cols = ("name", "status", "clinics", "hours", "weekly_clinics", "weekly_hours", "eve", "high", "leaves")
        self.asst_tree = ttk.Treeview(top, columns=cols, show="headings", height=10)
        headers = [
            ("name", "助理", 80),
            ("status", "狀態 / 資格", 105),
            ("clinics", "月總診數", 70),
            ("hours", "月總工時", 75),
            ("weekly_clinics", "各週診數 (目標)", 210),
            ("weekly_hours", "各週工時 (上限)", 230),
            ("eve", "晚診數", 60),
            ("high", "高負荷", 60),
            ("leaves", "請假筆數", 65),
        ]
        for col, text, w in headers:
            self.asst_tree.heading(col, text=text)
            self.asst_tree.column(col, width=w, anchor="center" if col not in ("weekly_clinics", "weekly_hours") else "w")

        sc1 = ttk.Scrollbar(top, orient="vertical", command=self.asst_tree.yview)
        self.asst_tree.configure(yscrollcommand=sc1.set)
        self.asst_tree.pack(side="left", fill="both", expand=True)
        sc1.pack(side="right", fill="y")
        self.asst_tree.bind("<<TreeviewSelect>>", self._on_assistant_selected)

        bot = tk.Frame(paned, bg=COLORS["surface"], padx=10, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        paned.add(bot, minsize=200, stretch="always")

        self.asst_detail_lbl = tk.Label(bot, text="📋 助理逐診時間軸（點選上方任一位助理顯示）", bg=COLORS["surface"], font=FONTS["section"])
        self.asst_detail_lbl.pack(anchor="w", pady=(0, 6))

        scols = ("date", "period", "target", "time", "hours", "handoff")
        self.shift_tree = ttk.Treeview(bot, columns=scols, show="headings", height=8)
        for col, text, w in [
            ("date", "日期", 110),
            ("period", "診段", 70),
            ("target", "門診 / 職務", 170),
            ("time", "時間", 110),
            ("hours", "時數", 65),
            ("handoff", "接班與備註", 260),
        ]:
            self.shift_tree.heading(col, text=text)
            self.shift_tree.column(col, width=w, anchor="center" if col in ("date", "period", "time", "hours") else "w")
        sc2 = ttk.Scrollbar(bot, orient="vertical", command=self.shift_tree.yview)
        self.shift_tree.configure(yscrollcommand=sc2.set)
        self.shift_tree.pack(side="left", fill="both", expand=True)
        sc2.pack(side="right", fill="y")

    def _render_assistant_view(self) -> None:
        state = self.get_state()
        result = self.get_result()

        for item in self.asst_tree.get_children():
            self.asst_tree.delete(item)
        for item in self.shift_tree.get_children():
            self.shift_tree.delete(item)

        stats_map = result.assistant_stats if result else {}
        for name, a in state.assistants.items():
            st = stats_map.get(name)
            status_txt = ("在職" if a.active else "停用") + ("｜獨立" if a.is_independent else "｜實習")
            if st is None:
                leaves_cnt = sum(1 for u in state.unavailabilities if u.assistant_name == name)
                self.asst_tree.insert("", "end", iid=name, values=(name, status_txt, 0, "0.0h", "—", "—", 0, 0, leaves_cnt))
            else:
                w_nums = sorted({int(k) for k in st.weekly_clinics.keys() if k.isdigit()}) or list(range(1, 6))
                wc_parts = [f"W{i}:{st.weekly_clinics.get(str(i), st.weekly_clinics.get(i, 0))}" for i in w_nums]
                wh_parts = [f"W{i}:{st.weekly_hours.get(str(i), st.weekly_hours.get(i, 0.0)):.1f}h" for i in w_nums]
                self.asst_tree.insert(
                    "",
                    "end",
                    iid=name,
                    values=(
                        name,
                        status_txt,
                        st.total_clinics,
                        f"{st.total_hours:.1f}h",
                        f"{' '.join(wc_parts)} (目標{a.weekly_target_clinics})",
                        f"{' '.join(wh_parts)} (限{a.weekly_max_hours:.0f}h)",
                        st.evening_count,
                        st.high_load_count,
                        st.leave_count,
                    ),
                )

        # Auto-select first active assistant
        children = self.asst_tree.get_children()
        if children:
            self.asst_tree.selection_set(children[0])
            self._populate_shifts_for(children[0])

    def _on_assistant_selected(self, _event: Optional[tk.Event] = None) -> None:
        sel = self.asst_tree.selection()
        if sel:
            self._populate_shifts_for(sel[0])

    def _populate_shifts_for(self, name: str) -> None:
        result = self.get_result()
        state = self.get_state()
        for item in self.shift_tree.get_children():
            self.shift_tree.delete(item)

        asst = state.assistants.get(name)
        st = result.assistant_stats.get(name) if result else None
        if st is None or not st.shifts:
            self.asst_detail_lbl.configure(text=f"📋 {name} 逐診時間軸（目前無排班資料）")
            return

        self.asst_detail_lbl.configure(
            text=f"📋 {name} 逐診時間軸（共 {st.total_clinics} 診 / {st.total_hours:.1f} 小時｜單日上限 {asst.daily_max_hours if asst else 9.0:.1f}h）"
        )
        sorted_shifts = sorted(st.shifts, key=lambda s: (s.get("date", ""), hhmm_to_min(s.get("start_time", "00:00"))))
        prev_date = ""
        prev_end = -1
        for sh in sorted_shifts:
            d = sh.get("date", "")
            p = sh.get("period", "")
            s_t = sh.get("start_time", "00:00")
            e_t = sh.get("end_time", "00:00")
            s_min = hhmm_to_min(s_t)
            e_min = hhmm_to_min(e_t)
            hrs = (e_min - s_min) / 60.0
            tags = []
            if sh.get("handoff_note"):
                tags.append(f"⚡ {sh['handoff_note']}")
            elif d == prev_date and prev_end == s_min:
                tags.append(f"⚡ {s_t} 接班")
            if sh.get("is_locked") or sh.get("locked"):
                tags.append("🔒鎖定")
            if sh.get("is_high_load"):
                tags.append("🔥高負荷")
            if sh.get("note"):
                tags.append(str(sh["note"]))

            self.shift_tree.insert(
                "",
                "end",
                values=(
                    format_short_date(d),
                    PERIOD_LABELS.get(p, p),
                    sh.get("target_label", sh.get("task_id", "")),
                    f"{s_t}–{e_t}",
                    f"{hrs:.1f}h",
                    " ｜ ".join(tags) if tags else "一般班",
                ),
            )
            prev_date = d
            prev_end = e_min

    # ------------------------------------------------------------------
    # Subview 3: Last Re-solve Diff
    # ------------------------------------------------------------------
    def _build_diff_view(self) -> None:
        card = tk.Frame(self.diff_frame, bg=COLORS["surface"], padx=12, pady=10, highlightbackground=COLORS["border"], highlightthickness=1)
        card.pack(fill="both", expand=True)

        self.diff_summary_lbl = tk.Label(
            card,
            text="尚未有兩次以上的排班紀錄，重新排班後將自動比對異動門診與缺口變化。",
            bg=COLORS["primary_soft"],
            fg=COLORS["primary"],
            font=FONTS["body_bold"],
            padx=10,
            pady=8,
            anchor="w",
        )
        self.diff_summary_lbl.pack(fill="x", pady=(0, 8))

        cols = ("date", "period", "target", "change", "removed", "added", "old_gap", "new_gap")
        self.diff_tree = ttk.Treeview(card, columns=cols, show="headings", height=12)
        for col, text, w in [
            ("date", "日期", 105),
            ("period", "診段", 60),
            ("target", "門診 / 角色", 130),
            ("change", "異動類型", 95),
            ("removed", "移除人員", 130),
            ("added", "新補人員", 130),
            ("old_gap", "原本缺口", 150),
            ("new_gap", "重算後缺口", 150),
        ]:
            self.diff_tree.heading(col, text=text)
            self.diff_tree.column(col, width=w, anchor="center" if col in ("date", "period", "change") else "w")

        sc = ttk.Scrollbar(card, orient="vertical", command=self.diff_tree.yview)
        self.diff_tree.configure(yscrollcommand=sc.set)
        self.diff_tree.pack(fill="both", expand=True)
        sc.place(relx=1.0, rely=0.0, relheight=1.0, anchor="ne")

        # Bottom summary boxes for new & resolved gaps
        bot = tk.Frame(card, bg=COLORS["surface"], pady=8)
        bot.pack(fill="x")
        bot.grid_columnconfigure(0, weight=1)
        bot.grid_columnconfigure(1, weight=1)

        f_new = tk.LabelFrame(bot, text=" 🆕 新增缺口 ", bg=COLORS["danger_soft"], fg=COLORS["danger"], font=FONTS["small_bold"], padx=8, pady=6)
        f_new.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.new_gaps_lbl = tk.Label(f_new, text="無", bg=COLORS["danger_soft"], fg=COLORS["danger"], font=FONTS["small"], justify="left", anchor="w", wraplength=520)
        self.new_gaps_lbl.pack(fill="x")

        f_res = tk.LabelFrame(bot, text=" ✅ 已解決缺口 ", bg=COLORS["success_soft"], fg=COLORS["success"], font=FONTS["small_bold"], padx=8, pady=6)
        f_res.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.resolved_gaps_lbl = tk.Label(f_res, text="無", bg=COLORS["success_soft"], fg=COLORS["success"], font=FONTS["small"], justify="left", anchor="w", wraplength=520)
        self.resolved_gaps_lbl.pack(fill="x")

    def _render_diff_view(self) -> None:
        result = self.get_result()
        for item in self.diff_tree.get_children():
            self.diff_tree.delete(item)

        if result is None or result.diff is None:
            self.diff_pill.configure(text="尚無重算差異", bg="#E2E8F0", fg=COLORS["text_muted"])
            self.diff_summary_lbl.configure(text="尚未有兩次以上的排班紀錄，請在請假或修改規則後按「⚡ 自動排班」以檢視差異。")
            self.new_gaps_lbl.configure(text="無")
            self.resolved_gaps_lbl.configure(text="無")
            return

        diff = result.diff
        self.diff_pill.configure(
            text=f"上次重算異動：{len(diff.affected_clinics)} 診",
            bg=COLORS["purple_soft"],
            fg=COLORS["purple"],
        )
        self.diff_summary_lbl.configure(text=f"🔄 {diff.summary_text}")

        for entry in diff.affected_clinics:
            self.diff_tree.insert(
                "",
                "end",
                values=(
                    format_short_date(entry.date),
                    PERIOD_LABELS.get(entry.period, entry.period),
                    entry.target_label,
                    entry.change_type,
                    "、".join(entry.removed) or "—",
                    "、".join(entry.added) or "—",
                    entry.old_gap or "完整",
                    entry.new_gap or "完整",
                ),
            )

        self.new_gaps_lbl.configure(text="\n".join(f"• {x}" for x in diff.new_gaps) if diff.new_gaps else "無新增缺口")
        self.resolved_gaps_lbl.configure(text="\n".join(f"• {x}" for x in diff.resolved_gaps) if diff.resolved_gaps else "無")

    # ------------------------------------------------------------------
    # Public refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._render_weekly_matrix()
        self._render_assistant_view()
        self._render_diff_view()
