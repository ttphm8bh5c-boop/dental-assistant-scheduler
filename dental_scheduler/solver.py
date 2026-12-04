from __future__ import annotations

import datetime as dt
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ortools.sat.python import cp_model

from dental_scheduler.models import (
    ACTIVE_ROLE_TYPES,
    AppState,
    Assistant,
    ClinicSession,
    DOCTOR_ORDER,
    HARD_DAILY_MAX_HOURS,
    HARD_HOLIDAY_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_CLINIC_CAP,
    HARD_WEEKLY_MAX_HOURS,
    PERIODS,
    PERIOD_LABELS,
    ROLE_TYPE_LABELS,
    RoleRule,
    compute_external_fingerprint,
    compute_external_week_loads,
    compute_state_fingerprint,
    duration_minutes,
    hhmm_to_min,
    intervals_overlap,
    is_clinic_slot_allowed,
    load_state,
    month_days,
    month_real_weeks,
    month_week_indices,
    month_week_workday_counts,
    real_week_start,
    real_week_start_for_month_week,
    state_path_for_month,
    union_duration_minutes,
    week_index_for_date,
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
    doc_rule = state.doctor_rules.get(clinic.doctor_code)
    doc_name = doc_rule.name if doc_rule else clinic.doctor_code
    p_label = PERIOD_LABELS.get(clinic.period, clinic.period)
    return f"{clinic.doctor_code} {doc_name} {p_label}"


def _role_label(rule: RoleRule) -> str:
    p_label = PERIOD_LABELS.get(rule.period, rule.period)
    return f"{rule.label} {p_label}"


def _build_tasks(state: AppState) -> list[_Task]:
    tasks: list[_Task] = []
    active_date_periods: set[tuple[str, str]] = set()

    for c in state.active_clinics():
        active_date_periods.add((c.date, c.period))
        s_min = hhmm_to_min(c.start_time)
        e_min = hhmm_to_min(c.end_time)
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
                doctor_code=c.doctor_code,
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

    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    for date_str, period in sorted(active_date_periods, key=lambda x: (x[0], period_rank.get(x[1], 9))):
        for role_type in ACTIVE_ROLE_TYPES:
            rule = state.role_rules.get(f"{period}_{role_type}")
            if not rule or rule.status != "enabled":
                continue
            slot_id = f"{date_str}_{period}_{role_type}"
            override = state.role_overrides.get(slot_id)
            req = (
                override.required_count
                if (override and override.required_count is not None)
                else rule.required_count
            )
            if req <= 0:
                continue
            s_min = hhmm_to_min(rule.start_time)
            e_min = hhmm_to_min(rule.end_time)
            tasks.append(
                _Task(
                    task_id=slot_id,
                    task_type="role",
                    date=date_str,
                    period=period,
                    week=week_index_for_date(date_str),
                    start_time=rule.start_time,
                    end_time=rule.end_time,
                    start_min=s_min,
                    end_min=e_min,
                    duration_min=max(0, e_min - s_min),
                    target_label=_role_label(rule),
                    doctor_code=None,
                    role_type=role_type,
                    allow_concurrent_chairside=rule.allow_concurrent_chairside,
                    min_staff=req,
                    desired_staff=req,
                    min_independent=0,
                    designated_candidates=[],
                    designated_min_count=0,
                    preferred_assistants=[],
                    extra_support=0,
                    is_high_load=False,
                    locked_assistants=state.get_role_locks(slot_id),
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
        return task.doctor_code in asst.qualified_doctors
    if task.role_type == "counter":
        return asst.can_counter
    if task.role_type == "duty":
        return asst.can_duty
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
) -> dict[str, Any]:
    """Shared hard/soft feasibility evaluation across manual check, standby, and gap backup ranking."""
    slot_allowed, slot_reason = (
        is_clinic_slot_allowed(task.date, task.period)
        if task.task_type == "clinic"
        else (True, "")
    )
    qualified = _is_qualified(asst, task)
    leaves = _blocking_unavailabilities(state, asst.name, task)

    same_day = [ot for ot in held_tasks if ot.task_id != task.task_id and ot.date == task.date]
    overlapping = [ot for ot in same_day if _tasks_conflict(task, ot)]

    ws = real_week_start(task.date)
    same_rw_dates: dict[str, list[_Task]] = {}
    in_rw_clinics = 0
    for ot in held_tasks:
        if ot.task_id == task.task_id:
            continue
        if real_week_start(ot.date) == ws:
            same_rw_dates.setdefault(ot.date, []).append(ot)
            if ot.task_type == "clinic":
                in_rw_clinics += 1

    ext_c, ext_min = (ext_loads or {}).get((asst.name, ws), (0, 0))
    day_min = _task_union_minutes(same_day)
    new_day_min = _task_union_minutes(same_day + [task])
    added_min = max(0, new_day_min - day_min)

    in_rw_min = sum(_task_union_minutes(dl) for dl in same_rw_dates.values())
    total_rw_min = ext_min + in_rw_min
    new_rw_min = total_rw_min + added_min

    eff_d_max_h = state.effective_daily_max_hours(asst)
    eff_w_max_h = state.effective_weekly_max_hours(asst)
    max_day_min = int(round(eff_d_max_h * 60))
    max_week_min = int(round(eff_w_max_h * 60))

    w_clinics = in_rw_clinics + ext_c
    w_cap = state.real_week_clinic_cap(asst, ws, adjacent_states=adjacent_states)
    hol_rw = state.holiday_real_weeks(adjacent_states=adjacent_states)
    is_hol_week = ws in hol_rw
    ceiling_w_cap = (
        HARD_HOLIDAY_WEEKLY_CLINIC_CAP if is_hol_week else HARD_WEEKLY_CLINIC_CAP
    )

    new_w_clinics = w_clinics + (1 if task.task_type == "clinic" else 0)
    over_day_min = max(0, new_day_min - max_day_min)
    over_week_min = max(0, new_rw_min - max_week_min)
    over_week_clinics = max(0, new_w_clinics - w_cap) if task.task_type == "clinic" else 0

    return {
        "qualified": qualified,
        "leaves": leaves,
        "overlapping": overlapping,
        "real_week_start": ws,
        "is_holiday_week": is_hol_week,
        "day_min": day_min,
        "new_day_min": new_day_min,
        "added_min": added_min,
        "total_week_min": total_rw_min,
        "new_week_min": new_rw_min,
        "eff_daily_max_hours": eff_d_max_h,
        "eff_weekly_max_hours": eff_w_max_h,
        "over_day_min": over_day_min,
        "over_week_min": over_week_min,
        "week_clinics": w_clinics,
        "new_week_clinics": new_w_clinics,
        "week_clinic_cap": w_cap,
        "ceiling_week_clinic_cap": ceiling_w_cap,
        "over_week_clinics": over_week_clinics,
        "can_relax_day": (new_day_min <= int(round(HARD_DAILY_MAX_HOURS * 60))),
        "can_relax_week": (new_rw_min <= int(round(HARD_WEEKLY_MAX_HOURS * 60))),
        "slot_allowed": slot_allowed,
        "slot_reason": slot_reason,
        "is_feasible": (
            slot_allowed
            and asst.active
            and not asst.archived
            and qualified
            and not leaves
            and not overlapping
            and over_day_min == 0
            and over_week_min == 0
            and over_week_clinics == 0
        ),
    }


def _validate_locks_internal(
    state: AppState,
    tasks: list[_Task],
    adjacent_states: Optional[list[AppState]] = None,
) -> tuple[list[LockConflict], set[tuple[str, str]]]:
    """Validate all locks (including cross-month Mon-Sun real weeks & global hard ceilings)."""
    conflicts: list[LockConflict] = []
    candidate_locks_by_asst: dict[str, list[_Task]] = {}
    task_map = {t.task_id: t for t in tasks}
    ext_loads = compute_external_week_loads(state, adjacent_states)
    hol_rw = state.holiday_real_weeks(adjacent_states=adjacent_states)

    # Pass 1: Existence, active status, qualification, unavailability
    for task in tasks:
        seen_in_task: set[str] = set()
        for name in task.locked_assistants:
            if name in seen_in_task:
                continue
            seen_in_task.add(name)
            if task.task_type == "clinic":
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
            if not asst or not asst.active:
                conflicts.append(
                    LockConflict(
                        task_id=task.task_id,
                        date=task.date,
                        period=task.period,
                        target_label=task.target_label,
                        assistant_name=name,
                        reason="助理不存在或已停用",
                    )
                )
                continue

            if not _is_qualified(asst, task):
                if not asst.can_work_period(task.period):
                    p_zh = PERIOD_LABELS.get(task.period, task.period)
                    reason = f"已設定不上{p_zh}（{task.period}）"
                elif task.task_type == "clinic":
                    reason = f"未具備 {task.doctor_code} 醫師跟診資格"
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

            leaves = _blocking_unavailabilities(state, name, task)
            if leaves:
                u = leaves[0]
                scope_label = "全天" if u.scope == "ALL_DAY" else f"{PERIOD_LABELS.get(u.scope, u.scope)} ({u.start_time}-{u.end_time})"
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

            candidate_locks_by_asst.setdefault(name, []).append(task)

    # Pass 2: Same-day time overlap & daily/real-week hours & clinic caps across locks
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

        # Check daily and real-week hours/clinic caps on remaining locks using interval union
        day_tasks_used: dict[str, list[_Task]] = {}
        rw_tasks_used: dict[tuple[str, str], list[_Task]] = {}

        eff_d_max_h = state.effective_daily_max_hours(asst)
        eff_w_max_h = state.effective_weekly_max_hours(asst)
        max_day_min = int(round(eff_d_max_h * 60))
        max_week_min = int(round(eff_w_max_h * 60))

        for t in non_overlapping:
            cur_day_list = day_tasks_used.get(t.date, [])
            new_day_min = _task_union_minutes(cur_day_list + [t])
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

            ws = real_week_start(t.date)
            ext_c, ext_min = ext_loads.get((name, ws), (0, 0))
            cur_rw_total = ext_min + sum(
                _task_union_minutes(d_list)
                for (w_s, _d), d_list in rw_tasks_used.items()
                if w_s == ws
            )
            cur_day_min = _task_union_minutes(cur_day_list)
            new_rw_total = cur_rw_total - cur_day_min + new_day_min
            if new_rw_total > max_week_min:
                conflicts.append(
                    LockConflict(
                        task_id=t.task_id,
                        date=t.date,
                        period=t.period,
                        target_label=t.target_label,
                        assistant_name=name,
                        reason=f"鎖定總時數超過第 {t.week} 週（含跨月週）工時上限（{eff_w_max_h:.1f}h）",
                    )
                )
                continue

            day_tasks_used.setdefault(t.date, []).append(t)
            rw_tasks_used.setdefault((ws, t.date), []).append(t)
            if t.task_type == "clinic":
                w_clinic_cnt = ext_c + sum(
                    1
                    for (_ws, _d), d_list in rw_tasks_used.items()
                    if _ws == ws
                    for wt in d_list
                    if wt.task_type == "clinic"
                )
                w_cap = state.real_week_clinic_cap(asst, ws, adjacent_states=adjacent_states)
                if w_clinic_cnt > w_cap:
                    hol_note = "（國定假日週）" if ws in hol_rw else ""
                    conflicts.append(
                        LockConflict(
                            task_id=t.task_id,
                            date=t.date,
                            period=t.period,
                            target_label=t.target_label,
                            assistant_name=name,
                            reason=f"鎖定總診數超過第 {t.week} 週（含跨月週）上限{hol_note}（{w_cap} 診）",
                        )
                    )
                    day_tasks_used[t.date].pop()
                    rw_tasks_used[(ws, t.date)].pop()
                    continue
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
) -> list[LockConflict]:
    """Return all lock conflicts in the current AppState."""
    tasks = _build_tasks(state)
    conflicts, _ = _validate_locks_internal(state, tasks, adjacent_states=adjacent_states)
    return conflicts


def check_manual_assignment(
    state: AppState,
    task_id: str,
    assistant_name: str,
    current_assignments: Optional[dict[str, list[str]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> list[str]:
    """Real-time conflict check before manually assigning/locking an assistant to a task."""
    warnings: list[str] = []
    tasks = _build_tasks(state)
    task_map = {t.task_id: t for t in tasks}
    target = task_map.get(task_id)
    if target is None:
        return [f"找不到門診或職務項目：{task_id}"]

    asst = state.assistants.get(assistant_name)
    if not asst:
        return [f"找不到助理：{assistant_name}"]
    if not asst.active or asst.archived:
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
    ext_loads = compute_external_week_loads(state, adjacent_states)
    ev = _evaluate_task_for_assistant(
        state,
        target,
        asst,
        held_tasks,
        ext_loads=ext_loads,
        adjacent_states=adjacent_states,
    )

    if not ev["slot_allowed"]:
        warnings.append(ev["slot_reason"])

    if not ev["qualified"]:
        if not asst.can_work_period(target.period):
            p_zh = PERIOD_LABELS.get(target.period, target.period)
            warnings.append(f"{assistant_name} 已設定不上{p_zh}（{target.period}）")
        elif target.task_type == "clinic":
            warnings.append(f"{assistant_name} 未具備 {target.doctor_code} 醫師跟診資格")
        else:
            role_zh = ROLE_TYPE_LABELS.get(target.role_type or "", "該職務")
            warnings.append(f"{assistant_name} 未具備{role_zh}資格")

    for u in ev["leaves"]:
        scope_label = "全天" if u.scope == "ALL_DAY" else f"{u.scope} {u.start_time}-{u.end_time}"
        warnings.append(f"與請假衝突：{u.date} {scope_label}")

    for other in ev["overlapping"]:
        warnings.append(
            f"時段重疊：{other.target_label} ({other.start_time}-{other.end_time})"
        )

    if ev["over_day_min"] > 0:
        warnings.append(
            f"超過當日工時上限：合計 {ev['new_day_min'] / 60:.1f}h > {ev['eff_daily_max_hours']:.1f}h"
        )
    if ev["over_week_min"] > 0:
        warnings.append(
            f"超過第 {target.week} 週工時上限（含跨月週）：合計 {ev['new_week_min'] / 60:.1f}h > {ev['eff_weekly_max_hours']:.1f}h"
        )
    if ev["over_week_clinics"] > 0:
        hol_tag = "（國定假日週）" if ev["is_holiday_week"] else ""
        warnings.append(
            f"超過第 {target.week} 週診數上限{hol_tag}（含跨月週）：合計 {ev['new_week_clinics']} 診 > {ev['week_clinic_cap']} 診"
        )

    return warnings


# ---------------------------------------------------------------------------
# CP-SAT Model Builder & 2-Stage Solver
# ---------------------------------------------------------------------------

def _build_base_model(
    state: AppState,
    tasks: list[_Task],
    valid_locks: set[tuple[str, str]],
    adjacent_states: Optional[list[AppState]] = None,
):
    model = cp_model.CpModel()
    active_assts = state.active_assistants()
    asst_names = [a.name for a in active_assts]
    asst_map = {a.name: a for a in active_assts}
    ext_loads = compute_external_week_loads(state, adjacent_states)

    # x[(a_name, task_id)] = BoolVar
    x: dict[tuple[str, str], cp_model.IntVar] = {}
    eligible_assts_by_task: dict[str, list[str]] = {t.task_id: [] for t in tasks}
    eligible_tasks_by_asst: dict[str, list[_Task]] = {a.name: [] for a in active_assts}

    for t in tasks:
        if t.task_type == "clinic" and not is_clinic_slot_allowed(t.date, t.period)[0]:
            continue
        for a in active_assts:
            if not _is_qualified(a, t):
                continue
            if _blocking_unavailabilities(state, a.name, t):
                continue
            var = model.NewBoolVar(f"x_{a.name}_{t.task_id}")
            x[(a.name, t.task_id)] = var
            eligible_assts_by_task[t.task_id].append(a.name)
            eligible_tasks_by_asst[a.name].append(t)

    # Enforce conflict-free locks
    for a_name, tid in valid_locks:
        if (a_name, tid) in x:
            model.Add(x[(a_name, tid)] == 1)

    # Overlap constraints & exact interval-union billable duration per assistant (real Mon-Sun weeks)
    all_weeks = month_week_indices(state.year, state.month, {t.week for t in tasks})
    all_real_weeks = month_real_weeks(state.year, state.month)
    for t in tasks:
        ws = real_week_start(t.date)
        if ws not in all_real_weeks:
            all_real_weeks.append(ws)
    all_real_weeks.sort()

    billable_vars_by_asst_date: dict[tuple[str, str], list[tuple[int, cp_model.IntVar]]] = {}
    billable_vars_by_asst_week: dict[tuple[str, int], list[tuple[int, cp_model.IntVar]]] = {}
    billable_vars_by_asst_rw: dict[tuple[str, str], list[tuple[int, cp_model.IntVar]]] = {}
    clinic_vars_by_asst_week: dict[tuple[str, int], list[cp_model.IntVar]] = {}
    clinic_vars_by_asst_rw: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    clinic_vars_by_asst: dict[str, list[cp_model.IntVar]] = {n: [] for n in asst_names}
    eve_vars_by_asst: dict[str, list[cp_model.IntVar]] = {n: [] for n in asst_names}
    high_load_vars_by_asst: dict[str, list[cp_model.IntVar]] = {n: [] for n in asst_names}

    for a in active_assts:
        a_tasks = eligible_tasks_by_asst[a.name]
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

            date_rw = real_week_start(date_str)
            # Clinic stats counters
            for t in d_tasks:
                if t.task_type == "clinic":
                    var = x[(a.name, t.task_id)]
                    clinic_vars_by_asst[a.name].append(var)
                    clinic_vars_by_asst_week.setdefault((a.name, t.week), []).append(var)
                    clinic_vars_by_asst_rw.setdefault((a.name, date_rw), []).append(var)
                    if t.period == "EVE":
                        eve_vars_by_asst[a.name].append(var)
                    if t.is_high_load:
                        high_load_vars_by_asst[a.name].append(var)

            # Exact interval-union minutes via elementary segments
            date_week = d_tasks[0].week
            pts = sorted({t.start_min for t in d_tasks} | {t.end_min for t in d_tasks})
            for k in range(len(pts) - 1):
                seg_s, seg_e = pts[k], pts[k + 1]
                seg_dur = seg_e - seg_s
                if seg_dur <= 0:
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
                    billable_vars_by_asst_rw.setdefault((a.name, date_rw), []).append(
                        (seg_dur, sv)
                    )

        # Daily max hours constraint (enforcing global hard 9h ceiling)
        max_day_min = int(round(state.effective_daily_max_hours(a) * 60))
        for date_str in by_date:
            terms = billable_vars_by_asst_date.get((a.name, date_str), [])
            if terms:
                model.Add(sum(dur * v for dur, v in terms) <= max_day_min)

        # Real-week Mon-Sun hours & clinic cap constraints (enforcing global 40h/12/10 + cross-month external load)
        max_week_min = int(round(state.effective_weekly_max_hours(a) * 60))
        for ws in all_real_weeks:
            ext_c, ext_min = ext_loads.get((a.name, ws), (0, 0))
            terms = billable_vars_by_asst_rw.get((a.name, ws), [])
            if terms:
                avail_min = max(0, max_week_min - ext_min)
                model.Add(sum(dur * v for dur, v in terms) <= avail_min)

            w_clinics = clinic_vars_by_asst_rw.get((a.name, ws), [])
            w_cap = state.real_week_clinic_cap(a, ws, adjacent_states=adjacent_states)
            avail_clinics = max(0, w_cap - ext_c)
            if w_clinics:
                locked_w_cnt = sum(
                    1
                    for t in eligible_tasks_by_asst[a.name]
                    if t.task_type == "clinic"
                    and real_week_start(t.date) == ws
                    and (a.name, t.task_id) in valid_locks
                )
                model.Add(sum(w_clinics) <= max(avail_clinics, locked_w_cnt))

    # Task staffing, shortage, and completeness variables
    is_complete: dict[str, cp_model.IntVar] = {}
    short_min_vars: dict[str, cp_model.IntVar] = {}
    short_indep_vars: dict[str, cp_model.IntVar] = {}
    short_desig_vars: dict[str, cp_model.IntVar] = {}
    short_role_vars: dict[str, cp_model.IntVar] = {}
    short_desired_vars: dict[str, cp_model.IntVar] = {}

    for t in tasks:
        elig = eligible_assts_by_task[t.task_id]
        assigned_expr = sum(x[(n, t.task_id)] for n in elig) if elig else 0
        locked_valid_cnt = sum(1 for n in elig if (n, t.task_id) in valid_locks)
        cap = max(t.desired_staff, t.min_staff, locked_valid_cnt)
        if elig:
            model.Add(assigned_expr <= cap)

        comp = model.NewBoolVar(f"comp_{t.task_id}")
        is_complete[t.task_id] = comp

        if t.task_type == "clinic":
            s_min = model.NewIntVar(0, t.min_staff, f"smin_{t.task_id}")
            model.Add(assigned_expr + s_min >= t.min_staff)
            short_min_vars[t.task_id] = s_min

            indep_elig = [n for n in elig if asst_map[n].is_independent]
            indep_expr = sum(x[(n, t.task_id)] for n in indep_elig) if indep_elig else 0
            s_indep = model.NewIntVar(0, t.min_independent, f"sind_{t.task_id}")
            model.Add(indep_expr + s_indep >= t.min_independent)
            short_indep_vars[t.task_id] = s_indep

            desig_set = set(t.designated_candidates)
            desig_elig = [n for n in elig if n in desig_set]
            desig_expr = sum(x[(n, t.task_id)] for n in desig_elig) if desig_elig else 0
            s_desig = model.NewIntVar(0, t.designated_min_count, f"sdes_{t.task_id}")
            model.Add(desig_expr + s_desig >= t.designated_min_count)
            short_desig_vars[t.task_id] = s_desig

            # Completeness requires all 3 hard staffing thresholds met
            model.Add(assigned_expr >= t.min_staff).OnlyEnforceIf(comp)
            model.Add(indep_expr >= t.min_independent).OnlyEnforceIf(comp)
            model.Add(desig_expr >= t.designated_min_count).OnlyEnforceIf(comp)

            # Soft desired / extra support gap
            s_des = model.NewIntVar(0, t.desired_staff, f"sdesired_{t.task_id}")
            model.Add(assigned_expr + s_des >= t.desired_staff)
            short_desired_vars[t.task_id] = s_des
        else:
            s_role = model.NewIntVar(0, t.min_staff, f"srole_{t.task_id}")
            model.Add(assigned_expr + s_role >= t.min_staff)
            short_role_vars[t.task_id] = s_role
            model.Add(assigned_expr >= t.min_staff).OnlyEnforceIf(comp)

    return {
        "model": model,
        "x": x,
        "is_complete": is_complete,
        "short_min": short_min_vars,
        "short_indep": short_indep_vars,
        "short_desig": short_desig_vars,
        "short_role": short_role_vars,
        "short_desired": short_desired_vars,
        "eligible_assts_by_task": eligible_assts_by_task,
        "clinic_vars_by_asst": clinic_vars_by_asst,
        "clinic_vars_by_asst_week": clinic_vars_by_asst_week,
        "clinic_vars_by_asst_rw": clinic_vars_by_asst_rw,
        "eve_vars_by_asst": eve_vars_by_asst,
        "high_load_vars_by_asst": high_load_vars_by_asst,
        "billable_vars_by_asst_date": billable_vars_by_asst_date,
        "billable_vars_by_asst_week": billable_vars_by_asst_week,
        "billable_vars_by_asst_rw": billable_vars_by_asst_rw,
        "all_real_weeks": all_real_weeks,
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


def solve_schedule(
    state: AppState,
    time_limit_sec: float = 10.0,
    previous_result: Optional[Union[ScheduleResult, dict[str, Any]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
    should_stop: Optional[Any] = None,
) -> ScheduleResult:
    """Strict 2-stage CP-SAT scheduler with cross-month real weeks, minimal staffing & minutes-fairness."""
    t0 = time.perf_counter()
    input_fp = compute_state_fingerprint(state)
    ext_fp = compute_external_fingerprint(state, adjacent_states)
    tasks = _build_tasks(state)
    conflicts, valid_locks = _validate_locks_internal(
        state, tasks, adjacent_states=adjacent_states
    )

    prev_res: Optional[ScheduleResult] = None
    if isinstance(previous_result, ScheduleResult):
        prev_res = previous_result
    elif isinstance(previous_result, dict):
        prev_res = ScheduleResult.from_dict(previous_result)

    # Edge case: no tasks at all
    if not tasks:
        empty_stats = _compute_assistant_stats(
            state, tasks, {}, {}, valid_locks, adjacent_states=adjacent_states
        )
        empty_meta = _compute_clinic_headroom_summary(
            state, tasks, empty_stats, adjacent_states=adjacent_states
        )
        return ScheduleResult(
            solved_at=dt.datetime.now().isoformat(timespec="seconds"),
            status="OPTIMAL",
            is_proven_optimal=True,
            status_label="最佳解（已證明最佳）",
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
            minimal_tradeoff_note="本月目前沒有排定任何開診門診。",
            avg_clinics_per_assistant=empty_meta["avg_clinics_per_assistant"],
            avg_hours_per_assistant=empty_meta["avg_hours_per_assistant"],
            avg_weekly_clinics=empty_meta["avg_weekly_clinics"],
            avg_weekly_hours=empty_meta["avg_weekly_hours"],
            total_addable_clinics=empty_meta["total_addable_clinics"],
            total_remaining_hours=empty_meta["total_remaining_hours"],
            recommended_min_assistants=empty_meta["recommended_min_assistants"],
            surplus_assessment=empty_meta["surplus_assessment"],
        )

    # -----------------------------------------------------------------------
    # Stage 1: Strictly maximize number of complete CLINICS first
    # -----------------------------------------------------------------------
    clinic_tasks = [t for t in tasks if t.task_type == "clinic"]
    role_tasks = [t for t in tasks if t.task_type == "role"]

    s1_budget = max(0.0005, float(time_limit_sec) * 0.35)
    ctx1 = _build_base_model(state, tasks, valid_locks, adjacent_states=adjacent_states)
    m1 = ctx1["model"]
    if clinic_tasks:
        m1.Maximize(sum(ctx1["is_complete"][t.task_id] for t in clinic_tasks))
    else:
        m1.Maximize(sum(ctx1["is_complete"].values()))

    solver1 = _configure_solver(s1_budget)
    cb1 = _CancelCallback(should_stop) if should_stop else None
    status1 = solver1.Solve(m1, cb1) if cb1 else solver1.Solve(m1)

    if status1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        elapsed = round(time.perf_counter() - t0, 3)
        if status1 == cp_model.INFEASIBLE:
            status_str = "INFEASIBLE"
            status_lbl = "無可行解"
        elif should_stop and should_stop():
            status_str = "CANCELLED"
            status_lbl = "已中止求解（尚未取得可行解）"
        elif status1 == cp_model.MODEL_INVALID:
            status_str = "MODEL_INVALID"
            status_lbl = "排班模型無效"
        else:
            status_str = "UNKNOWN"
            status_lbl = "限時尚未取得可行解（請增加運算時間或放寬限制）"
        empty_clinic_asgn = {t.task_id: [] for t in clinic_tasks}
        empty_role_asgn = {t.task_id: [] for t in role_tasks}
        empty_stats = _compute_assistant_stats(
            state, tasks, empty_clinic_asgn, empty_role_asgn, valid_locks, adjacent_states=adjacent_states
        )
        empty_meta = _compute_clinic_headroom_summary(
            state, tasks, empty_stats, adjacent_states=adjacent_states
        )
        no_inc_gaps, no_inc_complete, no_inc_total = _analyze_gaps_and_backups(
            state,
            tasks,
            empty_clinic_asgn,
            empty_role_asgn,
            empty_stats,
            adjacent_states=adjacent_states,
        )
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
            conflicts=conflicts,
            gaps=no_inc_gaps,
            assistant_stats=empty_stats,
            diff=None,
            input_fingerprint=input_fp,
            external_fingerprint=ext_fp,
            avg_clinics_per_assistant=empty_meta["avg_clinics_per_assistant"],
            avg_hours_per_assistant=empty_meta["avg_hours_per_assistant"],
            avg_weekly_clinics=empty_meta["avg_weekly_clinics"],
            avg_weekly_hours=empty_meta["avg_weekly_hours"],
            total_addable_clinics=empty_meta["total_addable_clinics"],
            total_remaining_hours=empty_meta["total_remaining_hours"],
            recommended_min_assistants=empty_meta["recommended_min_assistants"],
            surplus_assessment=empty_meta["surplus_assessment"],
        )

    best_complete_primary = int(round(solver1.ObjectiveValue()))
    s1_x_vals = {k: int(solver1.Value(v)) for k, v in ctx1["x"].items()}
    s1_comp_vals = {k: int(solver1.Value(v)) for k, v in ctx1["is_complete"].items()}

    # -----------------------------------------------------------------------
    # Stage 2: Strict hierarchy:
    #   complete clinics (Stage 1) -> hard shortages -> roles -> minimal clinic headcount
    #   -> minutes-based monthly/weekly hour balance (carryover) -> clinic/eve/hl balance
    #   -> desired/extra support -> preferences -> stability
    # -----------------------------------------------------------------------
    elapsed_so_far = time.perf_counter() - t0
    s2_budget = max(0.0005, float(time_limit_sec) - elapsed_so_far)

    ctx2 = _build_base_model(state, tasks, valid_locks, adjacent_states=adjacent_states)
    m2 = ctx2["model"]
    x2 = ctx2["x"]

    # Lock Stage 1 primary completeness floor (clinic completeness)
    if clinic_tasks:
        m2.Add(sum(ctx2["is_complete"][t.task_id] for t in clinic_tasks) >= best_complete_primary)
    else:
        m2.Add(sum(ctx2["is_complete"].values()) >= best_complete_primary)

    # Warm-start from Stage 1 solution
    for k, val in s1_x_vals.items():
        if k in x2:
            m2.AddHint(x2[k], val)
    for k, val in s1_comp_vals.items():
        if k in ctx2["is_complete"]:
            m2.AddHint(ctx2["is_complete"][k], val)

    obj_terms: list[cp_model.LinearExpr] = []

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

    # 2) Strictly minimal clinic staffing (do NOT pad min_staff=1 up to desired_staff=5)
    for a_vars in ctx2["clinic_vars_by_asst"].values():
        for var in a_vars:
            obj_terms.append(1_000_000 * var)

    # 3) Fairness: minutes-based monthly & weekly hours balance FIRST, then clinic/eve/hl balance
    all_weeks = month_week_indices(state.year, state.month, {t.week for t in tasks})
    all_real_weeks = ctx2["all_real_weeks"]
    ext_loads = ctx2["ext_loads"]
    active_assts = state.active_assistants()
    if active_assts:
        n_assts = len(active_assts)
        total_clinic_slots = sum(t.min_staff for t in clinic_tasks)
        avg_m_low = total_clinic_slots // n_assts
        avg_m_high = (total_clinic_slots + n_assts - 1) // n_assts

        avg_clinic_dur = (
            sum(t.duration_min for t in clinic_tasks) // max(1, len(clinic_tasks))
            if clinic_tasks
            else 180
        )
        total_req_min = sum(t.min_staff * t.duration_min for t in clinic_tasks)
        avg_m_min = total_req_min // max(1, n_assts)

        # Monthly worked + carryover minutes per active assistant (linear piecewise band for fast OPTIMAL proof)
        by_asst_date_keys: dict[str, list[str]] = {a.name: [] for a in active_assts}
        for (a_name, d_str) in ctx2["billable_vars_by_asst_date"]:
            by_asst_date_keys.setdefault(a_name, []).append(d_str)

        for a in active_assts:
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

            # Half-hour block deviations around average monthly minutes (strong LP bound; 10h/10h << 18h/2h)
            m_over0 = m2.NewIntVar(0, 500, f"m_min_over0_{a.name}")
            m_under0 = m2.NewIntVar(0, 500, f"m_min_under0_{a.name}")
            m_over1 = m2.NewIntVar(0, 500, f"m_min_over1_{a.name}")
            m_under1 = m2.NewIntVar(0, 500, f"m_min_under1_{a.name}")
            m2.Add(30 * m_over0 >= adj_var - (avg_m_min + 30))
            m2.Add(30 * m_under0 >= (avg_m_min - 30) - adj_var)
            m2.Add(60 * m_over1 >= adj_var - (avg_m_min + 180))
            m2.Add(60 * m_under1 >= (avg_m_min - 180) - adj_var)
            obj_terms.extend([120 * m_over0, 120 * m_under0, 300 * m_over1, 300 * m_under1])

            # Monthly clinic count fairness (secondary to minutes balance)
            adj_low = max(0, round(avg_m_low - carry))
            adj_high = max(adj_low, round(avg_m_high - carry))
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

        # Real-week Mon-Sun hours balance (including adjacent-month external minutes)
        for ws in all_real_weeks:
            rw_req_min = sum(
                t.min_staff * t.duration_min
                for t in clinic_tasks
                if real_week_start(t.date) == ws
            )
            tot_ext_min = sum(ext_loads.get((a.name, ws), (0, 0))[1] for a in active_assts)
            avg_rw_min = (rw_req_min + tot_ext_min) // max(1, n_assts)
            for a in active_assts:
                _ec, ext_m = ext_loads.get((a.name, ws), (0, 0))
                rw_terms = ctx2["billable_vars_by_asst_rw"].get((a.name, ws), [])
                if not rw_terms and ext_m == 0:
                    continue
                rw_expr = (sum(dur * v for dur, v in rw_terms) if rw_terms else 0) + ext_m
                rw_over = m2.NewIntVar(0, 6000, f"rw_over_{a.name}_{ws}")
                rw_under = m2.NewIntVar(0, 6000, f"rw_under_{a.name}_{ws}")
                m2.Add(rw_over >= rw_expr - (avg_rw_min + 180))
                m2.Add(rw_under >= (avg_rw_min - 180) - rw_expr)
                obj_terms.extend([6 * rw_over, 6 * rw_under])

        week_slots_map: dict[int, int] = {}
        for t in clinic_tasks:
            week_slots_map[t.week] = week_slots_map.get(t.week, 0) + t.min_staff

        for a in active_assts:
            # Weekly clinic balance around each week's fair share
            for w in all_weeks:
                vars_w = ctx2["clinic_vars_by_asst_week"].get((a.name, w), [])
                if not vars_w:
                    continue
                w_slots = week_slots_map.get(w, 0)
                avg_w_low = w_slots // n_assts
                avg_w_high = (w_slots + n_assts - 1) // n_assts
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

    # 4) Desired staff / extra support (strictly subordinate to minimal headcount & hours balance)
    for t in tasks:
        if t.task_type == "clinic" and t.task_id in ctx2["short_desired"]:
            weight = 25 if (t.extra_support > 0 or t.is_high_load) else 12
            obj_terms.append(weight * ctx2["short_desired"][t.task_id])

    # 5) Preferred doctor-assistant pairing (subordinate to minutes balance)
    for t in tasks:
        if t.task_type == "clinic" and t.preferred_assistants:
            pref_set = set(t.preferred_assistants)
            for a_name in ctx2["eligible_assts_by_task"][t.task_id]:
                if a_name not in pref_set:
                    obj_terms.append(4 * x2[(a_name, t.task_id)])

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
    cb2 = _CancelCallback(should_stop) if should_stop else None
    if should_stop and should_stop():
        status2 = cp_model.UNKNOWN
    else:
        status2 = solver2.Solve(m2, cb2) if cb2 else solver2.Solve(m2)

    # Extract final assignment from Stage 2 if solved, else Stage 1 fallback
    if status2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        final_x = {k: int(solver2.Value(v)) for k, v in x2.items()}
        is_proven_optimal = (status1 == cp_model.OPTIMAL and status2 == cp_model.OPTIMAL)
        final_status = "OPTIMAL" if is_proven_optimal else "FEASIBLE"
    else:
        final_x = s1_x_vals
        is_proven_optimal = False
        final_status = "FEASIBLE"

    status_label = (
        "最佳解（已證明最佳）" if is_proven_optimal else "可行試排（限時未證明最佳）"
    )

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
        if t.desired_staff > t.min_staff and len(clinic_assignments.get(t.task_id, [])) < t.desired_staff
    )
    if minimal_vs_desired_cnt > 0:
        tradeoff_note = (
            f"採「最少必要人力」與「分鐘級工時平衡」優先：共有 {minimal_vs_desired_cnt} 診依最低人力開診（未自動加滿理想/支援人數），"
            "工時平均優先於偏好指定；若特定診次需多人支援，請調整「最低人數」或手動加派。"
        )
    else:
        tradeoff_note = "所有門診已滿足最低與理想需求，並以分鐘級工時平衡與跨月真實週上限完成配置。"

    # Compute stats, gaps & backup candidates, diff, and minimal-staffing headroom
    assistant_stats = _compute_assistant_stats(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        valid_locks,
        adjacent_states=adjacent_states,
    )
    summary_meta = _compute_clinic_headroom_summary(
        state, tasks, assistant_stats, adjacent_states=adjacent_states
    )
    gaps, complete_clinics, total_clinics = _analyze_gaps_and_backups(
        state,
        tasks,
        clinic_assignments,
        role_assignments,
        assistant_stats,
        adjacent_states=adjacent_states,
    )
    diff = _compute_diff(tasks, clinic_assignments, role_assignments, gaps, prev_res)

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
        conflicts=conflicts,
        gaps=gaps,
        assistant_stats=assistant_stats,
        diff=diff,
        input_fingerprint=input_fp,
        external_fingerprint=ext_fp,
        optimization_mode_label="最佳化（最少人力）",
        minimal_tradeoff_note=tradeoff_note,
        avg_clinics_per_assistant=summary_meta["avg_clinics_per_assistant"],
        avg_hours_per_assistant=summary_meta["avg_hours_per_assistant"],
        avg_weekly_clinics=summary_meta["avg_weekly_clinics"],
        avg_weekly_hours=summary_meta["avg_weekly_hours"],
        total_addable_clinics=summary_meta["total_addable_clinics"],
        total_remaining_hours=summary_meta["total_remaining_hours"],
        recommended_min_assistants=summary_meta["recommended_min_assistants"],
        surplus_assessment=summary_meta["surplus_assessment"],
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
) -> dict[str, AssistantStats]:
    stats: dict[str, AssistantStats] = {}
    ext_loads = compute_external_week_loads(state, adjacent_states)
    leaves_by_asst: dict[str, int] = {}
    for u in state.unavailabilities:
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
    month_dates_by_week: dict[int, list[str]] = {w: [] for w in all_weeks}
    for d_str in month_days(state.year, state.month):
        w_idx = week_index_for_date(d_str)
        month_dates_by_week.setdefault(w_idx, []).append(d_str)

    period_windows = {
        "AM": ("09:00", "12:00"),
        "PM": ("14:00", "17:30"),
        "EVE": ("18:00", "21:30"),
    }

    for name in state.assistants:
        a_tasks = sorted(
            tasks_by_asst.get(name, []),
            key=lambda t: (0 if t.task_type == "clinic" else 1, t.date, t.start_min, t.end_min),
        )
        # Group by date to compute exact interval-union worked minutes per day & incremental shift hours
        by_date_tasks: dict[str, list[_Task]] = {}
        for t in a_tasks:
            by_date_tasks.setdefault(t.date, []).append(t)

        weekly_clinics = {str(w): 0 for w in all_weeks}
        weekly_min = {str(w): 0 for w in all_weeks}
        ext_weekly_clinics: dict[str, int] = {}
        ext_weekly_hours: dict[str, float] = {}
        for w in all_weeks:
            ws = real_week_start_for_month_week(state.year, state.month, w)
            ec, em = ext_loads.get((name, ws), (0, 0))
            ext_weekly_clinics[str(w)] = ec
            ext_weekly_hours[str(w)] = round(em / 60.0, 2)

        daily_min: dict[str, int] = {}
        total_clinics = 0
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
            weekly_clinics.setdefault(w_key, 0)
            weekly_min.setdefault(w_key, 0)

            if t.task_type == "clinic":
                total_clinics += 1
                weekly_clinics[w_key] += 1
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
        )

    # Compute weekly/monthly headroom & Tuesday AM overtime availability per assistant
    tuesday_dates = [
        d_str
        for d_str in month_days(state.year, state.month)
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

        if asst.active and not asst.archived:
            eff_d_max_min = int(round(state.effective_daily_max_hours(asst) * 60))
            eff_w_max_min = int(round(state.effective_weekly_max_hours(asst) * 60))

            for w in all_weeks:
                w_key = str(w)
                ws = real_week_start_for_month_week(state.year, state.month, w)
                ext_c, ext_min = ext_loads.get((name, ws), (0, 0))
                worked_c = st_obj.weekly_clinics.get(w_key, 0) + ext_c
                worked_w_min = weekly_min_val = int(round(st_obj.weekly_hours.get(w_key, 0.0) * 60))
                total_w_min = worked_w_min + ext_min

                w_cap = state.real_week_clinic_cap(asst, ws, adjacent_states=adjacent_states)
                rem_c = max(0, w_cap - worked_c)

                # Simulate feasible open clinic slots in this month's part of week `w`,
                # respecting daily cap, period flags, Sat no-EVE, existing assignments & leaves.
                feasible_slots_in_week = 0
                feasible_add_min_in_week = 0
                for d_str in month_dates_by_week.get(w, []):
                    wd = dt.date.fromisoformat(d_str).weekday()
                    if wd >= 6:
                        continue
                    day_used_min = daily_min.get(d_str, 0)
                    day_rem_min = max(0, eff_d_max_min - day_used_min)
                    if day_rem_min < 180:
                        continue
                    day_tasks = by_date_tasks.get(d_str, [])
                    for p in PERIODS:
                        if wd == 5 and p == "EVE":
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
                    ext_loads=ext_loads,
                    adjacent_states=adjacent_states,
                )
                if ev["is_feasible"]:
                    free_tuesdays.append(d_str)
            st_obj.tuesday_am_free_dates = free_tuesdays

        st_obj.weekly_remaining_clinics = rem_clinics_map
        st_obj.weekly_remaining_hours = rem_hours_map
        st_obj.weekly_addable_clinics = addable_map
        st_obj.total_addable_clinics = sum(addable_map.values())
        st_obj.total_remaining_hours = round(sum(rem_hours_map.values()), 1)

    # Compute monthly over/under deltas vs active assistant average for next-month reference
    active_names = [a.name for a in state.active_assistants() if a.name in stats]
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
) -> dict[str, Any]:
    """Summarize minimal-staffing averages, remaining headroom, and clinic demand even with 0 active staff."""
    # Always compute pure clinic demand (peak concurrency & real-week 12/10/40h needs)
    clinic_tasks = [t for t in tasks if t.task_type == "clinic"]
    by_date: dict[str, list[_Task]] = {}
    slots_by_rw: dict[str, int] = {}
    min_by_rw: dict[str, int] = {}
    for t in clinic_tasks:
        by_date.setdefault(t.date, []).append(t)
        ws = real_week_start(t.date)
        slots_by_rw[ws] = slots_by_rw.get(ws, 0) + t.min_staff
        min_by_rw[ws] = min_by_rw.get(ws, 0) + t.min_staff * t.duration_min

    peak_concurrent = 0
    for d_tasks in by_date.values():
        pts = sorted({t.start_min for t in d_tasks} | {t.end_min for t in d_tasks})
        for p in pts[:-1]:
            cur = sum(t.min_staff for t in d_tasks if t.start_min <= p < t.end_min)
            peak_concurrent = max(peak_concurrent, cur)

    hol_rw = state.holiday_real_weeks(adjacent_states=adjacent_states)
    weekly_vol_need = 0
    for ws, s_cnt in slots_by_rw.items():
        w_min = min_by_rw.get(ws, 0)
        w_div = max(
            1,
            min(HARD_HOLIDAY_WEEKLY_CLINIC_CAP, state.holiday_weekly_clinic_cap)
            if ws in hol_rw
            else HARD_WEEKLY_CLINIC_CAP,
        )
        need_c = (s_cnt + w_div - 1) // w_div
        need_h = (w_min + 2399) // 2400  # 40h = 2400 min
        weekly_vol_need = max(weekly_vol_need, need_c, need_h)

    rec_min = max(peak_concurrent, weekly_vol_need) if clinic_tasks else 0

    active_assts = state.active_assistants()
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

    total_workdays = sum(
        1 for d in month_days(state.year, state.month) if dt.date.fromisoformat(d).weekday() < 6
    )
    eq_weeks = max(1.0, total_workdays / 6.0)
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
    rule = state.doctor_rules.get(doctor_code)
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

    ext_loads = compute_external_week_loads(state, adjacent_states)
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
        target_label=f"{doctor_code} 加班",
        doctor_code=doctor_code,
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
        )

        reasons: list[str] = []
        if not ev["slot_allowed"]:
            reasons.append(ev["slot_reason"])
        if not ev["qualified"]:
            if not a.can_work_period(period):
                p_zh = PERIOD_LABELS.get(period, period)
                reasons.append(f"已設定不上{p_zh}（{period}）")
            else:
                reasons.append(f"未勾選 {doctor_code} 跟診資格")
        if ev["leaves"]:
            reasons.append("當日此時段請假")
        if ev["overlapping"]:
            reasons.append("同時段已有：" + "、".join(ot.target_label for ot in ev["overlapping"]))
        if ev["over_week_clinics"] > 0:
            hol_tag = "（國定假日週）" if ev["is_holiday_week"] else ""
            reasons.append(f"達本週 {ev['week_clinic_cap']} 診上限{hol_tag}")
        if ev["over_week_min"] > 0:
            reasons.append(f"加排將超過週工時上限 {ev['eff_weekly_max_hours']:.0f}h")
        if ev["over_day_min"] > 0:
            reasons.append(f"加排將超過當日 {ev['eff_daily_max_hours']:.0f}h")

        can_take = ev["is_feasible"] and len(reasons) == 0
        rem_c = max(0, ev["week_clinic_cap"] - ev["week_clinics"])
        rem_h = round(max(0.0, ev["eff_weekly_max_hours"] - (ev["total_week_min"] / 60.0)), 1)
        st_obj = result.assistant_stats.get(a.name) if result else None
        month_addable = st_obj.total_addable_clinics if st_obj else 0

        rows.append(
            {
                "name": a.name,
                "is_independent": a.is_independent,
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
                    f"✅ 可直接機動支援（本週尚餘 {rem_c} 診／{rem_h:.1f}h，本月可再加 {month_addable} 診）"
                    if can_take
                    else "；".join(reasons)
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
    ext_loads = compute_external_week_loads(state, adjacent_states)

    # Index each assistant's full assigned task list so shared evaluator checks exact real-week limits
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

    for t in tasks:
        if t.task_type == "clinic":
            slot_ok, slot_reason = is_clinic_slot_allowed(t.date, t.period)
            total_clinics += 1
            assigned = clinic_assignments.get(t.task_id, [])
            indep_cnt = sum(1 for n in assigned if n in asst_map and asst_map[n].is_independent)
            desig_set = set(t.designated_candidates)
            desig_cnt = sum(1 for n in assigned if n in desig_set)

            s_min = max(0, t.min_staff - len(assigned))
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
                    )
                )
                continue

            parts = []
            if s_min > 0:
                parts.append(f"最低人力缺 {s_min} 人")
            if s_indep > 0:
                parts.append(f"缺 {s_indep} 位可獨立跟診的助理")
            if s_desig > 0:
                parts.append(f"缺 {s_desig} 位指定主力助理")
            summary = "；".join(parts)

            reason_bits = []
            if s_indep > 0:
                reason_bits.append("該時段可用且具獨立跟診資格之助理不足（休假、同段已排滿或達工時上限）")
            if s_desig > 0:
                reason_bits.append(f"指定名單（{', '.join(t.designated_candidates)}）於該時段皆不可用或達工時上限")
            if s_min > 0 and not reason_bits:
                reason_bits.append("同時段可出勤且符合資格與工時上限之助理人數不足")
            reason = "；".join(reason_bits)
        else:
            assigned = role_assignments.get(t.task_id, [])
            s_min = 0
            s_indep = 0
            s_desig = 0
            s_role = max(0, t.min_staff - len(assigned))
            if s_role == 0:
                continue
            role_zh = ROLE_TYPE_LABELS.get(t.role_type or "", "職務")
            summary = f"缺 {s_role} 位{role_zh}"
            reason = f"該時段可擔任{role_zh}且無衝突／未達工時上限之助理不足"

        candidates = _rank_backup_candidates(
            state=state,
            task=t,
            assigned=set(assigned),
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
        )

        qualified = ev["qualified"]
        leaves = ev["leaves"]
        overlapping = ev["overlapping"]
        over_day_min = ev["over_day_min"]
        over_week_min = ev["over_week_min"]
        over_week_clinics = ev["over_week_clinics"]

        if qualified and not leaves and not overlapping:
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
                if over_week_min >= over_day_min and over_week_min > 0:
                    extra_h = round(over_week_min / 60.0, 2)
                    new_w = round(ev["new_week_min"] / 60.0, 1)
                    if ev["can_relax_week"]:
                        reason_txt = f"第 {task.week} 週已排 {ev['total_week_min']/60:.1f}h／上限 {ev['eff_weekly_max_hours']:.1f}h，放寬至 {new_w:.1f}h（加班 {extra_h:.1f}h）即可補位"
                        act_type = "relax_weekly_hours"
                        act_payload: dict[str, Any] = {
                            "assistant_name": a.name,
                            "new_weekly_max_hours": min(HARD_WEEKLY_MAX_HOURS, new_w),
                        }
                    else:
                        reason_txt = f"第 {task.week} 週已排 {ev['total_week_min']/60:.1f}h，加排後 {new_w:.1f}h 超過全域週工時上限 {HARD_WEEKLY_MAX_HOURS:.0f}h"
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
                    new_d = round(ev["new_day_min"] / 60.0, 1)
                    if ev["can_relax_day"]:
                        reason_txt = f"當日已排 {ev['day_min']/60:.1f}h／上限 {ev['eff_daily_max_hours']:.1f}h，放寬至 {new_d:.1f}h 即可補位"
                        act_type = "relax_daily_hours"
                        act_payload = {
                            "assistant_name": a.name,
                            "new_daily_max_hours": min(HARD_DAILY_MAX_HOURS, new_d),
                        }
                    else:
                        reason_txt = f"當日已排 {ev['day_min']/60:.1f}h，加排後 {new_d:.1f}h 超過全域日工時上限 {HARD_DAILY_MAX_HOURS:.0f}h"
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
        elif qualified and leaves and not overlapping:
            u = leaves[0]
            scope_zh = "全天" if u.scope == "ALL_DAY" else f"{PERIOD_LABELS.get(u.scope, u.scope)} {u.start_time}-{u.end_time}"
            extra_h = round(max(over_week_min, over_day_min) / 60.0, 2)
            extra_note = f"（另需加班 {extra_h:.1f}h）" if extra_h > 0 else ""
            if over_week_clinics > 0:
                extra_note += f"（另已達本週 {ev['week_clinic_cap']} 診上限）"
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
        elif qualified and not leaves and overlapping:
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
        elif (not qualified) and (not leaves) and (not overlapping):
            if not a.can_work_period(task.period):
                p_zh = PERIOD_LABELS.get(task.period, task.period)
                reason_txt = f"已設定不上{p_zh}，但該時段有空檔，僅能特例協調支援"
            else:
                target_desc = f"{task.doctor_code} 醫師" if task.task_type == "clinic" else ROLE_TYPE_LABELS.get(task.role_type or "", "該職務")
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
        helps_indep = 0 if (not need_indep or c.is_independent) else 1
        helps_desig = 0 if (not need_desig or c.is_designated) else 1
        # Rank actionable / unconstrained candidates before info-only hard-cap notes inside Tier 1
        cap_blocked = 1 if (c.tier == 1 and c.action_type == "info" and "上限" in c.reason) else 0
        return (helps_indep, helps_desig, c.tier, cap_blocked, c.extra_hours_needed, c.assistant_name)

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
