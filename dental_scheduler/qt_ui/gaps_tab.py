"""Tab 4 (Qt 6): Gaps & Diagnostic Coordinator (Formal Status Banner, Weekly Quota Shortfalls, Clinic Gaps & Overtime Standby)."""

from __future__ import annotations

import datetime as dt
from typing import Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from dental_scheduler.models import (
    AppState,
    PERIODS,
    PERIOD_LABELS,
    add_clinic_session,
    check_result_freshness,
    default_cycle_index_for_state,
    format_cycle_date_range,
    format_doctor_display,
    format_week_date_range,
    hhmm_to_min,
    week_key_for_date,
    week_workdates_mon_sat,
    weeks_in_cycle,
)
from dental_scheduler.solver import (
    GapRecord,
    ScheduleResult,
    compute_gap_shortage_totals,
    compute_schedule_summaries,
    compute_shortfall_totals,
    find_overtime_standby_candidates,
    rebuild_result_after_manual_edits,
)
from .theme import COLORS, TIER_COLORS, clear_layout, format_short_date, show_finalized_locked_info


def _deduplicated_annual_leave_days(alerts: list[dict]) -> int:
    try:
        from dental_scheduler.solver import compute_deduplicated_annual_leave_days
        return int(compute_deduplicated_annual_leave_days(alerts))
    except Exception:
        from dental_scheduler.models import cycle_index_for_date

        wk_direct: dict[tuple[int, str], int] = {}
        wk_daily_by_date: dict[tuple[int, str, str], int] = {}
        cycle_by_cycle: dict[int, int] = {}
        for idx, a in enumerate(alerts or []):
            days = max(0, int(a.get("suggested_annual_leave_days", 0) or 0))
            kind = str(a.get("alert_kind") or "overflow")
            c_raw = a.get("cycle_index")
            if c_raw is not None:
                c_idx = int(c_raw)
            else:
                wk_raw = str(a.get("week_key") or "").strip()
                try:
                    c_idx = cycle_index_for_date(wk_raw) if len(wk_raw) == 10 else 0
                except Exception:
                    c_idx = 0
            if kind == "cycle_shortfall":
                cycle_by_cycle[c_idx] = max(cycle_by_cycle.get(c_idx, 0), days)
            elif kind == "daily_surplus":
                wk = str(a.get("week_key") or a.get("week_label") or f"__wk_{idx}")
                d_key = str(a.get("date") or a.get("date_label") or f"__d_{idx}")
                wk_daily_by_date[(c_idx, wk, d_key)] = max(wk_daily_by_date.get((c_idx, wk, d_key), 0), days)
            else:
                wk = str(a.get("week_key") or a.get("week_label") or f"__wk_{idx}")
                wk_direct[(c_idx, wk)] = max(wk_direct.get((c_idx, wk), 0), days)
        wk_daily_sum: dict[tuple[int, str], int] = {}
        for (c_idx, wk, _d), d in wk_daily_by_date.items():
            wk_daily_sum[(c_idx, wk)] = wk_daily_sum.get((c_idx, wk), 0) + d
        all_cw = set(wk_direct) | set(wk_daily_sum)
        weekly_by_cycle: dict[int, int] = {}
        for cw in all_cw:
            c_idx = cw[0]
            weekly_by_cycle[c_idx] = weekly_by_cycle.get(c_idx, 0) + max(wk_direct.get(cw, 0), wk_daily_sum.get(cw, 0))
        all_cycles = set(weekly_by_cycle) | set(cycle_by_cycle)
        return sum(max(weekly_by_cycle.get(c, 0), cycle_by_cycle.get(c, 0)) for c in all_cycles)


def _format_deduplicated_overflow_notice(alerts: list[dict], raw_notice: str = "") -> str:
    if not alerts:
        return str(raw_notice or "").strip()
    total_sug = _deduplicated_annual_leave_days(alerts)
    try:
        from dental_scheduler.solver import format_deduplicated_overflow_notice
        rebuilt = str(format_deduplicated_overflow_notice(alerts, "") or "").strip()
        if rebuilt:
            if total_sug > 0 and f"{total_sug} 人天" not in rebuilt:
                rebuilt += f"\n（合計建議協調安排約 {total_sug} 人天特休，每 1 天特休可折抵 2 診，依各助理的每週與四週配額）"
            return rebuilt
    except Exception:
        pass
    wk_lines: list[str] = []
    for a in alerts:
        s_txt = str(a.get("summary") or "").strip()
        if not s_txt:
            wk_lbl = a.get("week_label") or a.get("week_key", "")
            docs = a.get("cancelled_doctors") or []
            doc_part = (
                f"（{'、'.join(format_doctor_display(d) for d in docs)}停診 {a.get('cancelled_clinic_count', 0)} 診）"
                if docs
                else ""
            )
            s_txt = (
                f"{wk_lbl}{doc_part}：溢出 {a.get('overflow_over_desired', 0)} 診，"
                f"建議安排 {a.get('suggested_annual_leave_days', 0)} 人天特休"
            )
        wk_lines.append(f"• {s_txt}")
    out = (
        "⚠ 排班協調與特休建議（每 1 天特休可折抵 2 診，依各助理的每週與四週配額）：\n"
        + "\n".join(wk_lines)
    )
    if total_sug > 0:
        out += f"\n（合計建議協調安排約 {total_sug} 人天特休，已扣除同週重複計算，依各助理的每週與四週配額）"
    return out


class GapsTab(QtWidgets.QWidget):
    """Tab 4: Formal Status Banner, Weekly Quota Shortfalls, Clinic Gaps, Ranked Backups & Overtime Simulator."""

    diagnostic_solve_requested = QtCore.Signal()
    locate_gap_clinic_requested = QtCore.Signal(str)

    def __init__(
        self,
        get_state: Callable[[], AppState],
        get_result: Callable[[], Optional[ScheduleResult]],
        on_unlock_conflict: Callable[[str, str, bool], None],
        on_apply_candidate: Callable[[str, dict], None],
        on_solve_requested: Callable[[], None],
        on_locate_gap_clinic: Optional[Callable[[str], object]] = None,
    ):
        super().__init__()
        self.get_state = get_state
        self.get_result = get_result
        self.on_unlock_conflict = on_unlock_conflict
        self.on_apply_candidate = on_apply_candidate
        self.on_solve_requested = on_solve_requested
        self.on_locate_gap_clinic = on_locate_gap_clinic
        self._gaps: list[GapRecord] = []
        self._quota_rows: list[dict] = []
        self._loaded_ym: tuple[int, int] = (0, 0)
        self._focus_week_key: str = ""
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # ---- Scope Indicator & Current-Week Filter Strip ----
        scope_bar = QtWidgets.QFrame()
        scope_bar.setObjectName("Card")
        sb_lay = QtWidgets.QHBoxLayout(scope_bar)
        sb_lay.setContentsMargins(10, 5, 10, 5)
        sb_lay.setSpacing(8)
        self.scope_lbl = QtWidgets.QLabel("目前範圍：—")
        self.scope_lbl.setStyleSheet(f"color:{COLORS['text']}; font-weight:700; font-size:8.8pt; border:none;")
        sb_lay.addWidget(self.scope_lbl, 1)
        self.chk_filter_current_week = QtWidgets.QCheckBox("僅顯示目前查看週次")
        self.chk_filter_current_week.setChecked(False)
        self.chk_filter_current_week.toggled.connect(lambda _c: self.refresh())
        sb_lay.addWidget(self.chk_filter_current_week)
        lay.addWidget(scope_bar)

        # ---- Prominent Formal vs Diagnostic Status Banner ----
        self.formal_banner = QtWidgets.QFrame()
        self.formal_banner.setStyleSheet(
            f"QFrame {{ background:{COLORS['danger_soft']}; border:1px solid {COLORS['danger']}; border-radius:4px; }}"
        )
        fb_lay = QtWidgets.QHBoxLayout(self.formal_banner)
        fb_lay.setContentsMargins(10, 6, 10, 6)
        fb_lay.setSpacing(8)

        self.formal_banner_lbl = QtWidgets.QLabel("")
        self.formal_banner_lbl.setWordWrap(True)
        self.formal_banner_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.formal_banner_lbl.setStyleSheet("color:#991B1B; font-weight:700; border:none; background:transparent;")
        fb_lay.addWidget(self.formal_banner_lbl, 1)

        self.btn_run_diagnostic = QtWidgets.QPushButton("🔍 執行協調診斷試算")
        self.btn_run_diagnostic.setObjectName("DangerBtn")
        self.btn_run_diagnostic.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_run_diagnostic.clicked.connect(self.diagnostic_solve_requested.emit)
        fb_lay.addWidget(self.btn_run_diagnostic)

        self.formal_banner.setVisible(False)
        lay.addWidget(self.formal_banner)

        # ---- Weekly Staffing Overflow / Annual-Leave Suggestion Banner ----
        self.overflow_banner = QtWidgets.QFrame()
        self.overflow_banner.setStyleSheet(
            f"QFrame {{ background:{COLORS['warning_soft']}; border:1px solid {COLORS['warning_border']}; border-radius:4px; }}"
        )
        self.overflow_banner.setMaximumHeight(104)
        ob_lay = QtWidgets.QVBoxLayout(self.overflow_banner)
        ob_lay.setContentsMargins(8, 4, 8, 4)
        ob_lay.setSpacing(0)
        self.overflow_scroll = QtWidgets.QScrollArea()
        self.overflow_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.overflow_scroll.setWidgetResizable(True)
        self.overflow_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.overflow_scroll.setMinimumHeight(44)
        self.overflow_scroll.setMaximumHeight(92)
        self.overflow_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.overflow_scroll.viewport().setStyleSheet("background: transparent;")
        self.overflow_banner_lbl = QtWidgets.QLabel("")
        self.overflow_banner_lbl.setWordWrap(True)
        self.overflow_banner_lbl.setMinimumWidth(0)
        self.overflow_banner_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        self.overflow_banner_lbl.setStyleSheet("color:#92400E; font-weight:700; border:none; background:transparent;")
        self.overflow_scroll.setWidget(self.overflow_banner_lbl)
        ob_lay.addWidget(self.overflow_scroll)
        self.overflow_banner.setVisible(False)
        lay.addWidget(self.overflow_banner)

        # ---- Compact KPI Strip ----
        kpi_row = QtWidgets.QHBoxLayout()
        kpi_row.setSpacing(6)
        self.kpi_labels: dict[str, QtWidgets.QLabel] = {}
        for key, title, col in [
            ("complete", "完整開診數", COLORS["success"]),
            ("gaps", "診次缺口", COLORS["danger"]),
            ("shortfalls", "週目標差額", "#B45309"),
            ("conflicts", "鎖定衝突", COLORS["warning"]),
            ("opt", "求解狀態", COLORS["primary"]),
        ]:
            box = QtWidgets.QFrame()
            box.setObjectName("Card")
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(8, 5, 8, 5)
            bl.setSpacing(1)
            tl = QtWidgets.QLabel(title)
            tl.setObjectName("MutedText")
            tl.setMinimumWidth(0)
            vl = QtWidgets.QLabel("—")
            vl.setMinimumWidth(0)
            vl.setStyleSheet(f"font-size:11pt; font-weight:700; color:{col};")
            bl.addWidget(tl)
            bl.addWidget(vl)
            kpi_row.addWidget(box, 1)
            self.kpi_labels[key] = vl
        lay.addLayout(kpi_row)

        # ---- Sub-navigation ----
        sub_nav = QtWidgets.QFrame()
        sub_nav.setObjectName("Card")
        sn_lay = QtWidgets.QHBoxLayout(sub_nav)
        sn_lay.setContentsMargins(8, 4, 8, 4)
        sn_lay.setSpacing(6)
        self._sub_btns: list[QtWidgets.QPushButton] = []
        for idx, lbl in enumerate([
            "🚨 診次缺口與週目標差額",
            "💪 餘裕與臨時加班（週二植牙）",
        ]):
            b = QtWidgets.QPushButton(lbl)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, i=idx: self.show_subview(i))
            sn_lay.addWidget(b)
            self._sub_btns.append(b)
        sn_lay.addStretch(1)
        self.sub_hint_lbl = QtWidgets.QLabel("試算缺口僅表示目前條件下排不滿；確定缺口為客觀無合格人力。")
        self.sub_hint_lbl.setObjectName("MutedText")
        self.sub_hint_lbl.setMinimumWidth(0)
        self.sub_hint_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        sn_lay.addWidget(self.sub_hint_lbl, 1)
        lay.addWidget(sub_nav)

        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)

        # ---- Subview 0: Clinic Gaps (表 1) + Conflicts + Quota Shortfalls (表 2) ----
        sv0 = QtWidgets.QWidget()
        sv0_lay = QtWidgets.QVBoxLayout(sv0)
        sv0_lay.setContentsMargins(0, 0, 0, 0)
        sv0_lay.setSpacing(6)

        self.v_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)

        # Table 1: Clinic Gap Details + Backup Candidates (top priority: clinics that cannot open without staffing)
        self.gap_h_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)

        self.gap_group = QtWidgets.QGroupBox("🚨 表 1：無法開診／診次缺口明細（優先處理，點選查看右側協調備選人選）")
        g_lay = QtWidgets.QVBoxLayout(self.gap_group)
        g_lay.setContentsMargins(6, 6, 6, 6)
        self.gap_table = QtWidgets.QTableWidget(0, 6)
        self.gap_table.setHorizontalHeaderLabels([
            "日期",
            "時段",
            "醫師",
            "缺人／缺技能",
            "當日休假人員",
            "缺口性質",
        ])
        self.gap_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.gap_table.verticalHeader().setVisible(False)
        self.gap_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.gap_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.gap_table.itemSelectionChanged.connect(self._on_gap_selected)
        self.gap_table.cellDoubleClicked.connect(lambda _r, _c: self._trigger_locate_selected_gap())
        self.gap_table.setMinimumHeight(64)
        g_lay.addWidget(self.gap_table)
        self.gap_h_split.addWidget(self.gap_group)

        bg = QtWidgets.QGroupBox("🤝 備選加班／協調人選（點下方按鈕可直接定位到班表補人）")
        b_lay = QtWidgets.QVBoxLayout(bg)
        b_lay.setContentsMargins(6, 6, 6, 6)
        self.gap_detail_lbl = QtWidgets.QLabel("請先在左側點選一筆缺口項目。")
        self.gap_detail_lbl.setWordWrap(True)
        self.gap_detail_lbl.setStyleSheet(
            f"background:{COLORS['surface_alt']}; padding:6px; border:1px solid {COLORS['border']}; border-radius:4px;"
        )
        b_lay.addWidget(self.gap_detail_lbl)

        self.btn_locate_gap_clinic = QtWidgets.QPushButton("✏️ 定位到班表並補班")
        self.btn_locate_gap_clinic.setObjectName("PrimaryBtn")
        self.btn_locate_gap_clinic.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_locate_gap_clinic.setEnabled(False)
        self.btn_locate_gap_clinic.clicked.connect(self._trigger_locate_selected_gap)
        b_lay.addWidget(self.btn_locate_gap_clinic)

        self.cand_scroll = QtWidgets.QScrollArea()
        self.cand_scroll.setWidgetResizable(True)
        self.cand_scroll.setMinimumHeight(56)
        self.cand_body = QtWidgets.QWidget()
        self.cand_body.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.cand_lay = QtWidgets.QVBoxLayout(self.cand_body)
        self.cand_lay.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.cand_lay.setContentsMargins(4, 4, 4, 4)
        self.cand_lay.setSpacing(6)
        self.cand_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.cand_scroll.setWidget(self.cand_body)
        b_lay.addWidget(self.cand_scroll, 1)
        self.gap_h_split.addWidget(bg)
        self.gap_h_split.setSizes([640, 420])

        self.v_split.addWidget(self.gap_h_split)

        # Conflict Group (shown prominently when conflicts exist, compact otherwise)
        self.conflict_group = QtWidgets.QGroupBox("⚠ 鎖定／規則衝突區（衝突鎖定不會強排，可一鍵解除）")
        c_lay = QtWidgets.QVBoxLayout(self.conflict_group)
        c_lay.setContentsMargins(6, 6, 6, 6)
        c_lay.setSpacing(4)
        cbar = QtWidgets.QHBoxLayout()
        cbar.addStretch(1)
        btn_un_all = QtWidgets.QPushButton("解除全部衝突鎖定並重算")
        btn_un_all.clicked.connect(self._unlock_all)
        btn_un_sel = QtWidgets.QPushButton("🔓 解除選取鎖定並重算")
        btn_un_sel.setObjectName("DangerBtn")
        btn_un_sel.clicked.connect(self._unlock_selected)
        cbar.addWidget(btn_un_all)
        cbar.addWidget(btn_un_sel)
        c_lay.addLayout(cbar)

        self.conflict_table = QtWidgets.QTableWidget(0, 5)
        self.conflict_table.setHorizontalHeaderLabels(["日期", "診段", "門診／職務", "鎖定助理", "衝突原因說明"])
        self.conflict_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.conflict_table.verticalHeader().setVisible(False)
        self.conflict_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.conflict_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.conflict_table.setMinimumHeight(60)
        self.conflict_table.setMaximumHeight(110)
        c_lay.addWidget(self.conflict_table)
        self.v_split.addWidget(self.conflict_group)

        # Table 2: Per-assistant weekly target & shortfall (assistants not yet full -> arrange standby/overtime or leave credit so pay is not deducted)
        self.quota_group = QtWidgets.QGroupBox("📊 表 2：助理週目標差額（未上滿班者—供安排機動支援／加班或折抵，避免扣薪；每週獨立結算）")
        q_lay = QtWidgets.QVBoxLayout(self.quota_group)
        q_lay.setContentsMargins(6, 6, 6, 6)
        q_lay.setSpacing(4)

        qbar = QtWidgets.QHBoxLayout()
        self.chk_only_shortfalls = QtWidgets.QCheckBox("僅顯示尚未補滿／待確認列（已手動補滿者自動隱藏）")
        self.chk_only_shortfalls.setChecked(True)
        self.chk_only_shortfalls.toggled.connect(self._render_quota_table)
        qbar.addWidget(self.chk_only_shortfalls)
        qbar.addStretch(1)
        self.quota_hint_lbl = QtWidgets.QLabel("")
        self.quota_hint_lbl.setObjectName("MutedText")
        qbar.addWidget(self.quota_hint_lbl)
        q_lay.addLayout(qbar)

        self.quota_shortfall_table = QtWidgets.QTableWidget(0, 8)
        self.quota_shortfall_table.setHorizontalHeaderLabels([
            "助理",
            "週次",
            "目標（應排）",
            "實排",
            "特休折抵",
            "國假折抵",
            "差額",
            "摘要",
        ])
        self.quota_shortfall_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Stretch
        )
        self.quota_shortfall_table.verticalHeader().setVisible(False)
        self.quota_shortfall_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.quota_shortfall_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.quota_shortfall_table.setMinimumHeight(145)
        q_lay.addWidget(self.quota_shortfall_table)
        self.v_split.addWidget(self.quota_group)

        self.v_split.setStretchFactor(0, 2)
        self.v_split.setStretchFactor(1, 0)
        self.v_split.setStretchFactor(2, 3)
        self.v_split.setSizes([195, 75, 310])
        sv0_lay.addWidget(self.v_split, 1)
        self.stack.addWidget(sv0)

        # ---- Subview 1: Post-Optimization Headroom & Overtime Standby ----
        sv1 = QtWidgets.QWidget()
        sv1_lay = QtWidgets.QVBoxLayout(sv1)
        sv1_lay.setContentsMargins(0, 0, 0, 0)
        sv1_lay.setSpacing(6)

        self.overtime_summary_lbl = QtWidgets.QLabel("請先執行自動排班查看工時餘裕與臨時加班可支援名單。")
        self.overtime_summary_lbl.setWordWrap(True)
        self.overtime_summary_lbl.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Minimum
        )
        self.overtime_summary_lbl.setStyleSheet(
            f"background:{COLORS['success_soft']}; color:#065F46; padding:6px 10px; "
            f"border:1px solid {COLORS['success']}; border-radius:5px; font-weight:700;"
        )
        sv1_lay.addWidget(self.overtime_summary_lbl)

        sim_card = QtWidgets.QGroupBox("🦷 臨時加班／機動加診試算（查詢 12 診／40h 上限內可支援助理）")
        sim_outer = QtWidgets.QVBoxLayout(sim_card)
        sim_outer.setContentsMargins(8, 6, 8, 6)
        sim_outer.setSpacing(4)

        sim_r1 = QtWidgets.QHBoxLayout()
        sim_r1.setSpacing(6)
        sim_r1.addWidget(QtWidgets.QLabel("日期："))
        self.ot_date_cb = QtWidgets.QComboBox()
        self.ot_date_cb.setMinimumWidth(130)
        self.ot_date_cb.currentIndexChanged.connect(self._on_ot_inputs_changed)
        sim_r1.addWidget(self.ot_date_cb)

        sim_r1.addWidget(QtWidgets.QLabel("診段："))
        self.ot_period_cb = QtWidgets.QComboBox()
        for p in PERIODS:
            self.ot_period_cb.addItem(f"{PERIOD_LABELS[p]} ({p})", p)
        self.ot_period_cb.currentIndexChanged.connect(self._on_ot_doc_or_period_changed)
        sim_r1.addWidget(self.ot_period_cb)

        sim_r1.addWidget(QtWidgets.QLabel("醫師："))
        self.ot_doc_cb = QtWidgets.QComboBox()
        self.ot_doc_cb.currentIndexChanged.connect(self._on_ot_doc_or_period_changed)
        sim_r1.addWidget(self.ot_doc_cb)
        sim_r1.addStretch(1)
        sim_outer.addLayout(sim_r1)

        sim_r2 = QtWidgets.QHBoxLayout()
        sim_r2.setSpacing(6)
        sim_r2.addWidget(QtWidgets.QLabel("時間："))
        self.ot_start_edit = QtWidgets.QLineEdit("09:00")
        self.ot_start_edit.setFixedWidth(60)
        self.ot_end_edit = QtWidgets.QLineEdit("12:00")
        self.ot_end_edit.setFixedWidth(60)
        sim_r2.addWidget(self.ot_start_edit)
        sim_r2.addWidget(QtWidgets.QLabel("–"))
        sim_r2.addWidget(self.ot_end_edit)

        self.ot_hl_cb = QtWidgets.QCheckBox("植牙／高負荷")
        self.ot_hl_cb.setChecked(True)
        sim_r2.addWidget(self.ot_hl_cb)

        btn_eval = QtWidgets.QPushButton("🔍 試算可用助理")
        btn_eval.setObjectName("PrimaryBtn")
        btn_eval.clicked.connect(self._refresh_overtime_table)
        sim_r2.addWidget(btn_eval)

        btn_add_ot = QtWidgets.QPushButton("➕ 加入臨時加班門診並重算")
        btn_add_ot.setObjectName("SuccessBtn")
        btn_add_ot.clicked.connect(self._add_overtime_clinic_and_solve)
        sim_r2.addWidget(btn_add_ot)
        sim_r2.addStretch(1)
        sim_outer.addLayout(sim_r2)
        sv1_lay.addWidget(sim_card)

        self.ot_table = QtWidgets.QTableWidget(0, 7)
        self.ot_table.setHorizontalHeaderLabels([
            "助理",
            "資歷",
            "此時段可否機動",
            "本週已排診／時",
            "本週尚餘未達上限",
            "本週期可再加診",
            "評估與調派建議（嚴守 12 診／40h 上限）",
        ])
        self.ot_table.verticalHeader().setVisible(False)
        self.ot_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.ot_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        sv1_lay.addWidget(self.ot_table, 1)

        self.stack.addWidget(sv1)
        self.show_subview(0)

    def show_subview(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._sub_btns):
            btn.setObjectName("PrimaryBtn" if i == index else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _active_cycle(self, state: AppState) -> int:
        win = self.window()
        if hasattr(win, "get_active_cycle_index"):
            try:
                return max(1, int(win.get_active_cycle_index()))
            except Exception:
                pass
        return default_cycle_index_for_state(state)

    def _populate_ot_selectors(self) -> None:
        state = self.get_state()
        self._loaded_ym = (state.year, state.month)
        c_idx = self._active_cycle(state)
        self._loaded_cycle = c_idx

        self.ot_date_cb.blockSignals(True)
        self.ot_date_cb.clear()
        first_tuesday_idx = 0
        found_tue = False
        for wk in weeks_in_cycle(c_idx):
            for d_str in week_workdates_mon_sat(wk):
                wd = dt.date.fromisoformat(d_str).weekday()
                lbl = format_short_date(d_str)
                idx = self.ot_date_cb.count()
                self.ot_date_cb.addItem(lbl, d_str)
                if wd == 1 and not found_tue:
                    first_tuesday_idx = idx
                    found_tue = True
        self.ot_date_cb.setCurrentIndex(first_tuesday_idx)
        self.ot_date_cb.blockSignals(False)

        self.ot_doc_cb.blockSignals(True)
        self.ot_doc_cb.clear()
        codes = state.active_doctor_codes()
        c_idx = 0
        for i, code in enumerate(codes):
            rule = state.doctor_rules.get(code)
            self.ot_doc_cb.addItem(format_doctor_display(code, rule.name if rule else ""), code)
            if code == "C":
                c_idx = i
        self.ot_doc_cb.setCurrentIndex(c_idx)
        self.ot_doc_cb.blockSignals(False)
        self._sync_ot_times()

    def _sync_ot_times(self) -> None:
        state = self.get_state()
        date_str = self.ot_date_cb.currentData()
        period = self.ot_period_cb.currentData() or "AM"
        code = self.ot_doc_cb.currentData() or "C"
        rule = state.doctor_rules.get(code)
        if rule:
            s_t, e_t = rule.get_period_times(date_str, period)
            self.ot_start_edit.setText(s_t)
            self.ot_end_edit.setText(e_t)

    def _on_ot_doc_or_period_changed(self) -> None:
        self._sync_ot_times()
        self._refresh_overtime_table()

    def _on_ot_inputs_changed(self) -> None:
        self._sync_ot_times()
        self._refresh_overtime_table()

    def _adjacent_states(self) -> list[AppState]:
        win = self.window()
        if hasattr(win, "_adjacent_month_states"):
            try:
                return win._adjacent_month_states()
            except Exception:
                return []
        return []

    def set_focus_week(self, week_key: Optional[str]) -> None:
        self._focus_week_key = week_key_for_date(week_key) if week_key else ""

    def refresh(self) -> None:
        state = self.get_state()
        cur_cyc = self._active_cycle(state)
        target_weeks = weeks_in_cycle(cur_cyc)
        if hasattr(self, "scope_lbl"):
            cyc_lbl = f"第 {cur_cyc} 週期｜{format_cycle_date_range(cur_cyc)}"
            wk_focus = self._focus_week_key if self._focus_week_key in target_weeks else ""
            if wk_focus:
                w_idx = target_weeks.index(wk_focus) + 1
                self.scope_lbl.setText(
                    f"目前週期：{cyc_lbl} ｜ 目前週次：W{w_idx}（{format_week_date_range(wk_focus)}）"
                )
                self.chk_filter_current_week.setText(f"僅顯示目前週次（W{w_idx}）")
                self.chk_filter_current_week.setEnabled(True)
            else:
                self.scope_lbl.setText(f"目前週期：{cyc_lbl}（4 週）")
                self.chk_filter_current_week.setText("僅顯示目前查看週次")
                self.chk_filter_current_week.setEnabled(False)
        if (
            self._loaded_ym != (state.year, state.month)
            or getattr(self, "_loaded_cycle", None) != cur_cyc
            or self.ot_doc_cb.count() == 0
        ):
            self._populate_ot_selectors()
        result = self.get_result()
        if result is None:
            self.formal_banner.setVisible(False)
            self.overflow_banner.setVisible(False)
            self.kpi_labels["complete"].setText("尚未排班")
            self.kpi_labels["gaps"].setText("—")
            self.kpi_labels["shortfalls"].setText("—")
            self.kpi_labels["conflicts"].setText("—")
            self.kpi_labels["opt"].setText("請先執行自動排班")
            self.conflict_table.setRowCount(0)
            self.conflict_group.setVisible(False)
            self.gap_table.setRowCount(0)
            self._gaps = []
            self._quota_rows = compute_schedule_summaries(
                state, None, adjacent_states=self._adjacent_states(), target_week_keys=target_weeks
            )["weekly_quota_rows"]
            self._render_quota_table()
            self._clear_candidates("請先按右上角「⚡ 正式排班」或「🔍 執行協調診斷試算」取得分析。")
            self.overtime_summary_lbl.setText("請先執行自動排班，即可檢視每位助理未達上限的剩餘診數與臨時加班可支援名單。")
            self.ot_table.setRowCount(0)
            return

        # ---- Formal vs Diagnostic / No-Incumbent Banner ----
        if not result.has_incumbent:
            self.formal_banner.setStyleSheet(
                f"QFrame {{ background:{COLORS['danger_soft']}; border:1px solid {COLORS['danger']}; border-radius:4px; }}"
            )
            self.formal_banner_lbl.setStyleSheet("color:#991B1B; font-weight:700; border:none; background:transparent;")
            cf_preview = ""
            if result.conflicts:
                cf_items = "；".join(f"{c.assistant_name}({c.reason})" for c in result.conflicts[:2])
                cf_preview = f"｜衝突：{cf_items}"
            msg_detail = result.formal_status_message or result.status_label
            self.formal_banner_lbl.setText(
                f"🚨 無法產生符合規則的正式班表 — {result.status_label}（無可行配置，空白班表非實排結果）｜{msg_detail}{cf_preview}"
            )
            self.btn_run_diagnostic.setText("🔍 重新執行協調診斷試算")
            self.btn_run_diagnostic.setVisible(True)
            self.formal_banner.setVisible(True)
        elif result.formal_passed and result.solve_mode == "manual" and not result.is_diagnostic:
            self.formal_banner.setStyleSheet(
                f"QFrame {{ background:{COLORS['success_soft']}; border:1px solid {COLORS['success']}; border-radius:4px; }}"
            )
            self.formal_banner_lbl.setStyleSheet("color:#065F46; font-weight:700; border:none; background:transparent;")
            self.formal_banner_lbl.setText("✅ 人工確認班表已達標：所有診次缺口與每週目標差額均已補齊，可直接列印。")
            self.btn_run_diagnostic.setVisible(False)
            self.formal_banner.setVisible(True)
        elif result.formal_passed and not result.is_diagnostic:
            g_cnt, g_seats = compute_gap_shortage_totals(result.gaps)
            if g_cnt > 0 or result.conflicts:
                self.formal_banner.setStyleSheet(
                    f"QFrame {{ background:{COLORS['warning_soft']}; border:1px solid {COLORS['warning_border']}; border-radius:4px; }}"
                )
                self.formal_banner_lbl.setStyleSheet("color:#92400E; font-weight:700; border:none; background:transparent;")
                seat_txt = f"／缺 {g_seats} 人次" if g_seats > 0 else ""
                self.formal_banner_lbl.setText(
                    f"⚠ 初版已排（助理目標已達標，但仍有 {g_cnt} 診門診缺口{seat_txt}，請點選下方明細定位補班）"
                )
            else:
                self.formal_banner.setStyleSheet(
                    f"QFrame {{ background:{COLORS['success_soft']}; border:1px solid {COLORS['success']}; border-radius:4px; }}"
                )
                self.formal_banner_lbl.setStyleSheet("color:#065F46; font-weight:700; border:none; background:transparent;")
                if result.formal_status_message and "11 診但書" in result.formal_status_message:
                    self.formal_banner_lbl.setText(f"✅ {result.formal_status_message}")
                else:
                    self.formal_banner_lbl.setText("✅ 正式班表求解通過：所有資料完整週皆嚴格滿足每週 12 診等式與排休／特休／工時硬限制。")
            self.btn_run_diagnostic.setVisible(False)
            self.formal_banner.setVisible(True)
        elif result.solve_mode == "manual":
            self.formal_banner.setStyleSheet(
                f"QFrame {{ background:{COLORS['warning_soft']}; border:1px solid {COLORS['warning_border']}; border-radius:4px; }}"
            )
            self.formal_banner_lbl.setStyleSheet("color:#92400E; font-weight:700; border:none; background:transparent;")
            self.formal_banner_lbl.setText(
                "📝 目前為人工補班調整中：已補滿人員與診次缺口已自動從下方清單移除，僅保留尚未補齊項目。"
            )
            self.btn_run_diagnostic.setVisible(False)
            self.formal_banner.setVisible(True)
        else:
            self.formal_banner.setStyleSheet(
                f"QFrame {{ background:{COLORS['danger_soft']}; border:1px solid {COLORS['danger']}; border-radius:4px; }}"
            )
            self.formal_banner_lbl.setStyleSheet("color:#991B1B; font-weight:700; border:none; background:transparent;")
            if result.is_diagnostic or result.solve_mode == "diagnostic":
                self.formal_banner_lbl.setText(
                    "🚨 無法產生符合規則的正式班表 — 目前顯示「協調診斷試算」結果（僅放寬每週診次目標以量化差額，排休／特休／資格／工時仍嚴格遵守）。"
                )
                self.btn_run_diagnostic.setText("🔄 重新執行協調診斷試算")
            elif result.solve_mode == "formal":
                detail_txt = f"（{result.formal_status_message}）" if result.formal_status_message else ""
                self.formal_banner_lbl.setText(
                    f"🚨 無法產生符合規則的正式班表{detail_txt} — 請點擊右側按鈕執行「協調診斷試算」以量化每人每週差額與診次缺口。"
                )
                self.btn_run_diagnostic.setText("🔍 執行協調診斷試算")
            else:
                self.formal_banner_lbl.setText(
                    "⚠ 目前為試排試算結果（未經正式規則驗證 — 無法產生符合規則的正式班表）。可執行「協調診斷試算」檢視每週目標差額。"
                )
                self.btn_run_diagnostic.setText("🔍 執行協調診斷試算")
            self.btn_run_diagnostic.setVisible(True)
            self.formal_banner.setVisible(True)

        # ---- Weekly Overflow / Shortfall / Annual-Leave Suggestion Banner ----
        ov_alerts = list(getattr(result, "weekly_overflow_alerts", None) or [])
        ov_notice_raw = str(getattr(result, "overflow_notice", "") or "").strip()
        if ov_alerts:
            rebuilt_notice = _format_deduplicated_overflow_notice(ov_alerts, ov_notice_raw)
            banner_txt = (
                f"{rebuilt_notice}\n"
                "👉 請至「🗓 行事曆排定（📅 醫師／排假月曆 → 助理排假月曆）」登記特休後重新排班。"
            )
            self.overflow_banner_lbl.setText(banner_txt)
            self.overflow_banner.setVisible(True)
        else:
            self.overflow_banner.setVisible(False)

        # ---- Weekly Quota & Shortfall Rows (strictly scoped to solved weeks for consistent totals) ----
        solved_wk_set = set(result.target_week_keys) if result.target_week_keys else set(target_weeks)
        eff_target_weeks = [w for w in target_weeks if w in solved_wk_set] or list(target_weeks)
        wk_focus = self._focus_week_key if self._focus_week_key in target_weeks else ""
        filter_wk = bool(wk_focus and hasattr(self, "chk_filter_current_week") and self.chk_filter_current_week.isChecked())
        if filter_wk:
            eff_target_weeks = [w for w in eff_target_weeks if w == wk_focus]
        unsolved_focus = bool(filter_wk and not eff_target_weeks)
        adj_states = self._adjacent_states()
        freshness, _ = check_result_freshness(state, result, adjacent_states=adj_states)
        view_result = result
        if unsolved_focus:
            self._quota_rows = []
        elif freshness == "fresh":
            saved_rows = {
                (row["week_key"], row["assistant_name"]): row
                for row in result.weekly_quota_rows
                if row.get("week_key") in eff_target_weeks and row.get("assistant_name")
            }
            if saved_rows and all(any(wk == w for (w, _an) in saved_rows) for wk in eff_target_weeks):
                self._quota_rows = list(saved_rows.values())
            else:
                self._quota_rows = compute_schedule_summaries(
                    state, result, adjacent_states=adj_states, target_week_keys=eff_target_weeks
                )["weekly_quota_rows"]
        else:
            cleaned_ca = {
                c.id: list(result.clinic_assignments.get(c.id, []))
                for c in state.active_clinics()
            }
            view_result = rebuild_result_after_manual_edits(
                state,
                result,
                cleaned_ca,
                adjacent_states=adj_states,
                target_week_keys=eff_target_weeks,
                validate_assignments=False,
            )
            self._quota_rows = [
                row for row in view_result.weekly_quota_rows if row.get("week_key") in eff_target_weeks
            ]
        self._render_quota_table()

        sf_clinics, sf_row_cnt = compute_shortfall_totals(self._quota_rows)
        all_gaps = [] if unsolved_focus else list(view_result.gaps)
        shown_gaps = (
            [g for g in all_gaps if week_key_for_date(g.date) == wk_focus]
            if filter_wk
            else sorted(all_gaps, key=lambda g: (0 if (wk_focus and week_key_for_date(g.date) == wk_focus) else 1, g.date, g.period))
        )
        gap_clinics, gap_seats = compute_gap_shortage_totals(shown_gaps)

        if unsolved_focus:
            self.kpi_labels["complete"].setText("未納入本次求解")
            self.kpi_labels["gaps"].setText("未求解")
        else:
            if filter_wk:
                wk_clinics = [c for c in state.active_clinics() if week_key_for_date(c.date) == wk_focus]
                wk_gap_ids = {g.task_id for g in shown_gaps if getattr(g, "task_type", "clinic") == "clinic"}
                wk_complete = max(0, len(wk_clinics) - len(wk_gap_ids))
                self.kpi_labels["complete"].setText(f"{wk_complete} / {len(wk_clinics)} 診")
            else:
                self.kpi_labels["complete"].setText(f"{view_result.complete_clinics} / {view_result.total_clinics} 診")
            if gap_clinics > 0:
                self.kpi_labels["gaps"].setText(
                    f"{gap_clinics} 診（缺 {gap_seats} 人次）" if gap_seats > 0 else f"{gap_clinics} 診"
                )
            else:
                self.kpi_labels["gaps"].setText("0 診")
        self.kpi_labels["shortfalls"].setText(f"{sf_clinics} 班（{sf_row_cnt} 筆）" if sf_clinics > 0 else "0 班")
        self.kpi_labels["conflicts"].setText(str(len(result.conflicts)))
        self.kpi_labels["opt"].setText(result.status_label)

        # ---- Conflicts ----
        self.conflict_group.setVisible(bool(result.conflicts))
        self.conflict_table.setRowCount(len(result.conflicts))
        for r, cf in enumerate(result.conflicts):
            vals = [format_short_date(cf.date), PERIOD_LABELS.get(cf.period, cf.period), cf.target_label, cf.assistant_name, cf.reason]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c == 0:
                    it.setData(QtCore.Qt.ItemDataRole.UserRole, (cf.task_id, cf.assistant_name))
                self.conflict_table.setItem(r, c, it)

        # ---- Table 2: Clinic Gap Details ----
        self._gaps = shown_gaps
        self.gap_table.setRowCount(len(self._gaps))
        for r, g in enumerate(self._gaps):
            assigned_fmt = [
                f"{n}(見習)" if (n in state.assistants and getattr(state.assistants[n], "is_trainee", False)) else n
                for n in g.assigned
            ]
            assigned_str = "、".join(assigned_fmt) if assigned_fmt else "無"
            gap_desc = f"{g.summary}（已排：{assigned_str}）"
            off_info = g.day_off_info.strip() if getattr(g, "day_off_info", "") else "無"
            nature = "試算缺口" if getattr(g, "is_tentative_gap", True) else "確定缺口"
            vals = [
                format_short_date(g.date),
                PERIOD_LABELS.get(g.period, g.period),
                g.target_label,
                gap_desc,
                off_info,
                nature,
            ]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c in (0, 1, 5):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if c == 5:
                    if nature == "確定缺口":
                        it.setBackground(QtGui.QColor(COLORS["danger_soft"]))
                        it.setForeground(QtGui.QColor(COLORS["danger"]))
                    else:
                        it.setBackground(QtGui.QColor(COLORS["warning_soft"]))
                        it.setForeground(QtGui.QColor("#92400E"))
                self.gap_table.setItem(r, c, it)

        if self._gaps:
            self.gap_table.selectRow(0)
            self._render_candidates(self._gaps[0])
        elif unsolved_focus:
            self._clear_candidates("ℹ️ 目前查看週次尚未納入本次局部求解，無缺口與差額統計。")
        else:
            self._clear_candidates("🎉 目前所有開診與職務皆已滿足最低人力與資格需求，無診次缺口。")

        n_active = len(state.active_assistants())
        self.overtime_summary_lbl.setText(
            f"🎯 {result.optimization_mode_label}：在職 {n_active} 位助理平均每週期 {result.avg_clinics_per_assistant:.1f} 診 / {result.avg_hours_per_assistant:.1f}h"
            f"（約每週 {result.avg_weekly_clinics:.1f} 診 / {result.avg_weekly_hours:.1f}h）。\n"
            f"📊 {result.surplus_assessment}"
        )
        self._refresh_overtime_table()

    @staticmethod
    def _is_unresolved_shortfall(r: dict) -> bool:
        if r.get("negative_target"):
            return True
        if not r.get("data_complete", True) or bool(r.get("proviso_11_applied", False)):
            return False
        sf = int(r.get("shortfall", 0) or 0)
        delta = int(r.get("delta", 0) or 0)
        return sf > 0 or delta < 0

    def _render_quota_table(self) -> None:
        only_sf = self.chk_only_shortfalls.isChecked()
        rows = list(self._quota_rows)

        def _sort_key(r: dict):
            has_issue = 0 if self._is_unresolved_shortfall(r) else 1
            return (has_issue, -int(r.get("shortfall", 0)), r.get("week_key", ""), r.get("assistant_name", ""))

        rows.sort(key=_sort_key)
        if only_sf:
            rows = [r for r in rows if self._is_unresolved_shortfall(r)]

        self.quota_shortfall_table.setRowCount(len(rows))
        sf_clinics, sf_row_cnt = compute_shortfall_totals(self._quota_rows)
        self.quota_hint_lbl.setText(f"尚缺 {sf_clinics} 班（{sf_row_cnt} 筆未滿）｜目前顯示 {len(rows)} 列")

        for r_i, row in enumerate(rows):
            delta_val = int(row.get("delta", 0))
            delta_str = f"+{delta_val}" if delta_val > 0 else str(delta_val)
            wk_lbl = row.get("week_label") or f"{row.get('week_start', '')}–{row.get('week_end', '')}"
            summary_txt = row.get("summary_text") or ""
            is_proviso_11 = bool(row.get("proviso_11_applied", False))
            if not row.get("data_complete", True):
                summary_txt = f"資料未齊（{summary_txt}）" if summary_txt else "資料未齊"
            elif row.get("negative_target", False):
                summary_txt = f"資料待確認（原始目標 {row.get('raw_target')}）"
            elif is_proviso_11 and "11 診但書" not in summary_txt:
                summary_txt = f"{summary_txt}（人力過多 11 診但書，四週平衡）" if summary_txt else "人力過多 11 診但書（四週平衡）"

            vals = [
                str(row.get("assistant_name", "")),
                wk_lbl,
                str(row.get("required_clinics", 0)),
                str(row.get("actual_clinics", 0)),
                str(row.get("annual_credit", 0)),
                str(row.get("holiday_credit", 0)),
                delta_str,
                summary_txt,
            ]
            is_bad = self._is_unresolved_shortfall(row)
            for c_i, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c_i in (0, 2, 3, 4, 5, 6):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if is_bad:
                    it.setBackground(QtGui.QColor(COLORS["danger_soft"]))
                    if c_i in (6, 7):
                        it.setForeground(QtGui.QColor(COLORS["danger"]))
                elif is_proviso_11:
                    it.setBackground(QtGui.QColor("#E0F2FE"))
                    if c_i in (6, 7):
                        it.setForeground(QtGui.QColor("#0369A1"))
                elif delta_val > 0:
                    it.setBackground(QtGui.QColor("#ECFDF5"))
                    if c_i in (6, 7):
                        it.setForeground(QtGui.QColor("#065F46"))
                self.quota_shortfall_table.setItem(r_i, c_i, it)

    def _refresh_overtime_table(self) -> None:
        state = self.get_state()
        result = self.get_result()
        if self.ot_date_cb.count() == 0:
            self.ot_table.setRowCount(0)
            return
        date_str = self.ot_date_cb.currentData()
        period = self.ot_period_cb.currentData() or "AM"
        code = self.ot_doc_cb.currentData() or "C"
        s_t = self.ot_start_edit.text().strip() or None
        e_t = self.ot_end_edit.text().strip() or None
        try:
            if s_t and e_t:
                hhmm_to_min(s_t)
                hhmm_to_min(e_t)
        except ValueError:
            return

        rows = find_overtime_standby_candidates(
            state,
            result,
            date_str=date_str,
            period=period,
            doctor_code=code,
            start_time=s_t,
            end_time=e_t,
            adjacent_states=self._adjacent_states(),
        )
        self.ot_table.setRowCount(len(rows))
        for r, item in enumerate(rows):
            vals = [
                item["name"],
                "見習(不計人力)" if item.get("is_trainee") else ("熟手(獨立)" if item["is_independent"] else "需搭配(非獨立)"),
                "✅ 可支援" if item["can_take_now"] else "⛔ 無法加排",
                f"{item['week_clinics']}/{item['week_clinics_limit']}診 ({item['week_hours']:.1f}/{item['week_hours_limit']:.0f}h)",
                f"剩 {item['week_rem_clinics']} 診 / {item['week_rem_hours']:.1f}h",
                f"+{item['month_addable_clinics']} 診",
                item["status_reason"],
            ]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if c in (0, 1, 2, 3, 4, 5):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if item["can_take_now"]:
                    it.setBackground(QtGui.QColor(COLORS["success_soft"]))
                self.ot_table.setItem(r, c, it)
        self.ot_table.resizeColumnsToContents()

    def _add_overtime_clinic_and_solve(self) -> None:
        state = self.get_state()
        if state.finalized:
            show_finalized_locked_info(self, "月份已定案鎖死", "此月份已定案鎖死，無法再加入門診。")
            return
        date_str = self.ot_date_cb.currentData()
        period = self.ot_period_cb.currentData() or "AM"
        code = self.ot_doc_cb.currentData() or "C"
        s_t = self.ot_start_edit.text().strip()
        e_t = self.ot_end_edit.text().strip()
        try:
            if hhmm_to_min(e_t) <= hhmm_to_min(s_t):
                raise ValueError("結束時間必須晚於開始時間")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "時間格式錯誤", f"請輸入正確 HH:MM：{exc}")
            return

        try:
            add_clinic_session(
                state,
                date=date_str,
                period=period,
                doctor_code=code,
                start_time=s_t,
                end_time=e_t,
                is_high_load=self.ot_hl_cb.isChecked(),
                note="臨時加班（植牙／機動加診）",
                custom_rule=True,
            )
        except ValueError as exc:
            if getattr(self.window(), "show_error_popup", True):
                QtWidgets.QMessageBox.warning(self, "無法新增門診", str(exc))
            return
        self.on_solve_requested()

    def _trigger_locate_selected_gap(self):
        row = self.gap_table.currentRow()
        if row < 0 and self._gaps:
            row = 0
        if 0 <= row < len(self._gaps):
            cid = self._gaps[row].task_id
            self.locate_gap_clinic_requested.emit(cid)
            if self.on_locate_gap_clinic is not None:
                return self.on_locate_gap_clinic(cid)
        return None

    def _on_gap_selected(self) -> None:
        row = self.gap_table.currentRow()
        if 0 <= row < len(self._gaps):
            self._render_candidates(self._gaps[row])

    def _clear_candidates(self, msg: str) -> None:
        self.gap_detail_lbl.setText(msg)
        if hasattr(self, "btn_locate_gap_clinic"):
            self.btn_locate_gap_clinic.setEnabled(False)
        clear_layout(self.cand_lay)

    def _render_candidates(self, gap: GapRecord) -> None:
        nature = "試算缺口" if getattr(gap, "is_tentative_gap", True) else "確定缺口"
        off_info = getattr(gap, "day_off_info", "").strip() or "無"
        self._clear_candidates(
            f"📌 {format_short_date(gap.date)} {PERIOD_LABELS.get(gap.period, gap.period)}｜{gap.target_label} ({gap.time_range})【{nature}】\n"
            f"缺口：{gap.summary}｜原因：{gap.reason}\n"
            f"當日休假人員：{off_info}"
        )
        if hasattr(self, "btn_locate_gap_clinic"):
            self.btn_locate_gap_clinic.setEnabled(True)
        if not gap.candidates:
            self.cand_lay.addWidget(QtWidgets.QLabel("暫無可自動推薦的備選人員，請於設定頁調整資格或檢視當日休假人員。"))
            return

        for cand in gap.candidates:
            tc = TIER_COLORS.get(cand.tier, TIER_COLORS[4])
            card = QtWidgets.QFrame()
            card.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
            has_action = cand.action_type in ("relax_weekly_hours", "relax_daily_hours", "cancel_leave")
            card.setMinimumHeight(88 if has_action else 62)
            card.setStyleSheet(f"QFrame {{ background:#FFFFFF; border:1px solid {tc['border']}; border-radius:4px; }}")
            cl = QtWidgets.QVBoxLayout(card)
            cl.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
            cl.setContentsMargins(8, 6, 8, 6)
            cl.setSpacing(4)

            top = QtWidgets.QHBoxLayout()
            badge = QtWidgets.QLabel(f" {cand.tier_label} ")
            badge.setStyleSheet(
                f"background:{tc['bg']}; color:{tc['fg']}; font-weight:700; padding:2px 6px; border-radius:3px; border:none;"
            )
            top.addWidget(badge)

            nm = QtWidgets.QLabel(f"<b>{cand.assistant_name}</b>")
            nm.setStyleSheet("border:none; background:transparent;")
            top.addWidget(nm)
            if cand.is_independent:
                ib = QtWidgets.QLabel("可獨立")
                ib.setStyleSheet(
                    f"background:{COLORS['success_soft']}; color:#065F46; font-size:8pt; padding:1px 4px; border-radius:3px; border:none;"
                )
                top.addWidget(ib)
            if cand.is_designated:
                db = QtWidgets.QLabel("指定名單")
                db.setStyleSheet(
                    f"background:{COLORS['primary_soft']}; color:{COLORS['primary']}; font-size:8pt; padding:1px 4px; border-radius:3px; border:none;"
                )
                top.addWidget(db)
            top.addStretch()
            cl.addLayout(top)

            rsn = QtWidgets.QLabel(cand.reason)
            rsn.setWordWrap(True)
            rsn.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
            rsn.setStyleSheet(f"color:{COLORS['text_muted']}; border:none; background:transparent;")
            cl.addWidget(rsn)

            if cand.action_type == "relax_weekly_hours":
                b = QtWidgets.QPushButton("⚡ 放寬本週工時上限並重算")
                b.setObjectName("SuccessBtn")
                b.clicked.connect(lambda _c=False, c=cand: self.on_apply_candidate(c.action_type, c.action_payload))
                cl.addWidget(b)
            elif cand.action_type == "relax_daily_hours":
                b = QtWidgets.QPushButton("⚡ 放寬當日工時上限並重算")
                b.setObjectName("SuccessBtn")
                b.clicked.connect(lambda _c=False, c=cand: self.on_apply_candidate(c.action_type, c.action_payload))
                cl.addWidget(b)
            elif cand.action_type == "cancel_leave":
                b = QtWidgets.QPushButton("📞 協調取消該時段請假並重算")
                b.setObjectName("PrimaryBtn")
                b.clicked.connect(lambda _c=False, c=cand: self.on_apply_candidate(c.action_type, c.action_payload))
                cl.addWidget(b)

            self.cand_lay.addWidget(card)

    def _unlock_selected(self) -> None:
        if self.get_state().finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法解除鎖班。")
            return
        row = self.conflict_table.currentRow()
        if row < 0:
            return
        it = self.conflict_table.item(row, 0)
        if it:
            tid, asst = it.data(QtCore.Qt.ItemDataRole.UserRole)
            self.on_unlock_conflict(tid, asst, True)

    def _unlock_all(self) -> None:
        if self.get_state().finalized:
            show_finalized_locked_info(self, "已定案鎖死", "本月班表已定案鎖死，無法解除鎖班。")
            return
        result = self.get_result()
        if not result or not result.conflicts:
            return
        for cf in list(result.conflicts):
            self.on_unlock_conflict(cf.task_id, cf.assistant_name, False)
        self.on_solve_requested()
