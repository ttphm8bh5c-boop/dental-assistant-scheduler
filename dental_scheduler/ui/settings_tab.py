"""Tab 4: Rules & Personnel Settings (醫師規則 / 助理名單與資格 / 值日生與櫃台)."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Callable

from dental_scheduler.models import (
    AppState,
    Assistant,
    DEFAULT_PERIOD_TIMES,
    PERIODS,
    PERIOD_LABELS,
    apply_doctor_rule_to_clinics,
    hhmm_to_min,
)
from .theme import (
    COLORS,
    FONTS,
    ResponsiveScaleManager,
    ScrollableFrame,
    get_doctor_style,
    get_scale_manager,
    make_pill,
)


ROLE_STATUS_LABELS = {
    "unset": "未設定",
    "disabled": "不需要",
    "enabled": "需要",
}
LABEL_TO_ROLE_STATUS = {v: k for k, v in ROLE_STATUS_LABELS.items()}


class SettingsTab(tk.Frame):
    """Configuration console for doctors, assistants, and counter/duty role rules."""

    def __init__(
        self,
        parent: tk.Misc,
        get_state: Callable[[], AppState],
        on_state_changed: Callable[[bool], None],
    ):
        super().__init__(parent, bg=COLORS["bg"])
        self.get_state = get_state
        self.on_state_changed = on_state_changed

        self._doc_widgets: dict[str, dict] = {}
        self._role_widgets: dict[str, dict] = {}
        self._selected_asst_name: str = ""

        self._build_ui()

        mgr = get_scale_manager(self)
        if mgr is not None:
            mgr.register_listener(self.apply_scale)
            self.apply_scale(mgr)

    def apply_scale(self, mgr: ResponsiveScaleManager) -> None:
        self.asst_left_panel.configure(width=mgr.px(350, minimum=280))
        for col, base_w in [("name", 82), ("active", 56), ("indep", 54), ("target", 112)]:
            self.asst_list_tree.column(col, width=mgr.px(base_w, minimum=44))

    def _build_ui(self) -> None:
        self.sub_nb = ttk.Notebook(self)
        self.sub_nb.pack(fill="both", expand=True, padx=10, pady=8)

        self.doc_tab = tk.Frame(self.sub_nb, bg=COLORS["bg"])
        self.asst_tab = tk.Frame(self.sub_nb, bg=COLORS["bg"])
        self.role_tab = tk.Frame(self.sub_nb, bg=COLORS["bg"])

        self.sub_nb.add(self.doc_tab, text="  🩺 醫師規則  ")
        self.sub_nb.add(self.asst_tab, text="  👩‍⚕️ 助理名單與資格  ")
        self.sub_nb.add(self.role_tab, text="  🧾 值日生與櫃台  ")

        self._build_doctors_subtab()
        self._build_assistants_subtab()
        self._build_roles_subtab()

    # ------------------------------------------------------------------
    # Sub-tab 1: Doctor Rules
    # ------------------------------------------------------------------
    def _build_doctors_subtab(self) -> None:
        top = tk.Frame(self.doc_tab, bg=COLORS["surface"], padx=12, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        top.pack(fill="x", padx=8, pady=(8, 6))

        tk.Label(
            top,
            text="🩺 各醫師人力需求、指定／偏好名單與預設門診時段",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        ).pack(side="left")

        self.confirm_formal_btn = ttk.Button(
            top,
            text="✅ 確認正式規則（移除試排標記）",
            style="Success.TButton",
            command=self._confirm_formal_rules,
        )
        self.confirm_formal_btn.pack(side="right", padx=(6, 0))
        ttk.Button(top, text="💾 儲存全部醫師規則並套用", style="Primary.TButton", command=self._save_all_doctor_rules).pack(side="right")

        self.doc_scroll = ScrollableFrame(self.doc_tab, bg=COLORS["bg"])
        self.doc_scroll.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def _render_doctors_subtab(self) -> None:
        state = self.get_state()
        for w in self.doc_scroll.inner.winfo_children():
            w.destroy()
        self._doc_widgets.clear()

        for code, rule in state.doctor_rules.items():
            st = get_doctor_style(code)
            card = tk.Frame(
                self.doc_scroll.inner,
                bg=COLORS["surface"],
                padx=12,
                pady=10,
                highlightbackground=st["accent"],
                highlightthickness=1,
            )
            card.pack(fill="x", pady=5)

            hdr = tk.Frame(card, bg=COLORS["surface"])
            hdr.pack(fill="x", pady=(0, 6))
            make_pill(hdr, f"{code} {rule.name}", st["solid_bg"], st["solid_fg"], font=FONTS["body_bold"], padx=10, pady=2).pack(side="left")

            ttk.Button(
                hdr,
                text="儲存並套用到既有門診",
                command=lambda c=code: self._save_single_doctor_rule(c),
            ).pack(side="right")

            row1 = tk.Frame(card, bg=COLORS["surface"])
            row1.pack(fill="x", pady=3)

            v_min = tk.IntVar(value=rule.min_staff)
            v_des = tk.IntVar(value=rule.desired_staff)
            v_ind = tk.IntVar(value=rule.min_independent)
            v_dmin = tk.IntVar(value=rule.designated_min_count)

            for lbl, var in [
                ("最低人數：", v_min),
                ("理想人數：", v_des),
                ("最低獨立跟診：", v_ind),
                ("指定助理最低：", v_dmin),
            ]:
                tk.Label(row1, text=lbl, bg=COLORS["surface"], font=FONTS["small_bold"]).pack(side="left")
                ttk.Spinbox(row1, from_=0, to=8, textvariable=var, width=5).pack(side="left", padx=(2, 12))

            row2 = tk.Frame(card, bg=COLORS["surface"])
            row2.pack(fill="x", pady=3)
            v_desig_list = tk.StringVar(value=", ".join(rule.designated_candidates))
            v_pref_list = tk.StringVar(value=", ".join(rule.preferred_assistants))

            tk.Label(row2, text="指定名單(逗號分隔)：", bg=COLORS["surface"], font=FONTS["small_bold"]).pack(side="left")
            ttk.Entry(row2, textvariable=v_desig_list, width=28).pack(side="left", padx=(2, 14))
            tk.Label(row2, text="優先偏好名單：", bg=COLORS["surface"], font=FONTS["small_bold"]).pack(side="left")
            ttk.Entry(row2, textvariable=v_pref_list, width=30).pack(side="left", padx=2)

            row3 = tk.Frame(card, bg=COLORS["surface"])
            row3.pack(fill="x", pady=(4, 0))
            tk.Label(row3, text="預設時段：", bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["small_bold"]).pack(side="left", padx=(0, 6))
            time_vars: dict[str, tuple[tk.StringVar, tk.StringVar]] = {}
            for p in PERIODS:
                tpair = rule.default_times.get(p, list(DEFAULT_PERIOD_TIMES[p]))
                vs = tk.StringVar(value=tpair[0])
                ve = tk.StringVar(value=tpair[1])
                time_vars[p] = (vs, ve)
                tk.Label(row3, text=f"{PERIOD_LABELS[p]}", bg=COLORS["surface"], font=FONTS["small"]).pack(side="left")
                ttk.Entry(row3, textvariable=vs, width=6).pack(side="left", padx=(2, 1))
                tk.Label(row3, text="–", bg=COLORS["surface"]).pack(side="left")
                ttk.Entry(row3, textvariable=ve, width=6).pack(side="left", padx=(1, 10))

            self._doc_widgets[code] = {
                "min": v_min,
                "des": v_des,
                "ind": v_ind,
                "dmin": v_dmin,
                "desig": v_desig_list,
                "pref": v_pref_list,
                "times": time_vars,
            }

    def _apply_doc_form(self, code: str) -> bool:
        state = self.get_state()
        rule = state.doctor_rules.get(code)
        w = self._doc_widgets.get(code)
        if rule is None or w is None:
            return False

        new_times: dict[str, list[str]] = {}
        for p, (vs, ve) in w["times"].items():
            s, e = vs.get().strip(), ve.get().strip()
            try:
                if hhmm_to_min(e) <= hhmm_to_min(s):
                    raise ValueError(f"{code} {PERIOD_LABELS[p]} 結束時間須晚於開始時間")
            except Exception as exc:
                messagebox.showerror("時間設定錯誤", str(exc), parent=self)
                return False
            new_times[p] = [s, e]

        rule.min_staff = int(w["min"].get())
        rule.desired_staff = int(w["des"].get())
        rule.min_independent = int(w["ind"].get())
        rule.designated_min_count = int(w["dmin"].get())
        rule.designated_candidates = [x.strip() for x in w["desig"].get().split(",") if x.strip()]
        rule.preferred_assistants = [x.strip() for x in w["pref"].get().split(",") if x.strip()]
        rule.default_times = new_times
        apply_doctor_rule_to_clinics(state, code)
        return True

    def _save_single_doctor_rule(self, code: str) -> None:
        if self._apply_doc_form(code):
            self.on_state_changed(False)
            messagebox.showinfo("已儲存", f"已儲存 {code} 醫師規則並套用到既有門診（保留個別自訂門診）。", parent=self)

    def _save_all_doctor_rules(self) -> None:
        for code in list(self._doc_widgets.keys()):
            if not self._apply_doc_form(code):
                return
        self.on_state_changed(False)
        messagebox.showinfo("已儲存", "已儲存所有醫師規則並套用。", parent=self)

    def _confirm_formal_rules(self) -> None:
        state = self.get_state()
        state.is_demo_data = False
        for a in state.assistants.values():
            a.is_demo_profile = False
        self.on_state_changed(False)
        messagebox.showinfo("已確認正式規則", "已清除「試排資料」標記，目前設定將作為正式排班規則使用。", parent=self)

    # ------------------------------------------------------------------
    # Sub-tab 2: Assistants Roster & Qualifications
    # ------------------------------------------------------------------
    def _build_assistants_subtab(self) -> None:
        wrap = tk.Frame(self.asst_tab, bg=COLORS["bg"], padx=8, pady=8)
        wrap.pack(fill="both", expand=True)

        self.asst_left_panel = tk.Frame(wrap, bg=COLORS["surface"], padx=10, pady=10, width=360, highlightbackground=COLORS["border"], highlightthickness=1)
        self.asst_left_panel.pack(side="left", fill="y", padx=(0, 8))
        self.asst_left_panel.pack_propagate(False)
        left = self.asst_left_panel

        lhdr = tk.Frame(left, bg=COLORS["surface"])
        lhdr.pack(fill="x", pady=(0, 6))
        tk.Label(lhdr, text="助理名單（含停用人員）", bg=COLORS["surface"], font=FONTS["section"]).pack(side="left")
        ttk.Button(lhdr, text="➕ 新增助理", style="Primary.TButton", command=self._add_assistant).pack(side="right")

        cols = ("name", "active", "indep", "target")
        self.asst_list_tree = ttk.Treeview(left, columns=cols, show="headings", height=16)
        for col, text, w in [
            ("name", "姓名", 85),
            ("active", "狀態", 58),
            ("indep", "獨立", 55),
            ("target", "週目標/上限", 115),
        ]:
            self.asst_list_tree.heading(col, text=text)
            self.asst_list_tree.column(col, width=w, anchor="center")
        self.asst_list_tree.pack(fill="both", expand=True)
        self.asst_list_tree.bind("<<TreeviewSelect>>", self._on_asst_row_selected)

        # Right edit form
        right = tk.Frame(wrap, bg=COLORS["surface"], padx=16, pady=14, highlightbackground=COLORS["border"], highlightthickness=1)
        right.pack(side="left", fill="both", expand=True)

        self.asst_form_title = tk.Label(right, text="助理詳細資格與工時設定", bg=COLORS["surface"], font=FONTS["subtitle"])
        self.asst_form_title.pack(anchor="w", pady=(0, 10))

        self.a_active_var = tk.BooleanVar(value=True)
        self.a_indep_var = tk.BooleanVar(value=True)
        self.a_counter_var = tk.BooleanVar(value=True)
        self.a_duty_var = tk.BooleanVar(value=True)
        self.a_target_var = tk.IntVar(value=12)
        self.a_daily_var = tk.DoubleVar(value=9.0)
        self.a_weekly_var = tk.DoubleVar(value=40.0)
        self.a_doc_vars: dict[str, tk.BooleanVar] = {}

        flags = tk.Frame(right, bg=COLORS["surface"])
        flags.pack(fill="x", pady=4)
        tk.Checkbutton(flags, text="✅ 在職啟用（列入排班）", variable=self.a_active_var, bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left", padx=(0, 16))
        tk.Checkbutton(flags, text="⭐ 可獨立跟診", variable=self.a_indep_var, bg=COLORS["surface"], font=FONTS["body_bold"]).pack(side="left", padx=(0, 16))
        tk.Checkbutton(flags, text="🖥️ 可站櫃台", variable=self.a_counter_var, bg=COLORS["surface"], font=FONTS["body"]).pack(side="left", padx=(0, 16))
        tk.Checkbutton(flags, text="🧹 可當值日生", variable=self.a_duty_var, bg=COLORS["surface"], font=FONTS["body"]).pack(side="left")

        tk.Label(right, text="可跟診醫師資格：", bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["section"]).pack(anchor="w", pady=(14, 6))
        self.a_docs_frame = tk.Frame(right, bg=COLORS["surface"])
        self.a_docs_frame.pack(fill="x", pady=(0, 14))

        tk.Label(right, text="診數目標與工時上限：", bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["section"]).pack(anchor="w", pady=(6, 6))
        num_row = tk.Frame(right, bg=COLORS["surface"])
        num_row.pack(fill="x", pady=4)

        for lbl, var, lo, hi, inc in [
            ("每週目標診數：", self.a_target_var, 0, 21, 1),
            ("單日最高工時 (h)：", self.a_daily_var, 3.0, 15.0, 0.5),
            ("每週最高工時 (h)：", self.a_weekly_var, 6.0, 60.0, 1.0),
        ]:
            f = tk.Frame(num_row, bg=COLORS["surface"])
            f.pack(side="left", padx=(0, 20))
            tk.Label(f, text=lbl, bg=COLORS["surface"], font=FONTS["small_bold"]).pack(anchor="w")
            ttk.Spinbox(f, from_=lo, to=hi, increment=inc, textvariable=var, width=8).pack(anchor="w", pady=(3, 0))

        act_row = tk.Frame(right, bg=COLORS["surface"], pady=18)
        act_row.pack(fill="x")
        ttk.Button(act_row, text="💾 儲存此助理設定", style="Primary.TButton", command=self._save_selected_assistant).pack(side="left", padx=(0, 8))
        ttk.Button(act_row, text="⚡ 儲存並重算班表", style="Success.TButton", command=lambda: self._save_selected_assistant(resolve=True)).pack(side="left")

    def _render_assistants_subtab(self) -> None:
        state = self.get_state()

        # Rebuild doctor qualification checkboxes
        for w in self.a_docs_frame.winfo_children():
            w.destroy()
        self.a_doc_vars.clear()
        for code, rule in state.doctor_rules.items():
            st = get_doctor_style(code)
            var = tk.BooleanVar(value=True)
            self.a_doc_vars[code] = var
            pill = tk.Frame(self.a_docs_frame, bg=st["solid_bg"], padx=8, pady=3)
            pill.pack(side="left", padx=(0, 8))
            tk.Checkbutton(
                pill,
                text=f"{code} {rule.name}",
                variable=var,
                bg=st["solid_bg"],
                activebackground=st["solid_bg"],
                fg=st["solid_fg"],
                activeforeground=st["solid_fg"],
                selectcolor="#FFFFFF" if code == "P" else "#0F172A",
                font=FONTS["small_bold"],
            ).pack(side="left")

        for item in self.asst_list_tree.get_children():
            self.asst_list_tree.delete(item)
        for name, a in state.assistants.items():
            self.asst_list_tree.insert(
                "",
                "end",
                iid=name,
                values=(
                    name,
                    "在職" if a.active else "停用",
                    "獨立" if a.is_independent else "實習",
                    f"{a.weekly_target_clinics}診 / {a.weekly_max_hours:.0f}h",
                ),
            )

        names = list(state.assistants.keys())
        if names:
            if self._selected_asst_name not in state.assistants:
                self._selected_asst_name = names[0]
            self.asst_list_tree.selection_set(self._selected_asst_name)
            self._load_assistant_into_form(self._selected_asst_name)

    def _on_asst_row_selected(self, _event=None) -> None:
        sel = self.asst_list_tree.selection()
        if sel:
            self._selected_asst_name = sel[0]
            self._load_assistant_into_form(sel[0])

    def _load_assistant_into_form(self, name: str) -> None:
        state = self.get_state()
        a = state.assistants.get(name)
        if a is None:
            return
        self.asst_form_title.configure(text=f"👩‍⚕️ {a.name} — 資格與工時設定" + ("（試排預設）" if a.is_demo_profile else ""))
        self.a_active_var.set(a.active)
        self.a_indep_var.set(a.is_independent)
        self.a_counter_var.set(a.can_counter)
        self.a_duty_var.set(a.can_duty)
        self.a_target_var.set(a.weekly_target_clinics)
        self.a_daily_var.set(a.daily_max_hours)
        self.a_weekly_var.set(a.weekly_max_hours)
        for code, var in self.a_doc_vars.items():
            var.set(code in a.qualified_doctors)

    def _save_selected_assistant(self, resolve: bool = False) -> None:
        state = self.get_state()
        a = state.assistants.get(self._selected_asst_name)
        if a is None:
            return
        a.active = bool(self.a_active_var.get())
        a.is_independent = bool(self.a_indep_var.get())
        a.can_counter = bool(self.a_counter_var.get())
        a.can_duty = bool(self.a_duty_var.get())
        a.weekly_target_clinics = int(self.a_target_var.get())
        a.daily_max_hours = float(self.a_daily_var.get())
        a.weekly_max_hours = float(self.a_weekly_var.get())
        a.qualified_doctors = [code for code, v in self.a_doc_vars.items() if v.get()]
        a.is_demo_profile = False
        self.on_state_changed(resolve)

    def _add_assistant(self) -> None:
        state = self.get_state()
        name = simpledialog.askstring("新增助理", "請輸入新助理姓名（英文或中文）：", parent=self)
        if not name:
            return
        name = name.strip()
        if not name:
            return
        if name in state.assistants:
            messagebox.showwarning("姓名重複", f"助理 {name} 已存在。", parent=self)
            return
        state.assistants[name] = Assistant(
            name=name,
            active=True,
            qualified_doctors=list(state.doctor_rules.keys()),
            is_independent=True,
            can_counter=True,
            can_duty=True,
            weekly_target_clinics=12,
            daily_max_hours=9.0,
            weekly_max_hours=40.0,
            leave_locked=False,
            is_demo_profile=False,
        )
        self._selected_asst_name = name
        self.on_state_changed(False)

    # ------------------------------------------------------------------
    # Sub-tab 3: Counter & Duty Role Rules
    # ------------------------------------------------------------------
    def _build_roles_subtab(self) -> None:
        outer = tk.Frame(self.role_tab, bg=COLORS["bg"], padx=10, pady=10)
        outer.pack(fill="both", expand=True)

        hdr = tk.Frame(outer, bg=COLORS["surface"], padx=12, pady=10, highlightbackground=COLORS["border"], highlightthickness=1)
        hdr.pack(fill="x", pady=(0, 8))
        tk.Label(
            hdr,
            text="🧾 值日生與櫃台規則（預設皆為「未設定」，啟用為「需要」後才會納入自動排班與缺口檢核）",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        ).pack(side="left")

        ttk.Button(hdr, text="⚡ 儲存並重算班表", style="Success.TButton", command=lambda: self._save_role_rules(True)).pack(side="right", padx=(6, 0))
        ttk.Button(hdr, text="💾 儲存職務規則", style="Primary.TButton", command=lambda: self._save_role_rules(False)).pack(side="right")

        self.role_grid_card = tk.Frame(outer, bg=COLORS["surface"], padx=14, pady=12, highlightbackground=COLORS["border"], highlightthickness=1)
        self.role_grid_card.pack(fill="both", expand=True)

    def _render_roles_subtab(self) -> None:
        state = self.get_state()
        for w in self.role_grid_card.winfo_children():
            w.destroy()
        self._role_widgets.clear()

        headers = ["診段", "職務類型", "啟用狀態", "每診需求人數", "可與跟診同時兼任", "開始時間", "結束時間"]
        for c_idx, h in enumerate(headers):
            tk.Label(
                self.role_grid_card,
                text=h,
                bg="#EEF2F6",
                fg=COLORS["text"],
                font=FONTS["body_bold"],
                padx=10,
                pady=6,
            ).grid(row=0, column=c_idx, sticky="ew", padx=2, pady=(0, 6))
            self.role_grid_card.grid_columnconfigure(c_idx, weight=1)

        row_idx = 1
        for p in PERIODS:
            for rt, zh in [("counter", "櫃台"), ("duty", "值日生")]:
                key = f"{p}_{rt}"
                rule = state.role_rules.get(key)
                if rule is None:
                    continue

                v_status = tk.StringVar(value=ROLE_STATUS_LABELS.get(rule.status, "未設定"))
                v_cnt = tk.IntVar(value=rule.required_count)
                v_conc = tk.BooleanVar(value=rule.allow_concurrent_chairside)
                v_start = tk.StringVar(value=rule.start_time)
                v_end = tk.StringVar(value=rule.end_time)

                tk.Label(self.role_grid_card, text=f"{PERIOD_LABELS[p]} ({p})", bg=COLORS["surface"], font=FONTS["body_bold"]).grid(row=row_idx, column=0, pady=6)
                make_pill(
                    self.role_grid_card,
                    zh,
                    COLORS["primary_soft"] if rt == "counter" else COLORS["purple_soft"],
                    COLORS["primary"] if rt == "counter" else COLORS["purple"],
                ).grid(row=row_idx, column=1, pady=6)

                ttk.Combobox(
                    self.role_grid_card,
                    textvariable=v_status,
                    values=["未設定", "不需要", "需要"],
                    state="readonly",
                    width=10,
                ).grid(row=row_idx, column=2, pady=6)

                ttk.Spinbox(self.role_grid_card, from_=1, to=4, textvariable=v_cnt, width=6).grid(row=row_idx, column=3, pady=6)
                tk.Checkbutton(
                    self.role_grid_card,
                    text="允許兼任",
                    variable=v_conc,
                    bg=COLORS["surface"],
                    activebackground=COLORS["surface"],
                ).grid(row=row_idx, column=4, pady=6)
                ttk.Entry(self.role_grid_card, textvariable=v_start, width=8).grid(row=row_idx, column=5, pady=6)
                ttk.Entry(self.role_grid_card, textvariable=v_end, width=8).grid(row=row_idx, column=6, pady=6)

                self._role_widgets[key] = {
                    "status": v_status,
                    "cnt": v_cnt,
                    "conc": v_conc,
                    "start": v_start,
                    "end": v_end,
                }
                row_idx += 1

    def _save_role_rules(self, resolve: bool) -> None:
        state = self.get_state()
        for key, w in self._role_widgets.items():
            rule = state.role_rules.get(key)
            if rule is None:
                continue
            s, e = w["start"].get().strip(), w["end"].get().strip()
            try:
                if hhmm_to_min(e) <= hhmm_to_min(s):
                    raise ValueError(f"{key} 結束時間需晚於開始時間")
            except Exception as exc:
                messagebox.showerror("時間錯誤", str(exc), parent=self)
                return
            rule.status = LABEL_TO_ROLE_STATUS.get(w["status"].get(), "unset")
            rule.required_count = int(w["cnt"].get())
            rule.allow_concurrent_chairside = bool(w["conc"].get())
            rule.start_time = s
            rule.end_time = e

        self.on_state_changed(resolve)
        if not resolve:
            messagebox.showinfo("已儲存", "已儲存值日生與櫃台設定。", parent=self)

    # ------------------------------------------------------------------
    # Public Refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._render_doctors_subtab()
        self._render_assistants_subtab()
        self._render_roles_subtab()
