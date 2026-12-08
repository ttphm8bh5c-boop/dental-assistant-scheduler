from __future__ import annotations

import datetime as dt
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from ortools.sat.python import cp_model

from dental_scheduler.models import (
    ACTIVE_ROLE_TYPES,
    ANNUAL_LEAVE_CLINIC_CREDIT,
    AppState,
    Assistant,
    ClinicSession,
    DEFAULT_PERIOD_TIMES,
    DOCTOR_ORDER,
    HARD_DAILY_CLINIC_CAP,
    HARD_DAILY_MAX_HOURS,
    HARD_HOLIDAY_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_MAX_HOURS,
    PERIODS,
    PERIOD_LABELS,
    ROLE_TYPE_LABELS,
    RoleRule,
    WEEKDAY_ZH,
    WeekQuota,
    are_counting_rules_confirmed,
    collect_prior_cycle_deficits,
    compute_assistant_week_quota,
    compute_external_fingerprint,
    compute_external_week_loads,
    compute_state_fingerprint,
    cycle_date_range,
    cycle_index_for_date,
    default_counting_rules,
    default_target_week_keys,
    duration_minutes,
    formal_blocking_reasons,
    format_doctor_display,
    format_week_label,
    hhmm_to_min,
    intervals_overlap,
    is_assistant_off_on_date,
    is_assistant_week_no_off,
    is_capped_upper_bound_assistant,
    is_clinic_slot_allowed,
    is_week_data_complete,
    is_week_locked,
    load_state,
    max_work_days_for_week,
    month_real_weeks,
    month_week_indices,
    normalize_doctor_code,
    real_week_start,
    real_week_start_for_month_week,
    state_path_for_month,
    union_duration_minutes,
    validate_schedule_inputs,
    week_dates_sun_sat,
    week_index_for_date,
    week_key_for_date,
    week_workdates_mon_sat,
    weeks_covering_range,
)


def load_adjacent_month_states(
    state: AppState,
    data_dir: Optional[Union[str, Path]] = None,
) -> list[AppState]:
    """Load valid previous/next month AppState files from `data_dir` if present."""
    base = Path(data_dir) if data_dir is not None else Path("data")
    y, m = state.year, state.month
    prev_ym = (y - 1, 12) if m == 1 else (y, m - 1)
    next_ym = (y + 1, 1) if m == 12 else (y, m + 1)
    out: list[AppState] = []
    for ay, am in (prev_ym, next_ym):
        p = state_path_for_month(base, ay, am)
        if not p.exists():
            continue
        try:
            out.append(load_state(p))
        except Exception:
            continue
    return out

TIER_LABELS = {
    1: "Tier 1 加班可補",
    2: "Tier 2 可協調銷假",
    3: "Tier 3 同段調度",
    4: "Tier 4 跨醫師支援",
}


# ---------------------------------------------------------------------------
# Result Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class LockConflict:
    task_id: str
    date: str
    period: str
    target_label: str
    assistant_name: str
    reason: str
    unavailability_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LockConflict":
        return cls(
            task_id=str(data["task_id"]),
            date=str(data["date"]),
            period=str(data["period"]),
            target_label=str(data["target_label"]),
            assistant_name=str(data["assistant_name"]),
            reason=str(data["reason"]),
            unavailability_id=data.get("unavailability_id"),
        )


@dataclass
class BackupCandidate:
    assistant_name: str
    tier: int
    tier_label: str
    is_independent: bool
    is_designated: bool
    reason: str
    extra_hours_needed: float = 0.0
    action_type: str = "info"  # "relax_weekly_hours" | "relax_daily_hours" | "cancel_leave" | "info"
    action_payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BackupCandidate":
        return cls(
            assistant_name=str(data["assistant_name"]),
            tier=int(data["tier"]),
            tier_label=str(data.get("tier_label", TIER_LABELS.get(int(data["tier"]), ""))),
            is_independent=bool(data.get("is_independent", False)),
            is_designated=bool(data.get("is_designated", False)),
            reason=str(data.get("reason", "")),
            extra_hours_needed=float(data.get("extra_hours_needed", 0.0)),
            action_type=str(data.get("action_type", "info")),
            action_payload=dict(data.get("action_payload", {})),
        )


@dataclass
class GapRecord:
    task_id: str
    task_type: str  # "clinic" | "role"
    date: str
    period: str
    target_label: str
    time_range: str
    assigned: list[str]
    short_min: int
    short_indep: int
    short_desig: int
    short_role: int
    summary: str
    reason: str
    candidates: list[BackupCandidate] = field(default_factory=list)
    day_off_info: str = ""
    is_tentative_gap: bool = True

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["candidates"] = [c.to_dict() for c in self.candidates]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GapRecord":
        return cls(
            task_id=str(data["task_id"]),
            task_type=str(data["task_type"]),
            date=str(data["date"]),
            period=str(data["period"]),
            target_label=str(data["target_label"]),
            time_range=str(data["time_range"]),
            assigned=list(data.get("assigned", [])),
            short_min=int(data.get("short_min", 0)),
            short_indep=int(data.get("short_indep", 0)),
            short_desig=int(data.get("short_desig", 0)),
            short_role=int(data.get("short_role", 0)),
            summary=str(data.get("summary", "")),
            reason=str(data.get("reason", "")),
            candidates=[BackupCandidate.from_dict(c) for c in data.get("candidates", [])],
            day_off_info=str(data.get("day_off_info", "")),
            is_tentative_gap=bool(data.get("is_tentative_gap", True)),
        )


@dataclass
class AssistantStats:
    name: str
    total_clinics: int
    total_hours: float
    evening_count: int
    high_load_count: int
    weekly_clinics: dict[str, int]
    weekly_hours: dict[str, float]
    max_daily_hours_worked: float
    leave_count: int
    shifts: list[dict[str, Any]] = field(default_factory=list)
    avg_clinics_benchmark: float = 0.0
    delta_clinics_vs_avg: float = 0.0
    delta_hours_vs_avg: float = 0.0
    next_month_note: str = ""
    weekly_remaining_clinics: dict[str, int] = field(default_factory=dict)
    weekly_remaining_hours: dict[str, float] = field(default_factory=dict)
    weekly_addable_clinics: dict[str, int] = field(default_factory=dict)
    total_addable_clinics: int = 0
    total_remaining_hours: float = 0.0
    tuesday_am_free_dates: list[str] = field(default_factory=list)
    external_weekly_clinics: dict[str, int] = field(default_factory=dict)
    external_weekly_hours: dict[str, float] = field(default_factory=dict)
    sun_sat_weekly_clinics: dict[str, int] = field(default_factory=dict)
    sun_sat_weekly_hours: dict[str, float] = field(default_factory=dict)
    sun_sat_weekly_required: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AssistantStats":
        return cls(
            name=str(data["name"]),
            total_clinics=int(data.get("total_clinics", 0)),
            total_hours=float(data.get("total_hours", 0.0)),
            evening_count=int(data.get("evening_count", 0)),
            high_load_count=int(data.get("high_load_count", 0)),
            weekly_clinics={str(k): int(v) for k, v in data.get("weekly_clinics", {}).items()},
            weekly_hours={str(k): float(v) for k, v in data.get("weekly_hours", {}).items()},
            max_daily_hours_worked=float(data.get("max_daily_hours_worked", 0.0)),
            leave_count=int(data.get("leave_count", 0)),
            shifts=[dict(s) for s in data.get("shifts", [])],
            avg_clinics_benchmark=float(data.get("avg_clinics_benchmark", 0.0)),
            delta_clinics_vs_avg=float(data.get("delta_clinics_vs_avg", 0.0)),
            delta_hours_vs_avg=float(data.get("delta_hours_vs_avg", 0.0)),
            next_month_note=str(data.get("next_month_note", "")),
            weekly_remaining_clinics={
                str(k): int(v) for k, v in data.get("weekly_remaining_clinics", {}).items()
            },
            weekly_remaining_hours={
                str(k): float(v) for k, v in data.get("weekly_remaining_hours", {}).items()
            },
            weekly_addable_clinics={
                str(k): int(v) for k, v in data.get("weekly_addable_clinics", {}).items()
            },
            total_addable_clinics=int(data.get("total_addable_clinics", 0)),
            total_remaining_hours=float(data.get("total_remaining_hours", 0.0)),
            tuesday_am_free_dates=[str(d) for d in data.get("tuesday_am_free_dates", [])],
            external_weekly_clinics={
                str(k): int(v) for k, v in data.get("external_weekly_clinics", {}).items()
            },
            external_weekly_hours={
                str(k): float(v) for k, v in data.get("external_weekly_hours", {}).items()
            },
            sun_sat_weekly_clinics={
                str(k): int(v) for k, v in data.get("sun_sat_weekly_clinics", {}).items()
            },
            sun_sat_weekly_hours={
                str(k): float(v) for k, v in data.get("sun_sat_weekly_hours", {}).items()
            },
            sun_sat_weekly_required={
                str(k): int(v) for k, v in data.get("sun_sat_weekly_required", {}).items()
            },
        )


@dataclass
class DiffEntry:
    task_id: str
    date: str
    period: str
    target_label: str
    removed: list[str]
    added: list[str]
    old_gap: str
    new_gap: str
    change_type: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DiffEntry":
        return cls(
            task_id=str(data["task_id"]),
            date=str(data["date"]),
            period=str(data["period"]),
            target_label=str(data["target_label"]),
            removed=list(data.get("removed", [])),
            added=list(data.get("added", [])),
            old_gap=str(data.get("old_gap", "")),
            new_gap=str(data.get("new_gap", "")),
            change_type=str(data.get("change_type", "reassigned")),
        )


@dataclass
class ScheduleDiff:
    affected_clinics: list[DiffEntry]
    new_gaps: list[str]
    resolved_gaps: list[str]
    summary_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "affected_clinics": [e.to_dict() for e in self.affected_clinics],
            "new_gaps": list(self.new_gaps),
            "resolved_gaps": list(self.resolved_gaps),
            "summary_text": self.summary_text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScheduleDiff":
        return cls(
            affected_clinics=[DiffEntry.from_dict(e) for e in data.get("affected_clinics", [])],
            new_gaps=list(data.get("new_gaps", [])),
            resolved_gaps=list(data.get("resolved_gaps", [])),
            summary_text=str(data.get("summary_text", "")),
        )


@dataclass
class ScheduleResult:
    solved_at: str
    status: str  # "OPTIMAL" | "FEASIBLE" | "INFEASIBLE"
    is_proven_optimal: bool
    status_label: str
    solve_time_sec: float
    total_clinics: int
    complete_clinics: int
    incomplete_clinics: int
    clinic_assignments: dict[str, list[str]]
    role_assignments: dict[str, list[str]]
    conflicts: list[LockConflict]
    gaps: list[GapRecord]
    assistant_stats: dict[str, AssistantStats]
    diff: Optional[ScheduleDiff] = None
    input_fingerprint: str = ""
    external_fingerprint: str = ""
    has_incumbent: bool = True
    optimization_mode_label: str = "最佳化（最少人力）"
    minimal_tradeoff_note: str = ""
    avg_clinics_per_assistant: float = 0.0
    avg_hours_per_assistant: float = 0.0
    avg_weekly_clinics: float = 0.0
    avg_weekly_hours: float = 0.0
    total_addable_clinics: int = 0
    total_remaining_hours: float = 0.0
    recommended_min_assistants: int = 0
    surplus_assessment: str = ""
    solve_mode: str = "trial"  # "formal" | "diagnostic" | "trial"
    formal_passed: bool = False
    is_diagnostic: bool = False
    formal_status_message: str = ""
    weekly_quota_rows: list[dict[str, Any]] = field(default_factory=list)
    cycle_summary_rows: list[dict[str, Any]] = field(default_factory=list)
    shortfall_rows: list[dict[str, Any]] = field(default_factory=list)
    counting_rules_used: dict[str, Any] = field(default_factory=dict)
    target_week_keys: list[str] = field(default_factory=list)
    weekly_overflow_alerts: list[dict[str, Any]] = field(default_factory=list)
    overflow_notice: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "solved_at": self.solved_at,
            "status": self.status,
            "is_proven_optimal": self.is_proven_optimal,
            "status_label": self.status_label,
            "solve_time_sec": self.solve_time_sec,
            "total_clinics": self.total_clinics,
            "complete_clinics": self.complete_clinics,
            "incomplete_clinics": self.incomplete_clinics,
            "clinic_assignments": {k: list(v) for k, v in self.clinic_assignments.items()},
            "role_assignments": {k: list(v) for k, v in self.role_assignments.items()},
            "conflicts": [c.to_dict() for c in self.conflicts],
            "gaps": [g.to_dict() for g in self.gaps],
            "assistant_stats": {k: v.to_dict() for k, v in self.assistant_stats.items()},
            "diff": self.diff.to_dict() if self.diff else None,
            "input_fingerprint": self.input_fingerprint,
            "external_fingerprint": self.external_fingerprint,
            "has_incumbent": self.has_incumbent,
            "optimization_mode_label": self.optimization_mode_label,
            "minimal_tradeoff_note": self.minimal_tradeoff_note,
            "avg_clinics_per_assistant": self.avg_clinics_per_assistant,
            "avg_hours_per_assistant": self.avg_hours_per_assistant,
            "avg_weekly_clinics": self.avg_weekly_clinics,
            "avg_weekly_hours": self.avg_weekly_hours,
            "total_addable_clinics": self.total_addable_clinics,
            "total_remaining_hours": self.total_remaining_hours,
            "recommended_min_assistants": self.recommended_min_assistants,
            "surplus_assessment": self.surplus_assessment,
            "solve_mode": self.solve_mode,
            "formal_passed": self.formal_passed,
            "is_diagnostic": self.is_diagnostic,
            "formal_status_message": self.formal_status_message,
            "weekly_quota_rows": [dict(r) for r in self.weekly_quota_rows],
            "cycle_summary_rows": [dict(r) for r in self.cycle_summary_rows],
            "shortfall_rows": [dict(r) for r in self.shortfall_rows],
            "counting_rules_used": dict(self.counting_rules_used),
            "target_week_keys": list(self.target_week_keys),
            "weekly_overflow_alerts": [dict(a) for a in self.weekly_overflow_alerts],
            "overflow_notice": self.overflow_notice,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScheduleResult":
        diff_raw = data.get("diff")
        return cls(
            solved_at=str(data.get("solved_at", "")),
            status=str(data.get("status", "FEASIBLE")),
            is_proven_optimal=bool(data.get("is_proven_optimal", False)),
            status_label=str(data.get("status_label", "")),
            solve_time_sec=float(data.get("solve_time_sec", 0.0)),
            total_clinics=int(data.get("total_clinics", 0)),
            complete_clinics=int(data.get("complete_clinics", 0)),
            incomplete_clinics=int(data.get("incomplete_clinics", 0)),
            clinic_assignments={
                k: list(v) for k, v in data.get("clinic_assignments", {}).items()
            },
            role_assignments={
                k: list(v) for k, v in data.get("role_assignments", {}).items()
            },
            conflicts=[LockConflict.from_dict(c) for c in data.get("conflicts", [])],
            gaps=[GapRecord.from_dict(g) for g in data.get("gaps", [])],
            assistant_stats={
                k: AssistantStats.from_dict(v)
                for k, v in data.get("assistant_stats", {}).items()
            },
            diff=ScheduleDiff.from_dict(diff_raw) if diff_raw else None,
            input_fingerprint=str(data.get("input_fingerprint", "")),
            external_fingerprint=str(data.get("external_fingerprint", "")),
            has_incumbent=bool(data.get("has_incumbent", True)),
            optimization_mode_label=str(data.get("optimization_mode_label", "最佳化（最少人力）")),
            minimal_tradeoff_note=str(data.get("minimal_tradeoff_note", "")),
            avg_clinics_per_assistant=float(data.get("avg_clinics_per_assistant", 0.0)),
            avg_hours_per_assistant=float(data.get("avg_hours_per_assistant", 0.0)),
            avg_weekly_clinics=float(data.get("avg_weekly_clinics", 0.0)),
            avg_weekly_hours=float(data.get("avg_weekly_hours", 0.0)),
            total_addable_clinics=int(data.get("total_addable_clinics", 0)),
            total_remaining_hours=float(data.get("total_remaining_hours", 0.0)),
            recommended_min_assistants=int(data.get("recommended_min_assistants", 0)),
            surplus_assessment=str(data.get("surplus_assessment", "")),
            solve_mode=str(data.get("solve_mode", "trial")),
            formal_passed=bool(data.get("formal_passed", False)),
            is_diagnostic=bool(data.get("is_diagnostic", False)),
            formal_status_message=str(data.get("formal_status_message", "")),
            weekly_quota_rows=[dict(r) for r in data.get("weekly_quota_rows", [])],
            cycle_summary_rows=[dict(r) for r in data.get("cycle_summary_rows", [])],
            shortfall_rows=[dict(r) for r in data.get("shortfall_rows", [])],
            counting_rules_used=dict(data.get("counting_rules_used", {})),
            target_week_keys=[str(k) for k in data.get("target_week_keys", [])],
            weekly_overflow_alerts=[dict(a) for a in data.get("weekly_overflow_alerts", [])],
            overflow_notice=str(data.get("overflow_notice", "")),
        )


# ---------------------------------------------------------------------------
# Internal Task Representation
# ---------------------------------------------------------------------------

@dataclass
class _Task:
    task_id: str
    task_type: str  # "clinic" | "role"
    date: str
    period: str
    week: int
    start_time: str
    end_time: str
    start_min: int
    end_min: int
    duration_min: int
    target_label: str
    doctor_code: Optional[str] = None
    role_type: Optional[str] = None
    allow_concurrent_chairside: bool = False
    min_staff: int = 0
    desired_staff: int = 0
    min_independent: int = 0
    designated_candidates: list[str] = field(default_factory=list)
    designated_min_count: int = 0
    preferred_assistants: list[str] = field(default_factory=list)
    extra_support: int = 0
    is_high_load: bool = False
    locked_assistants: list[str] = field(default_factory=list)


def union_duration_minutes(intervals: list[tuple[int, int]]) -> int:
    """Return total merged minutes across a list of (start_min, end_min) intervals."""
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return 0
    total = 0
    cur_s, cur_e = valid[0]
    for s, e in valid[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def _task_union_minutes(tasks: list[_Task]) -> int:
    """Return total merged working minutes for a set of tasks (handles concurrent overlap)."""
    return union_duration_minutes([(t.start_min, t.end_min) for t in tasks])


def _clinic_label(state: AppState, clinic: ClinicSession) -> str:
    doc_code = normalize_doctor_code(clinic.doctor_code)
    doc_rule = state.doctor_rules.get(doc_code)
    doc_name = doc_rule.name if doc_rule else ""
    p_label = PERIOD_LABELS.get(clinic.period, clinic.period)
    return f"{format_doctor_display(doc_code, doc_name)} {p_label}"


def _role_label(rule: RoleRule) -> str:
    p_label = PERIOD_LABELS.get(rule.period, rule.period)
    return f"{rule.label} {p_label}"


def _get_counting_rules(state: AppState) -> dict[str, Any]:
    rules = default_counting_rules()
    raw = getattr(state, "counting_rules", None)
    if isinstance(raw, dict):
        mode = str(raw.get("handoff_1630_count_mode", rules["handoff_1630_count_mode"])).strip()
        rules["handoff_1630_count_mode"] = mode if mode in ("separate", "combined") else "combined"
        for k in (
            "handoff_1630_confirmed",
            "require_min_one_clinic_on_available_day",
            "require_min_one_clinic_on_available_day_confirmed",
            "holiday_open_policy_confirmed",
            "whole_week_leave_policy_confirmed",
            "allow_surplus_11_proviso",
        ):
            if k in raw and isinstance(raw[k], bool):
                rules[k] = raw[k]
    # 值日生 retired from active scheduling ("留給完全沒辦法跟診的人"): never counts as clinic or blocks formal mode
    rules["duty_counts_as_clinic"] = False
    rules["duty_counts_as_clinic_confirmed"] = True
    return rules


def _find_1630_handoff_pairs(day_tasks: list[_Task]) -> list[tuple[_Task, _Task]]:
    """Return paired (Dr.I PM ending 16:30, Dr.K PM starting 16:30) tasks on the same day."""
    i_pm = sorted(
        [
            t
            for t in day_tasks
            if t.task_type == "clinic"
            and normalize_doctor_code(t.doctor_code or "") == "I"
            and t.period == "PM"
            and t.end_time == "16:30"
        ],
        key=lambda t: (t.start_min, t.task_id),
    )
    k_pm = sorted(
        [
            t
            for t in day_tasks
            if t.task_type == "clinic"
            and normalize_doctor_code(t.doctor_code or "") == "K"
            and t.period == "PM"
            and t.start_time == "16:30"
        ],
        key=lambda t: (t.end_min, t.task_id),
    )
    return list(zip(i_pm, k_pm))


def _count_tasks_clinics(
    state: AppState,
    task_list: list[_Task],
    *,
    combined_1630: Optional[bool] = None,
) -> int:
    """Count clinic equivalents across `task_list` respecting `state.counting_rules` (duty retired -> never counted)."""
    if not task_list:
        return 0
    if combined_1630 is None:
        rules = _get_counting_rules(state)
        combined_1630 = rules["handoff_1630_count_mode"] == "combined"

    if not combined_1630:
        return sum(1 for t in task_list if t.task_type == "clinic")

    if len(task_list) == 1:
        return 1 if task_list[0].task_type == "clinic" else 0

    total = 0
    by_date: dict[str, list[_Task]] = {}
    for t in task_list:
        if t.task_type == "clinic":
            total += 1
        by_date.setdefault(t.date, []).append(t)

    for d_tasks in by_date.values():
        if len(d_tasks) >= 2:
            total -= len(_find_1630_handoff_pairs(d_tasks))
    return max(0, total)


def _resolve_target_week_keys(
    state: AppState,
    tasks: list[_Task],
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> list[str]:
    if target_week_keys is not None:
        return sorted({week_key_for_date(wk) for wk in target_week_keys})
    default_wks = default_target_week_keys(state)
    default_set = set(default_wks)
    task_wks = sorted(
        {
            week_key_for_date(t.date)
            for t in tasks
            if dt.date.fromisoformat(t.date).weekday() < 6
        }
    )
    if default_wks and (not task_wks or any(wk in default_set for wk in task_wks)):
        return list(default_wks)
    return sorted(default_set | set(task_wks))


def _collect_external_tasks_by_asst_date(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
) -> dict[tuple[str, str], list[_Task]]:
    """Collect deduplicated external worked clinic tasks from adjacent months,
    keyed by (assistant_name, date_str). Duty/counter roles are retired and excluded.
    """
    if not adjacent_states:
        return {}

    state_clinic_ids = {c.id for c in state.clinics}
    state_clinic_keys = {
        (c.date, c.period, normalize_doctor_code(c.doctor_code), c.start_time, c.end_time)
        for c in state.clinics
    }
    by_asst_date_tasks: dict[tuple[str, str], list[_Task]] = {}
    seen_task_keys: set[tuple[str, str, str]] = set()

    for adj in adjacent_states:
        if (adj.year, adj.month) == (state.year, state.month):
            continue
        res = adj.last_result if isinstance(adj.last_result, dict) else None
        clinic_asgn = (res.get("clinic_assignments") or {}) if res else {}

        for c in adj.active_clinics():
            doc_code = normalize_doctor_code(c.doctor_code)
            if (
                c.id in state_clinic_ids
                or (c.date, c.period, doc_code, c.start_time, c.end_time) in state_clinic_keys
            ):
                continue
            names = clinic_asgn.get(c.id) if res else None
            if names is None:
                names = c.locked_assistants
            s_m, e_m = hhmm_to_min(c.start_time), hhmm_to_min(c.end_time)
            ext_t = _Task(
                task_id=c.id,
                task_type="clinic",
                date=c.date,
                period=c.period,
                week=week_index_for_date(c.date),
                start_time=c.start_time,
                end_time=c.end_time,
                start_min=s_m,
                end_min=e_m,
                duration_min=max(0, e_m - s_m),
                target_label=c.id,
                doctor_code=doc_code,
            )
            for name in dict.fromkeys(names or []):
                dedup_k = (name, c.date, f"clinic:{c.id}:{c.date}:{c.period}:{doc_code}:{c.start_time}:{c.end_time}")
                if dedup_k in seen_task_keys:
                    continue
                seen_task_keys.add(dedup_k)
                by_asst_date_tasks.setdefault((name, c.date), []).append(ext_t)

    return by_asst_date_tasks


def _compute_sun_sat_external_loads(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
) -> dict[tuple[str, str], tuple[int, int]]:
    """Compute (ext_counted_clinics, ext_union_minutes) keyed by (assistant_name, sun_sat_week_key)."""
    by_asst_date_tasks = _collect_external_tasks_by_asst_date(state, adjacent_states)
    if not by_asst_date_tasks:
        return {}

    counts_by_aw: dict[tuple[str, str], int] = {}
    minutes_by_aw: dict[tuple[str, str], int] = {}
    for (name, date_str), d_tasks in by_asst_date_tasks.items():
        wk = week_key_for_date(date_str)
        aw_key = (name, wk)
        counts_by_aw[aw_key] = counts_by_aw.get(aw_key, 0) + _count_tasks_clinics(state, d_tasks)
        minutes_by_aw[aw_key] = minutes_by_aw.get(aw_key, 0) + _task_union_minutes(d_tasks)

    all_keys = set(counts_by_aw.keys()) | set(minutes_by_aw.keys())
    return {
        k: (counts_by_aw.get(k, 0), minutes_by_aw.get(k, 0))
        for k in all_keys
    }


def _effective_week_clinic_cap(
    state: AppState,
    asst: Assistant,
    quota: WeekQuota,
    solve_mode: str = "trial",
) -> int:
    """Return effective upper clinic cap for `asst` in Sun-Sat week `quota`."""
    bonus = 2 if getattr(quota, "no_off_override", False) else 0
    if solve_mode in ("formal", "diagnostic"):
        return quota.required_clinics + bonus
    cap = min(quota.required_clinics, max(0, int(asst.weekly_target_clinics)))
    if quota.has_national_holiday:
        cap = min(cap, max(0, int(state.holiday_weekly_clinic_cap)))
    return cap + bonus


def _blocking_whole_day_leave(state: AppState, assistant_name: str, date_str: str) -> Optional[str]:
    """Return '特休' | '排休' | '排休／特休' if assistant has whole-day 排休/特休 on `date_str`."""
    asst = state.assistants.get(assistant_name)
    if asst is None:
        return None
    has_sched = date_str in asst.scheduled_off_dates
    has_annual = date_str in asst.annual_leave_dates
    if has_sched and has_annual:
        return "排休／特休"
    if has_annual:
        return "特休"
    if has_sched:
        return "排休"
    return None


def _build_tasks(state: AppState, include_disallowed: bool = False) -> list[_Task]:
    """Build active clinic tasks only (counter and duty roles are retired from active scheduling)."""
    tasks: list[_Task] = []

    for c in state.active_clinics(include_disallowed=include_disallowed):
        s_min = hhmm_to_min(c.start_time)
        e_min = hhmm_to_min(c.end_time)
        doc_code = normalize_doctor_code(c.doctor_code)
        tasks.append(
            _Task(
                task_id=c.id,
                task_type="clinic",
                date=c.date,
                period=c.period,
                week=week_index_for_date(c.date),
                start_time=c.start_time,
                end_time=c.end_time,
                start_min=s_min,
                end_min=e_min,
                duration_min=max(0, e_min - s_min),
                target_label=_clinic_label(state, c),
                doctor_code=doc_code,
                role_type=None,
                allow_concurrent_chairside=False,
                min_staff=c.min_staff,
                desired_staff=c.effective_desired_staff,
                min_independent=c.min_independent,
                designated_candidates=list(c.designated_candidates),
                designated_min_count=c.designated_min_count,
                preferred_assistants=list(c.preferred_assistants),
                extra_support=c.extra_support,
                is_high_load=c.is_high_load,
                locked_assistants=list(c.locked_assistants),
            )
        )

    return tasks


def _tasks_conflict(t1: _Task, t2: _Task) -> bool:
    """Return True if one assistant cannot simultaneously hold both t1 and t2."""
    if t1.task_id == t2.task_id or t1.date != t2.date:
        return False
    if not intervals_overlap(t1.start_min, t1.end_min, t2.start_min, t2.end_min):
        return False
    # Clinic vs Role with allow_concurrent_chairside=True is allowed
    if t1.task_type == "clinic" and t2.task_type == "role" and t2.allow_concurrent_chairside:
        return False
    if t2.task_type == "clinic" and t1.task_type == "role" and t1.allow_concurrent_chairside:
        return False
    return True


def _is_qualified(asst: Assistant, task: _Task) -> bool:
    if not asst.can_work_period(task.period):
        return False
    if task.task_type == "clinic":
        doc_code = normalize_doctor_code(task.doctor_code or "")
        return doc_code in {normalize_doctor_code(d) for d in asst.qualified_doctors}
    if task.role_type in ("counter", "duty"):
        return False
    return True


def _blocking_unavailabilities(state: AppState, assistant_name: str, task: _Task):
    return [
        u
        for u in state.unavailabilities
        if u.assistant_name == assistant_name
        and u.date == task.date
        and u.overlaps_interval(task.start_time, task.end_time)
    ]


# ---------------------------------------------------------------------------
# Lock Validation & Real-Time Manual Check
# ---------------------------------------------------------------------------

def _evaluate_task_for_assistant(
    state: AppState,
    task: _Task,
    asst: Assistant,
    held_tasks: list[_Task],
    ext_loads: Optional[dict[tuple[str, str], tuple[int, int]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
    solve_mode: str = "trial",
    check_day_pattern: bool = False,
) -> dict[str, Any]:
    """Shared hard/soft feasibility evaluation across manual check, standby, and gap backup ranking."""
    slot_allowed, slot_reason = is_clinic_slot_allowed(task.date, task.period)
    qualified = _is_qualified(asst, task)
    whole_day_leave = _blocking_whole_day_leave(state, asst.name, task.date)
    leaves = _blocking_unavailabilities(state, asst.name, task)

    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    ext_day_tasks = ext_tasks_by_asst_date.get((asst.name, task.date), [])
    same_day = [ot for ot in held_tasks if ot.task_id != task.task_id and ot.date == task.date]
    overlapping = [ot for ot in same_day + ext_day_tasks if _tasks_conflict(task, ot)]
    new_day_clinics = (
        0
        if (asst.is_trainee or task.task_type != "clinic")
        else _count_tasks_clinics(
            state,
            [ot for ot in same_day + ext_day_tasks if ot.task_type == "clinic"] + [task],
        )
    )
    over_day_clinics = (
        0 if (asst.is_trainee or task.task_type != "clinic") else max(0, new_day_clinics - HARD_DAILY_CLINIC_CAP)
    )

    wk = week_key_for_date(task.date)
    same_wk_tasks: list[_Task] = []
    same_wk_dates: dict[str, list[_Task]] = {}
    for ot in held_tasks:
        if ot.task_id == task.task_id:
            continue
        if week_key_for_date(ot.date) == wk:
            same_wk_tasks.append(ot)
            same_wk_dates.setdefault(ot.date, []).append(ot)

    if ext_loads is None:
        ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    ext_c, ext_min = ext_loads.get((asst.name, wk), (0, 0))

    day_min = _task_union_minutes(same_day + ext_day_tasks)
    new_day_min = _task_union_minutes(same_day + ext_day_tasks + [task])
    added_min = max(0, new_day_min - day_min)

    in_wk_inc_min = 0
    for d_s, dl in same_wk_dates.items():
        ext_d = ext_tasks_by_asst_date.get((asst.name, d_s), [])
        ext_d_min = _task_union_minutes(ext_d)
        in_wk_inc_min += max(0, _task_union_minutes(dl + ext_d) - ext_d_min)
    total_wk_min = ext_min + in_wk_inc_min
    new_wk_min = total_wk_min + added_min

    eff_d_max_h = state.effective_daily_max_hours(asst)
    eff_w_max_h = state.effective_weekly_max_hours(asst)
    max_day_min = int(round(eff_d_max_h * 60))
    max_week_min = int(round(eff_w_max_h * 60))

    w_clinics = sum(
        _count_tasks_clinics(
            state,
            ext_tasks_by_asst_date.get((asst.name, d_s), []) + same_wk_dates.get(d_s, []),
        )
        for d_s in week_dates_sun_sat(wk)
    )
    new_same_wk_dates = {k: list(v) for k, v in same_wk_dates.items()}
    new_same_wk_dates.setdefault(task.date, []).append(task)
    new_w_clinics = sum(
        _count_tasks_clinics(
            state,
            ext_tasks_by_asst_date.get((asst.name, d_s), []) + new_same_wk_dates.get(d_s, []),
        )
        for d_s in week_dates_sun_sat(wk)
    )
    adds_clinic_count = new_w_clinics > w_clinics

    quota = compute_assistant_week_quota(state, asst, wk, adjacent_states=adjacent_states)
    w_cap = _effective_week_clinic_cap(state, asst, quota, solve_mode=solve_mode)
    is_hol_week = quota.has_national_holiday
    bonus = 2 if getattr(quota, "no_off_override", False) else 0
    ceiling_w_cap = (
        (max(0, HARD_WEEKLY_CLINIC_CAP - quota.holiday_credit) if is_hol_week else HARD_WEEKLY_CLINIC_CAP)
        + bonus
    )

    over_day_min = max(0, new_day_min - max_day_min)
    over_week_min = max(0, new_wk_min - max_week_min)
    over_week_clinics = (
        0 if asst.is_trainee else (max(0, new_w_clinics - w_cap) if adds_clinic_count else 0)
    )
    over_hard_week_clinics = (
        0 if asst.is_trainee else (max(0, new_w_clinics - ceiling_w_cap) if adds_clinic_count else 0)
    )
    pattern_reasons: list[str] = []
    if check_day_pattern and not asst.is_trainee and task.task_type == "clinic":
        workdates = set(week_workdates_mon_sat(wk))
        clinics_by_day = {
            d: [
                t for t in new_same_wk_dates.get(d, []) + ext_tasks_by_asst_date.get((asst.name, d), [])
                if t.task_type == "clinic"
            ]
            for d in workdates
        }
        if sum(bool(shifts) for shifts in clinics_by_day.values()) > max_work_days_for_week(state, asst, wk):
            pattern_reasons.append("加診會超過本週可工作天數")
        if task.date in clinics_by_day:
            day_clinics = clinics_by_day[task.date]
            eff_day_cnt = _count_tasks_clinics(state, day_clinics)
            if eff_day_cnt == 1:
                pattern_reasons.append("加診會形成單診日")
            periods = {t.period for t in day_clinics}
            if periods == {"AM", "EVE"}:
                pattern_reasons.append("加診會形成早晚拆班")
            if eff_day_cnt >= 3:
                day = dt.date.fromisoformat(task.date)
                neighbors = ((day + dt.timedelta(days=delta)).isoformat() for delta in (-1, 1))
                if any(_count_tasks_clinics(state, clinics_by_day.get(d, [])) >= 3 for d in neighbors):
                    pattern_reasons.append("加診會形成連續全天班")

    is_feasible = (
        slot_allowed
        and asst.active
        and not asst.archived
        and qualified
        and whole_day_leave is None
        and not leaves
        and not overlapping
        and not pattern_reasons
        and over_day_clinics == 0
        and over_day_min == 0
        and over_week_min == 0
        and over_week_clinics == 0
    )

    return {
        "qualified": qualified,
        "is_trainee": bool(asst.is_trainee),
        "whole_day_leave": whole_day_leave,
        "leaves": leaves,
        "overlapping": overlapping,
        "real_week_start": wk,
        "week_key": wk,
        "is_holiday_week": is_hol_week,
        "new_day_clinics": new_day_clinics,
        "daily_clinic_cap": HARD_DAILY_CLINIC_CAP,
        "over_day_clinics": over_day_clinics,
        "day_min": day_min,
        "new_day_min": new_day_min,
        "added_min": added_min,
        "total_week_min": total_wk_min,
        "new_week_min": new_wk_min,
        "eff_daily_max_hours": eff_d_max_h,
        "eff_weekly_max_hours": eff_w_max_h,
        "over_day_min": over_day_min,
        "over_week_min": over_week_min,
        "week_clinics": w_clinics,
        "new_week_clinics": new_w_clinics,
        "week_clinic_cap": w_cap,
        "ceiling_week_clinic_cap": ceiling_w_cap,
        "over_week_clinics": over_week_clinics,
        "over_hard_week_clinics": over_hard_week_clinics,
        "can_relax_day": (new_day_min <= int(round(HARD_DAILY_MAX_HOURS * 60))),
        "can_relax_week": (new_wk_min <= int(round(HARD_WEEKLY_MAX_HOURS * 60))),
        "slot_allowed": slot_allowed,
        "slot_reason": slot_reason,
        "pattern_reasons": pattern_reasons,
        "is_feasible": is_feasible,
        "can_fill_headcount": (not asst.is_trainee) and is_feasible,
    }


def _validate_locks_internal(
    state: AppState,
    tasks: list[_Task],
    adjacent_states: Optional[list[AppState]] = None,
    solve_mode: str = "trial",
) -> tuple[list[LockConflict], set[tuple[str, str]]]:
    """Validate all locks (Sun-Sat weeks, 排休/特休 whole-day blocks, counting rules & global hard ceilings)."""
    conflicts: list[LockConflict] = []
    candidate_locks_by_asst: dict[str, list[_Task]] = {}
    task_map = {t.task_id: t for t in tasks}
    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)

    # Pass 1: Existence, active status, qualification, whole-day 排休/特休, unavailability
    for task in tasks:
        seen_in_task: set[str] = set()
        for name in task.locked_assistants:
            if name in seen_in_task:
                continue
            seen_in_task.add(name)
            slot_ok, slot_reason = is_clinic_slot_allowed(task.date, task.period)
            if not slot_ok:
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason=slot_reason,
                    )
                )
                continue

            asst = state.assistants.get(name)
            if not asst or not asst.active or asst.archived:
                inactive_reason = (
                    "見習助理（預設不加入自動排班／目前未啟用）"
                    if (asst and asst.is_trainee and not asst.archived and not asst.active)
                    else "助理不存在或已停用"
                )
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason=inactive_reason,
                    )
                )
                continue

            if not _is_qualified(asst, task):
                if not asst.can_work_period(task.period):
                    p_zh = PERIOD_LABELS.get(task.period, task.period)
                    reason = f"已設定不上{p_zh}（{task.period}）"
                elif task.task_type == "clinic":
                    reason = f"未具備 {format_doctor_display(task.doctor_code or '')} 跟診資格"
                else:
                    role_zh = ROLE_TYPE_LABELS.get(task.role_type or "", "該職務")
                    reason = f"未具備{role_zh}資格"
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason=reason,
                    )
                )
                continue

            whole_day_leave = _blocking_whole_day_leave(state, name, task.date)
            if whole_day_leave is not None:
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason=f"與{whole_day_leave}衝突（全天禁止指派）",
                    )
                )
                continue

            leaves = _blocking_unavailabilities(state, name, task)
            if leaves:
                u = leaves[0]
                scope_label = (
                    "全天"
                    if u.scope == "ALL_DAY"
                    else f"{PERIOD_LABELS.get(u.scope, u.scope)} ({u.start_time}-{u.end_time})"
                )
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason=f"與請假衝突（{scope_label}）",
                        unavailability_id=u.id,
                    )
                )
                continue

            ext_day_tasks = ext_tasks_by_asst_date.get((name, task.date), [])
            ext_overlap = next(
                (et for et in ext_day_tasks if et.task_id == task.task_id or _tasks_conflict(task, et)),
                None,
            )
            if ext_overlap is not None:
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason=f"與跨月已排班時段重疊（{ext_overlap.target_label} {ext_overlap.start_time}-{ext_overlap.end_time}）",
                    )
                )
                continue

            candidate_locks_by_asst.setdefault(name, []).append(task)

    # Pass 2: Same-day time overlap & daily/Sun-Sat-week hours & clinic caps across locks
    valid_pairs: set[tuple[str, str]] = set()
    for name, locked_tasks in candidate_locks_by_asst.items():
        asst = state.assistants[name]
        locked_tasks.sort(key=lambda t: (t.date, t.start_min, t.end_min, t.task_id))

        # Check pairwise overlap conflicts
        invalid_ids: set[str] = set()
        for i in range(len(locked_tasks)):
            for j in range(i + 1, len(locked_tasks)):
                t1, t2 = locked_tasks[i], locked_tasks[j]
                if _tasks_conflict(t1, t2):
                    invalid_ids.add(t1.task_id)
                    invalid_ids.add(t2.task_id)
                    conflicts.append(
                        LockConflict(
                            task_id=t1.task_id,
                            date=t1.date,
                            period=t1.period,
                            target_label=t1.target_label,
                            assistant_name=name,
                            reason=f"與同日鎖定時段重疊（{t2.target_label} {t2.start_time}-{t2.end_time}）",
                        )
                    )
                    conflicts.append(
                        LockConflict(
                            task_id=t2.task_id,
                            date=t2.date,
                            period=t2.period,
                            target_label=t2.target_label,
                            assistant_name=name,
                            reason=f"與同日鎖定時段重疊（{t1.target_label} {t1.start_time}-{t1.end_time}）",
                        )
                    )

        non_overlapping = [t for t in locked_tasks if t.task_id not in invalid_ids]

        # Check daily and Sun-Sat weekly hours/clinic caps on remaining locks using interval union
        day_tasks_used: dict[str, list[_Task]] = {}
        wk_tasks_used: dict[tuple[str, str], list[_Task]] = {}

        eff_d_max_h = state.effective_daily_max_hours(asst)
        eff_w_max_h = state.effective_weekly_max_hours(asst)
        max_day_min = int(round(eff_d_max_h * 60))
        max_week_min = int(round(eff_w_max_h * 60))

        for t in non_overlapping:
            cur_day_list = day_tasks_used.get(t.date, [])
            ext_day_tasks = ext_tasks_by_asst_date.get((name, t.date), [])
            ext_day_min = _task_union_minutes(ext_day_tasks)
            new_day_min = _task_union_minutes(ext_day_tasks + cur_day_list + [t])
            if new_day_min > max_day_min:
                conflicts.append(
                    LockConflict(
                        task_id=t.task_id,
                        date=t.date,
                        period=t.period,
                        target_label=t.target_label,
                        assistant_name=name,
                        reason=f"鎖定總時數超過當日工時上限（{eff_d_max_h:.1f}h）",
                    )
                )
                continue

            wk = week_key_for_date(t.date)
            ext_c, ext_min = ext_loads.get((name, wk), (0, 0))
            cur_wk_inc = sum(
                max(
                    0,
                    _task_union_minutes(ext_tasks_by_asst_date.get((name, _d), []) + d_list)
                    - _task_union_minutes(ext_tasks_by_asst_date.get((name, _d), [])),
                )
                for (w_k, _d), d_list in wk_tasks_used.items()
                if w_k == wk
            )
            cur_wk_total = ext_min + cur_wk_inc
            cur_day_inc = max(0, _task_union_minutes(ext_day_tasks + cur_day_list) - ext_day_min)
            new_day_inc = max(0, new_day_min - ext_day_min)
            new_wk_total = cur_wk_total - cur_day_inc + new_day_inc
            if new_wk_total > max_week_min:
                conflicts.append(
                    LockConflict(
                        task_id=t.task_id,
                        date=t.date,
                        period=t.period,
                        target_label=t.target_label,
                        assistant_name=name,
                        reason=f"鎖定總時數超過週（{format_week_label(wk, include_cycle=False)}）工時上限（{eff_w_max_h:.1f}h）",
                    )
                )
                continue

            prev_by_date: dict[str, list[_Task]] = {}
            for (w_k, _d), d_list in wk_tasks_used.items():
                if w_k == wk:
                    prev_by_date[_d] = d_list
            prev_wk_total_cnt = sum(
                _count_tasks_clinics(
                    state,
                    ext_tasks_by_asst_date.get((name, d_s), []) + prev_by_date.get(d_s, []),
                )
                for d_s in week_dates_sun_sat(wk)
            )
            new_by_date = {k: list(v) for k, v in prev_by_date.items()}
            new_by_date.setdefault(t.date, []).append(t)
            w_clinic_cnt = sum(
                _count_tasks_clinics(
                    state,
                    ext_tasks_by_asst_date.get((name, d_s), []) + new_by_date.get(d_s, []),
                )
                for d_s in week_dates_sun_sat(wk)
            )
            if not asst.is_trainee and t.task_type == "clinic":
                day_c_cnt = _count_tasks_clinics(
                    state,
                    [ot for ot in (ext_day_tasks + cur_day_list) if ot.task_type == "clinic"] + [t],
                )
                if day_c_cnt > HARD_DAILY_CLINIC_CAP:
                    conflicts.append(
                        LockConflict(
                            task_id=t.task_id,
                            date=t.date,
                            period=t.period,
                            target_label=t.target_label,
                            assistant_name=name,
                            reason=f"鎖定總診數超過當日診數上限（{HARD_DAILY_CLINIC_CAP} 診）",
                        )
                    )
                    continue
            quota = compute_assistant_week_quota(state, asst, wk, adjacent_states=adjacent_states)
            w_cap = _effective_week_clinic_cap(state, asst, quota, solve_mode=solve_mode)

            if (
                solve_mode != "diagnostic"
                and not asst.is_trainee
                and w_clinic_cnt > prev_wk_total_cnt
                and w_clinic_cnt > w_cap
            ):
                hol_note = "（國定假日週）" if quota.has_national_holiday else ""
                conflicts.append(
                    LockConflict(
                        task_id=t.task_id,
                        date=t.date,
                        period=t.period,
                        target_label=t.target_label,
                        assistant_name=name,
                        reason=f"鎖定總診數超過 {format_week_label(wk, include_cycle=False)} 上限{hol_note}（{w_cap} 診）",
                    )
                )
                continue

            if not asst.is_trainee and t.task_type == "clinic":
                mon_sat_set = set(week_workdates_mon_sat(wk))
                if t.date in mon_sat_set:
                    max_work_days = max_work_days_for_week(state, asst, wk)
                    prev_worked_days = {
                        d_s
                        for d_s in mon_sat_set
                        if any(
                            ot.task_type == "clinic"
                            for ot in (ext_tasks_by_asst_date.get((name, d_s), []) + prev_by_date.get(d_s, []))
                        )
                    }
                    new_worked_days = prev_worked_days | {t.date}
                    if len(new_worked_days) > len(prev_worked_days) and len(new_worked_days) > max_work_days:
                        conflicts.append(
                            LockConflict(
                                task_id=t.task_id,
                                date=t.date,
                                period=t.period,
                                target_label=t.target_label,
                                assistant_name=name,
                                reason=(
                                    f"超過 {format_week_label(wk, include_cycle=False)} 上班日上限"
                                    f"（最多 {max_work_days} 天，每週須保留至少 1 天排休）"
                                ),
                            )
                        )
                        continue

            day_tasks_used.setdefault(t.date, []).append(t)
            wk_tasks_used.setdefault((wk, t.date), []).append(t)
            valid_pairs.add((name, t.task_id))

    # Deduplicate exact identical conflict messages
    dedup: list[LockConflict] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for c in conflicts:
        k = (c.task_id, c.assistant_name, c.reason)
        if k not in seen_keys:
            seen_keys.add(k)
            dedup.append(c)
    _ = task_map
    return dedup, valid_pairs


def validate_locks(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
    solve_mode: str = "trial",
) -> list[LockConflict]:
    """Return all lock conflicts in the current AppState."""
    tasks = _build_tasks(state, include_disallowed=True)
    conflicts, _ = _validate_locks_internal(
        state, tasks, adjacent_states=adjacent_states, solve_mode=solve_mode
    )
    return conflicts


def check_manual_assignment(
    state: AppState,
    task_id: str,
    assistant_name: str,
    current_assignments: Optional[dict[str, list[str]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
    solve_mode: str = "trial",
) -> list[str]:
    """Real-time conflict check before manually assigning/locking an assistant to a task."""
    warnings: list[str] = []
    tasks = _build_tasks(state, include_disallowed=True)
    task_map = {t.task_id: t for t in tasks}
    target = task_map.get(task_id)
    if target is None:
        return [f"找不到門診或職務項目：{task_id}"]

    asst = state.assistants.get(assistant_name)
    if not asst:
        return [f"找不到助理：{assistant_name}"]
    if not asst.active or asst.archived:
        if asst.is_trainee and not asst.archived and not asst.active:
            warnings.append(f"{assistant_name} 目前為見習／未啟用狀態（預設不加入排班）")
        else:
            warnings.append(f"{assistant_name} 目前為停用或封存狀態")

    # Collect other tasks currently held by assistant_name (from current_assignments or locks)
    held_task_ids: set[str] = set()
    if current_assignments is not None:
        for tid, names in current_assignments.items():
            if tid != task_id and assistant_name in names:
                held_task_ids.add(tid)
    for t in tasks:
        if t.task_id != task_id and assistant_name in t.locked_assistants:
            held_task_ids.add(t.task_id)

    held_tasks = [task_map[tid] for tid in held_task_ids if tid in task_map]
    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    ev = _evaluate_task_for_assistant(
        state,
        target,
        asst,
        held_tasks,
        ext_loads=ext_loads,
        adjacent_states=adjacent_states,
        solve_mode=solve_mode,
    )

    if not ev["slot_allowed"]:
        warnings.append(ev["slot_reason"])

    if not ev["qualified"]:
        if not asst.can_work_period(target.period):
            p_zh = PERIOD_LABELS.get(target.period, target.period)
            warnings.append(f"{assistant_name} 已設定不上{p_zh}（{target.period}）")
        elif target.task_type == "clinic":
            warnings.append(
                f"{assistant_name} 未具備 {format_doctor_display(target.doctor_code or '')} 跟診資格"
            )
        else:
            role_zh = ROLE_TYPE_LABELS.get(target.role_type or "", "該職務")
            warnings.append(f"{assistant_name} 未具備{role_zh}資格")

    if ev["whole_day_leave"] is not None:
        warnings.append(f"與{ev['whole_day_leave']}衝突：{target.date} 全天禁止指派")

    for u in ev["leaves"]:
        scope_label = "全天" if u.scope == "ALL_DAY" else f"{u.scope} {u.start_time}-{u.end_time}"
        warnings.append(f"與請假衝突：{u.date} {scope_label}")

    for other in ev["overlapping"]:
        warnings.append(
            f"時段重疊：{other.target_label} ({other.start_time}-{other.end_time})"
        )

    if ev["over_day_clinics"] > 0:
        warnings.append(
            f"超過當日診數上限：合計 {ev['new_day_clinics']} 診 > {ev['daily_clinic_cap']} 診"
        )
    if ev["over_day_min"] > 0:
        warnings.append(
            f"超過當日工時上限：合計 {ev['new_day_min'] / 60:.1f}h > {ev['eff_daily_max_hours']:.1f}h"
        )
    if ev["over_week_min"] > 0:
        warnings.append(
            f"超過當週工時上限（{format_week_label(ev['week_key'], include_cycle=False)}）：合計 {ev['new_week_min'] / 60:.1f}h > {ev['eff_weekly_max_hours']:.1f}h"
        )
    if ev["over_week_clinics"] > 0:
        hol_tag = "（國定假日週）" if ev["is_holiday_week"] else ""
        warnings.append(
            f"超過當週診數上限{hol_tag}（{format_week_label(ev['week_key'], include_cycle=False)}）：合計 {ev['new_week_clinics']} 診 > {ev['week_clinic_cap']} 診"
        )

    return warnings


# ---------------------------------------------------------------------------
# CP-SAT Model Builder & 2-Stage Solver
# ---------------------------------------------------------------------------

def _is_proviso_11_eligible_quota(quota: WeekQuota) -> bool:
    """Surplus-11 proviso applies ONLY to unreduced full 12-clinic weeks (never holiday or annual-leave reduced weeks)."""
    return (
        quota.data_complete
        and not quota.negative_target
        and quota.required_clinics == HARD_WEEKLY_CLINIC_CAP
        and quota.annual_leave_days == 0
        and quota.holiday_credit == 0
    )


def _build_base_model(
    state: AppState,
    tasks: list[_Task],
    valid_locks: set[tuple[str, str]],
    adjacent_states: Optional[list[AppState]] = None,
    solve_mode: str = "trial",
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
    include_single_day_vars: bool = True,
):
    model = cp_model.CpModel()
    active_assts = state.active_assistants()
    asst_names = [a.name for a in active_assts]
    asst_map = {a.name: a for a in active_assts}
    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    counting_rules = _get_counting_rules(state)
    duty_counts = False
    combined_1630 = counting_rules["handoff_1630_count_mode"] == "combined"
    min_one_avail_day = bool(counting_rules["require_min_one_clinic_on_available_day"])

    resolved_target_weeks = _resolve_target_week_keys(state, tasks, target_week_keys)
    target_week_set = set(resolved_target_weeks)

    # x[(a_name, task_id)] = BoolVar
    x: dict[tuple[str, str], cp_model.IntVar] = {}
    eligible_assts_by_task: dict[str, list[str]] = {t.task_id: [] for t in tasks}
    eligible_tasks_by_asst: dict[str, list[_Task]] = {a.name: [] for a in active_assts}

    for t in tasks:
        if not is_clinic_slot_allowed(t.date, t.period)[0]:
            continue
        for a in active_assts:
            if not _is_qualified(a, t):
                continue
            if a.is_trainee and (a.name, t.task_id) not in valid_locks:
                continue
            if is_assistant_off_on_date(state, a.name, t.date):
                continue
            if _blocking_unavailabilities(state, a.name, t):
                continue
            ext_day_tasks = ext_tasks_by_asst_date.get((a.name, t.date), [])
            if (
                any(et.task_id == t.task_id or _tasks_conflict(t, et) for et in ext_day_tasks)
                and (a.name, t.task_id) not in valid_locks
            ):
                continue
            var = model.NewBoolVar(f"x_{a.name}_{t.task_id}")
            x[(a.name, t.task_id)] = var
            eligible_assts_by_task[t.task_id].append(a.name)
            eligible_tasks_by_asst[a.name].append(t)

    # Enforce conflict-free locks
    for a_name, tid in valid_locks:
        if (a_name, tid) in x:
            model.Add(x[(a_name, tid)] == 1)

    # Overlap constraints & exact interval-union billable duration per assistant (Sun-Sat weeks)
    all_weeks = month_week_indices(state.year, state.month, {t.week for t in tasks})
    all_sun_sat_weeks = sorted(target_week_set | {week_key_for_date(t.date) for t in tasks})

    billable_vars_by_asst_date: dict[tuple[str, str], list[tuple[int, cp_model.IntVar]]] = {}
    billable_vars_by_asst_week: dict[tuple[str, int], list[tuple[int, cp_model.IntVar]]] = {}
    billable_vars_by_asst_wk: dict[tuple[str, str], list[tuple[int, cp_model.IntVar]]] = {}
    clinic_vars_by_asst_week: dict[tuple[str, int], list[cp_model.IntVar]] = {}
    clinic_vars_by_asst_wk: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    duty_clinic_vars_by_asst_wk: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    handoff_deduct_by_asst_wk: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    handoff_1630_break_vars: list[cp_model.IntVar] = []
    shortfall_vars: dict[tuple[str, str], cp_model.IntVar] = {}
    over_quota_vars: dict[tuple[str, str], cp_model.IntVar] = {}
    proviso_drop_vars: dict[tuple[str, str], cp_model.IntVar] = {}
    upper_cap_shortfall_vars: dict[tuple[str, str], cp_model.IntVar] = {}
    no_off_extra_vars: dict[tuple[str, str], cp_model.IntVar] = {}
    single_clinic_day_vars: list[cp_model.IntVar] = []
    single_clinic_day_vars_by_asst_wk: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    single_clinic_day_entries: list[tuple[str, str, str, cp_model.IntVar]] = []
    relax_single_day_keys: set[tuple[str, str]] = set()
    relax_single_day_dates: set[tuple[str, str]] = set()
    split_am_eve_vars: list[cp_model.IntVar] = []
    full_day_vars_by_asst_wk: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    full_day_var_by_asst_date: dict[tuple[str, str], cp_model.IntVar] = {}
    consec_full_vars: list[Any] = []
    hard_consec_full_vars: list[Any] = []
    full_to_am_vars: list[Any] = []
    full_to_work_vars: list[Any] = []
    ext_full_days_by_asst_wk: dict[tuple[str, str], int] = {}
    min_full_days_by_asst_wk: dict[tuple[str, str], int] = {}
    excess_full_weight_by_asst_wk: dict[tuple[str, str], int] = {}
    day_worked_var_by_asst_date: dict[tuple[str, str], cp_model.IntVar] = {}
    unmet_avail_day_conflicts: list[LockConflict] = []
    proviso_enabled = bool(state.counting_rules.get("allow_surplus_11_proviso", True))
    severe_surplus_weeks: set[str] = set()
    if solve_mode == "formal" and proviso_enabled:
        wk_metrics = _compute_week_supply_metrics(
            state, resolved_target_weeks, adjacent_states=adjacent_states
        )
        severe_surplus_weeks = {wk for wk, m in wk_metrics.items() if m["is_severe_surplus"]}
    open_clinic_dates = sorted(
        {
            t.date
            for t in tasks
            if t.task_type == "clinic" and is_clinic_slot_allowed(t.date, t.period)[0]
        }
    )
    clinic_vars_by_asst: dict[str, list[cp_model.IntVar]] = {n: [] for n in asst_names}
    eve_vars_by_asst: dict[str, list[cp_model.IntVar]] = {n: [] for n in asst_names}
    high_load_vars_by_asst: dict[str, list[cp_model.IntVar]] = {n: [] for n in asst_names}

    for a in active_assts:
        a_tasks = eligible_tasks_by_asst[a.name]
        max_day_min = int(round(state.effective_daily_max_hours(a) * 60))
        merged_sched_offs = set(a.scheduled_off_dates)
        for adj in (adjacent_states or []):
            adj_a = adj.assistants.get(a.name)
            if adj_a is not None:
                merged_sched_offs.update(adj_a.scheduled_off_dates)
        two_off_weeks = {
            wk
            for wk in all_sun_sat_weeks
            if len(merged_sched_offs & set(week_workdates_mon_sat(wk))) >= 2
        }
        by_date: dict[str, list[_Task]] = {}
        for t in a_tasks:
            by_date.setdefault(t.date, []).append(t)

        for date_str, d_tasks in by_date.items():
            # Pairwise non-overlap (using greedy clique packing for speed)
            n = len(d_tasks)
            adj: dict[int, set[int]] = {i: set() for i in range(n)}
            for i in range(n):
                for j in range(i + 1, n):
                    if _tasks_conflict(d_tasks[i], d_tasks[j]):
                        adj[i].add(j)
                        adj[j].add(i)

            # Cover all conflict edges with cliques
            uncovered_edges = {
                (i, j) for i in range(n) for j in adj[i] if i < j
            }
            while uncovered_edges:
                u, v = next(iter(uncovered_edges))
                clique = {u, v}
                common = adj[u] & adj[v]
                for cand in sorted(common):
                    if all(cand in adj[m] for m in clique):
                        clique.add(cand)
                model.Add(sum(x[(a.name, d_tasks[idx].task_id)] for idx in clique) <= 1)
                for p in clique:
                    for q in clique:
                        if p < q:
                            uncovered_edges.discard((p, q))

            date_wk = week_key_for_date(date_str)
            # Clinic stats counters
            for t in d_tasks:
                var = x[(a.name, t.task_id)]
                if t.task_type == "clinic":
                    clinic_vars_by_asst[a.name].append(var)
                    clinic_vars_by_asst_week.setdefault((a.name, t.week), []).append(var)
                    clinic_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(var)
                    if t.period == "EVE":
                        eve_vars_by_asst[a.name].append(var)
                    if t.is_high_load:
                        high_load_vars_by_asst[a.name].append(var)
                elif t.task_type == "role" and t.role_type == "duty" and duty_counts:
                    duty_clinic_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(var)

            # Combined 16:30 handoff pair deduction (Dr.I PM ending 16:30 + Dr.K PM starting 16:30 = 1 clinic)
            # Supports both pure-local pairs and cross-source (external + local) pairs on the same date.
            ext_day_tasks = ext_tasks_by_asst_date.get((a.name, date_str), [])
            day_handoff_terms: list[cp_model.IntVar] = []
            ext_handoff_cnt = (
                len(_find_1630_handoff_pairs(ext_day_tasks))
                if (combined_1630 and ext_day_tasks)
                else 0
            )
            if combined_1630:
                local_pairs = _find_1630_handoff_pairs(d_tasks)
                paired_loc_i = {id(ti) for ti, _ in local_pairs}
                paired_loc_k = {id(tk) for _, tk in local_pairs}
                for p_idx, (t_i, t_k) in enumerate(local_pairs):
                    hv = model.NewBoolVar(f"h1630_{a.name}_{date_str}_{p_idx}")
                    xi = x[(a.name, t_i.task_id)]
                    xk = x[(a.name, t_k.task_id)]
                    model.Add(hv <= xi)
                    model.Add(hv <= xk)
                    model.Add(hv >= xi + xk - 1)
                    handoff_deduct_by_asst_wk.setdefault((a.name, date_wk), []).append(hv)
                    day_handoff_terms.append(hv)
                    # Assistant continuity ("因爲助理不變"): strongly prefer Dr.I PM assistants stay for Dr.K 16:30
                    brk = model.NewBoolVar(f"h1630_brk_{a.name}_{date_str}_{p_idx}")
                    model.Add(brk >= xi - xk)
                    handoff_1630_break_vars.append(brk)

                if ext_day_tasks:
                    ext_pairs = _find_1630_handoff_pairs(ext_day_tasks)
                    used_ext_ids = {id(ti) for ti, _ in ext_pairs} | {id(tk) for _, tk in ext_pairs}
                    unmatched_ext_i = [
                        et
                        for et in ext_day_tasks
                        if et.task_type == "clinic"
                        and normalize_doctor_code(et.doctor_code or "") == "I"
                        and et.period == "PM"
                        and et.end_time == "16:30"
                        and id(et) not in used_ext_ids
                    ]
                    unmatched_ext_k = [
                        et
                        for et in ext_day_tasks
                        if et.task_type == "clinic"
                        and normalize_doctor_code(et.doctor_code or "") == "K"
                        and et.period == "PM"
                        and et.start_time == "16:30"
                        and id(et) not in used_ext_ids
                    ]
                    cand_loc_k = [
                        lt
                        for lt in d_tasks
                        if lt.task_type == "clinic"
                        and normalize_doctor_code(lt.doctor_code or "") == "K"
                        and lt.period == "PM"
                        and lt.start_time == "16:30"
                        and id(lt) not in paired_loc_k
                    ]
                    cand_loc_i = [
                        lt
                        for lt in d_tasks
                        if lt.task_type == "clinic"
                        and normalize_doctor_code(lt.doctor_code or "") == "I"
                        and lt.period == "PM"
                        and lt.end_time == "16:30"
                        and id(lt) not in paired_loc_i
                    ]
                    if unmatched_ext_i and cand_loc_k:
                        hv_k = model.NewBoolVar(f"h1630_exti_{a.name}_{date_str}")
                        model.AddMaxEquality(hv_k, [x[(a.name, tk.task_id)] for tk in cand_loc_k])
                        handoff_deduct_by_asst_wk.setdefault((a.name, date_wk), []).append(hv_k)
                        day_handoff_terms.append(hv_k)
                    if unmatched_ext_k and cand_loc_i:
                        hv_i = model.NewBoolVar(f"h1630_extk_{a.name}_{date_str}")
                        model.AddMaxEquality(hv_i, [x[(a.name, ti.task_id)] for ti in cand_loc_i])
                        handoff_deduct_by_asst_wk.setdefault((a.name, date_wk), []).append(hv_i)
                        day_handoff_terms.append(hv_i)

            # Exact interval-union minutes via elementary segments (deduplicated against external intervals)
            date_week = d_tasks[0].week
            pts = sorted(
                {t.start_min for t in d_tasks + ext_day_tasks}
                | {t.end_min for t in d_tasks + ext_day_tasks}
            )
            for k in range(len(pts) - 1):
                seg_s, seg_e = pts[k], pts[k + 1]
                seg_dur = seg_e - seg_s
                if seg_dur <= 0:
                    continue
                if any(et.start_min <= seg_s and et.end_min >= seg_e for et in ext_day_tasks):
                    continue
                covering = [t for t in d_tasks if t.start_min <= seg_s and t.end_min >= seg_e]
                if not covering:
                    continue
                if len(covering) == 1:
                    seg_vars = [x[(a.name, covering[0].task_id)]]
                else:
                    # If every pair in covering is mutually exclusive, sum(x) <= 1 so no BoolVar needed
                    all_exclusive = all(
                        _tasks_conflict(covering[i], covering[j])
                        for i in range(len(covering))
                        for j in range(i + 1, len(covering))
                    )
                    if all_exclusive:
                        seg_vars = [x[(a.name, ct.task_id)] for ct in covering]
                    else:
                        seg_v = model.NewBoolVar(f"seg_{a.name}_{date_str}_{seg_s}_{seg_e}")
                        model.AddMaxEquality(seg_v, [x[(a.name, ct.task_id)] for ct in covering])
                        seg_vars = [seg_v]

                for sv in seg_vars:
                    billable_vars_by_asst_date.setdefault((a.name, date_str), []).append(
                        (seg_dur, sv)
                    )
                    billable_vars_by_asst_week.setdefault((a.name, date_week), []).append(
                        (seg_dur, sv)
                    )
                    billable_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(
                        (seg_dur, sv)
                    )

            # Track per-day worked indicator (reused for hard weekly <= 5 working days & single-clinic-day avoidance)
            if not a.is_trainee:
                day_local_vars = [
                    x[(a.name, dt_t.task_id)]
                    for dt_t in d_tasks
                    if dt_t.task_type == "clinic"
                ]
                ext_day_cnt = sum(1 for et in ext_day_tasks if et.task_type == "clinic")
                day_has_any: Optional[cp_model.IntVar] = None
                if ext_day_cnt == 0 and day_local_vars:
                    if len(day_local_vars) == 1:
                        day_has_any = day_local_vars[0]
                    else:
                        day_has_any = model.NewBoolVar(f"day_any_{a.name}_{date_str}")
                        for lv in day_local_vars:
                            model.Add(day_has_any >= lv)
                        model.Add(day_has_any <= sum(day_local_vars))
                    day_worked_var_by_asst_date[(a.name, date_str)] = day_has_any

                eff_local_expr: Any = (
                    (sum(day_local_vars) if day_local_vars else 0)
                    - (sum(day_handoff_terms) if day_handoff_terms else 0)
                )
                eff_ext_cnt = max(0, ext_day_cnt - ext_handoff_cnt)
                if eff_ext_cnt >= HARD_DAILY_CLINIC_CAP:
                    if day_local_vars:
                        model.Add(eff_local_expr <= 0)
                elif len(day_local_vars) + eff_ext_cnt > HARD_DAILY_CLINIC_CAP:
                    model.Add(eff_local_expr + eff_ext_cnt <= HARD_DAILY_CLINIC_CAP)

                if include_single_day_vars:
                    day_single_term: Any = 0
                    if eff_ext_cnt == 1:
                        if day_local_vars:
                            is_single = model.NewBoolVar(f"day_single_{a.name}_{date_str}")
                            model.Add(eff_local_expr + is_single >= 1)
                            single_clinic_day_vars.append(is_single)
                            single_clinic_day_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(is_single)
                            single_clinic_day_entries.append((a.name, date_wk, date_str, is_single))
                            day_single_term = is_single
                    elif eff_ext_cnt == 0 and day_local_vars:
                        if len(day_local_vars) == 1:
                            single_clinic_day_vars.append(day_local_vars[0])
                            single_clinic_day_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(
                                day_local_vars[0]
                            )
                            single_clinic_day_entries.append((a.name, date_wk, date_str, day_local_vars[0]))
                            day_single_term = day_local_vars[0]
                        else:
                            assert day_has_any is not None
                            is_single = model.NewBoolVar(f"day_single_{a.name}_{date_str}")
                            model.Add(2 * day_has_any - is_single <= eff_local_expr)
                            single_clinic_day_vars.append(is_single)
                            single_clinic_day_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(is_single)
                            single_clinic_day_entries.append((a.name, date_wk, date_str, is_single))
                            day_single_term = is_single

                    # LP-tight linear indicator for split AM+EVE without PM ("早+晚" -> prefer adjacent 早+午 or 午+晚)
                    am_tasks = [dt_t for dt_t in d_tasks if dt_t.task_type == "clinic" and dt_t.period == "AM"]
                    pm_tasks = [dt_t for dt_t in d_tasks if dt_t.task_type == "clinic" and dt_t.period == "PM"]
                    eve_tasks = [dt_t for dt_t in d_tasks if dt_t.task_type == "clinic" and dt_t.period == "EVE"]
                    ext_has_am = any(et.task_type == "clinic" and et.period == "AM" for et in ext_day_tasks)
                    ext_has_pm = any(et.task_type == "clinic" and et.period == "PM" for et in ext_day_tasks)
                    ext_has_eve = any(et.task_type == "clinic" and et.period == "EVE" for et in ext_day_tasks)
                    am_vars = [x[(a.name, dt_t.task_id)] for dt_t in am_tasks]
                    pm_vars = [x[(a.name, dt_t.task_id)] for dt_t in pm_tasks]
                    eve_vars = [x[(a.name, dt_t.task_id)] for dt_t in eve_tasks]
                    am_is_clique = len(am_vars) <= 1 or all(
                        _tasks_conflict(am_tasks[i], am_tasks[j])
                        for i in range(len(am_tasks))
                        for j in range(i + 1, len(am_tasks))
                    )
                    eve_is_clique = len(eve_vars) <= 1 or all(
                        _tasks_conflict(eve_tasks[i], eve_tasks[j])
                        for i in range(len(eve_tasks))
                        for j in range(i + 1, len(eve_tasks))
                    )
                    day_split_term: Any = 0
                    if (am_tasks or ext_has_am) and (eve_tasks or ext_has_eve):
                        if ext_has_am:
                            am_e: Any = 1
                        elif am_is_clique:
                            am_e = sum(am_vars)
                        else:
                            am_has = model.NewBoolVar(f"am_has_{a.name}_{date_str}")
                            model.AddMaxEquality(am_has, am_vars)
                            am_e = am_has
                        if ext_has_eve:
                            eve_e: Any = 1
                        elif eve_is_clique:
                            eve_e = sum(eve_vars)
                        else:
                            eve_has = model.NewBoolVar(f"eve_has_{a.name}_{date_str}")
                            model.AddMaxEquality(eve_has, eve_vars)
                            eve_e = eve_has
                        pm_e = (sum(pm_vars) if pm_vars else 0) + (1 if ext_has_pm else 0)
                        split_v = model.NewBoolVar(f"split_ae_{a.name}_{date_str}")
                        model.Add(split_v >= am_e + eve_e - pm_e - 1)
                        split_am_eve_vars.append(split_v)
                        day_split_term = split_v

                    # LP-tight linear indicator for 3-clinic full days (早中晚), using effective clinic count
                    day_full_term: Any = 0
                    day_capacity = len(day_local_vars) + ext_day_cnt
                    if day_capacity >= 3:
                        is_full = model.NewBoolVar(f"day_full_{a.name}_{date_str}")
                        day_count = eff_local_expr + eff_ext_cnt
                        model.Add(day_count <= 2 + (day_capacity - 2) * is_full)
                        model.Add(day_count >= 3 * is_full)
                        full_day_vars_by_asst_wk.setdefault((a.name, date_wk), []).append(is_full)
                        full_day_var_by_asst_date[(a.name, date_str)] = is_full
                        day_full_term = is_full

                    # Exact LP-tight period-parity cut: AM + EVE - PM <= single + 2*split + full
                    # Proves exact root LP lower bound on unavoidable full days in holiday/tight weeks.
                    if ext_day_cnt == 0 and day_local_vars and am_is_clique and eve_is_clique:
                        am_lin = sum(am_vars) if am_vars else 0
                        eve_lin = sum(eve_vars) if eve_vars else 0
                        pm_lin = sum(pm_vars) if pm_vars else 0
                        model.Add(am_lin + eve_lin - pm_lin <= day_single_term + 2 * day_split_term + day_full_term)

                    # Exact day-count parity equality when at most 3 clinics fit in max_day_min:
                    # sum(day_local_vars) == 2*day_has_any - day_single_term + day_full_term
                    # Implies exact weekly parity of (singles + full_days) vs total clinics (e.g. even R & 0 singles => even full_days).
                    if ext_day_cnt == 0 and day_local_vars and day_has_any is not None and not day_handoff_terms:
                        day_clinic_durs = sorted(
                            dt_t.duration_min for dt_t in d_tasks if dt_t.task_type == "clinic"
                        )
                        if len(day_clinic_durs) < 4 or sum(day_clinic_durs[:4]) > max_day_min:
                            model.Add(sum(day_local_vars) == 2 * day_has_any - day_single_term + day_full_term)
                            if len(day_local_vars) >= 3:
                                model.Add(day_single_term + day_full_term <= day_has_any)

        # Hard weekly working-day limit: at most 5 - annual (or 6 - annual when no-off override enabled)
        if not a.is_trainee:
            for wk in all_sun_sat_weeks:
                mon_sat = week_workdates_mon_sat(wk)
                max_work_days = max_work_days_for_week(state, a, wk)
                ext_worked_days = 0
                wk_day_worked_vars: list[cp_model.IntVar] = []
                for d_s in mon_sat:
                    if any(et.task_type == "clinic" for et in ext_tasks_by_asst_date.get((a.name, d_s), [])):
                        ext_worked_days += 1
                    elif (a.name, d_s) in day_worked_var_by_asst_date:
                        wk_day_worked_vars.append(day_worked_var_by_asst_date[(a.name, d_s)])
                if wk_day_worked_vars:
                    model.Add(sum(wk_day_worked_vars) <= max(0, max_work_days - ext_worked_days))

        # Count external-only 3-clinic full days and compute universal min_full_days synced with max_work_days
        if include_single_day_vars and not a.is_trainee:
            for (ea_name, ed_str), ed_tasks in ext_tasks_by_asst_date.items():
                if ea_name != a.name or ed_str in by_date:
                    continue
                if _count_tasks_clinics(state, [et for et in ed_tasks if et.task_type == "clinic"]) >= 3:
                    ed_wk = week_key_for_date(ed_str)
                    ext_full_days_by_asst_wk[(a.name, ed_wk)] = (
                        ext_full_days_by_asst_wk.get((a.name, ed_wk), 0) + 1
                    )
            for wk in resolved_target_weeks:
                quota_wk = compute_assistant_week_quota(state, a, wk, adjacent_states=adjacent_states)
                if not quota_wk.data_complete:
                    continue
                req_r = max(0, quota_wk.required_clinics)
                mon_sat = week_workdates_mon_sat(wk)
                max_work_days = max_work_days_for_week(state, a, wk)
                wk_caps: list[int] = []
                for d_s in mon_sat:
                    if is_assistant_off_on_date(state, a.name, d_s):
                        cap_d = 0
                    else:
                        elig_periods = {
                            t.period
                            for t in by_date.get(d_s, [])
                            if t.task_type == "clinic" and (a.name, t.task_id) in x
                        } | {
                            et.period
                            for et in ext_tasks_by_asst_date.get((a.name, d_s), [])
                            if et.task_type == "clinic"
                        }
                        cap_d = min(3, len(elig_periods))
                    wk_caps.append(cap_d)
                two_cap_sum = sum(sorted((min(2, cap_d) for cap_d in wk_caps), reverse=True)[:max_work_days])
                base_min_full = max(0, req_r - two_cap_sum)
                if is_assistant_week_no_off(state, a.name, wk):
                    base_min_full = max(2, base_min_full)
                min_full_days_by_asst_wk[(a.name, wk)] = base_min_full
                asst_wk_target = getattr(a, "weekly_target_clinics", HARD_WEEKLY_CLINIC_CAP)
                excess_full_weight_by_asst_wk[(a.name, wk)] = (
                    24_000
                    if (quota_wk.annual_leave_days > 0 or asst_wk_target < HARD_WEEKLY_CLINIC_CAP)
                    else 18_000
                )

            # Post-full-day recovery ("三診後不要接早午：隔天 OFF 優先，午+晚次之，早班強烈避免") — LP-tight linear encoding
            cand_full_dates: dict[str, Any] = {}
            for (fa_name, fd_str), f_var in full_day_var_by_asst_date.items():
                if fa_name == a.name:
                    cand_full_dates[fd_str] = f_var
            for (ea_name, ed_str), ed_tasks in ext_tasks_by_asst_date.items():
                if ea_name == a.name and ed_str not in cand_full_dates:
                    if _count_tasks_clinics(state, [et for et in ed_tasks if et.task_type == "clinic"]) >= 3:
                        cand_full_dates[ed_str] = 1

            f2wk_by_wk: dict[str, list[Any]] = {}
            mon_fri_full_by_wk: dict[str, list[Any]] = {}
            for d_str, is_full_d in sorted(cand_full_dates.items()):
                d_obj = dt.date.fromisoformat(d_str)
                if d_obj.weekday() >= 5:  # Sat -> Sun (clinic closed = OFF)
                    continue
                d_wk = week_key_for_date(d_str)
                mon_fri_full_by_wk.setdefault(d_wk, []).append(is_full_d)
                d_next = (d_obj + dt.timedelta(days=1)).isoformat()
                ext_next_clinics = [
                    et
                    for et in ext_tasks_by_asst_date.get((a.name, d_next), [])
                    if et.task_type == "clinic"
                ]
                ext_has_am_next = any(et.period == "AM" for et in ext_next_clinics)
                ext_day_cnt_next = len(ext_next_clinics)
                am_next_tasks = [
                    dt_t
                    for dt_t in by_date.get(d_next, [])
                    if dt_t.task_type == "clinic" and dt_t.period == "AM"
                ]
                am_next_vars = [x[(a.name, dt_t.task_id)] for dt_t in am_next_tasks]

                if am_next_vars or ext_has_am_next:
                    if ext_has_am_next:
                        am_next_e: Any = 1
                    elif len(am_next_vars) == 1 or all(
                        _tasks_conflict(am_next_tasks[i], am_next_tasks[j])
                        for i in range(len(am_next_tasks))
                        for j in range(i + 1, len(am_next_tasks))
                    ):
                        am_next_e = sum(am_next_vars)
                    else:
                        am_next_has = model.NewBoolVar(f"am_next_has_{a.name}_{d_str}")
                        model.AddMaxEquality(am_next_has, am_next_vars)
                        am_next_e = am_next_has

                    if isinstance(is_full_d, int):
                        if not ext_has_am_next:
                            full_to_am_vars.append(am_next_e)
                    elif ext_has_am_next:
                        full_to_am_vars.append(is_full_d)
                    else:
                        v_f2am = model.NewBoolVar(f"f2am_{a.name}_{d_str}")
                        model.Add(v_f2am >= is_full_d + am_next_e - 1)
                        full_to_am_vars.append(v_f2am)

                wk_next_var = day_worked_var_by_asst_date.get((a.name, d_next))
                if ext_day_cnt_next >= 1 or wk_next_var is not None:
                    if isinstance(is_full_d, int):
                        if ext_day_cnt_next == 0 and wk_next_var is not None:
                            full_to_work_vars.append(wk_next_var)
                            f2wk_by_wk.setdefault(d_wk, []).append(wk_next_var)
                        elif ext_day_cnt_next >= 1:
                            f2wk_by_wk.setdefault(d_wk, []).append(1)
                    elif ext_day_cnt_next >= 1:
                        full_to_work_vars.append(is_full_d)
                        f2wk_by_wk.setdefault(d_wk, []).append(is_full_d)
                    elif wk_next_var is not None:
                        v_f2wk = model.NewBoolVar(f"f2wk_{a.name}_{d_str}")
                        model.Add(v_f2wk >= is_full_d + wk_next_var - 1)
                        full_to_work_vars.append(v_f2wk)
                        f2wk_by_wk.setdefault(d_wk, []).append(v_f2wk)

                is_full_next = cand_full_dates.get(d_next)
                if is_full_next is not None:
                    cf_var: Any | None = None
                    if isinstance(is_full_d, int):
                        if not isinstance(is_full_next, int):
                            cf_var = is_full_next
                    elif isinstance(is_full_next, int):
                        cf_var = is_full_d
                    else:
                        v_cf = model.NewBoolVar(f"cfull_{a.name}_{d_str}")
                        model.Add(v_cf >= is_full_d + is_full_next - 1)
                        cf_var = v_cf
                    if cf_var is not None:
                        consec_full_vars.append(cf_var)
                        if d_wk not in two_off_weeks:
                            hard_consec_full_vars.append(cf_var)

            # LP-tight pigeonhole cut: Mon-Fri full days followed by Tue-Sat work >= #(Mon-Fri full) + #(Tue-Sat worked) - 5
            for d_wk, mf_fulls in mon_fri_full_by_wk.items():
                wk_f2wks = f2wk_by_wk.get(d_wk, [])
                if not wk_f2wks:
                    continue
                tue_sat = week_workdates_mon_sat(d_wk)[1:]  # 5 days: Tue..Sat
                tue_sat_terms: list[Any] = []
                for ts_d in tue_sat:
                    if any(et.task_type == "clinic" for et in ext_tasks_by_asst_date.get((a.name, ts_d), [])):
                        tue_sat_terms.append(1)
                    elif (a.name, ts_d) in day_worked_var_by_asst_date:
                        tue_sat_terms.append(day_worked_var_by_asst_date[(a.name, ts_d)])
                if tue_sat_terms:
                    model.Add(sum(wk_f2wks) >= sum(mf_fulls) + sum(tue_sat_terms) - 5)

        # Optional counting rule: >=1 clinic on ALL open available days (no 排休/特休), capped by remaining weekly quota & >=2 clinics/day rule
        if min_one_avail_day and not a.is_trainee:
            for wk in all_sun_sat_weeks:
                q_wk = compute_assistant_week_quota(state, a, wk, adjacent_states=adjacent_states)
                if solve_mode == "trial" and not q_wk.data_complete:
                    continue
                mon_sat = week_workdates_mon_sat(wk)
                ext_worked_dates = {
                    d_s
                    for d_s in mon_sat
                    if any(et.task_type == "clinic" for et in ext_tasks_by_asst_date.get((a.name, d_s), []))
                }
                rem_mwd = max(0, max_work_days_for_week(state, a, wk) - len(ext_worked_dates))
                ext_c_wk, _ = ext_loads.get((a.name, wk), (0, 0))
                if (
                    solve_mode == "formal"
                    and wk in target_week_set
                    and q_wk.data_complete
                    and not q_wk.no_off_override
                ):
                    eff_cap_wk = q_wk.required_clinics
                else:
                    eff_cap_wk = _effective_week_clinic_cap(state, a, q_wk, solve_mode=solve_mode)
                rem_cap_wk = max(0, eff_cap_wk - ext_c_wk)
                open_avail_dates = [
                    d_s
                    for d_s in mon_sat
                    if d_s in open_clinic_dates
                    and d_s not in ext_worked_dates
                    and not is_assistant_off_on_date(state, a.name, d_s)
                ]
                if not open_avail_dates or rem_mwd <= 0 or rem_cap_wk <= 0:
                    continue
                if solve_mode == "trial" and len(open_avail_dates) > rem_mwd:
                    continue
                max_days_by_cap = 1 if rem_cap_wk == 1 else (rem_cap_wk // 2)
                k_req = min(len(open_avail_dates), rem_mwd, max_days_by_cap)
                if k_req <= 0:
                    continue
                if rem_cap_wk == 1:
                    relax_single_day_keys.add((a.name, wk))
                if len(open_avail_dates) <= k_req:
                    for date_str in open_avail_dates:
                        day_clinic_vars = [
                            x[(a.name, dt_t.task_id)]
                            for dt_t in by_date.get(date_str, [])
                            if dt_t.task_type == "clinic"
                        ]
                        if day_clinic_vars:
                            day_c_tasks = [
                                dt_t for dt_t in by_date.get(date_str, []) if dt_t.task_type == "clinic"
                            ]
                            can_work_two = bool(ext_tasks_by_asst_date.get((a.name, date_str))) or rem_cap_wk == 1
                            if not can_work_two:
                                for i_t in range(len(day_c_tasks)):
                                    for j_t in range(i_t + 1, len(day_c_tasks)):
                                        ti_c, tj_c = day_c_tasks[i_t], day_c_tasks[j_t]
                                        if not _tasks_conflict(ti_c, tj_c) and {ti_c.period, tj_c.period} != {"AM", "EVE"}:
                                            if _count_tasks_clinics(state, [ti_c, tj_c]) >= 2:
                                                can_work_two = True
                                                break
                                    if can_work_two:
                                        break
                            if can_work_two:
                                model.Add(sum(day_clinic_vars) >= 1)
                        else:
                            unmet_avail_day_conflicts.append(
                                LockConflict(
                                    task_id=f"{date_str}_AVAIL_DAY",
                                    date=date_str,
                                    period="ALL",
                                    target_label="可用日至少一診規則",
                                    assistant_name=a.name,
                                    reason=f"可用日無可排診次（{date_str} 為開診日且未排休／特休，但無符合資格或時段之門診）",
                                )
                            )
                            if solve_mode in ("formal", "diagnostic"):
                                model.AddBoolOr([])
                else:
                    worked_avail_vars: list[Any] = []
                    for date_str in open_avail_dates:
                        wv = day_worked_var_by_asst_date.get((a.name, date_str))
                        if wv is not None:
                            worked_avail_vars.append(wv)
                    if len(worked_avail_vars) < k_req:
                        unmet_avail_day_conflicts.append(
                            LockConflict(
                                task_id=f"{wk}_AVAIL_DAYS",
                                date=open_avail_dates[0],
                                period="ALL",
                                target_label="可用日至少一診規則",
                                assistant_name=a.name,
                                reason=f"可用日可排日數不足（需至少 {k_req} 天有診，僅 {len(worked_avail_vars)} 天有符合資格之門診）",
                            )
                        )
                        if solve_mode in ("formal", "diagnostic"):
                            model.AddBoolOr([])
                    else:
                        model.Add(sum(worked_avail_vars) >= k_req)

        # Daily max hours constraint (enforcing global hard 9h ceiling, including external shifts on same date)
        for date_str in by_date:
            terms = billable_vars_by_asst_date.get((a.name, date_str), [])
            ext_day_min = _task_union_minutes(ext_tasks_by_asst_date.get((a.name, date_str), []))
            if terms:
                model.Add(sum(dur * v for dur, v in terms) <= max(0, max_day_min - ext_day_min))

        # Sun-Sat weekly hours & Weekly-12 clinic target/cap constraints (settled per week, zero cross-week compensation)
        max_week_min = int(round(state.effective_weekly_max_hours(a) * 60))
        for wk in all_sun_sat_weeks:
            ext_c, ext_min = ext_loads.get((a.name, wk), (0, 0))
            terms = billable_vars_by_asst_wk.get((a.name, wk), [])
            if terms:
                avail_min = max(0, max_week_min - ext_min)
                model.Add(sum(dur * v for dur, v in terms) <= avail_min)

            if not a.is_trainee:
                w_clinics = clinic_vars_by_asst_wk.get((a.name, wk), [])
                w_duties = duty_clinic_vars_by_asst_wk.get((a.name, wk), []) if duty_counts else []
                w_deducts = handoff_deduct_by_asst_wk.get((a.name, wk), []) if combined_1630 else []
                worked_expr = (
                    (sum(w_clinics) if w_clinics else 0)
                    + (sum(w_duties) if w_duties else 0)
                    - (sum(w_deducts) if w_deducts else 0)
                )
                total_week_expr = worked_expr + ext_c
                quota = compute_assistant_week_quota(state, a, wk, adjacent_states=adjacent_states)

                if solve_mode == "formal":
                    if wk in target_week_set and quota.data_complete:
                        if quota.negative_target:
                            model.Add(total_week_expr == 0)  # raw_target < 0 -> 數學例外歸 0 不排診，跳人工確認提示
                        elif is_capped_upper_bound_assistant(a):
                            model.Add(total_week_expr <= quota.required_clinics)
                            if quota.required_clinics > 0:
                                u_sf = model.NewIntVar(0, quota.required_clinics, f"ucap_sf_{a.name}_{wk}")
                                model.Add(u_sf >= quota.required_clinics - total_week_expr)
                                upper_cap_shortfall_vars[(a.name, wk)] = u_sf
                        elif quota.no_off_override:
                            model.Add(total_week_expr >= quota.required_clinics)
                            model.Add(total_week_expr <= quota.required_clinics + 2)
                            ext_v = model.NewIntVar(0, 2, f"nooff_ext_{a.name}_{wk}")
                            model.Add(ext_v >= total_week_expr - quota.required_clinics)
                            no_off_extra_vars[(a.name, wk)] = ext_v
                        elif proviso_enabled and wk in severe_surplus_weeks and _is_proviso_11_eligible_quota(quota):
                            model.Add(total_week_expr <= quota.required_clinics)
                            model.Add(total_week_expr >= quota.required_clinics - 1)
                            p11 = model.NewBoolVar(f"p11_{a.name}_{wk}")
                            model.Add(total_week_expr + p11 == quota.required_clinics)
                            proviso_drop_vars[(a.name, wk)] = p11
                        else:
                            model.Add(total_week_expr == quota.required_clinics)
                    elif w_clinics or w_duties or ext_c > 0:
                        w_cap = _effective_week_clinic_cap(state, a, quota, solve_mode="formal")
                        model.Add(total_week_expr <= w_cap)
                elif solve_mode == "diagnostic":
                    w_cap = _effective_week_clinic_cap(state, a, quota, solve_mode="diagnostic")
                    locked_wk_tasks = [
                        t
                        for t in eligible_tasks_by_asst[a.name]
                        if week_key_for_date(t.date) == wk and (a.name, t.task_id) in valid_locks
                    ]
                    locked_w_cnt = _count_tasks_clinics(state, locked_wk_tasks)
                    if w_clinics or w_duties or ext_c > 0:
                        model.Add(total_week_expr <= max(w_cap, ext_c + locked_w_cnt))
                    if wk in target_week_set and quota.data_complete:
                        sf_max = max(quota.required_clinics, HARD_WEEKLY_CLINIC_CAP, 30)
                        sf_var = model.NewIntVar(0, sf_max, f"sf_{a.name}_{wk}")
                        model.Add(sf_var >= quota.required_clinics - total_week_expr)
                        shortfall_vars[(a.name, wk)] = sf_var

                        ov_var = model.NewIntVar(0, sf_max, f"ov_{a.name}_{wk}")
                        model.Add(ov_var >= total_week_expr - quota.required_clinics)
                        over_quota_vars[(a.name, wk)] = ov_var
                else:
                    # "trial" mode: legacy upper-cap headroom behavior
                    w_cap = _effective_week_clinic_cap(state, a, quota, solve_mode="trial")
                    locked_wk_tasks = [
                        t
                        for t in eligible_tasks_by_asst[a.name]
                        if week_key_for_date(t.date) == wk and (a.name, t.task_id) in valid_locks
                    ]
                    locked_w_cnt = _count_tasks_clinics(state, locked_wk_tasks)
                    if w_clinics or w_duties:
                        model.Add(total_week_expr <= max(w_cap, ext_c + locked_w_cnt))

    # Task staffing, shortage, and completeness variables
    is_complete: dict[str, cp_model.IntVar] = {}
    short_min_vars: dict[str, cp_model.IntVar] = {}
    short_indep_vars: dict[str, cp_model.IntVar] = {}
    short_desig_vars: dict[str, cp_model.IntVar] = {}
    short_role_vars: dict[str, cp_model.IntVar] = {}
    short_desired_vars: dict[str, cp_model.IntVar] = {}
    clinic_overflow_vars: dict[str, tuple[cp_model.IntVar, cp_model.IntVar, cp_model.IntVar]] = {}

    for t in tasks:
        elig = eligible_assts_by_task[t.task_id]
        if t.task_type == "clinic":
            regular_elig = [n for n in elig if not asst_map[n].is_trainee]
            trainee_locked_cnt = sum(
                1 for n in elig if asst_map[n].is_trainee and (n, t.task_id) in valid_locks
            )
            regular_expr = sum(x[(n, t.task_id)] for n in regular_elig) if regular_elig else 0
            # Every doctor can have additional regular assistants assigned (min_staff/desired_staff are floors/targets, not hard upper caps)
            regular_cap = len(regular_elig)
            if regular_elig:
                model.Add(regular_expr <= regular_cap)
            cap = regular_cap + trainee_locked_cnt
            assigned_expr = sum(x[(n, t.task_id)] for n in elig) if elig else 0
            if elig:
                model.Add(assigned_expr <= cap)

            comp = model.NewBoolVar(f"comp_{t.task_id}")
            is_complete[t.task_id] = comp

            s_min = model.NewIntVar(0, t.min_staff, f"smin_{t.task_id}")
            model.Add(regular_expr + s_min >= t.min_staff)
            short_min_vars[t.task_id] = s_min

            indep_elig = [n for n in regular_elig if asst_map[n].is_independent]
            indep_expr = sum(x[(n, t.task_id)] for n in indep_elig) if indep_elig else 0
            s_indep = model.NewIntVar(0, t.min_independent, f"sind_{t.task_id}")
            model.Add(indep_expr + s_indep >= t.min_independent)
            short_indep_vars[t.task_id] = s_indep

            desig_set = set(t.designated_candidates)
            desig_elig = [n for n in regular_elig if n in desig_set]
            desig_expr = sum(x[(n, t.task_id)] for n in desig_elig) if desig_elig else 0
            s_desig = model.NewIntVar(0, t.designated_min_count, f"sdes_{t.task_id}")
            model.Add(desig_expr + s_desig >= t.designated_min_count)
            short_desig_vars[t.task_id] = s_desig

            # Completeness requires all 3 hard staffing thresholds met (trainees excluded)
            model.Add(regular_expr >= t.min_staff).OnlyEnforceIf(comp)
            model.Add(indep_expr >= t.min_independent).OnlyEnforceIf(comp)
            model.Add(desig_expr >= t.designated_min_count).OnlyEnforceIf(comp)

            # Soft desired / extra support gap (trainees excluded)
            s_des = model.NewIntVar(0, t.desired_staff, f"sdesired_{t.task_id}")
            model.Add(regular_expr + s_des >= t.desired_staff)
            short_desired_vars[t.task_id] = s_des

            # Piecewise overflow spread above desired_staff so forced Weekly-12 extras distribute evenly (+1, +2, +3)
            max_ov = max(0, len(regular_elig) - t.desired_staff)
            if max_ov > 0:
                ov1 = model.NewIntVar(0, max_ov, f"cov1_{t.task_id}")
                ov2 = model.NewIntVar(0, max_ov, f"cov2_{t.task_id}")
                ov3 = model.NewIntVar(0, max_ov, f"cov3_{t.task_id}")
                model.Add(ov1 >= regular_expr - t.desired_staff)
                model.Add(ov2 >= regular_expr - t.desired_staff - 1)
                model.Add(ov3 >= regular_expr - t.desired_staff - 2)
                clinic_overflow_vars[t.task_id] = (ov1, ov2, ov3)
        else:
            ext_assigned_on_slot = {
                name
                for (name, d_s), et_list in ext_tasks_by_asst_date.items()
                if d_s == t.date
                for et in et_list
                if et.task_id == t.task_id
            }
            ext_cnt = len(ext_assigned_on_slot)
            local_elig = [n for n in elig if n not in ext_assigned_on_slot]
            assigned_expr = sum(x[(n, t.task_id)] for n in local_elig) if local_elig else 0
            locked_valid_cnt = sum(1 for n in local_elig if (n, t.task_id) in valid_locks)
            cap = max(t.desired_staff, t.min_staff, locked_valid_cnt)
            remaining_min = max(0, t.min_staff - ext_cnt)
            remaining_cap = max(locked_valid_cnt, max(0, cap - ext_cnt))
            if local_elig:
                model.Add(assigned_expr <= remaining_cap)

            comp = model.NewBoolVar(f"comp_{t.task_id}")
            is_complete[t.task_id] = comp

            s_role = model.NewIntVar(0, remaining_min, f"srole_{t.task_id}")
            model.Add(assigned_expr + s_role >= remaining_min)
            short_role_vars[t.task_id] = s_role
            model.Add(assigned_expr >= remaining_min).OnlyEnforceIf(comp)

    # A feasible incumbent must satisfy these rules at every optimization stage.
    for violation in (*split_am_eve_vars, *hard_consec_full_vars):
        model.Add(violation == 0)
    for a_name, wk, d_str, v in single_clinic_day_entries:
        if (a_name, wk) not in relax_single_day_keys and (a_name, d_str) not in relax_single_day_dates:
            model.Add(v == 0)

    return {
        "model": model,
        "x": x,
        "is_complete": is_complete,
        "short_min": short_min_vars,
        "short_indep": short_indep_vars,
        "short_desig": short_desig_vars,
        "short_role": short_role_vars,
        "short_desired": short_desired_vars,
        "clinic_overflow_vars": clinic_overflow_vars,
        "shortfall_vars": shortfall_vars,
        "over_quota_vars": over_quota_vars,
        "proviso_drop_vars": proviso_drop_vars,
        "upper_cap_shortfall_vars": upper_cap_shortfall_vars,
        "no_off_extra_vars": no_off_extra_vars,
        "severe_surplus_weeks": severe_surplus_weeks,
        "single_clinic_day_vars": single_clinic_day_vars,
        "handoff_1630_break_vars": handoff_1630_break_vars,
        "split_am_eve_vars": split_am_eve_vars,
        "full_day_vars_by_asst_wk": full_day_vars_by_asst_wk,
        "consec_full_vars": consec_full_vars,
        "full_to_am_vars": full_to_am_vars,
        "full_to_work_vars": full_to_work_vars,
        "ext_full_days_by_asst_wk": ext_full_days_by_asst_wk,
        "min_full_days_by_asst_wk": min_full_days_by_asst_wk,
        "excess_full_weight_by_asst_wk": excess_full_weight_by_asst_wk,
        "unmet_avail_day_conflicts": unmet_avail_day_conflicts,
        "eligible_assts_by_task": eligible_assts_by_task,
        "clinic_vars_by_asst": clinic_vars_by_asst,
        "clinic_vars_by_asst_week": clinic_vars_by_asst_week,
        "clinic_vars_by_asst_wk": clinic_vars_by_asst_wk,
        "eve_vars_by_asst": eve_vars_by_asst,
        "high_load_vars_by_asst": high_load_vars_by_asst,
        "billable_vars_by_asst_date": billable_vars_by_asst_date,
        "billable_vars_by_asst_week": billable_vars_by_asst_week,
        "billable_vars_by_asst_wk": billable_vars_by_asst_wk,
        "all_sun_sat_weeks": all_sun_sat_weeks,
        "resolved_target_weeks": resolved_target_weeks,
        "ext_loads": ext_loads,
    }


def _configure_solver(time_limit_sec: float) -> cp_model.CpSolver:
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.0005, float(time_limit_sec))
    solver.parameters.num_search_workers = 8
    solver.parameters.random_seed = 42
    return solver


class _CancelCallback(cp_model.CpSolverSolutionCallback):
    def __init__(self, should_stop: Any):
        super().__init__()
        self._should_stop = should_stop

    def on_solution_callback(self) -> None:
        if self._should_stop and self._should_stop():
            self.StopSearch()


def _solve_with_cancel(
    solver: cp_model.CpSolver,
    model: cp_model.CpModel,
    should_stop: Any = None,
) -> int:
    """Solve `model` and interrupt CP-SAT cleanly even before any incumbent is found."""
    if should_stop is None:
        return solver.Solve(model)
    if should_stop():
        return cp_model.UNKNOWN
    cb = _CancelCallback(should_stop)
    done_ev = threading.Event()

    def _watch() -> None:
        while not done_ev.wait(0.05):
            try:
                if should_stop():
                    solver.StopSearch()
                    break
            except Exception:
                break

    watcher = threading.Thread(target=_watch, daemon=True)
    watcher.start()
    try:
        return solver.Solve(model, cb)
    finally:
        done_ev.set()
        watcher.join(timeout=0.5)


def _build_weekly_and_cycle_summaries(
    state: AppState,
    tasks: list[_Task],
    clinic_assignments: dict[str, list[str]],
    role_assignments: dict[str, list[str]],
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build exact Sun-Sat weekly_quota_rows, 4-week cycle_summary_rows, and shortfall_rows."""
    resolved_weeks = _resolve_target_week_keys(state, tasks, target_week_keys)
    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    active_assts = [a for a in state.active_assistants() if not a.is_trainee]
    proviso_enabled = bool(state.counting_rules.get("allow_surplus_11_proviso", True))
    combined_1630 = _get_counting_rules(state)["handoff_1630_count_mode"] == "combined"
    quota_cache: dict[tuple[str, str], Any] = {}
    wk_metrics = _compute_week_supply_metrics(
        state,
        resolved_weeks,
        adjacent_states=adjacent_states,
        quota_cache=quota_cache,
    )
    severe_surplus_weeks = {wk for wk, m in wk_metrics.items() if m["is_severe_surplus"]}
    wk_dates_map = {wk: week_dates_sun_sat(wk) for wk in resolved_weeks}

    tasks_by_asst_wk: dict[tuple[str, str], list[_Task]] = {}
    tasks_by_asst_date: dict[tuple[str, str], list[_Task]] = {}
    for t in tasks:
        assigned = (
            clinic_assignments.get(t.task_id, [])
            if t.task_type == "clinic"
            else role_assignments.get(t.task_id, [])
        )
        wk = week_key_for_date(t.date)
        for name in assigned:
            tasks_by_asst_wk.setdefault((name, wk), []).append(t)
            tasks_by_asst_date.setdefault((name, t.date), []).append(t)

    weekly_rows: list[dict[str, Any]] = []
    shortfall_rows: list[dict[str, Any]] = []
    by_asst_cycle: dict[tuple[str, int], list[dict[str, Any]]] = {}

    for asst in active_assts:
        for wk in resolved_weeks:
            quota = quota_cache.get((asst.name, wk))
            if quota is None:
                quota = compute_assistant_week_quota(state, asst, wk, adjacent_states=adjacent_states)
            wk_dates = wk_dates_map[wk]
            ext_c, ext_min = ext_loads.get((asst.name, wk), (0, 0))
            actual_clinics = 0
            inc_wk_min = 0
            for d_str in wk_dates:
                loc_d = tasks_by_asst_date.get((asst.name, d_str), [])
                ext_d = ext_tasks_by_asst_date.get((asst.name, d_str), [])
                if loc_d or ext_d:
                    day_tasks = loc_d + ext_d if (loc_d and ext_d) else (loc_d or ext_d)
                    actual_clinics += _count_tasks_clinics(
                        state,
                        day_tasks,
                        combined_1630=combined_1630,
                    )
                    if loc_d:
                        inc_wk_min += max(0, _task_union_minutes(day_tasks) - _task_union_minutes(ext_d))
            in_state_clinics = max(0, actual_clinics - ext_c)
            worked_hours = round((inc_wk_min + ext_min) / 60.0, 2)
            total_counted = actual_clinics + quota.annual_credit + quota.holiday_credit
            delta = actual_clinics - quota.required_clinics
            proviso_11_applied = bool(
                proviso_enabled
                and wk in severe_surplus_weeks
                and _is_proviso_11_eligible_quota(quota)
                and delta == -1
            )
            upper_cap_applied = bool(
                is_capped_upper_bound_assistant(asst)
                and quota.data_complete
                and 0 <= actual_clinics < quota.required_clinics
            )
            shortfall = (
                0
                if (proviso_11_applied or upper_cap_applied)
                else (max(0, quota.required_clinics - actual_clinics) if quota.data_complete else 0)
            )

            if not quota.data_complete:
                summary_text = f"資料未齊（目前實排 {actual_clinics}／參考目標 {quota.required_clinics}）"
            elif quota.negative_target:
                summary_text = f"數學例外歸 0（折抵後目標 {quota.raw_target} < 0，實排 {actual_clinics}，請人工確認）"
            elif upper_cap_applied:
                summary_text = f"週上限 {quota.required_clinics}、實排 {actual_clinics}（依可排日上限放行）"
            elif proviso_11_applied:
                summary_text = (
                    f"應排 {quota.required_clinics}、實排 {actual_clinics}"
                    "（人力過多但書 -1，上限 12 診、四週週期平衡）"
                )
            elif shortfall > 0:
                summary_text = f"應排 {quota.required_clinics}、實排 {actual_clinics}、差 {shortfall}"
            else:
                parts = [f"實排 {actual_clinics}"]
                if quota.annual_credit > 0:
                    parts.append(f"特休 {quota.annual_credit}")
                if quota.holiday_credit > 0:
                    parts.append(f"國假 {quota.holiday_credit}")
                summary_text = "＋".join(parts) + f"＝{total_counted}"
                if getattr(quota, "is_full_week_annual_leave", False):
                    summary_text += "（整週特休 0 診）"
                if delta > 0:
                    if getattr(quota, "no_off_override", False):
                        summary_text += f"（特例不排休 +{delta}）"
                    else:
                        summary_text += f"（超排 +{delta}）"

            row: dict[str, Any] = {
                "assistant_name": asst.name,
                "cycle_index": quota.cycle_index,
                "week_in_cycle": quota.week_in_cycle,
                "week_key": quota.week_key,
                "week_start": quota.week_start,
                "week_end": quota.week_end,
                "week_label": format_week_label(quota.week_key),
                "scheduled_off_dates": list(quota.scheduled_off_dates),
                "annual_leave_dates": list(quota.annual_leave_dates),
                "annual_leave_days": quota.annual_leave_days,
                "annual_credit": quota.annual_credit,
                "national_holiday_dates": list(quota.national_holiday_dates),
                "has_national_holiday": quota.has_national_holiday,
                "holiday_credit": quota.holiday_credit,
                "raw_target": quota.raw_target,
                "base_target": quota.base_target,
                "required_clinics": quota.required_clinics,
                "negative_target": quota.negative_target,
                "is_full_week_annual_leave": bool(getattr(quota, "is_full_week_annual_leave", False)),
                "no_off_override": bool(getattr(quota, "no_off_override", False)),
                "in_state_clinics": in_state_clinics,
                "external_clinics": ext_c,
                "actual_clinics": actual_clinics,
                "worked_hours": worked_hours,
                "total_counted": total_counted,
                "delta": delta,
                "shortfall": shortfall,
                "proviso_11_applied": proviso_11_applied,
                "upper_cap_applied": upper_cap_applied,
                "data_complete": quota.data_complete,
                "missing_dates": list(quota.missing_dates),
                "is_locked": quota.is_locked,
                "summary_text": summary_text,
                "formula_text": quota.formula_text,
            }
            weekly_rows.append(row)
            if shortfall > 0:
                shortfall_rows.append(row)
            by_asst_cycle.setdefault((asst.name, quota.cycle_index), []).append(row)

    cycle_rows: list[dict[str, Any]] = []
    for asst in active_assts:
        asst_cycles = sorted(c_idx for (a_name, c_idx) in by_asst_cycle if a_name == asst.name)
        for c_idx in asst_cycles:
            rows_in_c = by_asst_cycle[(asst.name, c_idx)]
            c_start, c_end = cycle_date_range(c_idx)
            complete_weeks = sum(1 for r in rows_in_c if r["data_complete"])
            sched_days = sum(len(r["scheduled_off_dates"]) for r in rows_in_c)
            ann_days = sum(r["annual_leave_days"] for r in rows_in_c)
            ann_cred = sum(r["annual_credit"] for r in rows_in_c)
            hol_cred = sum(r["holiday_credit"] for r in rows_in_c)
            req_sum = sum(r["required_clinics"] for r in rows_in_c)
            act_sum = sum(r["actual_clinics"] for r in rows_in_c)
            hrs_sum = round(sum(r["worked_hours"] for r in rows_in_c), 2)
            tot_counted = sum(r["total_counted"] for r in rows_in_c)
            sf_sum = sum(r["shortfall"] for r in rows_in_c)
            proviso_11_weeks = sum(1 for r in rows_in_c if r.get("proviso_11_applied"))
            delta_sum = act_sum - req_sum
            all_complete = complete_weeks == 4
            cyc_base_sum = sum(
                int(r.get("base_target", min(HARD_WEEKLY_CLINIC_CAP, max(0, int(asst.weekly_target_clinics)))))
                for r in rows_in_c
            )

            if sf_sum > 0:
                c_summary_txt = f"第{c_idx}期（{complete_weeks}/{len(rows_in_c)}週完整）：應排 {req_sum}、實排 {act_sum}、總缺額 {sf_sum}"
            elif not all_complete:
                p11_note = f"（含 {proviso_11_weeks} 週人力過多 11 診但書）" if proviso_11_weeks > 0 else ""
                c_summary_txt = f"第{c_idx}期（資料未齊 {complete_weeks}/{len(rows_in_c)}週）：目前實排 {act_sum}／參考目標 {req_sum}{p11_note}"
            elif proviso_11_weeks > 0:
                c_summary_txt = f"第{c_idx}期（4週完整）：{tot_counted} / {cyc_base_sum}（含 {proviso_11_weeks} 週人力過多 11 診但書）"
            else:
                c_summary_txt = f"第{c_idx}期（4週完整）：實排 {act_sum}＋折抵 {ann_cred + hol_cred}＝{tot_counted}"

            cycle_rows.append(
                {
                    "assistant_name": asst.name,
                    "cycle_index": c_idx,
                    "cycle_start": c_start.isoformat(),
                    "cycle_end": c_end.isoformat(),
                    "week_keys": [r["week_key"] for r in rows_in_c],
                    "weeks_in_scope": len(rows_in_c),
                    "complete_weeks": complete_weeks,
                    "all_data_complete": all_complete,
                    "scheduled_off_days": sched_days,
                    "annual_leave_days": ann_days,
                    "annual_credit": ann_cred,
                    "holiday_credit": hol_cred,
                    "required_clinics": req_sum,
                    "actual_clinics": act_sum,
                    "worked_hours": hrs_sum,
                    "total_counted": tot_counted,
                    "delta": delta_sum,
                    "shortfall": sf_sum,
                    "proviso_11_weeks": proviso_11_weeks,
                    "summary_text": c_summary_txt,
                }
            )

    return weekly_rows, cycle_rows, shortfall_rows


def _max_eligible_clinics_on_day(
    state: AppState,
    asst: Assistant,
    d_str: str,
    day_open_clinics: list[ClinicSession],
    ext_day_clinics: list[_Task],
    *,
    day_unavails: Optional[list[Any]] = None,
    qual_docs: Optional[set[str]] = None,
    parsed_clinics: Optional[list[tuple[ClinicSession, str, int, int]]] = None,
    combined_1630: Optional[bool] = None,
    is_weekday_ok: Optional[bool] = None,
) -> int:
    """Return exact maximum clinic count `asst` can legally take on `d_str` (honoring overlap, 9h union, and 16:30 counting)."""
    eff_d_max_min = int(round(state.effective_daily_max_hours(asst) * 60))
    if is_weekday_ok is None:
        if dt.date.fromisoformat(d_str).weekday() >= 6:
            return 0
    elif not is_weekday_ok:
        return 0
    if day_unavails is not None:
        is_off = (
            d_str in asst.scheduled_off_dates
            or d_str in asst.annual_leave_dates
            or any(u.scope == "ALL_DAY" for u in day_unavails)
        )
    else:
        is_off = is_assistant_off_on_date(state, asst.name, d_str)
    if is_off:
        return _count_tasks_clinics(state, ext_day_clinics, combined_1630=combined_1630)

    if qual_docs is None:
        qual_docs = {normalize_doctor_code(d) for d in asst.qualified_doctors}
    unavail_list = (
        day_unavails
        if day_unavails is not None
        else [u for u in state.unavailabilities if u.assistant_name == asst.name and u.date == d_str]
    )
    clinic_items = (
        parsed_clinics
        if parsed_clinics is not None
        else [
            (c, normalize_doctor_code(c.doctor_code), hhmm_to_min(c.start_time), hhmm_to_min(c.end_time))
            for c in day_open_clinics
        ]
    )
    # Deduplicate candidate local clinics by (start_min, end_min, is_i_1630, is_k_1630)
    buckets: dict[tuple[int, int, bool, bool], _Task] = {}
    wk_idx = week_index_for_date(d_str)
    for c, doc_c, s_m, e_m in clinic_items:
        if not asst.can_work_period(c.period):
            continue
        if doc_c not in qual_docs:
            continue
        if unavail_list and any(u.overlaps_interval(c.start_time, c.end_time) for u in unavail_list):
            continue
        if ext_day_clinics and any(intervals_overlap(s_m, e_m, et.start_min, et.end_min) for et in ext_day_clinics):
            continue
        is_i_1630 = doc_c == "I" and c.period == "PM" and c.end_time == "16:30"
        is_k_1630 = doc_c == "K" and c.period == "PM" and c.start_time == "16:30"
        bkey = (s_m, e_m, is_i_1630, is_k_1630)
        if bkey not in buckets:
            buckets[bkey] = _Task(
                task_id=c.id,
                task_type="clinic",
                date=d_str,
                period=c.period,
                week=wk_idx,
                start_time=c.start_time,
                end_time=c.end_time,
                start_min=s_m,
                end_min=e_m,
                duration_min=max(0, e_m - s_m),
                target_label=c.id,
                doctor_code=doc_c,
            )

    cands = sorted(buckets.values(), key=lambda t: (t.end_min, t.start_min))
    if not cands:
        return _count_tasks_clinics(state, ext_day_clinics, combined_1630=combined_1630)

    # Fast short-circuit: when candidates are pairwise non-overlapping and their union with
    # external clinics fits within eff_d_max_min, taking all candidates is guaranteed optimal
    # because _count_tasks_clinics is monotonically non-decreasing.
    if all(cands[i].start_min >= cands[i - 1].end_min for i in range(1, len(cands))):
        all_tasks = ext_day_clinics + cands if ext_day_clinics else cands
        if _task_union_minutes(all_tasks) <= eff_d_max_min:
            return _count_tasks_clinics(state, all_tasks, combined_1630=combined_1630)

    if len(cands) <= 10:
        best = _count_tasks_clinics(state, ext_day_clinics, combined_1630=combined_1630)

        def _dfs(idx: int, chosen: list[_Task]) -> None:
            nonlocal best
            cnt = _count_tasks_clinics(
                state,
                ext_day_clinics + chosen if ext_day_clinics else chosen,
                combined_1630=combined_1630,
            )
            if cnt > best:
                best = cnt
            if idx >= len(cands):
                return
            for nxt in range(idx, len(cands)):
                cand = cands[nxt]
                if any(intervals_overlap(cand.start_min, cand.end_min, ch.start_min, ch.end_min) for ch in chosen):
                    continue
                next_tasks = ext_day_clinics + chosen + [cand] if ext_day_clinics else chosen + [cand]
                if _task_union_minutes(next_tasks) > eff_d_max_min:
                    continue
                chosen.append(cand)
                _dfs(nxt + 1, chosen)
                chosen.pop()

        _dfs(0, [])
        return best

    # Fallback greedy earliest-finish for unusually large synthetic split-slot days
    chosen_g: list[_Task] = []
    for cand in cands:
        if any(intervals_overlap(cand.start_min, cand.end_min, ch.start_min, ch.end_min) for ch in chosen_g):
            continue
        next_tasks = ext_day_clinics + chosen_g + [cand] if ext_day_clinics else chosen_g + [cand]
        if _task_union_minutes(next_tasks) > eff_d_max_min:
            continue
        chosen_g.append(cand)
    return _count_tasks_clinics(
        state,
        ext_day_clinics + chosen_g if ext_day_clinics else chosen_g,
        combined_1630=combined_1630,
    )


def _is_severe_surplus_week(
    total_required_clinics: int,
    total_desired_slots: int,
    active_clinic_count: int,
    cancelled_clinic_count: int,
    unfillable_clinics: int,
) -> bool:
    """Return True iff `wk` has surplus/unfillable supply where 11-clinic fallback is allowed."""
    return (total_required_clinics > total_desired_slots) or (unfillable_clinics > 0)


def _compute_week_supply_metrics(
    state: AppState,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]],
    adjacent_states: Optional[list[AppState]] = None,
    *,
    quota_cache: Optional[dict[tuple[str, str], Any]] = None,
) -> dict[str, dict[str, Any]]:
    """Compute per-complete-week clinic supply, assistant quota demand, cancelled clinics, and unfillable deficits."""
    raw_weeks = (
        sorted({week_key_for_date(wk) for wk in target_week_keys})
        if target_week_keys
        else _resolve_target_week_keys(state, [], None)
    )
    complete_weeks = [wk for wk in raw_weeks if is_week_data_complete(state, wk)[0]]
    active_assts = [a for a in state.active_assistants() if not a.is_trainee]
    if not complete_weeks or not active_assts:
        return {}

    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    combined_1630 = _get_counting_rules(state)["handoff_1630_count_mode"] == "combined"

    active_clinics_by_date: dict[str, list[ClinicSession]] = {}
    parsed_clinics_by_date: dict[str, list[tuple[ClinicSession, str, int, int]]] = {}
    for c in state.active_clinics():
        if is_clinic_slot_allowed(c.date, c.period)[0]:
            active_clinics_by_date.setdefault(c.date, []).append(c)
            parsed_clinics_by_date.setdefault(c.date, []).append(
                (c, normalize_doctor_code(c.doctor_code), hhmm_to_min(c.start_time), hhmm_to_min(c.end_time))
            )

    cancelled_by_date: dict[str, list[ClinicSession]] = {}
    for c in state.clinics:
        if c.cancelled:
            cancelled_by_date.setdefault(c.date, []).append(c)
        else:
            doc_code = normalize_doctor_code(c.doctor_code)
            if doc_code in state.doctor_rules and not state.doctor_rules[doc_code].active:
                cancelled_by_date.setdefault(c.date, []).append(c)

    unavail_by_asst_date: dict[tuple[str, str], list[Any]] = {}
    for u in state.unavailabilities:
        unavail_by_asst_date.setdefault((u.assistant_name, u.date), []).append(u)

    qual_docs_by_asst: dict[str, set[str]] = {
        a.name: {normalize_doctor_code(d) for d in a.qualified_doctors}
        for a in active_assts
    }
    metrics_by_wk: dict[str, dict[str, Any]] = {}

    for wk in complete_weeks:
        wk_dates = week_dates_sun_sat(wk)
        mon_sat = week_workdates_mon_sat(wk)
        wk_active_clinics = [c for d_str in wk_dates for c in active_clinics_by_date.get(d_str, ())]
        active_clinic_count = len(wk_active_clinics)
        total_min_slots = sum(c.min_staff for c in wk_active_clinics)
        total_desired_slots = sum(c.effective_desired_staff for c in wk_active_clinics)

        cancelled_clinics = [c for d_str in wk_dates for c in cancelled_by_date.get(d_str, ())]
        cancelled_clinic_count = len(cancelled_clinics)
        cancelled_doctors = sorted({normalize_doctor_code(c.doctor_code) for c in cancelled_clinics})

        total_required_clinics = 0
        unfillable_clinics = 0
        unfillable_by_asst: dict[str, int] = {}
        min_annual_leave_days_for_feasibility = 0

        for asst in active_assts:
            quota = compute_assistant_week_quota(state, asst, wk, adjacent_states=adjacent_states)
            if quota_cache is not None:
                quota_cache[(asst.name, wk)] = quota
            req = max(0, quota.required_clinics)
            total_required_clinics += req
            max_work_days = max_work_days_for_week(state, asst, wk)
            qual_docs = qual_docs_by_asst[asst.name]
            ext_day_caps: list[int] = []
            local_day_caps: list[int] = []
            for d_str in mon_sat:
                ext_d = [
                    et
                    for et in ext_tasks_by_asst_date.get((asst.name, d_str), ())
                    if et.task_type == "clinic"
                ]
                cap_d = _max_eligible_clinics_on_day(
                    state,
                    asst,
                    d_str,
                    active_clinics_by_date.get(d_str, []),
                    ext_d,
                    day_unavails=unavail_by_asst_date.get((asst.name, d_str), []),
                    qual_docs=qual_docs,
                    parsed_clinics=parsed_clinics_by_date.get(d_str, []),
                    combined_1630=combined_1630,
                    is_weekday_ok=True,
                )
                if ext_d:
                    ext_day_caps.append(cap_d)
                elif cap_d > 0:
                    local_day_caps.append(cap_d)
            rem_days = max(0, max_work_days - len(ext_day_caps))
            max_open_eligible = sum(ext_day_caps) + sum(sorted(local_day_caps, reverse=True)[:rem_days])
            short_by = max(0, req - max_open_eligible)
            if short_by > 0:
                unfillable_clinics += short_by
                unfillable_by_asst[asst.name] = short_by
                min_annual_leave_days_for_feasibility += (
                    (short_by + ANNUAL_LEAVE_CLINIC_CREDIT - 1) // ANNUAL_LEAVE_CLINIC_CREDIT
                )

        overflow_over_desired = max(0, total_required_clinics - total_desired_slots)
        overflow_over_min = max(0, total_required_clinics - total_min_slots)
        # Strict 2-clinic unit: overflow < 2 NEVER suggests annual leave (floor division by ANNUAL_LEAVE_CLINIC_CREDIT)
        suggested_annual_leave_days = max(
            min_annual_leave_days_for_feasibility,
            overflow_over_desired // ANNUAL_LEAVE_CLINIC_CREDIT,
        )
        is_severe_surplus = _is_severe_surplus_week(
            total_required_clinics=total_required_clinics,
            total_desired_slots=total_desired_slots,
            active_clinic_count=active_clinic_count,
            cancelled_clinic_count=cancelled_clinic_count,
            unfillable_clinics=unfillable_clinics,
        )
        metrics_by_wk[wk] = {
            "week_key": wk,
            "week_label": format_week_label(wk),
            "active_clinic_count": active_clinic_count,
            "total_required_clinics": total_required_clinics,
            "total_min_slots": total_min_slots,
            "total_desired_slots": total_desired_slots,
            "overflow_over_desired": overflow_over_desired,
            "overflow_over_min": overflow_over_min,
            "unfillable_clinics": unfillable_clinics,
            "unfillable_by_asst": unfillable_by_asst,
            "min_annual_leave_days_for_feasibility": min_annual_leave_days_for_feasibility,
            "suggested_annual_leave_days": suggested_annual_leave_days,
            "cancelled_clinic_count": cancelled_clinic_count,
            "cancelled_doctors": cancelled_doctors,
            "is_severe_surplus": is_severe_surplus,
        }

    return metrics_by_wk


def _extract_alert_cycle_index(alert: dict[str, Any]) -> Optional[int]:
    """Resolve 4-week cycle_index for an alert dict (explicit field, ISO week_key, 'cycle_N', or '第N期')."""
    raw_cyc = alert.get("cycle_index")
    if raw_cyc is not None and str(raw_cyc).strip() != "":
        try:
            return int(raw_cyc)
        except Exception:
            pass
    wk = str(alert.get("week_key") or "").strip()
    if wk:
        try:
            return int(cycle_index_for_date(wk))
        except Exception:
            m_wk = re.search(r"cycle_?(\d+)", wk, flags=re.IGNORECASE)
            if m_wk:
                return int(m_wk.group(1))
    for fld in ("week_label", "summary"):
        txt = str(alert.get(fld) or "")
        m_lbl = re.search(r"第\s*(\d+)\s*(?:四週)?期", txt)
        if m_lbl:
            return int(m_lbl.group(1))
    return None


def compute_deduplicated_annual_leave_days(alerts: list[dict[str, Any]]) -> int:
    """Compute non-overlapping total suggested 特休 person-days across alert kinds.

    Within each (cycle_index, week_key):
      - `wk_direct_max` = max of weekly alerts ("overflow" / "shortfall" / legacy),
      - `wk_daily_sum`  = sum across distinct dates of max("daily_surplus") on each date,
      - `wk_dedup`      = max(wk_direct_max, wk_daily_sum).
    Within each 4-week cycle: max(sum(wk_dedup), cycle_shortfall).
    Across cycles: sum of each cycle's deduplicated total so unrelated cycles never suppress each other.
    """
    wk_direct_by_cw: dict[tuple[Optional[int], str], int] = {}
    daily_by_cwd: dict[tuple[Optional[int], str, str], int] = {}
    cycle_only_by_cycle: dict[int, int] = {}
    unkeyed_cycle_only = 0
    for a in alerts or []:
        if not isinstance(a, dict):
            continue
        days = max(0, int(a.get("suggested_annual_leave_days", 0)))
        kind = str(a.get("alert_kind") or "")
        wk = str(a.get("week_key") or "")
        c_idx = _extract_alert_cycle_index(a)
        if kind == "cycle_shortfall":
            if c_idx is not None:
                cycle_only_by_cycle[c_idx] = max(cycle_only_by_cycle.get(c_idx, 0), days)
            else:
                unkeyed_cycle_only += days
        elif kind == "daily_surplus":
            d_key = str(a.get("date") or a.get("date_label") or wk)
            daily_by_cwd[(c_idx, wk, d_key)] = max(daily_by_cwd.get((c_idx, wk, d_key), 0), days)
        else:
            wk_direct_by_cw[(c_idx, wk)] = max(wk_direct_by_cw.get((c_idx, wk), 0), days)

    wk_daily_sum_by_cw: dict[tuple[Optional[int], str], int] = {}
    for (c_idx, wk, _d_key), d_val in daily_by_cwd.items():
        wk_daily_sum_by_cw[(c_idx, wk)] = wk_daily_sum_by_cw.get((c_idx, wk), 0) + d_val

    all_cw = set(wk_direct_by_cw.keys()) | set(wk_daily_sum_by_cw.keys())
    weekly_by_cycle: dict[Optional[int], int] = {}
    for cw in all_cw:
        c_idx = cw[0]
        wk_dedup = max(wk_direct_by_cw.get(cw, 0), wk_daily_sum_by_cw.get(cw, 0))
        weekly_by_cycle[c_idx] = weekly_by_cycle.get(c_idx, 0) + wk_dedup

    known_cycles = {c for c in weekly_by_cycle if c is not None} | set(cycle_only_by_cycle.keys())
    total = sum(
        max(weekly_by_cycle.get(c, 0), cycle_only_by_cycle.get(c, 0))
        for c in known_cycles
    )
    total += weekly_by_cycle.get(None, 0)
    return max(total, unkeyed_cycle_only)


def format_deduplicated_overflow_notice(
    alerts: list[dict[str, Any]],
    raw_notice: str = "",
) -> str:
    """Build a clean, deduplicated overflow/shortfall/daily-surplus notice directly from `alerts`.

    When `alerts` is non-empty, always reconstructs header + bullets + deduplicated
    footer using `compute_deduplicated_annual_leave_days(alerts)` so stale legacy
    totals inside `raw_notice` are never displayed. Uses `raw_notice` only when
    `alerts` is empty.
    """
    valid_alerts = [a for a in (alerts or []) if isinstance(a, dict)]
    if not valid_alerts:
        return str(raw_notice or "").strip()

    dedup_days = compute_deduplicated_annual_leave_days(valid_alerts)
    non_daily = [a for a in valid_alerts if str(a.get("alert_kind") or "") != "daily_surplus"]
    daily = [a for a in valid_alerts if str(a.get("alert_kind") or "") == "daily_surplus"]

    bullets: list[str] = []
    for a in non_daily:
        txt = str(a.get("summary") or a.get("week_label") or "").strip()
        if txt:
            bullets.append(f"• {txt}")

    if len(daily) <= 3:
        for a in daily:
            txt = str(a.get("summary") or a.get("date_label") or a.get("week_label") or "").strip()
            if txt:
                bullets.append(f"• {txt}")
    else:
        grouped: dict[str, tuple[str, list[str]]] = {}
        for a in daily:
            wk = str(a.get("week_key") or "")
            wk_lbl = str(a.get("week_label") or (format_week_label(wk) if wk else "本週"))
            d_lbl = str(a.get("date_label") or a.get("date") or "")
            ov = int(a.get("day_overflow_slots", 0))
            d_sug = int(a.get("suggested_annual_leave_days", 0))
            cred = int(a.get("credit_clinics", d_sug * ANNUAL_LEAVE_CLINIC_CREDIT))
            grouped.setdefault(wk, (wk_lbl, []))[1].append(
                f"{d_lbl} 溢{ov}診→特休{d_sug}人天({cred}診)"
            )
        for _wk, (wk_lbl, items) in grouped.items():
            bullets.append(f"• 可排日過剩提醒（{wk_lbl}）：{'、'.join(items)}")

    footer = (
        f"\n※ 去重合計建議協調至少 {dedup_days} 人天特休（特休固定每 1 天折抵 2 診，不可只算 1 診；合計折抵 {dedup_days * ANNUAL_LEAVE_CLINIC_CREDIT} 診，同週／逐日／四週週期建議不重複加總）。"
        if dedup_days > 0
        else ""
    )
    return (
        "⚠ 排班協調與特休建議（特休固定每 1 天折抵 2 診，不可只算 1 診；依各助理的每週與四週配額）：\n"
        + "\n".join(bullets)
        + footer
    )


def _compute_weekly_overflow_alerts(
    state: AppState,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]],
    adjacent_states: Optional[list[AppState]] = None,
    weekly_rows: Optional[list[dict[str, Any]]] = None,
    cycle_rows: Optional[list[dict[str, Any]]] = None,
    shortfall_rows: Optional[list[dict[str, Any]]] = None,
    solve_mode: str = "trial",
    has_incumbent: bool = True,
    clinic_assignments: Optional[dict[str, list[str]]] = None,
) -> tuple[list[dict[str, Any]], str]:
    """Detect weekly staffing overflow, per-day surplus ('可排日過剩'), per-assistant shortfall, and 4-week cycle shortfall."""
    metrics_by_wk = _compute_week_supply_metrics(state, target_week_keys, adjacent_states=adjacent_states)
    alerts: list[dict[str, Any]] = []

    # 1) Weekly staffing overflow alerts ("overflow", strictly >= 2 clinics excess or feasibility shortfall)
    for wk, m in metrics_by_wk.items():
        if (
            m["total_required_clinics"] > 0
            and m["suggested_annual_leave_days"] > 0
            and (m["unfillable_clinics"] > 0 or m["overflow_over_desired"] >= ANNUAL_LEAVE_CLINIC_CREDIT)
        ):
            if (
                m["unfillable_clinics"] > 0
                or (m["cancelled_clinic_count"] > 0 and m["overflow_over_desired"] >= 6)
                or m["total_desired_slots"] == 0
                or (m["overflow_over_desired"] * 100 >= max(1, m["total_desired_slots"]) * 35)
            ):
                severity = "critical"
            else:
                severity = "warning"

            cancel_part = (
                f"（{'、'.join(f'Dr.{d}' for d in m['cancelled_doctors'])} 請假停診 {m['cancelled_clinic_count']} 診）"
                if m["cancelled_clinic_count"] > 0
                else ""
            )
            unfill_part = (
                f"，另有 {m['unfillable_clinics']} 診受開診時段不足無法排滿"
                if m["unfillable_clinics"] > 0
                else ""
            )
            sugg_ov = int(m["suggested_annual_leave_days"])
            cred_ov = sugg_ov * ANNUAL_LEAVE_CLINIC_CREDIT
            summary = (
                f"{m['week_label']}{cancel_part}：本週理想需求 {m['total_desired_slots']} 診次（最低 {m['total_min_slots']}），"
                f"全員應排 {m['total_required_clinics']} 診，人力溢出 {m['overflow_over_desired']} 診{unfill_part}；"
                f"建議協調安排至少 {sugg_ov} 人天特休（特休固定每 1 天折抵 2 診，共折抵 {cred_ov} 診），以符合各助理每週配額。"
            )
            alerts.append(
                {
                    "alert_kind": "overflow",
                    "cycle_index": int(cycle_index_for_date(wk)),
                    "week_key": wk,
                    "week_label": m["week_label"],
                    "severity": severity,
                    "total_required_clinics": m["total_required_clinics"],
                    "total_min_slots": m["total_min_slots"],
                    "total_desired_slots": m["total_desired_slots"],
                    "overflow_over_desired": m["overflow_over_desired"],
                    "overflow_over_min": m["overflow_over_min"],
                    "unfillable_clinics": m["unfillable_clinics"],
                    "min_annual_leave_days_for_feasibility": m["min_annual_leave_days_for_feasibility"],
                    "suggested_annual_leave_days": sugg_ov,
                    "credit_clinics": cred_ov,
                    "cancelled_clinic_count": m["cancelled_clinic_count"],
                    "cancelled_doctors": list(m["cancelled_doctors"]),
                    "summary": summary,
                }
            )

    # 1b) Per-day schedulable surplus alerts ("daily_surplus" — 可排日過剩，逐日提醒助理排特休)
    active_reg_assts = [a for a in state.active_assistants() if not a.is_trainee]
    reg_asst_map = {a.name: a for a in active_reg_assts}
    non_sched_dates = (
        set(state.confirmed_closed_dates)
        | set(state.holiday_dates)
        | set(state.national_holidays)
    )
    active_clinics_all = [
        c for c in state.active_clinics() if is_clinic_slot_allowed(c.date, c.period)[0]
    ]
    active_by_date: dict[str, list[ClinicSession]] = {}
    for c in active_clinics_all:
        active_by_date.setdefault(c.date, []).append(c)
    cancelled_by_date: dict[str, list[ClinicSession]] = {}
    for c in state.clinics:
        doc_c = normalize_doctor_code(c.doctor_code)
        if c.cancelled or (doc_c in state.doctor_rules and not state.doctor_rules[doc_c].active):
            cancelled_by_date.setdefault(c.date, []).append(c)

    for wk, m in metrics_by_wk.items():
        wk_dates = week_dates_sun_sat(wk)
        sched_dates: list[str] = []
        for d_str in wk_dates:
            if dt.date.fromisoformat(d_str).weekday() >= 6 or d_str in non_sched_dates:
                continue
            if active_by_date.get(d_str) or cancelled_by_date.get(d_str):
                sched_dates.append(d_str)
        if not sched_dates:
            continue

        quotas_wk = {
            a.name: compute_assistant_week_quota(state, a, wk, adjacent_states=adjacent_states)
            for a in active_reg_assts
        }
        wk_c_idx = int(cycle_index_for_date(wk))

        for d_str in sched_dates:
            day_active = active_by_date.get(d_str, [])
            day_cancelled = cancelled_by_date.get(d_str, [])
            day_min_slots = sum(c.min_staff for c in day_active)
            day_desired_slots = sum(c.effective_desired_staff for c in day_active)
            day_cancelled_cnt = len(day_cancelled)
            day_cancelled_docs = sorted({normalize_doctor_code(c.doctor_code) for c in day_cancelled})
            day_locked_names = {
                nm for c in day_active for nm in (c.locked_assistants or [])
            }

            day_assigned_slots = 0
            day_overflow_slots = 0
            candidate_assistants: list[str] = []

            if has_incumbent and clinic_assignments is not None:
                if day_active:
                    reg_asgn_by_cid: dict[str, list[str]] = {}
                    asst_day_cnt: dict[str, int] = {}
                    for c in day_active:
                        reg_names = list(
                            dict.fromkeys(
                                n for n in (clinic_assignments.get(c.id) or []) if n in reg_asst_map
                            )
                        )
                        reg_asgn_by_cid[c.id] = reg_names
                        day_assigned_slots += len(reg_names)
                        for n in reg_names:
                            asst_day_cnt[n] = asst_day_cnt.get(n, 0) + 1
                    day_overflow_slots = max(0, day_assigned_slots - day_desired_slots)
                    if day_overflow_slots >= ANNUAL_LEAVE_CLINIC_CREDIT:
                        cands: list[tuple[int, int, str]] = []
                        for nm, cnt_d in asst_day_cnt.items():
                            if nm in day_locked_names:
                                continue
                            safe_to_remove = True
                            for c in day_active:
                                r_names = reg_asgn_by_cid.get(c.id, [])
                                if nm not in r_names:
                                    continue
                                rem = [x_n for x_n in r_names if x_n != nm]
                                if len(rem) < c.min_staff:
                                    safe_to_remove = False
                                    break
                                if sum(1 for x_n in rem if reg_asst_map[x_n].is_independent) < c.min_independent:
                                    safe_to_remove = False
                                    break
                                desig_set = set(c.designated_candidates)
                                if c.designated_min_count > 0 and sum(1 for x_n in rem if x_n in desig_set) < c.designated_min_count:
                                    safe_to_remove = False
                                    break
                            if safe_to_remove:
                                q_a = quotas_wk.get(nm)
                                al_days = q_a.annual_leave_days if q_a else 0
                                cands.append((-cnt_d, al_days, nm))
                        cands.sort()
                        candidate_assistants = [it[2] for it in cands[:6]]
                elif day_cancelled and (
                    m["overflow_over_desired"] >= ANNUAL_LEAVE_CLINIC_CREDIT or m["unfillable_clinics"] > 0
                ):
                    day_overflow_slots = min(
                        sum(c.effective_desired_staff for c in day_cancelled),
                        max(m["overflow_over_desired"], m["unfillable_clinics"]),
                    )
                    if day_overflow_slots >= ANNUAL_LEAVE_CLINIC_CREDIT:
                        cands2: list[tuple[int, int, str]] = []
                        for a in active_reg_assts:
                            if a.name in day_locked_names or is_assistant_off_on_date(state, a.name, d_str):
                                continue
                            q_a = quotas_wk[a.name]
                            if q_a.required_clinics >= ANNUAL_LEAVE_CLINIC_CREDIT:
                                cands2.append((q_a.annual_leave_days, -q_a.required_clinics, a.name))
                        cands2.sort()
                        candidate_assistants = [it[2] for it in cands2[:6]]
            elif m["overflow_over_desired"] >= ANNUAL_LEAVE_CLINIC_CREDIT or m["unfillable_clinics"] > 0:
                if day_cancelled:
                    est_surplus = min(
                        sum(c.effective_desired_staff for c in day_cancelled),
                        max(m["overflow_over_desired"], m["unfillable_clinics"]),
                    )
                else:
                    avg_daily_req = m["total_required_clinics"] / max(1, len(sched_dates))
                    est_surplus = min(
                        int(avg_daily_req - day_desired_slots),
                        max(m["overflow_over_desired"], m["unfillable_clinics"]),
                    )
                day_overflow_slots = max(0, est_surplus)
                if day_overflow_slots >= ANNUAL_LEAVE_CLINIC_CREDIT:
                    cands3: list[tuple[int, int, str]] = []
                    for a in active_reg_assts:
                        if a.name in day_locked_names or is_assistant_off_on_date(state, a.name, d_str):
                            continue
                        q_a = quotas_wk[a.name]
                        if q_a.required_clinics >= ANNUAL_LEAVE_CLINIC_CREDIT:
                            cands3.append((q_a.annual_leave_days, -q_a.required_clinics, a.name))
                    cands3.sort()
                    candidate_assistants = [it[2] for it in cands3[:6]]

            if day_overflow_slots >= ANNUAL_LEAVE_CLINIC_CREDIT:
                d_sugg = day_overflow_slots // ANNUAL_LEAVE_CLINIC_CREDIT
                d_cred = d_sugg * ANNUAL_LEAVE_CLINIC_CREDIT
                d_obj = dt.date.fromisoformat(d_str)
                date_label = f"{d_obj.month}/{d_obj.day}({WEEKDAY_ZH[d_obj.weekday()]})"
                d_sev = "critical" if (day_cancelled or day_overflow_slots >= 4) else "warning"
                cancel_part = (
                    f"（{'、'.join(f'Dr.{d}' for d in day_cancelled_docs)} 停診 {day_cancelled_cnt} 診）"
                    if day_cancelled_cnt > 0
                    else ""
                )
                cand_part = (
                    f"；可優先協調：{'、'.join(candidate_assistants)}"
                    if candidate_assistants
                    else ""
                )
                d_summary = (
                    f"可排日過剩 {date_label}{cancel_part}：當日過剩 {day_overflow_slots} 診，"
                    f"建議提醒助理當日安排 {d_sugg} 人天特休（每 1 天特休固定折抵 2 診，共折抵 {d_cred} 診）{cand_part}。"
                )
                alerts.append(
                    {
                        "alert_kind": "daily_surplus",
                        "date": d_str,
                        "date_label": date_label,
                        "week_key": wk,
                        "week_label": m["week_label"],
                        "cycle_index": wk_c_idx,
                        "severity": d_sev,
                        "day_min_slots": day_min_slots,
                        "day_desired_slots": day_desired_slots,
                        "day_assigned_slots": day_assigned_slots,
                        "day_overflow_slots": day_overflow_slots,
                        "suggested_annual_leave_days": d_sugg,
                        "credit_clinics": d_cred,
                        "cancelled_clinic_count": day_cancelled_cnt,
                        "cancelled_doctors": day_cancelled_docs,
                        "candidate_assistants": candidate_assistants,
                        "summary": d_summary,
                    }
                )

    # 2) Per-assistant/week shortfall alerts ("shortfall" — 湊不到應排診數)
    sf_by_wk: dict[str, dict[str, int]] = {}
    if has_incumbent and solve_mode == "manual":
        for r in shortfall_rows or []:
            sf_val = int(r.get("shortfall", 0))
            if sf_val > 0 and r.get("week_key"):
                wk_s = str(r["week_key"])
                a_name = str(r.get("assistant_name", ""))
                sf_by_wk.setdefault(wk_s, {})[a_name] = max(sf_by_wk.get(wk_s, {}).get(a_name, 0), sf_val)
    else:
        for wk, m in metrics_by_wk.items():
            for a_name, sb in m["unfillable_by_asst"].items():
                if sb > 0:
                    sf_by_wk.setdefault(wk, {})[a_name] = max(sf_by_wk.get(wk, {}).get(a_name, 0), sb)
        if has_incumbent and solve_mode in ("formal", "diagnostic"):
            for r in shortfall_rows or []:
                sf_val = int(r.get("shortfall", 0))
                if sf_val > 0 and r.get("week_key"):
                    wk_s = str(r["week_key"])
                    a_name = str(r.get("assistant_name", ""))
                    sf_by_wk.setdefault(wk_s, {})[a_name] = max(sf_by_wk.get(wk_s, {}).get(a_name, 0), sf_val)

    for wk in sorted(sf_by_wk.keys()):
        asst_sfs = sf_by_wk[wk]
        if not asst_sfs:
            continue
        m = metrics_by_wk.get(wk)
        tot_sf = sum(asst_sfs.values())
        sugg_days = sum(
            (v + ANNUAL_LEAVE_CLINIC_CREDIT - 1) // ANNUAL_LEAVE_CLINIC_CREDIT
            for v in asst_sfs.values()
        )
        cred_sf = sugg_days * ANNUAL_LEAVE_CLINIC_CREDIT
        wk_lbl = m["week_label"] if m else format_week_label(wk)
        asst_desc = "、".join(f"{n}(差 {v} 診)" for n, v in sorted(asst_sfs.items()))
        summary = (
            f"{wk_lbl} 診數不足（湊不到應排診數）：{asst_desc}，合計短缺 {tot_sf} 診；"
            f"建議協調安排至少 {sugg_days} 人天特休（特休固定每 1 天折抵 2 診、不可只算 1 診，合計折抵 {cred_sf} 診），以符合各助理每週配額。"
        )
        alerts.append(
            {
                "alert_kind": "shortfall",
                "cycle_index": int(cycle_index_for_date(wk)),
                "week_key": wk,
                "week_label": wk_lbl,
                "severity": "critical",
                "total_required_clinics": m["total_required_clinics"] if m else 0,
                "total_min_slots": m["total_min_slots"] if m else 0,
                "total_desired_slots": m["total_desired_slots"] if m else 0,
                "overflow_over_desired": m["overflow_over_desired"] if m else 0,
                "overflow_over_min": m["overflow_over_min"] if m else 0,
                "unfillable_clinics": tot_sf,
                "min_annual_leave_days_for_feasibility": sugg_days,
                "suggested_annual_leave_days": sugg_days,
                "credit_clinics": cred_sf,
                "cancelled_clinic_count": m["cancelled_clinic_count"] if m else 0,
                "cancelled_doctors": list(m["cancelled_doctors"]) if m else [],
                "summary": summary,
            }
        )

    # 3) 4-week cycle shortfall alerts ("cycle_shortfall" — 四週湊不到 48 診)
    if has_incumbent and cycle_rows:
        w_rows_by_asst_cyc: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for wr in weekly_rows or []:
            if wr.get("data_complete"):
                w_rows_by_asst_cyc.setdefault(
                    (str(wr.get("assistant_name", "")), int(wr.get("cycle_index", 0))), []
                ).append(wr)

        cyc_gaps: dict[int, list[tuple[str, int, int, int, str, str]]] = {}
        for cr in cycle_rows:
            comp_wks = int(cr.get("complete_weeks", 0))
            if comp_wks <= 0:
                continue
            p11_wks = int(cr.get("proviso_11_weeks", 0))
            sf_c = int(cr.get("shortfall", 0))
            if p11_wks == 0 and not (solve_mode in ("formal", "diagnostic", "manual") and sf_c > 0):
                continue
            a_name = str(cr.get("assistant_name", ""))
            c_idx = int(cr.get("cycle_index", 0))
            comp_wrows = w_rows_by_asst_cyc.get((a_name, c_idx), [])
            asst_obj = state.assistants.get(a_name)
            fallback_base = (
                min(HARD_WEEKLY_CLINIC_CAP, max(0, int(asst_obj.weekly_target_clinics)))
                if asst_obj is not None
                else HARD_WEEKLY_CLINIC_CAP
            )
            cyc_target = sum(int(wr.get("base_target", fallback_base)) for wr in comp_wrows)
            cyc_counted = sum(int(wr.get("total_counted", 0)) for wr in comp_wrows)
            gap_c = max(0, cyc_target - cyc_counted)
            if gap_c > 0:
                cyc_gaps.setdefault(c_idx, []).append(
                    (a_name, cyc_counted, cyc_target, gap_c, str(cr.get("cycle_start", "")), str(cr.get("cycle_end", "")))
                )

        for c_idx in sorted(cyc_gaps.keys()):
            items = cyc_gaps[c_idx]
            c_start = items[0][4]
            c_end = items[0][5]
            tot_gap = sum(it[3] for it in items)
            sugg_days = sum(
                (it[3] + ANNUAL_LEAVE_CLINIC_CREDIT - 1) // ANNUAL_LEAVE_CLINIC_CREDIT
                for it in items
            )
            cred_c = sugg_days * ANNUAL_LEAVE_CLINIC_CREDIT
            asst_desc = "、".join(f"{it[0]}({it[1]}/{it[2]}，差 {it[3]} 診)" for it in items)
            c_lbl = f"第{c_idx}期 ({c_start}–{c_end})"
            summary = (
                f"{c_lbl} 四週週期總診數不足（原則四週 48 診）：{asst_desc}；"
                f"可於同週期他週平衡調整，或折算協調至少 {sugg_days} 人天特休（特休固定每 1 天折抵 2 診、不可只算 1 診，合計折抵 {cred_c} 診，與單週建議擇高計算，不重複加總）。"
            )
            alerts.append(
                {
                    "alert_kind": "cycle_shortfall",
                    "cycle_index": int(c_idx),
                    "week_key": c_start,
                    "week_label": c_lbl,
                    "severity": "warning",
                    "total_required_clinics": sum(it[2] for it in items),
                    "total_min_slots": 0,
                    "total_desired_slots": 0,
                    "overflow_over_desired": 0,
                    "overflow_over_min": 0,
                    "unfillable_clinics": tot_gap,
                    "min_annual_leave_days_for_feasibility": sugg_days,
                    "suggested_annual_leave_days": sugg_days,
                    "credit_clinics": cred_c,
                    "cancelled_clinic_count": 0,
                    "cancelled_doctors": [],
                    "summary": summary,
                }
            )

    if not alerts:
        return [], ""

    return alerts, format_deduplicated_overflow_notice(alerts)


def compute_shortfall_totals(
    weekly_rows: Iterable[dict[str, Any]],
) -> tuple[int, int]:
    """Return `(total_shortfall_clinics, shortfall_row_count)` consistently across GUI views."""
    total_clinics = 0
    row_count = 0
    for r in weekly_rows or []:
        if not r.get("data_complete", True) or bool(r.get("proviso_11_applied", False)):
            continue
        sf = int(r.get("shortfall", 0) or 0)
        if sf <= 0:
            delta = int(r.get("delta", 0) or 0)
            if delta < 0:
                sf = abs(delta)
        if sf > 0:
            total_clinics += sf
            row_count += 1
    return total_clinics, row_count


def compute_gap_shortage_totals(
    gaps: Iterable[GapRecord],
) -> tuple[int, int]:
    """Return `(gap_clinic_count, missing_headcount_sum)` without conflating gap count with headcount."""
    gaps_list = list(gaps or [])
    headcount = sum(
        max(int(g.short_min), int(g.short_indep), int(g.short_desig), int(g.short_role))
        for g in gaps_list
    )
    return len(gaps_list), headcount


def compute_schedule_summaries(
    state: AppState,
    result: Optional[Union[ScheduleResult, dict[str, Any]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Compute unified Sun-Sat weekly_quota_rows, cycle_summary_rows, and shortfall_rows for GUI & Excel."""
    tasks = _build_tasks(state)
    res_obj: Optional[ScheduleResult]
    if isinstance(result, dict):
        res_obj = ScheduleResult.from_dict(result)
    else:
        res_obj = result
    clinic_assignments = dict(res_obj.clinic_assignments) if res_obj else {}
    role_assignments = dict(res_obj.role_assignments) if res_obj else {}
    weekly_rows, cycle_rows, shortfall_rows = _build_weekly_and_cycle_summaries(
        state=state,
        tasks=tasks,
        clinic_assignments=clinic_assignments,
        role_assignments=role_assignments,
        adjacent_states=adjacent_states,
        target_week_keys=target_week_keys,
    )
    return {
        "weekly_quota_rows": weekly_rows,
        "cycle_summary_rows": cycle_rows,
        "shortfall_rows": shortfall_rows,
    }


def evaluate_manual_clinic_assignment(
    state: AppState,
    clinic_id: str,
    assistant_name: str,
    current_assignments: Optional[dict[str, list[str]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> dict[str, Any]:
    """Structured hard-block vs soft-warning evaluation for manual assignment and validation."""
    tasks = _build_tasks(state, include_disallowed=True)
    task_map = {t.task_id: t for t in tasks}
    target = task_map.get(clinic_id)
    asst = state.assistants.get(assistant_name)
    if target is None or asst is None:
        msg = "找不到門診或助理資料"
        return {
            "is_assigned": False,
            "hard_errors": [msg],
            "soft_warnings": [],
            "leave_errors": [],
            "non_leave_hard_errors": [msg],
            "absolute_hard_errors": [msg],
            "overridable_rule_errors": [],
            "warnings": [msg],
            "hard_blocked": True,
            "manual_blocked": True,
            "can_add": False,
            "needs_leave_release": False,
            "leave_release_info": None,
            "category": "blocked",
            "category_label": "不可指派",
        }
    if not asst.active or asst.archived:
        msg = (
            "見習助理（目前未啟用，無法手動補排跟診）"
            if (asst.is_trainee and not asst.archived)
            else "助理已停用或封存，無法排診"
        )
        return {
            "is_assigned": False,
            "hard_errors": [msg],
            "soft_warnings": [],
            "leave_errors": [],
            "non_leave_hard_errors": [msg],
            "absolute_hard_errors": [msg],
            "overridable_rule_errors": [],
            "warnings": [msg],
            "hard_blocked": True,
            "manual_blocked": True,
            "can_add": False,
            "needs_leave_release": False,
            "leave_release_info": None,
            "category": "blocked",
            "category_label": "不可指派",
        }

    ca = current_assignments or {}
    held_tasks = [
        task_map[tid]
        for tid, names in ca.items()
        if tid != clinic_id and assistant_name in names and tid in task_map
    ]
    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    ev = _evaluate_task_for_assistant(
        state,
        target,
        asst,
        held_tasks,
        ext_loads=ext_loads,
        adjacent_states=adjacent_states,
        solve_mode="trial",
    )

    leave_errors: list[str] = []
    absolute_hard_errors: list[str] = []
    overridable_rule_errors: list[str] = []
    soft_warnings: list[str] = []

    if not ev["slot_allowed"]:
        absolute_hard_errors.append(ev["slot_reason"])
    if not ev["qualified"]:
        if not asst.can_work_period(target.period):
            p_zh = PERIOD_LABELS.get(target.period, target.period)
            overridable_rule_errors.append(f"{assistant_name} 已設定不上{p_zh}（{target.period}）")
        elif target.task_type == "clinic":
            overridable_rule_errors.append(
                f"{assistant_name} 未具備 {format_doctor_display(target.doctor_code or '')} 跟診資格"
            )
        else:
            role_zh = ROLE_TYPE_LABELS.get(target.role_type or "", "該職務")
            overridable_rule_errors.append(f"{assistant_name} 未具備{role_zh}資格")
    if ev["whole_day_leave"] is not None:
        leave_errors.append(f"與{ev['whole_day_leave']}衝突：{target.date} 全天禁止指派")
    for u in ev["leaves"]:
        scope_label = "全天" if u.scope == "ALL_DAY" else f"{u.scope} {u.start_time}-{u.end_time}"
        leave_errors.append(f"與請假衝突：{u.date} {scope_label}")
    for other in ev["overlapping"]:
        overridable_rule_errors.append(
            f"時段重疊：{other.target_label} ({other.start_time}-{other.end_time})"
        )
    if ev["over_day_clinics"] > 0:
        overridable_rule_errors.append(
            f"超過當日診數上限：合計 {ev['new_day_clinics']} 診 > {ev['daily_clinic_cap']} 診"
        )
    if ev["over_day_min"] > 0:
        overridable_rule_errors.append(
            f"超過當日工時上限：合計 {ev['new_day_min'] / 60:.1f}h > {ev['eff_daily_max_hours']:.1f}h"
        )
    if ev["over_week_min"] > 0:
        overridable_rule_errors.append(
            f"超過當週工時上限（{format_week_label(ev['week_key'], include_cycle=False)}）：合計 {ev['new_week_min'] / 60:.1f}h > {ev['eff_weekly_max_hours']:.1f}h"
        )
    if ev["over_hard_week_clinics"] > 0:
        hol_tag = "（國定假日週）" if ev["is_holiday_week"] else ""
        overridable_rule_errors.append(
            f"超過當週診數硬上限{hol_tag}（{format_week_label(ev['week_key'], include_cycle=False)}）：合計 {ev['new_week_clinics']} 診 > {ev['ceiling_week_clinic_cap']} 診"
        )
    elif ev["over_week_clinics"] > 0:
        soft_warnings.append(
            f"加派後超過個人週目標上限（{format_week_label(ev['week_key'], include_cycle=False)}）：合計 {ev['new_week_clinics']} 診（目標上限 {ev['week_clinic_cap']} 診）"
        )

    non_leave_hard_errors = absolute_hard_errors + overridable_rule_errors
    hard_errors = non_leave_hard_errors + leave_errors
    needs_leave_release = bool(leave_errors) and (not bool(absolute_hard_errors))
    leave_release_info = (
        {
            "date": target.date,
            "whole_day_leave": ev["whole_day_leave"],
            "has_scheduled_off": target.date in asst.scheduled_off_dates,
            "has_annual_leave": target.date in asst.annual_leave_dates,
            "unavailability_ids": [u.id for u in ev["leaves"]],
        }
        if needs_leave_release
        else None
    )
    if absolute_hard_errors:
        category = "blocked"
    elif needs_leave_release:
        category = "coordinate_leave"
    elif overridable_rule_errors or soft_warnings:
        category = "coordinate_now"
    else:
        category = "available"
    category_label = {
        "available": "可直接補位",
        "coordinate_now": "規則提醒（仍可排入）",
        "coordinate_leave": "需先解除請假",
        "blocked": "不可指派",
    }[category]

    all_warnings = hard_errors + soft_warnings
    return {
        "is_assigned": assistant_name in ca.get(clinic_id, []),
        "hard_errors": hard_errors,
        "soft_warnings": soft_warnings,
        "leave_errors": leave_errors,
        "non_leave_hard_errors": non_leave_hard_errors,
        "absolute_hard_errors": absolute_hard_errors,
        "overridable_rule_errors": overridable_rule_errors,
        "warnings": all_warnings,
        "hard_blocked": bool(hard_errors),
        "manual_blocked": bool(absolute_hard_errors),
        "can_add": (assistant_name not in ca.get(clinic_id, [])) and (not hard_errors),
        "needs_leave_release": needs_leave_release,
        "leave_release_info": leave_release_info,
        "category": category,
        "category_label": category_label,
    }


def suggest_manual_clinics_for_assistant(
    state: AppState,
    result: Optional[Union[ScheduleResult, dict[str, Any]]],
    assistant_name: str,
    week_key: str,
    adjacent_states: Optional[list[AppState]] = None,
) -> list[dict[str, Any]]:
    """List clinics in `week_key` prioritized by busiest open-doctor days for manual fill/support."""
    wk = week_key_for_date(week_key)
    wk_dates = set(week_workdates_mon_sat(wk))
    res_obj: Optional[ScheduleResult] = (
        ScheduleResult.from_dict(result) if isinstance(result, dict) else result
    )
    if res_obj is not None and getattr(res_obj, "has_incumbent", True):
        current_assignments = {k: list(v) for k, v in res_obj.clinic_assignments.items()}
    else:
        current_assignments = {c.id: list(c.locked_assistants) for c in state.active_clinics()}

    wk_clinics = [c for c in state.active_clinics() if c.date in wk_dates]
    day_clinic_count: dict[str, int] = {}
    period_clinic_count: dict[tuple[str, str], int] = {}
    for c in wk_clinics:
        day_clinic_count[c.date] = day_clinic_count.get(c.date, 0) + 1
        period_clinic_count[(c.date, c.period)] = period_clinic_count.get((c.date, c.period), 0) + 1

    gap_ids = {g.task_id for g in (res_obj.gaps if res_obj else [])}
    period_idx = {p: i for i, p in enumerate(PERIODS)}
    entries: list[dict[str, Any]] = []

    for c in wk_clinics:
        assigned = list(current_assignments.get(c.id, []))
        is_assigned = assistant_name in assigned
        if is_assigned:
            warnings: list[str] = []
            hard_blocked = False
            ev_man: dict[str, Any] = {
                "hard_errors": [],
                "soft_warnings": [],
                "leave_errors": [],
                "non_leave_hard_errors": [],
                "absolute_hard_errors": [],
                "overridable_rule_errors": [],
                "needs_leave_release": False,
                "leave_release_info": None,
                "category": "available",
                "category_label": "已排此診",
            }
        else:
            ev_man = evaluate_manual_clinic_assignment(
                state,
                c.id,
                assistant_name,
                current_assignments=current_assignments,
                adjacent_states=adjacent_states,
            )
            warnings = ev_man["warnings"]
            hard_blocked = ev_man["hard_blocked"]
        doc_rule = state.doctor_rules.get(c.doctor_code)
        doc_label = format_doctor_display(c.doctor_code, doc_rule.name if doc_rule else "")
        entries.append(
            {
                "clinic_id": c.id,
                "date": c.date,
                "period": c.period,
                "doctor_code": c.doctor_code,
                "doctor_label": doc_label,
                "start_time": c.start_time,
                "end_time": c.end_time,
                "day_clinic_count": day_clinic_count.get(c.date, 0),
                "period_clinic_count": period_clinic_count.get((c.date, c.period), 0),
                "assigned": assigned,
                "min_staff": c.min_staff,
                "desired_staff": c.desired_staff,
                "has_gap": c.id in gap_ids,
                "is_assigned": is_assigned,
                "warnings": warnings,
                "hard_blocked": hard_blocked,
                "manual_blocked": bool(ev_man.get("manual_blocked", False)),
                "can_add": (not is_assigned) and (not hard_blocked),
                "hard_errors": list(ev_man["hard_errors"]),
                "soft_warnings": list(ev_man["soft_warnings"]),
                "leave_errors": list(ev_man["leave_errors"]),
                "non_leave_hard_errors": list(ev_man["non_leave_hard_errors"]),
                "absolute_hard_errors": list(ev_man.get("absolute_hard_errors", [])),
                "overridable_rule_errors": list(ev_man.get("overridable_rule_errors", [])),
                "needs_leave_release": bool(ev_man["needs_leave_release"]),
                "leave_release_info": ev_man["leave_release_info"],
                "category": ev_man["category"],
                "category_label": ev_man["category_label"],
            }
        )

    entries.sort(
        key=lambda e: (
            0 if (not e["is_assigned"] and not e["hard_blocked"]) else (1 if e["is_assigned"] else 2),
            0 if not e["warnings"] else 1,
            0 if e["has_gap"] else 1,
            -e["day_clinic_count"],
            -e["period_clinic_count"],
            len(e["assigned"]) - e["desired_staff"],
            e["date"],
            period_idx.get(e["period"], 9),
            e["start_time"],
            e["clinic_id"],
        )
    )
    return entries


def rebuild_result_after_manual_edits(
    state: AppState,
    base_result: Optional[Union[ScheduleResult, dict[str, Any]]],
    new_clinic_assignments: dict[str, list[str]],
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
    validate_assignments: bool = True,
) -> ScheduleResult:
    """Recompute all ScheduleResult stats, summaries, gaps, alerts and fingerprints after manual roster edits."""
    prev_res: Optional[ScheduleResult] = (
        ScheduleResult.from_dict(base_result) if isinstance(base_result, dict) else base_result
    )
    all_tasks = _build_tasks(state)
    fallback_wks = (
        list(prev_res.target_week_keys)
        if (prev_res is not None and prev_res.target_week_keys)
        else None
    )
    resolved_target_weeks = _resolve_target_week_keys(
        state, all_tasks, target_week_keys if target_week_keys is not None else fallback_wks
    )
    target_wk_set = set(resolved_target_weeks)
    tasks = [t for t in all_tasks if week_key_for_date(t.date) in target_wk_set]
    if target_week_keys is None and not fallback_wks and not tasks and all_tasks:
        tasks = list(all_tasks)
        resolved_target_weeks = sorted(
            {
                week_key_for_date(t.date)
                for t in tasks
                if dt.date.fromisoformat(t.date).weekday() < 6
            }
        )

    clinic_assignments: dict[str, list[str]] = {
        t.task_id: sorted(dict.fromkeys(new_clinic_assignments.get(t.task_id, [])))
        for t in tasks
        if t.task_type == "clinic"
    }
    slot_violations: list[str] = []
    clinic_by_id = {c.id: c for c in state.clinics}
    for tid, names in (new_clinic_assignments or {}).items():
        if not names:
            continue
        cl_obj = clinic_by_id.get(tid)
        if cl_obj is not None:
            slot_ok, slot_reason = is_clinic_slot_allowed(cl_obj.date, cl_obj.period)
            if not slot_ok:
                slot_violations.append(
                    f"{cl_obj.date} {PERIOD_LABELS.get(cl_obj.period, cl_obj.period)}：{slot_reason}"
                )
    if slot_violations:
        raise ValueError("手動指派違反診所固定休診規則：\n" + "\n".join(slot_violations[:6]))

    if validate_assignments:
        violations: list[str] = []
        for t in tasks:
            if t.task_type != "clinic":
                continue
            for name in clinic_assignments.get(t.task_id, []):
                ev_man = evaluate_manual_clinic_assignment(
                    state,
                    t.task_id,
                    name,
                    current_assignments=clinic_assignments,
                    adjacent_states=adjacent_states,
                )
                for err in ev_man["hard_errors"]:
                    violations.append(f"{t.date} {PERIOD_LABELS.get(t.period, t.period)} {t.target_label} / {name}：{err}")
        if violations:
            raise ValueError("手動指派違反排班硬規則：\n" + "\n".join(violations[:6]))
    role_assignments: dict[str, list[str]] = (
        {k: list(v) for k, v in prev_res.role_assignments.items()} if prev_res is not None else {}
    )
    conflicts, valid_locks = _validate_locks_internal(
        state, tasks, adjacent_states=adjacent_states, solve_mode="trial"
    )
    input_fp = compute_state_fingerprint(state, resolved_target_weeks)
    ext_fp = compute_external_fingerprint(
        state, adjacent_states, target_week_keys=resolved_target_weeks
    )
    counting_rules_used = _get_counting_rules(state)

    assistant_stats = _compute_assistant_stats(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        valid_locks,
        adjacent_states=adjacent_states,
        target_week_keys=resolved_target_weeks,
    )
    summary_meta = _compute_clinic_headroom_summary(
        state,
        tasks,
        assistant_stats,
        adjacent_states=adjacent_states,
        target_week_keys=resolved_target_weeks,
    )
    gaps, complete_clinics, total_clinics = _analyze_gaps_and_backups(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        assistant_stats,
        adjacent_states=adjacent_states,
    )
    weekly_rows, cycle_rows, shortfall_rows = _build_weekly_and_cycle_summaries(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        adjacent_states=adjacent_states,
        target_week_keys=resolved_target_weeks,
    )
    diff = _compute_diff(tasks, clinic_assignments, role_assignments, gaps, prev_res)
    overflow_alerts, overflow_notice = _compute_weekly_overflow_alerts(
        state,
        resolved_target_weeks,
        adjacent_states=adjacent_states,
        weekly_rows=weekly_rows,
        cycle_rows=cycle_rows,
        shortfall_rows=shortfall_rows,
        solve_mode="manual",
        has_incumbent=True,
        clinic_assignments=clinic_assignments,
    )
    formal_ok = len(gaps) == 0 and len(shortfall_rows) == 0 and len(conflicts) == 0
    status_label = (
        "人工確認班表（已達標可列印）"
        if formal_ok
        else "人工調整確認（可列印）"
    )
    return ScheduleResult(
        solved_at=dt.datetime.now().isoformat(timespec="seconds"),
        status="MANUAL",
        is_proven_optimal=False,
        status_label=status_label,
        solve_time_sec=0.0,
        total_clinics=total_clinics,
        complete_clinics=complete_clinics,
        incomplete_clinics=total_clinics - complete_clinics,
        clinic_assignments=clinic_assignments,
        role_assignments=role_assignments,
        conflicts=conflicts,
        gaps=gaps,
        assistant_stats=assistant_stats,
        diff=diff,
        input_fingerprint=input_fp,
        external_fingerprint=ext_fp,
        has_incumbent=True,
        optimization_mode_label="人工確認班表（手動補班／加強人力）",
        minimal_tradeoff_note="已由排班人員手動調整／補班並確認班表，可直接輸出預覽並列印。",
        avg_clinics_per_assistant=summary_meta["avg_clinics_per_assistant"],
        avg_hours_per_assistant=summary_meta["avg_hours_per_assistant"],
        avg_weekly_clinics=summary_meta["avg_weekly_clinics"],
        avg_weekly_hours=summary_meta["avg_weekly_hours"],
        total_addable_clinics=summary_meta["total_addable_clinics"],
        total_remaining_hours=summary_meta["total_remaining_hours"],
        recommended_min_assistants=summary_meta["recommended_min_assistants"],
        surplus_assessment=summary_meta["surplus_assessment"],
        solve_mode="manual",
        formal_passed=formal_ok,
        is_diagnostic=False,
        formal_status_message="已由排班人員手動調整並確認班表",
        weekly_quota_rows=weekly_rows,
        cycle_summary_rows=cycle_rows,
        shortfall_rows=shortfall_rows,
        counting_rules_used=counting_rules_used,
        target_week_keys=list(resolved_target_weeks),
        weekly_overflow_alerts=overflow_alerts,
        overflow_notice=overflow_notice,
    )


def solve_schedule(
    state: AppState,
    time_limit_sec: float = 10.0,
    previous_result: Optional[Union[ScheduleResult, dict[str, Any]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
    should_stop: Optional[Any] = None,
    solve_mode: str = "trial",
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> ScheduleResult:
    """Strict 2-stage CP-SAT scheduler supporting 'formal', 'diagnostic', and 'trial' solve modes."""
    mode = str(solve_mode or "trial").strip()
    if mode not in ("formal", "diagnostic", "trial"):
        raise ValueError(f"無效的求解模式：{solve_mode!r}（僅支援 'formal' | 'diagnostic' | 'trial'）")

    t0 = time.perf_counter()
    all_tasks = _build_tasks(state, include_disallowed=True)
    resolved_target_weeks = _resolve_target_week_keys(state, all_tasks, target_week_keys)
    target_wk_set = set(resolved_target_weeks)
    tasks = [t for t in all_tasks if week_key_for_date(t.date) in target_wk_set]
    if target_week_keys is None and not tasks and all_tasks:
        tasks = list(all_tasks)
        resolved_target_weeks = sorted(
            {
                week_key_for_date(t.date)
                for t in tasks
                if dt.date.fromisoformat(t.date).weekday() < 6
            }
        )
    input_fp = compute_state_fingerprint(state, resolved_target_weeks)
    conflicts, valid_locks = _validate_locks_internal(
        state, tasks, adjacent_states=adjacent_states, solve_mode=mode
    )
    counting_rules_used = _get_counting_rules(state)
    ext_fp = compute_external_fingerprint(
        state, adjacent_states, target_week_keys=resolved_target_weeks
    )
    val_result = validate_schedule_inputs(state, week_keys=resolved_target_weeks)
    blocking_reasons = formal_blocking_reasons(state, week_keys=resolved_target_weeks)
    all_target_complete = bool(resolved_target_weeks) and all(
        is_week_data_complete(state, wk)[0] for wk in resolved_target_weeks
    )
    formal_precond_ok = (
        len(blocking_reasons) == 0
        and all_target_complete
        and len(val_result.pending_confirmation_issues) == 0
        and len(val_result.missing_weekly_offs) == 0
        and len(val_result.unlocked_weeks) == 0
        and are_counting_rules_confirmed(state)
    )

    prev_res: Optional[ScheduleResult] = None
    if isinstance(previous_result, ScheduleResult):
        prev_res = previous_result
    elif isinstance(previous_result, dict):
        prev_res = ScheduleResult.from_dict(previous_result)

    opt_mode_labels = {
        "formal": "正式排班（每週應排等式）",
        "diagnostic": "協調診斷試算（放寬週診次等式）",
        "trial": "最佳化（最少人力）",
    }

    # Edge case: no tasks at all
    if not tasks:
        empty_stats = _compute_assistant_stats(
            state, tasks, {}, {}, valid_locks, adjacent_states=adjacent_states, target_week_keys=resolved_target_weeks
        )
        empty_meta = _compute_clinic_headroom_summary(
            state, tasks, empty_stats, adjacent_states=adjacent_states, target_week_keys=resolved_target_weeks
        )
        weekly_rows, cycle_rows, shortfall_rows = _build_weekly_and_cycle_summaries(
            state, tasks, {}, {}, adjacent_states=adjacent_states, target_week_keys=resolved_target_weeks
        )
        if mode == "formal":
            target_set = set(resolved_target_weeks)
            formal_ok = (
                formal_precond_ok
                and len(shortfall_rows) == 0
                and len(conflicts) == 0
                and all(
                    r["data_complete"]
                    and (
                    r["delta"] == 0
                    or (r.get("proviso_11_applied") and r["delta"] == -1)
                    or (r.get("upper_cap_applied") and 0 <= r["actual_clinics"] <= r["required_clinics"])
                    or (r.get("no_off_override") and 0 <= r["delta"] <= 2)
                )
                    for r in weekly_rows
                    if r["week_key"] in target_set
                )
            )
            res_status = "OPTIMAL" if formal_ok else "INFEASIBLE"
            res_proven = formal_ok
            res_incumbent = formal_ok
            if formal_ok:
                res_label = "最佳解（已證明最佳）"
                used_p11 = any(
                    r.get("proviso_11_applied") for r in weekly_rows if r["week_key"] in target_set
                )
                formal_msg = (
                    "正式班表求解通過（已套用人力過多 11 診但書，上限 12 診並於四週 48 診週期內平衡調整）"
                    if used_p11
                    else "正式班表求解通過"
                )
            elif not formal_precond_ok:
                res_label = "前置條件未就緒（無法正式排班）"
                detail = "；".join(blocking_reasons[:5])
                formal_msg = f"無法產生符合規則的正式班表：{detail}" if detail else "無法產生符合規則的正式班表"
            else:
                res_label = "無可行解（硬限制衝突）"
                formal_msg = "無法產生符合規則的正式班表"
        elif mode == "diagnostic":
            formal_ok = False
            res_status = "OPTIMAL"
            res_proven = True
            res_incumbent = True
            res_label = "診斷試算完成"
            formal_msg = "無法產生符合規則的正式班表"
        else:
            formal_ok = False
            res_status = "OPTIMAL"
            res_proven = True
            res_incumbent = True
            res_label = "最佳解（已證明最佳）"
            formal_msg = "試排模式（未執行正式週診次等式驗證）"

        overflow_alerts, overflow_notice = _compute_weekly_overflow_alerts(
            state,
            resolved_target_weeks,
            adjacent_states=adjacent_states,
            weekly_rows=weekly_rows,
            cycle_rows=cycle_rows,
            shortfall_rows=shortfall_rows,
            solve_mode=mode,
            has_incumbent=res_incumbent,
            clinic_assignments=({} if res_incumbent else None),
        )
        return ScheduleResult(
            solved_at=dt.datetime.now().isoformat(timespec="seconds"),
            status=res_status,
            is_proven_optimal=res_proven,
            has_incumbent=res_incumbent,
            status_label=res_label,
            solve_time_sec=round(time.perf_counter() - t0, 3),
            total_clinics=0,
            complete_clinics=0,
            incomplete_clinics=0,
            clinic_assignments={},
            role_assignments={},
            conflicts=conflicts,
            gaps=[],
            assistant_stats=empty_stats,
            diff=None,
            input_fingerprint=input_fp,
            external_fingerprint=ext_fp,
            optimization_mode_label=opt_mode_labels[mode],
            minimal_tradeoff_note="本月目前沒有排定任何開診門診。",
            avg_clinics_per_assistant=empty_meta["avg_clinics_per_assistant"],
            avg_hours_per_assistant=empty_meta["avg_hours_per_assistant"],
            avg_weekly_clinics=empty_meta["avg_weekly_clinics"],
            avg_weekly_hours=empty_meta["avg_weekly_hours"],
            total_addable_clinics=empty_meta["total_addable_clinics"],
            total_remaining_hours=empty_meta["total_remaining_hours"],
            recommended_min_assistants=empty_meta["recommended_min_assistants"],
            surplus_assessment=empty_meta["surplus_assessment"],
            solve_mode=mode,
            formal_passed=formal_ok,
            is_diagnostic=(mode == "diagnostic"),
            formal_status_message=formal_msg,
            weekly_quota_rows=weekly_rows,
            cycle_summary_rows=cycle_rows,
            shortfall_rows=shortfall_rows,
            counting_rules_used=counting_rules_used,
            target_week_keys=list(resolved_target_weeks),
            weekly_overflow_alerts=overflow_alerts,
            overflow_notice=overflow_notice,
        )

    clinic_tasks = [t for t in tasks if t.task_type == "clinic"]
    role_tasks = [t for t in tasks if t.task_type == "role"]

    # Formal precondition gate: incomplete week, missing/excess 排休, unlocked week, or unconfirmed counting rules MUST fail formal mode
    if mode == "formal" and not formal_precond_ok:
        empty_clinic_asgn = {t.task_id: [] for t in clinic_tasks}
        empty_role_asgn = {t.task_id: [] for t in role_tasks}
        empty_stats = _compute_assistant_stats(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            valid_locks,
            adjacent_states=adjacent_states,
            target_week_keys=resolved_target_weeks,
        )
        empty_meta = _compute_clinic_headroom_summary(
            state, tasks, empty_stats, adjacent_states=adjacent_states, target_week_keys=resolved_target_weeks
        )
        no_inc_gaps, no_inc_complete, no_inc_total = _analyze_gaps_and_backups(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            empty_stats,
            adjacent_states=adjacent_states,
        )
        weekly_rows, cycle_rows, shortfall_rows = _build_weekly_and_cycle_summaries(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            adjacent_states=adjacent_states,
            target_week_keys=resolved_target_weeks,
        )
        overflow_alerts, overflow_notice = _compute_weekly_overflow_alerts(
            state,
            resolved_target_weeks,
            adjacent_states=adjacent_states,
            weekly_rows=weekly_rows,
            cycle_rows=cycle_rows,
            shortfall_rows=shortfall_rows,
            solve_mode=mode,
            has_incumbent=False,
            clinic_assignments=None,
        )
        detail = "；".join(blocking_reasons[:5])
        formal_msg = f"無法產生符合規則的正式班表：{detail}" if detail else "無法產生符合規則的正式班表"
        return ScheduleResult(
            solved_at=dt.datetime.now().isoformat(timespec="seconds"),
            status="INFEASIBLE",
            is_proven_optimal=False,
            has_incumbent=False,
            status_label="前置條件未就緒（無法正式排班）",
            solve_time_sec=round(time.perf_counter() - t0, 3),
            total_clinics=no_inc_total,
            complete_clinics=no_inc_complete,
            incomplete_clinics=no_inc_total - no_inc_complete,
            clinic_assignments=empty_clinic_asgn,
            role_assignments=empty_role_asgn,
            conflicts=conflicts,
            gaps=no_inc_gaps,
            assistant_stats=empty_stats,
            diff=None,
            input_fingerprint=input_fp,
            external_fingerprint=ext_fp,
            optimization_mode_label=opt_mode_labels[mode],
            avg_clinics_per_assistant=empty_meta["avg_clinics_per_assistant"],
            avg_hours_per_assistant=empty_meta["avg_hours_per_assistant"],
            avg_weekly_clinics=empty_meta["avg_weekly_clinics"],
            avg_weekly_hours=empty_meta["avg_weekly_hours"],
            total_addable_clinics=empty_meta["total_addable_clinics"],
            total_remaining_hours=empty_meta["total_remaining_hours"],
            recommended_min_assistants=empty_meta["recommended_min_assistants"],
            surplus_assessment=empty_meta["surplus_assessment"],
            solve_mode=mode,
            formal_passed=False,
            is_diagnostic=False,
            formal_status_message=formal_msg,
            weekly_quota_rows=weekly_rows,
            cycle_summary_rows=cycle_rows,
            shortfall_rows=shortfall_rows,
            counting_rules_used=counting_rules_used,
            target_week_keys=list(resolved_target_weeks),
            weekly_overflow_alerts=overflow_alerts,
            overflow_notice=overflow_notice,
        )

    # -----------------------------------------------------------------------
    # Stage 1: Strictly maximize number of complete CLINICS first
    # -----------------------------------------------------------------------

    s1_budget = max(0.0005, float(time_limit_sec) * 0.35)
    ctx1 = _build_base_model(
        state,
        tasks,
        valid_locks,
        adjacent_states=adjacent_states,
        solve_mode=mode,
        target_week_keys=resolved_target_weeks,
        include_single_day_vars=True,
    )
    m1 = ctx1["model"]
    if clinic_tasks:
        m1.Maximize(sum(ctx1["is_complete"][t.task_id] for t in clinic_tasks))
    else:
        m1.Maximize(sum(ctx1["is_complete"].values()))

    solver1 = _configure_solver(s1_budget)
    status1 = _solve_with_cancel(solver1, m1, should_stop)

    if status1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        elapsed = round(time.perf_counter() - t0, 3)
        all_conflicts = list(conflicts) + list(ctx1["unmet_avail_day_conflicts"])
        if status1 == cp_model.INFEASIBLE:
            status_str = "INFEASIBLE"
            status_lbl = "無可行解（硬限制衝突）"
        elif should_stop and should_stop():
            status_str = "CANCELLED"
            status_lbl = "已中止求解（尚未取得可行解）"
        elif status1 == cp_model.MODEL_INVALID:
            status_str = "MODEL_INVALID"
            status_lbl = "排班模型無效"
        else:
            status_str = "UNKNOWN"
            status_lbl = "求解逾時（尚無可行解）"
        empty_clinic_asgn = {t.task_id: [] for t in clinic_tasks}
        empty_role_asgn = {t.task_id: [] for t in role_tasks}
        empty_stats = _compute_assistant_stats(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            valid_locks,
            adjacent_states=adjacent_states,
            target_week_keys=resolved_target_weeks,
        )
        empty_meta = _compute_clinic_headroom_summary(
            state, tasks, empty_stats, adjacent_states=adjacent_states, target_week_keys=resolved_target_weeks
        )
        no_inc_gaps, no_inc_complete, no_inc_total = _analyze_gaps_and_backups(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            empty_stats,
            adjacent_states=adjacent_states,
        )
        weekly_rows, cycle_rows, shortfall_rows = _build_weekly_and_cycle_summaries(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            adjacent_states=adjacent_states,
            target_week_keys=resolved_target_weeks,
        )
        overflow_alerts, overflow_notice = _compute_weekly_overflow_alerts(
            state,
            resolved_target_weeks,
            adjacent_states=adjacent_states,
            weekly_rows=weekly_rows,
            cycle_rows=cycle_rows,
            shortfall_rows=shortfall_rows,
            solve_mode=mode,
            has_incumbent=False,
            clinic_assignments=None,
        )
        unmet_msgs = [c.reason for c in ctx1["unmet_avail_day_conflicts"][:3]]
        if mode in ("formal", "diagnostic"):
            detail = "；".join(unmet_msgs) if unmet_msgs else ""
            formal_msg = f"無法產生符合規則的正式班表：{detail}" if detail else "無法產生符合規則的正式班表"
        else:
            formal_msg = "試排模式未取得可行解"
        return ScheduleResult(
            solved_at=dt.datetime.now().isoformat(timespec="seconds"),
            status=status_str,
            is_proven_optimal=False,
            has_incumbent=False,
            status_label=status_lbl,
            solve_time_sec=elapsed,
            total_clinics=no_inc_total,
            complete_clinics=no_inc_complete,
            incomplete_clinics=no_inc_total - no_inc_complete,
            clinic_assignments=empty_clinic_asgn,
            role_assignments=empty_role_asgn,
            conflicts=all_conflicts,
            gaps=no_inc_gaps,
            assistant_stats=empty_stats,
            diff=None,
            input_fingerprint=input_fp,
            external_fingerprint=ext_fp,
            optimization_mode_label=opt_mode_labels[mode],
            avg_clinics_per_assistant=empty_meta["avg_clinics_per_assistant"],
            avg_hours_per_assistant=empty_meta["avg_hours_per_assistant"],
            avg_weekly_clinics=empty_meta["avg_weekly_clinics"],
            avg_weekly_hours=empty_meta["avg_weekly_hours"],
            total_addable_clinics=empty_meta["total_addable_clinics"],
            total_remaining_hours=empty_meta["total_remaining_hours"],
            recommended_min_assistants=empty_meta["recommended_min_assistants"],
            surplus_assessment=empty_meta["surplus_assessment"],
            solve_mode=mode,
            formal_passed=False,
            is_diagnostic=(mode == "diagnostic"),
            formal_status_message=formal_msg,
            weekly_quota_rows=weekly_rows,
            cycle_summary_rows=cycle_rows,
            shortfall_rows=shortfall_rows,
            counting_rules_used=counting_rules_used,
            target_week_keys=list(resolved_target_weeks),
            weekly_overflow_alerts=overflow_alerts,
            overflow_notice=overflow_notice,
        )

    best_complete_primary = int(round(solver1.ObjectiveValue()))
    s1_x_vals = {k: int(solver1.Value(v)) for k, v in ctx1["x"].items()}
    s1_comp_vals = {k: int(solver1.Value(v)) for k, v in ctx1["is_complete"].items()}

    # -----------------------------------------------------------------------
    # Stage 1b (large schedules): quickly prove exact optimal shortages,
    # minimal headcount, and minimum single-clinic days (~0.2-0.5s) so Stage 2
    # deterministically eliminates isolated 1-clinic days and focuses cleanly
    # on hours/clinic balance, overflow/proviso trade-offs & pairing preferences.
    # -----------------------------------------------------------------------
    s1b_pinned = False
    s1b_pin_headcount = False
    s1b_pin_excess_full = False
    s1b_best_short = 0
    s1b_best_role_short = 0
    s1b_best_diag = 0
    s1b_best_headcount = 0
    s1b_best_reg_headcount = 0
    s1b_best_p11 = 0
    s1b_best_ucap_sf = 0
    s1b_best_singles = 0
    s1b_best_consec_full = 0
    s1b_best_splits = 0
    s1b_pin_zero_handoff = False
    s1b_best_excess_full = 0
    s1b_best_ef_weighted = 0
    s1b_best_ef_by_wk: dict[str, int] = {}
    s1b_best_f2am = 0
    s1b_pin_f2am = False
    s1c_pin_f2wk = False
    s1c_best_f2wk = 0
    elapsed_after_s1 = time.perf_counter() - t0
    rem_budget = max(0.0005, float(time_limit_sec) - elapsed_after_s1)

    if len(clinic_tasks) >= 40 and not (should_stop and should_stop()):
        s1b_budget = min(3.0, rem_budget * 0.40)
        s1b_min_one_avail = bool(_get_counting_rules(state)["require_min_one_clinic_on_available_day"])

        def _build_stage1b(pin_trial_min_staff: bool, pin_zero_handoff: bool = False):
            c1b = _build_base_model(
                state,
                tasks,
                valid_locks,
                adjacent_states=adjacent_states,
                solve_mode=mode,
                target_week_keys=resolved_target_weeks,
                include_single_day_vars=True,
            )
            mod = c1b["model"]
            xv = c1b["x"]
            mod.Add(sum(c1b["is_complete"][t.task_id] for t in clinic_tasks) >= best_complete_primary)
            if pin_trial_min_staff:
                for ct in clinic_tasks:
                    reg_el = [
                        n
                        for n in c1b["eligible_assts_by_task"][ct.task_id]
                        if n in state.assistants and not state.assistants[n].is_trainee
                    ]
                    if reg_el:
                        mod.Add(sum(xv[(n, ct.task_id)] for n in reg_el) == ct.min_staff)
            for k, val in s1_x_vals.items():
                if k in xv:
                    mod.AddHint(xv[k], val)
            if pin_zero_handoff:
                for v in c1b.get("handoff_1630_break_vars", []):
                    mod.Add(v == 0)
            terms: list[cp_model.LinearExpr] = []
            for v in c1b["short_min"].values():
                terms.append(50_000_000 * v)
            for v in c1b["short_indep"].values():
                terms.append(50_000_000 * v)
            for v in c1b["short_desig"].values():
                terms.append(50_000_000 * v)
            for t in role_tasks:
                terms.append(10_000_000 * (1 - c1b["is_complete"][t.task_id]))
            for v in c1b["short_role"].values():
                terms.append(8_000_000 * v)
            if mode == "diagnostic":
                for v in c1b["shortfall_vars"].values():
                    terms.append(5_000_000 * v)
                for v in c1b["over_quota_vars"].values():
                    terms.append(5_000_000 * v)
            for a_vars in c1b["clinic_vars_by_asst"].values():
                for var in a_vars:
                    terms.append(1_000_000 * var)
            for p11 in c1b["proviso_drop_vars"].values():
                terms.append(3_000_000 * p11)
            for u_sf in c1b["upper_cap_shortfall_vars"].values():
                terms.append(3_500_000 * u_sf)
            for v in c1b["single_clinic_day_vars"]:
                terms.append(200_000 * v)
            for v in c1b["consec_full_vars"]:
                terms.append(80_000 * v)
            for v in c1b["split_am_eve_vars"]:
                terms.append(55_000 * v)
            ef_list: list[tuple[str, str, int, cp_model.IntVar]] = []
            for (a_name, wk), min_full in c1b["min_full_days_by_asst_wk"].items():
                f_vars = c1b["full_day_vars_by_asst_wk"].get((a_name, wk), [])
                ext_f = c1b["ext_full_days_by_asst_wk"].get((a_name, wk), 0)
                if f_vars:
                    ef = mod.NewIntVar(0, len(f_vars) + ext_f, f"s1b_ef_{a_name}_{wk}")
                    mod.Add(ef >= sum(f_vars) + ext_f - min_full)
                    w_ef = c1b["excess_full_weight_by_asst_wk"].get((a_name, wk), 18_000)
                    ef_list.append((a_name, wk, w_ef, ef))
                    terms.append(w_ef * ef)
            if mode == "trial":
                for v in c1b["full_to_am_vars"]:
                    terms.append(14_000 * v)
            mod.Minimize(sum(terms) if terms else 0)
            return c1b, mod, xv, ef_list

        can_pin_trial_min = (
            mode == "trial"
            and best_complete_primary == len(clinic_tasks)
            and not role_tasks
            and all(
                sum(
                    1
                    for (an, tid) in valid_locks
                    if tid == ct.task_id and an in state.assistants and not state.assistants[an].is_trainee
                )
                <= ct.min_staff
                for ct in clinic_tasks
            )
        )
        try_zero_handoff = bool(
            mode == "trial" and best_complete_primary == len(clinic_tasks) and not role_tasks
        )
        ctx1b, m1b, x1b, s1b_ef_entries = _build_stage1b(can_pin_trial_min, try_zero_handoff)
        solver1b = _configure_solver(s1b_budget)
        status1b = _solve_with_cancel(solver1b, m1b, should_stop)
        if (can_pin_trial_min or try_zero_handoff) and status1b == cp_model.INFEASIBLE and not (should_stop and should_stop()):
            try_zero_handoff = False
            ctx1b, m1b, x1b, s1b_ef_entries = _build_stage1b(False, False)
            rem_1b_fb = max(0.0005, min(s1b_budget, float(time_limit_sec) - (time.perf_counter() - t0)) * 0.45)
            solver1b = _configure_solver(rem_1b_fb)
            status1b = _solve_with_cancel(solver1b, m1b, should_stop)
        if status1b in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            s1_x_vals = {k: int(solver1b.Value(v)) for k, v in x1b.items()}
            s1_comp_vals = {k: int(solver1b.Value(v)) for k, v in ctx1b["is_complete"].items()}
        if status1b == cp_model.OPTIMAL:
            s1b_pinned = True
            s1b_pin_zero_handoff = bool(try_zero_handoff and ctx1b.get("handoff_1630_break_vars"))
            s1b_pin_headcount = not bool(ctx1b["proviso_drop_vars"] or ctx1b["upper_cap_shortfall_vars"])
            s1b_best_short = (
                sum(int(solver1b.Value(v)) for v in ctx1b["short_min"].values())
                + sum(int(solver1b.Value(v)) for v in ctx1b["short_indep"].values())
                + sum(int(solver1b.Value(v)) for v in ctx1b["short_desig"].values())
            )
            s1b_best_role_short = (
                sum(10 * (1 - int(solver1b.Value(ctx1b["is_complete"][t.task_id]))) for t in role_tasks)
                + sum(8 * int(solver1b.Value(v)) for v in ctx1b["short_role"].values())
            )
            if mode == "diagnostic":
                s1b_best_diag = (
                    sum(int(solver1b.Value(v)) for v in ctx1b["shortfall_vars"].values())
                    + sum(int(solver1b.Value(v)) for v in ctx1b["over_quota_vars"].values())
                )
            s1b_best_headcount = sum(
                int(solver1b.Value(var))
                for a_vars in ctx1b["clinic_vars_by_asst"].values()
                for var in a_vars
            )
            s1b_best_reg_headcount = sum(
                int(solver1b.Value(var))
                for a_nm, a_vars in ctx1b["clinic_vars_by_asst"].items()
                if a_nm in state.assistants and not state.assistants[a_nm].is_trainee
                for var in a_vars
            )
            s1b_best_p11 = sum(int(solver1b.Value(p)) for p in ctx1b["proviso_drop_vars"].values())
            s1b_best_ucap_sf = sum(int(solver1b.Value(u)) for u in ctx1b["upper_cap_shortfall_vars"].values())
            s1b_best_singles = sum(int(solver1b.Value(v)) for v in ctx1b["single_clinic_day_vars"])
            s1b_best_consec_full = sum(int(solver1b.Value(v)) for v in ctx1b["consec_full_vars"])
            s1b_best_splits = sum(int(solver1b.Value(v)) for v in ctx1b["split_am_eve_vars"])
            s1b_best_excess_full = sum(int(solver1b.Value(ef)) for _, _, _, ef in s1b_ef_entries)
            s1b_best_ef_weighted = sum(w_ef * int(solver1b.Value(ef)) for _, _, w_ef, ef in s1b_ef_entries)
            for _an, wk, _w_ef, ef in s1b_ef_entries:
                s1b_best_ef_by_wk[wk] = s1b_best_ef_by_wk.get(wk, 0) + int(solver1b.Value(ef))
            s1b_pin_excess_full = bool(s1b_ef_entries)
            if mode == "trial" and ctx1b["full_to_am_vars"]:
                s1b_best_f2am = sum(int(solver1b.Value(v)) for v in ctx1b["full_to_am_vars"])
                s1b_pin_f2am = (s1b_best_f2am == 0)
            # Stage 1c (trial mode large schedules): prove exact minimum full_to_work (~0.8s)
            # reusing m1b so Stage 2 closes its LP gap immediately without 1,500-pt integrality stall.
            if (
                mode == "trial"
                and s1b_pin_headcount
                and s1b_best_short == 0
                and s1b_best_singles == 0
                and s1b_best_consec_full == 0
                and s1b_best_splits == 0
                and s1b_pin_excess_full
                and s1b_pin_f2am
                and ctx1b["full_to_work_vars"]
                and s1b_best_reg_headcount == sum(t.min_staff for t in clinic_tasks)
                and not (should_stop and should_stop())
            ):
                if not can_pin_trial_min:
                    for ct in clinic_tasks:
                        reg_el1 = [
                            n
                            for n in ctx1b["eligible_assts_by_task"][ct.task_id]
                            if n in state.assistants and not state.assistants[n].is_trainee
                        ]
                        if reg_el1:
                            m1b.Add(sum(x1b[(n, ct.task_id)] for n in reg_el1) == ct.min_staff)
                for v in (
                    ctx1b["single_clinic_day_vars"]
                    + ctx1b["consec_full_vars"]
                    + ctx1b["split_am_eve_vars"]
                    + ctx1b["full_to_am_vars"]
                ):
                    m1b.Add(v == 0)
                if s1b_best_excess_full == 0:
                    for (a_name, wk), min_full in ctx1b["min_full_days_by_asst_wk"].items():
                        f_vars = ctx1b["full_day_vars_by_asst_wk"].get((a_name, wk), [])
                        ext_f = ctx1b["ext_full_days_by_asst_wk"].get((a_name, wk), 0)
                        if f_vars:
                            m1b.Add(sum(f_vars) + ext_f <= min_full)
                else:
                    m1b.Add(sum(w_ef * ef for _, _, w_ef, ef in s1b_ef_entries) <= s1b_best_ef_weighted)
                    for (a_name, wk), min_full in ctx1b["min_full_days_by_asst_wk"].items():
                        if s1b_best_ef_by_wk.get(wk, 0) == 0:
                            f_vars = ctx1b["full_day_vars_by_asst_wk"].get((a_name, wk), [])
                            ext_f = ctx1b["ext_full_days_by_asst_wk"].get((a_name, wk), 0)
                            if f_vars:
                                m1b.Add(sum(f_vars) + ext_f <= min_full)
                m1b.ClearHints()
                for k, val in s1_x_vals.items():
                    if k in x1b:
                        m1b.AddHint(x1b[k], val)
                m1b.Minimize(sum(ctx1b["full_to_work_vars"]))
                rem_after_1b = max(0.0005, float(time_limit_sec) - (time.perf_counter() - t0))
                solver1c = _configure_solver(min(2.5, rem_after_1b * 0.4))
                status1c = _solve_with_cancel(solver1c, m1b, should_stop)
                if status1c in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    s1_x_vals = {k: int(solver1c.Value(v)) for k, v in x1b.items()}
                    s1_comp_vals = {k: int(solver1c.Value(v)) for k, v in ctx1b["is_complete"].items()}
                if status1c == cp_model.OPTIMAL:
                    s1c_pin_f2wk = True
                    s1c_best_f2wk = int(round(solver1c.ObjectiveValue()))

    # -----------------------------------------------------------------------
    # Stage 2: Strict hierarchy:
    #   complete clinics (Stage 1) -> hard shortages -> roles -> [diagnostic shortfalls]
    #   -> minimal clinic headcount -> single-clinic-day avoidance -> minutes-based monthly/weekly hour balance
    #   -> clinic/eve/hl balance -> desired/extra support -> preferences -> stability
    # -----------------------------------------------------------------------
    elapsed_so_far = time.perf_counter() - t0
    s2_budget = max(0.0005, float(time_limit_sec) - elapsed_so_far)

    ctx2 = _build_base_model(
        state,
        tasks,
        valid_locks,
        adjacent_states=adjacent_states,
        solve_mode=mode,
        target_week_keys=resolved_target_weeks,
    )
    m2 = ctx2["model"]
    x2 = ctx2["x"]

    # Lock Stage 1 primary completeness floor (clinic completeness)
    if clinic_tasks:
        m2.Add(sum(ctx2["is_complete"][t.task_id] for t in clinic_tasks) >= best_complete_primary)
    else:
        m2.Add(sum(ctx2["is_complete"].values()) >= best_complete_primary)

    # Warm-start from Stage 1 / Stage 1b solution
    for k, val in s1_x_vals.items():
        if k in x2:
            m2.AddHint(x2[k], val)
    for k, val in s1_comp_vals.items():
        if k in ctx2["is_complete"]:
            m2.AddHint(ctx2["is_complete"][k], val)

    obj_terms: list[cp_model.LinearExpr] = []

    if s1b_pinned:
        # Lock Stage 1b exact optimal primary values as hard constraints so Stage 2 optimizes fairness & prefs cleanly
        short_sum_expr = (
            sum(ctx2["short_min"].values())
            + sum(ctx2["short_indep"].values())
            + sum(ctx2["short_desig"].values())
        )
        m2.Add(short_sum_expr <= s1b_best_short)
        if role_tasks:
            role_pen_expr = (
                sum(10 * (1 - ctx2["is_complete"][t.task_id]) for t in role_tasks)
                + sum(8 * v for v in ctx2["short_role"].values())
            )
            m2.Add(role_pen_expr <= s1b_best_role_short)
        if mode == "diagnostic" and (ctx2["shortfall_vars"] or ctx2["over_quota_vars"]):
            diag_expr = sum(ctx2["shortfall_vars"].values()) + sum(ctx2["over_quota_vars"].values())
            m2.Add(diag_expr <= s1b_best_diag)
        all_c_vars2 = [var for a_vars in ctx2["clinic_vars_by_asst"].values() for var in a_vars]
        if s1b_pin_headcount:
            if all_c_vars2:
                m2.Add(sum(all_c_vars2) <= s1b_best_headcount)
            # Exact cardinality tightening: if short_min==0 for all clinics and sum(reg) == sum(min_staff),
            # then every clinic mathematically satisfies regular_expr == t.min_staff!
            if (
                s1b_best_short == 0
                and clinic_tasks
                and s1b_best_reg_headcount == sum(t.min_staff for t in clinic_tasks)
            ):
                for ct in clinic_tasks:
                    reg_el = [
                        n
                        for n in ctx2["eligible_assts_by_task"][ct.task_id]
                        if n in state.assistants and not state.assistants[n].is_trainee
                    ]
                    if reg_el:
                        m2.Add(sum(x2[(n, ct.task_id)] for n in reg_el) == ct.min_staff)
        else:
            # Keep minimal headcount in objective alongside proviso_drop_vars (+2,000,000 net per 11-clinic drop)
            for var in all_c_vars2:
                obj_terms.append(1_000_000 * var)
            if ctx2["proviso_drop_vars"]:
                if s1b_best_p11 == 0:
                    for p11 in ctx2["proviso_drop_vars"].values():
                        m2.Add(p11 == 0)
                else:
                    m2.Add(sum(ctx2["proviso_drop_vars"].values()) <= s1b_best_p11)
            if ctx2["upper_cap_shortfall_vars"]:
                if s1b_best_ucap_sf == 0:
                    for u_sf in ctx2["upper_cap_shortfall_vars"].values():
                        m2.Add(u_sf == 0)
                else:
                    m2.Add(sum(ctx2["upper_cap_shortfall_vars"].values()) <= s1b_best_ucap_sf)
        if ctx2["single_clinic_day_vars"]:
            if s1b_best_singles == 0:
                for v in ctx2["single_clinic_day_vars"]:
                    m2.Add(v == 0)
            else:
                m2.Add(sum(ctx2["single_clinic_day_vars"]) <= s1b_best_singles)
        if ctx2["consec_full_vars"]:
            if s1b_best_consec_full == 0:
                for v in ctx2["consec_full_vars"]:
                    m2.Add(v == 0)
            else:
                m2.Add(sum(ctx2["consec_full_vars"]) <= s1b_best_consec_full)
        if ctx2["split_am_eve_vars"]:
            if s1b_best_splits == 0:
                for v in ctx2["split_am_eve_vars"]:
                    m2.Add(v == 0)
            else:
                m2.Add(sum(ctx2["split_am_eve_vars"]) <= s1b_best_splits)
        if s1b_pin_zero_handoff and ctx2.get("handoff_1630_break_vars"):
            for v in ctx2["handoff_1630_break_vars"]:
                m2.Add(v == 0)
    else:
        # 1) Minimize remaining clinic hard-requirement shortages (weight 50,000,000)
        for v in ctx2["short_min"].values():
            obj_terms.append(50_000_000 * v)
        for v in ctx2["short_indep"].values():
            obj_terms.append(50_000_000 * v)
        for v in ctx2["short_desig"].values():
            obj_terms.append(50_000_000 * v)

        # 1b) Role completeness & shortages (strictly below hard clinic shortages)
        for t in role_tasks:
            obj_terms.append(10_000_000 * (1 - ctx2["is_complete"][t.task_id]))
        for v in ctx2["short_role"].values():
            obj_terms.append(8_000_000 * v)

        # 1c) In diagnostic mode, heavily penalize BOTH weekly quota shortfalls and excesses BEFORE minimal headcount
        if mode == "diagnostic":
            for sf_var in ctx2["shortfall_vars"].values():
                obj_terms.append(5_000_000 * sf_var)
            for ov_var in ctx2["over_quota_vars"].values():
                obj_terms.append(5_000_000 * ov_var)

        # 2) Strictly minimal clinic staffing (do NOT pad min_staff=1 up to desired_staff=5)
        for a_vars in ctx2["clinic_vars_by_asst"].values():
            for var in a_vars:
                obj_terms.append(1_000_000 * var)

    # 2a) Surplus-11 proviso drop penalty (+2,000,000 net above minimal headcount, strictly above max 6*200,000 single-day & ov1+ov2+ov3=70,000) + 4-week 48-clinic cycle balance
    for u_sf in ctx2["upper_cap_shortfall_vars"].values():
        obj_terms.append(3_500_000 * u_sf)

    proviso_drop_vars = ctx2["proviso_drop_vars"]
    if proviso_drop_vars:
        for p11 in proviso_drop_vars.values():
            obj_terms.append(3_000_000 * p11)

        # Collect strictly earlier prior-week deficits within the same 4-week cycle from finalized adjacent months
        prior_cycle_deficits = collect_prior_cycle_deficits(
            state, adjacent_states, target_week_keys=resolved_target_weeks
        )

        cyc_indices = sorted({cycle_index_for_date(wk) for (_, wk) in proviso_drop_vars})
        reg_assts_cyc = [a for a in state.active_assistants() if not a.is_trainee]
        for c_idx in cyc_indices:
            max_cyc_drop = m2.NewIntVar(0, 8, f"max_cyc_drop_c{c_idx}")
            for a in reg_assts_cyc:
                a_p11s = [
                    v
                    for (an, wk), v in proviso_drop_vars.items()
                    if an == a.name and cycle_index_for_date(wk) == c_idx
                ]
                prior_d = prior_cycle_deficits.get((a.name, c_idx), 0)
                if not a_p11s and prior_d == 0:
                    continue
                cyc_drop_expr = (sum(a_p11s) if a_p11s else 0) + prior_d
                m2.Add(max_cyc_drop >= cyc_drop_expr)
                cyc_over1 = m2.NewIntVar(0, 8, f"cyc_over1_{a.name}_c{c_idx}")
                cyc_over2 = m2.NewIntVar(0, 8, f"cyc_over2_{a.name}_c{c_idx}")
                m2.Add(cyc_over1 >= cyc_drop_expr - 1)
                m2.Add(cyc_over2 >= cyc_drop_expr - 2)
                obj_terms.extend([60_000 * cyc_over1, 120_000 * cyc_over2])
            obj_terms.append(30_000 * max_cyc_drop)

    # 2b) Discourage isolated 1-clinic half-days ("既然來上班了 至少2診" -> prefer 0 or >=2 clinics/day)
    if not s1b_pinned:
        for v in ctx2["single_clinic_day_vars"]:
            obj_terms.append(200_000 * v)

    # 2b2) Strictly avoid back-to-back 3-clinic full days ("兩個三診不可排在一起，連續六診會離職")
    if not s1b_pinned:
        for v in ctx2["consec_full_vars"]:
            obj_terms.append(80_000 * v)

    # 2c) Strongly prefer adjacent 2-clinic days (早+午 or 午+晚), avoiding split 早+晚 without 午 (> 2 * 24,000 excess_full)
    if not s1b_pinned:
        for v in ctx2["split_am_eve_vars"]:
            obj_terms.append(55_000 * v)

    # 2c2) 16:30 handoff continuity ("因爲助理不變"): Dr.I PM assistants stay for Dr.K 16:30 whenever feasible
    if not s1b_pin_zero_handoff:
        for v in ctx2.get("handoff_1630_break_vars", []):
            obj_terms.append(40_000 * v)

    # 2d) Universal minimum-full-day rule (excess 3-clinic 早中晚 days above min_full_days = max(0, R - top max_work_days of min(2, cap_d)))
    #     -> 24,000 weight for assistants with 特休 or reduced weekly target (<12) in week wk, 18,000 otherwise (strictly above full_to_am = 14,000)
    pin_ef_zero = s1b_pin_excess_full and s1b_best_excess_full == 0
    s2_pinned_ef_terms: list[cp_model.LinearExpr] = []
    can_pin_zero_ef_wks = (
        s1b_pin_excess_full
        and s1b_best_singles == 0
        and s1b_best_consec_full == 0
        and s1b_best_splits == 0
        and (mode != "trial" or s1b_best_f2am == 0)
    )
    for (a_name, wk), min_full in ctx2["min_full_days_by_asst_wk"].items():
        f_vars = ctx2["full_day_vars_by_asst_wk"].get((a_name, wk), [])
        ext_f = ctx2["ext_full_days_by_asst_wk"].get((a_name, wk), 0)
        if f_vars:
            if pin_ef_zero or (can_pin_zero_ef_wks and s1b_best_ef_by_wk.get(wk, 0) == 0):
                m2.Add(sum(f_vars) + ext_f <= min_full)
            elif s1b_pin_excess_full:
                excess_full = m2.NewIntVar(0, len(f_vars) + ext_f, f"excess_full_{a_name}_{wk}")
                m2.Add(excess_full >= sum(f_vars) + ext_f - min_full)
                w_ef = ctx2["excess_full_weight_by_asst_wk"].get((a_name, wk), 18_000)
                s2_pinned_ef_terms.append(w_ef * excess_full)
            else:
                excess_full = m2.NewIntVar(0, len(f_vars) + ext_f, f"excess_full_{a_name}_{wk}")
                m2.Add(excess_full >= sum(f_vars) + ext_f - min_full)
                w_ef = ctx2["excess_full_weight_by_asst_wk"].get((a_name, wk), 18_000)
                obj_terms.append(w_ef * excess_full)
    if s2_pinned_ef_terms:
        m2.Add(sum(s2_pinned_ef_terms) <= s1b_best_ef_weighted)
    for v in ctx2.get("no_off_extra_vars", {}).values():
        obj_terms.append(50 * v)

    # 2e) Post-full-day recovery ("三診後不要接早午：隔天 OFF 優先，午+晚次之，早班強烈避免")
    if s1b_pin_f2am and ctx2["full_to_am_vars"]:
        for v in ctx2["full_to_am_vars"]:
            m2.Add(v == 0)
    else:
        for v in ctx2["full_to_am_vars"]:
            obj_terms.append(14_000 * v)
    if s1c_pin_f2wk and ctx2["full_to_work_vars"]:
        if s1c_best_f2wk == 0:
            for v in ctx2["full_to_work_vars"]:
                m2.Add(v == 0)
        else:
            m2.Add(sum(ctx2["full_to_work_vars"]) <= s1c_best_f2wk)
    else:
        for v in ctx2["full_to_work_vars"]:
            obj_terms.append(1_500 * v)

    # 3) Fairness: minutes-based monthly & Sun-Sat weekly hours balance FIRST, then clinic/eve/hl balance
    all_weeks = month_week_indices(state.year, state.month, {t.week for t in tasks})
    all_sun_sat_weeks = ctx2["all_sun_sat_weeks"]
    ext_loads = ctx2["ext_loads"]
    active_assts = [a for a in state.active_assistants() if not a.is_trainee]
    if active_assts:
        n_assts = len(active_assts)
        asst_target_w = {
            a.name: max(1, min(HARD_WEEKLY_CLINIC_CAP, int(a.weekly_target_clinics)))
            for a in active_assts
        }
        sum_target_w = max(1, sum(asst_target_w.values()))
        total_clinic_slots = sum(t.min_staff for t in clinic_tasks)

        avg_clinic_dur = (
            sum(t.duration_min for t in clinic_tasks) // max(1, len(clinic_tasks))
            if clinic_tasks
            else 180
        )
        total_req_min = sum(t.min_staff * t.duration_min for t in clinic_tasks)

        # Monthly worked + carryover minutes per active assistant (scaled proportionally to weekly_target_clinics)
        by_asst_date_keys: dict[str, list[str]] = {a.name: [] for a in active_assts}
        for (a_name, d_str) in ctx2["billable_vars_by_asst_date"]:
            by_asst_date_keys.setdefault(a_name, []).append(d_str)

        for a in active_assts:
            w_a = asst_target_w[a.name]
            target_m_min = (total_req_min * w_a) // sum_target_w
            target_m_low = (total_clinic_slots * w_a) // sum_target_w
            target_m_high = (total_clinic_slots * w_a + sum_target_w - 1) // sum_target_w

            carry = max(-4.0, min(4.0, float(state.carryover_balance.get(a.name, 0.0))))
            carry_min = int(round(carry * avg_clinic_dur))
            day_terms = [
                (dur, v)
                for d_str in by_asst_date_keys.get(a.name, [])
                for dur, v in ctx2["billable_vars_by_asst_date"].get((a.name, d_str), [])
            ]
            worked_min_expr = sum(dur * v for dur, v in day_terms) if day_terms else 0
            adj_var = m2.NewIntVar(-2000, 30000, f"adj_m_min_{a.name}")
            m2.Add(adj_var == worked_min_expr + carry_min)

            m_over0 = m2.NewIntVar(0, 500, f"m_min_over0_{a.name}")
            m_under0 = m2.NewIntVar(0, 500, f"m_min_under0_{a.name}")
            m_over1 = m2.NewIntVar(0, 500, f"m_min_over1_{a.name}")
            m_under1 = m2.NewIntVar(0, 500, f"m_min_under1_{a.name}")
            m2.Add(30 * m_over0 >= adj_var - (target_m_min + 150))
            m2.Add(30 * m_under0 >= (target_m_min - 150) - adj_var)
            m2.Add(60 * m_over1 >= adj_var - (target_m_min + 240))
            m2.Add(60 * m_under1 >= (target_m_min - 240) - adj_var)
            obj_terms.extend([120 * m_over0, 120 * m_under0, 300 * m_over1, 300 * m_under1])

            adj_low = max(0, round(target_m_low - carry))
            adj_high = max(adj_low, round(target_m_high - carry))
            m_vars = ctx2["clinic_vars_by_asst"].get(a.name, [])
            if m_vars:
                m_cnt = sum(m_vars)
                mc_over1 = m2.NewIntVar(0, 80, f"m_over1_{a.name}")
                mc_over2 = m2.NewIntVar(0, 80, f"m_over2_{a.name}")
                mc_under1 = m2.NewIntVar(0, 80, f"m_under1_{a.name}")
                mc_under2 = m2.NewIntVar(0, 80, f"m_under2_{a.name}")
                m2.Add(mc_over1 >= m_cnt - adj_high)
                m2.Add(mc_over2 >= m_cnt - (adj_high + 2))
                m2.Add(mc_under1 >= adj_low - m_cnt)
                m2.Add(mc_under2 >= (adj_low - 2) - m_cnt)
                obj_terms.extend([60 * mc_over1, 180 * mc_over2, 60 * mc_under1, 180 * mc_under2])

        # Sun-Sat weekly hours balance (including adjacent-month external minutes)
        for wk in all_sun_sat_weeks:
            wk_req_min = sum(
                t.min_staff * t.duration_min
                for t in clinic_tasks
                if week_key_for_date(t.date) == wk
            )
            tot_ext_min = sum(ext_loads.get((a.name, wk), (0, 0))[1] for a in active_assts)
            tot_wk_min = wk_req_min + tot_ext_min
            for a in active_assts:
                w_a = asst_target_w[a.name]
                target_wk_min = (tot_wk_min * w_a) // sum_target_w
                _ec, ext_m = ext_loads.get((a.name, wk), (0, 0))
                wk_terms = ctx2["billable_vars_by_asst_wk"].get((a.name, wk), [])
                if not wk_terms and ext_m == 0:
                    continue
                wk_expr = (sum(dur * v for dur, v in wk_terms) if wk_terms else 0) + ext_m
                wk_over = m2.NewIntVar(0, 6000, f"wk_over_{a.name}_{wk}")
                wk_under = m2.NewIntVar(0, 6000, f"wk_under_{a.name}_{wk}")
                m2.Add(wk_over >= wk_expr - (target_wk_min + 240))
                m2.Add(wk_under >= (target_wk_min - 240) - wk_expr)
                obj_terms.extend([6 * wk_over, 6 * wk_under])

        week_slots_map: dict[int, int] = {}
        for t in clinic_tasks:
            week_slots_map[t.week] = week_slots_map.get(t.week, 0) + t.min_staff

        for a in active_assts:
            w_a = asst_target_w[a.name]
            for w in all_weeks:
                vars_w = ctx2["clinic_vars_by_asst_week"].get((a.name, w), [])
                if not vars_w:
                    continue
                w_slots = week_slots_map.get(w, 0)
                avg_w_low = (w_slots * w_a) // sum_target_w
                avg_w_high = (w_slots * w_a + sum_target_w - 1) // sum_target_w
                cnt_w = sum(vars_w)
                w_over = m2.NewIntVar(0, 30, f"w_bal_over_{a.name}_w{w}")
                w_under = m2.NewIntVar(0, 30, f"w_bal_under_{a.name}_w{w}")
                m2.Add(w_over >= cnt_w - (avg_w_high + 1))
                m2.Add(w_under >= (avg_w_low - 1) - cnt_w)
                obj_terms.extend([40 * w_over, 40 * w_under])

        # Evening shift balance (averaged across evening-eligible assistants only)
        total_eve_slots = sum(t.min_staff for t in clinic_tasks if t.period == "EVE")
        eve_eligible_cnt = max(1, sum(1 for a in active_assts if a.can_evening))
        avg_eve = max(1, (total_eve_slots + eve_eligible_cnt - 1) // eve_eligible_cnt)
        for a in active_assts:
            ev_vars = ctx2["eve_vars_by_asst"].get(a.name, [])
            if ev_vars:
                ev_over = m2.NewIntVar(0, 40, f"eve_over_{a.name}")
                m2.Add(sum(ev_vars) - avg_eve <= ev_over)
                obj_terms.append(120 * ev_over)

        # High-load shift balance
        total_hl_slots = sum(t.min_staff for t in clinic_tasks if t.is_high_load)
        if total_hl_slots > 0:
            avg_hl = max(1, (total_hl_slots + len(active_assts) - 1) // len(active_assts))
            for a in active_assts:
                hl_vars = ctx2["high_load_vars_by_asst"].get(a.name, [])
                if hl_vars:
                    hl_over = m2.NewIntVar(0, 40, f"hl_over_{a.name}")
                    m2.Add(sum(hl_vars) - avg_hl <= hl_over)
                    obj_terms.append(120 * hl_over)

    # 4) Desired staff / extra support & piecewise overflow spread across ALL doctors
    #    (strictly subordinate to minimal headcount & shortfalls; fills desired_staff before overflowing above desired_staff)
    for t in tasks:
        if t.task_type == "clinic" and t.task_id in ctx2["short_desired"]:
            weight = 25 if (t.extra_support > 0 or t.is_high_load) else 12
            obj_terms.append(weight * ctx2["short_desired"][t.task_id])
    for ov1, ov2, ov3 in ctx2["clinic_overflow_vars"].values():
        obj_terms.extend([4_000 * ov1, 16_000 * ov2, 50_000 * ov3])

    # 5) Preferred doctor-assistant & daily assistant-assistant pairings (subordinate to minutes balance)
    asst_map = {a.name: a for a in active_assts}
    for t in tasks:
        if t.task_type != "clinic":
            continue
        elig_list = ctx2["eligible_assts_by_task"][t.task_id]
        if t.preferred_assistants:
            pref_set = set(t.preferred_assistants)
            for a_name in elig_list:
                if a_name not in pref_set:
                    obj_terms.append(2 * x2[(a_name, t.task_id)])
        doc_norm = normalize_doctor_code(t.doctor_code or "")
        for a_name in elig_list:
            asst_obj = asst_map.get(a_name)
            if asst_obj and asst_obj.preferred_doctors:
                if doc_norm not in {normalize_doctor_code(d) for d in asst_obj.preferred_doctors}:
                    obj_terms.append(1 * x2[(a_name, t.task_id)])

    # Assistant preferred_pairings (only create pair vars when explicitly configured)
    pair_specs: set[tuple[str, str]] = set()
    for a in active_assts:
        for p_name in a.preferred_pairings:
            if p_name in asst_map and p_name != a.name:
                pair_specs.add(tuple(sorted((a.name, p_name))))
    if pair_specs:
        for t in clinic_tasks:
            elig_set = set(ctx2["eligible_assts_by_task"][t.task_id])
            for a1, a2 in sorted(pair_specs):
                if a1 in elig_set and a2 in elig_set:
                    pv = m2.NewBoolVar(f"pair_{a1}_{a2}_{t.task_id}")
                    m2.Add(pv <= x2[(a1, t.task_id)])
                    m2.Add(pv <= x2[(a2, t.task_id)])
                    obj_terms.append(1 * (1 - pv))

    # 6) Mild stability preference vs previous_result (tie-breaker only)
    if prev_res is not None:
        for t in tasks:
            prev_assigned = set(
                prev_res.clinic_assignments.get(t.task_id, [])
                if t.task_type == "clinic"
                else prev_res.role_assignments.get(t.task_id, [])
            )
            if prev_assigned:
                for a_name in ctx2["eligible_assts_by_task"][t.task_id]:
                    if a_name not in prev_assigned:
                        obj_terms.append(1 * x2[(a_name, t.task_id)])

    m2.Minimize(sum(obj_terms) if obj_terms else 0)

    solver2 = _configure_solver(s2_budget)
    if len(clinic_tasks) >= 40:
        # Stop Stage 2 once within 96 soft preference tie-breaker points (strictly below 120-pt monthly/eve/hl fairness & all recovery/overflow/proviso weights)
        solver2.parameters.absolute_gap_limit = 96
    status2 = _solve_with_cancel(solver2, m2, should_stop)

    # Extract final assignment from Stage 2 if solved, else Stage 1 fallback
    if status2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        final_x = {k: int(solver2.Value(v)) for k, v in x2.items()}
        is_proven_optimal = (status1 == cp_model.OPTIMAL and status2 == cp_model.OPTIMAL)
        final_status = "OPTIMAL" if is_proven_optimal else "FEASIBLE"
    else:
        final_x = s1_x_vals
        is_proven_optimal = False
        final_status = "FEASIBLE"

    if mode == "diagnostic":
        status_label = "診斷試算完成（已量化每週診次缺額）"
    elif is_proven_optimal:
        status_label = "最佳解（已證明最佳）"
    else:
        status_label = "可行試排（限時未證明最佳）"

    clinic_assignments: dict[str, list[str]] = {}
    role_assignments: dict[str, list[str]] = {}
    for t in tasks:
        assigned = sorted(
            a_name
            for a_name in ctx2["eligible_assts_by_task"][t.task_id]
            if final_x.get((a_name, t.task_id), 0) == 1
        )
        if t.task_type == "clinic":
            clinic_assignments[t.task_id] = assigned
        else:
            role_assignments[t.task_id] = assigned

    minimal_vs_desired_cnt = sum(
        1
        for t in clinic_tasks
        if t.desired_staff > t.min_staff
        and sum(
            1
            for n in clinic_assignments.get(t.task_id, [])
            if not (n in state.assistants and state.assistants[n].is_trainee)
        )
        < t.desired_staff
    )
    if mode == "diagnostic":
        tradeoff_note = (
            "協調診斷試算模式：僅放寬每週應排診次等式以量化差額，排休、特休、資格、時段重疊與 9h/40h 工時上限仍嚴格遵守。"
        )
    elif minimal_vs_desired_cnt > 0:
        tradeoff_note = (
            f"採「最少必要人力」與「分鐘級工時平衡」優先：共有 {minimal_vs_desired_cnt} 診依最低人力開診（未自動加滿理想/支援人數），"
            "工時平均優先於偏好指定；若特定診次需多人支援，請調整「最低人數」或手動加派。"
        )
    else:
        tradeoff_note = "所有門診已滿足最低與理想需求，並以分鐘級工時平衡與跨月真實週上限完成配置。"

    # Compute stats, weekly/cycle quota summaries, gaps & backup candidates, diff, and headroom
    assistant_stats = _compute_assistant_stats(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        valid_locks,
        adjacent_states=adjacent_states,
        target_week_keys=resolved_target_weeks,
    )
    summary_meta = _compute_clinic_headroom_summary(
        state, tasks, assistant_stats, adjacent_states=adjacent_states, target_week_keys=resolved_target_weeks
    )
    gaps, complete_clinics, total_clinics = _analyze_gaps_and_backups(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        assistant_stats,
        adjacent_states=adjacent_states,
    )
    weekly_rows, cycle_rows, shortfall_rows = _build_weekly_and_cycle_summaries(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        adjacent_states=adjacent_states,
        target_week_keys=resolved_target_weeks,
    )
    diff = _compute_diff(tasks, clinic_assignments, role_assignments, gaps, prev_res)

    all_conflicts = list(conflicts) + list(ctx2["unmet_avail_day_conflicts"])
    if mode == "formal":
        target_set = set(resolved_target_weeks)
        formal_ok = (
            formal_precond_ok
            and final_status in ("OPTIMAL", "FEASIBLE")
            and len(all_conflicts) == 0
            and len(shortfall_rows) == 0
            and all(
                r["data_complete"]
                and (
                    r["delta"] == 0
                    or (r.get("proviso_11_applied") and r["delta"] == -1)
                    or (r.get("upper_cap_applied") and 0 <= r["actual_clinics"] <= r["required_clinics"])
                    or (r.get("no_off_override") and 0 <= r["delta"] <= 2)
                )
                for r in weekly_rows
                if r["week_key"] in target_set
            )
        )
        if formal_ok:
            used_p11 = any(
                r.get("proviso_11_applied") for r in weekly_rows if r["week_key"] in target_set
            )
            formal_msg = (
                "正式班表求解通過（已套用人力過多 11 診但書，上限 12 診並於四週 48 診週期內平衡調整）"
                if used_p11
                else "正式班表求解通過"
            )
        else:
            detail = "；".join(blocking_reasons[:5])
            formal_msg = (
                f"無法產生符合規則的正式班表：{detail}"
                if detail
                else "無法產生符合規則的正式班表"
            )
            if not formal_precond_ok:
                status_label = "前置條件未就緒（無法正式排班）"
            elif len(all_conflicts) > 0:
                status_label = "鎖班或規則衝突（無法正式排班）"
    elif mode == "diagnostic":
        formal_ok = False
        formal_msg = "無法產生符合規則的正式班表"
    else:
        formal_ok = False
        formal_msg = "試排模式（未執行正式週診次等式驗證）"

    overflow_alerts, overflow_notice = _compute_weekly_overflow_alerts(
        state,
        resolved_target_weeks,
        adjacent_states=adjacent_states,
        weekly_rows=weekly_rows,
        cycle_rows=cycle_rows,
        shortfall_rows=shortfall_rows,
        solve_mode=mode,
        has_incumbent=True,
        clinic_assignments=clinic_assignments,
    )
    return ScheduleResult(
        solved_at=dt.datetime.now().isoformat(timespec="seconds"),
        status=final_status,
        is_proven_optimal=is_proven_optimal,
        status_label=status_label,
        solve_time_sec=round(time.perf_counter() - t0, 3),
        total_clinics=total_clinics,
        complete_clinics=complete_clinics,
        incomplete_clinics=total_clinics - complete_clinics,
        clinic_assignments=clinic_assignments,
        role_assignments=role_assignments,
        conflicts=all_conflicts,
        gaps=gaps,
        assistant_stats=assistant_stats,
        diff=diff,
        input_fingerprint=input_fp,
        external_fingerprint=ext_fp,
        optimization_mode_label=opt_mode_labels[mode],
        minimal_tradeoff_note=tradeoff_note,
        avg_clinics_per_assistant=summary_meta["avg_clinics_per_assistant"],
        avg_hours_per_assistant=summary_meta["avg_hours_per_assistant"],
        avg_weekly_clinics=summary_meta["avg_weekly_clinics"],
        avg_weekly_hours=summary_meta["avg_weekly_hours"],
        total_addable_clinics=summary_meta["total_addable_clinics"],
        total_remaining_hours=summary_meta["total_remaining_hours"],
        recommended_min_assistants=summary_meta["recommended_min_assistants"],
        surplus_assessment=summary_meta["surplus_assessment"],
        solve_mode=mode,
        formal_passed=formal_ok,
        is_diagnostic=(mode == "diagnostic"),
        formal_status_message=formal_msg,
        weekly_quota_rows=weekly_rows,
        cycle_summary_rows=cycle_rows,
        shortfall_rows=shortfall_rows,
        counting_rules_used=counting_rules_used,
        target_week_keys=list(resolved_target_weeks),
        weekly_overflow_alerts=overflow_alerts,
        overflow_notice=overflow_notice,
    )


# ---------------------------------------------------------------------------
# Post-Solve Analytics: Stats, Gaps, Backup Candidates & Diff
# ---------------------------------------------------------------------------

def _compute_assistant_stats(
    state: AppState,
    tasks: list[_Task],
    clinic_assignments: dict[str, list[str]],
    role_assignments: dict[str, list[str]],
    valid_locks: set[tuple[str, str]],
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[list[str]] = None,
) -> dict[str, AssistantStats]:
    stats: dict[str, AssistantStats] = {}
    ext_loads = compute_external_week_loads(state, adjacent_states)
    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    ext_sun_sat_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    resolved_weeks = _resolve_target_week_keys(state, tasks, target_week_keys)

    scope_dates = {d for wk in resolved_weeks for d in week_workdates_mon_sat(wk)}
    leaves_by_asst: dict[str, int] = {}
    for name, asst in state.assistants.items():
        leave_dates = set(asst.scheduled_off_dates) | set(asst.annual_leave_dates)
        leaves_by_asst[name] = len(leave_dates & scope_dates)
    for u in state.unavailabilities:
        if u.date in scope_dates:
            leaves_by_asst[u.assistant_name] = leaves_by_asst.get(u.assistant_name, 0) + 1

    # Map tasks assigned per assistant
    tasks_by_asst: dict[str, list[_Task]] = {name: [] for name in state.assistants}
    for t in tasks:
        assigned = (
            clinic_assignments.get(t.task_id, [])
            if t.task_type == "clinic"
            else role_assignments.get(t.task_id, [])
        )
        for name in assigned:
            tasks_by_asst.setdefault(name, []).append(t)

    all_weeks = month_week_indices(state.year, state.month, {t.week for t in tasks})

    period_windows = {
        "AM": ("09:00", "12:00"),
        "PM": ("14:00", "17:30"),
        "EVE": ("18:00", "21:30"),
    }

    by_date_tasks_by_asst: dict[str, dict[str, list[_Task]]] = {}

    for name in state.assistants:
        a_tasks = sorted(
            tasks_by_asst.get(name, []),
            key=lambda t: (0 if t.task_type == "clinic" else 1, t.date, t.start_min, t.end_min),
        )
        # Group by date to compute exact interval-union worked minutes per day & incremental shift hours
        by_date_tasks: dict[str, list[_Task]] = {}
        by_week_tasks: dict[int, list[_Task]] = {w: [] for w in all_weeks}
        by_wk_tasks: dict[str, list[_Task]] = {}
        for t in a_tasks:
            by_date_tasks.setdefault(t.date, []).append(t)
            by_week_tasks.setdefault(t.week, []).append(t)
            by_wk_tasks.setdefault(week_key_for_date(t.date), []).append(t)
        by_date_tasks_by_asst[name] = by_date_tasks

        weekly_min = {str(w): 0 for w in all_weeks}
        ext_weekly_clinics: dict[str, int] = {}
        ext_weekly_hours: dict[str, float] = {}
        for w in all_weeks:
            ws = real_week_start_for_month_week(state.year, state.month, w)
            ec, em = ext_loads.get((name, ws), (0, 0))
            ext_weekly_clinics[str(w)] = ec
            ext_weekly_hours[str(w)] = round(em / 60.0, 2)

        daily_min: dict[str, int] = {}
        total_min = 0
        evening_count = 0
        high_load_count = 0
        shifts: list[dict[str, Any]] = []

        adds_by_task_id: dict[str, int] = {}
        for d_str, d_list in by_date_tasks.items():
            # Clinics are mutually exclusive and billed first; roles add only uncovered minutes
            seen_intervals: list[tuple[int, int]] = []
            for dt_task in d_list:
                before = union_duration_minutes(seen_intervals)
                seen_intervals.append((dt_task.start_min, dt_task.end_min))
                after = union_duration_minutes(seen_intervals)
                adds_by_task_id[dt_task.task_id] = max(0, after - before)
            daily_min[d_str] = union_duration_minutes(seen_intervals)

        # Sort chronologically for handoff note & shift output
        a_tasks_chrono = sorted(
            a_tasks,
            key=lambda t: (t.date, t.start_min, t.end_min, t.task_type),
        )
        prev_end_by_date: dict[str, tuple[int, str]] = {}
        for t in a_tasks_chrono:
            adds_min = adds_by_task_id.get(t.task_id, t.duration_min)
            w_key = str(t.week)
            weekly_min.setdefault(w_key, 0)

            if t.task_type == "clinic":
                if t.period == "EVE":
                    evening_count += 1
                if t.is_high_load:
                    high_load_count += 1

            total_min += adds_min
            weekly_min[w_key] += adds_min

            handoff_note = ""
            if t.task_type == "clinic":
                prev_info = prev_end_by_date.get(t.date)
                if prev_info is not None and prev_info[0] == t.start_min:
                    handoff_note = f"{t.start_time} 接班（接續 {prev_info[1]}）"
                prev_end_by_date[t.date] = (t.end_min, t.target_label)

            shifts.append(
                {
                    "task_id": t.task_id,
                    "task_type": t.task_type,
                    "date": t.date,
                    "period": t.period,
                    "target_label": t.target_label,
                    "start_time": t.start_time,
                    "end_time": t.end_time,
                    "hours": round(adds_min / 60.0, 2),
                    "is_locked": (name, t.task_id) in valid_locks,
                    "is_high_load": t.is_high_load,
                    "handoff_note": handoff_note,
                }
            )

        # Unified clinic counting using state.counting_rules
        total_clinics = sum(_count_tasks_clinics(state, d_list) for d_list in by_date_tasks.values())
        weekly_clinics = {
            str(w): _count_tasks_clinics(state, by_week_tasks.get(w, []))
            for w in all_weeks
        }

        asst_obj = state.assistants[name]
        sun_sat_clinics: dict[str, int] = {}
        sun_sat_hours: dict[str, float] = {}
        sun_sat_required: dict[str, int] = {}
        for wk in resolved_weeks:
            ec, em = ext_sun_sat_loads.get((name, wk), (0, 0))
            sun_sat_clinics[wk] = sum(
                _count_tasks_clinics(
                    state,
                    by_date_tasks.get(d_s, []) + ext_tasks_by_asst_date.get((name, d_s), []),
                )
                for d_s in week_dates_sun_sat(wk)
            )
            inc_wk_min = 0
            for d_s in week_dates_sun_sat(wk):
                ext_d = ext_tasks_by_asst_date.get((name, d_s), [])
                loc_d = by_date_tasks.get(d_s, [])
                if loc_d:
                    inc_wk_min += max(0, _task_union_minutes(loc_d + ext_d) - _task_union_minutes(ext_d))
            wk_min = inc_wk_min + em
            sun_sat_hours[wk] = round(wk_min / 60.0, 2)
            sun_sat_required[wk] = compute_assistant_week_quota(
                state, asst_obj, wk, adjacent_states=adjacent_states
            ).required_clinics

        max_day_h = round(max(daily_min.values()) / 60.0, 2) if daily_min else 0.0
        stats[name] = AssistantStats(
            name=name,
            total_clinics=total_clinics,
            total_hours=round(total_min / 60.0, 2),
            evening_count=evening_count,
            high_load_count=high_load_count,
            weekly_clinics=weekly_clinics,
            weekly_hours={k: round(v / 60.0, 2) for k, v in weekly_min.items()},
            max_daily_hours_worked=max_day_h,
            leave_count=leaves_by_asst.get(name, 0),
            shifts=shifts,
            external_weekly_clinics=ext_weekly_clinics,
            external_weekly_hours=ext_weekly_hours,
            sun_sat_weekly_clinics=sun_sat_clinics,
            sun_sat_weekly_hours=sun_sat_hours,
            sun_sat_weekly_required=sun_sat_required,
        )

    # Compute weekly/monthly headroom & Tuesday AM overtime availability per assistant
    tuesday_dates = [
        d_str
        for d_str in sorted(scope_dates)
        if dt.date.fromisoformat(d_str).weekday() == 1
    ]
    c_rule = state.doctor_rules.get("C")
    tue_s, tue_e = c_rule.get_period_times(None, "AM") if c_rule else ("09:00", "12:00")
    tue_s_min, tue_e_min = hhmm_to_min(tue_s), hhmm_to_min(tue_e)

    for name, st_obj in stats.items():
        asst = state.assistants.get(name)
        if asst is None:
            continue
        rem_clinics_map: dict[str, int] = {}
        rem_hours_map: dict[str, float] = {}
        addable_map: dict[str, int] = {}
        by_date_tasks = by_date_tasks_by_asst.get(name, {})

        if asst.active and not asst.archived and not asst.is_trainee:
            eff_d_max_min = int(round(state.effective_daily_max_hours(asst) * 60))
            eff_w_max_min = int(round(state.effective_weekly_max_hours(asst) * 60))

            legacy_week_ids = [str(week_index_for_date(week_workdates_mon_sat(wk)[0])) for wk in resolved_weeks]
            use_legacy_ids = len(set(legacy_week_ids)) == len(legacy_week_ids)
            for wk, legacy_id in zip(resolved_weeks, legacy_week_ids):
                w_key = legacy_id if use_legacy_ids else wk
                worked_c = st_obj.sun_sat_weekly_clinics[wk]
                total_w_min = int(round(st_obj.sun_sat_weekly_hours[wk] * 60))
                quota = compute_assistant_week_quota(state, asst, wk, adjacent_states=adjacent_states)
                w_cap = _effective_week_clinic_cap(state, asst, quota, solve_mode="trial")
                rem_c = max(0, w_cap - worked_c)

                feasible_slots_in_week = 0
                feasible_add_min_in_week = 0
                for d_str in week_workdates_mon_sat(wk):
                    wd = dt.date.fromisoformat(d_str).weekday()
                    if wd >= 6:
                        continue
                    if is_assistant_off_on_date(state, name, d_str):
                        continue
                    day_tasks = by_date_tasks.get(d_str, []) + ext_tasks_by_asst_date.get((name, d_str), [])
                    day_used_min = _task_union_minutes(day_tasks)
                    day_rem_min = max(0, eff_d_max_min - day_used_min)
                    if day_rem_min < 180:
                        continue
                    for p in PERIODS:
                        if not is_clinic_slot_allowed(d_str, p)[0]:
                            continue
                        if not asst.can_work_period(p):
                            continue
                        p_s, p_e = period_windows[p]
                        p_s_m, p_e_m = hhmm_to_min(p_s), hhmm_to_min(p_e)
                        if any(
                            dt_t.period == p or intervals_overlap(dt_t.start_min, dt_t.end_min, p_s_m, p_e_m)
                            for dt_t in day_tasks
                        ):
                            continue
                        if any(
                            u.assistant_name == name
                            and u.date == d_str
                            and u.overlaps_interval(p_s, p_e)
                            for u in state.unavailabilities
                        ):
                            continue
                        if day_rem_min >= 180:
                            day_rem_min -= 180
                            feasible_slots_in_week += 1
                            feasible_add_min_in_week += 180

                rem_w_cap_min = max(0, eff_w_max_min - total_w_min)
                rem_feasible_min = min(rem_w_cap_min, feasible_add_min_in_week)
                rem_h = round(rem_feasible_min / 60.0, 2)
                add_c = max(
                    0,
                    min(
                        rem_c,
                        feasible_slots_in_week,
                        rem_w_cap_min // 180,
                    ),
                )
                rem_clinics_map[w_key] = rem_c
                rem_hours_map[w_key] = rem_h
                addable_map[w_key] = add_c

            # Check each Tuesday AM (e.g. Dr. C Tuesday AM implant overtime) using shared evaluator
            free_tuesdays: list[str] = []
            held = tasks_by_asst.get(name, [])
            for d_str in tuesday_dates:
                w_num = week_index_for_date(d_str)
                dummy_t = _Task(
                    task_id=f"{d_str}_AM_OVT",
                    task_type="clinic",
                    date=d_str,
                    period="AM",
                    week=w_num,
                    start_time=tue_s,
                    end_time=tue_e,
                    start_min=tue_s_min,
                    end_min=tue_e_min,
                    duration_min=max(0, tue_e_min - tue_s_min),
                    target_label="週二早診植牙加班",
                    doctor_code="C" if "C" in state.doctor_rules else None,
                )
                ev = _evaluate_task_for_assistant(
                    state,
                    dummy_t,
                    asst,
                    held,
                    ext_loads=ext_sun_sat_loads,
                    adjacent_states=adjacent_states,
                    check_day_pattern=True,
                )
                if ev["is_feasible"]:
                    free_tuesdays.append(d_str)
            st_obj.tuesday_am_free_dates = free_tuesdays

        st_obj.weekly_remaining_clinics = rem_clinics_map
        st_obj.weekly_remaining_hours = rem_hours_map
        st_obj.weekly_addable_clinics = addable_map
        st_obj.total_addable_clinics = sum(addable_map.values())
        st_obj.total_remaining_hours = round(sum(rem_hours_map.values()), 1)

    # Compute monthly over/under deltas vs active regular assistant average for next-month reference
    active_names = [a.name for a in state.active_assistants() if not a.is_trainee and a.name in stats]
    if active_names:
        avg_c = sum(stats[n].total_clinics for n in active_names) / len(active_names)
        avg_h = sum(stats[n].total_hours for n in active_names) / len(active_names)
        for n in active_names:
            st_obj = stats[n]
            dc = round(st_obj.total_clinics - avg_c, 1)
            dh = round(st_obj.total_hours - avg_h, 1)
            st_obj.avg_clinics_benchmark = round(avg_c, 1)
            st_obj.delta_clinics_vs_avg = dc
            st_obj.delta_hours_vs_avg = dh
            if dc >= 0.5:
                st_obj.next_month_note = f"多上 +{dc:g} 診 (+{dh:.1f}h) → 下月可少排"
            elif dc <= -0.5:
                st_obj.next_month_note = f"少上 {dc:g} 診 ({dh:.1f}h) → 下月可補排"
            else:
                st_obj.next_month_note = "均衡（±0 診）"

    return stats


def _compute_clinic_headroom_summary(
    state: AppState,
    tasks: list[_Task],
    assistant_stats: dict[str, AssistantStats],
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Summarize minimal-staffing averages, remaining headroom, and clinic demand even with 0 active staff."""
    clinic_tasks = [t for t in tasks if t.task_type == "clinic"]
    by_date: dict[str, list[_Task]] = {}
    slots_by_wk: dict[str, int] = {}
    min_by_wk: dict[str, int] = {}
    for t in clinic_tasks:
        by_date.setdefault(t.date, []).append(t)
        wk = week_key_for_date(t.date)
        slots_by_wk[wk] = slots_by_wk.get(wk, 0) + t.min_staff
        min_by_wk[wk] = min_by_wk.get(wk, 0) + t.min_staff * t.duration_min

    peak_concurrent = 0
    for d_tasks in by_date.values():
        pts = sorted({t.start_min for t in d_tasks} | {t.end_min for t in d_tasks})
        for p in pts[:-1]:
            cur = sum(t.min_staff for t in d_tasks if t.start_min <= p < t.end_min)
            peak_concurrent = max(peak_concurrent, cur)

    hol_set = set(state.national_holidays) | set(state.holiday_dates.keys())
    for adj in (adjacent_states or []):
        hol_set.update(adj.national_holidays)
        hol_set.update(adj.holiday_dates.keys())

    weekly_vol_need = 0
    for wk, s_cnt in slots_by_wk.items():
        w_min = min_by_wk.get(wk, 0)
        hol_cnt = sum(1 for d in week_dates_sun_sat(wk) if d in hol_set)
        w_div = max(
            1,
            min(max(0, HARD_WEEKLY_CLINIC_CAP - 2 * hol_cnt), int(state.holiday_weekly_clinic_cap))
            if hol_cnt > 0
            else HARD_WEEKLY_CLINIC_CAP,
        )
        need_c = (s_cnt + w_div - 1) // w_div
        need_h = (w_min + 2399) // 2400  # 40h = 2400 min
        weekly_vol_need = max(weekly_vol_need, need_c, need_h)

    rec_min = max(peak_concurrent, weekly_vol_need) if clinic_tasks else 0

    active_assts = [a for a in state.active_assistants() if not a.is_trainee]
    active_names = [a.name for a in active_assts if a.name in assistant_stats]
    n_active = len(active_names)
    if n_active == 0:
        msg = (
            f"尚無在職助理；依尖峰 ({peak_concurrent} 人) 與週上限估算，至少需 {rec_min} 位人力。"
            if rec_min > 0
            else "尚無在職助理且本月無開診需求。"
        )
        return {
            "avg_clinics_per_assistant": 0.0,
            "avg_hours_per_assistant": 0.0,
            "avg_weekly_clinics": 0.0,
            "avg_weekly_hours": 0.0,
            "total_addable_clinics": 0,
            "total_remaining_hours": 0.0,
            "recommended_min_assistants": rec_min,
            "surplus_assessment": msg,
        }

    avg_c = round(sum(assistant_stats[n].total_clinics for n in active_names) / n_active, 1)
    avg_h = round(sum(assistant_stats[n].total_hours for n in active_names) / n_active, 1)

    eq_weeks = max(1, len(target_week_keys or default_target_week_keys(state)))
    avg_wc = round(avg_c / eq_weeks, 1)
    avg_wh = round(avg_h / eq_weeks, 1)

    tot_add = sum(assistant_stats[n].total_addable_clinics for n in active_names)
    tot_rem_h = round(sum(assistant_stats[n].total_remaining_hours for n in active_names), 1)

    surplus_n = max(0, n_active - rec_min)
    if surplus_n > 0:
        surplus_txt = (
            f"在每週 12 診／40h 上限內，全隊尚可加排 {tot_add} 診（剩餘 {tot_rem_h:.1f}h）"
            f"應付臨時加班；依尖峰同時開診 ({peak_concurrent} 人) 與週上限估算，基本需求約 {rec_min} 位，"
            f"目前有 {surplus_n} 位餘裕人力（可預留機動植牙支援或評估精簡）。"
        )
    else:
        surplus_txt = (
            f"在每週 12 診／40h 上限內，全隊尚可加排 {tot_add} 診（剩餘 {tot_rem_h:.1f}h）；"
            f"尖峰／工時評估最低需 {rec_min} 位，目前人力配置緊湊，建議保留現有 {n_active} 位。"
        )

    return {
        "avg_clinics_per_assistant": avg_c,
        "avg_hours_per_assistant": avg_h,
        "avg_weekly_clinics": avg_wc,
        "avg_weekly_hours": avg_wh,
        "total_addable_clinics": tot_add,
        "total_remaining_hours": tot_rem_h,
        "recommended_min_assistants": rec_min,
        "surplus_assessment": surplus_txt,
    }


def find_overtime_standby_candidates(
    state: AppState,
    result: Optional[ScheduleResult],
    date_str: str,
    period: str = "AM",
    doctor_code: str = "C",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> list[dict[str, Any]]:
    """Evaluate every active assistant for taking an extra/overtime clinic using unified feasibility rules."""
    norm_doc = normalize_doctor_code(doctor_code)
    rule = state.doctor_rules.get(norm_doc)
    def_s, def_e = rule.get_period_times(date_str, period) if rule else ("09:00", "12:00")
    s_t = start_time or def_s
    e_t = end_time or def_e
    s_min = hhmm_to_min(s_t)
    e_min = hhmm_to_min(e_t)
    w_num = week_index_for_date(date_str)

    tasks = _build_tasks(state)
    task_map = {t.task_id: t for t in tasks}
    assigned_by_asst: dict[str, list[_Task]] = {a.name: [] for a in state.active_assistants()}
    seen_ids_by_asst: dict[str, set[str]] = {a.name: set() for a in state.active_assistants()}

    if result is not None:
        for tid, names in list(result.clinic_assignments.items()) + list(result.role_assignments.items()):
            t_obj = task_map.get(tid)
            if t_obj is None:
                continue
            for n in names:
                if n in assigned_by_asst and tid not in seen_ids_by_asst[n]:
                    assigned_by_asst[n].append(t_obj)
                    seen_ids_by_asst[n].add(tid)

    # Always merge manual locks (crucial when result is None or has un-solved locks)
    for t_obj in tasks:
        for n in t_obj.locked_assistants:
            if n in assigned_by_asst and t_obj.task_id not in seen_ids_by_asst[n]:
                assigned_by_asst[n].append(t_obj)
                seen_ids_by_asst[n].add(t_obj.task_id)

    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)
    dummy_t = _Task(
        task_id=f"{date_str}_{period}_OT",
        task_type="clinic",
        date=date_str,
        period=period,
        week=w_num,
        start_time=s_t,
        end_time=e_t,
        start_min=s_min,
        end_min=e_min,
        duration_min=max(0, e_min - s_min),
        target_label=f"{format_doctor_display(norm_doc)} 加班",
        doctor_code=norm_doc,
    )

    rows: list[dict[str, Any]] = []
    for a in state.active_assistants():
        a_tasks = assigned_by_asst.get(a.name, [])
        ev = _evaluate_task_for_assistant(
            state,
            dummy_t,
            a,
            a_tasks,
            ext_loads=ext_loads,
            adjacent_states=adjacent_states,
            check_day_pattern=True,
        )

        reasons = list(ev["pattern_reasons"])
        if not ev["slot_allowed"]:
            reasons.append(ev["slot_reason"])
        if not ev["qualified"]:
            if not a.can_work_period(period):
                p_zh = PERIOD_LABELS.get(period, period)
                reasons.append(f"已設定不上{p_zh}（{period}）")
            else:
                reasons.append(f"未勾選 {format_doctor_display(norm_doc)} 跟診資格")
        if ev["whole_day_leave"] is not None:
            reasons.append(f"當日{ev['whole_day_leave']}（全天禁止指派）")
        if ev["leaves"]:
            reasons.append("當日此時段請假")
        if ev["overlapping"]:
            reasons.append("同時段已有：" + "、".join(ot.target_label for ot in ev["overlapping"]))
        if ev["over_week_clinics"] > 0:
            hol_tag = "（國定假日週）" if ev["is_holiday_week"] else ""
            reasons.append(f"達本週 {ev['week_clinic_cap']} 診上限{hol_tag}")
        if ev["over_week_min"] > 0:
            reasons.append(f"加排將超過週工時上限 {ev['eff_weekly_max_hours']:.0f}h")
        if ev["over_day_clinics"] > 0:
            reasons.append(f"達當日 {ev['daily_clinic_cap']} 診上限")
        if ev["over_day_min"] > 0:
            reasons.append(f"加排將超過當日 {ev['eff_daily_max_hours']:.0f}h")

        can_take = (not a.is_trainee) and ev["is_feasible"] and len(reasons) == 0
        rem_c = 0 if a.is_trainee else max(0, ev["week_clinic_cap"] - ev["week_clinics"])
        rem_h = round(max(0.0, ev["eff_weekly_max_hours"] - (ev["total_week_min"] / 60.0)), 1)
        st_obj = result.assistant_stats.get(a.name) if result else None
        month_addable = 0 if a.is_trainee else (st_obj.total_addable_clinics if st_obj else 0)

        rows.append(
            {
                "name": a.name,
                "is_independent": a.is_independent,
                "is_trainee": bool(a.is_trainee),
                "qualified": ev["qualified"],
                "can_take_now": can_take,
                "week_clinics": ev["week_clinics"],
                "week_clinics_limit": ev["week_clinic_cap"],
                "week_rem_clinics": rem_c,
                "week_hours": round(ev["total_week_min"] / 60.0, 1),
                "week_hours_limit": ev["eff_weekly_max_hours"],
                "week_rem_hours": rem_h,
                "month_addable_clinics": month_addable,
                "status_reason": (
                    "見習助理（不計入正式跟診人力，無法填補正式缺口）"
                    if a.is_trainee
                    else (
                        f"✅ 可直接機動支援（本週尚餘 {rem_c} 診／{rem_h:.1f}h，本週期可再加 {month_addable} 診）"
                        if can_take
                        else "；".join(reasons)
                    )
                ),
            }
        )

    rows.sort(
        key=lambda r: (
            0 if r["can_take_now"] else 1,
            0 if r["is_independent"] else 1,
            -r["week_rem_clinics"],
            -r["week_rem_hours"],
            r["name"],
        )
    )
    return rows


def _format_day_off_info(state: AppState, date_str: str) -> str:
    """Format assistants on 排休/特休/全天假 on `date_str` for leader verification."""
    items: list[str] = []
    unavail_all_day = {
        u.assistant_name
        for u in state.unavailabilities
        if u.date == date_str and u.scope == "ALL_DAY"
    }
    for a in state.active_assistants():
        has_s = date_str in a.scheduled_off_dates
        has_a = date_str in a.annual_leave_dates
        if has_s and has_a:
            items.append(f"{a.name}(排休+特休)")
        elif has_a:
            items.append(f"{a.name}(特休)")
        elif has_s:
            items.append(f"{a.name}(排休)")
        elif a.name in unavail_all_day:
            items.append(f"{a.name}(全天請假)")
    if not items:
        return ""
    if len(items) >= 2:
        return f"當日多人休假（{len(items)}人）：{'、'.join(items)}"
    return f"當日休假：{items[0]}"


def _analyze_gaps_and_backups(
    state: AppState,
    tasks: list[_Task],
    clinic_assignments: dict[str, list[str]],
    role_assignments: dict[str, list[str]],
    assistant_stats: dict[str, AssistantStats],
    adjacent_states: Optional[list[AppState]] = None,
) -> tuple[list[GapRecord], int, int]:
    gaps: list[GapRecord] = []
    total_clinics = 0
    complete_clinics = 0
    ext_tasks_by_asst_date = _collect_external_tasks_by_asst_date(state, adjacent_states)
    ext_loads = _compute_sun_sat_external_loads(state, adjacent_states)

    # Index each assistant's full assigned task list so shared evaluator checks exact Sun-Sat limits
    asst_tasks_all: dict[str, list[_Task]] = {}
    for t in tasks:
        assigned = (
            clinic_assignments.get(t.task_id, [])
            if t.task_type == "clinic"
            else role_assignments.get(t.task_id, [])
        )
        for name in assigned:
            asst_tasks_all.setdefault(name, []).append(t)

    active_assts = state.active_assistants()
    asst_map = {a.name: a for a in active_assts}
    day_off_cache: dict[str, str] = {}

    for t in tasks:
        if t.date not in day_off_cache:
            day_off_cache[t.date] = _format_day_off_info(state, t.date)
        day_off_info = day_off_cache[t.date]

        if t.task_type == "clinic":
            slot_ok, slot_reason = is_clinic_slot_allowed(t.date, t.period)
            total_clinics += 1
            assigned = clinic_assignments.get(t.task_id, [])
            counted_assigned = [n for n in assigned if n in asst_map and not asst_map[n].is_trainee]
            indep_cnt = sum(1 for n in counted_assigned if asst_map[n].is_independent)
            desig_set = set(t.designated_candidates)
            desig_cnt = sum(1 for n in counted_assigned if n in desig_set)

            s_min = max(0, t.min_staff - len(counted_assigned))
            s_indep = max(0, t.min_independent - indep_cnt)
            s_desig = max(0, t.designated_min_count - desig_cnt)
            s_role = 0

            if slot_ok and s_min == 0 and s_indep == 0 and s_desig == 0:
                complete_clinics += 1
                continue

            if not slot_ok:
                summary = "依診所規範不開放排班"
                reason = slot_reason
                gaps.append(
                    GapRecord(
                        task_id=t.task_id,
                        task_type=t.task_type,
                        date=t.date,
                        period=t.period,
                        target_label=t.target_label,
                        time_range=f"{t.start_time}-{t.end_time}",
                        assigned=list(assigned),
                        short_min=s_min,
                        short_indep=s_indep,
                        short_desig=s_desig,
                        short_role=0,
                        summary=summary,
                        reason=reason,
                        candidates=[],
                        day_off_info=day_off_info,
                        is_tentative_gap=False,
                    )
                )
                continue

            parts = []
            if s_min > 0:
                parts.append(f"缺 {s_min} 位助理")
            if s_indep > 0:
                parts.append(f"缺 {s_indep} 位可獨立跟診助理")
            if s_desig > 0:
                parts.append(f"缺 {s_desig} 位指定名單助理")
            summary = "；".join(parts)

            avail_qualified = [
                a
                for a in active_assts
                if not a.is_trainee
                and _is_qualified(a, t)
                and not is_assistant_off_on_date(state, a.name, t.date)
                and not _blocking_unavailabilities(state, a.name, t)
            ]
            certain_reasons: list[str] = []
            if s_min > 0 and len(avail_qualified) < t.min_staff:
                certain_reasons.append(
                    f"該時段具資格且未休假之可用助理僅 {len(avail_qualified)} 人，低於最低需求 {t.min_staff} 人"
                )
            if s_indep > 0:
                indep_avail = sum(1 for a in avail_qualified if a.is_independent)
                if indep_avail < t.min_independent:
                    certain_reasons.append(
                        f"該時段具獨立跟診資格且未休假之可用助理僅 {indep_avail} 人，低於需求 {t.min_independent} 人"
                    )
            if s_desig > 0:
                desig_avail = sum(1 for a in avail_qualified if a.name in desig_set)
                if desig_avail < t.designated_min_count:
                    certain_reasons.append(
                        f"指定名單（{', '.join(t.designated_candidates)}）於該時段未休假可用人數僅 {desig_avail} 人，低於需求 {t.designated_min_count} 人"
                    )

            if certain_reasons:
                is_tentative = False
                reason = "；".join(certain_reasons)
            else:
                is_tentative = True
                reason_bits = []
                if s_indep > 0:
                    reason_bits.append("該時段可用且具獨立跟診資格之助理不足（休假、同段已排滿或達工時/診數上限）")
                if s_desig > 0:
                    reason_bits.append(f"指定名單（{', '.join(t.designated_candidates)}）於該時段皆不可用或達工時/診數上限")
                if s_min > 0 and not reason_bits:
                    reason_bits.append("同時段可出勤且符合資格與工時/診數上限之助理人數不足")
                reason = "試算缺口：" + "；".join(reason_bits)
        else:
            assigned = role_assignments.get(t.task_id, [])
            ext_assigned = {
                name
                for (name, d_s), et_list in ext_tasks_by_asst_date.items()
                if d_s == t.date
                for et in et_list
                if et.task_id == t.task_id
            }
            effective_assigned = set(assigned) | ext_assigned
            s_min = 0
            s_indep = 0
            s_desig = 0
            s_role = max(0, t.min_staff - len(effective_assigned))
            if s_role == 0:
                continue
            role_zh = ROLE_TYPE_LABELS.get(t.role_type or "", "職務")
            summary = f"缺 {s_role} 位{role_zh}"
            avail_qualified = [
                a
                for a in active_assts
                if _is_qualified(a, t)
                and not is_assistant_off_on_date(state, a.name, t.date)
                and not _blocking_unavailabilities(state, a.name, t)
            ]
            if len(avail_qualified) < t.min_staff:
                is_tentative = False
                reason = f"該時段具{role_zh}資格且未休假之可用助理僅 {len(avail_qualified)} 人，低於需求 {t.min_staff} 人"
            else:
                is_tentative = True
                reason = f"試算缺口：該時段可擔任{role_zh}且無衝突／未達工時上限之助理不足"

        candidates = _rank_backup_candidates(
            state=state,
            task=t,
            assigned=(effective_assigned if t.task_type != "clinic" else set(assigned)),
            need_indep=(s_indep > 0),
            need_desig=(s_desig > 0),
            active_assts=active_assts,
            asst_tasks_all=asst_tasks_all,
            ext_loads=ext_loads,
            adjacent_states=adjacent_states,
        )

        gaps.append(
            GapRecord(
                task_id=t.task_id,
                task_type=t.task_type,
                date=t.date,
                period=t.period,
                target_label=t.target_label,
                time_range=f"{t.start_time}-{t.end_time}",
                assigned=list(assigned),
                short_min=s_min,
                short_indep=s_indep,
                short_desig=s_desig,
                short_role=s_role,
                summary=summary,
                reason=reason,
                candidates=candidates,
                day_off_info=day_off_info,
                is_tentative_gap=is_tentative,
            )
        )

    _ = assistant_stats
    return gaps, complete_clinics, total_clinics


def _rank_backup_candidates(
    state: AppState,
    task: _Task,
    assigned: set[str],
    need_indep: bool,
    need_desig: bool,
    active_assts: list[Assistant],
    asst_tasks_all: dict[str, list[_Task]],
    ext_loads: Optional[dict[tuple[str, str], tuple[int, int]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> list[BackupCandidate]:
    desig_set = set(task.designated_candidates)
    candidates: list[BackupCandidate] = []

    for a in active_assts:
        if a.name in assigned:
            continue
        if task.task_type == "clinic" and a.is_trainee:
            candidates.append(
                BackupCandidate(
                    assistant_name=a.name,
                    tier=4,
                    tier_label=TIER_LABELS[4],
                    is_independent=a.is_independent,
                    is_designated=(a.name in desig_set),
                    reason="見習助理（不計入正式跟診人力，無法填補人力缺口）",
                    extra_hours_needed=0.0,
                    action_type="info",
                    action_payload={"assistant_name": a.name},
                )
            )
            continue

        # If ONLY independent or designated is missing, skip candidates who cannot help that gap
        is_indep = a.is_independent
        is_desig = a.name in desig_set
        if need_indep and not is_indep and not (task.min_staff - len(assigned) > 0):
            continue
        if need_desig and not is_desig and not (task.min_staff - len(assigned) > 0) and not need_indep:
            continue

        held = asst_tasks_all.get(a.name, [])
        ev = _evaluate_task_for_assistant(
            state,
            task,
            a,
            held,
            ext_loads=ext_loads,
            adjacent_states=adjacent_states,
            check_day_pattern=True,
        )

        qualified = ev["qualified"]
        whole_day_leave = ev["whole_day_leave"]
        leaves = ev["leaves"]
        overlapping = ev["overlapping"]
        over_day_min = ev["over_day_min"]
        over_week_min = ev["over_week_min"]
        over_week_clinics = ev["over_week_clinics"]
        has_any_leave = (whole_day_leave is not None) or bool(leaves)

        if qualified and not has_any_leave and not overlapping:
            if over_week_clinics > 0:
                hol_tag = "（國定假日週）" if ev["is_holiday_week"] else ""
                candidates.append(
                    BackupCandidate(
                        assistant_name=a.name,
                        tier=1,
                        tier_label=TIER_LABELS[1],
                        is_independent=is_indep,
                        is_designated=is_desig,
                        reason=f"本週已排 {ev['week_clinics']} 診／上限 {ev['week_clinic_cap']} 診{hol_tag}（受每週診數上限限制）",
                        extra_hours_needed=round(max(over_week_min, over_day_min) / 60.0, 2),
                        action_type="info",
                        action_payload={"assistant_name": a.name},
                    )
                )
            elif over_week_min > 0 or over_day_min > 0:
                def _ceil_tenths_hour(minutes: int) -> float:
                    return ((max(0, int(minutes)) + 5) // 6) / 10.0

                pat_suffix = (
                    f"；但{'；'.join(ev['pattern_reasons'])}，單純放寬工時仍無法補位"
                    if ev["pattern_reasons"]
                    else ""
                )
                if over_week_min >= over_day_min and over_week_min > 0:
                    extra_h = round(over_week_min / 60.0, 2)
                    new_w = _ceil_tenths_hour(ev["new_week_min"])
                    if ev["can_relax_week"] and over_day_min == 0 and not ev["pattern_reasons"]:
                        reason_txt = f"當週已排 {ev['total_week_min']/60:.1f}h／上限 {ev['eff_weekly_max_hours']:.1f}h，放寬至 {new_w:.1f}h（加班 {extra_h:.1f}h）即可補位"
                        act_type = "relax_weekly_hours"
                        act_payload: dict[str, Any] = {
                            "assistant_name": a.name,
                            "new_weekly_max_hours": min(HARD_WEEKLY_MAX_HOURS, new_w),
                        }
                    elif not ev["can_relax_week"]:
                        reason_txt = f"當週已排 {ev['total_week_min']/60:.1f}h，加排後 {new_w:.1f}h 超過全域週工時上限 {HARD_WEEKLY_MAX_HOURS:.0f}h{pat_suffix}"
                        act_type = "info"
                        act_payload = {"assistant_name": a.name}
                    else:
                        extra_issues: list[str] = []
                        if over_day_min > 0:
                            extra_issues.append(f"且當日工時將達 {_ceil_tenths_hour(ev['new_day_min']):.1f}h／上限 {ev['eff_daily_max_hours']:.1f}h")
                        if ev["pattern_reasons"]:
                            extra_issues.extend(ev["pattern_reasons"])
                        reason_txt = (
                            f"當週已排 {ev['total_week_min']/60:.1f}h／上限 {ev['eff_weekly_max_hours']:.1f}h（加排後 {new_w:.1f}h）；"
                            f"{'；'.join(extra_issues)}，單純放寬週工時仍無法補位"
                        )
                        act_type = "info"
                        act_payload = {"assistant_name": a.name}
                    candidates.append(
                        BackupCandidate(
                            assistant_name=a.name,
                            tier=1,
                            tier_label=TIER_LABELS[1],
                            is_independent=is_indep,
                            is_designated=is_desig,
                            reason=reason_txt,
                            extra_hours_needed=extra_h,
                            action_type=act_type,
                            action_payload=act_payload,
                        )
                    )
                else:
                    extra_h = round(over_day_min / 60.0, 2)
                    new_d = _ceil_tenths_hour(ev["new_day_min"])
                    if ev["can_relax_day"] and over_week_min == 0 and not ev["pattern_reasons"]:
                        reason_txt = f"當日已排 {ev['day_min']/60:.1f}h／上限 {ev['eff_daily_max_hours']:.1f}h，放寬至 {new_d:.1f}h 即可補位"
                        act_type = "relax_daily_hours"
                        act_payload = {
                            "assistant_name": a.name,
                            "new_daily_max_hours": min(HARD_DAILY_MAX_HOURS, new_d),
                        }
                    elif not ev["can_relax_day"]:
                        reason_txt = f"當日已排 {ev['day_min']/60:.1f}h，加排後 {new_d:.1f}h 超過全域日工時上限 {HARD_DAILY_MAX_HOURS:.0f}h{pat_suffix}"
                        act_type = "info"
                        act_payload = {"assistant_name": a.name}
                    else:
                        extra_issues = []
                        if over_week_min > 0:
                            extra_issues.append(f"且當週工時將達 {_ceil_tenths_hour(ev['new_week_min']):.1f}h／上限 {ev['eff_weekly_max_hours']:.1f}h")
                        if ev["pattern_reasons"]:
                            extra_issues.extend(ev["pattern_reasons"])
                        reason_txt = (
                            f"當日已排 {ev['day_min']/60:.1f}h／上限 {ev['eff_daily_max_hours']:.1f}h（加排後 {new_d:.1f}h）；"
                            f"{'；'.join(extra_issues)}，單純放寬日工時仍無法補位"
                        )
                        act_type = "info"
                        act_payload = {"assistant_name": a.name}
                    candidates.append(
                        BackupCandidate(
                            assistant_name=a.name,
                            tier=1,
                            tier_label=TIER_LABELS[1],
                            is_independent=is_indep,
                            is_designated=is_desig,
                            reason=reason_txt,
                            extra_hours_needed=extra_h,
                            action_type=act_type,
                            action_payload=act_payload,
                        )
                    )
            elif ev["pattern_reasons"]:
                candidates.append(
                    BackupCandidate(
                        assistant_name=a.name,
                        tier=1,
                        tier_label=TIER_LABELS[1],
                        is_independent=is_indep,
                        is_designated=is_desig,
                        reason="；".join(ev["pattern_reasons"]),
                        extra_hours_needed=0.0,
                        action_type="info",
                        action_payload={"assistant_name": a.name},
                    )
                )
            else:
                candidates.append(
                    BackupCandidate(
                        assistant_name=a.name,
                        tier=1,
                        tier_label=TIER_LABELS[1],
                        is_independent=is_indep,
                        is_designated=is_desig,
                        reason="該時段有空檔且未達工時與診數上限，可直接補位",
                        extra_hours_needed=0.0,
                        action_type="info",
                        action_payload={"assistant_name": a.name},
                    )
                )
        elif qualified and has_any_leave and not overlapping:
            extra_h = round(max(over_week_min, over_day_min) / 60.0, 2)
            extra_note = f"（另需加班 {extra_h:.1f}h）" if extra_h > 0 else ""
            if over_week_clinics > 0:
                extra_note += f"（另已達本週 {ev['week_clinic_cap']} 診上限）"
            if leaves:
                u = leaves[0]
                scope_zh = "全天" if u.scope == "ALL_DAY" else f"{PERIOD_LABELS.get(u.scope, u.scope)} {u.start_time}-{u.end_time}"
                candidates.append(
                    BackupCandidate(
                        assistant_name=a.name,
                        tier=2,
                        tier_label=TIER_LABELS[2],
                        is_independent=is_indep,
                        is_designated=is_desig,
                        reason=f"當日請假（{scope_zh}），可協調銷假支援{extra_note}",
                        extra_hours_needed=extra_h,
                        action_type="cancel_leave",
                        action_payload={
                            "assistant_name": a.name,
                            "unavailability_id": u.id,
                            "date": task.date,
                        },
                    )
                )
            else:
                candidates.append(
                    BackupCandidate(
                        assistant_name=a.name,
                        tier=2,
                        tier_label=TIER_LABELS[2],
                        is_independent=is_indep,
                        is_designated=is_desig,
                        reason=f"當日{whole_day_leave}（全天），可協調調整假別{extra_note}",
                        extra_hours_needed=extra_h,
                        action_type="info",
                        action_payload={
                            "assistant_name": a.name,
                            "leave_type": whole_day_leave,
                            "date": task.date,
                        },
                    )
                )
        elif qualified and not has_any_leave and overlapping:
            other_labels = "、".join(ot.target_label for ot in overlapping)
            candidates.append(
                BackupCandidate(
                    assistant_name=a.name,
                    tier=3,
                    tier_label=TIER_LABELS[3],
                    is_independent=is_indep,
                    is_designated=is_desig,
                    reason=f"同時段已排在 {other_labels}，可評估同段調度支援",
                    extra_hours_needed=0.0,
                    action_type="info",
                    action_payload={
                        "assistant_name": a.name,
                        "overlapping_tasks": [ot.task_id for ot in overlapping],
                    },
                )
            )
        elif (not qualified) and (not has_any_leave) and (not overlapping):
            if not a.can_work_period(task.period):
                p_zh = PERIOD_LABELS.get(task.period, task.period)
                reason_txt = f"已設定不上{p_zh}，但該時段有空檔，僅能特例協調支援"
            else:
                target_desc = f"{format_doctor_display(task.doctor_code or '')}" if task.task_type == "clinic" else ROLE_TYPE_LABELS.get(task.role_type or "", "該職務")
                reason_txt = f"未勾選{target_desc}資格，但該時段有空檔，可評估跨醫師支援"
            candidates.append(
                BackupCandidate(
                    assistant_name=a.name,
                    tier=4,
                    tier_label=TIER_LABELS[4],
                    is_independent=is_indep,
                    is_designated=is_desig,
                    reason=reason_txt,
                    extra_hours_needed=round(max(over_week_min, over_day_min) / 60.0, 2),
                    action_type="info",
                    action_payload={"assistant_name": a.name},
                )
            )

    def _sort_key(c: BackupCandidate):
        asst_obj = state.assistants.get(c.assistant_name)
        is_tr = 1 if (asst_obj and asst_obj.is_trainee) else 0
        helps_indep = 0 if (not need_indep or c.is_independent) else 1
        helps_desig = 0 if (not need_desig or c.is_designated) else 1
        # Rank actionable / unconstrained candidates before info-only hard-cap notes inside Tier 1
        cap_blocked = 1 if (c.tier == 1 and c.action_type == "info" and "上限" in c.reason) else 0
        return (is_tr, helps_indep, helps_desig, c.tier, cap_blocked, c.extra_hours_needed, c.assistant_name)

    candidates.sort(key=_sort_key)
    return candidates[:8]


def _compute_diff(
    tasks: list[_Task],
    clinic_assignments: dict[str, list[str]],
    role_assignments: dict[str, list[str]],
    gaps: list[GapRecord],
    prev_res: Optional[ScheduleResult],
) -> Optional[ScheduleDiff]:
    if prev_res is None:
        return None

    prev_gaps_by_id = {g.task_id: g.summary for g in prev_res.gaps}
    curr_gaps_by_id = {g.task_id: g.summary for g in gaps}

    affected: list[DiffEntry] = []
    new_gaps: list[str] = []
    resolved_gaps: list[str] = []

    task_map = {t.task_id: t for t in tasks}
    all_ids = list(dict.fromkeys([t.task_id for t in tasks] + list(prev_res.clinic_assignments.keys()) + list(prev_res.role_assignments.keys())))

    for tid in all_ids:
        t = task_map.get(tid)
        if t is not None:
            new_set = set(
                clinic_assignments.get(tid, [])
                if t.task_type == "clinic"
                else role_assignments.get(tid, [])
            )
            old_set = set(
                prev_res.clinic_assignments.get(tid, [])
                if t.task_type == "clinic"
                else prev_res.role_assignments.get(tid, [])
            )
            date_str = t.date
            period = t.period
            label = t.target_label
        else:
            new_set = set()
            old_set = set(prev_res.clinic_assignments.get(tid, prev_res.role_assignments.get(tid, [])))
            parts = tid.split("_")
            date_str = parts[0] if len(parts) >= 1 else ""
            period = parts[1] if len(parts) >= 2 else ""
            label = tid

        removed = sorted(old_set - new_set)
        added = sorted(new_set - old_set)
        old_gap = prev_gaps_by_id.get(tid, "")
        new_gap = curr_gaps_by_id.get(tid, "")

        if not old_gap and new_gap:
            new_gaps.append(f"{date_str} {label}：{new_gap}")
            change_type = "new_gap"
        elif old_gap and not new_gap:
            resolved_gaps.append(f"{date_str} {label}（原：{old_gap}）")
            change_type = "resolved_gap"
        elif old_gap != new_gap:
            change_type = "gap_changed"
        elif removed or added:
            change_type = "reassigned"
        else:
            continue

        affected.append(
            DiffEntry(
                task_id=tid,
                date=date_str,
                period=period,
                target_label=label,
                removed=removed,
                added=added,
                old_gap=old_gap,
                new_gap=new_gap,
                change_type=change_type,
            )
        )

    affected.sort(key=lambda e: (e.date, PERIODS.index(e.period) if e.period in PERIODS else 9, e.task_id))
    summary_text = (
        f"共影響 {len(affected)} 診／時段"
        f"（新增缺口 {len(new_gaps)}、解除缺口 {len(resolved_gaps)}）"
        if affected
        else "與上次排班結果完全相同，無異動"
    )
    return ScheduleDiff(
        affected_clinics=affected,
        new_gaps=new_gaps,
        resolved_gaps=resolved_gaps,
        summary_text=summary_text,
    )
