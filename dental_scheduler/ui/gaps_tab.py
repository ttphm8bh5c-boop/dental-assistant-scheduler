"""Tab 3: Boss's Gap & Overtime Coordination Console (鎖定衝突 + 最佳情形缺口 + 備選加班人一鍵協調)."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional

from dental_scheduler.models import AppState, PERIOD_LABELS, hhmm_to_min, intervals_overlap
from dental_scheduler.solver import BackupCandidate, GapRecord, LockConflict, ScheduleResult
from .theme import (
    COLORS,
    FONTS,
    ResponsiveScaleManager,
    ScrollableFrame,
    TIER_COLORS,
    format_short_date,
    get_scale_manager,
    make_pill,
)


class GapsTab(tk.Frame):
    """Boss-focused tab for resolving lock conflicts and coordinating overtime/leave overrides for gaps."""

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

        self._conflict_map: dict[str, LockConflict] = {}
        self._gap_map: dict[str, GapRecord] = {}
        self._build_ui()

        mgr = get_scale_manager(self)
        if mgr is not None:
            mgr.register_listener(self.apply_scale)
            self.apply_scale(mgr)

    def apply_scale(self, mgr: ResponsiveScaleManager) -> None:
        self.selected_gap_banner.configure(wraplength=mgr.px(400, minimum=260))
        for col, base_w in [
            ("date", 100),
            ("period", 58),
            ("target", 135),
            ("assistant", 86),
            ("reason", 480),
        ]:
            self.conflict_tree.column(col, width=mgr.px(base_w, minimum=48))
        for col, base_w in [
            ("date", 90),
            ("period", 50),
            ("target", 100),
            ("time", 84),
            ("assigned", 105),
            ("summary", 175),
            ("reason", 180),
        ]:
            self.gap_tree.column(col, width=mgr.px(base_w, minimum=44))

    def _build_ui(self) -> None:
        # ---- KPI Summary Strip ----
        kpi_row = tk.Frame(self, bg=COLORS["bg"])
        kpi_row.pack(fill="x", padx=10, pady=(8, 6))
        for i in range(4):
            kpi_row.grid_columnconfigure(i, weight=1, uniform="kpi")

        self.kpi_complete = self._make_kpi_card(kpi_row, 0, "完整開診數", "—", COLORS["success"])
        self.kpi_gaps = self._make_kpi_card(kpi_row, 1, "尚有缺口項目", "—", COLORS["danger"])
        self.kpi_conflicts = self._make_kpi_card(kpi_row, 2, "鎖定／規則衝突", "—", COLORS["warning"])
        self.kpi_status = self._make_kpi_card(kpi_row, 3, "求解最佳性狀態", "尚未排班", COLORS["primary"])

        # Main vertical paned area: Conflicts (top) + Gaps & Candidates (bottom)
        paned = tk.PanedWindow(self, orient="vertical", bg=COLORS["bg"], sashwidth=6, bd=0)
        paned.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        # ---- Section 1: Lock & Rule Conflicts ----
        conf_card = tk.Frame(paned, bg=COLORS["surface"], padx=10, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        paned.add(conf_card, minsize=145, stretch="never")

        chdr = tk.Frame(conf_card, bg=COLORS["surface"])
        chdr.pack(fill="x", pady=(0, 6))
        tk.Label(chdr, text="⚠️ 鎖定／規則衝突區（衝突鎖定不會強排，可一鍵解除）", bg=COLORS["surface"], fg=COLORS["text"], font=FONTS["section"]).pack(side="left")

        ttk.Button(chdr, text="🔓 解除選取鎖定並重算", style="Danger.TButton", command=self._unlock_selected_conflict).pack(side="right", padx=(6, 0))
        ttk.Button(chdr, text="解除全部衝突鎖定", command=self._unlock_all_conflicts).pack(side="right")

        ccols = ("date", "period", "target", "assistant", "reason")
        self.conflict_tree = ttk.Treeview(conf_card, columns=ccols, show="headings", height=4)
        for col, text, w in [
            ("date", "日期", 105),
            ("period", "診段", 60),
            ("target", "門診 / 職務", 140),
            ("assistant", "鎖定助理", 90),
            ("reason", "衝突原因說明", 520),
        ]:
            self.conflict_tree.heading(col, text=text)
            self.conflict_tree.column(col, width=w, anchor="center" if col in ("date", "period", "assistant") else "w")

        csc = ttk.Scrollbar(conf_card, orient="vertical", command=self.conflict_tree.yview)
        self.conflict_tree.configure(yscrollcommand=csc.set)
        self.conflict_tree.pack(side="left", fill="both", expand=True)
        csc.pack(side="right", fill="y")

        # ---- Section 2: Best-case Gaps + Ranked Backup Candidates ----
        gaps_wrap = tk.Frame(paned, bg=COLORS["bg"])
        paned.add(gaps_wrap, minsize=310, stretch="always")

        h_paned = tk.PanedWindow(gaps_wrap, orient="horizontal", bg=COLORS["bg"], sashwidth=6, bd=0)
        h_paned.pack(fill="both", expand=True)

        # Left: Gaps list
        left_card = tk.Frame(h_paned, bg=COLORS["surface"], padx=10, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        h_paned.add(left_card, minsize=560, stretch="always")

        tk.Label(
            left_card,
            text="🚨 最佳情形下的缺口清單（點選一筆查看右側備選加班／協調人選）",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        ).pack(anchor="w", pady=(0, 6))

        gcols = ("date", "period", "target", "time", "assigned", "summary", "reason")
        self.gap_tree = ttk.Treeview(left_card, columns=gcols, show="headings", height=12)
        for col, text, w in [
            ("date", "日期", 95),
            ("period", "診段", 52),
            ("target", "門診/職務", 105),
            ("time", "時間", 88),
            ("assigned", "目前已排", 110),
            ("summary", "缺口摘要", 180),
            ("reason", "缺口原因", 190),
        ]:
            self.gap_tree.heading(col, text=text)
            self.gap_tree.column(col, width=w, anchor="center" if col in ("date", "period", "time") else "w")

        gsc = ttk.Scrollbar(left_card, orient="vertical", command=self.gap_tree.yview)
        self.gap_tree.configure(yscrollcommand=gsc.set)
        self.gap_tree.pack(side="left", fill="both", expand=True)
        gsc.pack(side="right", fill="y")
        self.gap_tree.bind("<<TreeviewSelect>>", self._on_gap_selected)

        # Right: Backup Candidates coordinator panel
        right_card = tk.Frame(h_paned, bg=COLORS["surface"], padx=10, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        h_paned.add(right_card, minsize=400, stretch="always")

        tk.Label(
            right_card,
            text="🤝 備選加班／協調人選（依建議順位排序）",
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=FONTS["section"],
        ).pack(anchor="w", pady=(0, 4))

        self.selected_gap_banner = tk.Label(
            right_card,
            text="點選左側缺口項目，即可檢視可協調的備選助理名單並一鍵調整重算。",
            bg=COLORS["surface_alt"],
            fg=COLORS["text_muted"],
            font=FONTS["small"],
            padx=8,
            pady=6,
            justify="left",
            anchor="w",
            wraplength=420,
        )
        self.selected_gap_banner.pack(fill="x", pady=(0, 6))

        self.cand_scroll = ScrollableFrame(right_card, bg=COLORS["surface"])
        self.cand_scroll.pack(fill="both", expand=True)

    def _make_kpi_card(self, parent: tk.Frame, col: int, title: str, value: str, accent: str) -> tk.Label:
        card = tk.Frame(parent, bg=COLORS["surface"], padx=12, pady=8, highlightbackground=COLORS["border"], highlightthickness=1)
        card.grid(row=0, column=col, sticky="nsew", padx=4)
        tk.Label(card, text=title, bg=COLORS["surface"], fg=COLORS["text_muted"], font=FONTS["small_bold"]).pack(anchor="w")
        val_lbl = tk.Label(card, text=value, bg=COLORS["surface"], fg=accent, font=FONTS["kpi"])
        val_lbl.pack(anchor="w", pady=(2, 0))
        return val_lbl

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        result = self.get_result()

        for item in self.conflict_tree.get_children():
            self.conflict_tree.delete(item)
        for item in self.gap_tree.get_children():
            self.gap_tree.delete(item)
        for w in self.cand_scroll.inner.winfo_children():
            w.destroy()

        self._conflict_map.clear()
        self._gap_map.clear()

        if result is None:
            self.kpi_complete.configure(text="—")
            self.kpi_gaps.configure(text="—")
            self.kpi_conflicts.configure(text="—")
            self.kpi_status.configure(text="尚未排班", font=FONTS["subtitle"])
            return

        self.kpi_complete.configure(text=f"{result.complete_clinics} / {result.total_clinics}")
        self.kpi_gaps.configure(text=str(len(result.gaps)), fg=COLORS["danger"] if result.gaps else COLORS["success"])
        self.kpi_conflicts.configure(text=str(len(result.conflicts)), fg=COLORS["warning"] if result.conflicts else COLORS["success"])
        self.kpi_status.configure(
            text=result.status_label,
            font=FONTS["section"],
            fg=COLORS["success"] if result.is_proven_optimal else COLORS["warning"],
        )

        for idx, c in enumerate(result.conflicts):
            iid = f"conf_{idx}"
            self._conflict_map[iid] = c
            self.conflict_tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    format_short_date(c.date),
                    PERIOD_LABELS.get(c.period, c.period),
                    c.target_label,
                    c.assistant_name,
                    c.reason,
                ),
            )

        for idx, g in enumerate(result.gaps):
            iid = f"gap_{idx}"
            self._gap_map[iid] = g
            self.gap_tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    format_short_date(g.date),
                    PERIOD_LABELS.get(g.period, g.period),
                    g.target_label,
                    g.time_range,
                    "、".join(g.assigned) if g.assigned else "無",
                    g.summary,
                    g.reason,
                ),
            )

        if result.gaps:
            first_id = "gap_0"
            self.gap_tree.selection_set(first_id)
            self._render_candidates(self._gap_map[first_id])
        else:
            self.selected_gap_banner.configure(
                text="🎉 太棒了！目前在所有規則與休假限制下，所有門診與角色均已完整排滿，無任何缺口！",
                bg=COLORS["success_soft"],
                fg="#065F46",
            )

    def _on_gap_selected(self, _event: Optional[tk.Event] = None) -> None:
        sel = self.gap_tree.selection()
        if sel and sel[0] in self._gap_map:
            self._render_candidates(self._gap_map[sel[0]])

    def _render_candidates(self, gap: GapRecord) -> None:
        for w in self.cand_scroll.inner.winfo_children():
            w.destroy()

        self.selected_gap_banner.configure(
            text=(
                f"📌 {format_short_date(gap.date)} {PERIOD_LABELS.get(gap.period, gap.period)}｜"
                f"{gap.target_label} ({gap.time_range})\n"
                f"缺口：{gap.summary} ｜ 已排：{'、'.join(gap.assigned) or '無'}\n"
                f"原因：{gap.reason}"
            ),
            bg=COLORS["danger_soft"],
            fg="#991B1B",
        )

        if not gap.candidates:
            tk.Label(
                self.cand_scroll.inner,
                text="目前查無符合資格的備選人員，建議檢查助理資格設定或考慮跨院支援／調整門診時間。",
                bg=COLORS["surface"],
                fg=COLORS["text_muted"],
                font=FONTS["body"],
                wraplength=380,
                justify="left",
                pady=16,
            ).pack(anchor="w")
            return

        for cand in gap.candidates:
            tc = TIER_COLORS.get(cand.tier, TIER_COLORS[4])
            card = tk.Frame(
                self.cand_scroll.inner,
                bg=COLORS["surface_alt"],
                highlightbackground=tc["border"],
                highlightthickness=1,
                padx=10,
                pady=8,
            )
            card.pack(fill="x", pady=4)

            top = tk.Frame(card, bg=COLORS["surface_alt"])
            top.pack(fill="x")

            tier_badge = cand.tier_label if cand.tier_label.startswith("Tier") else f"Tier {cand.tier}｜{cand.tier_label}"
            make_pill(top, tier_badge, tc["bg"], tc["fg"]).pack(side="left", padx=(0, 6))
            tk.Label(top, text=cand.assistant_name, bg=COLORS["surface_alt"], fg=COLORS["text"], font=FONTS["subtitle"]).pack(side="left")

            if cand.is_independent:
                make_pill(top, "可獨立", COLORS["success_soft"], "#065F46", font=FONTS["tiny"], padx=5).pack(side="left", padx=4)
            if cand.is_designated:
                make_pill(top, "指定", COLORS["primary_soft"], COLORS["primary"], font=FONTS["tiny"], padx=5).pack(side="left", padx=2)

            tk.Label(
                card,
                text=cand.reason,
                bg=COLORS["surface_alt"],
                fg=COLORS["text_muted"],
                font=FONTS["small"],
                wraplength=390,
                justify="left",
                anchor="w",
            ).pack(fill="x", pady=(4, 6))

            # 1-click Boss coordination button
            btn_row = tk.Frame(card, bg=COLORS["surface_alt"])
            btn_row.pack(fill="x")
            if cand.action_type == "relax_weekly_hours":
                extra = max(1.0, math.ceil(cand.extra_hours_needed or 3.0))
                ttk.Button(
                    btn_row,
                    text=f"⚡ 放寬該員工本週工時 (+{extra:.0f}h) 並重算",
                    style="Success.TButton",
                    command=lambda c=cand, g=gap: self._apply_candidate_action(c, g),
                ).pack(side="left")
            elif cand.action_type == "relax_daily_hours":
                extra = max(1.0, math.ceil(cand.extra_hours_needed or 3.0))
                ttk.Button(
                    btn_row,
                    text=f"⚡ 放寬該員工單日工時 (+{extra:.0f}h) 並重算",
                    style="Success.TButton",
                    command=lambda c=cand, g=gap: self._apply_candidate_action(c, g),
                ).pack(side="left")
            elif cand.action_type == "cancel_leave":
                ttk.Button(
                    btn_row,
                    text="📞 協調取消該時段請假並重算",
                    style="Primary.TButton",
                    command=lambda c=cand, g=gap: self._apply_candidate_action(c, g),
                ).pack(side="left")
            else:
                tk.Label(btn_row, text="💡 建議人工檢視同段班表或開啟跨醫師資格", bg=COLORS["surface_alt"], fg=COLORS["text_subtle"], font=FONTS["tiny"]).pack(side="left")

    # ------------------------------------------------------------------
    # Coordination Actions
    # ------------------------------------------------------------------
    def _unlock_selected_conflict(self) -> None:
        sel = self.conflict_tree.selection()
        if not sel or sel[0] not in self._conflict_map:
            messagebox.showinfo("提示", "請先點選一筆鎖定衝突項目。", parent=self)
            return
        self._remove_lock(self._conflict_map[sel[0]])
        self.on_state_changed(True)

    def _unlock_all_conflicts(self) -> None:
        if not self._conflict_map:
            return
        for conf in self._conflict_map.values():
            self._remove_lock(conf)
        self.on_state_changed(True)

    def _remove_lock(self, conf: LockConflict) -> None:
        state = self.get_state()
        for c in state.clinics:
            if c.id == conf.task_id and conf.assistant_name in c.locked_assistants:
                c.locked_assistants = [n for n in c.locked_assistants if n != conf.assistant_name]
        if conf.task_id in state.role_locks:
            state.role_locks[conf.task_id] = [n for n in state.role_locks[conf.task_id] if n != conf.assistant_name]

    def _apply_candidate_action(self, cand: BackupCandidate, gap: GapRecord) -> None:
        state = self.get_state()
        asst = state.assistants.get(cand.assistant_name)
        if asst is None:
            return

        payload = cand.action_payload or {}
        if cand.action_type == "relax_weekly_hours":
            new_max = payload.get("new_weekly_max_hours")
            if new_max is not None:
                asst.weekly_max_hours = float(new_max)
            else:
                asst.weekly_max_hours += float(max(3.0, math.ceil(cand.extra_hours_needed or 3.0)))
            self.on_state_changed(True)
        elif cand.action_type == "relax_daily_hours":
            new_max = payload.get("new_daily_max_hours")
            if new_max is not None:
                asst.daily_max_hours = float(new_max)
            else:
                asst.daily_max_hours += float(max(3.0, math.ceil(cand.extra_hours_needed or 3.0)))
            self.on_state_changed(True)
        elif cand.action_type == "cancel_leave":
            target_ids = set()
            if payload.get("unavailability_id"):
                target_ids.add(payload["unavailability_id"])
            if payload.get("unavailability_ids"):
                target_ids.update(payload["unavailability_ids"])

            if target_ids:
                state.unavailabilities = [u for u in state.unavailabilities if u.id not in target_ids]
            else:
                # Fallback: remove any leave for this assistant overlapping the gap's date/time
                parts = gap.time_range.replace("–", "-").split("-")
                g_start = hhmm_to_min(parts[0].strip()) if len(parts) == 2 else 0
                g_end = hhmm_to_min(parts[1].strip()) if len(parts) == 2 else 24 * 60
                kept = []
                for u in state.unavailabilities:
                    if u.assistant_name == cand.assistant_name and u.date == gap.date:
                        if intervals_overlap(hhmm_to_min(u.start_time), hhmm_to_min(u.end_time), g_start, g_end):
                            continue
                    kept.append(u)
                state.unavailabilities = kept
            self.on_state_changed(True)
