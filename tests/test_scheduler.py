from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from dental_scheduler.exporter import export_schedule_to_excel
from dental_scheduler.models import (
    DOCTOR_PALETTE,
    PERIODS,
    add_clinic_session,
    add_test_preset_aria,
    add_test_preset_mia,
    clear_test_leaves,
    create_demo_state,
    describe_modifications,
    intervals_overlap,
    load_state,
    make_unavailability,
    normalize_doctor_code,
    reset_demo_data,
    save_state,
    week_index_for_date,
)
from dental_scheduler.solver import (
    ScheduleResult,
    check_manual_assignment,
    solve_schedule,
    validate_locks,
)


def _eff_day_clinic_count(day_shifts, combined_1630: bool = True) -> int:
    cnt = len(day_shifts)
    if not combined_1630:
        return cnt
    i_pm = sum(
        1
        for s in day_shifts
        if s.get("period") == "PM"
        and s.get("end_time") == "16:30"
        and normalize_doctor_code(s.get("task_id", "").rsplit("_", 1)[-1]) == "I"
    )
    k_pm = sum(
        1
        for s in day_shifts
        if s.get("period") == "PM"
        and s.get("start_time") == "16:30"
        and normalize_doctor_code(s.get("task_id", "").rsplit("_", 1)[-1]) == "K"
    )
    return max(0, cnt - min(i_pm, k_pm))


def _prepare_formal_ready_month(st):
    """Populate complete boundary days, counting-rule confirmations, 1 排休/week & locks for formal solve."""
    from dental_scheduler.models import (
        _default_target_week_keys,
        set_assistant_scheduled_off,
        set_week_locked,
        week_workdates_mon_sat,
    )

    st.pending_dates = []
    for k in list(st.counting_rules.keys()):
        if k.endswith("_confirmed"):
            st.counting_rules[k] = True
    for a in st.active_assistants():
        if not a.is_trainee:
            a.can_evening = True
    wks = _default_target_week_keys(st)
    existing_dates = {c.date for c in st.active_clinics()}
    for wk in wks:
        for d in week_workdates_mon_sat(wk):
            if d not in existing_dates:
                add_clinic_session(st, d, "AM", "K", "09:00", "12:00")
                add_clinic_session(st, d, "PM", "I", "14:00", "16:30")
                if dt.date.fromisoformat(d).weekday() != 5:
                    add_clinic_session(st, d, "EVE", "C", "18:00", "21:00")
    for wk in wks:
        wds = week_workdates_mon_sat(wk)
        for i, a in enumerate(st.active_assistants()):
            if a.is_trainee:
                continue
            if not any(d in a.scheduled_off_dates for d in wds):
                set_assistant_scheduled_off(a, wds[i % len(wds)], True)
        set_week_locked(st, wk, True)
    return st


class TestCoreSchedulerAcceptance(unittest.TestCase):
    """Acceptance tests 1-9 covering data model, CP-SAT solver, persistence, and Excel export."""

    # ------------------------------------------------------------------
    # 1. Jan 2027 Preload Accuracy
    # ------------------------------------------------------------------
    def test_01_jan_2027_preload_accuracy_and_aliases(self):
        state = create_demo_state()

        self.assertEqual(state.year, 2027)
        self.assertEqual(state.month, 1)
        self.assertTrue(state.is_demo_data)
        self.assertEqual(len(state.clinics), 135)

        counts = {}
        distinct_dates = set()
        for c in state.clinics:
            self.assertLessEqual(c.date, "2027-01-23")
            self.assertGreaterEqual(c.date, "2026-12-28")
            distinct_dates.add(c.date)
            counts[c.doctor_code] = counts.get(c.doctor_code, 0) + 1

        self.assertEqual(len(distinct_dates), 24)
        self.assertEqual(counts, {"K": 29, "C": 34, "N": 27, "I": 29, "P": 16})

        # Verify exact clinic paper-sheet doctor colors & full names
        self.assertEqual(state.doctor_rules["K"].color.upper(), "#15803D")
        self.assertEqual(state.doctor_rules["C"].color.upper(), "#DB2777")
        self.assertEqual(state.doctor_rules["N"].color.upper(), "#EA580C")
        self.assertEqual(state.doctor_rules["I"].color.upper(), "#7E22CE")
        self.assertEqual(state.doctor_rules["P"].color.upper(), "#0284C7")
        self.assertEqual(state.doctor_rules["X"].color.upper(), "#0F766E")
        self.assertEqual(DOCTOR_PALETTE["P"]["fg"].upper(), "#FFFFFF")
        self.assertEqual(
            {c: r.name for c, r in state.doctor_rules.items()},
            {
                "K": "郭俊良",
                "C": "張齡之",
                "N": "鈕憶華",
                "I": "林依靜",
                "P": "張沛縈",
                "X": "林宜萱",
            },
        )
        self.assertEqual(sum(1 for c in state.clinics if c.doctor_code == "X"), 0)

        # 1/31 is Sunday (固定休診日) -> rejected by add_clinic_session;
        # Saturday EVE (2027-01-23, EVE) is ALSO fixed closed -> rejected;
        # Cycle 1 preloaded data has pending_dates == [] (all 4 weeks 12/28-1/23 complete);
        # Saturday AM (2027-01-23, AM) supports manually adding a clinic with Dr.I alias
        self.assertEqual(state.pending_dates, [])
        jan31_before = [c for c in state.clinics if c.date == "2027-01-31"]
        self.assertEqual(len(jan31_before), 0)
        with self.assertRaises(ValueError):
            add_clinic_session(state, "2027-01-31", "AM", "Dr.I")
        with self.assertRaises(ValueError):
            add_clinic_session(state, "2027-01-23", "EVE", "Dr.I", "18:00", "20:30")

        added = add_clinic_session(state, "2027-01-23", "AM", "Dr.I", "09:00", "12:00")
        self.assertEqual(added.doctor_code, "I")
        self.assertEqual(added.date, "2027-01-23")
        self.assertEqual(len(state.clinics), 136)

        # Dr.I and legacy Dr.L aliases both normalize to I
        for alias in ("Dr.I", "DR.I", "dr.i", "I", "Dr.L", "DR.L", "L"):
            self.assertEqual(normalize_doctor_code(alias), "I")

        # Roster: 11 profiles (10 active regular assistants + Linda default inactive trainee)
        active_names = {a.name for a in state.active_assistants()}
        self.assertEqual(len(state.assistants), 11)
        self.assertEqual(len(active_names), 10)
        self.assertFalse(state.assistants["Linda"].active)
        self.assertTrue(state.assistants["Linda"].is_trainee)
        self.assertEqual(state.doctor_rules["K"].min_staff, 4)
        self.assertEqual(state.doctor_rules["K"].desired_staff, 4)
        self.assertEqual(state.doctor_rules["K"].designated_min_count, 2)

    # ------------------------------------------------------------------
    # 2. Initial Trial Solve & Optimality
    # ------------------------------------------------------------------
    def test_02_initial_trial_solve_and_optimality(self):
        state = create_demo_state()
        result = solve_schedule(state, time_limit_sec=10.0)

        self.assertLess(result.solve_time_sec, 12.0)
        self.assertEqual(result.total_clinics, 135)
        self.assertEqual(result.complete_clinics, 135)
        self.assertEqual(result.incomplete_clinics, 0)
        self.assertEqual(len(result.gaps), 0)
        self.assertEqual(len(result.conflicts), 0)
        self.assertTrue(result.is_proven_optimal)
        self.assertEqual(result.status, "OPTIMAL")
        self.assertIn("最佳解", result.status_label)

        # Verify qualification, non-overlap, and daily/weekly hour caps
        clinic_map = {c.id: c for c in state.clinics}
        for cid, names in result.clinic_assignments.items():
            c = clinic_map[cid]
            self.assertGreaterEqual(len(names), c.min_staff)
            indep_cnt = sum(1 for n in names if state.assistants[n].is_independent)
            self.assertGreaterEqual(indep_cnt, c.min_independent)
            if c.designated_min_count > 0:
                desig_cnt = sum(1 for n in names if n in c.designated_candidates)
                self.assertGreaterEqual(desig_cnt, c.designated_min_count)
            for n in names:
                asst = state.assistants[n]
                self.assertTrue(asst.active)
                self.assertIn(c.doctor_code, asst.qualified_doctors)

        for name, st in result.assistant_stats.items():
            asst = state.assistants[name]
            if not asst.active:
                self.assertEqual(st.total_clinics, 0)
                continue
            self.assertLessEqual(st.max_daily_hours_worked, asst.daily_max_hours + 1e-6)
            for w_hours in st.weekly_hours.values():
                self.assertLessEqual(w_hours, asst.weekly_max_hours + 1e-6)

        # Tiny time limit -> either non-optimal feasible OR honest UNKNOWN (no incumbent) with full gaps
        tiny_res = solve_schedule(state, time_limit_sec=0.0005)
        self.assertFalse(tiny_res.is_proven_optimal)
        if tiny_res.has_incumbent:
            self.assertIn("可行試排", tiny_res.status_label)
        else:
            self.assertEqual(tiny_res.status, "UNKNOWN")
            self.assertIn("尚無可行解", tiny_res.status_label)
            self.assertEqual(len(tiny_res.gaps), tiny_res.total_clinics)

    # ------------------------------------------------------------------
    # 3. Aria & Mia Leave Presets + Re-solve Diff
    # ------------------------------------------------------------------
    def test_03_aria_mia_leave_presets_and_diff(self):
        state = create_demo_state()
        res0 = solve_schedule(state, time_limit_sec=10.0)

        aria_leaves = add_test_preset_aria(state)
        mia_leaves = add_test_preset_mia(state)
        self.assertEqual(
            sorted(u.date for u in aria_leaves),
            ["2027-01-11", "2027-01-13", "2027-01-14"],
        )
        self.assertEqual([u.date for u in mia_leaves], ["2027-01-15"])
        for u in aria_leaves + mia_leaves:
            self.assertEqual(u.scope, "ALL_DAY")
            self.assertTrue(u.is_test_preset)

        res1 = solve_schedule(state, time_limit_sec=10.0, previous_result=res0)
        clinic_map = {c.id: c for c in state.clinics}

        aria_blocked = {"2027-01-11", "2027-01-13", "2027-01-14"}
        for cid, names in res1.clinic_assignments.items():
            c = clinic_map[cid]
            if c.date in aria_blocked:
                self.assertNotIn("Aria", names, f"Aria assigned on leave date {c.date} ({cid})")
            if c.date == "2027-01-15":
                self.assertNotIn("Mia", names, f"Mia assigned on leave date 2027-01-15 ({cid})")

        # Verify diff accurately matches actual clinic deltas
        self.assertIsNotNone(res1.diff)
        diff_by_id = {e.task_id: e for e in res1.diff.affected_clinics}
        for cid in res1.clinic_assignments:
            old_set = set(res0.clinic_assignments.get(cid, []))
            new_set = set(res1.clinic_assignments.get(cid, []))
            if old_set != new_set:
                self.assertIn(cid, diff_by_id)
                self.assertEqual(set(diff_by_id[cid].removed), old_set - new_set)
                self.assertEqual(set(diff_by_id[cid].added), new_set - old_set)

        # Also verify diff captures new_gaps when leaves create a shortage
        for a in state.active_assistants():
            state.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))
        res2 = solve_schedule(state, time_limit_sec=10.0, previous_result=res1)
        self.assertIsNotNone(res2.diff)
        self.assertGreater(len(res2.diff.new_gaps), 0)

    # ------------------------------------------------------------------
    # 4. Non-Independent Shortage & Overtime Backup Coordinator
    # ------------------------------------------------------------------
    def test_04_non_independent_shortage_and_backup_coordinator(self):
        state = create_demo_state()
        # Focus on 2027-01-04 AM: cancel I AM so C AM is the sole clinic in AM
        l_am = state.get_clinic("2027-01-04_AM_I")
        self.assertIsNotNone(l_am)
        l_am.cancelled = True

        # Make all 9 independent active assistants unavailable on 2027-01-04 AM,
        # leaving ONLY Tina (regular non-independent) available (Linda is default inactive trainee).
        for a in state.active_assistants():
            if a.is_independent:
                state.unavailabilities.append(
                    make_unavailability(a.name, "2027-01-04", "AM", note="獨立助理休假測試")
                )

        res = solve_schedule(state, time_limit_sec=10.0)
        assigned_c = res.clinic_assignments["2027-01-04_AM_C"]
        self.assertEqual(assigned_c, ["Tina"])

        # Clinic MUST NOT be counted as complete
        self.assertEqual(res.incomplete_clinics, 1)
        self.assertEqual(res.complete_clinics, res.total_clinics - 1)

        gap_map = {g.task_id: g for g in res.gaps}
        self.assertIn("2027-01-04_AM_C", gap_map)
        gap = gap_map["2027-01-04_AM_C"]
        self.assertEqual(gap.short_min, 1)
        self.assertEqual(gap.short_indep, 1)
        self.assertIn("缺 1 位助理", gap.summary)
        self.assertIn("缺 1 位可獨立跟診助理", gap.summary)

        # Ranked backup candidates must exist and be independent qualified assistants
        self.assertGreater(len(gap.candidates), 0)
        for cand in gap.candidates:
            self.assertTrue(cand.is_independent)
            self.assertEqual(cand.tier, 2)
            self.assertEqual(cand.action_type, "cancel_leave")

        # Also verify Tier 1 overtime backup candidate when an independent assistant hits daily cap
        # Case 2a: Aria already works valid afternoon shift (2.5h), adding AM 3.0h = 5.5h > daily_max_hours 4.0h
        state2 = create_demo_state()
        state2.counting_rules["handoff_1630_count_mode"] = "separate"
        state2.get_clinic("2027-01-04_AM_I").cancelled = True
        state2.get_clinic("2027-01-04_PM_K").locked_assistants = ["Aria"]
        for a in state2.active_assistants():
            if a.is_independent:
                if a.name == "Aria":
                    a.daily_max_hours = 4.0  # Blocks AM+PM (5.5h) while PM alone (2.5h) fits
                else:
                    state2.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))

        res2 = solve_schedule(state2, time_limit_sec=10.0)
        gap2 = {g.task_id: g for g in res2.gaps}["2027-01-04_AM_C"]
        self.assertIn("缺 1 位可獨立跟診助理", gap2.summary)
        self.assertEqual(gap2.candidates[0].assistant_name, "Aria")
        self.assertEqual(gap2.candidates[0].tier, 1)
        self.assertEqual(gap2.candidates[0].action_type, "relax_daily_hours")
        # Applying the recommended daily_max_hours and re-solving actually fills the gap cleanly
        state2.assistants["Aria"].daily_max_hours = gap2.candidates[0].action_payload["new_daily_max_hours"]
        res2_after = solve_schedule(state2, time_limit_sec=10.0)
        self.assertNotIn("2027-01-04_AM_C", {g.task_id for g in res2_after.gaps})

        # Case 2b: Aria has 0 shifts on that day (daily_max_hours=2.0); relaxing only to 3.0h would still violate single-clinic-day
        state3 = create_demo_state()
        state3.get_clinic("2027-01-04_AM_I").cancelled = True
        for a in state3.active_assistants():
            if a.is_independent:
                if a.name == "Aria":
                    a.daily_max_hours = 2.0
                else:
                    state3.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))
        res3 = solve_schedule(state3, time_limit_sec=10.0)
        gap3 = {g.task_id: g for g in res3.gaps}["2027-01-04_AM_C"]
        aria_cands3 = [c for c in gap3.candidates if c.assistant_name == "Aria"]
        self.assertEqual(len(aria_cands3), 1)
        self.assertEqual(aria_cands3[0].action_type, "info")
        self.assertIn("單診日", aria_cands3[0].reason)

        # Case 2c: Non-multiple 0.1h duration (421 min -> 7.0167h) MUST ceil to 7.1h for both daily and weekly relaxation
        from dental_scheduler.print_sheet import save_printable_html
        state_dceil = create_demo_state()
        state_dceil.counting_rules["handoff_1630_count_mode"] = "separate"
        state_dceil.get_clinic("2027-01-04_AM_I").cancelled = True
        state_dceil.get_clinic("2027-01-04_AM_C").end_time = "12:01"  # 181 min
        state_dceil.get_clinic("2027-01-04_PM_I").locked_assistants = ["Aria"]  # 150 min (14:00-16:30)
        state_dceil.get_clinic("2027-01-04_PM_K").locked_assistants = ["Aria"]  # 90 min (16:30-18:00) -> 240 min
        state_dceil.unavailabilities.append(make_unavailability("Aria", "2027-01-04", "EVE"))
        for a in state_dceil.active_assistants():
            if a.is_independent:
                if a.name == "Aria":
                    a.daily_max_hours = 7.0
                else:
                    state_dceil.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))
        res_dceil = solve_schedule(state_dceil, time_limit_sec=10.0)
        gap_dceil = {g.task_id: g for g in res_dceil.gaps}["2027-01-04_AM_C"]
        cand_dc = next(c for c in gap_dceil.candidates if c.assistant_name == "Aria")
        self.assertEqual(cand_dc.action_type, "relax_daily_hours")
        self.assertEqual(cand_dc.action_payload["new_daily_max_hours"], 7.1)
        self.assertIn("7.1h", cand_dc.reason)
        state_dceil.assistants["Aria"].daily_max_hours = cand_dc.action_payload["new_daily_max_hours"]
        res_dceil_after = solve_schedule(state_dceil, time_limit_sec=10.0)
        self.assertNotIn("2027-01-04_AM_C", {g.task_id for g in res_dceil_after.gaps})

        # Weekly 1-minute remainder ceiling (Aria weekly_max_hours=7.5, held=270m, +181m=451m=7.5167h -> ceil 7.6h fills gap on re-solve)
        state_wceil = create_demo_state()
        state_wceil.get_clinic("2027-01-04_AM_I").cancelled = True
        state_wceil.get_clinic("2027-01-04_PM_I").cancelled = True
        state_wceil.get_clinic("2027-01-04_AM_C").end_time = "12:01"  # 181 min
        state_wceil.get_clinic("2027-01-04_PM_K").locked_assistants = ["Aria"]  # 90 min
        state_wceil.get_clinic("2027-01-04_EVE_K").locked_assistants = ["Aria"]  # 180 min -> held 270m (4.5h), +181m = 451m = 7.5167h -> ceil 7.6h
        for day_str in ("2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08", "2027-01-09"):
            state_wceil.unavailabilities.append(make_unavailability("Aria", day_str, "ALL_DAY"))
        for a in state_wceil.active_assistants():
            if a.is_independent:
                if a.name == "Aria":
                    a.weekly_max_hours = 7.5
                    a.daily_max_hours = 9.0
                else:
                    state_wceil.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))
        res_wceil = solve_schedule(state_wceil, time_limit_sec=10.0)
        gap_wceil = {g.task_id: g for g in res_wceil.gaps}["2027-01-04_AM_C"]
        cand_wc = next(c for c in gap_wceil.candidates if c.assistant_name == "Aria")
        self.assertEqual(cand_wc.action_type, "relax_weekly_hours")
        self.assertEqual(cand_wc.action_payload["new_weekly_max_hours"], 7.6)
        self.assertIn("7.6h", cand_wc.reason)
        state_wceil.assistants["Aria"].weekly_max_hours = cand_wc.action_payload["new_weekly_max_hours"]
        res_wceil_after = solve_schedule(state_wceil, time_limit_sec=10.0)
        self.assertNotIn("2027-01-04_AM_C", {g.task_id for g in res_wceil_after.gaps})

        # save_printable_html stale guard check
        with tempfile.TemporaryDirectory() as htmp:
            html_out = Path(htmp) / "stale.html"
            state_wceil.unavailabilities.append(make_unavailability("Mia", "2027-01-05", "AM"))
            with self.assertRaises(ValueError):
                save_printable_html(state_wceil, res_wceil_after, html_out)
            self.assertFalse(html_out.exists())
            save_printable_html(state_wceil, res_wceil_after, html_out, allow_stale=True)
            self.assertTrue(html_out.exists())

    # ------------------------------------------------------------------
    # 5. 16:30 Seamless Handoff vs 16:31 Overlap Block
    # ------------------------------------------------------------------
    def test_05_1630_seamless_handoff_vs_1631_overlap_block(self):
        state = create_demo_state()
        l_pm = state.get_clinic("2027-01-04_PM_I")
        k_pm = state.get_clinic("2027-01-04_PM_K")
        self.assertIsNotNone(l_pm)
        self.assertIsNotNone(k_pm)

        # Case A: L PM 14:00-16:30, K PM 16:30-18:00 -> touching boundary, NO overlap
        l_pm.start_time, l_pm.end_time = "14:00", "16:30"
        k_pm.start_time, k_pm.end_time = "16:30", "18:00"
        l_pm.locked_assistants = ["Emily"]
        k_pm.locked_assistants = ["Emily"]

        self.assertFalse(intervals_overlap("14:00", "16:30", "16:30", "18:00"))
        self.assertEqual(validate_locks(state), [])
        self.assertEqual(check_manual_assignment(state, k_pm.id, "Emily"), [])

        res_ok = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(res_ok.conflicts, [])
        self.assertIn("Emily", res_ok.clinic_assignments[l_pm.id])
        self.assertIn("Emily", res_ok.clinic_assignments[k_pm.id])
        emily_shifts = [
            s for s in res_ok.assistant_stats["Emily"].shifts if s["task_id"] == k_pm.id
        ]
        self.assertEqual(len(emily_shifts), 1)
        self.assertIn("16:30 接班", emily_shifts[0]["handoff_note"])

        # Case B: L PM 14:00-16:31, K PM 16:30-18:00 -> 1-min overlap MUST be blocked
        l_pm.end_time = "16:31"
        self.assertTrue(intervals_overlap("14:00", "16:31", "16:30", "18:00"))

        lock_conflicts = validate_locks(state)
        self.assertGreaterEqual(len(lock_conflicts), 2)
        self.assertTrue(any("重疊" in cf.reason and cf.assistant_name == "Emily" for cf in lock_conflicts))

        manual_warns = check_manual_assignment(state, k_pm.id, "Emily")
        self.assertTrue(any("重疊" in w for w in manual_warns))

        res_blk = solve_schedule(state, time_limit_sec=10.0)
        self.assertGreaterEqual(len(res_blk.conflicts), 2)
        in_l = "Emily" in res_blk.clinic_assignments[l_pm.id]
        in_k = "Emily" in res_blk.clinic_assignments[k_pm.id]
        self.assertFalse(in_l and in_k, "Emily must NOT be assigned to both overlapping clinics")

    # ------------------------------------------------------------------
    # 6. Lock Conflict Detection
    # ------------------------------------------------------------------
    def test_06_lock_conflict_detection(self):
        state = create_demo_state()
        target = state.get_clinic("2027-01-04_AM_C")
        self.assertIsNotNone(target)
        target.locked_assistants = ["Aria"]

        leave = make_unavailability("Aria", "2027-01-04", "AM", note="有事請假")
        state.unavailabilities.append(leave)

        conflicts = validate_locks(state)
        self.assertEqual(len(conflicts), 1)
        cf = conflicts[0]
        self.assertEqual(cf.task_id, "2027-01-04_AM_C")
        self.assertEqual(cf.date, "2027-01-04")
        self.assertEqual(cf.period, "AM")
        self.assertIn("C", cf.target_label)
        self.assertEqual(cf.assistant_name, "Aria")
        self.assertEqual(cf.unavailability_id, leave.id)

        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(len(res.conflicts), 1)
        self.assertEqual(res.conflicts[0].assistant_name, "Aria")
        self.assertNotIn("Aria", res.clinic_assignments["2027-01-04_AM_C"])

    # ------------------------------------------------------------------
    # 7. Clinic Editing, K Monday Add-on, K PM 16:30, Lock, Persistence & Reset
    # ------------------------------------------------------------------
    def test_07_editing_persistence_clear_test_leaves_and_reset(self):
        state = create_demo_state()

        # Add K Monday AM clinic on 2027-01-04
        k_mon = add_clinic_session(state, "2027-01-04", "AM", "K", note="週一加診")
        self.assertEqual(k_mon.id, "2027-01-04_AM_K")
        self.assertEqual(len(state.clinics), 136)

        # Lock Zoey on Monday K PM (16:30-18:00) & adjust Friday K PM start time to 15:30
        k_pm = state.get_clinic("2027-01-04_PM_K")
        self.assertEqual((k_pm.start_time, k_pm.end_time), ("16:30", "18:00"))
        k_pm.locked_assistants = ["Zoey"]

        k_fri = state.get_clinic("2027-01-08_PM_K")
        k_fri.start_time = "15:30"
        k_fri.custom_rule = True

        # Add 1 normal leave + Aria/Mia test preset leaves
        normal_leave = make_unavailability("Oreo", "2027-01-07", "PM", is_test_preset=False, note="家事")
        state.unavailabilities.append(normal_leave)
        add_test_preset_aria(state)
        add_test_preset_mia(state)

        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertIn("Zoey", res.clinic_assignments["2027-01-04_PM_K"])
        self.assertGreaterEqual(len(res.clinic_assignments["2027-01-04_AM_K"]), 2)
        state.last_result = res.to_dict()

        # Save to JSON & reload
        with tempfile.TemporaryDirectory() as tmpdir:
            json_path = Path(tmpdir) / "state.json"
            save_state(state, json_path)
            reloaded = load_state(json_path)

        self.assertEqual(len(reloaded.clinics), 136)
        self.assertIsNotNone(reloaded.get_clinic("2027-01-04_AM_K"))
        reloaded_k_pm = reloaded.get_clinic("2027-01-04_PM_K")
        self.assertEqual(reloaded_k_pm.start_time, "16:30")
        self.assertEqual(reloaded_k_pm.locked_assistants, ["Zoey"])
        self.assertEqual(len(reloaded.unavailabilities), 5)
        self.assertIsNotNone(reloaded.last_result)
        restored_res = ScheduleResult.from_dict(reloaded.last_result)
        self.assertEqual(restored_res.total_clinics, 136)

        # describe_modifications summarizes changes clearly
        mods = describe_modifications(reloaded)
        mod_text = "\n".join(mods)
        self.assertIn("新增門診", mod_text)
        self.assertIn("修改單診時間或人力設定", mod_text)
        self.assertIn("已手動鎖定跟診人員", mod_text)
        self.assertIn("測試請假", mod_text)

        # clear_test_leaves removes ONLY test presets, keeping Oreo's normal leave
        removed_cnt = clear_test_leaves(reloaded)
        self.assertEqual(removed_cnt, 4)
        self.assertEqual(len(reloaded.unavailabilities), 1)
        self.assertEqual(reloaded.unavailabilities[0].assistant_name, "Oreo")

        # reset_demo_data restores clean 135-clinic Cycle 1 demo state
        clean = reset_demo_data()
        self.assertEqual(len(clean.clinics), 135)
        self.assertEqual(len(clean.unavailabilities), 0)
        self.assertTrue(all(not c.locked_assistants for c in clean.clinics))
        self.assertTrue(clean.is_demo_data)

    # ------------------------------------------------------------------
    # 8. Retired Duty & Counter Roles Exclusion
    # ------------------------------------------------------------------
    def test_08_duty_and_counter_roles(self):
        from dental_scheduler.models import ACTIVE_ROLE_TYPES, RoleRule

        state = create_demo_state()
        self.assertEqual(ACTIVE_ROLE_TYPES, ())
        self.assertEqual(state.role_rules, {})
        self.assertNotIn("AM_counter", state.role_rules)

        # Even if legacy JSON/state injects counter AND duty rules/locks + duty_counts_as_clinic=True,
        # both roles & duty_counts_as_clinic are cleanly retired/excluded from active solving and lock validation.
        state.role_rules["AM_counter"] = RoleRule(
            role_type="counter", label="櫃台", period="AM", status="enabled",
            required_count=1, allow_concurrent_chairside=False, start_time="09:00", end_time="12:00",
        )
        state.role_rules["AM_duty"] = RoleRule(
            role_type="duty", label="值日生", period="AM", status="enabled",
            required_count=1, allow_concurrent_chairside=True, start_time="09:00", end_time="12:00",
        )
        state.role_locks["2027-01-04_AM_counter"] = ["Aria"]
        state.role_locks["2027-01-04_AM_duty"] = ["Oreo"]
        state.counting_rules["duty_counts_as_clinic"] = True

        c_am = state.get_clinic("2027-01-04_AM_C")
        c_am.locked_assistants = ["Oreo"]

        self.assertEqual(validate_locks(state), [])
        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(res.conflicts, [])
        self.assertEqual(res.role_assignments, {})
        self.assertIn("Oreo", res.clinic_assignments["2027-01-04_AM_C"])
        self.assertFalse(any(s.get("task_type") == "role" for s in res.assistant_stats["Oreo"].shifts))

    # ------------------------------------------------------------------
    # 9. Excel Export Integrity
    # ------------------------------------------------------------------
    def test_09_excel_export_integrity(self):
        state = create_demo_state()
        # Create 1 non-independent gap so Sheet 3 has real gap + backup rows too
        state.get_clinic("2027-01-04_AM_I").cancelled = True
        for a in state.active_assistants():
            if a.is_independent:
                state.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))

        res = solve_schedule(state, time_limit_sec=10.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "schedule_2027_01.xlsx"
            written = export_schedule_to_excel(state, res, xlsx_path)
            self.assertTrue(Path(written).exists())

            wb = load_workbook(written)
            for sheet_name in ("週班表", "週與四週期摘要", "缺口與協調清單", "逐診明細"):
                self.assertIn(sheet_name, wb.sheetnames)

            # Sheet 1: 週班表 -> clinic paper weekly layout (Mon-Sat rows, Dr.K..Dr.P, blank 值日生： & 櫃檯：, zero 櫃台)
            ws_week = wb["週班表"]
            week_vals = [
                str(cell.value)
                for row in ws_week.iter_rows()
                for cell in row
                if cell.value is not None
            ]
            week_texts = "\n".join(week_vals)
            self.assertIn("週日固定休", week_texts)
            self.assertIn("Dr.I", week_texts)
            self.assertIn("值日生：", week_vals)
            self.assertIn("櫃檯：", week_vals)
            self.assertFalse(any(v.startswith("值日生：") and len(v) > len("值日生：") for v in week_vals))
            self.assertFalse(any(v.startswith("櫃檯：") and len(v) > len("櫃檯：") for v in week_vals))
            self.assertNotIn("待確認", week_texts)
            self.assertNotIn("Dr.L", week_texts)
            self.assertNotIn("櫃台", week_texts)

            # Sheet 2: 週與四週期摘要 -> includes weekly & 4-week cycle rows for all assistants
            ws_stats = wb["週與四週期摘要"]
            stats_texts = "\n".join(
                str(cell.value)
                for row in ws_stats.iter_rows()
                for cell in row
                if cell.value is not None
            )
            self.assertIn("Aria", stats_texts)
            self.assertIn("實排", stats_texts)
            self.assertIn("應排", stats_texts)

            # Sheet 3: 缺口與協調清單 -> contains exact gap summary & backup candidates
            ws_gaps = wb["缺口與協調清單"]
            all_gap_text = "\n".join(
                str(cell.value)
                for row in ws_gaps.iter_rows()
                for cell in row
                if cell.value is not None
            )
            self.assertIn("缺 1 位可獨立跟診助理", all_gap_text)
            self.assertIn("Tier 2", all_gap_text)

            # Sheet 4: 逐診明細 -> 135 clinic rows & Dr.I 林依靜 preserved
            ws_det = wb["逐診明細"]
            self.assertEqual(ws_det.cell(3, 1).value, "門診編號")
            det_rows = [
                ws_det.cell(r, 1).value
                for r in range(4, ws_det.max_row + 1)
                if ws_det.cell(r, 1).value
            ]
            self.assertEqual(len(det_rows), 135)
            det_text = "\n".join(
                str(cell.value)
                for row in ws_det.iter_rows()
                for cell in row
                if cell.value is not None
            )
            self.assertIn("Dr.I 林依靜", det_text)
            wb.close()


class TestGUISmokeAndInteractions(unittest.TestCase):
    """Acceptance test 10: Tkinter GUI smoke test & interactive workflows."""

    def _collect_label_texts(self, widget) -> list[str]:
        texts = []
        try:
            txt = widget.cget("text")
            if txt:
                texts.append(str(txt))
        except Exception:
            pass
        for child in widget.winfo_children():
            texts.extend(self._collect_label_texts(child))
        return texts

    def test_10_gui_smoke_and_interactions(self):
        import gc
        import tkinter as tk
        from dental_scheduler.ui.dialogs import (
            ClinicEditorDialog,
            DayClinicsDialog,
            ResetConfirmDialog,
        )
        from dental_scheduler.ui.main_window import DentalSchedulerApp
        from dental_scheduler.ui.theme import FONTS

        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "gui_state.json"
            root = tk.Tk()
            root.withdraw()  # Run off-screen cleanly without stealing focus
            app = None
            sm = None
            app = None
            try:
                app = DentalSchedulerApp(
                    root=root,
                    state_path=state_path,
                    auto_solve_on_empty=False,
                )
                root.update_idletasks()

                # 1) All 4 main tabs exist & render without exception
                self.assertEqual(len(app.notebook.tabs()), 4)
                for tab in (app.calendar_tab, app.schedule_tab, app.gaps_tab, app.settings_tab):
                    app.notebook.select(tab)
                    root.update_idletasks()

                # Switch back to Tab 1 (primary landing tab)
                app.notebook.select(app.calendar_tab)
                root.update_idletasks()

                # Verify Mon-Sat 6-column calendars (all Sundays removed)
                from dental_scheduler.ui.calendar_tab import WEEKDAY_HEADERS
                self.assertEqual(WEEKDAY_HEADERS, ["週一", "週二", "週三", "週四", "週五", "週六"])
                self.assertEqual(len(app.calendar_tab._doctor_cells), 26)
                self.assertEqual(len(app.calendar_tab._leave_cells), 26)
                for sun in ("2027-01-03", "2027-01-10", "2027-01-17", "2027-01-24", "2027-01-31"):
                    self.assertNotIn(sun, app.calendar_tab._doctor_cells)
                    self.assertNotIn(sun, app.calendar_tab._leave_cells)

                # 2) Doctor filter checkboxes toggle overlays immediately
                jan1_cell = app.calendar_tab._doctor_cells["2027-01-01"]
                texts_all = self._collect_label_texts(jan1_cell)
                self.assertTrue(any(t.startswith("K ") for t in texts_all))
                self.assertTrue(any(t.startswith("C ") for t in texts_all))

                app.calendar_tab.set_doctor_filter("K", False)
                root.update_idletasks()
                texts_no_k = self._collect_label_texts(jan1_cell)
                self.assertFalse(any(t.startswith("K ") for t in texts_no_k))
                self.assertTrue(any(t.startswith("C ") for t in texts_no_k))

                app.calendar_tab.set_doctor_filter("K", True)
                root.update_idletasks()
                texts_restored = self._collect_label_texts(jan1_cell)
                self.assertTrue(any(t.startswith("K ") for t in texts_restored))

                # 3) Assistant dropdown + leave date click + Lock Toggle Switch locks editing
                # Also verify clicking assistant leave calendar / lock switch does NOT refresh Top Doctor Calendar
                doc_refresh_calls = []
                orig_render_doc = app.calendar_tab._render_doctor_calendar
                orig_rebuild_doc = app.calendar_tab._rebuild_doctor_filter_bar
                app.calendar_tab._render_doctor_calendar = lambda: (doc_refresh_calls.append("render"), orig_render_doc())[1]
                app.calendar_tab._rebuild_doctor_filter_bar = lambda: (doc_refresh_calls.append("filter"), orig_rebuild_doc())[1]

                app.calendar_tab.select_assistant("Aria")
                root.update_idletasks()
                self.assertIn("Aria", app.calendar_tab.assistant_var.get())
                self.assertFalse(app.state.assistants["Aria"].leave_locked)

                # Click 2027-01-11 while unlocked -> adds leave
                toggled_ok = app.calendar_tab.toggle_leave_date("2027-01-11")
                root.update_idletasks()
                self.assertTrue(toggled_ok)
                self.assertTrue(
                    any(u.assistant_name == "Aria" and u.date == "2027-01-11" for u in app.state.unavailabilities)
                )
                self.assertEqual(doc_refresh_calls, [], "Leave date click must NOT refresh Top Doctor Calendar")
                self.assertTrue(app._other_tabs_dirty)

                # Flip Lock Toggle Switch ON -> blocks further leave date clicks!
                app.calendar_tab.lock_switch.set(True, trigger=True)
                root.update_idletasks()
                self.assertTrue(app.state.assistants["Aria"].leave_locked)
                self.assertIn("🔒", app.calendar_tab.assistant_var.get())
                self.assertEqual(app.calendar_tab.locked_banner.winfo_manager(), "pack")
                self.assertEqual(doc_refresh_calls, [], "Lock switch toggle must NOT refresh Top Doctor Calendar")

                blocked = app.calendar_tab.toggle_leave_date("2027-01-12")
                self.assertFalse(blocked)
                self.assertFalse(
                    any(u.assistant_name == "Aria" and u.date == "2027-01-12" for u in app.state.unavailabilities)
                )

                # Flip Lock Toggle Switch OFF -> allows editing again
                app.calendar_tab.lock_switch.set(False, trigger=True)
                root.update_idletasks()
                self.assertFalse(app.state.assistants["Aria"].leave_locked)
                self.assertEqual(app.calendar_tab.locked_banner.winfo_manager(), "")
                toggled_after_unlock = app.calendar_tab.toggle_leave_date("2027-01-12")
                self.assertTrue(toggled_after_unlock)
                self.assertTrue(
                    any(u.assistant_name == "Aria" and u.date == "2027-01-12" for u in app.state.unavailabilities)
                )
                self.assertEqual(doc_refresh_calls, [])

                # Switching to another tab flushes dirty flag without touching Top Doctor Calendar
                app.notebook.select(app.schedule_tab)
                root.update()
                self.assertFalse(app._other_tabs_dirty)
                self.assertEqual(doc_refresh_calls, [])
                app.notebook.select(app.calendar_tab)
                root.update()

                app.calendar_tab._render_doctor_calendar = orig_render_doc
                app.calendar_tab._rebuild_doctor_filter_bar = orig_rebuild_doc

                # Clear Aria's manual test clicks before running solve + preset re-solve
                app.state.unavailabilities.clear()
                app.refresh_all()

                # 4) Initial solve -> then apply Aria & Mia presets -> re-solve -> verify diff UI updates
                res0 = app.run_solve(show_popup=False)
                root.update_idletasks()
                self.assertEqual(res0.complete_clinics, 135)
                self.assertIn(res0.status, ("OPTIMAL", "FEASIBLE"))
                self.assertTrue(any(tok in app.optimality_badge.cget("text") for tok in ("最佳解", "可行試排")))

                app.calendar_tab._apply_preset_aria()
                app.calendar_tab._apply_preset_mia()
                res1 = app.run_solve(show_popup=False)
                root.update_idletasks()
                self.assertIsNotNone(res1.diff)
                self.assertIn("上次重算", app.diff_status_lbl.cget("text"))

                # Exercise Tab 2 subviews (weekly, assistant, diff)
                app.notebook.select(app.schedule_tab)
                for sub in ("weekly", "assistant", "diff"):
                    app.schedule_tab.show_subview(sub)
                    root.update_idletasks()

                # Exercise Tab 3 with a real conflict & non-independent gap
                app.state.get_clinic("2027-01-04_AM_C").locked_assistants = ["Aria"]
                app.state.get_clinic("2027-01-04_AM_I").cancelled = True
                for a in app.state.active_assistants():
                    if a.is_independent:
                        app.state.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))
                res_gap = app.run_solve(show_popup=False)
                app.notebook.select(app.gaps_tab)
                root.update_idletasks()
                self.assertGreaterEqual(len(res_gap.conflicts), 1)
                self.assertGreaterEqual(len(res_gap.gaps), 1)
                self.assertGreaterEqual(len(app.gaps_tab.conflict_tree.get_children()), 1)
                self.assertGreaterEqual(len(app.gaps_tab.gap_tree.get_children()), 1)

                # Exercise Tab 4 subtabs (doctor rules, assistants, roles)
                app.notebook.select(app.settings_tab)
                for sub_tab in (app.settings_tab.doc_tab, app.settings_tab.asst_tab, app.settings_tab.role_tab):
                    app.settings_tab.sub_nb.select(sub_tab)
                    root.update_idletasks()

                # Exercise dialogs (DayClinicsDialog, ClinicEditorDialog, ResetConfirmDialog)
                day_dlg = DayClinicsDialog(root, "2027-01-31", app.state, app.result, lambda _: None)
                root.update_idletasks()
                day_dlg.destroy()

                k_pm = app.state.get_clinic("2027-01-04_PM_K")
                edit_dlg = ClinicEditorDialog(root, app.state, app.result, lambda _: None, clinic=k_pm)
                root.update_idletasks()
                edit_dlg.destroy()

                reset_dlg = ResetConfirmDialog(root, describe_modifications(app.state), on_confirm=lambda: None)
                root.update_idletasks()
                reset_dlg.destroy()

                # Verify state persistence file was written automatically
                self.assertTrue(state_path.exists())
            finally:
                try:
                    root.update()
                    root.destroy()
                except Exception:
                    pass
                FONTS.clear()
                tk._default_root = None
                app = None
                root = None
                day_dlg = None
                edit_dlg = None
                reset_dlg = None
                jan1_cell = None
                res0 = None
                res1 = None
                res_gap = None
                gc.collect()
                gc.collect()

    def test_11_responsive_hidpi_scaling(self):
        import gc
        import tkinter as tk
        import tkinter.font as tkfont
        from dental_scheduler.ui.main_window import DentalSchedulerApp
        from dental_scheduler.ui.theme import (
            BASE_FONT_SPECS,
            FONTS,
            MAX_FONT_SCALE,
            MIN_FONT_SCALE,
            compute_auto_font_scale,
        )

        # 1) Pure logical viewport scale curve & strict clamping [0.85, 1.20]
        s_tiny = compute_auto_font_scale(640, 480)
        s_720p = compute_auto_font_scale(1280, 720)
        s_768p = compute_auto_font_scale(1366, 768)
        s_960p = compute_auto_font_scale(1600, 960)
        s_1440p = compute_auto_font_scale(2560, 1440)
        s_5k = compute_auto_font_scale(5120, 2880)

        for val in (s_tiny, s_720p, s_768p, s_960p, s_1440p, s_5k):
            self.assertGreaterEqual(val, MIN_FONT_SCALE)
            self.assertLessEqual(val, MAX_FONT_SCALE)
        self.assertLessEqual(s_720p, s_960p)
        self.assertLessEqual(s_960p, s_1440p)
        self.assertEqual(s_720p, 0.88)
        self.assertEqual(s_960p, 1.00)

        # 2) Live app scaling: named tkfont.Font, no double-scaling, zoom modes, ToggleSwitch & auto viewport
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "scale_state.json"
            root = tk.Tk()
            root.withdraw()
            sm = None
            app = None
            try:
                app = DentalSchedulerApp(
                    root=root,
                    state_path=state_path,
                    auto_solve_on_empty=False,
                )
                root.update_idletasks()
                sm = app.scale_manager

                # Initial geometry respects screen bounds
                w, h, _x, _y, min_w, min_h = sm.compute_initial_geometry()
                self.assertLessEqual(w, int(sm.screen_w * 0.92) + 1)
                self.assertLessEqual(h, int(sm.screen_h * 0.90) + 1)
                self.assertLessEqual(min_w, w)
                self.assertLessEqual(min_h, h)

                # Named live tkfont.Font instances registered in FONTS
                for key in ("title", "body", "body_bold", "small", "tiny", "pill", "day_num"):
                    self.assertIn(key, FONTS)
                    self.assertIsInstance(FONTS[key], tkfont.Font)

                # Manual zoom 90% -> 120% updates named font sizes (ONLY by active_font_scale, NOT dpi_ratio)
                # and updates pixel metrics like ToggleSwitch width & Treeview rowheight
                app.set_zoom_mode("0.90")
                root.update_idletasks()
                self.assertAlmostEqual(sm.active_font_scale, 0.90, places=2)
                body_pt_90 = int(FONTS["body"].cget("size"))
                self.assertEqual(body_pt_90, max(7, round(BASE_FONT_SPECS["body"][0] * 0.90)))
                sw_w_90 = int(app.calendar_tab.lock_switch.cget("width"))
                rowh_90 = int(app.style.lookup("Treeview", "rowheight"))

                app.set_zoom_mode("1.20")
                root.update_idletasks()
                self.assertAlmostEqual(sm.active_font_scale, 1.20, places=2)
                body_pt_120 = int(FONTS["body"].cget("size"))
                self.assertEqual(body_pt_120, max(7, round(BASE_FONT_SPECS["body"][0] * 1.20)))
                sw_w_120 = int(app.calendar_tab.lock_switch.cget("width"))
                rowh_120 = int(app.style.lookup("Treeview", "rowheight"))

                self.assertGreater(body_pt_120, body_pt_90)
                self.assertGreater(sw_w_120, sw_w_90)
                self.assertGreater(rowh_120, rowh_90)

                # Fixed manual zoom stays fixed on viewport resize
                changed_while_manual = sm.update_for_viewport(
                    int(1280 * sm.dpi_ratio), int(720 * sm.dpi_ratio)
                )
                self.assertFalse(changed_while_manual)
                self.assertAlmostEqual(sm.active_font_scale, 1.20, places=2)

                # step_zoom respects clamp [0.85, 1.20]
                for _ in range(10):
                    app.step_zoom(0.10)
                self.assertLessEqual(sm.active_font_scale, MAX_FONT_SCALE)
                for _ in range(10):
                    app.step_zoom(-0.10)
                self.assertGreaterEqual(sm.active_font_scale, MIN_FONT_SCALE)

                # Switching back to "auto" adapts cleanly to compact vs spacious physical viewports
                app.set_zoom_mode("auto")
                sm.update_for_viewport(int(1280 * sm.dpi_ratio), int(720 * sm.dpi_ratio), force=True)
                self.assertAlmostEqual(sm.active_font_scale, 0.88, places=2)
                sm.update_for_viewport(int(1600 * sm.dpi_ratio), int(960 * sm.dpi_ratio), force=True)
                self.assertAlmostEqual(sm.active_font_scale, 1.00, places=2)
                sm.update_for_viewport(int(2560 * sm.dpi_ratio), int(1440 * sm.dpi_ratio), force=True)
                self.assertAlmostEqual(sm.active_font_scale, 1.15, places=2)
            finally:
                try:
                    root.update()
                    root.destroy()
                except Exception:
                    pass
                FONTS.clear()
                tk._default_root = None
                sm = None
                app = None
                root = None
                gc.collect()
                gc.collect()


class TestQt6NativeAppAndPrintPreview(unittest.TestCase):
    """Acceptance test 12: PySide6 native Qt 6 app, 1-3+ future months, 3-state lock & A4 print/PDF."""

    def test_12_qt6_native_app_future_months_and_print_preview(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import check_result_freshness, set_doctor_day_shifts, state_path_for_month
        from dental_scheduler.print_sheet import build_weekly_sheet_data, generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog, export_schedule_pdf
        from dental_scheduler.qt_ui.theme import COLORS, build_app_stylesheet

        app = QtWidgets.QApplication.instance()
        if app is None:
            app = QtWidgets.QApplication(sys.argv[:1])
        app.setStyle("Fusion")
        app.setStyleSheet(build_app_stylesheet(1.0))

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()

                # 1) 2 everyday main tabs + 4 admin/settings tabs tucked in ⚙️ 設定
                self.assertEqual(win.tabs.count(), 2)
                self.assertEqual(win.settings_tabs.count(), 4)
                btn_texts = [b.text() for b in win.findChildren(QtWidgets.QPushButton)]
                self.assertFalse(any("還原示範資料" in t for t in btn_texts))
                self.assertFalse(any("一鍵清空" in t for t in btn_texts))
                self.assertEqual(len(win.calendar_tab._doctor_cells), 28)
                self.assertEqual(len(win.calendar_tab._leave_cells), 28)
                self.assertIsNotNone(win.result)
                self.assertEqual(win.result.complete_clinics, 135)

                # 2) Clicking assistant leave dates & 4/4 cycle lock switch must NOT refresh Doctor Calendar
                doc_calls = []
                orig_doc = win.calendar_tab._render_doctor_calendar
                win.calendar_tab._render_doctor_calendar = lambda: (doc_calls.append(1), orig_doc())[1]

                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                for off_d in ("2026-12-28", "2027-01-04", "2027-01-11", "2027-01-18"):
                    self.assertTrue(win.calendar_tab.toggle_leave_date(off_d))
                win.calendar_tab.lock_switch.setChecked(True)
                app.processEvents()
                # Cycle lock blocks further leave edits across the 4-week cycle
                self.assertFalse(win.calendar_tab.toggle_leave_date("2027-01-12"))
                self.assertEqual(doc_calls, [], "Leave/lock actions must NOT refresh Doctor Calendar")
                win.calendar_tab._render_doctor_calendar = orig_doc
                win.calendar_tab.set_calendar_mode("doctor")

                # 3) Batch pre-create 3 future months (2027-02, 2027-03, 2027-04) + blank 2027-05
                created, skipped = win.create_future_months([(2027, 2), (2027, 3), (2027, 4)], copy_weekday_pattern=True)
                self.assertEqual(created, [(2027, 2), (2027, 3), (2027, 4)])
                self.assertEqual(skipped, [])
                self.assertEqual((win.current_year, win.current_month), (2027, 2))
                self.assertTrue(state_path_for_month(state_dir, 2027, 2).exists())
                self.assertTrue(state_path_for_month(state_dir, 2027, 3).exists())
                self.assertTrue(state_path_for_month(state_dir, 2027, 4).exists())
                self.assertGreater(len(win.state.active_clinics()), 80)

                # Mark Dr. K leave on 2027-02-01 and switch to 2027-04 & back to 2027-02
                set_doctor_day_shifts(win.state, "K", "2027-02-01", set())
                self.assertFalse(any(c.doctor_code == "K" and c.date == "2027-02-01" and not c.cancelled for c in win.state.clinics))
                res_feb = win.run_solve(show_popup=False, wait_timeout_ms=45000)
                self.assertIsNotNone(res_feb)
                self.assertIn(res_feb.status, ("OPTIMAL", "FEASIBLE"))
                # Feb 2027 includes cumulative Lunar New Year holiday credits, so fewer total clinics are required
                self.assertGreaterEqual(res_feb.complete_clinics, 100)

                win.switch_month(2027, 4)
                self.assertEqual((win.current_year, win.current_month), (2027, 4))
                win.switch_month(2027, 1)
                self.assertEqual((win.current_year, win.current_month), (2027, 1))
                self.assertEqual(len(win.state.active_clinics()), 135)
                res_jan2 = win.run_solve(show_popup=False, wait_timeout_ms=45000)
                self.assertIsNotNone(
                    res_jan2,
                    f"run_solve returned None (is_solving={win._is_solving}, err={win._last_async_error})",
                )
                self.assertEqual(
                    check_result_freshness(
                        win.state, win.result, adjacent_states=win._adjacent_month_states()
                    )[0],
                    "fresh",
                )

                # 4) Weekly print data, HTML, native PrintPreviewDialog, and A4 PDF export
                wdata = build_weekly_sheet_data(win.state, win.result, 2)
                self.assertEqual(len(wdata["days"]), 6)
                self.assertIn("weekly_assistant_summary", wdata)
                html_str = generate_printable_html(win.state, win.result, week_indices=[2])
                self.assertIn("Dr.K", html_str)
                self.assertIn("Dr.I", html_str)
                self.assertIn("值日生：", html_str)
                self.assertIn('<span class="role-lbl">值日生：</span></td>', html_str)
                self.assertIn('<span class="role-lbl">櫃檯：</span></td>', html_str)
                self.assertNotIn("櫃台", html_str)

                adj_states = win._adjacent_month_states()
                dlg = PrintPreviewDialog(win, win.state, win.result, adjacent_states=adj_states)
                app.processEvents()
                dlg.close()

                pdf_path = Path(tmpdir) / "week2_roster.pdf"
                out_pdf = export_schedule_pdf(
                    win.state, win.result, str(pdf_path), week_indices=[2], adjacent_states=adj_states
                )
                self.assertTrue(Path(out_pdf).exists())
                self.assertTrue(Path(out_pdf).read_bytes().startswith(b"%PDF-"))
            finally:
                if win._is_solving:
                    win._cancel_solve_event.set()
                    win.wait_for_solve(timeout_ms=10000)
                win.close()
                app.processEvents()


class TestAuditRegressionSuite(unittest.TestCase):
    """Acceptance tests 13-19: Codex audit fixes & confirmed clinic scope."""

    def test_13_corrupt_state_file_not_overwritten(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            corrupt_path = state_dir / "state.json"
            corrupt_raw = "{broken json content!!!"
            corrupt_path.write_text(corrupt_raw, encoding="utf-8")

            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                # Original corrupt file MUST remain untouched on disk
                self.assertEqual(corrupt_path.read_text(encoding="utf-8"), corrupt_raw)
                self.assertFalse(win.error_banner.isHidden())
                self.assertFalse(win.save_current_state())
                self.assertEqual(corrupt_path.read_text(encoding="utf-8"), corrupt_raw)

                # Explicit backup & rebuild preserves .bak and restores valid state
                win._backup_and_rebuild_current_month()
                baks = list(state_dir.glob("state.corrupt.*.bak"))
                self.assertEqual(len(baks), 1)
                self.assertEqual(baks[0].read_text(encoding="utf-8"), corrupt_raw)
                self.assertTrue(win.error_banner.isHidden())
            finally:
                win.close()

    def test_14_stale_result_blocked_from_export_after_leave_edit(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                self.assertIsNotNone(win.result)
                self.assertFalse(win.is_result_stale())

                # Find a date Aria is actually assigned and toggle leave on that date
                assigned_date = next(
                    s["date"] for s in win.result.assistant_stats["Aria"].shifts if s["task_type"] == "clinic"
                )
                win.calendar_tab.select_assistant("Aria")
                self.assertTrue(win.calendar_tab.toggle_leave_date(assigned_date))
                app.processEvents()

                # UI must immediately flag stale and refuse stale Excel export
                self.assertTrue(win.is_result_stale())
                self.assertIn("尚未重算", win.optimality_badge.text())

                out_xlsx = Path(tmpdir) / "should_not_exist.xlsx"
                with self.assertRaises(ValueError):
                    export_schedule_to_excel(win.state, win.result, out_xlsx)
                self.assertIsNone(win.export_excel(filepath=str(out_xlsx)))
                self.assertFalse(out_xlsx.exists())

                # Re-solve clears stale state and allows export
                win.run_solve(show_popup=False)
                self.assertFalse(win.is_result_stale())
                written = win.export_excel(filepath=str(out_xlsx))
                self.assertIsNotNone(written)
                self.assertTrue(out_xlsx.exists())
            finally:
                win.close()

    def test_15_six_week_month_2027_05_solve_and_export(self):
        from dental_scheduler.models import create_month_state_from_template, add_clinic_session
        base = create_demo_state()
        may_state = create_month_state_from_template(base, 2027, 5, copy_weekday_pattern=False)
        # 2027-05-31 is Monday of Week 6
        add_clinic_session(may_state, "2027-05-31", "AM", "K", "09:00", "12:00")
        add_clinic_session(may_state, "2027-05-31", "PM", "K", "14:00", "17:00")

        # Set tight weekly cap (4h) -> only 1 of the 2 Week-6 clinics can be given to Aria
        for a in may_state.active_assistants():
            a.weekly_max_hours = 4.0

        res = solve_schedule(may_state, time_limit_sec=10.0)
        self.assertIn("6", res.assistant_stats["Aria"].weekly_clinics)
        self.assertIn("6", res.assistant_stats["Aria"].weekly_hours)
        for st in res.assistant_stats.values():
            self.assertLessEqual(st.weekly_hours.get("6", 0.0), 4.0 + 1e-6)

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "may_2027.xlsx"
            written = export_schedule_to_excel(may_state, res, xlsx_path)
            wb = load_workbook(written)
            ws_stats = wb["週與四週期摘要"]
            all_txt = "\n".join(
                str(cell.value)
                for row in ws_stats.iter_rows()
                for cell in row
                if cell.value is not None
            )
            self.assertIn("Aria", all_txt)
            self.assertIn("2027-05-30", all_txt)
            wb.close()

    def test_16_concurrent_duty_union_hours_cap(self):
        from dental_scheduler.models import AppState, Assistant, DoctorRule, ClinicSession, RoleRule, add_clinic_session
        # 1) Legacy AM_duty rule/lock is excluded from active solving (reserved for non-chairside write-in only)
        # 2) Same-day clinics enforce daily hours cap cleanly (1h + 2.5h = 3.5h > 3.0h -> 2nd clinic blocked at 3h, allowed at 9h -> 3.5h)
        state = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "K": DoctorRule(code="K", name="K 醫師", color="#018B00", min_staff=1, desired_staff=1, min_independent=1),
                "I": DoctorRule(code="I", name="I 醫師", color="#7E22CE", min_staff=1, desired_staff=1, min_independent=1),
            },
            clinics=[
                ClinicSession(
                    id="2027-01-04_AM_K",
                    date="2027-01-04",
                    period="AM",
                    doctor_code="K",
                    start_time="09:00",
                    end_time="10:00",
                    min_staff=1,
                    desired_staff=1,
                    min_independent=1,
                    locked_assistants=["Aria"],
                ),
                ClinicSession(
                    id="2027-01-04_PM_I",
                    date="2027-01-04",
                    period="PM",
                    doctor_code="I",
                    start_time="14:00",
                    end_time="16:30",
                    min_staff=1,
                    desired_staff=1,
                    min_independent=1,
                ),
            ],
            role_rules={
                "AM_duty": RoleRule(
                    role_type="duty",
                    label="值日生",
                    period="AM",
                    status="enabled",
                    required_count=1,
                    allow_concurrent_chairside=True,
                    start_time="09:00",
                    end_time="18:00",
                )
            },
            assistants={
                "Aria": Assistant(
                    name="Aria",
                    active=True,
                    qualified_doctors=["K", "I"],
                    is_independent=True,
                    daily_max_hours=3.0,
                    weekly_max_hours=40.0,
                )
            },
        )
        companion = add_clinic_session(state, "2027-01-04", "AM", "I", "10:00", "11:00")
        res = solve_schedule(state, time_limit_sec=5.0)
        # Daily cap 3h must prevent assigning 2.5h PM clinic alongside 1h AM clinic, and retired duty is empty
        self.assertEqual(res.clinic_assignments["2027-01-04_AM_K"], ["Aria"])
        self.assertEqual(res.clinic_assignments["2027-01-04_PM_I"], [])
        self.assertEqual(res.role_assignments, {})

        # Raise daily cap to 9h -> both clinics assigned, total = 3.5h
        companion.cancelled = True
        state.assistants["Aria"].daily_max_hours = 9.0
        res9 = solve_schedule(state, time_limit_sec=5.0)
        self.assertEqual(res9.clinic_assignments["2027-01-04_AM_K"], ["Aria"])
        self.assertEqual(res9.clinic_assignments["2027-01-04_PM_I"], ["Aria"])
        self.assertEqual(res9.role_assignments, {})
        self.assertAlmostEqual(res9.assistant_stats["Aria"].total_hours, 3.5, places=2)
        self.assertAlmostEqual(res9.assistant_stats["Aria"].max_daily_hours_worked, 3.5, places=2)

    def test_17_clinic_completeness_priority_over_roles_and_counter_excluded(self):
        from dental_scheduler.models import AppState, Assistant, DoctorRule, ClinicSession, RoleRule
        # Both retired counter AND retired duty roles are ignored -> 2/2 clinics complete, role_assignments == {}
        state = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="K 醫師", color="#018B00", min_staff=1, desired_staff=1, min_independent=1)},
            clinics=[
                ClinicSession(
                    id="2027-01-04_AM_K",
                    date="2027-01-04",
                    period="AM",
                    doctor_code="K",
                    start_time="09:00",
                    end_time="12:00",
                    min_staff=1,
                    desired_staff=1,
                    min_independent=1,
                ),
                ClinicSession(
                    id="2027-01-04_PM_K",
                    date="2027-01-04",
                    period="PM",
                    doctor_code="K",
                    start_time="14:00",
                    end_time="17:00",
                    min_staff=1,
                    desired_staff=1,
                    min_independent=1,
                ),
            ],
            role_rules={
                "AM_duty": RoleRule(
                    role_type="duty", label="值日生", period="AM", status="enabled",
                    required_count=1, allow_concurrent_chairside=False, start_time="09:00", end_time="10:00",
                ),
                "PM_duty": RoleRule(
                    role_type="duty", label="值日生", period="PM", status="enabled",
                    required_count=1, allow_concurrent_chairside=False, start_time="14:00", end_time="15:00",
                ),
                "AM_counter": RoleRule(
                    role_type="counter", label="櫃台", period="AM", status="enabled",
                    required_count=1, allow_concurrent_chairside=False, start_time="09:00", end_time="12:00",
                ),
            },
            assistants={
                "Aria": Assistant(
                    name="Aria", active=True, qualified_doctors=["K"],
                    is_independent=True, can_duty=True, can_counter=True,
                    daily_max_hours=9.0, weekly_max_hours=40.0,
                )
            },
        )
        res = solve_schedule(state, time_limit_sec=5.0)
        self.assertEqual(res.complete_clinics, 2)
        self.assertEqual(res.role_assignments, {})

    def test_18_backup_candidate_relax_hours_buttons_e2e(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # Force a weekly-hour shortage on Aria (other independent assistants on AM leave)
                win.state.get_clinic("2027-01-04_AM_I").cancelled = True
                win.state.get_clinic("2027-01-04_PM_K").locked_assistants = ["Aria"]
                win.state.get_clinic("2027-01-04_EVE_K").locked_assistants = ["Aria"]
                for a in win.state.active_assistants():
                    if a.is_independent:
                        if a.name == "Aria":
                            a.weekly_max_hours = 5.0
                        else:
                            win.state.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))

                res1 = win.run_solve(show_popup=False)
                gap = {g.task_id: g for g in res1.gaps}["2027-01-04_AM_C"]
                rw_cand = next(c for c in gap.candidates if c.assistant_name == "Aria" and c.action_type == "relax_weekly_hours")

                # Click-through via _apply_candidate_action MUST update Aria.weekly_max_hours and re-solve
                ok = win._apply_candidate_action(rw_cand.action_type, rw_cand.action_payload)
                self.assertTrue(ok)
                self.assertGreater(win.state.assistants["Aria"].weekly_max_hours, 5.0)
                self.assertNotIn("2027-01-04_AM_C", {g.task_id for g in win.result.gaps})
            finally:
                win.close()

    def test_19_async_qthread_solve_nonblocking_and_month_isolation(self):
        import sys
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.models import state_path_for_month
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.create_future_months([(2027, 2)], copy_weekday_pattern=True)
                win.switch_month(2027, 1)

                ticks = []
                timer = QtCore.QTimer()
                timer.timeout.connect(lambda: ticks.append(1))
                timer.start(20)

                started = win.start_solve_async(time_limit_sec=10.0, show_popup=False)
                self.assertTrue(started)
                # Switch to 2027-02 while 2027-01 is solving in the background!
                win.switch_month(2027, 2)
                self.assertEqual((win.current_year, win.current_month), (2027, 2))
                self.assertIsNone(win.result)

                win.wait_for_solve(timeout_ms=20000)
                timer.stop()

                # Main GUI event loop ticked during background solve & 2027-02 stayed clean!
                self.assertGreater(len(ticks), 0, "QTimer should fire while background solve runs")
                self.assertEqual((win.current_year, win.current_month), (2027, 2))
                self.assertIsNone(win.result, "2027-01 async result must NOT overwrite 2027-02 UI")

                jan_reloaded = load_state(str(state_path_for_month(state_dir, 2027, 1)))
                self.assertIsNotNone(jan_reloaded.last_result)
                self.assertEqual(jan_reloaded.last_result["complete_clinics"], 135)
            finally:
                win.close()

    def test_20_add_doctor_and_active_toggle(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import BACKUP_DOCTOR_COLORS, add_doctor_rule, set_doctor_day_shifts
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Auto-assigned non-duplicate colors: first 3 use BACKUP_DOCTOR_COLORS, 4th is unique random
        st_colors = create_demo_state()
        c1 = add_doctor_rule(st_colors, "W", "王大明").color
        c2 = add_doctor_rule(st_colors, "D", "陳小華").color
        c3 = add_doctor_rule(st_colors, "H", "黃醫師").color
        c4 = add_doctor_rule(st_colors, "Z", "周醫師").color
        self.assertEqual([c1, c2, c3], BACKUP_DOCTOR_COLORS)
        all_cols = {r.color.upper() for r in st_colors.doctor_rules.values()}
        self.assertEqual(len(all_cols), 10)
        self.assertNotIn(c4.upper(), {c1.upper(), c2.upper(), c3.upper()})

        # 2) Full GUI + Solver + Print + Toggle flow
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                # Add doctor W (active=True) and stamp 2 clinics on 2027-01-05
                rule_w = add_doctor_rule(win.state, "W", "王大明", active=True, grant_all_assistants=True)
                self.assertIn("W", win.state.active_doctor_codes())
                self.assertIn("W", win.state.assistants["Aria"].qualified_doctors)
                set_doctor_day_shifts(win.state, "W", "2027-01-05", {"AM", "PM"})

                win.doctor_maint_tab._selected_doctor = "W"
                win.doctor_maint_tab.edit_lock_switch.setChecked(False)
                win.doctor_maint_tab.refresh()
                self.assertIn("W", win.doctor_maint_tab._doc_btns)
                self.assertTrue(win.doctor_maint_tab.doc_active_switch.isChecked())

                res_on = win.run_solve(show_popup=False)
                self.assertEqual(res_on.total_clinics, 137)
                self.assertIn("2027-01-05_AM_W", res_on.clinic_assignments)
                self.assertIn("Dr.W", generate_printable_html(win.state, res_on, week_indices=[2]))

                # Toggle OFF -> W's clinics are preserved in state.clinics, but excluded from active_clinics & solver!
                win.doctor_maint_tab.doc_active_switch.setChecked(False)
                app.processEvents()
                self.assertFalse(rule_w.active)
                self.assertNotIn("W", win.state.active_doctor_codes())
                self.assertTrue(any(c.doctor_code == "W" for c in win.state.clinics))
                self.assertEqual(len(win.state.active_clinics()), 135)
                self.assertTrue(win.is_result_stale())

                res_off = win.run_solve(show_popup=False)
                self.assertEqual(res_off.total_clinics, 135)
                self.assertNotIn("2027-01-05_AM_W", res_off.clinic_assignments)
                self.assertNotIn("Dr.W", generate_printable_html(win.state, res_off, week_indices=[2]))

                # Toggle back ON -> preserved clinics participate in scheduling again!
                win.doctor_maint_tab.doc_active_switch.setChecked(True)
                app.processEvents()
                self.assertTrue(rule_w.active)
                self.assertEqual(len(win.state.active_clinics()), 137)
                res_back = win.run_solve(show_popup=False)
                self.assertEqual(res_back.total_clinics, 137)
            finally:
                win.close()

    def test_21_doctor_maint_single_weekday_radio(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import add_doctor_rule
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                add_doctor_rule(win.state, "W", "王大明", active=True)
                win.doctor_maint_tab._selected_doctor = "W"
                win.doctor_maint_tab._selected_stamp = "AM"
                win.doctor_maint_tab.refresh()

                # Redundant batch-apply weekday controls & orange column highlight are hidden
                self.assertTrue(win.doctor_maint_tab.batch_btn.isHidden())
                self.assertTrue(win.doctor_maint_tab._weekday_selector_widget.isHidden())
                self.assertTrue(win.doctor_maint_tab._batch_section_lbl.isHidden())
                self.assertTrue(win.doctor_maint_tab._weekday_radios[0].isChecked())
                self.assertNotIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-04"].styleSheet())
                self.assertNotIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-05"].styleSheet())

                win.doctor_maint_tab._weekday_radios[1].setChecked(True)
                app.processEvents()
                self.assertFalse(win.doctor_maint_tab._weekday_radios[0].isChecked())
                self.assertTrue(win.doctor_maint_tab._weekday_radios[1].isChecked())
                self.assertEqual(win.doctor_maint_tab.weekday_group.checkedId(), 1)
                self.assertNotIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-04"].styleSheet())
                self.assertNotIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-05"].styleSheet())
                self.assertIn("週二", win.doctor_maint_tab.batch_btn.text())

                # Locked by default -> stamp / batch apply blocked until lock switch turned OFF
                self.assertTrue(win.doctor_maint_tab.edit_lock_switch.isChecked())
                win.doctor_maint_tab._stamp_date("2027-01-06")
                self.assertEqual([c for c in win.state.clinics if c.doctor_code == "W"], [])

                win.doctor_maint_tab.edit_lock_switch.setChecked(False)
                app.processEvents()
                win.doctor_maint_tab._batch_apply_weekdays()
                w_clinics = [c for c in win.state.clinics if c.doctor_code == "W" and not c.cancelled]
                self.assertGreater(len(w_clinics), 0)
                import datetime as dt
                self.assertTrue(all(dt.date.fromisoformat(c.date).weekday() == 1 for c in w_clinics))

                # Click once on an open Wednesday (2027-01-06) -> turns ON; click again -> toggles OFF (休診)!
                win.doctor_maint_tab._stamp_date("2027-01-06")
                self.assertTrue(any(c.doctor_code == "W" and c.date == "2027-01-06" and not c.cancelled for c in win.state.clinics))
                win.doctor_maint_tab._stamp_date("2027-01-06")
                self.assertFalse(any(c.doctor_code == "W" and c.date == "2027-01-06" and not c.cancelled for c in win.state.clinics))
                self.assertEqual(win.doctor_maint_tab._cell_labels["2027-01-06"][1].text(), "/")
            finally:
                win.close()

    def test_22_departed_doctor_delete_and_assistant_archive(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.history import load_year_history
        from dental_scheduler.models import add_doctor_rule, set_doctor_day_shifts
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                # Add temporary doctor W + delete directly
                add_doctor_rule(win.state, "W", "王大明")
                set_doctor_day_shifts(win.state, "W", "2027-01-05", {"AM"})
                self.assertIn("W", win.state.doctor_rules)
                self.assertTrue(win.settings_tab.delete_doctor("W", confirm=False))
                self.assertNotIn("W", win.state.doctor_rules)
                self.assertFalse(any(c.doctor_code == "W" for c in win.state.clinics))

                # Give Tina a leave, then hide/archive Tina -> excluded from active lists & solver, kept in history!
                win.state.unavailabilities.append(make_unavailability("Tina", "2027-01-06", "ALL_DAY", note="離職前請假"))
                self.assertTrue(win.settings_tab.archive_assistant("Tina", True, confirm=False))
                self.assertTrue(win.state.assistants["Tina"].archived)
                self.assertNotIn("Tina", [a.name for a in win.state.active_assistants()])
                self.assertNotIn("Tina", [a.name for a in win.state.visible_assistants()])

                # Re-solve: Tina gets 0 new clinics, yet appears in history as 已離職(隱藏) with her leave record
                res = win.run_solve(show_popup=False)
                self.assertEqual(res.assistant_stats["Tina"].total_clinics, 0)
                _months, annual = load_year_history(state_dir, 2027)
                tina_row = next(r for r in annual if r.name == "Tina")
                self.assertEqual(tina_row.status_label, "已離職(隱藏)")
                self.assertEqual(tina_row.leave_days, 1)

                # Restore Tina -> returns to active/visible list
                self.assertTrue(win.settings_tab.archive_assistant("Tina", False, confirm=False))
                self.assertFalse(win.state.assistants["Tina"].archived)
                self.assertIn("Tina", [a.name for a in win.state.active_assistants()])
            finally:
                win.close()

    def test_23_history_auto_finalize_lock_and_annual_review(self):
        import datetime as dt
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.history import export_annual_stats_to_excel, load_year_history
        from dental_scheduler.models import auto_finalize_past_months, save_state, state_path_for_month
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)

            # 1) Create an older month (2026-11) and verify auto_finalize_past_months skips unsolved/non-formal
            #    past months and ONLY locks verified full-month formal past months!
            from dental_scheduler.models import create_month_state_from_template
            past_st = create_month_state_from_template(create_demo_state(), 2026, 11, copy_weekday_pattern=True)
            past_st.finalized = False
            save_state(past_st, str(state_path_for_month(state_dir, 2026, 11)))

            newly_locked_unsolved = auto_finalize_past_months(state_dir, today=dt.date(2027, 1, 10))
            self.assertNotIn((2026, 11), newly_locked_unsolved)
            self.assertFalse(load_state(str(state_path_for_month(state_dir, 2026, 11))).finalized)

            _prepare_formal_ready_month(past_st)
            r_past = solve_schedule(past_st, time_limit_sec=10.0, solve_mode="formal")
            self.assertTrue(r_past.formal_passed, r_past.formal_status_message)
            past_st.last_result = r_past.to_dict()
            save_state(past_st, str(state_path_for_month(state_dir, 2026, 11)))

            newly_locked = auto_finalize_past_months(state_dir, today=dt.date(2027, 1, 10))
            self.assertIn((2026, 11), newly_locked)
            self.assertTrue(load_state(str(state_path_for_month(state_dir, 2026, 11))).finalized)

            # 2) Solve Jan 2027 formally, add leave, finalize & advance to Feb 2027, solve Feb 2027 formally
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                win.calendar_tab.select_assistant("Aria")
                self.assertTrue(win.calendar_tab.toggle_leave_date("2027-01-11"))
                _prepare_formal_ready_month(win.state)
                win.save_current_state()
                res_jan = win.run_solve(show_popup=False, solve_mode="formal")
                self.assertIsNotNone(res_jan)
                self.assertTrue(res_jan.formal_passed, res_jan.formal_status_message)

                ny, nm = win.finalize_current_and_advance_next_month(copy_weekday_pattern=True, confirm=False)
                self.assertEqual((ny, nm), (2027, 2))
                self.assertFalse(win.state.finalized)
                _prepare_formal_ready_month(win.state)
                win.save_current_state()
                res_feb = win.run_solve(show_popup=False, solve_mode="formal")
                self.assertIsNotNone(res_feb)
                self.assertTrue(res_feb.formal_passed, res_feb.formal_status_message)

                # Switch back to finalized Jan 2027 -> locked banner visible, edits & re-solve blocked!
                win.switch_month(2027, 1)
                app.processEvents()
                self.assertTrue(win.state.finalized)
                self.assertFalse(win.finalized_banner.isHidden())
                self.assertFalse(win.btn_solve.isEnabled())
                self.assertFalse(win.calendar_tab.toggle_leave_date("2027-01-12"))
                self.assertFalse(win.start_solve_async(show_popup=False))

                # 3) HistoryTab & annual aggregation across Jan + Feb 2027
                win.history_tab.refresh()
                months, annual = load_year_history(state_dir, 2027)
                self.assertEqual([m.month for m in months], [1, 2])
                self.assertTrue(months[0].finalized)
                self.assertFalse(months[1].finalized)

                aria_row = next(r for r in annual if r.name == "Aria")
                self.assertEqual(aria_row.months_worked, 2)
                self.assertGreater(aria_row.total_clinics, 0)
                self.assertGreaterEqual(aria_row.leave_days, 1)

                out_xlsx = Path(tmpdir) / "annual_2027.xlsx"
                written = export_annual_stats_to_excel(2027, months, annual, out_xlsx)
                wb = load_workbook(written)
                self.assertEqual(wb.sheetnames, ["年度考核總表", "逐月診數與請假", "全年請假明細"])
            finally:
                win.close()

    def test_24_hard_weekly_clinic_cap_and_fairness(self):
        # 1) Hard weekly clinic cap: Aria capped at 2 clinics/week in Week 2 -> strictly <= 2
        st_cap = create_demo_state()
        st_cap.assistants["Aria"].weekly_target_clinics = 2
        res_cap = solve_schedule(st_cap, time_limit_sec=10.0)
        for w_str, cnt in res_cap.assistant_stats["Aria"].weekly_clinics.items():
            self.assertLessEqual(cnt, 2, f"Aria exceeded hard cap 2 in W{w_str}: {cnt}")

        # 2) Full 135-clinic fairness check: <= 12 clinics/week per assistant & balanced load
        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=10.0)
        self.assertEqual(res.complete_clinics, 135)
        self.assertLess(res.solve_time_sec, 10.0)

        totals_12 = []
        totals_10 = []
        for a in st.active_assistants():
            ast = res.assistant_stats[a.name]
            if int(a.weekly_target_clinics) <= 10:
                totals_10.append(ast.total_clinics)
            else:
                totals_12.append(ast.total_clinics)
            for w_str, cnt in ast.weekly_clinics.items():
                self.assertLessEqual(cnt, int(a.weekly_target_clinics), f"{a.name} exceeded cap in W{w_str}: {cnt}")
            self.assertLessEqual(ast.total_hours, 120.0)

        self.assertLessEqual(max(totals_12) - min(totals_12), 4, f"12-clinic tier imbalanced: {totals_12}")
        self.assertLessEqual(max(totals_10) - min(totals_10), 3, f"10-clinic tier imbalanced: {totals_10}")
        self.assertLess(max(totals_10), min(totals_12), f"Proportional 10 vs 12 violated: {totals_10} vs {totals_12}")

    def test_25_monthly_over_under_balance_and_next_month_carryover(self):
        from dental_scheduler.models import create_month_state_from_template

        # 1) Give Aria (12-clinic regular assistant) 3 weeks leave in Jan 2027 (2027-01-01..24) -> works noticeably fewer clinics than peers
        jan = create_demo_state()
        for day in range(1, 25):
            jan.unavailabilities.append(make_unavailability("Aria", f"2027-01-{day:02d}", "ALL_DAY"))

        jan_res = solve_schedule(jan, time_limit_sec=10.0)
        jan.last_result = jan_res.to_dict()

        aria_st = jan_res.assistant_stats["Aria"]
        self.assertLess(aria_st.delta_clinics_vs_avg, -0.5)
        self.assertIn("少上", aria_st.next_month_note)
        self.assertIn("下月可補排", aria_st.next_month_note)

        over_assts = [
            st for a in jan.active_assistants()
            if (st := jan_res.assistant_stats[a.name]).delta_clinics_vs_avg >= 0.5
        ]
        self.assertGreater(len(over_assts), 0)
        self.assertIn("多上", over_assts[0].next_month_note)

        # Verify Excel Sheet 2 includes weekly & cycle quota summary columns
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "jan_balance.xlsx"
            written = export_schedule_to_excel(jan, jan_res, xlsx_path)
            wb = load_workbook(written)
            ws_stats = wb["週與四週期摘要"]
            sheet_txt = "\n".join(
                str(cell.value)
                for row in ws_stats.iter_rows()
                for cell in row
                if cell.value is not None
            )
            self.assertIn("Aria", sheet_txt)
            self.assertIn("差額", sheet_txt)
            wb.close()

        # 2) Create Mar 2027 (holiday-free) carrying over Jan 2027 balance -> Aria gets negative carryover and >= over_peer clinics
        mar = create_month_state_from_template(jan, 2027, 3, copy_weekday_pattern=True)
        self.assertLess(mar.carryover_balance.get("Aria", 0.0), -0.5)
        mar_res = solve_schedule(mar, time_limit_sec=10.0)
        mar_aria = mar_res.assistant_stats["Aria"].total_clinics
        mar_over_peer = mar_res.assistant_stats[over_assts[0].name].total_clinics
        self.assertGreater(mar_aria, mar_over_peer)

    def test_26_dr_l_k_1630_handoff_and_minimal_headroom(self):
        import datetime as dt
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import find_overtime_standby_candidates

        state = create_demo_state()
        # Verify Dr. I PM = 14:00-16:30, Dr. K Mon/Tue/Thu PM = 16:30-18:00, Fri/Sat PM = 14:00-17:00
        l_pms = [c for c in state.clinics if c.doctor_code == "I" and c.period == "PM"]
        k_pms = [c for c in state.clinics if c.doctor_code == "K" and c.period == "PM"]
        self.assertGreater(len(l_pms), 0)
        self.assertGreater(len(k_pms), 0)
        for c in l_pms:
            self.assertEqual((c.start_time, c.end_time), ("14:00", "16:30"))
        for c in k_pms:
            wd = dt.date.fromisoformat(c.date).weekday()
            if wd in (0, 1, 3):
                self.assertEqual((c.start_time, c.end_time), ("16:30", "18:00"))
            else:
                self.assertEqual((c.start_time, c.end_time), ("14:00", "17:00"))

        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(res.optimization_mode_label, "最佳化（最少人力）")
        self.assertGreater(res.avg_clinics_per_assistant, 0.0)
        self.assertGreater(res.avg_hours_per_assistant, 0.0)
        self.assertGreater(res.total_addable_clinics, 0)
        self.assertGreater(res.recommended_min_assistants, 0)
        self.assertTrue(bool(res.surplus_assessment))

        for a in state.active_assistants():
            ast = res.assistant_stats[a.name]
            self.assertGreaterEqual(ast.total_addable_clinics, 0)
            self.assertEqual(ast.total_addable_clinics, sum(ast.weekly_addable_clinics.values()))

        # Tuesday AM Dr. C overtime standby query must identify available assistants
        ot_rows = find_overtime_standby_candidates(state, res, "2027-01-05", period="AM", doctor_code="C")
        avail_names = [r["name"] for r in ot_rows if r["can_take_now"]]
        self.assertGreater(len(avail_names), 0)
        for r in ot_rows:
            if r["can_take_now"]:
                self.assertLess(r["week_clinics"], r["week_clinics_limit"])

        # GUI verification: Tab 3 headroom columns + Tab 4 overtime simulator + Excel headroom columns
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                win.schedule_tab.refresh()
                hdrs = [
                    win.schedule_tab.asst_table.horizontalHeaderItem(i).text()
                    for i in range(win.schedule_tab.asst_table.columnCount())
                ]
                self.assertIn("本週期實排診數", hdrs)
                self.assertIn("各週（週日–週六）診數／應排", hdrs)

                win.gaps_tab.refresh()
                win.gaps_tab.show_subview(1)
                self.assertEqual(win.gaps_tab.ot_table.rowCount(), len(win.state.active_assistants()))
                self.assertIn("最佳化", win.gaps_tab.overtime_summary_lbl.text())

                xlsx_path = Path(tmpdir) / "headroom.xlsx"
                written = export_schedule_to_excel(win.state, win.result, xlsx_path)
                wb = load_workbook(written)
                ws_stats = wb["週與四週期摘要"]
                s_headers = [ws_stats.cell(row=4, column=c).value for c in range(1, ws_stats.max_column + 1)]
                self.assertIn("實排", s_headers)
                self.assertIn("應排", s_headers)
                wb.close()
            finally:
                win.close()

    def test_27_national_holiday_week_10_clinic_cap_and_red_calendars(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DoctorRule, add_clinic_session
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Solver cap test: Oct 2027 Sun-Sat week 2027-10-10..10-16 has holiday 2027-10-10 (國慶日) -> cap 10;
        #    Sun-Sat week 2027-10-17..10-23 has NO holiday -> cap 12.
        st = AppState(
            year=2027,
            month=10,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "K": DoctorRule(code="K", name="K 醫師", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)
            },
            assistants={
                "Aria": Assistant(
                    name="Aria", active=True, qualified_doctors=["K"], is_independent=True,
                    weekly_target_clinics=12, daily_max_hours=9.0, weekly_max_hours=40.0,
                )
            },
            holiday_dates={"2027-10-10": "國慶日"},
            holiday_weekly_clinic_cap=10,
        )
        # Pack 14 clinics into Sun-Sat week 2027-10-10 (Oct 11..15) and 14 clinics into 2027-10-17 (Oct 18..22)
        for day in (11, 12, 13, 14, 15):
            for p, (s_t, e_t) in [("AM", ("09:00", "11:00")), ("PM", ("14:00", "16:00")), ("EVE", ("18:00", "20:00"))]:
                add_clinic_session(st, f"2027-10-{day:02d}", p, "K", s_t, e_t)
        for day in (18, 19, 20, 21, 22):
            for p, (s_t, e_t) in [("AM", ("09:00", "11:00")), ("PM", ("14:00", "16:00")), ("EVE", ("18:00", "20:00"))]:
                add_clinic_session(st, f"2027-10-{day:02d}", p, "K", s_t, e_t)

        res = solve_schedule(st, time_limit_sec=10.0)
        aria_st = res.assistant_stats["Aria"]
        self.assertEqual(aria_st.sun_sat_weekly_clinics["2027-10-10"], 10, "National holiday Sun-Sat week must cap at 10")
        self.assertEqual(aria_st.sun_sat_weekly_clinics["2027-10-17"], 12, "Non-holiday Sun-Sat week allows 12 clinics")

        # 2) UI verification: calendars highlight holiday dates & update holiday button
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                app.processEvents()
                # Jan 2027 default includes 2027-01-01 元旦 -> red holiday badge in Doctor & Assistant calendars
                self.assertIn("2027-01-01", win.state.holiday_dates)
                doc_tag = win.calendar_tab._doc_cell_widgets["2027-01-01"]["tag_lbl"]
                self.assertTrue(doc_tag.isVisibleTo(win.calendar_tab) or "假日" in doc_tag.text() or "元旦" in doc_tag.text())
                self.assertIn("#B91C1C", doc_tag.styleSheet())

                win.calendar_tab.set_calendar_mode("assistant")
                app.processEvents()
                leave_hol = win.calendar_tab._leave_cell_widgets["2027-01-01"]["hol_lbl"]
                self.assertIn("國定假日", leave_hol.text())
                self.assertIn("#B91C1C", leave_hol.styleSheet())

                win.doctor_maint_tab.refresh()
                maint_d_lbl = win.doctor_maint_tab._cell_labels["2027-01-01"][0]
                self.assertIn("#DC2626", maint_d_lbl.styleSheet())
                self.assertIn("元旦", maint_d_lbl.text())

                # Adding a custom holiday on 2027-01-15 updates holiday_btn & quota for week 2027-01-10
                from dental_scheduler.models import compute_assistant_week_quota, set_national_holiday
                self.assertIn("1日", win.holiday_btn.text())
                set_national_holiday(win.state, "2027-01-15", True, "診所休假紀念")
                win._on_state_changed(False)
                app.processEvents()
                self.assertIn("2日", win.holiday_btn.text())
                self.assertEqual(
                    compute_assistant_week_quota(win.state, win.state.assistants["Aria"], "2027-01-10").required_clinics,
                    10,
                )
            finally:
                win.close()

    def test_28_assistant_no_evening_rule_ruby_lily(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import find_overtime_standby_candidates

        state = create_demo_state()
        self.assertFalse(state.assistants["Ruby"].can_evening)
        self.assertFalse(state.assistants["Lily"].can_evening)
        self.assertTrue(state.assistants["Aria"].can_evening)

        # 1) Full solve keeps 135/135 complete clinics with 0 evening shifts for Ruby & Lily
        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(res.complete_clinics, 135)
        self.assertEqual(res.assistant_stats["Ruby"].evening_count, 0)
        self.assertEqual(res.assistant_stats["Lily"].evening_count, 0)
        for s in res.assistant_stats["Ruby"].shifts + res.assistant_stats["Lily"].shifts:
            self.assertNotEqual(s["period"], "EVE")

        # 2) Manual EVE check & lock validation reject Ruby / Lily with 不上晚診 message
        eve_clinic = next(c for c in state.clinics if c.period == "EVE")
        warns = check_manual_assignment(state, eve_clinic.id, "Ruby")
        self.assertTrue(any("不上晚診" in w for w in warns))

        eve_clinic.locked_assistants = ["Lily"]
        conflicts = validate_locks(state)
        self.assertTrue(any(cf.assistant_name == "Lily" and "不上晚診" in cf.reason for cf in conflicts))

        # 3) Overtime standby on EVE rejects Ruby/Lily; AM allows them when free
        eve_ot = {r["name"]: r for r in find_overtime_standby_candidates(state, res, "2027-01-05", period="EVE", doctor_code="K")}
        self.assertFalse(eve_ot["Ruby"]["can_take_now"])
        self.assertFalse(eve_ot["Lily"]["can_take_now"])
        self.assertIn("不上晚診", eve_ot["Ruby"]["status_reason"])

        # 4) SettingsTab shows 早/午/晚 checkboxes + Save button for Ruby & Lily (and toggles work cleanly)
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                win.settings_tab.refresh()
                s_hdrs = [
                    win.settings_tab.asst_table.horizontalHeaderItem(i).text()
                    for i in range(win.settings_tab.asst_table.columnCount())
                ]
                self.assertIn("可跟診時段（早／午／晚）", s_hdrs)
                self.assertIn("存檔", win.settings_tab.save_asst_btn.text())

                ruby_cbs = win.settings_tab._asst_period_checks["Ruby"]
                lily_cbs = win.settings_tab._asst_period_checks["Lily"]
                aria_cbs = win.settings_tab._asst_period_checks["Aria"]
                self.assertEqual([cb.isChecked() for cb in ruby_cbs], [True, True, False])
                self.assertEqual([cb.isChecked() for cb in lily_cbs], [True, True, False])
                self.assertEqual([cb.isChecked() for cb in aria_cbs], [True, True, True])

                # Uncheck Aria's 早 (AM) checkbox & save -> Aria gets 0 AM clinics on re-solve
                aria_cbs[0].setChecked(False)
                win.settings_tab.save_assistant_periods(show_popup=False)
                self.assertFalse(win.state.assistants["Aria"].can_morning)
                res_no_am = win.run_solve(show_popup=False)
                for s in res_no_am.assistant_stats["Aria"].shifts:
                    self.assertNotEqual(s["period"], "AM")
            finally:
                win.close()

    def test_29_p1_1_corrupt_empty_type_and_filename_ym_rejected(self):
        import json
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            SCHEMA_VERSION,
            auto_finalize_past_months,
            load_state,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Empty / missing required keys / bad types strictly rejected
        with self.assertRaises(ValueError):
            AppState.from_dict({})
        with self.assertRaises(ValueError):
            AppState.from_dict({"year": "2027", "month": 1, "doctor_rules": {}, "clinics": [], "assistants": {}})
        with self.assertRaises(ValueError):
            AppState.from_dict({"year": 2027, "month": 1, "doctor_rules": [], "clinics": [], "assistants": {}})
        with self.assertRaises(ValueError):
            AppState.from_dict({"year": 2027, "month": 1, "doctor_rules": {}, "clinics": "bad", "assistants": {}})

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            # 2) Syntax corrupt & empty {} files preserved untouched by auto_finalize and MainWindow
            bad_path = root / "state.json"
            bad_raw = "{corrupt_json"
            bad_path.write_text(bad_raw, encoding="utf-8")
            empty_path = root / "state_2026_12.json"
            empty_path.write_text("{}", encoding="utf-8")
            # Filename/YM mismatch
            mismatch_path = root / "state_2027_03.json"
            mismatch_state = create_demo_state()
            save_state(mismatch_state, str(mismatch_path))  # 2027-01 saved under state_2027_03.json
            with self.assertRaises(ValueError):
                load_state(str(mismatch_path))

            auto_finalize_past_months(root)
            self.assertEqual(bad_path.read_text(encoding="utf-8"), bad_raw)
            self.assertEqual(empty_path.read_text(encoding="utf-8"), "{}")

            app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                app.processEvents()
                self.assertIsNotNone(win._last_load_error)
                self.assertEqual(bad_path.read_text(encoding="utf-8"), bad_raw)
                self.assertFalse(win.save_current_state())
                self.assertEqual(bad_path.read_text(encoding="utf-8"), bad_raw)
            finally:
                win.close()

            # 3) Legacy v1 file migrates cleanly to SCHEMA_VERSION=2 and preserves Ruby/Lily can_evening=False
            v1_path = root / "state_2027_02.json"
            base = create_demo_state()
            base.year = 2027
            base.month = 2
            raw_v1 = base.to_dict()
            raw_v1.pop("schema_version", None)
            raw_v1.pop("finalized", None)
            raw_v1.pop("holiday_dates", None)
            for name in ("Ruby", "Lily", "Aria"):
                raw_v1["assistants"][name].pop("can_evening", None)
            v1_path.write_text(json.dumps(raw_v1, ensure_ascii=False), encoding="utf-8")

            loaded = load_state(str(v1_path))
            self.assertEqual(loaded.schema_version, SCHEMA_VERSION)
            self.assertFalse(loaded.assistants["Ruby"].can_evening)
            self.assertFalse(loaded.assistants["Lily"].can_evening)
            self.assertTrue(loaded.assistants["Aria"].can_evening)

    def test_30_p1_2_finalized_guards_and_late_worker_discard(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import compute_state_fingerprint
        from dental_scheduler.qt_ui.dialogs import ClinicEditorDialog, HolidayManagerDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                _prepare_formal_ready_month(win.state)
                win.save_current_state()
                old_res = win.run_solve(show_popup=False, solve_mode="formal")
                self.assertIsNotNone(old_res)
                self.assertTrue(old_res.formal_passed, old_res.formal_status_message)
                orig_fp = compute_state_fingerprint(win.state)
                orig_clinics_cnt = len(win.state.clinics)
                orig_unavail_cnt = len(win.state.unavailabilities)
                orig_aria_am = win.state.assistants["Aria"].can_morning

                # 1) Finalize month & test all UI mutation entrypoints remain blocked
                self.assertTrue(win.set_month_finalized(2027, 1, True))
                self.assertTrue(win.state.finalized)

                win.settings_tab.refresh()
                win.settings_tab._asst_period_checks["Aria"][0].setChecked(not orig_aria_am)
                win.settings_tab.save_assistant_periods(show_popup=False)
                self.assertEqual(win.state.assistants["Aria"].can_morning, orig_aria_am)

                win.settings_tab._save_doc_rule("K")
                win.settings_tab.save_counting_rules(show_popup=False)
                win.calendar_tab.toggle_leave_date("2027-01-05")
                win.calendar_tab._set_selected_week_locked(True)
                win.doctor_maint_tab.edit_lock_switch.setChecked(False)
                win.doctor_maint_tab._stamp_date("2027-01-05")
                win.doctor_maint_tab._batch_apply_weekdays()
                win.gaps_tab._add_overtime_clinic_and_solve()
                win._apply_candidate_action("relax_weekly_hours", {"assistant_name": "Aria", "new_weekly_max_hours": 40.0})

                c_dlg = ClinicEditorDialog(win, win.state, win.result, win._on_state_changed, clinic=win.state.clinics[0])
                c_dlg._toggle_cancel()
                c_dlg._save(True)
                c_dlg.close()

                h_dlg = HolidayManagerDialog(win, win.state, win._on_state_changed)
                h_dlg._clear_all()
                h_dlg._save()
                h_dlg.close()

                self.assertEqual(len(win.state.clinics), orig_clinics_cnt)
                self.assertEqual(len(win.state.unavailabilities), orig_unavail_cnt)
                self.assertEqual(compute_state_fingerprint(win.state), orig_fp)

                # 2) Late worker finishing AFTER finalization must be discarded
                forged = copy.deepcopy(old_res)
                forged.solved_at = "2099-12-31T23:59:59"
                win._on_worker_finished(2027, 1, orig_fp, forged, old_res)
                self.assertNotEqual(win.result.solved_at, "2099-12-31T23:59:59")
                self.assertNotEqual(win.state.last_result["solved_at"], "2099-12-31T23:59:59")

                # 3) Late worker finishing AFTER input fingerprint changed must be discarded
                win.set_month_finalized(2027, 1, False)
                win.state.assistants["Aria"].weekly_target_clinics = 11
                win.save_current_state()
                stale_res = copy.deepcopy(old_res)
                stale_res.solved_at = "2099-01-01T00:00:00"
                win._on_worker_finished(2027, 1, orig_fp, stale_res, old_res)
                self.assertNotEqual(win.result.solved_at, "2099-01-01T00:00:00")
            finally:
                win.close()

    def test_31_p1_3_cross_month_and_cross_year_real_week_caps(self):
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            compute_external_week_loads,
            default_holidays_for_month,
            real_week_start,
        )
        from dental_scheduler.solver import find_overtime_standby_candidates

        # Boundary 1: Dec 2026 (2026-12-28 Mon..12-31 Thu) + Jan 2027 (2027-01-01 Fri 元旦 holiday..01-02 Sat)
        self.assertEqual(real_week_start("2026-12-28"), "2026-12-28")
        self.assertEqual(real_week_start("2027-01-01"), "2026-12-28")

        rules = {"K": DoctorRule(code="K", name="DrK", color="#018B00", min_staff=1, desired_staff=1, min_independent=1)}
        assts = {
            "Aria": Assistant(name="Aria", is_independent=True, qualified_doctors=["K"], weekly_target_clinics=12),
            "Mia": Assistant(name="Mia", is_independent=True, qualified_doctors=["K"], weekly_target_clinics=12),
        }
        # Dec 2026 has 9 clinics assigned to Aria during 2026-12-28..12-31 (total 27h)
        dec_clinics = []
        dec_asgn = {}
        slots = [
            ("2026-12-28", "AM"), ("2026-12-28", "PM"), ("2026-12-28", "EVE"),
            ("2026-12-29", "AM"), ("2026-12-29", "PM"), ("2026-12-29", "EVE"),
            ("2026-12-30", "AM"), ("2026-12-30", "PM"), ("2026-12-30", "EVE"),
        ]
        for d_s, p in slots:
            cid = f"{d_s}_{p}_K"
            s_t, e_t = {"AM": ("09:00", "12:00"), "PM": ("14:00", "17:00"), "EVE": ("18:00", "21:00")}[p]
            dec_clinics.append(
                ClinicSession(id=cid, date=d_s, period=p, doctor_code="K", start_time=s_t, end_time=e_t, min_staff=1, desired_staff=1, min_independent=1)
            )
            dec_asgn[cid] = ["Aria"]

        dec_state = AppState(
            year=2026,
            month=12,
            doctor_rules=rules,
            clinics=dec_clinics,
            assistants=assts,
            holiday_dates=default_holidays_for_month(2026, 12),
            last_result={"clinic_assignments": dec_asgn, "role_assignments": {}},
        )
        # In Jan 2027, place 3 clinics on 2027-01-02 (same real week 2026-12-28 which has Jan 1 元旦 -> cap 10!)
        jan_clinics = [
            ClinicSession(id="2027-01-02_AM_K", date="2027-01-02", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1),
            ClinicSession(id="2027-01-02_PM_K", date="2027-01-02", period="PM", doctor_code="K", start_time="14:00", end_time="17:00", min_staff=1, desired_staff=1, min_independent=1),
        ]
        jan_state = AppState(
            year=2027,
            month=1,
            doctor_rules=rules,
            clinics=jan_clinics,
            assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()},
            holiday_dates=default_holidays_for_month(2027, 1),
        )

        # Dec should see Jan 1 holiday in its real boundary week 2026-12-28
        self.assertIn("2026-12-28", dec_state.holiday_real_weeks(adjacent_states=[jan_state]))
        ext = compute_external_week_loads(jan_state, [dec_state])
        self.assertEqual(ext[("Aria", "2026-12-28")], (9, 9 * 180))

        # Solving Jan with adjacent_states=[dec_state] gives Aria at most 1 clinic (9 + 1 <= 10)
        res = solve_schedule(jan_state, time_limit_sec=5.0, adjacent_states=[dec_state])
        self.assertLessEqual(res.assistant_stats["Aria"].total_clinics, 1)
        self.assertEqual(res.complete_clinics, 2)

        # Locking BOTH Jan 2 clinics to Aria triggers cross-month lock conflict (> 10 holiday cap)!
        for c in jan_state.clinics:
            c.locked_assistants = ["Aria"]
        conflicts = validate_locks(jan_state, adjacent_states=[dec_state])
        self.assertTrue(any(cf.assistant_name == "Aria" and "上限" in cf.reason for cf in conflicts))

        # Manual check & standby agree with solver on cross-month cap
        standby = {
            r["name"]: r
            for r in find_overtime_standby_candidates(
                jan_state, res, "2027-01-02", period="AM", doctor_code="K", adjacent_states=[dec_state]
            )
        }
        self.assertGreaterEqual(standby["Aria"]["week_clinics"], 9)
        self.assertEqual(standby["Aria"]["week_clinics_limit"], 10)

    def test_32_p1_4_unverified_empty_fingerprint_blocked(self):
        import copy
        from dental_scheduler.history import load_year_history
        from dental_scheduler.models import check_result_freshness, finalize_month_state, state_path_for_month

        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=5.0)
        res_unverified = copy.deepcopy(res)
        res_unverified.input_fingerprint = ""

        status_u, _ = check_result_freshness(st, res_unverified)
        self.assertEqual(status_u, "unverified")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            with self.assertRaises(ValueError):
                export_schedule_to_excel(st, res_unverified, root / "blocked.xlsx")

            # Prepare 3 months in 2027 for history stats check:
            # 2027-01: verified formal finalized; 2027-02: unverified (empty fingerprint); 2027-03: stale
            s1 = _prepare_formal_ready_month(create_demo_state())
            s1.year, s1.month = 2027, 1
            r1 = solve_schedule(s1, time_limit_sec=10.0, solve_mode="formal")
            self.assertTrue(r1.formal_passed, r1.formal_status_message)
            s1.last_result = r1.to_dict()
            finalize_month_state(s1)
            save_state(s1, str(state_path_for_month(root, 2027, 1)))

            s2 = copy.deepcopy(s1)
            s2.year, s2.month = 2027, 2
            s2.clinics = []
            s2.last_result = copy.deepcopy(r1.to_dict())
            s2.last_result["input_fingerprint"] = ""
            save_state(s2, str(state_path_for_month(root, 2027, 2)))

            s3 = copy.deepcopy(s1)
            s3.year, s3.month = 2027, 3
            s3.clinics = []
            s3.assistants["Aria"].weekly_target_clinics = 11  # mutates fingerprint -> stale
            save_state(s3, str(state_path_for_month(root, 2027, 3)))

            months, annual = load_year_history(root, 2027)
            by_m = {ms.month: ms for ms in months}
            self.assertEqual(by_m[1].freshness, "fresh")
            self.assertTrue(by_m[1].counted_in_annual_stats)
            self.assertEqual(by_m[2].freshness, "unverified")
            self.assertFalse(by_m[2].counted_in_annual_stats)
            self.assertEqual(by_m[3].freshness, "stale")
            self.assertFalse(by_m[3].counted_in_annual_stats)

            aria_row = next(r for r in annual if r.name == "Aria")
            self.assertEqual(aria_row.months_worked, 1)
            self.assertEqual(aria_row.total_clinics, r1.assistant_stats["Aria"].total_clinics)

    def test_33_p1_5_double_click_cancel_preserves_custom_clinic(self):
        import sys
        from PySide6 import QtCore, QtTest, QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.tabs.setCurrentWidget(win.doctor_maint_tab)
                win.doctor_maint_tab.edit_lock_switch.setChecked(False)
                target_c = next(c for c in win.state.clinics if not c.cancelled and c.date.startswith("2027-01-"))
                target_date = target_c.date
                win.doctor_maint_tab._selected_doctor = target_c.doctor_code
                win.doctor_maint_tab._selected_stamp = "OFF"
                win.doctor_maint_tab.refresh()
                target_c.start_time = "08:30"
                target_c.end_time = "12:15"
                target_c.min_staff = 3
                target_c.locked_assistants = ["Aria"]
                target_c.note = "VIP自訂"
                target_c.custom_rule = True

                # Mock DayClinicsDialog.exec to simulate user cancelling out without touching anything
                opened = []
                orig_open = win.doctor_maint_tab._open_day_dialog

                def _mock_open(d_str: str) -> None:
                    opened.append(d_str)

                win.doctor_maint_tab._open_day_dialog = _mock_open
                cell = win.doctor_maint_tab._cells[target_date]
                win.show()
                app.processEvents()

                # Real Qt mouseDClick must trigger double_clicked ONLY, NOT single-click _stamp_date!
                QtTest.QTest.mouseDClick(cell, QtCore.Qt.MouseButton.LeftButton)
                QtTest.QTest.qWait(max(200, app.doubleClickInterval()) + 150)

                self.assertEqual(opened, [target_date])
                still = next(c for c in win.state.clinics if c.id == target_c.id)
                self.assertFalse(still.cancelled)
                self.assertEqual(still.start_time, "08:30")
                self.assertEqual(still.end_time, "12:15")
                self.assertEqual(still.min_staff, 3)
                self.assertEqual(still.locked_assistants, ["Aria"])
                self.assertEqual(still.note, "VIP自訂")
                win.doctor_maint_tab._open_day_dialog = orig_open

                # Meanwhile a deliberate single mouseClick still fires _stamp_date after doubleClickInterval
                win.doctor_maint_tab._selected_stamp = "OFF"
                QtTest.QTest.mouseClick(cell, QtCore.Qt.MouseButton.LeftButton)
                QtTest.QTest.qWait(max(200, app.doubleClickInterval()) + 150)
                after_single = [
                    c for c in win.state.clinics
                    if c.date == target_date and c.doctor_code == target_c.doctor_code and not c.cancelled
                ]
                self.assertEqual(len(after_single), 0)
            finally:
                win.close()

    def test_34_p2_1_unified_feasibility_and_standby_locked_when_none(self):
        from dental_scheduler.solver import find_overtime_standby_candidates

        st = create_demo_state()
        target_c = next(
            c for c in st.clinics if c.date == "2027-01-05" and c.period == "AM" and not c.cancelled
        )
        target_c.locked_assistants = ["Aria"]

        # Even with result=None, overtime standby MUST account for pre-locked Aria on 2027-01-05 AM
        rows_none = {
            r["name"]: r
            for r in find_overtime_standby_candidates(
                st, None, "2027-01-05", period="AM", doctor_code="C"
            )
        }
        self.assertFalse(rows_none["Aria"]["can_take_now"])
        self.assertGreaterEqual(rows_none["Aria"]["week_clinics"], 1)
        self.assertIn("同時段已有", rows_none["Aria"]["status_reason"])

        # Compare manual check vs standby when Aria is near cap (weekly_target_clinics=1 in W2)
        st.assistants["Aria"].weekly_target_clinics = 1
        rows_cap = {
            r["name"]: r
            for r in find_overtime_standby_candidates(
                st, None, "2027-01-06", period="AM", doctor_code="C"
            )
        }
        self.assertFalse(rows_cap["Aria"]["can_take_now"])
        self.assertIn("上限", rows_cap["Aria"]["status_reason"])
        other_c = next(
            c for c in st.clinics if c.date == "2027-01-06" and c.period == "AM" and not c.cancelled
        )
        man_warns = check_manual_assignment(st, other_c.id, "Aria")
        self.assertTrue(any("上限" in w for w in man_warns))

    def test_35_p2_2_stage2_minimal_staffing_and_minutes_balance(self):
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DoctorRule, add_clinic_session

        rules = {
            "K": DoctorRule(
                code="K",
                name="DrK",
                color="#018B00",
                min_staff=1,
                desired_staff=5,
                min_independent=1,
                preferred_assistants=["Aria"],
            )
        }
        assts = {
            f"A{i}": Assistant(
                name=f"A{i}", is_independent=True, qualified_doctors=["K"], weekly_target_clinics=12
            )
            for i in range(5)
        }
        # Part A: min_staff=1, desired_staff=5 -> MUST assign strictly 1 per clinic, NOT 5
        st_min = AppState(
            year=2027,
            month=6,
            doctor_rules=rules,
            assistants=assts,
            clinics=[
                ClinicSession(
                    id="2027-06-07_AM_K",
                    date="2027-06-07",
                    period="AM",
                    doctor_code="K",
                    start_time="09:00",
                    end_time="12:00",
                    min_staff=1,
                    desired_staff=5,
                    min_independent=1,
                )
            ],
        )
        add_clinic_session(st_min, "2027-06-07", "PM", "K", "14:00", "17:00")
        res_min = solve_schedule(st_min, time_limit_sec=5.0)
        self.assertEqual(len(res_min.clinic_assignments["2027-06-07_AM_K"]), 1)
        self.assertTrue(len(res_min.minimal_tradeoff_note) > 0)

        # Part B: 2 assistants, 20h total (two 9h days + two 1h days), ALL preferring Aria
        # Minutes balance MUST give 10h/10h instead of 18h/2h!
        assts2 = {
            "Aria": Assistant(name="Aria", is_independent=True, qualified_doctors=["K"], daily_max_hours=9.0, weekly_max_hours=40.0),
            "Mia": Assistant(name="Mia", is_independent=True, qualified_doctors=["K"], daily_max_hours=9.0, weekly_max_hours=40.0),
        }
        clinics2 = [
            ClinicSession(id="2027-06-07_AM_K", date="2027-06-07", period="AM", doctor_code="K", start_time="08:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
            ClinicSession(id="2027-06-08_AM_K", date="2027-06-08", period="AM", doctor_code="K", start_time="08:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
            ClinicSession(id="2027-06-09_AM_K", date="2027-06-09", period="AM", doctor_code="K", start_time="09:00", end_time="09:30", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
            ClinicSession(id="2027-06-10_AM_K", date="2027-06-10", period="AM", doctor_code="K", start_time="09:00", end_time="09:30", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
        ]
        st_bal = AppState(year=2027, month=6, doctor_rules=rules, assistants=assts2, clinics=clinics2)
        for c in clinics2[:]:
            end = "18:00" if c.start_time == "08:00" else "13:30"
            companion = add_clinic_session(st_bal, c.date, "PM", "K", "13:00", end)
            companion.desired_staff = 1
            companion.preferred_assistants = ["Aria"]
        res_bal = solve_schedule(st_bal, time_limit_sec=5.0)
        h_aria = res_bal.assistant_stats["Aria"].total_hours
        h_mia = res_bal.assistant_stats["Mia"].total_hours
        self.assertEqual(h_aria, 10.0, f"Expected 10h/10h balance, got Aria={h_aria}, Mia={h_mia}")
        self.assertEqual(h_mia, 10.0)

    def test_36_p2_3_accurate_headroom_with_leaves_and_zero_assistants(self):
        from dental_scheduler.models import Unavailability

        st = create_demo_state()
        # Aria takes ALL_DAY leave across all of week 2 (2027-01-04..09)
        for day in range(4, 10):
            st.unavailabilities.append(
                Unavailability(
                    id=f"u_aria_{day}",
                    assistant_name="Aria",
                    date=f"2027-01-{day:02d}",
                    scope="ALL_DAY",
                    start_time="00:00",
                    end_time="23:59",
                )
            )
        res = solve_schedule(st, time_limit_sec=8.0)
        self.assertEqual(res.assistant_stats["Aria"].weekly_addable_clinics["2"], 0)
        self.assertEqual(res.assistant_stats["Aria"].weekly_remaining_hours["2"], 0.0)

        # Even when 0 active assistants, recommended_min_assistants reflects actual clinic demand (>0)
        st_zero = create_demo_state()
        for a in st_zero.assistants.values():
            a.active = False
        res_zero = solve_schedule(st_zero, time_limit_sec=5.0)
        self.assertGreater(res_zero.recommended_min_assistants, 0)

    def test_37_p2_4_sync_carryover_to_precreated_next_month_without_clobber(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import Unavailability, add_clinic_session, load_state, state_path_for_month
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) Pre-create Feb 2027 BEFORE Jan is finalized & customize Feb clinics/leaves in active window
                win.create_future_months([(2027, 2)], copy_weekday_pattern=True)
                add_clinic_session(
                    win.state,
                    date="2027-02-10",
                    period="AM",
                    doctor_code="K",
                    start_time="09:30",
                    end_time="12:00",
                    note="預建客製診",
                    custom_rule=True,
                )
                win.state.unavailabilities.append(
                    Unavailability(
                        id="u_feb_keep",
                        assistant_name="Aria",
                        date="2027-02-11",
                        scope="ALL_DAY",
                        start_time="00:00",
                        end_time="23:59",
                    )
                )
                win.save_current_state()

                # 2) Switch back to Jan, solve formally, finalize & advance -> must populate Feb carryover WITHOUT erasing Feb custom edits
                win.switch_month(2027, 1)
                _prepare_formal_ready_month(win.state)
                win.save_current_state()
                jan_res = win.run_solve(show_popup=False, solve_mode="formal")
                self.assertIsNotNone(jan_res)
                self.assertTrue(jan_res.formal_passed, jan_res.formal_status_message)
                win.finalize_current_and_advance_next_month(confirm=False)
                self.assertEqual((win.current_year, win.current_month), (2027, 2))
                self.assertEqual(win.state.carryover_source_ym, "2027-01")
                self.assertTrue(
                    any(c.note == "預建客製診" for c in win.state.clinics),
                    "Custom Feb clinic was lost on carryover sync!",
                )
                self.assertTrue(
                    any(u.id == "u_feb_keep" for u in win.state.unavailabilities),
                    "Custom Feb leave was lost on carryover sync!",
                )
            finally:
                win.close()

    def test_38_p2_5_native_qt_responsive_layouts_all_resolutions_and_zooms(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        for old_w in list(app.topLevelWidgets()):
            old_w.close()
            old_w.deleteLater()
        app.processEvents()
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=True, show_error_popup=False)
            try:
                win.show()
                for res_w, res_h in [(1440, 900), (1920, 1080), (1536, 864)]:
                    for zoom in (0.90, 1.00, 1.10, 1.20):
                        win.set_zoom_scale(zoom)
                        win.resize(res_w, res_h)
                        app.processEvents()
                        min_hint = win.minimumSizeHint()
                        self.assertLessEqual(
                            min_hint.width(),
                            res_w,
                            f"Horizontal minimumSizeHint overflow at {res_w}x{res_h} zoom={zoom}: {min_hint.width()}",
                        )
                        self.assertLessEqual(
                            min_hint.height(),
                            res_h,
                            f"Vertical minimumSizeHint overflow at {res_w}x{res_h} zoom={zoom}: {min_hint.height()}",
                        )
                        self.assertLessEqual(win.centralWidget().width(), res_w)
                        for idx in range(win.tabs.count()):
                            win.tabs.setCurrentIndex(idx)
                            app.processEvents()
                            self.assertLessEqual(
                                win.minimumSizeHint().width(),
                                res_w,
                                f"Tab {idx} overflow at {res_w}x{res_h} zoom={zoom}",
                            )
                # Exercise all states: stale, finalized, error banner
                win.set_zoom_scale(1.20)
                win.resize(1440, 900)
                win.state.assistants["Aria"].weekly_target_clinics = 11
                win._update_status_badges()
                app.processEvents()
                self.assertLessEqual(win.minimumSizeHint().width(), 1440)
                win.state.finalized = True
                win._update_status_badges()
                app.processEvents()
                self.assertLessEqual(win.minimumSizeHint().width(), 1440)
            finally:
                win.close()

    def test_39_p2_6_ruby_lily_v1_to_v2_migration_defaults(self):
        from dental_scheduler.models import Assistant, SCHEMA_VERSION

        ruby_v1 = Assistant.from_dict({"name": "Ruby"}, schema_version=1)
        lily_v1 = Assistant.from_dict({"name": "Lily"}, schema_version=1)
        aria_v1 = Assistant.from_dict({"name": "Aria"}, schema_version=1)
        ruby_explicit = Assistant.from_dict({"name": "Ruby", "can_evening": True}, schema_version=1)
        self.assertFalse(ruby_v1.can_evening)
        self.assertFalse(lily_v1.can_evening)
        self.assertTrue(aria_v1.can_evening)
        self.assertTrue(ruby_explicit.can_evening)
        self.assertEqual(SCHEMA_VERSION, 4)

    def test_40_p2_7_blank_and_all_cancelled_month_export_no_assertion_error(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) All clinics cancelled with result=None -> MUST NOT silently auto-solve in headless mode;
                #    after explicit solve, export_excel MUST NOT raise AssertionError
                for c in win.state.clinics:
                    c.cancelled = True
                win.result = None
                self.assertIsNone(win.export_excel(str(root / "blocked_silent.xlsx")))
                self.assertIsNone(win.result)

                win.run_solve(show_popup=False, solve_mode="trial")
                out1 = win.export_excel(str(root / "all_cancelled.xlsx"))
                self.assertIsNotNone(out1)
                self.assertTrue(Path(out1).exists())
                wb1 = load_workbook(out1)
                self.assertIn("週日固定休", str(wb1["週班表"]["A2"].value or ""))
                self.assertEqual(wb1["逐診明細"].max_row, 138)
                wb1.close()

                # 2) Blank 0-clinic future month with result=None -> blocked until explicitly solved, then exports cleanly
                win.create_future_months([(2027, 4)], copy_weekday_pattern=False)
                win.switch_month(2027, 4)
                win.result = None
                self.assertIsNone(win.export_excel(str(root / "blocked_blank.xlsx")))
                self.assertIsNone(win.result)

                win.run_solve(show_popup=False, solve_mode="trial")
                out2 = win.export_excel(str(root / "blank_month.xlsx"))
                self.assertIsNotNone(out2)
                self.assertTrue(Path(out2).exists())
                wb2 = load_workbook(out2)
                self.assertEqual(wb2["逐診明細"].max_row, 3)
                wb2.close()
            finally:
                win.close()

    def test_41_p2_8_close_event_safe_on_slow_solve_over_5s(self):
        import sys
        import time
        from unittest import mock
        from PySide6 import QtTest, QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            win.show()

            def _slow_solve(state, time_limit_sec=10.0, previous_result=None, adjacent_states=None, should_stop=None):
                # Cooperatively waits until cancel event OR 2.2s (> 1.5s closeEvent wait timeout -> triggers deferred close!)
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < 2.2:
                    if should_stop and should_stop():
                        time.sleep(1.7)  # Force exceeding wait(1500) to verify deferred safe close!
                        break
                    time.sleep(0.05)
                return solve_schedule(state, time_limit_sec=1.0)

            with mock.patch("dental_scheduler.qt_ui.main_window.solve_schedule", side_effect=_slow_solve):
                started = win.start_solve_async(time_limit_sec=10.0, show_popup=False)
                self.assertTrue(started)
                QtTest.QTest.qWait(100)
                # Close while background worker is mid-flight
                win.close()
                # Pump Qt loop until deferred close cleanly completes after worker thread returns
                deadline = time.perf_counter() + 6.0
                while win.isVisible() and time.perf_counter() < deadline:
                    app.processEvents()
                    time.sleep(0.05)
                self.assertFalse(win.isVisible())
                self.assertIsNone(win._solve_thread)

    def test_42_p2_9_hard_global_ceilings_independent_of_settings(self):
        from dental_scheduler.models import HARD_DAILY_MAX_HOURS, HARD_HOLIDAY_WEEKLY_CLINIC_CAP, HARD_WEEKLY_CLINIC_CAP, HARD_WEEKLY_MAX_HOURS

        st = create_demo_state()
        aria = st.assistants["Aria"]
        aria.daily_max_hours = 14.0
        aria.weekly_max_hours = 70.0
        aria.weekly_target_clinics = 18
        st.holiday_weekly_clinic_cap = 15

        self.assertEqual(st.effective_daily_max_hours(aria), HARD_DAILY_MAX_HOURS)
        self.assertEqual(st.effective_weekly_max_hours(aria), HARD_WEEKLY_MAX_HOURS)
        self.assertEqual(st.week_clinic_cap(aria, 1), HARD_HOLIDAY_WEEKLY_CLINIC_CAP)
        self.assertEqual(st.week_clinic_cap(aria, 2), HARD_WEEKLY_CLINIC_CAP)

        res = solve_schedule(st, time_limit_sec=8.0)
        ast = res.assistant_stats["Aria"]
        self.assertLessEqual(ast.max_daily_hours_worked, 9.0 + 1e-6)
        for w_str, cnt in ast.weekly_clinics.items():
            self.assertLessEqual(cnt, 10 if int(w_str) in st.holiday_weeks() else 12)
        for w_str, hrs in ast.weekly_hours.items():
            self.assertLessEqual(hrs, 40.0 + 1e-6)

    def test_43_p2_10_unsupported_holiday_year_warning(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import is_holiday_calendar_supported
        from dental_scheduler.qt_ui.main_window import MainWindow

        self.assertTrue(is_holiday_calendar_supported(2026))
        self.assertTrue(is_holiday_calendar_supported(2027))
        self.assertFalse(is_holiday_calendar_supported(2029))

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.create_future_months([(2029, 2)], copy_weekday_pattern=False)
                win.switch_month(2029, 2)
                app.processEvents()
                self.assertFalse(win.state.holidays_confirmed)
                self.assertFalse(win.holiday_warn_banner.isHidden())
                self.assertIn("2029", win.holiday_warn_lbl.text())
            finally:
                win.close()

    def test_44_r01_unknown_schema_version_and_string_booleans_rejected(self):
        import datetime as dt
        import json
        from dental_scheduler.models import AppState, auto_finalize_past_months, load_state, state_path_for_month

        base = create_demo_state()
        raw_v999 = base.to_dict()
        raw_v999["year"] = 2027
        raw_v999["month"] = 3
        raw_v999["schema_version"] = 999
        with self.assertRaises(ValueError):
            AppState.from_dict(raw_v999)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            p_v999 = state_path_for_month(root, 2027, 3)
            raw_txt = json.dumps(raw_v999, ensure_ascii=False)
            p_v999.write_text(raw_txt, encoding="utf-8")
            newly = auto_finalize_past_months(root, today=dt.date(2028, 1, 1))
            self.assertEqual(newly, [])
            self.assertEqual(p_v999.read_text(encoding="utf-8"), raw_txt)

            raw_str_bool = base.to_dict()
            raw_str_bool["assistants"]["Aria"]["can_evening"] = "false"
            with self.assertRaises(ValueError):
                AppState.from_dict(raw_str_bool)

            raw_str_active = base.to_dict()
            raw_str_active["doctor_rules"]["K"]["active"] = "false"
            with self.assertRaises(ValueError):
                AppState.from_dict(raw_str_active)

    def test_45_r02_leave_edit_dialog_blocked_when_finalized_while_open(self):
        import sys
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.qt_ui.dialogs import HolidayManagerDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                win.calendar_tab.set_selected_date("2027-01-05")
                win.show()
                app.processEvents()

                # 1) Dialog opened before finalization must NOT mutate state if finalized while open
                dlg = HolidayManagerDialog(win, win.state, win._on_state_changed)
                orig_holidays = dict(win.state.holiday_dates)
                win.state.finalized = True
                dlg._clear_all()
                dlg._save()
                dlg.close()
                self.assertEqual(win.state.holiday_dates, orig_holidays)

                # 2) Assistant leave buttons are also blocked once finalized
                win.calendar_tab.btn_scheduled_off.click()
                win.calendar_tab.btn_annual_leave.click()
                app.processEvents()
                self.assertEqual(win.state.assistants["Aria"].scheduled_off_dates, [])
                self.assertEqual(win.state.assistants["Aria"].annual_leave_dates, [])
            finally:
                win.close()

    def test_46_r03_clinic_editor_dialog_blocks_cross_month_and_edited_time_lock_conflicts(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            default_holidays_for_month,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.dialogs import ClinicEditorDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            rules = {"K": DoctorRule(code="K", name="DrK", color="#018B00", min_staff=1, desired_staff=1, min_independent=1)}
            assts = {
                "Aria": Assistant(name="Aria", is_independent=True, qualified_doctors=["K"], weekly_target_clinics=12),
                "Mia": Assistant(name="Mia", is_independent=True, qualified_doctors=["K"], weekly_target_clinics=12),
            }
            # Repro A: 10 short clinics locked to Aria in Dec 28..31 (same holiday week as Jan 1)
            dec_clinics = []
            for idx, (d_s, s_t, e_t) in enumerate([
                ("2026-12-28", "08:00", "09:00"), ("2026-12-28", "09:00", "10:00"), ("2026-12-28", "10:00", "11:00"),
                ("2026-12-29", "08:00", "09:00"), ("2026-12-29", "09:00", "10:00"), ("2026-12-29", "10:00", "11:00"),
                ("2026-12-30", "08:00", "09:00"), ("2026-12-30", "09:00", "10:00"),
                ("2026-12-31", "08:00", "09:00"), ("2026-12-31", "09:00", "10:00"),
            ]):
                dec_clinics.append(
                    ClinicSession(
                        id=f"{d_s}_AM_K_{idx}",
                        date=d_s,
                        period="AM",
                        doctor_code="K",
                        start_time=s_t,
                        end_time=e_t,
                        min_staff=1,
                        desired_staff=1,
                        min_independent=1,
                        locked_assistants=["Aria"],
                    )
                )
            dec_state = AppState(year=2026, month=12, doctor_rules=rules, assistants=assts, clinics=dec_clinics, holiday_dates=default_holidays_for_month(2026, 12))
            save_state(dec_state, str(state_path_for_month(root, 2026, 12)))

            # Jan state: 1/1 clinic + 1/5 two clinics for edited-time overlap test
            jan_clinics = [
                ClinicSession(id="2027-01-01_AM_K", date="2027-01-01", period="AM", doctor_code="K", start_time="09:00", end_time="10:00", min_staff=1, desired_staff=1, min_independent=1),
                ClinicSession(id="2027-01-05_AM_K1", date="2027-01-05", period="AM", doctor_code="K", start_time="09:00", end_time="10:00", min_staff=1, desired_staff=1, min_independent=1, locked_assistants=["Aria"]),
                ClinicSession(id="2027-01-05_AM_K2", date="2027-01-05", period="AM", doctor_code="K", start_time="10:00", end_time="11:00", min_staff=1, desired_staff=1, min_independent=1),
            ]
            jan_state = AppState(year=2027, month=1, doctor_rules=rules, assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()}, clinics=jan_clinics, holiday_dates=default_holidays_for_month(2027, 1))
            save_state(jan_state, str(state_path_for_month(root, 2027, 1)))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # Repro A: cross-month 11th lock warning + blocked save
                c_jan1 = win.state.get_clinic("2027-01-01_AM_K")
                dlg_a = ClinicEditorDialog(win, win.state, win.result, lambda _: None, clinic=c_jan1)
                dlg_a._lock_checks["Aria"].setChecked(True)
                app.processEvents()
                self.assertIn("10 診", dlg_a.conflict_lbl.text())
                dlg_a._save(False)
                self.assertEqual(c_jan1.locked_assistants, [])
                dlg_a.close()

                # Repro B: edited time 09:30 overlaps 09:00-10:00 lock -> warning & blocked save
                c_jan5_2 = win.state.get_clinic("2027-01-05_AM_K2")
                dlg_b = ClinicEditorDialog(win, win.state, win.result, lambda _: None, clinic=c_jan5_2)
                dlg_b.start_edit.setText("09:30")
                dlg_b._lock_checks["Aria"].setChecked(True)
                app.processEvents()
                self.assertIn("時段重疊", dlg_b.conflict_lbl.text())
                dlg_b._save(False)
                self.assertEqual(c_jan5_2.start_time, "10:00")
                self.assertEqual(c_jan5_2.locked_assistants, [])
                dlg_b.close()
            finally:
                win.close()

    def test_47_r04_missing_external_fingerprint_is_unverified(self):
        import copy
        from dental_scheduler.models import check_result_freshness

        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=5.0)
        res_no_ext = copy.deepcopy(res)
        res_no_ext.external_fingerprint = ""

        fr, _ = check_result_freshness(st, res_no_ext, adjacent_states=[])
        self.assertEqual(fr, "unverified")
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(ValueError):
                export_schedule_to_excel(st, res_no_ext, Path(tmpdir) / "blocked.xlsx")

    def test_48_r05_sunday_blocked_and_saturday_evening_allowed(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import ClinicSession, add_clinic_session, set_doctor_day_shifts
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import find_overtime_standby_candidates

        st = create_demo_state()
        # 2027-01-03 is Sunday -> MUST be rejected everywhere (固定休診)
        with self.assertRaises(ValueError):
            add_clinic_session(st, date="2027-01-03", period="AM", doctor_code="C", start_time="09:00", end_time="12:00")
        with self.assertRaises(ValueError):
            set_doctor_day_shifts(st, "C", "2027-01-03", {"AM"})
        with self.assertRaises(ValueError):
            ClinicSession.from_dict({
                "id": "2027-01-03_AM_C",
                "date": "2027-01-03",
                "period": "AM",
                "doctor_code": "C",
                "start_time": "09:00",
                "end_time": "12:00",
            })

        # Standby candidates on Sunday must all be blocked
        standby_sun = find_overtime_standby_candidates(st, None, "2027-01-10", period="AM", doctor_code="C")
        self.assertTrue(all(not r["can_take_now"] for r in standby_sun))

        # Even if injected in-memory, solver & lock validator & manual check must reject Sunday
        st.clinics.append(
            ClinicSession(
                id="2027-01-03_AM_C",
                date="2027-01-03",
                period="AM",
                doctor_code="C",
                start_time="09:00",
                end_time="12:00",
                min_staff=1,
                desired_staff=1,
                min_independent=1,
                locked_assistants=["Aria"],
            )
        )
        warns = check_manual_assignment(st, "2027-01-03_AM_C", "Aria")
        self.assertTrue(any("週日" in w for w in warns))
        confs = validate_locks(st)
        self.assertTrue(any(c.task_id == "2027-01-03_AM_C" and "週日" in c.reason for c in confs))
        res_sun = solve_schedule(st, time_limit_sec=5.0)
        self.assertEqual(res_sun.clinic_assignments["2027-01-03_AM_C"], [])

        # Both Sunday (2027-01-03) and Saturday EVE (2027-01-02 EVE) MUST be rejected everywhere
        st_sat = create_demo_state()
        with self.assertRaises(ValueError):
            add_clinic_session(st_sat, date="2027-01-02", period="EVE", doctor_code="C", start_time="18:00", end_time="20:30")
        with self.assertRaises(ValueError):
            set_doctor_day_shifts(st_sat, "C", "2027-01-02", {"PM", "EVE"})
        with self.assertRaises(ValueError):
            ClinicSession.from_dict({
                "id": "2027-01-02_EVE_C",
                "date": "2027-01-02",
                "period": "EVE",
                "doctor_code": "C",
                "start_time": "18:00",
                "end_time": "20:30",
            })
        st_sat.clinics.append(
            ClinicSession(
                id="2027-01-02_EVE_C",
                date="2027-01-02",
                period="EVE",
                doctor_code="C",
                start_time="18:00",
                end_time="20:30",
                min_staff=1,
                desired_staff=1,
                min_independent=1,
                locked_assistants=["Aria"],
            )
        )
        warns_sat = check_manual_assignment(st_sat, "2027-01-02_EVE_C", "Aria")
        self.assertTrue(any("週六晚診" in w for w in warns_sat))
        confs_sat = validate_locks(st_sat)
        self.assertTrue(any(c.task_id == "2027-01-02_EVE_C" and "週六晚診" in c.reason for c in confs_sat))
        res_sat_inj = solve_schedule(st_sat, time_limit_sec=5.0)
        self.assertEqual(res_sat_inj.clinic_assignments["2027-01-02_EVE_C"], [])
        from dental_scheduler.models import extract_doctor_schedule_template
        tpl_out = extract_doctor_schedule_template(st_sat, cycle_index=1)
        self.assertFalse(
            any(int(x["day_offset"]) % 7 == 6 and x["period"] == "EVE" for x in tpl_out["cycle_clinics"])
        )

        # Normal Saturday AM (2027-01-02 AM) still works cleanly
        st_sat_am = create_demo_state()
        sat_am = add_clinic_session(st_sat_am, date="2027-01-02", period="AM", doctor_code="C", start_time="09:00", end_time="12:00")
        self.assertEqual(sat_am.id, "2027-01-02_AM_C")
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "sat_am.json"
            save_state(st_sat_am, p)
            reloaded = load_state(p)
            self.assertIsNotNone(reloaded.get_clinic("2027-01-02_AM_C"))
            res_sat = solve_schedule(reloaded, time_limit_sec=8.0, solve_mode="trial")
            self.assertGreaterEqual(len(res_sat.clinic_assignments["2027-01-02_AM_C"]), 2)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.doctor_maint_tab.edit_lock_switch.setChecked(False)
                win.doctor_maint_tab._selected_doctor = "C"
                win.doctor_maint_tab._selected_stamp = "AM"
                win.doctor_maint_tab._stamp_date("2027-01-03")
                self.assertFalse(
                    any(c.date == "2027-01-03" and not c.cancelled for c in win.state.clinics)
                )
                win.doctor_maint_tab._selected_stamp = "EVE"
                win.doctor_maint_tab._stamp_date("2027-01-02")
                self.assertFalse(
                    any(c.date == "2027-01-02" and c.period == "EVE" and not c.cancelled for c in win.state.clinics)
                )
                win.doctor_maint_tab._selected_stamp = "AM"
                win.doctor_maint_tab._stamp_date("2027-01-02")
                self.assertTrue(
                    any(c.date == "2027-01-02" and c.period == "AM" and not c.cancelled for c in win.state.clinics)
                )
            finally:
                win.close()

    def test_49_r06_stage1_no_incumbent_reports_unknown_with_full_gaps(self):
        from unittest import mock
        from ortools.sat.python import cp_model

        st = create_demo_state()
        with mock.patch.object(cp_model.CpSolver, "Solve", return_value=cp_model.UNKNOWN):
            res = solve_schedule(st, time_limit_sec=1.0)
        self.assertEqual(res.status, "UNKNOWN")
        self.assertFalse(res.has_incumbent)
        self.assertFalse(res.is_proven_optimal)
        self.assertIn("尚無可行解", res.status_label)
        self.assertEqual(res.complete_clinics, 0)
        self.assertEqual(res.total_clinics, 135)
        self.assertEqual(len(res.gaps), 135)

    def test_50_r07_late_worker_discarded_when_adjacent_month_changes(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DoctorRule, state_path_for_month
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            rules = {"K": DoctorRule(code="K", name="DrK", color="#018B00", min_staff=1, desired_staff=1, min_independent=1)}
            assts = {"Aria": Assistant(name="Aria", is_independent=True, qualified_doctors=["K"])}
            dec_st = AppState(
                year=2026,
                month=12,
                doctor_rules=rules,
                assistants=assts,
                clinics=[ClinicSession(id="2026-12-31_AM_K", date="2026-12-31", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1)],
            )
            save_state(dec_st, str(state_path_for_month(root, 2026, 12)))
            jan_st = AppState(
                year=2027,
                month=1,
                doctor_rules=rules,
                assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()},
                clinics=[ClinicSession(id="2027-01-01_AM_K", date="2027-01-01", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1)],
            )
            save_state(jan_st, str(state_path_for_month(root, 2027, 1)))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                old_res = win.run_solve(show_popup=False)
                self.assertIsNotNone(old_res)
                # Mutate adjacent Dec month AFTER snapshot was solved
                dec_st.clinics[0].locked_assistants = ["Aria"]
                save_state(dec_st, str(state_path_for_month(root, 2026, 12)))

                late_res = copy.deepcopy(old_res)
                late_res.solved_at = "2099-09-09T09:09:09"
                win._on_worker_finished(2027, 1, old_res.input_fingerprint, late_res, old_res)
                self.assertNotEqual(win.result.solved_at, "2099-09-09T09:09:09")
            finally:
                win.close()

    def test_51_r08_load_adjacent_month_states_works(self):
        from dental_scheduler.models import state_path_for_month
        from dental_scheduler.solver import load_adjacent_month_states

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            feb = create_demo_state()
            feb.year, feb.month, feb.clinics = 2027, 2, []
            save_state(feb, str(state_path_for_month(root, 2027, 2)))
            adj = load_adjacent_month_states(st, root)
            self.assertEqual([(a.year, a.month) for a in adj], [(2027, 2)])

    def test_52_r09_low_level_pdf_and_print_guard_unverified_and_stale(self):
        import copy
        import sys
        from PySide6 import QtPrintSupport, QtWidgets
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog, export_schedule_pdf, render_schedule_to_printer

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=5.0)
        res_unverified = copy.deepcopy(res)
        res_unverified.input_fingerprint = ""
        res_no_ext = copy.deepcopy(res)
        res_no_ext.external_fingerprint = ""

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_out = Path(tmpdir) / "blocked.pdf"
            for bad_res in (res_unverified, res_no_ext):
                with self.assertRaises(ValueError):
                    export_schedule_pdf(st, bad_res, str(pdf_out))
                self.assertFalse(pdf_out.exists())
                printer = QtPrintSupport.QPrinter()
                with self.assertRaises(ValueError):
                    render_schedule_to_printer(printer, st, bad_res)
                parent_w = QtWidgets.QWidget()
                with self.assertRaises(ValueError):
                    PrintPreviewDialog(parent_w, st, bad_res)
                parent_w.deleteLater()

    def test_53_final_reaudit_run_solve_timeout_and_failure_never_return_stale(self):
        import sys
        import time
        from unittest.mock import patch
        from PySide6 import QtWidgets
        from dental_scheduler.models import check_result_freshness, create_demo_state, save_state
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import solve_schedule as real_solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            st.clinics = st.clinics[:1]
            save_state(st, root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                old = win.run_solve(time_limit_sec=1.0)
                self.assertIsNotNone(old)

                win.state.assistants["Aria"].can_morning = False

                def _slow_solve(state, **kw):
                    time.sleep(1.5)
                    return real_solve_schedule(state, **kw)

                with patch("dental_scheduler.qt_ui.main_window.solve_schedule", side_effect=_slow_solve):
                    ret = win.run_solve(time_limit_sec=0.001, wait_timeout_ms=250)
                    self.assertIsNone(ret)
                    self.assertTrue(win._is_solving)
                    done = win.wait_for_solve(timeout_ms=5000)
                    self.assertTrue(done)
                    self.assertFalse(win._is_solving)
                    self.assertIsNot(win.result, old)
                    self.assertEqual(
                        check_result_freshness(
                            win.state, win.result, adjacent_states=win._adjacent_month_states()
                        )[0],
                        "fresh",
                    )

                win.state.assistants["Aria"].can_afternoon = False
                with patch(
                    "dental_scheduler.qt_ui.main_window.solve_schedule",
                    side_effect=RuntimeError("simulated solver failure"),
                ):
                    ret_fail = win.run_solve(time_limit_sec=1.0, wait_timeout_ms=5000)
                    self.assertIsNone(ret_fail)
                    self.assertIn("simulated solver failure", win._last_async_error or "")
            finally:
                if win._is_solving:
                    win._cancel_solve_event.set()
                    win.wait_for_solve(timeout_ms=5000)
                win.close()
                app.processEvents()

    def test_54_single_instance_guard_and_startup_splash(self):
        import sys
        import time
        import uuid
        from PySide6 import QtCore, QtWidgets
        from app_startup import (
            SingleInstanceGuard,
            StartupSplashScreen,
            wait_remaining_splash,
        )

        mutex_name = f"Local\\DentalTest_{uuid.uuid4().hex}"
        g1 = SingleInstanceGuard(mutex_name=mutex_name)
        g2 = SingleInstanceGuard(mutex_name=mutex_name)
        g3 = SingleInstanceGuard(mutex_name=mutex_name)
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g2.acquire())
            g1.release()
            self.assertTrue(g3.acquire())
        finally:
            g1.release()
            g2.release()
            g3.release()

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        splash = StartupSplashScreen()
        try:
            splash.show()
            app.processEvents()
            self.assertEqual(splash.title_label.text(), "智慧牙科助理排班系統")
            self.assertEqual(splash.edition_label.text(), "佳禾牙醫體系特供版")
            sub = splash.subtitle_label.text()
            self.assertIn("Windows 專用", sub)
            self.assertIn("不需聯網", sub)
            self.assertIn("不會外泄隱私", sub)
            meta = splash.meta_label.text()
            self.assertIn("1.4", meta)
            self.assertIn("羅崇晉", meta)

            # Verify changelog box ('排班規則開宗明義（v1.4）') & bottom-right '我知道了' button gate
            self.assertIn("開宗明義", splash.changelog_title_label.text())
            self.assertIn("v1.4", splash.changelog_title_label.text())
            changelog_txt = splash.changelog_box.toPlainText()
            self.assertIn("v1.4", changelog_txt)
            self.assertIn("排休", changelog_txt)
            self.assertIn("特休", changelog_txt)
            self.assertIn("值日生", changelog_txt)
            self.assertIn("A4 直式", changelog_txt)
            self.assertEqual(splash.btn_start.text(), "我知道了")
            self.assertFalse(splash.btn_start.isEnabled())

            splash.set_ready(True)
            app.processEvents()
            self.assertTrue(splash.btn_start.isEnabled())
            self.assertIn("我知道了", splash.status_label.text())

            t0 = time.monotonic()
            wait_remaining_splash(t0, min_seconds=0.05)
            self.assertGreaterEqual(time.monotonic() - t0, 0.03)

            QtCore.QTimer.singleShot(30, splash.btn_start.click)
            proceed = splash.wait_for_start()
            self.assertTrue(proceed)
        finally:
            splash.close()
            splash.deleteLater()
            app.processEvents()

        # Closing splash without clicking '開始排班' returns False
        splash2 = StartupSplashScreen()
        try:
            splash2.show()
            splash2.set_ready(True)
            app.processEvents()
            QtCore.QTimer.singleShot(30, splash2.close)
            self.assertFalse(splash2.wait_for_start())
        finally:
            splash2.close()
            splash2.deleteLater()
            app.processEvents()


class TestWeekly12SpecAcceptance(unittest.TestCase):
    """Comprehensive acceptance tests for Weekly-12, Dr.I, Sun-Sat 4-week cycles, A4 paper PDF/Excel & GUI E2E."""

    @staticmethod
    def _build_complete_sun_sat_state(
        week_keys: list[str],
        assistant_names: list[str],
        clinics_per_day: int = 3,
        holidays: dict[str, str] | None = None,
        desired_staff: int = 1,
        min_staff: int = 1,
    ):
        import datetime as dt
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DOCTOR_PALETTE,
            DoctorRule,
            add_clinic_session,
            week_workdates_mon_sat,
        )

        first_d = dt.date.fromisoformat(week_keys[0])
        rules = {
            "K": DoctorRule(code="K", name="郭俊良", color=DOCTOR_PALETTE["K"]["solid"], min_staff=min_staff, desired_staff=desired_staff, min_independent=1),
            "C": DoctorRule(code="C", name="張齡之", color=DOCTOR_PALETTE["C"]["solid"], min_staff=min_staff, desired_staff=desired_staff, min_independent=1),
            "N": DoctorRule(code="N", name="鈕憶華", color=DOCTOR_PALETTE["N"]["solid"], min_staff=min_staff, desired_staff=desired_staff, min_independent=1),
            "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=min_staff, desired_staff=desired_staff, min_independent=1),
            "P": DoctorRule(code="P", name="張沛縈", color=DOCTOR_PALETTE["P"]["solid"], min_staff=min_staff, desired_staff=desired_staff, min_independent=1),
        }
        assts = {
            name: Assistant(
                name=name,
                active=True,
                is_independent=True,
                qualified_doctors=["K", "C", "N", "I", "P"],
                can_morning=True,
                can_afternoon=True,
                can_evening=True,
                can_duty=True,
                daily_max_hours=9.0,
                weekly_max_hours=40.0,
                weekly_target_clinics=12,
            )
            for name in assistant_names
        }
        st = AppState(
            year=first_d.year,
            month=first_d.month,
            is_demo_data=False,
            is_trial_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants=assts,
            holiday_dates=dict(holidays or {}),
        )
        for ck in list(st.counting_rules.keys()):
            if ck.endswith("_confirmed"):
                st.counting_rules[ck] = True
        period_slots = [
            ("AM", "K", "09:00", "12:00"),
            ("PM", "I", "14:00", "16:30"),
            ("EVE", "C", "18:00", "21:00"),
        ]
        for wk in week_keys:
            for d_str in week_workdates_mon_sat(wk):
                wd = dt.date.fromisoformat(d_str).weekday()
                day_slots = (
                    [("AM", "K", "09:00", "11:00"), ("AM", "C", "11:00", "13:00"), ("PM", "P", "14:00", "17:00")]
                    if wd == 5
                    else period_slots
                )
                for idx in range(clinics_per_day):
                    per, doc, s_t, e_t = day_slots[idx % len(day_slots)]
                    add_clinic_session(st, d_str, per, doc, s_t, e_t)
        return st

    def test_w01_dr_k_1630_consistency_across_all_views_and_narrow_window(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=True, show_error_popup=False)
            try:
                win.set_zoom_scale(1.20)
                win.resize(1366, 864)
                app.processEvents()
                self.assertLessEqual(win.minimumSizeHint().width(), 1440)

                # 1) Doctor Calendar chip for 2027-01-04 shows Dr.K 16:30
                jan4_cell = win.calendar_tab._doctor_cells["2027-01-04"]
                chip_texts = [b.text() for b in jan4_cell.findChildren(QtWidgets.QPushButton)]
                self.assertTrue(any("Dr.K" in t and "16:30" in t for t in chip_texts), chip_texts)

                # 2) Weekly Schedule Tab shows Dr.K & 16:30 for week 2027-01-03
                win.schedule_tab.focus_week("2027-01-03")
                app.processEvents()
                sched_lbls = [lbl.text() for lbl in win.schedule_tab.wk_inner.findChildren(QtWidgets.QLabel)]
                self.assertTrue(any("16:30" in t for t in sched_lbls))
                self.assertTrue(any("Dr.K" in t for t in sched_lbls))

                # 3) Print Preview HTML & Excel show Dr.K and 16:30 consistently
                html = generate_printable_html(win.state, win.result, week_keys=["2027-01-03"])
                self.assertIn("Dr.K", html)
                self.assertIn("16:30", html)

                xlsx = Path(tmpdir) / "k1630.xlsx"
                export_schedule_to_excel(win.state, win.result, xlsx)
                wb = load_workbook(xlsx)
                ws_text = "\n".join(
                    str(c.value) for row in wb["週班表"].iter_rows() for c in row if c.value is not None
                )
                self.assertIn("Dr.K", ws_text)
                self.assertIn("16:30", ws_text)
                wb.close()
            finally:
                win.close()

    def test_w02_multiweek_a4_pdf_and_excel_plus_saturday_eve_bottom_summary(self):
        import sys
        from PySide6 import QtCore, QtGui, QtPdf, QtWidgets
        from dental_scheduler.models import ClinicSession
        from dental_scheduler.print_sheet import build_weekly_sheet_data, export_weeks_pdf, generate_printable_html

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        st = create_demo_state()
        # Add 1 non-independent gap so gap text appears in weekly paper sheet
        st.get_clinic("2027-01-04_AM_I").cancelled = True
        for a in st.active_assistants():
            if a.is_independent:
                st.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))
        res = solve_schedule(st, time_limit_sec=10.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1) Multi-week (2 weeks) A4 portrait PDF -> strictly 2 pages
            pdf2 = Path(tmpdir) / "two_weeks.pdf"
            export_weeks_pdf(st, res, pdf2, week_keys=["2027-01-03", "2027-01-10"])
            buf2 = QtCore.QBuffer()
            buf2.setData(QtCore.QByteArray(pdf2.read_bytes()))
            buf2.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
            doc = QtPdf.QPdfDocument()
            try:
                doc.load(buf2)
                self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                self.assertEqual(doc.pageCount(), 2)
                for p_idx in range(2):
                    sz = doc.pagePointSize(p_idx)
                    self.assertAlmostEqual(sz.width(), 595.0, delta=3.0)
                    self.assertAlmostEqual(sz.height(), 842.0, delta=3.0)
                    img = doc.render(p_idx, QtCore.QSize(595, 842))
                    self.assertFalse(img.isNull())
            finally:
                doc.close()
                buf2.close()

            html2 = generate_printable_html(st, res, week_keys=["2027-01-03", "2027-01-10"])
            for expected in ("Dr.K", "Dr.C", "Dr.N", "Dr.I", "Dr.I 林依靜", "Dr.P", "值日生", "實排", "試排試算（未經正式驗證）", "#DCFCE7", "#FCE7F3", "#FFEDD5", "#F3E8FF", "#E0F2FE"):
                self.assertIn(expected, html2)
            self.assertIn('<span class="role-lbl">值日生：</span></td>', html2)
            self.assertIn('<span class="role-lbl">櫃檯：</span></td>', html2)
            self.assertNotIn("櫃台", html2)

            # Excel export matches layout, A4 portrait, page breaks, visible full name, blank 值日生/櫃檯 write-in
            xlsx2 = Path(tmpdir) / "two_weeks.xlsx"
            export_schedule_to_excel(st, res, xlsx2, week_keys=["2027-01-03", "2027-01-10"])
            wb = load_workbook(xlsx2)
            ws1 = wb["週班表"]
            self.assertEqual(int(ws1.page_setup.paperSize), int(ws1.PAPERSIZE_A4))
            self.assertEqual(ws1.page_setup.orientation, ws1.ORIENTATION_PORTRAIT)
            self.assertGreaterEqual(len(ws1.row_breaks.brk), 1)
            ws1_vals = [str(c.value) for r in ws1.iter_rows() for c in r if c.value is not None]
            all_ws1 = "\n".join(ws1_vals)
            self.assertIn("值日生：", ws1_vals)
            self.assertIn("櫃檯：", ws1_vals)
            self.assertFalse(any(v.startswith("值日生：") and len(v) > len("值日生：") for v in ws1_vals))
            self.assertFalse(any(v.startswith("櫃檯：") and len(v) > len("櫃檯：") for v in ws1_vals))
            self.assertIn("Dr.I 林依靜", all_ws1)
            self.assertIn("試排試算（未經正式驗證）", all_ws1)
            self.assertNotIn("櫃台", all_ws1)
            wb.close()

            # 2) Saturday EVE MUST be rejected; Saturday AM+PM week keeps summary in sat_eve slot on 1 A4 page
            st_sat_locked = create_demo_state()
            with self.assertRaises(ValueError):
                add_clinic_session(st_sat_locked, "2027-01-09", "EVE", "K", "18:00", "20:30")
            sat_path = Path(tmpdir) / "sat_am_pm_state.json"
            save_state(st_sat_locked, sat_path)
            st_sat_locked = load_state(sat_path)
            res_sat = solve_schedule(st_sat_locked, time_limit_sec=10.0)
            wdata_sat = build_weekly_sheet_data(st_sat_locked, res_sat, "2027-01-03")
            self.assertFalse(wdata_sat["sat_has_eve"])
            self.assertEqual(wdata_sat["summary_placement"], "sat_eve")

            pdf_sat = Path(tmpdir) / "sat_am_pm.pdf"
            export_weeks_pdf(st_sat_locked, res_sat, pdf_sat, week_keys=["2027-01-03"])
            buf_sat = QtCore.QBuffer()
            buf_sat.setData(QtCore.QByteArray(pdf_sat.read_bytes()))
            buf_sat.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
            doc_sat = QtPdf.QPdfDocument()
            try:
                doc_sat.load(buf_sat)
                self.assertEqual(doc_sat.error(), QtPdf.QPdfDocument.Error.None_)
                self.assertEqual(doc_sat.pageCount(), 1)
            finally:
                doc_sat.close()
                buf_sat.close()

    def test_w03_legacy_counter_archive_excluded_from_ui_solver_and_exports(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.dialogs import ClinicEditorDialog, DayClinicsDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        base = create_demo_state().to_dict()
        base["schema_version"] = 2
        base["role_rules"]["AM_counter"] = {
            "role_type": "counter",
            "label": "櫃台",
            "period": "AM",
            "status": "enabled",
            "required_count": 1,
            "allow_concurrent_chairside": False,
            "start_time": "09:00",
            "end_time": "12:00",
        }
        base["role_locks"]["2027-01-04_AM_counter"] = ["Aria"]
        base["last_result"] = {
            "solved_at": "2027-01-01T10:00:00",
            "status": "OPTIMAL",
            "role_assignments": {"2027-01-04_AM_counter": ["Aria"]},
            "gaps": [
                {"task_id": "2027-01-05_AM_counter", "role_type": "counter", "summary": "櫃檯缺 1 人"}
            ],
        }
        migrated = AppState.from_dict(base)
        self.assertGreaterEqual(len(migrated.legacy_counter_records), 4)
        self.assertNotIn("AM_counter", migrated.role_rules)
        self.assertNotIn("2027-01-04_AM_counter", migrated.role_locks)
        self.assertNotIn("2027-01-04_AM_counter", migrated.last_result.get("role_assignments", {}))

        res = solve_schedule(migrated, time_limit_sec=10.0)
        self.assertFalse(any("counter" in k for k in res.role_assignments))
        self.assertFalse(any("counter" in g.task_id for g in res.gaps))

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            save_state(migrated, Path(tmpdir) / "state.json")
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.history_tab.refresh()
                self.assertGreaterEqual(win.history_tab.legacy_counter_table.rowCount(), 4)
                self.assertIn("舊版櫃檯紀錄", win.history_tab.legacy_counter_count_lbl.text())

                # Zero counter controls in SettingsTab, DoctorMaintTab, DayClinicsDialog, ClinicEditorDialog
                settings_lbls = [w.text() for w in win.settings_tab.findChildren(QtWidgets.QWidget) if hasattr(w, "text")]
                self.assertFalse(any("櫃台" in t or "櫃檯" in t for t in settings_lbls))
                day_dlg = DayClinicsDialog(win, "2027-01-04", win.state, res, lambda _: None)
                day_txt = " ".join(w.text() for w in day_dlg.findChildren(QtWidgets.QWidget) if hasattr(w, "text"))
                self.assertNotIn("櫃台", day_txt)
                self.assertNotIn("櫃檯", day_txt)
                day_dlg.close()

                c_dlg = ClinicEditorDialog(win, win.state, res, lambda _: None, clinic=win.state.clinics[0])
                c_txt = " ".join(w.text() for w in c_dlg.findChildren(QtWidgets.QWidget) if hasattr(w, "text"))
                self.assertNotIn("櫃台", c_txt)
                self.assertNotIn("櫃檯", c_txt)
                c_dlg.close()

                # Exports contain zero automated counter text; weekly sheet only has blank write-in 櫃檯：
                html = generate_printable_html(win.state, res, week_keys=["2027-01-03"])
                self.assertNotIn("櫃台", html)
                self.assertIn('<span class="role-lbl">值日生：</span></td>', html)
                self.assertIn('<span class="role-lbl">櫃檯：</span></td>', html)
                xlsx = Path(tmpdir) / "no_counter.xlsx"
                export_schedule_to_excel(win.state, res, xlsx)
                wb = load_workbook(xlsx)
                for sname in wb.sheetnames:
                    svals = [str(c.value) for r in wb[sname].iter_rows() for c in r if c.value is not None]
                    stxt = "\n".join(svals)
                    self.assertNotIn("櫃台", stxt)
                    if sname == "週班表":
                        self.assertIn("值日生：", svals)
                        self.assertIn("櫃檯：", svals)
                        self.assertFalse(any(v.startswith("櫃檯：") and len(v) > len("櫃檯：") for v in svals))
                    else:
                        self.assertNotIn("櫃檯", stxt)
                wb.close()
            finally:
                win.close()

    def test_w04_weekly12_one_scheduled_off_and_three_annual_leaves(self):
        from dental_scheduler.models import set_assistant_annual_leave, set_assistant_scheduled_off, set_week_locked

        # Build 2 assistants x 1 complete week (2027-01-03..2027-01-09) with enough daily slots
        # Case A: 1 purple 排休 + 0 red 特休 -> 12 clinics; Case B: 1 purple 排休 + 3 red 特休 -> 6 clinics
        st = self._build_complete_sun_sat_state(["2027-01-03"], ["Aria", "Mia"], clinics_per_day=3, desired_staff=2, min_staff=1)
        set_assistant_scheduled_off(st.assistants["Mia"], "2027-01-04", True)
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
        set_week_locked(st, "2027-01-03", True)
        res_a = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_a.formal_passed, res_a.formal_status_message)
        for s in res_a.assistant_stats["Aria"].shifts:
            self.assertNotEqual(s["date"], "2027-01-04")
        self.assertEqual(res_a.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-03"], 12)
        self.assertEqual(res_a.assistant_stats["Mia"].sun_sat_weekly_clinics["2027-01-03"], 12)

        # Case B: Aria adds 3 red 特休 (Tue/Thu/Sat), leaving Wed & Fri (6 clinics total)
        for d in ("2027-01-05", "2027-01-07", "2027-01-09"):
            set_assistant_annual_leave(st.assistants["Aria"], d, True)
        res_b = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_b.formal_passed, res_b.formal_status_message)
        blocked = {"2027-01-04", "2027-01-05", "2027-01-07", "2027-01-09"}
        for s in res_b.assistant_stats["Aria"].shifts:
            self.assertNotIn(s["date"], blocked)
        self.assertEqual(res_b.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-03"], 6)
        row_aria = next(r for r in res_b.weekly_quota_rows if r["assistant_name"] == "Aria" and r["week_key"] == "2027-01-03")
        self.assertEqual(row_aria["annual_credit"], 6)
        self.assertEqual(row_aria["required_clinics"], 6)
        self.assertEqual(row_aria["actual_clinics"], 6)

    def test_w05_six_day_full_week_annual_leave(self):
        from dental_scheduler.models import (
            compute_assistant_week_quota,
            find_missing_weekly_offs,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            set_national_holiday,
            set_week_locked,
            validate_schedule_inputs,
            week_workdates_mon_sat,
        )

        st = self._build_complete_sun_sat_state(["2027-01-03"], ["Aria", "Mia"], clinics_per_day=3, desired_staff=2, min_staff=1)
        set_assistant_scheduled_off(st.assistants["Mia"], "2027-01-04", True)
        for d_str in week_workdates_mon_sat("2027-01-03"):
            set_assistant_annual_leave(st.assistants["Aria"], d_str, True)
        set_week_locked(st, "2027-01-03", True)

        q = compute_assistant_week_quota(st, st.assistants["Aria"], "2027-01-03")
        self.assertTrue(q.is_full_week_annual_leave)
        self.assertEqual(q.annual_leave_days, 6)
        self.assertEqual(q.annual_credit, 12)
        self.assertEqual(q.required_clinics, 0)
        self.assertFalse(q.negative_target)
        self.assertIn("整週特休 0 診", q.formula_text)

        # Must NOT flag Aria as missing weekly off when all 6 Mon-Sat workdays are annual leave
        missing = find_missing_weekly_offs(st, ["2027-01-03"])
        self.assertFalse(any(m["assistant_name"] == "Aria" for m in missing), missing)

        res = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res.formal_passed, res.formal_status_message)
        self.assertEqual(res.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-03"], 0)
        self.assertEqual(res.assistant_stats["Aria"].shifts, [])

        # If a national holiday ALSO exists in that 6-day annual leave week -> raw_target=-2, clamps to 0 with non-blocking hint!
        set_national_holiday(st, "2027-01-08", True, "測試假日")
        val = validate_schedule_inputs(st, ["2027-01-03"])
        self.assertFalse(val.pending_confirmation_issues)
        self.assertTrue(any(i.code == "NEGATIVE_WEEKLY_TARGET" and i.severity == "warning" for i in val.issues))
        res_neg = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_neg.formal_passed, res_neg.formal_status_message)
        self.assertEqual(res_neg.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-03"], 0)

    def test_w06_shortfall_diagnostic_and_no_cross_week_compensation(self):
        from dental_scheduler.models import set_assistant_annual_leave, set_assistant_scheduled_off, set_week_locked

        # 2 weeks: wk1 (2027-01-03), wk2 (2027-01-10)
        st = self._build_complete_sun_sat_state(["2027-01-03", "2027-01-10"], ["Aria"], clinics_per_day=3, desired_staff=1, min_staff=1)
        # Cancel Saturday PM in wk1 so Fri(3) + Sat(2) = max 5 feasible clinics when Mon=排休, Tue-Thu=特休
        st.get_clinic("2027-01-09_PM_P").cancelled = True
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
        for d in ("2027-01-05", "2027-01-06", "2027-01-07"):
            set_assistant_annual_leave(st.assistants["Aria"], d, True)
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-11", True)
        set_week_locked(st, "2027-01-03", True)
        set_week_locked(st, "2027-01-10", True)

        res_formal = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03", "2027-01-10"])
        self.assertFalse(res_formal.formal_passed)
        self.assertIn("無法產生符合規則的正式班表", res_formal.formal_status_message)

        res_diag = solve_schedule(st, time_limit_sec=10.0, solve_mode="diagnostic", target_week_keys=["2027-01-03", "2027-01-10"])
        self.assertFalse(res_diag.formal_passed)
        self.assertTrue(res_diag.is_diagnostic)
        self.assertIn("無法產生符合規則的正式班表", res_diag.formal_status_message)
        wk1_row = next(r for r in res_diag.weekly_quota_rows if r["week_key"] == "2027-01-03")
        wk2_row = next(r for r in res_diag.weekly_quota_rows if r["week_key"] == "2027-01-10")
        self.assertEqual((wk1_row["required_clinics"], wk1_row["actual_clinics"], wk1_row["shortfall"]), (6, 5, 1))
        self.assertIn("應排 6、實排 5、差 1", wk1_row["summary_text"])
        self.assertEqual(wk2_row["actual_clinics"], 12)  # Extra capacity in wk2 NEVER compensates wk1

    def test_w07_holiday_weeks_two_holidays_cap_and_three_annual_plus_holiday(self):
        from dental_scheduler.models import compute_assistant_week_quota, set_assistant_annual_leave, set_assistant_scheduled_off, set_national_holiday, set_week_locked

        # Cycle 1 weeks: wk2 (2027-01-03, has 1 holiday) vs wk3 (2027-01-10, no holiday)
        st = self._build_complete_sun_sat_state(
            ["2027-01-03", "2027-01-10"],
            ["Aria", "Mia"],
            clinics_per_day=3,
            holidays={"2027-01-04": "測試國假"},
            desired_staff=2,
            min_staff=1,
        )
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
        set_assistant_scheduled_off(st.assistants["Mia"], "2027-01-04", True)
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-11", True)
        set_assistant_scheduled_off(st.assistants["Mia"], "2027-01-11", True)
        set_week_locked(st, "2027-01-03", True)
        set_week_locked(st, "2027-01-10", True)
        # Mia takes 1 annual leave in holiday week -> 12 - 2 - 2 = 8; Aria takes 0 -> 10; non-holiday week -> 12 each
        set_assistant_annual_leave(st.assistants["Mia"], "2027-01-05", True)
        res = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03", "2027-01-10"])
        self.assertTrue(res.formal_passed, res.formal_status_message)
        self.assertEqual(res.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-03"], 10)
        self.assertEqual(res.assistant_stats["Mia"].sun_sat_weekly_clinics["2027-01-03"], 8)
        self.assertEqual(res.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-10"], 12)
        self.assertEqual(res.assistant_stats["Mia"].sun_sat_weekly_clinics["2027-01-10"], 12)

        # Mark 2nd national holiday in same week -> cumulative holiday credit = 4 (12 - 4 = 8)!
        set_national_holiday(st, "2027-01-06", True, "第二國假")
        q_aria = compute_assistant_week_quota(st, st.assistants["Aria"], "2027-01-03")
        self.assertEqual(q_aria.holiday_credit, 4)
        self.assertEqual(q_aria.required_clinics, 8)
        set_national_holiday(st, "2027-01-06", False)

        # 3 annual leaves + national holiday in same week -> 12 - 6 - 2 = 4 clinics
        for d in ("2027-01-05", "2027-01-06", "2027-01-07"):
            set_assistant_annual_leave(st.assistants["Aria"], d, True)
        q_aria3 = compute_assistant_week_quota(st, st.assistants["Aria"], "2027-01-03")
        self.assertEqual(q_aria3.required_clinics, 4)

        # If remaining feasible slots < 4 (cancel Fri AM & PM -> only 4 left, cancel Sat AM -> only 3 slots left, one is an isolated Friday clinic)
        st.get_clinic("2027-01-08_AM_K").cancelled = True
        st.get_clinic("2027-01-08_PM_I").cancelled = True
        st.get_clinic("2027-01-09_AM_K").cancelled = True
        res_fail = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal")
        self.assertFalse(res_fail.formal_passed)
        res_diag = solve_schedule(st, time_limit_sec=10.0, solve_mode="diagnostic")
        row_a = next(r for r in res_diag.weekly_quota_rows if r["assistant_name"] == "Aria" and r["week_key"] == "2027-01-03")
        self.assertEqual((row_a["required_clinics"], row_a["actual_clinics"], row_a["shortfall"]), (4, 2, 2))

    def test_w08_gui_buttons_scheduled_off_and_annual_leave_lock_and_reload(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import is_assistant_cycle_locked
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                win.calendar_tab._on_leave_cell_clicked("2027-01-05")
                app.processEvents()

                self.assertIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
                lbl_off = win.calendar_tab._leave_cell_widgets["2027-01-05"]["badge_lbl"]
                self.assertEqual(lbl_off.text(), "排休")
                from dental_scheduler.qt_ui.theme import LEAVE_CATEGORY_STYLES
                self.assertIn(LEAVE_CATEGORY_STYLES["scheduled_off"]["solid_bg"], lbl_off.styleSheet())

                win.calendar_tab.btn_annual_leave.click()
                win.calendar_tab._on_leave_cell_clicked("2027-01-06")
                app.processEvents()

                self.assertIn("2027-01-06", win.state.assistants["Aria"].annual_leave_dates)
                lbl_ann = win.calendar_tab._leave_cell_widgets["2027-01-06"]["badge_lbl"]
                self.assertEqual(lbl_ann.text(), "特休")
                self.assertIn("#DC2626", lbl_ann.styleSheet())
                self.assertIn("10 診", win.calendar_tab.ws_metrics_lbl.text())

                # Select remaining 3 weekly 排休 (4/4 in Cycle 1) so cycle lock button enables & locks cleanly
                win.calendar_tab.btn_scheduled_off.click()
                for extra_off in ("2026-12-28", "2027-01-12", "2027-01-19"):
                    win.calendar_tab._on_leave_cell_clicked(extra_off)
                win.calendar_tab.set_selected_date("2027-01-05")
                win.calendar_tab.btn_lock_week.click()
                app.processEvents()
                self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", 1))
                self.assertIn("已鎖", win.calendar_tab.btn_lock_week.text())
                win.calendar_tab._on_leave_cell_clicked("2027-01-07")
                self.assertNotIn("2027-01-07", win.state.assistants["Aria"].scheduled_off_dates)

                res = win.run_solve(show_popup=False, solve_mode="trial")
                for s in res.assistant_stats["Aria"].shifts:
                    self.assertNotIn(s["date"], {"2027-01-05", "2027-01-06"})
                win.save_current_state()
            finally:
                win.close()

            # Reload in fresh MainWindow -> leaves & lock state persist cleanly
            win2 = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                self.assertIn("2027-01-05", win2.state.assistants["Aria"].scheduled_off_dates)
                self.assertIn("2027-01-06", win2.state.assistants["Aria"].annual_leave_dates)
                self.assertTrue(is_assistant_cycle_locked(win2.state, "Aria", 1))
            finally:
                win2.close()

    def test_w09_boundary_dates_and_cross_month_import_preserves_worked_shifts(self):
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            cycle_index_for_date,
            import_adjacent_month_file,
            is_week_data_complete,
            week_key_for_date,
        )

        self.assertEqual(week_key_for_date("2027-01-23"), "2027-01-17")
        self.assertEqual(cycle_index_for_date("2027-01-23"), 1)
        self.assertEqual(week_key_for_date("2027-01-24"), "2027-01-24")
        self.assertEqual(cycle_index_for_date("2027-01-24"), 2)

        for d in ("2026-12-27", "2026-12-28", "2026-12-31", "2027-01-01", "2027-01-02"):
            self.assertEqual(week_key_for_date(d), "2026-12-27")
            self.assertEqual(cycle_index_for_date(d), 1)

        jan = create_demo_state()
        dec_clinics = []
        dec_assigns = {}
        for d in ("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"):
            cid = f"{d}_AM_K"
            dec_clinics.append(
                ClinicSession(
                    id=cid,
                    date=d,
                    period="AM",
                    doctor_code="K",
                    start_time="09:00",
                    end_time="12:00",
                    min_staff=1,
                    desired_staff=1,
                    min_independent=1,
                )
            )
            dec_assigns[cid] = ["Aria"]
        dec_state = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D")},
            assistants={"Aria": Assistant(name="Aria", is_independent=True, qualified_doctors=["K"])},
            clinics=dec_clinics,
            last_result={"clinic_assignments": dec_assigns},
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            dec_path = Path(tmpdir) / "state_2026_12.json"
            save_state(dec_state, dec_path)
            summary = import_adjacent_month_file(jan, dec_path)
            self.assertEqual(summary["imported_clinics"], 4)
            self.assertEqual(summary["locked_clinics"], 4)

        comp, miss = is_week_data_complete(jan, "2026-12-27")
        self.assertTrue(comp, miss)
        for d in ("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"):
            c = jan.get_clinic(f"{d}_AM_K")
            self.assertIsNotNone(c)
            self.assertIn("Aria", c.locked_assistants)

        res = solve_schedule(jan, time_limit_sec=10.0, solve_mode="trial")
        for d in ("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"):
            self.assertIn("Aria", res.clinic_assignments[f"{d}_AM_K"])

    def test_w10_missing_weekly_off_indicator_and_lock_unlock_reload(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import find_missing_weekly_offs, is_assistant_cycle_locked
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                win.calendar_tab.set_selected_date("2027-01-05")
                app.processEvents()

                miss = find_missing_weekly_offs(win.state, ["2027-01-03"])
                self.assertTrue(any(m["assistant_name"] == "Aria" and m["week_key"] == "2027-01-03" for m in miss))
                miss_items = [win.calendar_tab.missing_off_list.item(i).text() for i in range(win.calendar_tab.missing_off_list.count())]
                self.assertTrue(any("Aria" in t for t in miss_items))

                # Select purple 排休 for Aria across all 4 weeks -> Aria disappears from missing list & 4/4 enables lock
                for off_d in ("2026-12-28", "2027-01-05", "2027-01-12", "2027-01-19"):
                    win.calendar_tab._on_leave_cell_clicked(off_d)
                app.processEvents()
                miss_after = find_missing_weekly_offs(win.state, ["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"])
                self.assertFalse(any(m["assistant_name"] == "Aria" for m in miss_after))

                # Lock -> unlock -> re-lock -> save -> reload
                win.calendar_tab.btn_lock_week.click()
                self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", 1))
                win.calendar_tab.btn_lock_week.click()
                self.assertFalse(is_assistant_cycle_locked(win.state, "Aria", 1))
                win.calendar_tab.btn_lock_week.click()
                win.save_current_state()
            finally:
                win.close()

            reloaded = load_state(root / "state.json")
            self.assertIn("2027-01-05", reloaded.assistants["Aria"].scheduled_off_dates)
            self.assertTrue(is_assistant_cycle_locked(reloaded, "Aria", 1))

    def test_w11_legacy_l_to_i_migration_and_full_name_lin_yijing_preserved(self):
        import json
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, SCHEMA_VERSION
        from dental_scheduler.qt_ui.dialogs import DayClinicsDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        legacy_raw = {
            "schema_version": 2,
            "year": 2027,
            "month": 1,
            "is_demo_data": True,
            "pending_dates": ["2027-01-31"],
            "doctor_rules": {
                "K": {"code": "K", "name": "郭俊良", "color": "#018B00", "min_staff": 2, "desired_staff": 2, "min_independent": 1},
                "L": {
                    "code": "L",
                    "name": "林依靜",
                    "color": "#EE7500",
                    "min_staff": 2,
                    "desired_staff": 2,
                    "min_independent": 1,
                    "preferred_assistants": ["Aria"],
                    "designated_candidates": ["Mia"],
                },
            },
            "clinics": [
                {
                    "id": "2027-01-04_AM_L",
                    "date": "2027-01-04",
                    "period": "AM",
                    "doctor_code": "L",
                    "start_time": "09:00",
                    "end_time": "12:00",
                    "min_staff": 2,
                    "desired_staff": 2,
                    "min_independent": 1,
                    "locked_assistants": ["Aria"],
                },
                {
                    "id": "2027-01-04_PM_L",
                    "date": "2027-01-04",
                    "period": "PM",
                    "doctor_code": "L",
                    "start_time": "14:00",
                    "end_time": "16:30",
                    "min_staff": 2,
                    "desired_staff": 2,
                    "min_independent": 1,
                },
            ],
            "assistants": {
                "Aria": {
                    "name": "Aria",
                    "active": True,
                    "qualified_doctors": ["K", "L"],
                    "preferred_doctors": ["L"],
                    "preferred_pairings": ["L"],
                    "is_independent": True,
                },
                "Mia": {
                    "name": "Mia",
                    "active": True,
                    "qualified_doctors": ["K", "L"],
                    "is_independent": True,
                },
            },
            "last_result": {
                "solved_at": "2027-01-01T08:00:00",
                "status": "OPTIMAL",
                "clinic_assignments": {"2027-01-04_AM_L": ["Aria", "Mia"]},
                "assistant_stats": {
                    "Aria": {
                        "name": "Aria",
                        "shifts": [
                            {"task_id": "2027-01-04_AM_L", "date": "2027-01-04", "period": "AM", "target_label": "L 林依靜 早診"}
                        ],
                    }
                },
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_path = root / "state.json"
            st_path.write_text(json.dumps(legacy_raw, ensure_ascii=False), encoding="utf-8")

            migrated = load_state(st_path)
            self.assertEqual(migrated.schema_version, SCHEMA_VERSION)
            self.assertNotIn("L", migrated.doctor_rules)
            self.assertIn("I", migrated.doctor_rules)
            self.assertEqual(migrated.doctor_rules["I"].name, "林依靜")
            self.assertEqual(migrated.doctor_rules["I"].preferred_assistants, ["Aria"])
            self.assertEqual(migrated.doctor_rules["I"].designated_candidates, ["Mia"])
            self.assertEqual(migrated.assistants["Aria"].qualified_doctors, ["K", "I"])
            self.assertEqual(migrated.assistants["Aria"].preferred_doctors, ["I"])
            self.assertEqual(migrated.assistants["Aria"].preferred_pairings, ["I"])

            c_i = migrated.get_clinic("2027-01-04_AM_I")
            self.assertIsNotNone(c_i)
            self.assertEqual(c_i.doctor_code, "I")
            self.assertEqual(c_i.locked_assistants, ["Aria"])
            self.assertIsNone(migrated.get_clinic("2027-01-04_AM_L"))

            sh_aria = migrated.last_result["assistant_stats"]["Aria"]["shifts"][0]
            self.assertEqual(sh_aria["task_id"], "2027-01-04_AM_I")
            self.assertEqual(sh_aria["target_label"], "Dr.I 林依靜 早診")

            # Save and reload via MainWindow
            save_state(migrated, st_path)
            app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                self.assertEqual(win.state.doctor_rules["I"].name, "林依靜")
                res = win.run_solve(show_popup=False, solve_mode="trial")
                self.assertIn("2027-01-04_AM_I", res.clinic_assignments)
                self.assertIn("Aria", res.clinic_assignments["2027-01-04_AM_I"])

                # DoctorMaintTab & DayClinicsDialog show "Dr.I 林依靜"
                win.doctor_maint_tab.refresh()
                self.assertIn("I", win.doctor_maint_tab._doc_btns)
                self.assertIn("林依靜", win.doctor_maint_tab._doc_btns["I"].text())
                dlg = DayClinicsDialog(win, "2027-01-04", win.state, res, lambda _: None)
                dlg_txt = " ".join(w.text() for w in dlg.findChildren(QtWidgets.QLabel))
                self.assertIn("Dr.I 林依靜", dlg_txt)
                self.assertNotIn("Dr.L", dlg_txt)
                dlg.close()

                # Weekly Schedule & Excel show Dr.I and Dr.I 林依靜
                xlsx = root / "migrated.xlsx"
                export_schedule_to_excel(win.state, res, xlsx)
                wb = load_workbook(xlsx)
                det_txt = "\n".join(str(c.value) for r in wb["逐診明細"].iter_rows() for c in r if c.value is not None)
                wk_txt = "\n".join(str(c.value) for r in wb["週班表"].iter_rows() for c in r if c.value is not None)
                self.assertIn("Dr.I 林依靜", det_txt)
                self.assertIn("Dr.I", wk_txt)
                self.assertNotIn("Dr.L", det_txt + wk_txt)
                wb.close()
            finally:
                win.close()

    def test_w12_full_gui_e2e_formal_fail_diagnostic_export_and_counting_rules(self):
        import sys
        from PySide6 import QtCore, QtPdf, QtWidgets
        from dental_scheduler.models import set_assistant_scheduled_off
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog, export_weeks_pdf

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) Set 4/4 cycle leave & lock via Assistant Calendar, run formal solve -> fails on 135-clinic Cycle 1 (missing teammates)
                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                for off_d in ("2026-12-28", "2027-01-05", "2027-01-12", "2027-01-19"):
                    win.calendar_tab._on_leave_cell_clicked(off_d)
                win.calendar_tab.btn_lock_week.click()
                app.processEvents()

                res_f = win.run_solve(show_popup=False, solve_mode="formal")
                self.assertIsNotNone(res_f)
                self.assertFalse(res_f.formal_passed)
                self.assertIn("無法產生符合規則的正式班表", res_f.formal_status_message)

                # 2) Trigger diagnostic solve from GapsTab -> updates shortfall & gap tables
                win.gaps_tab.refresh()
                self.assertIn("無法產生符合規則的正式班表", win.gaps_tab.formal_banner_lbl.text())
                res_d = win.run_solve(show_popup=False, solve_mode="diagnostic")
                self.assertTrue(res_d.is_diagnostic)
                win.gaps_tab.chk_only_shortfalls.setChecked(False)
                app.processEvents()
                self.assertGreater(win.gaps_tab.quota_shortfall_table.rowCount(), 0)

                # 3) Excel + PrintPreview focus_week + PDF export + save/reload
                xlsx = root / "e2e.xlsx"
                win.export_excel(str(xlsx))
                self.assertTrue(xlsx.exists())

                dlg = PrintPreviewDialog(win, win.state, win.result, adjacent_states=win._adjacent_month_states(), initial_week_key="2027-01-03")
                self.assertEqual(dlg.selected_week_key, "2027-01-03")
                dlg.close()

                pdf = root / "e2e.pdf"
                export_weeks_pdf(win.state, win.result, pdf, week_keys=["2027-01-03", "2027-01-10"])
                buf = QtCore.QBuffer()
                buf.setData(QtCore.QByteArray(pdf.read_bytes()))
                buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
                doc = QtPdf.QPdfDocument()
                try:
                    doc.load(buf)
                    self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                    self.assertEqual(doc.pageCount(), 2)
                finally:
                    doc.close()
                    buf.close()

                # 4) Counting rules UI in SettingsTab -> 4 active rules cleanly (duty_counts retired & False)
                win.settings_tab.cb_handoff_1630.setCurrentIndex(1)  # "combined"
                win.settings_tab.save_counting_rules(show_popup=False)
                self.assertEqual(win.state.counting_rules["handoff_1630_count_mode"], "combined")
                self.assertFalse(win.state.counting_rules["duty_counts_as_clinic"])
                self.assertTrue(win.state.counting_rules["duty_counts_as_clinic_confirmed"])
                win.save_current_state()
            finally:
                win.close()

            # Verify handoff_1630 combined counts Dr.I PM (14:00-16:30) + Dr.K PM (16:30-18:00) as 1 clinic
            st_h = self._build_complete_sun_sat_state(["2027-01-03"], ["Aria"], clinics_per_day=3, desired_staff=1, min_staff=1)
            set_assistant_scheduled_off(st_h.assistants["Aria"], "2027-01-04", True)
            # Replace 2027-01-05 PM with Dr.I (14:00-16:30) + Dr.K (16:30-18:00) locked to Aria
            from dental_scheduler.models import add_clinic_session
            k_1630 = add_clinic_session(st_h, "2027-01-05", "PM", "K", "16:30", "18:00")
            i_pm = st_h.get_clinic("2027-01-05_PM_I")
            i_pm.locked_assistants = ["Aria"]
            k_1630.locked_assistants = ["Aria"]

            res_sep = solve_schedule(st_h, time_limit_sec=10.0, solve_mode="trial")
            row_sep = next(r for r in res_sep.weekly_quota_rows if r["week_key"] == "2027-01-03")

            st_h.counting_rules["handoff_1630_count_mode"] = "combined"
            res_comb = solve_schedule(st_h, time_limit_sec=10.0, solve_mode="trial")
            row_comb = next(r for r in res_comb.weekly_quota_rows if r["week_key"] == "2027-01-03")
            self.assertLessEqual(row_comb["actual_clinics"], len(res_comb.assistant_stats["Aria"].shifts) - 1)
            self.assertGreaterEqual(len(res_comb.assistant_stats["Aria"].shifts), row_comb["actual_clinics"] + 1)


class TestDoctorPreferencesAndDrK4Acceptance(unittest.TestCase):
    """Acceptance tests for Antigravity_Doctor_Assistant_Preferences.md + Linda trainee + UI orientation/tabs."""

    def test_p01_doctor_rules_dialogs_and_pending_notes_preserved(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import format_clinic_staff_requirement
        from dental_scheduler.qt_ui.dialogs import ClinicEditorDialog, DayClinicsDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        self.assertEqual(format_clinic_staff_requirement(4, 4, 2, "K"), "需至少 4 位（可加派），指定名單至少 2 位")
        self.assertEqual(format_clinic_staff_requirement(2, 3, 0, "C"), "需 2～3 位（可加派）")
        self.assertEqual(format_clinic_staff_requirement(2, 2, 0, "I"), "需至少 2 位（可加派）")

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=True, show_error_popup=False)
            try:
                # 1) Doctor Rules tab shows exact requirements, designated candidates & pairing preferences
                win.settings_tab.refresh()
                doc_texts = " ".join(
                    w.title() if isinstance(w, QtWidgets.QGroupBox) else w.text()
                    for w in win.settings_tab.doc_body.findChildren(QtWidgets.QWidget)
                    if isinstance(w, (QtWidgets.QGroupBox, QtWidgets.QLabel))
                )
                self.assertIn("需至少 4 位（可加派），指定名單至少 2 位", doc_texts)
                self.assertIn("Emily、Zoey、Anny、Ruby", doc_texts)
                self.assertIn("需 2～3 位（可加派）", doc_texts)
                self.assertIn("Aria、Mia", doc_texts)
                self.assertIn("Oreo、Nora", doc_texts)
                self.assertIn("Lily、Anny、Ruby", doc_texts)

                # 2) Assistants tab displays Linda as inactive + trainee & Lily/Ruby pending notes
                rows_by_name = {}
                for r in range(win.settings_tab.asst_table.rowCount()):
                    nm = win.settings_tab.asst_table.item(r, 0).text()
                    rows_by_name[nm] = [
                        win.settings_tab.asst_table.item(r, c).text()
                        if win.settings_tab.asst_table.item(r, c) is not None
                        else ""
                        for c in range(win.settings_tab.asst_table.columnCount())
                    ]
                self.assertEqual(rows_by_name["Linda"][1], "停用")
                self.assertIn("見習", rows_by_name["Linda"][2])
                self.assertEqual(len(rows_by_name["Linda"]), 9)
                self.assertIn("值日生", rows_by_name["Linda"][8])
                self.assertIn("週六不上班", rows_by_name["Lily"][8])
                self.assertIn("早、午班", rows_by_name["Ruby"][8])
                # Retired duty UI options are absent from SettingsTab
                s_headers = [win.settings_tab.asst_table.horizontalHeaderItem(c).text() for c in range(win.settings_tab.asst_table.columnCount())]
                self.assertNotIn("可值日", s_headers)
                self.assertFalse(hasattr(win.settings_tab, "role_grid"))
                self.assertFalse(hasattr(win.settings_tab, "cb_duty_counts"))
                # Pending notes MUST NOT overwrite active/qualification flags
                self.assertTrue(win.state.assistants["Lily"].active)
                self.assertTrue(win.state.assistants["Ruby"].active)

                # 3) DayClinicsDialog & ClinicEditorDialog show Dr.K "需至少 4 位（可加派），指定名單至少 2 位" & editable min/times
                day_dlg = DayClinicsDialog(win, "2027-01-04", win.state, win.result, lambda _: None)
                day_txt = " ".join(lbl.text() for lbl in day_dlg.findChildren(QtWidgets.QLabel))
                self.assertIn("需至少 4 位（可加派），指定名單至少 2 位", day_txt)
                day_dlg.close()

                k_pm = win.state.get_clinic("2027-01-04_PM_K")
                c_dlg = ClinicEditorDialog(win, win.state, win.result, lambda _: None, clinic=k_pm)
                self.assertIn("需至少 4 位（可加派），指定名單至少 2 位", c_dlg.staff_req_lbl.text())
                c_dlg.close()
            finally:
                win.close()

    def test_p02_linda_trainee_default_and_manual_lock_non_headcount(self):
        import sys
        from PySide6 import QtCore, QtPdf, QtWidgets
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DOCTOR_PALETTE, DoctorRule, find_missing_weekly_offs
        from dental_scheduler.print_sheet import export_weeks_pdf, generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Default demo Linda is inactive trainee -> 0 shifts, skipped by find_missing_weekly_offs
        demo = create_demo_state()
        self.assertFalse(demo.assistants["Linda"].active)
        self.assertTrue(demo.assistants["Linda"].is_trainee)
        self.assertFalse(any(m["assistant_name"] == "Linda" for m in find_missing_weekly_offs(demo)))
        res_demo = solve_schedule(demo, time_limit_sec=10.0, solve_mode="trial")
        self.assertEqual(res_demo.assistant_stats["Linda"].total_clinics, 0)

        # 2) Even if Linda is enabled (active=True, is_trainee=True) & manually locked onto Dr.K
        #    alongside 3 regular assistants, she NEVER counts toward min_staff=4 -> still "缺 1 位助理"!
        st = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            is_trial_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "K": DoctorRule(
                    code="K",
                    name="郭俊良",
                    color=DOCTOR_PALETTE["K"]["solid"],
                    min_staff=4,
                    desired_staff=4,
                    min_independent=1,
                    designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
                    designated_min_count=2,
                )
            },
            assistants={
                "Emily": Assistant(name="Emily", active=True, is_independent=True, qualified_doctors=["K"]),
                "Zoey": Assistant(name="Zoey", active=True, is_independent=True, qualified_doctors=["K"]),
                "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"]),
                "Linda": Assistant(name="Linda", active=True, is_independent=False, is_trainee=True, qualified_doctors=["K"]),
            },
            clinics=[
                ClinicSession(
                    id="2027-01-04_PM_K",
                    date="2027-01-04",
                    period="PM",
                    doctor_code="K",
                    start_time="16:30",
                    end_time="18:00",
                    min_staff=4,
                    desired_staff=4,
                    min_independent=1,
                    designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
                    designated_min_count=2,
                    locked_assistants=["Linda"],
                )
            ],
        )
        st.clinics.append(ClinicSession(
            id="2027-01-04_AM_K", date="2027-01-04", period="AM", doctor_code="K",
            start_time="09:00", end_time="12:00", min_staff=1, desired_staff=3,
        ))
        res = solve_schedule(st, time_limit_sec=10.0, solve_mode="diagnostic")
        assigned = res.clinic_assignments["2027-01-04_PM_K"]
        self.assertIn("Linda", assigned)
        self.assertEqual(len(assigned), 4)  # 3 regular + 1 trainee Linda
        self.assertEqual(res.complete_clinics, 1)
        self.assertEqual(len(res.gaps), 1)
        self.assertIn("缺 1 位助理", res.gaps[0].summary)

        html = generate_printable_html(st, res, week_keys=["2027-01-03"])
        self.assertIn("Linda(見習)", html)
        self.assertIn("缺 1 位助理", html)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf = Path(tmpdir) / "trainee_gap.pdf"
            export_weeks_pdf(st, res, pdf, week_keys=["2027-01-03"])
            buf = QtCore.QBuffer()
            buf.setData(QtCore.QByteArray(pdf.read_bytes()))
            buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
            doc = QtPdf.QPdfDocument()
            try:
                doc.load(buf)
                self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                self.assertEqual(doc.pageCount(), 1)
            finally:
                doc.close()
                buf.close()

            xlsx = Path(tmpdir) / "trainee_gap.xlsx"
            export_schedule_to_excel(st, res, xlsx)
            wb = load_workbook(xlsx)
            ws1_txt = "\n".join(str(c.value) for r in wb["週班表"].iter_rows() for c in r if c.value is not None)
            self.assertIn("Linda(見習)", ws1_txt)
            self.assertIn("缺 1 位助理", ws1_txt)
            wb.close()

            save_state(st, Path(tmpdir) / "state.json")
            save_state(AppState.from_dict(st.to_dict()), Path(tmpdir) / "state.json")
            st.last_result = res.to_dict()
            save_state(st, Path(tmpdir) / "state.json")
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.gaps_tab.refresh()
                g_txt = win.gaps_tab.gap_table.item(0, 3).text()
                self.assertIn("缺 1 位助理", g_txt)
            finally:
                win.close()

    def test_p03_dr_k_four_staff_two_designated_and_exact_gap_wording(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DOCTOR_PALETTE, DoctorRule
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow

        def _make_k_state(asst_names: list[str]) -> AppState:
            return AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                is_trial_demo_data=False,
                pending_dates=[],
                doctor_rules={
                    "K": DoctorRule(
                        code="K",
                        name="郭俊良",
                        color=DOCTOR_PALETTE["K"]["solid"],
                        min_staff=4,
                        desired_staff=4,
                        min_independent=1,
                        designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
                        designated_min_count=2,
                    )
                },
                assistants={
                    n: Assistant(name=n, active=True, is_independent=True, qualified_doctors=["K"])
                    for n in asst_names
                },
                clinics=[
                    ClinicSession(
                        id="2027-01-04_AM_K", date="2027-01-04", period="AM", doctor_code="K",
                        start_time="09:00", end_time="12:00", min_staff=1,
                        desired_staff=4,
                    ),
                    ClinicSession(
                        id="2027-01-04_PM_K",
                        date="2027-01-04",
                        period="PM",
                        doctor_code="K",
                        start_time="16:30",
                        end_time="18:00",
                        min_staff=4,
                        desired_staff=4,
                        min_independent=1,
                        designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
                        designated_min_count=2,
                    )
                ],
            )

        # Case 1: 4 staff & 2 designated -> complete
        st_ok = _make_k_state(["Emily", "Zoey", "Aria", "Mia"])
        res_ok = solve_schedule(st_ok, time_limit_sec=10.0, solve_mode="trial")
        self.assertEqual(res_ok.complete_clinics, 2)
        self.assertEqual(res_ok.gaps, [])

        # Case 2: 3 staff (2 designated) -> "缺 1 位助理"
        st_3 = _make_k_state(["Emily", "Zoey", "Aria"])
        res_3 = solve_schedule(st_3, time_limit_sec=10.0, solve_mode="diagnostic")
        self.assertEqual(res_3.complete_clinics, 1)
        self.assertEqual(res_3.gaps[0].summary, "缺 1 位助理")

        # Case 3: 4 staff but only 1 designated -> "缺 1 位指定名單助理"
        st_des = _make_k_state(["Emily", "Aria", "Mia", "Nora"])
        res_des = solve_schedule(st_des, time_limit_sec=10.0, solve_mode="diagnostic")
        self.assertEqual(res_des.complete_clinics, 1)
        self.assertIn("缺 1 位指定名單助理", res_des.gaps[0].summary)

        html_des = generate_printable_html(st_des, res_des, week_keys=["2027-01-03"])
        self.assertIn("缺 1 位指定名單助理", html_des)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx = Path(tmpdir) / "k_desig_gap.xlsx"
            export_schedule_to_excel(st_des, res_des, xlsx)
            wb = load_workbook(xlsx)
            ws1_txt = "\n".join(str(c.value) for r in wb["週班表"].iter_rows() for c in r if c.value is not None)
            self.assertIn("缺 1 位指定名單助理", ws1_txt)
            wb.close()

            st_des.last_result = res_des.to_dict()
            save_state(st_des, Path(tmpdir) / "state.json")
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.gaps_tab.refresh()
                self.assertIn("缺 1 位指定名單助理", win.gaps_tab.gap_table.item(0, 3).text())
            finally:
                win.close()

    def test_p04_preferred_substitutes_and_dr_k_designated_shortage(self):
        from dental_scheduler.models import set_assistant_scheduled_off

        # 1) When preferred staff are on 排休, qualified substitutes still complete Dr.C, Dr.N, and Dr.I clinics!
        #    Put each doctor's preferred group off on a separate day so sufficient substitutes remain:
        #    - 2027-01-11: Aria, Mia off (Dr.C preferred)
        #    - 2027-01-12: Oreo, Nora off (Dr.N preferred)
        #    - 2027-01-13: Lily, Anny, Ruby off (Dr.I preferred)
        st = create_demo_state()
        for nm in ("Aria", "Mia"):
            set_assistant_scheduled_off(st.assistants[nm], "2027-01-11", True)
        for nm in ("Oreo", "Nora"):
            set_assistant_scheduled_off(st.assistants[nm], "2027-01-12", True)
        for nm in ("Lily", "Anny", "Ruby"):
            set_assistant_scheduled_off(st.assistants[nm], "2027-01-13", True)
        res = solve_schedule(st, time_limit_sec=10.0, solve_mode="trial")
        gap_ids = {g.task_id for g in res.gaps}
        for cid in ("2027-01-11_AM_C", "2027-01-12_AM_N", "2027-01-13_AM_I"):
            self.assertNotIn(cid, gap_ids)
            self.assertGreaterEqual(len(res.clinic_assignments[cid]), 2)

        # 2) On 2027-01-04 PM Dr.K, put 3 of 4 designated (Zoey, Anny, Ruby) on 排休 -> only Emily left -> gap!
        st2 = create_demo_state()
        for nm in ("Zoey", "Anny", "Ruby"):
            set_assistant_scheduled_off(st2.assistants[nm], "2027-01-04", True)
        res2 = solve_schedule(st2, time_limit_sec=10.0, solve_mode="diagnostic")
        gap_ids = {g.task_id: g for g in res2.gaps}
        self.assertIn("2027-01-04_PM_K", gap_ids)
        self.assertIn("缺 1 位指定名單助理", gap_ids["2027-01-04_PM_K"].summary)

    def test_p05_1630_handoff_counts_for_dr_k_four_and_overlap_blocked(self):
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DOCTOR_PALETTE, DoctorRule

        def _make_handoff_state(i_end: str) -> AppState:
            return AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                is_trial_demo_data=False,
                pending_dates=[],
                doctor_rules={
                    "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=1, desired_staff=1, min_independent=1),
                    "K": DoctorRule(
                        code="K",
                        name="郭俊良",
                        color=DOCTOR_PALETTE["K"]["solid"],
                        min_staff=4,
                        desired_staff=4,
                        min_independent=1,
                        designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
                        designated_min_count=2,
                    ),
                },
                assistants={
                    "Emily": Assistant(name="Emily", active=True, is_independent=True, qualified_doctors=["I", "K"]),
                    "Zoey": Assistant(name="Zoey", active=True, is_independent=True, qualified_doctors=["K"]),
                    "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"]),
                    "Mia": Assistant(name="Mia", active=True, is_independent=True, qualified_doctors=["K"]),
                },
                clinics=[
                    ClinicSession(
                        id="2027-01-04_AM_K", date="2027-01-04", period="AM", doctor_code="K",
                        start_time="09:00", end_time="12:00", min_staff=1,
                        desired_staff=4,
                    ),
                    ClinicSession(
                        id="2027-01-04_PM_I",
                        date="2027-01-04",
                        period="PM",
                        doctor_code="I",
                        start_time="14:00",
                        end_time=i_end,
                        min_staff=1,
                        desired_staff=1,
                        min_independent=1,
                        locked_assistants=["Emily"],
                    ),
                    ClinicSession(
                        id="2027-01-04_PM_K",
                        date="2027-01-04",
                        period="PM",
                        doctor_code="K",
                        start_time="16:30",
                        end_time="18:00",
                        min_staff=4,
                        desired_staff=4,
                        min_independent=1,
                        designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
                        designated_min_count=2,
                    ),
                ],
            )

        # Seamless 16:30 handoff -> Emily takes Dr.I 14:00-16:30 AND Dr.K 16:30-18:00, completing Dr.K 4 + 2 desig!
        st_ok = _make_handoff_state("16:30")
        res_ok = solve_schedule(st_ok, time_limit_sec=10.0, solve_mode="trial")
        self.assertEqual(res_ok.complete_clinics, 3)
        self.assertEqual(sorted(res_ok.clinic_assignments["2027-01-04_PM_K"]), ["Aria", "Emily", "Mia", "Zoey"])

        # True overlap 14:00-17:00 vs 16:30-18:00 -> Emily CANNOT take Dr.K -> only 3 staff & 1 desig!
        st_ov = _make_handoff_state("17:00")
        res_ov = solve_schedule(st_ov, time_limit_sec=10.0, solve_mode="diagnostic")
        self.assertNotIn("Emily", res_ov.clinic_assignments["2027-01-04_PM_K"])
        self.assertEqual(res_ov.complete_clinics, 2)
        self.assertEqual(len(res_ov.gaps), 1)
        self.assertIn("缺 1 位助理", res_ov.gaps[0].summary)

    def test_p06_v2_v3_to_v4_migration_landscape_screen_portrait_pdf_and_tab_styles(self):
        import json
        import re
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, SCHEMA_VERSION
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.qt_ui.theme import build_app_stylesheet

        # 1) v3 -> v4 migration upgrades Dr.K to 4/4 & >=2 designated while keeping dates/times/locks/Dr.I
        v3_raw = create_demo_state().to_dict()
        v3_raw["schema_version"] = 3
        v3_raw["doctor_rules"]["K"]["min_staff"] = 2
        v3_raw["doctor_rules"]["K"]["desired_staff"] = 4
        v3_raw["doctor_rules"]["K"]["designated_min_count"] = 1
        for c in v3_raw["clinics"]:
            if c["doctor_code"] == "K":
                c["min_staff"] = 2
                c["desired_staff"] = 4
                c["designated_min_count"] = 1
                if c["id"] == "2027-01-04_PM_K":
                    c["locked_assistants"] = ["Emily"]

        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "state.json"
            p.write_text(json.dumps(v3_raw, ensure_ascii=False), encoding="utf-8")
            upgraded = load_state(p)
            self.assertEqual(upgraded.schema_version, 4)
            self.assertEqual(SCHEMA_VERSION, 4)
            self.assertEqual(upgraded.doctor_rules["I"].name, "林依靜")
            for c in upgraded.clinics:
                if c.doctor_code == "K":
                    self.assertEqual(c.min_staff, 4)
                    self.assertEqual(c.desired_staff, 4)
                    self.assertGreaterEqual(c.designated_min_count, 2)
            self.assertEqual(upgraded.get_clinic("2027-01-04_PM_K").locked_assistants, ["Emily"])
            self.assertEqual(upgraded.get_clinic("2027-01-04_PM_K").start_time, "16:30")

            # v4 reload idempotency: Maggie customizes 1 Dr.K clinic min_staff=3 -> preserved on reload!
            upgraded.get_clinic("2027-01-04_PM_K").min_staff = 3
            save_state(upgraded, p)
            reloaded_v4 = load_state(p)
            self.assertEqual(reloaded_v4.get_clinic("2027-01-04_PM_K").min_staff, 3)

            # 2) Verify Landscape ScheduleTab vs Portrait Print/PDF & enlarged selected tab styling
            app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
            qss = build_app_stylesheet(1.0)
            m_unsel = re.search(r"QTabBar::tab\s*\{[^}]*font-size:\s*(\d+)pt", qss)
            m_sel = re.search(r"QTabBar::tab:selected\s*\{[^}]*font-size:\s*(\d+)pt", qss)
            self.assertIsNotNone(m_unsel)
            self.assertIsNotNone(m_sel)
            self.assertGreater(int(m_sel.group(1)), int(m_unsel.group(1)))

            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=True, show_error_popup=False)
            try:
                win.schedule_tab.focus_week("2027-01-03")
                app.processEvents()
                # Landscape grid: row 0 cols 1..6 = 週一..週六, col 0 rows 1..3 = 早班/午班/晚班
                row0_texts = [
                    " ".join(lbl.text() for lbl in win.schedule_tab.wk_grid.itemAtPosition(0, c).widget().findChildren(QtWidgets.QLabel))
                    for c in range(1, 7)
                ]
                self.assertTrue(any("週一" in t for t in row0_texts[0:1]))
                self.assertTrue(any("週六" in t for t in row0_texts[5:6]))
                col0_texts = [
                    win.schedule_tab.wk_grid.itemAtPosition(r, 0).widget().text()
                    for r in range(1, 4)
                ]
                self.assertTrue(any("早班" in t for t in col0_texts[0:1]))
                self.assertTrue(any("午班" in t for t in col0_texts[1:2]))
                self.assertTrue(any("晚班" in t for t in col0_texts[2:3]))

                # Portrait print HTML preserves Mon-Sat rows top-to-bottom & 早/午/晚 cols
                html = generate_printable_html(win.state, win.result, week_keys=["2027-01-03"])
                self.assertIn("早班", html)
                self.assertIn("午班", html)
                self.assertIn("晚班", html)
                self.assertIn("Dr.K", html)
                self.assertIn("Dr.I 林依靜", html)
            finally:
                win.close()


class TestRound2CodexRemediationAcceptance(unittest.TestCase):
    """Regression suite covering all Round 1 Codex findings (P1-1..P1-6, P2-1..P2-4) + all-doctor expandable rule."""

    @staticmethod
    def _build_week_state(
        week_keys: list[str],
        assistant_names: list[str],
        *,
        clinics_per_day: int = 3,
        min_staff: int = 1,
        desired_staff: int = 1,
        confirm_rules: bool = True,
    ):
        return TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            week_keys,
            assistant_names,
            clinics_per_day=clinics_per_day,
            min_staff=min_staff,
            desired_staff=desired_staff,
        )

    def test_r2_01_p1_1_formal_gate_preconditions_and_interactive_dialog(self):
        import sys
        from unittest import mock
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            is_week_locked,
            set_assistant_scheduled_off,
            set_week_locked,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Missing 排休 -> formal MUST fail even when assistant could hit 12 clinics
        st_no_off = self._build_week_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        set_week_locked(st_no_off, "2027-01-03", True)
        res_no_off = solve_schedule(st_no_off, time_limit_sec=5.0, solve_mode="formal")
        self.assertFalse(res_no_off.formal_passed)
        self.assertIn("無法產生符合規則的正式班表", res_no_off.formal_status_message)

        # 2) Unlocked week -> formal MUST fail
        st_unlocked = self._build_week_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        set_assistant_scheduled_off(st_unlocked.assistants["Aria"], "2027-01-04", True)
        res_unlk = solve_schedule(st_unlocked, time_limit_sec=5.0, solve_mode="formal")
        self.assertFalse(res_unlk.formal_passed)
        self.assertIn("無法產生符合規則的正式班表", res_unlk.formal_status_message)

        # 3) Unconfirmed counting rules -> formal MUST fail
        st_unconf = self._build_week_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        set_assistant_scheduled_off(st_unconf.assistants["Aria"], "2027-01-04", True)
        set_week_locked(st_unconf, "2027-01-03", True)
        st_unconf.counting_rules["handoff_1630_confirmed"] = False
        res_unconf = solve_schedule(st_unconf, time_limit_sec=5.0, solve_mode="formal")
        self.assertFalse(res_unconf.formal_passed)
        self.assertIn("無法產生符合規則的正式班表", res_unconf.formal_status_message)

        # 4) 1-day incomplete week -> formal MUST fail
        st_inc = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={"Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"], scheduled_off_dates=["2027-01-05"])},
            clinics=[
                ClinicSession(id="2027-01-04_AM_K", date="2027-01-04", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1)
            ],
        )
        for k in list(st_inc.counting_rules.keys()):
            if k.endswith("_confirmed"):
                st_inc.counting_rules[k] = True
        set_week_locked(st_inc, "2027-01-03", True)
        res_inc = solve_schedule(st_inc, time_limit_sec=5.0, solve_mode="formal")
        self.assertFalse(res_inc.formal_passed)

        # 5) Excess 3rd 排休 in same week -> formal MUST fail
        st_ex = self._build_week_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        st_ex.assistants["Aria"].scheduled_off_dates = ["2027-01-04", "2027-01-05", "2027-01-06"]
        set_week_locked(st_ex, "2027-01-03", True)
        res_ex = solve_schedule(st_ex, time_limit_sec=5.0, solve_mode="formal")
        self.assertFalse(res_ex.formal_passed)

        # 6) Interactive request_formal_solve: blocks one-click lock when non-lock blockers exist & cancels on X/Esc close
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(st_no_off, root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=True)
            try:
                captured_btns: list[str] = []

                class _FakeMsgBox:
                    class Icon:
                        Warning = 1
                        Question = 2
                    class ButtonRole:
                        ActionRole = 1
                        AcceptRole = 2
                        RejectRole = 3
                    def __init__(self, *args, **kwargs):
                        self._btns = []
                    def setWindowTitle(self, *a): pass
                    def setIcon(self, *a): pass
                    def setText(self, *a): pass
                    def setInformativeText(self, *a): pass
                    def setDefaultButton(self, *a): pass
                    def addButton(self, text, role):
                        obj = object()
                        self._btns.append((text, obj))
                        captured_btns.append(text)
                        return obj
                    def exec(self):
                        return 0
                    def clickedButton(self):
                        return None  # Simulate user closing via X / Escape

                with mock.patch.object(QtWidgets, "QMessageBox", _FakeMsgBox):
                    ok_blocked = win.request_formal_solve()
                self.assertFalse(ok_blocked)
                self.assertFalse(any("一鍵鎖定" in t for t in captured_btns), captured_btns)

                # Now satisfy everything EXCEPT lock on a complete month -> one-click lock button offered, closing X still cancels without locking!
                win.state = _prepare_formal_ready_month(create_demo_state())
                set_week_locked(win.state, "2027-01-03", False)
                captured_btns.clear()
                with mock.patch.object(QtWidgets, "QMessageBox", _FakeMsgBox):
                    ok_cancel = win.request_formal_solve()
                self.assertFalse(ok_cancel)
                self.assertTrue(any("一鍵鎖定" in t for t in captured_btns), captured_btns)
                self.assertFalse(is_week_locked(win.state, "2027-01-03"))
            finally:
                win.close()

    def test_r2_02_p1_2_diagnostic_preserves_locks_and_no_incumbent_banner(self):
        import sys
        from unittest import mock
        from ortools.sat.python import cp_model
        from PySide6 import QtWidgets
        from dental_scheduler.models import set_assistant_annual_leave, set_assistant_scheduled_off, set_national_holiday, set_week_locked
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Diagnostic mode preserves valid locks even when locked clinics (7) exceed weekly quota (6)
        st = self._build_week_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
        set_national_holiday(st, "2027-01-04", True)
        for d in ("2027-01-05", "2027-01-06"):
            set_assistant_annual_leave(st.assistants["Aria"], d, True)
        set_week_locked(st, "2027-01-03", True)
        lock_targets = {
            "2027-01-07_AM_K",
            "2027-01-07_PM_I",
            "2027-01-08_AM_K",
            "2027-01-08_PM_I",
            "2027-01-08_EVE_C",
            "2027-01-09_AM_K",
            "2027-01-09_PM_P",
        }
        locked_ids = []
        for c in st.active_clinics():
            if c.id in lock_targets:
                c.locked_assistants = ["Aria"]
                locked_ids.append(c.id)
        self.assertEqual(len(locked_ids), 7)

        res_diag = solve_schedule(st, time_limit_sec=10.0, solve_mode="diagnostic", target_week_keys=["2027-01-03"])
        self.assertTrue(res_diag.has_incumbent)
        self.assertTrue(res_diag.is_diagnostic)
        for cid in locked_ids:
            self.assertIn("Aria", res_diag.clinic_assignments[cid], f"Diagnostic dropped valid lock {cid}")
        row = next(r for r in res_diag.weekly_quota_rows if r["assistant_name"] == "Aria")
        self.assertEqual(row["required_clinics"], 6)
        self.assertEqual(row["actual_clinics"], 7)
        self.assertEqual(row["delta"], 1)

        # 2) No incumbent (INFEASIBLE / UNKNOWN) NEVER reports "診斷試算完成" & GapsTab shows danger banner
        with mock.patch.object(cp_model.CpSolver, "Solve", return_value=cp_model.UNKNOWN):
            res_unk = solve_schedule(st, time_limit_sec=1.0, solve_mode="diagnostic")
        self.assertFalse(res_unk.has_incumbent)
        self.assertFalse(res_unk.formal_passed)
        self.assertNotIn("診斷試算完成", res_unk.status_label)
        self.assertIn("尚無可行解", res_unk.status_label)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st.last_result = res_unk.to_dict()
            save_state(st, root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.gaps_tab.refresh()
                self.assertFalse(win.gaps_tab.formal_banner.isHidden())
                self.assertIn("無可行配置", win.gaps_tab.formal_banner_lbl.text())
            finally:
                win.close()

    def test_r2_03_p1_3_v3_dr_k_subset_upgrade_and_all_doctor_expandable_spread(self):
        import json
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DOCTOR_PALETTE,
            DoctorRule,
            set_assistant_scheduled_off,
            set_week_locked,
            week_workdates_mon_sat,
        )

        # 1) v2/v3 with non-empty stale Dr.K designated_candidates subset ["Emily"] MUST upgrade to all 4 + min 2
        v3_raw = create_demo_state().to_dict()
        v3_raw["schema_version"] = 3
        v3_raw["doctor_rules"]["K"]["designated_candidates"] = ["Emily"]
        v3_raw["doctor_rules"]["K"]["preferred_assistants"] = ["Emily"]
        v3_raw["doctor_rules"]["K"]["min_staff"] = 2
        v3_raw["doctor_rules"]["K"]["designated_min_count"] = 1
        for c in v3_raw["clinics"]:
            if c["doctor_code"] == "K":
                c["designated_candidates"] = ["Emily"]
                c["preferred_assistants"] = ["Emily"]
                c["min_staff"] = 2
                c["designated_min_count"] = 1
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "v3_subset.json"
            p.write_text(json.dumps(v3_raw, ensure_ascii=False), encoding="utf-8")
            up = load_state(p)
            self.assertEqual(up.schema_version, 4)
            self.assertEqual(up.doctor_rules["K"].designated_candidates, ["Emily", "Zoey", "Anny", "Ruby"])
            self.assertEqual(up.doctor_rules["K"].min_staff, 4)
            self.assertGreaterEqual(up.doctor_rules["K"].designated_min_count, 2)
            for c in up.clinics:
                if c.doctor_code == "K":
                    self.assertEqual(c.designated_candidates, ["Emily", "Zoey", "Anny", "Ruby"])
                    self.assertEqual(c.min_staff, 4)
                    self.assertGreaterEqual(c.designated_min_count, 2)

            # v4+ customization MUST be preserved on reload
            up.doctor_rules["K"].designated_candidates = ["Emily", "Zoey"]
            save_state(up, p)
            up2 = load_state(p)
            self.assertEqual(up2.doctor_rules["K"].designated_candidates, ["Emily", "Zoey"])

        # 2) User rule: locking 5 on Dr.K, 4 on Dr.C, 3 on Dr.I is 100% valid & complete!
        st_lock = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "K": DoctorRule(code="K", name="郭俊良", color=DOCTOR_PALETTE["K"]["solid"], min_staff=4, desired_staff=4, min_independent=1, designated_candidates=["Emily", "Zoey", "Anny", "Ruby"], designated_min_count=2),
                "C": DoctorRule(code="C", name="張齡之", color=DOCTOR_PALETTE["C"]["solid"], min_staff=2, desired_staff=3, min_independent=1),
                "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=2, desired_staff=2, min_independent=1),
            },
            assistants={
                nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "C", "I"])
                for nm in ("Emily", "Zoey", "Anny", "Ruby", "Aria")
            },
            clinics=[
                ClinicSession(id="2027-01-04_AM_K", date="2027-01-04", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=4, desired_staff=4, min_independent=1, designated_candidates=["Emily", "Zoey", "Anny", "Ruby"], designated_min_count=2, locked_assistants=["Emily", "Zoey", "Anny", "Ruby", "Aria"]),
                ClinicSession(id="2027-01-04_PM_C", date="2027-01-04", period="PM", doctor_code="C", start_time="14:00", end_time="17:00", min_staff=2, desired_staff=3, min_independent=1, locked_assistants=["Emily", "Zoey", "Anny", "Aria"]),
                ClinicSession(id="2027-01-04_EVE_I", date="2027-01-04", period="EVE", doctor_code="I", start_time="18:00", end_time="21:00", min_staff=2, desired_staff=2, min_independent=1, locked_assistants=["Emily", "Zoey", "Aria"]),
            ],
        )
        self.assertEqual(validate_locks(st_lock), [])
        self.assertEqual(check_manual_assignment(st_lock, "2027-01-04_AM_K", "Aria"), [])
        res_lock = solve_schedule(st_lock, time_limit_sec=10.0, solve_mode="trial")
        self.assertEqual(res_lock.complete_clinics, 3)
        self.assertEqual(len(res_lock.clinic_assignments["2027-01-04_AM_K"]), 5)
        # Ruby is locked to AM, so PM is required to avoid a singleton or a split.
        self.assertEqual(
            sorted(res_lock.clinic_assignments["2027-01-04_PM_C"]),
            ["Anny", "Aria", "Emily", "Ruby", "Zoey"],
        )
        self.assertEqual(len(res_lock.clinic_assignments["2027-01-04_EVE_I"]), 3)

        # 3) Formal Weekly-12 evenly spreads extra shifts across clinics (+1 before +2) to hit 12/week
        # 1 week, 18 clinics (3/day Mon-Sat, desired=1) x 2 assistants (total need = 24 clinics) -> spread evenly (1 or 2 per clinic, never 0/3!)
        st_spread = self._build_week_state(["2027-01-03"], ["Aria", "Mia"], clinics_per_day=3, min_staff=1, desired_staff=1)
        set_assistant_scheduled_off(st_spread.assistants["Aria"], "2027-01-04", True)
        set_assistant_scheduled_off(st_spread.assistants["Mia"], "2027-01-05", True)
        set_week_locked(st_spread, "2027-01-03", True)
        res_sp = solve_schedule(st_spread, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_sp.formal_passed, res_sp.formal_status_message)
        self.assertEqual(res_sp.assistant_stats["Aria"].sun_sat_weekly_clinics["2027-01-03"], 12)
        self.assertEqual(res_sp.assistant_stats["Mia"].sun_sat_weekly_clinics["2027-01-03"], 12)
        counts = [len(res_sp.clinic_assignments[c.id]) for c in st_spread.active_clinics()]
        self.assertLessEqual(max(counts), 2)
        self.assertGreaterEqual(min(counts), 1)

    def test_r2_04_p1_4_sunday_blocked_and_saturday_eve_full_pipeline(self):
        import sys
        from PySide6 import QtCore, QtPdf, QtWidgets
        from dental_scheduler.print_sheet import build_weekly_sheet_data, export_weeks_pdf
        from dental_scheduler.qt_ui.dialogs import ClinicEditorDialog, DayClinicsDialog
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # Sunday DayClinicsDialog disables all add & status-toggle buttons
                sun_dlg = DayClinicsDialog(win, "2027-01-03", win.state, None, lambda _: None)
                self.assertFalse(sun_dlg.btn_add_clinic.isEnabled())
                self.assertFalse(sun_dlg.btn_mark_confirmed_closed.isEnabled())
                self.assertFalse(sun_dlg.btn_mark_unprovided.isEnabled())
                for pr in ("AM", "PM", "EVE"):
                    self.assertFalse(sun_dlg._period_add_btns[pr].isEnabled())
                sun_dlg.close()

                # Saturday DayClinicsDialog allows AM/PM but locks EVE add button
                sat_dlg = DayClinicsDialog(win, "2027-01-09", win.state, None, lambda _: None)
                self.assertTrue(sat_dlg.btn_add_clinic.isEnabled())
                self.assertTrue(sat_dlg._period_add_btns["AM"].isEnabled())
                self.assertTrue(sat_dlg._period_add_btns["PM"].isEnabled())
                self.assertFalse(sat_dlg._period_add_btns["EVE"].isEnabled())
                sat_dlg.close()

                # ClinicEditorDialog excludes Sundays from selectable new dates AND locks any legacy Sunday / Saturday EVE edit
                from dental_scheduler.models import ClinicSession
                sun_new_ed = ClinicEditorDialog(win, win.state, None, lambda _: None, default_date="2027-01-03", default_period="AM")
                self.assertNotIn("2027-01-03", sun_new_ed._available_dates)
                sun_new_ed.close()
                sun_legacy = ClinicSession(
                    id="2027-01-03_AM_I",
                    date="2027-01-03",
                    period="AM",
                    doctor_code="I",
                    start_time="09:00",
                    end_time="12:00",
                )
                sun_ed = ClinicEditorDialog(win, win.state, None, lambda _: None, clinic=sun_legacy)
                self.assertFalse(sun_ed.save_btn.isEnabled())
                self.assertFalse(sun_ed.save_solve_btn.isEnabled())
                sun_ed._save(False)
                sun_ed.close()
                self.assertFalse(any(c.date == "2027-01-03" and not c.cancelled for c in win.state.clinics))

                sat_eve_ed = ClinicEditorDialog(win, win.state, None, lambda _: None, default_date="2027-01-09", default_period="EVE")
                self.assertFalse(sat_eve_ed.save_btn.isEnabled())
                self.assertFalse(sat_eve_ed.save_solve_btn.isEnabled())
                sat_eve_ed.doc_cb.setCurrentIndex(sat_eve_ed.doc_cb.findData("I"))
                sat_eve_ed._save(False)
                sat_eve_ed.close()
                self.assertIsNone(win.state.get_clinic("2027-01-09_EVE_I"))

                # ClinicEditorDialog allows saving Saturday AM normally
                c_dlg = ClinicEditorDialog(win, win.state, None, lambda _: None, default_date="2027-01-09", default_period="AM")
                self.assertTrue(c_dlg.save_btn.isEnabled())
                c_dlg.doc_cb.setCurrentIndex(c_dlg.doc_cb.findData("I"))
                c_dlg.start_edit.setText("09:00")
                c_dlg.end_edit.setText("12:00")
                c_dlg._save(False)
                c_dlg.close()
                self.assertIsNotNone(win.state.get_clinic("2027-01-09_AM_I"))

                win.save_current_state()
                reloaded = load_state(root / "state.json")
                self.assertIsNotNone(reloaded.get_clinic("2027-01-09_AM_I"))
                res = solve_schedule(reloaded, time_limit_sec=10.0, solve_mode="trial")
                self.assertGreaterEqual(len(res.clinic_assignments["2027-01-09_AM_I"]), 2)
                wdata = build_weekly_sheet_data(reloaded, res, "2027-01-03")
                self.assertFalse(wdata["sat_has_eve"])
                self.assertEqual(wdata["summary_placement"], "sat_eve")

                pdf = root / "sat_am_ui.pdf"
                export_weeks_pdf(reloaded, res, pdf, week_keys=["2027-01-03"])
                buf = QtCore.QBuffer()
                buf.setData(QtCore.QByteArray(pdf.read_bytes()))
                buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
                doc = QtPdf.QPdfDocument()
                try:
                    doc.load(buf)
                    self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                    self.assertEqual(doc.pageCount(), 1)
                finally:
                    doc.close()
                    buf.close()
            finally:
                win.close()

    def test_r2_05_p1_5_cross_month_clinic_dedup_9h_overlap_and_duty_retired(self):
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            import_adjacent_month_file,
            add_clinic_session,
        )

        # Dec 2026 has 1 clinic (09:00-12:00) + 1 legacy worked duty (14:00-17:00) for Aria on 2026-12-31
        # Retired duty no longer counts toward weekly clinic quota; cross-month clinic loads deduplicate cleanly.
        dec_state = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={"Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"], can_duty=True)},
            clinics=[
                ClinicSession(id="2026-12-31_AM_K", date="2026-12-31", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
            last_result={
                "clinic_assignments": {"2026-12-31_AM_K": ["Aria"]},
                "role_assignments": {"2026-12-31_PM_duty": ["Aria"]},
            },
        )
        jan_state = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={
                "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"]),
                "Mia": Assistant(name="Mia", active=True, is_independent=True, qualified_doctors=["K"]),
            },
            clinics=[
                ClinicSession(id="2027-01-02_AM_K", date="2027-01-02", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1, locked_assistants=["Aria"]),
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            dec_path = Path(tmpdir) / "state_2026_12.json"
            save_state(dec_state, dec_path)
            summary = import_adjacent_month_file(jan_state, dec_path)
            self.assertEqual(summary["imported_clinics"], 1)

        # Pair each imported/locked morning with a local afternoon. The two days
        # must count four clinics even with the Dec source also loaded.
        for date in ("2026-12-31", "2027-01-02"):
            companion = add_clinic_session(jan_state, date, "PM", "K", "14:00", "17:00")
            companion.locked_assistants = ["Aria"]
        res = solve_schedule(jan_state, time_limit_sec=10.0, solve_mode="trial", adjacent_states=[dec_state])
        row_a = next(r for r in res.weekly_quota_rows if r["assistant_name"] == "Aria" and r["week_key"] == "2026-12-27")
        self.assertEqual(row_a["actual_clinics"], 4)
        self.assertEqual(res.role_assignments, {})

        # Overlapping external clinic shift on same date must block local overlapping assignment (different doctor 'I' at 10:00-12:00)
        jan_ov = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"I": DoctorRule(code="I", name="林依靜", color="#7E22CE", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={
                "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K", "I"]),
                "Mia": Assistant(name="Mia", active=True, is_independent=True, qualified_doctors=["K", "I"]),
            },
            clinics=[
                ClinicSession(id="2026-12-31_AM_I", date="2026-12-31", period="AM", doctor_code="I", start_time="10:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
        )
        res_ov = solve_schedule(jan_ov, time_limit_sec=5.0, solve_mode="trial", adjacent_states=[dec_state])
        self.assertNotIn("Aria", res_ov.clinic_assignments["2026-12-31_AM_I"])

    def test_r2_06_p1_6_finalize_history_guards_and_output_status_badges(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.history import load_year_history
        from dental_scheduler.models import finalize_month_state, state_path_for_month
        from dental_scheduler.print_sheet import format_result_status_badge, generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog

        # 1) Trial result MUST be rejected by finalize_month_state & excluded from load_year_history annual_rows
        st_trial = create_demo_state()
        res_trial = solve_schedule(st_trial, time_limit_sec=8.0, solve_mode="trial")
        st_trial.last_result = res_trial.to_dict()
        with self.assertRaises(ValueError):
            finalize_month_state(st_trial)

        self.assertEqual(format_result_status_badge(res_trial)["text"], "試排試算（未經正式驗證）")
        html_t = generate_printable_html(st_trial, res_trial, week_keys=["2027-01-03"])
        self.assertIn("試排試算（未經正式驗證）", html_t)

        # Diagnostic badge
        res_diag = solve_schedule(st_trial, time_limit_sec=8.0, solve_mode="diagnostic")
        self.assertEqual(format_result_status_badge(res_diag)["text"], "協調診斷試算（未通過正式規則）")

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(st_trial, state_path_for_month(root, 2027, 1))
            months, annual = load_year_history(root, 2027)
            self.assertFalse(months[0].counted_in_annual_stats)
            self.assertIn("試排", months[0].freshness_reason)
            aria_ann = next(r for r in annual if r.name == "Aria")
            self.assertEqual(aria_ann.months_worked, 0)
            self.assertEqual(aria_ann.total_clinics, 0)

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                self.assertFalse(win.set_month_finalized(2027, 1, True))
                self.assertFalse(win.state.finalized)
                ny, nm = win.finalize_current_and_advance_next_month(confirm=False)
                self.assertEqual((ny, nm), (2027, 1))

                dlg = PrintPreviewDialog(win, win.state, res_trial, initial_week_key="2027-01-03")
                self.assertIn("試排試算", dlg.status_badge_lbl.text())
                dlg.close()

                xlsx = root / "trial_badge.xlsx"
                export_schedule_to_excel(st_trial, res_trial, xlsx, week_keys=["2027-01-03"])
                wb = load_workbook(xlsx)
                wk_txt = "\n".join(str(c.value) for r in wb["週班表"].iter_rows() for c in r if c.value is not None)
                self.assertIn("試排試算（未經正式驗證）", wk_txt)
                wb.close()
            finally:
                win.close()

    def test_r2_07_p2_1_p2_4_visible_lin_yijing_legend_linda_trainee_and_blank_duty_row(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DOCTOR_PALETTE, DoctorRule, RoleRule
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Enabled Linda (is_trainee=True) MUST NEVER be auto-assigned to clinic OR retired duty!
        st_auto = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=1, desired_staff=1, min_independent=1),
            },
            role_rules={
                "AM_duty": RoleRule(
                    role_type="duty",
                    label="值日生",
                    period="AM",
                    status="enabled",
                    required_count=1,
                    allow_concurrent_chairside=True,
                    start_time="09:00",
                    end_time="12:00",
                )
            },
            assistants={
                "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["I"]),
                "Linda": Assistant(name="Linda", active=True, is_independent=False, is_trainee=True, qualified_doctors=["I"]),
            },
            clinics=[
                ClinicSession(id="2027-01-04_AM_I", date="2027-01-04", period="AM", doctor_code="I", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
        )
        res_auto = solve_schedule(st_auto, time_limit_sec=5.0, solve_mode="trial")
        self.assertNotIn("Linda", res_auto.clinic_assignments["2027-01-04_AM_I"])
        self.assertEqual(res_auto.role_assignments, {})

        # 2) Manually lock Linda onto clinic -> Linda(見習) & Dr.I 林依靜 visible across HTML, Excel, ScheduleTab & HistoryTab;
        #    even with legacy role_locks present, paper/Excel/ScheduleTab bottom 值日生 row renders cleanly blank write-in!
        st_auto.clinics[0].locked_assistants = ["Linda"]
        st_auto.role_locks["2027-01-04_AM_duty"] = ["Linda"]
        res_lk = solve_schedule(st_auto, time_limit_sec=5.0, solve_mode="diagnostic")
        self.assertIn("Linda", res_lk.clinic_assignments["2027-01-04_AM_I"])
        self.assertEqual(res_lk.role_assignments, {})

        html = generate_printable_html(st_auto, res_lk, week_keys=["2027-01-03"])
        self.assertIn("Dr.I 林依靜", html)
        self.assertIn("Linda(見習)", html)
        self.assertIn("值日生：", html)
        self.assertNotIn("值日生：Linda", html)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            xlsx = root / "linda_blank_duty.xlsx"
            export_schedule_to_excel(st_auto, res_lk, xlsx, week_keys=["2027-01-03"])
            wb = load_workbook(xlsx)
            wk_vals = [str(c.value) for r in wb["週班表"].iter_rows() for c in r if c.value is not None]
            wk_txt = "\n".join(wk_vals)
            self.assertIn("Dr.I 林依靜", wk_txt)
            self.assertIn("Linda(見習)", wk_txt)
            self.assertIn("值日生：", wk_vals)
            self.assertFalse(any(v.startswith("值日生：") and len(v) > len("值日生：") for v in wk_vals), wk_vals)
            wb.close()

            st_auto.last_result = res_lk.to_dict()
            save_state(st_auto, root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.schedule_tab.focus_week("2027-01-03")
                app.processEvents()
                self.assertIn("Dr.I 林依靜", win.schedule_tab.doctor_legend_lbl.text())
                sched_lbls = " ".join(lbl.text() for lbl in win.schedule_tab.wk_inner.findChildren(QtWidgets.QLabel))
                self.assertIn("Linda(見習)", sched_lbls)
                self.assertNotIn("值日生：Linda", sched_lbls)

                win.history_tab.refresh()
                win.history_tab._render_month_roster(win.history_tab._months[0])
                app.processEvents()
                self.assertIn("Dr.I 林依靜", win.history_tab.roster_doc_legend_lbl.text())
                hist_cells = []
                for r in range(win.history_tab.month_roster_table.rowCount()):
                    for c in range(win.history_tab.month_roster_table.columnCount()):
                        it = win.history_tab.month_roster_table.item(r, c)
                        if it is not None:
                            hist_cells.append(it.text())
                hist_txt = "\n".join(hist_cells)
                self.assertIn("Dr.I 林依靜", hist_txt)
                self.assertIn("Linda(見習)", hist_txt)
            finally:
                win.close()

    def test_r2_08_p2_2_p2_3_strict_one_off_per_week_atomic_annual_and_min_one_clinic_open_day(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import set_assistant_scheduled_off, set_week_locked
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) CalendarTab enforces <=2 排休/week (keeping 2nd with overwork warning, replacing 1st on 3rd) & atomic batch 特休 rejecting locked 排休
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                win.calendar_tab._on_leave_cell_clicked("2027-01-04")
                self.assertEqual(win.state.assistants["Aria"].scheduled_off_dates, ["2027-01-04"])

                # Picking a 2nd day in same week keeps BOTH (max 2 排休/week)
                win.calendar_tab._on_leave_cell_clicked("2027-01-05")
                self.assertEqual(win.state.assistants["Aria"].scheduled_off_dates, ["2027-01-04", "2027-01-05"])

                # Picking a 3rd day in same week replaces 2027-01-04 cleanly (strictly <= 2 排休/week)
                win.calendar_tab._on_leave_cell_clicked("2027-01-06")
                self.assertEqual(win.state.assistants["Aria"].scheduled_off_dates, ["2027-01-05", "2027-01-06"])

                # Batch selecting 3 dates in same week for 排休 -> rejected atomically
                win.calendar_tab._selected_dates = {"2027-01-07", "2027-01-08", "2027-01-09"}
                win.calendar_tab._apply_scheduled_off()
                self.assertEqual(win.state.assistants["Aria"].scheduled_off_dates, ["2027-01-05", "2027-01-06"])

                # Complete 4/4 weekly 排休 -> lock Aria's cycle -> batch 特休 touching locked 排休 (2027-01-05) + unlocked day (2027-01-07) rejected atomically (ZERO dates written!)
                from dental_scheduler.models import is_assistant_cycle_locked
                for extra_off in ("2026-12-28", "2027-01-12", "2027-01-19"):
                    win.calendar_tab._on_leave_cell_clicked(extra_off)
                win.calendar_tab.btn_lock_week.click()
                self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", 1))
                win.calendar_tab._selected_dates = {"2027-01-05", "2027-01-07"}
                win.calendar_tab._apply_annual_leave()
                self.assertEqual(win.state.assistants["Aria"].annual_leave_dates, [])
                self.assertIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
            finally:
                win.close()

        # 2) P2-3: require_min_one_clinic_on_available_day=True blocks open day with 0 eligible clinics (never silently skipped!)
        st_open = self._build_week_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        st_open.counting_rules["require_min_one_clinic_on_available_day"] = True
        set_assistant_scheduled_off(st_open.assistants["Aria"], "2027-01-04", True)
        set_week_locked(st_open, "2027-01-03", True)
        # Make Aria unqualified for all clinics on 2027-01-05 (set clinics on 2027-01-05 to doctor P, Aria only qualified for K/I/C)
        st_open.assistants["Aria"].qualified_doctors = ["K", "I", "C"]
        for c in st_open.clinics:
            if c.date == "2027-01-05":
                c.doctor_code = "P"
        res_open_f = solve_schedule(st_open, time_limit_sec=5.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertFalse(res_open_f.formal_passed)
        self.assertTrue(any("可用日無可排診次" in cf.reason for cf in res_open_f.conflicts), res_open_f.conflicts)


class TestRound3CodexRemediationAcceptance(unittest.TestCase):
    """Regression suite covering all Round 2 Codex audit findings (P1-A..P1-F, P2-A, P2-B)."""

    def test_r3_01_p1_a_single_week_formal_cannot_finalize_or_enter_annual_stats(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.history import load_year_history
        from dental_scheduler.models import (
            finalize_month_state,
            result_covers_full_month_formal,
            set_assistant_scheduled_off,
            set_week_locked,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        st = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
        set_week_locked(st, "2027-01-03", True)

        res_single = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_single.formal_passed)
        self.assertEqual(res_single.target_week_keys, ["2027-01-03"])
        st.last_result = res_single.to_dict()

        covers_ok, covers_reason = result_covers_full_month_formal(st, st.last_result)
        self.assertFalse(covers_ok)
        self.assertTrue(len(covers_reason) > 0)

        with self.assertRaises(ValueError):
            finalize_month_state(st, require_formal_result=True)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(st, state_path_for_month(root, 2027, 1))
            months, annual = load_year_history(root, 2027)
            self.assertFalse(months[0].counted_in_annual_stats)
            aria_row = next(r for r in annual if r.name == "Aria")
            self.assertEqual(aria_row.months_worked, 0)
            self.assertEqual(aria_row.total_clinics, 0)

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                self.assertFalse(win.set_month_finalized(2027, 1, True))
                self.assertFalse(win.state.finalized)
            finally:
                win.close()

    def test_r3_02_p1_b_auto_finalize_requires_formal_and_manual_finalize_checks_adjacent(self):
        import datetime as dt
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            auto_finalize_past_months,
            create_month_state_from_template,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            # 1) Empty / trial / partial-week past months MUST NOT be auto-finalized,
            #    while a fresh full-month formal past month (2026-09) IS auto-finalized!
            st_empty = AppState(year=2026, month=10)
            save_state(st_empty, state_path_for_month(root, 2026, 10))
            st_trial = create_month_state_from_template(create_demo_state(), 2026, 11, copy_weekday_pattern=True)
            st_trial.last_result = solve_schedule(st_trial, time_limit_sec=5.0, solve_mode="trial").to_dict()
            save_state(st_trial, state_path_for_month(root, 2026, 11))

            # Single-week partial formal past month (2026-08) -> NOT auto-finalized
            from dental_scheduler.models import set_assistant_scheduled_off, set_week_locked
            st_partial = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2026-08-02"], ["Aria"], clinics_per_day=3)
            st_partial.year, st_partial.month = 2026, 8
            set_assistant_scheduled_off(st_partial.assistants["Aria"], "2026-08-03", True)
            set_week_locked(st_partial, "2026-08-02", True)
            r_part = solve_schedule(st_partial, time_limit_sec=8.0, solve_mode="formal", target_week_keys=["2026-08-02"])
            self.assertTrue(r_part.formal_passed)
            st_partial.last_result = r_part.to_dict()
            save_state(st_partial, state_path_for_month(root, 2026, 8))

            # Fresh full-month formal past month (2026-06) -> MUST be auto-finalized!
            st_valid_past = _prepare_formal_ready_month(
                create_month_state_from_template(create_demo_state(), 2026, 6, copy_weekday_pattern=True)
            )
            r_valid = solve_schedule(st_valid_past, time_limit_sec=10.0, solve_mode="formal")
            self.assertTrue(r_valid.formal_passed, r_valid.formal_status_message)
            st_valid_past.last_result = r_valid.to_dict()
            save_state(st_valid_past, state_path_for_month(root, 2026, 6))

            locked = auto_finalize_past_months(root, today=dt.date(2027, 1, 10))
            self.assertEqual(locked, [(2026, 6)])
            self.assertTrue(load_state(state_path_for_month(root, 2026, 6)).finalized)
            self.assertFalse(load_state(state_path_for_month(root, 2026, 8)).finalized)
            self.assertFalse(load_state(state_path_for_month(root, 2026, 10)).finalized)
            self.assertFalse(load_state(state_path_for_month(root, 2026, 11)).finalized)

            # 2) Manual MainWindow.set_month_finalized & finalize_current_and_advance_next_month
            #    AND auto_finalize_past_months MUST detect adjacent-month mutation (stale)!
            dec_st = AppState(
                year=2026,
                month=12,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
                assistants={"Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"])},
                clinics=[
                    ClinicSession(id="2026-12-31_AM_K_EXT", date="2026-12-31", period="AM", doctor_code="K", start_time="08:00", end_time="09:00", min_staff=1, desired_staff=1, min_independent=1, locked_assistants=["Aria"]),
                ],
            )
            save_state(dec_st, state_path_for_month(root, 2026, 12))

            jan_st = _prepare_formal_ready_month(create_demo_state())
            # Solve Jan formally with dec_st as adjacent
            res_jan = solve_schedule(jan_st, time_limit_sec=10.0, solve_mode="formal", adjacent_states=[dec_st])
            self.assertTrue(res_jan.formal_passed, res_jan.formal_status_message)
            jan_st.last_result = res_jan.to_dict()
            save_state(jan_st, state_path_for_month(root, 2027, 1))

            # Now mutate Dec clinic start_time on disk -> Jan's result is STALE via external_fingerprint!
            dec_st.clinics[0].start_time = "08:30"
            save_state(dec_st, state_path_for_month(root, 2026, 12))

            # Even if today is 2027-02-10, stale Jan MUST NOT be auto-finalized!
            locked_stale = auto_finalize_past_months(root, today=dt.date(2027, 2, 10))
            self.assertNotIn((2027, 1), locked_stale)
            self.assertFalse(load_state(state_path_for_month(root, 2027, 1)).finalized)

            app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.switch_month(2027, 1)
                self.assertFalse(win.set_month_finalized(2027, 1, True))
                self.assertFalse(win.state.finalized)
                ny, nm = win.finalize_current_and_advance_next_month(confirm=False)
                self.assertEqual((ny, nm), (2027, 1))
                self.assertFalse(win.state.finalized)
            finally:
                win.close()

    def test_r3_03_p1_c_multi_clinic_same_period_import_fingerprint_9h_and_cross_source_1630(self):
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            compute_external_fingerprint,
            import_adjacent_month_file,
        )

        rules = {
            "K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1),
            "I": DoctorRule(code="I", name="林依靜", color="#7E22CE", min_staff=1, desired_staff=1, min_independent=1),
        }
        assts = {
            "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K", "I"], daily_max_hours=9.0),
            "Mia": Assistant(name="Mia", active=True, is_independent=True, qualified_doctors=["K", "I"], daily_max_hours=9.0),
        }

        # 1) Same (date, period, doctor) with TWO distinct times (14:00-15:00 & 15:00-16:00) MUST BOTH be imported!
        dec_multi = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants=assts,
            clinics=[
                ClinicSession(id="2026-12-31_PM_K_1", date="2026-12-31", period="PM", doctor_code="K", start_time="14:00", end_time="15:00", min_staff=1, desired_staff=1, min_independent=1),
                ClinicSession(id="2026-12-31_PM_K_2", date="2026-12-31", period="PM", doctor_code="K", start_time="15:00", end_time="16:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
            last_result={"clinic_assignments": {"2026-12-31_PM_K_1": ["Aria"], "2026-12-31_PM_K_2": ["Aria"]}},
        )
        jan_imp = AppState(year=2027, month=1, is_demo_data=False, pending_dates=[], doctor_rules=rules, assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()})
        with tempfile.TemporaryDirectory() as tmpdir:
            p_dec = Path(tmpdir) / "state_2026_12.json"
            save_state(dec_multi, p_dec)
            summary = import_adjacent_month_file(jan_imp, p_dec)
            self.assertEqual(summary["imported_clinics"], 2)
            self.assertEqual(len(jan_imp.clinics), 2)

        # 2) External fingerprint MUST change when an external shift's start_time moves!
        jan_fp = AppState(year=2027, month=1, is_demo_data=False, pending_dates=[], doctor_rules=rules, assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()})
        fp1 = compute_external_fingerprint(jan_fp, [dec_multi])
        dec_multi.clinics[1].start_time = "15:15"
        fp2 = compute_external_fingerprint(jan_fp, [dec_multi])
        self.assertNotEqual(fp1, fp2)

        # 3) Non-overlapping external (4h + 3h = 7h) + local (3h) = 10h > 9h daily cap -> Aria MUST be blocked!
        dec_7h = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants=assts,
            clinics=[
                ClinicSession(id="2026-12-31_AM_K", date="2026-12-31", period="AM", doctor_code="K", start_time="08:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1),
                ClinicSession(id="2026-12-31_PM_I", date="2026-12-31", period="PM", doctor_code="I", start_time="13:00", end_time="16:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
            last_result={"clinic_assignments": {"2026-12-31_AM_K": ["Aria"], "2026-12-31_PM_I": ["Aria"]}},
        )
        jan_3h = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()},
            clinics=[
                ClinicSession(id="2026-12-31_EVE_K", date="2026-12-31", period="EVE", doctor_code="K", start_time="18:00", end_time="21:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
        )
        companion = add_clinic_session(jan_3h, "2026-12-31", "PM", "K", "16:30", "18:00")
        companion.locked_assistants = ["Mia"]
        res_9h = solve_schedule(jan_3h, time_limit_sec=5.0, solve_mode="trial", adjacent_states=[dec_7h])
        self.assertNotIn("Aria", res_9h.clinic_assignments["2026-12-31_EVE_K"])
        self.assertIn("Mia", res_9h.clinic_assignments["2026-12-31_EVE_K"])

        # 4) Cross-source (external Dr.I PM 14:00-16:30 + local Dr.K PM 16:30-18:00) combined handoff counts as 1 clinic!
        dec_i = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants=assts,
            clinics=[
                ClinicSession(id="2026-12-31_PM_I", date="2026-12-31", period="PM", doctor_code="I", start_time="14:00", end_time="16:30", min_staff=1, desired_staff=1, min_independent=1),
            ],
            last_result={"clinic_assignments": {"2026-12-31_PM_I": ["Aria"]}},
        )
        jan_k = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants={k: Assistant.from_dict(v.to_dict()) for k, v in assts.items()},
            clinics=[
                ClinicSession(id="2026-12-31_PM_K", date="2026-12-31", period="PM", doctor_code="K", start_time="16:30", end_time="18:00", min_staff=1, desired_staff=1, min_independent=1, locked_assistants=["Aria"]),
            ],
        )
        jan_k.counting_rules["handoff_1630_count_mode"] = "combined"
        res_comb = solve_schedule(jan_k, time_limit_sec=5.0, solve_mode="trial", adjacent_states=[dec_i])
        row_a = next(r for r in res_comb.weekly_quota_rows if r["assistant_name"] == "Aria" and r["week_key"] == "2026-12-27")
        self.assertEqual(row_a["actual_clinics"], 1)

    def test_r3_04_p1_d_sunday_imported_duty_and_role_locks_archived_while_clinic_rejected(self):
        from dental_scheduler.models import AppState

        base = create_demo_state().to_dict()
        # Round 6 P1-3: Legacy JSON saves containing retired Sunday imported_duty_slots or role_locks
        # MUST load cleanly for HistoryTab archival inspection without raising ValueError!
        leg_imp = dict(base)
        leg_imp["imported_duty_slots"] = {
            "2027-01-03_AM_duty": {
                "id": "2027-01-03_AM_duty",
                "date": "2027-01-03",
                "period": "AM",
                "role_type": "duty",
                "start_time": "09:00",
                "end_time": "12:00",
                "assistants": ["Aria"],
            }
        }
        st_leg_imp = AppState.from_dict(leg_imp)
        self.assertIn("2027-01-03_AM_duty", st_leg_imp.imported_duty_slots)

        leg_lock = dict(base)
        leg_lock["role_locks"] = {"2027-01-03_AM_duty": ["Aria"]}
        st_leg_lock = AppState.from_dict(leg_lock)
        self.assertEqual(st_leg_lock.role_locks.get("2027-01-03_AM_duty"), ["Aria"])

        # Active clinic session on Sunday MUST still raise ValueError
        bad_clinic = dict(base)
        bad_clinic["clinics"] = list(base["clinics"]) + [
            {
                "id": "2027-01-03_AM_K",
                "date": "2027-01-03",
                "period": "AM",
                "doctor_code": "K",
                "start_time": "09:00",
                "end_time": "12:00",
                "cancelled": False,
                "custom_min_staff": None,
                "custom_desired_staff": None,
                "custom_min_independent": None,
                "allow_non_qualified": False,
                "notes": "",
            }
        ]
        with self.assertRaises(ValueError):
            AppState.from_dict(bad_clinic)

        # Retired duty records produce zero role tasks/assignments in solver
        res_mem1 = solve_schedule(st_leg_imp, time_limit_sec=5.0, solve_mode="trial")
        self.assertEqual(res_mem1.role_assignments, {})

        res_mem2 = solve_schedule(st_leg_lock, time_limit_sec=5.0, solve_mode="trial")
        self.assertEqual(res_mem2.role_assignments.get("2027-01-03_AM_duty", []), [])

    def test_r3_05_p1_e_min_one_clinic_open_day_infeasible_in_both_formal_and_diagnostic(self):
        from dental_scheduler.models import set_assistant_scheduled_off, set_week_locked

        st_open = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], ["Aria"], clinics_per_day=3)
        st_open.counting_rules["require_min_one_clinic_on_available_day"] = True
        set_assistant_scheduled_off(st_open.assistants["Aria"], "2027-01-04", True)
        set_week_locked(st_open, "2027-01-03", True)
        st_open.assistants["Aria"].qualified_doctors = ["K", "I", "C"]
        for c in st_open.clinics:
            if c.date == "2027-01-05":
                c.doctor_code = "P"

        for mode in ("formal", "diagnostic"):
            res = solve_schedule(st_open, time_limit_sec=5.0, solve_mode=mode, target_week_keys=["2027-01-03"])
            self.assertEqual(res.status, "INFEASIBLE", f"Expected INFEASIBLE in {mode}, got {res.status}")
            self.assertFalse(res.has_incumbent, f"Expected has_incumbent=False in {mode}")
            self.assertFalse(res.formal_passed)
            self.assertTrue(any("可用日無可排診次" in cf.reason for cf in res.conflicts), res.conflicts)

    def test_r3_06_p1_f_blank_month_output_never_silently_auto_solves(self):
        import sys
        from unittest import mock
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, state_path_for_month
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(AppState(year=2027, month=6), state_path_for_month(root, 2027, 6))
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.switch_month(2027, 6)
                win.result = None
                with mock.patch.object(win, "run_solve", wraps=win.run_solve) as spy_solve:
                    self.assertFalse(win._ensure_fresh_result_for_output("匯出 Excel"))
                    self.assertIsNone(win.export_excel(str(root / "blank.xlsx")))
                    self.assertIsNone(win.open_print_preview())
                    self.assertEqual(spy_solve.call_count, 0)
            finally:
                win.close()

    def test_r3_07_p2_a_history_tab_renders_duty_only_dates_with_linda_trainee(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, Assistant, DOCTOR_PALETTE, DoctorRule, RoleRule, state_path_for_month
        from dental_scheduler.qt_ui.main_window import MainWindow

        st = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=1, desired_staff=1, min_independent=1)},
            role_rules={
                "AM_duty": RoleRule(role_type="duty", label="值日生", period="AM", status="enabled", required_count=1, allow_concurrent_chairside=True, start_time="09:00", end_time="12:00"),
            },
            assistants={
                "Linda": Assistant(name="Linda", active=True, is_independent=False, is_trainee=True, qualified_doctors=["I"], can_duty=True),
            },
            clinics=[],  # ZERO clinics on 2027-01-04!
            role_locks={"2027-01-04_AM_duty": ["Linda"]},
        )
        st.last_result = {"role_assignments": {"2027-01-04_AM_duty": ["Linda"]}, "clinic_assignments": {}}

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(st, state_path_for_month(root, 2027, 1))
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.history_tab.refresh()
                win.history_tab._render_month_roster(win.history_tab._months[0])
                app.processEvents()
                self.assertEqual(win.history_tab.month_roster_table.rowCount(), 1)
                self.assertEqual(win.history_tab.month_roster_table.item(0, 0).text(), "2027-01-04")
                self.assertIn("Linda(見習)", win.history_tab.month_roster_table.item(0, 1).text())
            finally:
                win.close()

    def test_r3_08_round3_external_imported_duty_time_change_and_formal_cross_source_1630(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            check_result_freshness,
            compute_external_fingerprint,
            finalize_month_state,
            set_assistant_scheduled_off,
            set_week_locked,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) External boundary-date clinic time-change (2026-12-31_PM_K: 14:00-15:00 -> 15:00-16:00) MUST invalidate
        #    compute_external_fingerprint, mark check_result_freshness == "stale", and block BOTH
        #    finalize_month_state AND MainWindow.finalize_current_and_advance_next_month!
        from dental_scheduler.models import RoleRule
        from dental_scheduler.solver import _collect_external_tasks_by_asst_date

        dec_ext_clinic = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={"Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"])},
            clinics=[
                ClinicSession(id="2026-12-31_AM_K", date="2026-12-31", period="AM", doctor_code="K", start_time="09:00", end_time="10:00", min_staff=1, desired_staff=1, min_independent=1, locked_assistants=["Aria"]),
            ],
            last_result={"clinic_assignments": {"2026-12-31_AM_K": ["Aria"]}},
        )
        jan_st = _prepare_formal_ready_month(create_demo_state())
        res_jan = solve_schedule(jan_st, time_limit_sec=10.0, solve_mode="formal", adjacent_states=[dec_ext_clinic])
        self.assertTrue(res_jan.formal_passed, res_jan.formal_status_message)
        jan_st.last_result = res_jan.to_dict()
        fp_before = compute_external_fingerprint(jan_st, [dec_ext_clinic])
        self.assertEqual(check_result_freshness(jan_st, jan_st.last_result, adjacent_states=[dec_ext_clinic])[0], "fresh")

        dec_ext_clinic.clinics[0].start_time = "10:00"
        dec_ext_clinic.clinics[0].end_time = "11:00"
        fp_after = compute_external_fingerprint(jan_st, [dec_ext_clinic])
        self.assertNotEqual(fp_before, fp_after)
        self.assertEqual(check_result_freshness(jan_st, jan_st.last_result, adjacent_states=[dec_ext_clinic])[0], "stale")
        with self.assertRaises(ValueError):
            finalize_month_state(jan_st, require_formal_result=True, adjacent_states=[dec_ext_clinic])

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(dec_ext_clinic, state_path_for_month(root, 2026, 12))
            save_state(jan_st, state_path_for_month(root, 2027, 1))
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.switch_month(2027, 1)
                self.assertFalse(win.set_month_finalized(2027, 1, True))
                ny, nm = win.finalize_current_and_advance_next_month(confirm=False)
                self.assertEqual((ny, nm), (2027, 1))
                self.assertFalse(win.state.finalized)
            finally:
                win.close()

        # 3) Retired duty verification: legacy imported_duty_slots & role_rules["PM_duty"] in adjacent/local states
        #    produce ZERO external duty tasks and ZERO local role assignments!
        dec_legacy_duty = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            role_rules={"PM_duty": RoleRule(role_type="duty", label="值日生", period="PM", status="enabled", required_count=1, allow_concurrent_chairside=False, start_time="14:00", end_time="17:00")},
            assistants={
                "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"], can_duty=True),
                "Mia": Assistant(name="Mia", active=True, is_independent=True, qualified_doctors=["K"], can_duty=True),
            },
            imported_duty_slots={
                "2027-01-02_PM_duty": {"id": "2027-01-02_PM_duty", "date": "2027-01-02", "period": "PM", "role_type": "duty", "start_time": "14:00", "end_time": "17:00", "assistants": ["Aria"]}
            },
            role_locks={"2027-01-02_PM_duty": ["Aria"]},
        )
        jan_oob = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={
                "Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"]),
                "Mia": Assistant(name="Mia", active=True, is_independent=True, qualified_doctors=["K"]),
            },
            clinics=[
                ClinicSession(id="2027-01-02_PM_K", date="2027-01-02", period="PM", doctor_code="K", start_time="14:00", end_time="17:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
        )
        add_clinic_session(jan_oob, "2027-01-02", "AM", "K", "09:00", "12:00")
        ext_map = _collect_external_tasks_by_asst_date(jan_oob, [dec_legacy_duty])
        self.assertEqual(ext_map, {})
        res_oob = solve_schedule(jan_oob, time_limit_sec=5.0, solve_mode="trial", adjacent_states=[dec_legacy_duty])
        self.assertEqual(res_oob.role_assignments, {})
        self.assertGreaterEqual(len(res_oob.clinic_assignments["2027-01-02_PM_K"]), 1)

        # 2) Cross-source 16:30 combined handoff verified directly under solve_mode="formal" (12-clinic equality!)
        #    Week 2026-12-27 (Dec 28..Jan 2, no holidays): Aria has 排休 on Dec 28.
        #    External dec_ext has 2026-12-31_PM_I (14:00-16:30) worked by Aria.
        #    Local jan_formal has 2026-12-31_PM_K (16:30-18:00) locked to Aria + 11 other slots (total 12 local + 1 ext = 13 raw,
        #    which equals strictly 12 under combined 16:30 handoff -> formal_passed=True ONLY because CP-SAT deducts 1!).
        jan_formal = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2026-12-27"], ["Aria"], clinics_per_day=3, desired_staff=1, min_staff=1
        )
        jan_formal.year, jan_formal.month = 2027, 1
        jan_formal.holiday_dates = {}
        jan_formal.counting_rules["handoff_1630_count_mode"] = "combined"
        # Move 2026-12-31_PM_I into external dec_ext & put 2026-12-31_PM_K (16:30-18:00) locally
        jan_formal.clinics = [c for c in jan_formal.clinics if c.id != "2026-12-31_PM_I"]
        k_31 = add_clinic_session(jan_formal, "2026-12-31", "PM", "K", "16:30", "18:00")
        k_31.locked_assistants = ["Aria"]
        for cid in ("2026-12-30_EVE_C", "2027-01-01_EVE_C", "2027-01-02_AM_C"):
            jan_formal.get_clinic(cid).cancelled = True
        jan_formal.get_clinic("2026-12-31_EVE_C").end_time = "20:00"
        set_assistant_scheduled_off(jan_formal.assistants["Aria"], "2026-12-28", True)
        set_week_locked(jan_formal, "2026-12-27", True)

        dec_ext = AppState(
            year=2026,
            month=12,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"I": DoctorRule(code="I", name="林依靜", color="#7E22CE", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={"Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["I"])},
            clinics=[
                ClinicSession(id="2026-12-31_PM_I", date="2026-12-31", period="PM", doctor_code="I", start_time="14:00", end_time="16:30", min_staff=1, desired_staff=1, min_independent=1),
            ],
            last_result={"clinic_assignments": {"2026-12-31_PM_I": ["Aria"]}},
        )

        # Under combined mode, Aria MUST take 12 local clinics + 1 external Dr.I (paired with local Dr.K 16:30) = 12 formal clinics!
        res_f_comb = solve_schedule(
            jan_formal,
            time_limit_sec=10.0,
            solve_mode="formal",
            target_week_keys=["2026-12-27"],
            adjacent_states=[dec_ext],
        )
        self.assertTrue(res_f_comb.formal_passed, res_f_comb.formal_status_message)
        local_assigned_cnt = sum(1 for cid, ns in res_f_comb.clinic_assignments.items() if "Aria" in ns)
        self.assertEqual(local_assigned_cnt, 12, "Combined 16:30 cross-source handoff must require 12 local + 1 ext = 12 net clinics")
        row_f = next(r for r in res_f_comb.weekly_quota_rows if r["assistant_name"] == "Aria" and r["week_key"] == "2026-12-27")
        self.assertEqual((row_f["required_clinics"], row_f["actual_clinics"], row_f["delta"]), (12, 12, 0))

    def test_r3_09_user_rule_avoid_single_clinic_half_day(self):
        from collections import Counter
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            set_assistant_scheduled_off,
            set_week_locked,
        )

        # 1) Formal 12-clinic week (5 working days x 3 slots = 15 slots): MUST have 0 single-clinic working days (0 or >=2 per day!)
        st = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia"], clinics_per_day=3, desired_staff=1, min_staff=1
        )
        set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
        set_assistant_scheduled_off(st.assistants["Mia"], "2027-01-05", True)
        set_week_locked(st, "2027-01-03", True)
        res = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res.formal_passed, res.formal_status_message)
        for name in ("Aria", "Mia"):
            day_cnts = Counter(s["date"] for s in res.assistant_stats[name].shifts if s.get("task_type", "clinic") == "clinic")
            self.assertEqual(sum(day_cnts.values()), 12)
            for d_s, cnt in day_cnts.items():
                self.assertGreaterEqual(cnt, 2, f"{name} got isolated 1-clinic half-day on {d_s}: {dict(day_cnts)}")

        # 2) Real create_demo_state() trial AND real full-month 2027-01 formal schedule -> 0 single-clinic working days!
        demo_st = create_demo_state()
        res_demo = solve_schedule(demo_st, time_limit_sec=10.0, solve_mode="trial")
        self.assertEqual(res_demo.complete_clinics, 135)
        for a in demo_st.active_assistants():
            if a.is_trainee:
                continue
            d_cnts = Counter(s["date"] for s in res_demo.assistant_stats[a.name].shifts if s.get("task_type", "clinic") == "clinic")
            for d_s, cnt in d_cnts.items():
                self.assertGreaterEqual(cnt, 2, f"Demo trial gave {a.name} 1-clinic day on {d_s}: {dict(d_cnts)}")

        formal_st = _prepare_formal_ready_month(create_demo_state())
        res_formal = solve_schedule(formal_st, time_limit_sec=12.0, solve_mode="formal")
        self.assertTrue(res_formal.formal_passed, res_formal.formal_status_message)
        for a in formal_st.active_assistants():
            if a.is_trainee:
                continue
            d_cnts = Counter(s["date"] for s in res_formal.assistant_stats[a.name].shifts if s.get("task_type", "clinic") == "clinic")
            for d_s, cnt in d_cnts.items():
                self.assertGreaterEqual(cnt, 2, f"Formal Jan 2027 gave {a.name} 1-clinic day on {d_s}: {dict(d_cnts)}")

        # 3) A single-clinic day can be solved as a diagnostic gap without assigning a singleton.
        st_edge = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1)},
            assistants={"Aria": Assistant(name="Aria", active=True, is_independent=True, qualified_doctors=["K"])},
            clinics=[
                ClinicSession(id="2027-01-04_AM_K", date="2027-01-04", period="AM", doctor_code="K", start_time="09:00", end_time="12:00", min_staff=1, desired_staff=1, min_independent=1),
            ],
        )
        res_edge = solve_schedule(st_edge, time_limit_sec=5.0, solve_mode="trial")
        self.assertEqual(res_edge.complete_clinics, 0)
        self.assertEqual(res_edge.clinic_assignments["2027-01-04_AM_K"], [])

    def test_r3_10_overflow_shortfall_annual_leave_alerts_and_gui_banners(self):
        import sys
        from unittest import mock
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            compute_state_fingerprint,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            set_week_locked,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Dr.K half-month leave (cancel all Dr.K clinics in W2 2027-01-03 & W3 2027-01-10) -> critical overflow alerts!
        st_k_leave = create_demo_state()
        w2_w3_dates = set(week_workdates_mon_sat("2027-01-03")) | set(week_workdates_mon_sat("2027-01-10"))
        for c in st_k_leave.clinics:
            if c.doctor_code == "K" and c.date in w2_w3_dates:
                c.cancelled = True
        res_ov = solve_schedule(st_k_leave, time_limit_sec=10.0, solve_mode="trial")
        ov_w2 = [a for a in res_ov.weekly_overflow_alerts if a.get("week_key") == "2027-01-03" and a.get("alert_kind") == "overflow"]
        self.assertTrue(ov_w2, res_ov.weekly_overflow_alerts)
        self.assertEqual(ov_w2[0]["severity"], "critical")
        self.assertIn("K", ov_w2[0]["cancelled_doctors"])
        self.assertGreater(ov_w2[0]["overflow_over_desired"], 0)
        self.assertGreater(ov_w2[0]["suggested_annual_leave_days"], 0)
        self.assertIn("特休", res_ov.overflow_notice)

        # Round-trip to_dict / from_dict preserves weekly_overflow_alerts & overflow_notice
        res_rt = ScheduleResult.from_dict(res_ov.to_dict())
        self.assertEqual(len(res_rt.weekly_overflow_alerts), len(res_ov.weekly_overflow_alerts))
        self.assertEqual(res_rt.overflow_notice, res_ov.overflow_notice)

        # Adding 特休 days in W2 reduces overflow_over_desired cleanly!
        before_ov = ov_w2[0]["overflow_over_desired"]
        for i, a in enumerate(st_k_leave.active_assistants()):
            if not a.is_trainee and i < 4:
                set_assistant_annual_leave(a, "2027-01-05", True)
                set_assistant_annual_leave(a, "2027-01-06", True)
        res_relieved = solve_schedule(st_k_leave, time_limit_sec=10.0, solve_mode="trial")
        ov_w2_after = [a for a in res_relieved.weekly_overflow_alerts if a.get("week_key") == "2027-01-03" and a.get("alert_kind") == "overflow"]
        after_ov = ov_w2_after[0]["overflow_over_desired"] if ov_w2_after else 0
        self.assertLess(after_ov, before_ov)

        # 2) Standalone shortfall (1 purple + 3 red, max 5 feasible < 6 required) -> emits "shortfall" alert with 特休 suggestion!
        st_sf = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], ["Aria"], clinics_per_day=3, desired_staff=1, min_staff=1)
        st_sf.get_clinic("2027-01-09_PM_P").cancelled = True
        set_assistant_scheduled_off(st_sf.assistants["Aria"], "2027-01-04", True)
        for d in ("2027-01-05", "2027-01-06", "2027-01-07"):
            set_assistant_annual_leave(st_sf.assistants["Aria"], d, True)
        set_week_locked(st_sf, "2027-01-03", True)
        res_sf = solve_schedule(st_sf, time_limit_sec=10.0, solve_mode="diagnostic", target_week_keys=["2027-01-03"])
        sf_alerts = [a for a in res_sf.weekly_overflow_alerts if a.get("alert_kind") == "shortfall"]
        self.assertTrue(sf_alerts, res_sf.weekly_overflow_alerts)
        self.assertEqual(sf_alerts[0]["severity"], "critical")
        self.assertGreaterEqual(sf_alerts[0]["suggested_annual_leave_days"], 1)
        self.assertIn("特休", res_sf.overflow_notice)

        # 3) GUI banners (GapsTab.overflow_banner, ScheduleTab.overflow_alert_lbl), single warning popup & <=1440 width @zoom=1.20
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_k_leave.last_result = res_ov.to_dict()
            save_state(st_k_leave, root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=True)
            try:
                win.set_zoom_scale(1.20)
                win.resize(1440, 900)
                win.gaps_tab.refresh()
                win.schedule_tab.refresh()
                app.processEvents()
                self.assertFalse(win.gaps_tab.overflow_banner.isHidden())
                self.assertIn("特休", win.gaps_tab.overflow_banner_lbl.text())
                self.assertTrue(win.schedule_tab.overflow_alert_lbl.isHidden())
                self.assertIn("特休", win.schedule_tab.overflow_alert_lbl.text())
                self.assertLessEqual(win.minimumSizeHint().width(), 1440)

                # Single concise information popup on _on_worker_finished
                win._solve_show_popup = True
                res_ov = solve_schedule(
                    win.state, time_limit_sec=5, solve_mode=res_ov.solve_mode,
                    target_week_keys=res_ov.target_week_keys,
                )
                fp = compute_state_fingerprint(win.state, res_ov.target_week_keys)
                with mock.patch.object(QtWidgets.QMessageBox, "warning") as m_warn, mock.patch.object(
                    QtWidgets.QMessageBox, "information"
                ) as m_info:
                    win._on_worker_finished(2027, 1, fp, res_ov, None)
                self.assertEqual(m_info.call_count, 1)
                self.assertEqual(m_warn.call_count, 0)
                self.assertEqual(m_info.call_args[0][1], "排班完成")
                self.assertIn(
                    "AI 已完成初步排班，請開始人工微調，AI 不會介入。",
                    m_info.call_args[0][2],
                )

                # 4) Round 4 & 5 P2-1: Overlapping overflow(17) + shortfall(4) + cycle_shortfall(4) with STALE legacy
                #    overflow_notice containing "合計 25 人天特休" MUST rebuild & show 17 人天 (NEVER 25 人天!) across ALL surfaces!
                from dental_scheduler.qt_ui.main_window import _format_deduplicated_overflow_notice
                from dental_scheduler.solver import compute_deduplicated_annual_leave_days

                overlap_alerts = [
                    {"alert_kind": "overflow", "week_key": "2027-01-03", "week_label": "W2", "severity": "critical", "suggested_annual_leave_days": 17, "summary": "W2 溢出建議 17 人天特休"},
                    {"alert_kind": "shortfall", "week_key": "2027-01-03", "week_label": "W2", "severity": "critical", "suggested_annual_leave_days": 4, "summary": "W2 缺額建議 4 人天特休"},
                    {"alert_kind": "cycle_shortfall", "week_key": "cycle_1", "week_label": "第1四週期", "severity": "warning", "suggested_annual_leave_days": 4, "summary": "第1四週期缺額建議 4 人天特休"},
                ]
                self.assertEqual(compute_deduplicated_annual_leave_days(overlap_alerts), 17)
                res_dedup = ScheduleResult.from_dict(res_ov.to_dict())
                res_dedup.weekly_overflow_alerts = overlap_alerts
                res_dedup.overflow_notice = "⚠ 排班協調與特休建議（合計 25 人天特休）：\n• W2 溢出\n• W2 缺額\n• 第1四週期缺額"
                win.result = res_dedup
                win.state.last_result = res_dedup.to_dict()
                win.gaps_tab.refresh()
                win.schedule_tab.refresh()
                app.processEvents()
                self.assertIn("17 人天", win.schedule_tab.overflow_alert_lbl.text())
                self.assertNotIn("25 人天", win.schedule_tab.overflow_alert_lbl.text())
                self.assertIn("17 人天", win.schedule_tab.overflow_alert_lbl.toolTip())
                self.assertNotIn("25 人天", win.schedule_tab.overflow_alert_lbl.toolTip())
                self.assertIn("17 人天", win.gaps_tab.overflow_banner_lbl.text())
                self.assertNotIn("25 人天", win.gaps_tab.overflow_banner_lbl.text())
                dedup_text = _format_deduplicated_overflow_notice(overlap_alerts, res_dedup.overflow_notice)
                self.assertIn("17 人天", dedup_text)
                self.assertNotIn("25 人天", dedup_text)
                with mock.patch.object(QtWidgets.QMessageBox, "warning") as m_warn2, mock.patch.object(
                    QtWidgets.QMessageBox, "information"
                ) as m_info2:
                    win._on_worker_finished(2027, 1, fp, res_dedup, None)
                self.assertEqual(m_info2.call_count, 1)
                self.assertEqual(m_warn2.call_count, 0)
                self.assertIn(
                    "AI 已完成初步排班，請開始人工微調，AI 不會介入。",
                    m_info2.call_args[0][2],
                )
            finally:
                win.close()

    def test_r3_11_surplus_11_proviso_4week_48_balance_and_settings_toggle(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            compute_state_fingerprint,
            result_covers_full_month_formal,
            set_assistant_scheduled_off,
            set_week_locked,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Full 4-week cycle (28 days: 2026-12-27, 2027-01-03, 2027-01-10, 2027-01-17):
        #    4 assistants rotate Mon (3 slots -> max 11 clinics) vs Tue/Wed/Thu/Fri (2 slots + Sat 3 slots -> 12 clinics)
        #    once each across the 4 weeks -> EVERY assistant finishes at 47 / 48 (max - min == 0, cap <= 12, 0 single days)!
        from collections import Counter
        import datetime as dt
        from dental_scheduler.models import AppState, Assistant, DoctorRule, RoleRule, DOCTOR_PALETTE

        cyc_weeks = ["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"]
        rules_4w = {
            "K": DoctorRule(code="K", name="郭俊良", color=DOCTOR_PALETTE["K"]["solid"], min_staff=1, desired_staff=1, min_independent=1),
            "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=1, desired_staff=1, min_independent=1),
            "C": DoctorRule(code="C", name="張齡之", color=DOCTOR_PALETTE["C"]["solid"], min_staff=1, desired_staff=1, min_independent=1),
        }
        names_4 = ["Aria", "Mia", "Emily", "Zoey"]
        st = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules_4w,
            assistants={
                nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"], can_duty=True)
                for nm in names_4
            },
        )
        for ck in list(st.counting_rules.keys()):
            if ck.endswith("_confirmed"):
                st.counting_rules[ck] = True
        for wk_idx, wk in enumerate(cyc_weeks):
            wds = week_workdates_mon_sat(wk)
            # Mon = 3 slots (AM, PM, EVE); Tue..Fri = 2 slots (AM, PM); Sat = 3 slots (AM1, AM2, PM) -> total 14 slots!
            add_clinic_session(st, wds[0], "AM", "K", "09:00", "12:00")
            add_clinic_session(st, wds[0], "PM", "I", "14:00", "16:30")
            add_clinic_session(st, wds[0], "EVE", "C", "18:00", "21:00")
            for wd_s in wds[1:5]:
                add_clinic_session(st, wd_s, "AM", "K", "09:00", "12:00")
                add_clinic_session(st, wd_s, "PM", "C", "14:00", "17:00")
            add_clinic_session(st, wds[5], "AM", "K", "09:00", "11:00")
            add_clinic_session(st, wds[5], "AM", "I", "11:00", "13:00")
            add_clinic_session(st, wds[5], "PM", "C", "14:00", "17:00")
            # Rotate Mon off across the 4 assistants cleanly (1 week on Mon=11, 3 weeks on Tue-Thu=12)
            for a_idx, nm in enumerate(names_4):
                off_idx = (a_idx + wk_idx) % 4  # Mon, Tue, Wed, Thu rotated once per teammate
                set_assistant_scheduled_off(st.assistants[nm], wds[off_idx], True)
            set_week_locked(st, wk, True)

        # Finalized clinic rule: allow_surplus_11_proviso defaults to True
        self.assertTrue(st.counting_rules.get("allow_surplus_11_proviso", False))
        st.counting_rules["allow_surplus_11_proviso"] = True
        res_4w = solve_schedule(st, time_limit_sec=12.0, solve_mode="formal", target_week_keys=cyc_weeks)
        self.assertTrue(res_4w.formal_passed, res_4w.formal_status_message)
        for row in res_4w.weekly_quota_rows:
            self.assertLessEqual(row["actual_clinics"], 12)
            self.assertGreaterEqual(row["actual_clinics"], 11)
        for a_nm in names_4:
            dc = Counter(s["date"] for s in res_4w.assistant_stats[a_nm].shifts if s.get("task_type", "clinic") == "clinic")
            for d_s, cnt in dc.items():
                self.assertGreaterEqual(cnt, 2, f"4-week cycle gave {a_nm} 1-clinic day on {d_s}")
        cyc1_rows = [r for r in res_4w.cycle_summary_rows if r.get("cycle_index") == 1 and r.get("assistant_name") in names_4]
        self.assertEqual(len(cyc1_rows), 4)
        cyc_totals = [r["actual_clinics"] for r in cyc1_rows]
        self.assertEqual(cyc_totals, [47, 47, 47, 47])
        self.assertLessEqual(max(cyc_totals) - min(cyc_totals), 1)

        # 1b) Round 5 P2-2: Swapping finalized Jan prior-cycle 11-clinic deficit between teammates
        #     invalidates Feb compute_external_fingerprint() & marks cached result "stale"!
        from dental_scheduler.models import check_result_freshness, compute_external_fingerprint
        rules_fp = {
            "K": DoctorRule(code="K", name="郭俊良", color=DOCTOR_PALETTE["K"]["solid"], min_staff=1, desired_staff=3, min_independent=1),
            "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=1, desired_staff=3, min_independent=1),
            "C": DoctorRule(code="C", name="張齡之", color=DOCTOR_PALETTE["C"]["solid"], min_staff=1, desired_staff=3, min_independent=1),
        }
        st_fp_test = _prepare_formal_ready_month(
            AppState(
                year=2027,
                month=2,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules=rules_fp,
                assistants={
                    nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"])
                    for nm in names_4
                },
            )
        )
        jan_aria11 = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules_4w,
            assistants={
                nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"])
                for nm in names_4
            },
            finalized=True,
        )
        jan_aria11.last_result = {
            "weekly_quota_rows": [
                {"assistant_name": "Aria", "week_key": "2027-01-24", "cycle_index": 2, "data_complete": True, "required_clinics": 12, "actual_clinics": 11, "delta": -1, "proviso_11_applied": True},
                {"assistant_name": "Mia", "week_key": "2027-01-24", "cycle_index": 2, "data_complete": True, "required_clinics": 12, "actual_clinics": 12, "delta": 0, "proviso_11_applied": False},
            ]
        }
        jan_mia11 = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules_4w,
            assistants={
                nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"])
                for nm in names_4
            },
            finalized=True,
        )
        jan_mia11.last_result = {
            "weekly_quota_rows": [
                {"assistant_name": "Aria", "week_key": "2027-01-24", "cycle_index": 2, "data_complete": True, "required_clinics": 12, "actual_clinics": 12, "delta": 0, "proviso_11_applied": False},
                {"assistant_name": "Mia", "week_key": "2027-01-24", "cycle_index": 2, "data_complete": True, "required_clinics": 12, "actual_clinics": 11, "delta": -1, "proviso_11_applied": True},
            ]
        }
        feb_tks = ["2027-01-31", "2027-02-07", "2027-02-14"]
        res_fp_rot = solve_schedule(
            st_fp_test, time_limit_sec=10.0, solve_mode="formal", target_week_keys=feb_tks, adjacent_states=[jan_aria11]
        )
        self.assertTrue(res_fp_rot.formal_passed, res_fp_rot.formal_status_message)
        st_fp_test.last_result = res_fp_rot.to_dict()
        self.assertNotEqual(
            compute_external_fingerprint(st_fp_test, [jan_aria11], target_week_keys=feb_tks),
            compute_external_fingerprint(st_fp_test, [jan_mia11], target_week_keys=feb_tks),
        )
        self.assertEqual(check_result_freshness(st_fp_test, st_fp_test.last_result, adjacent_states=[jan_mia11])[0], "stale")

        # 1c) Round 5 P1-1: When 12 clinics IS reachable on a severe-surplus week ONLY by taking 1-clinic days
        #     (e.g. 3+3+2+2+1+1 = 12 vs dropping to 11 to avoid single-clinic days), reachable 12 MUST NEVER drop to 11!
        st_reach12 = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules_4w,
            assistants={nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"]) for nm in names_4},
        )
        for ck in list(st_reach12.counting_rules.keys()):
            if ck.endswith("_confirmed"):
                st_reach12.counting_rules[ck] = True
        # 12 reachable as Tue/Thu full days and Wed/Fri/Sat adjacent pairs.
        add_clinic_session(st_reach12, "2027-01-04", "AM", "K", "09:00", "12:00")
        for d in ("2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08", "2027-01-09"):
            add_clinic_session(st_reach12, d, "AM", "K", "09:00", "12:00")
            add_clinic_session(st_reach12, d, "PM", "I", "14:00", "16:30")
            if d in ("2027-01-05", "2027-01-07"):
                add_clinic_session(st_reach12, d, "EVE", "C", "18:00", "21:00")
        for nm in names_4:
            set_assistant_scheduled_off(st_reach12.assistants[nm], "2027-01-04", True)
        set_week_locked(st_reach12, "2027-01-03", True)
        res_reach12 = solve_schedule(st_reach12, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_reach12.formal_passed, res_reach12.formal_status_message)
        for row in res_reach12.weekly_quota_rows:
            self.assertEqual(row["actual_clinics"], 12)
            self.assertFalse(row.get("proviso_11_applied", False))

        # 1d) Round 5 P1-2: National holiday week (required=10) & annual-leave week (required=10) MUST NEVER drop to 9!
        from dental_scheduler.models import set_assistant_annual_leave, set_national_holiday
        st_hol9 = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], names_4, clinics_per_day=2, min_staff=1, desired_staff=1
        )
        # Keep only 9 open clinics on Tue-Sat (cancel Sat AM_C -> Tue2+Wed2+Thu2+Fri2+Sat1 = 9 slots)
        st_hol9.get_clinic("2027-01-09_AM_C").cancelled = True
        set_national_holiday(st_hol9, "2027-01-04", True, "測試國假")
        for nm in names_4:
            set_assistant_scheduled_off(st_hol9.assistants[nm], "2027-01-04", True)
        st_hol9.counting_rules["allow_surplus_11_proviso"] = True
        set_week_locked(st_hol9, "2027-01-03", True)
        res_hol9 = solve_schedule(st_hol9, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertFalse(res_hol9.formal_passed, "Holiday week (req=10) MUST NOT drop to 9 via 11-clinic proviso!")

        # Annual-leave week (1 annual leave -> req=10, max feasible 9) MUST ALSO fail formal even with opt-in proviso!
        # Keep Mon=排休, Tue=特休, Wed3+Thu3+Fri2+Sat1 = 9 feasible vs 10 required:
        st_ann9 = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], names_4, clinics_per_day=3, min_staff=1, desired_staff=1
        )
        st_ann9.counting_rules["allow_surplus_11_proviso"] = True
        for nm in names_4:
            set_assistant_scheduled_off(st_ann9.assistants[nm], "2027-01-04", True)
            set_assistant_annual_leave(st_ann9.assistants[nm], "2027-01-05", True)
        st_ann9.get_clinic("2027-01-08_EVE_C").cancelled = True
        st_ann9.get_clinic("2027-01-09_AM_C").cancelled = True
        st_ann9.get_clinic("2027-01-09_PM_P").cancelled = True
        set_week_locked(st_ann9, "2027-01-03", True)
        # Wed(3) + Thu(3) + Fri(2) + Sat(1) = 9 feasible vs 10 required
        res_ann9 = solve_schedule(st_ann9, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertFalse(res_ann9.formal_passed, "Annual-leave week (req=10) MUST NOT drop to 9 via 11-clinic proviso!")

        # Severe-surplus week where ONLY 11 clinics is feasible (e.g. 11 non-overlapping clinics across 5 working days):
        # Default (False) -> fails formal; Opt-in (True) -> formal_passed=True with proviso_11_applied=True & cycle_shortfall alert!
        st_11 = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily", "Zoey"], clinics_per_day=3, min_staff=1, desired_staff=1
        )
        # Cancel 4 clinics on Tue-Fri EVE so Mon=排休 leaves 5 days with 11 open clinics (3+2+2+2+2 = 11) for Aria!
        for d_c in ("2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08"):
            st_11.get_clinic(f"{d_c}_EVE_C").cancelled = True
        for nm in ("Aria", "Mia", "Emily", "Zoey"):
            set_assistant_scheduled_off(st_11.assistants[nm], "2027-01-04", True)
        set_week_locked(st_11, "2027-01-03", True)
        self.assertTrue(st_11.counting_rules["allow_surplus_11_proviso"])
        st_11.counting_rules["allow_surplus_11_proviso"] = False
        res_11_off = solve_schedule(st_11, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertFalse(res_11_off.formal_passed)
        st_11.counting_rules["allow_surplus_11_proviso"] = True
        res_11 = solve_schedule(st_11, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_11.formal_passed, res_11.formal_status_message)
        self.assertTrue(any(r.get("proviso_11_applied") for r in res_11.weekly_quota_rows), res_11.weekly_quota_rows)
        self.assertTrue(any(a.get("alert_kind") == "cycle_shortfall" for a in res_11.weekly_overflow_alerts), res_11.weekly_overflow_alerts)

        # 2) Proviso disabled (False): strict 12-clinic equality, zero proviso_11_applied!
        st_off = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily", "Zoey"], clinics_per_day=3, min_staff=1, desired_staff=1
        )
        st_off.counting_rules["allow_surplus_11_proviso"] = False
        wds = week_workdates_mon_sat("2027-01-03")
        for idx, nm in enumerate(("Aria", "Mia", "Emily", "Zoey")):
            set_assistant_scheduled_off(st_off.assistants[nm], wds[idx % len(wds)], True)
        set_week_locked(st_off, "2027-01-03", True)
        res_off = solve_schedule(st_off, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_off.formal_passed, res_off.formal_status_message)
        for row in res_off.weekly_quota_rows:
            self.assertEqual(row["actual_clinics"], 12)
            self.assertFalse(row.get("proviso_11_applied", False))

        # 3) Verify result_covers_full_month_formal requires complete rows and accepts 11-of-12 proviso ONLY when opt-in enabled
        from dental_scheduler.models import compute_assistant_week_quota
        st_full = _prepare_formal_ready_month(create_demo_state())
        tks_full = ["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"]
        full_rows = []
        for wk_f in tks_full:
            for a_f in st_full.active_assistants():
                if a_f.is_trainee:
                    continue
                q_f = compute_assistant_week_quota(st_full, a_f, wk_f)
                is_proviso = (a_f.name == "Aria" and wk_f == "2027-01-03")
                act_f = (q_f.required_clinics - 1) if is_proviso else q_f.required_clinics
                full_rows.append(
                    {
                        "assistant_name": a_f.name,
                        "week_key": wk_f,
                        "data_complete": True,
                        "required_clinics": q_f.required_clinics,
                        "actual_clinics": act_f,
                        "delta": act_f - q_f.required_clinics,
                        "negative_target": False,
                        "proviso_11_applied": is_proviso,
                    }
                )
        fake_res = {
            "has_incumbent": True,
            "formal_passed": True,
            "target_week_keys": tks_full,
            "weekly_quota_rows": full_rows,
            "shortfall_rows": [],
        }
        # Opt-out (False) MUST reject proviso_11_applied=True; default (True) MUST accept it!
        st_full.counting_rules["allow_surplus_11_proviso"] = False
        ok_default, _ = result_covers_full_month_formal(st_full, fake_res)
        self.assertFalse(ok_default)
        st_full.counting_rules["allow_surplus_11_proviso"] = True
        ok_on, reason_on = result_covers_full_month_formal(st_full, fake_res)
        self.assertTrue(ok_on, reason_on)

        # 4) SettingsTab.chk_allow_surplus_11 defaults True, toggles counting_rules & invalidates state fingerprint
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.settings_tab.refresh()
                self.assertTrue(win.settings_tab.chk_allow_surplus_11.isChecked())
                self.assertTrue(win.state.counting_rules["allow_surplus_11_proviso"])
                fp1 = compute_state_fingerprint(win.state)
                win.settings_tab.chk_allow_surplus_11.setChecked(False)
                app.processEvents()
                self.assertFalse(win.state.counting_rules["allow_surplus_11_proviso"])
                self.assertNotEqual(fp1, compute_state_fingerprint(win.state))
            finally:
                win.close()


class TestRound6AndWeeklySurplusRulesAcceptance(unittest.TestCase):
    """Explicit regressions for Round 6 Codex P1/P2 fixes and #140 user clinic/annual-leave rules."""

    def test_r6_01_p1_1_severe_surplus_16h_cap_preserves_reachable_12(self):
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DOCTOR_PALETTE,
            DoctorRule,
            add_clinic_session,
            set_assistant_scheduled_off,
            set_week_locked,
            week_workdates_mon_sat,
        )

        rules = {
            "K": DoctorRule(code="K", name="郭俊良", color=DOCTOR_PALETTE["K"]["solid"], min_staff=1, desired_staff=4, min_independent=1),
            "I": DoctorRule(code="I", name="林依靜", color=DOCTOR_PALETTE["I"]["solid"], min_staff=1, desired_staff=4, min_independent=1),
            "C": DoctorRule(code="C", name="張齡之", color=DOCTOR_PALETTE["C"]["solid"], min_staff=1, desired_staff=4, min_independent=1),
            "P": DoctorRule(code="P", name="張沛縈", color=DOCTOR_PALETTE["P"]["solid"], min_staff=1, desired_staff=2, min_independent=1),
        }
        names = ["A1", "A2", "A3", "A4"]
        wds = week_workdates_mon_sat("2027-01-03")
        st2 = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants={
                nm: Assistant(
                    name=nm,
                    active=True,
                    is_independent=True,
                    qualified_doctors=(["K", "I", "C", "P"] if nm in ("A1", "A2") else ["K", "I", "C"]),
                    weekly_max_hours=16.0,
                    daily_max_hours=9.0,
                )
                for nm in names
            },
        )
        for ck in list(st2.counting_rules.keys()):
            if ck.endswith("_confirmed"):
                st2.counting_rules[ck] = True
        st2.counting_rules["allow_surplus_11_proviso"] = True
        # A1/A2 qualify for the extra Thursday clinic and can reach 12 within 16h.
        # All four can work an adjacent pair on Saturday.
        add_clinic_session(st2, wds[0], "AM", "K", "09:00", "10:00").cancelled = True
        add_clinic_session(st2, wds[1], "AM", "K", "09:00", "11:00")
        add_clinic_session(st2, wds[1], "PM", "I", "14:00", "15:30")
        add_clinic_session(st2, wds[1], "EVE", "C", "18:00", "19:30")
        for d in wds[2:]:
            add_clinic_session(st2, d, "AM", "K", "09:00", "10:00")
            add_clinic_session(st2, d, "PM", "I", "14:00", "15:00")
        add_clinic_session(st2, wds[3], "EVE", "P", "18:00", "19:00")
        for nm in names:
            set_assistant_scheduled_off(st2.assistants[nm], wds[0], True)
        set_week_locked(st2, "2027-01-03", True)

        res = solve_schedule(st2, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res.formal_passed, res.formal_status_message)
        actuals = sorted(r["actual_clinics"] for r in res.weekly_quota_rows)
        self.assertEqual(actuals, [11, 11, 12, 12], f"Reachable 12s dropped via single-day tradeoff: {actuals}")

    def test_r6_02_p1_2_formal_gate_rejects_holiday_annual_proviso_and_incomplete_rows(self):
        from dental_scheduler.models import (
            compute_assistant_week_quota,
            result_covers_full_month_formal,
            set_assistant_annual_leave,
            set_national_holiday,
        )

        st_hol = _prepare_formal_ready_month(create_demo_state())
        st_hol.counting_rules["allow_surplus_11_proviso"] = True
        set_national_holiday(st_hol, "2027-01-05", True, "測試國假")
        tks = ["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"]

        bad_hol_rows = []
        for wk in tks:
            for a in st_hol.active_assistants():
                if a.is_trainee:
                    continue
                q = compute_assistant_week_quota(st_hol, a, wk)
                cheat = (wk == "2027-01-03" and a.name == "Aria")
                act = (q.required_clinics - 1) if cheat else q.required_clinics
                bad_hol_rows.append(
                    {
                        "assistant_name": a.name,
                        "week_key": wk,
                        "data_complete": True,
                        "required_clinics": q.required_clinics,
                        "actual_clinics": act,
                        "delta": act - q.required_clinics,
                        "negative_target": False,
                        "proviso_11_applied": cheat,
                    }
                )
        ok_hol, msg_hol = result_covers_full_month_formal(
            st_hol,
            {
                "has_incumbent": True,
                "formal_passed": True,
                "target_week_keys": tks,
                "weekly_quota_rows": bad_hol_rows,
                "shortfall_rows": [],
            },
        )
        self.assertFalse(ok_hol, f"Holiday 9-of-10 row MUST be rejected even with proviso_11_applied=True! {msg_hol}")

        # Annual-leave 9-of-10 row marked proviso_11_applied=True MUST also be rejected!
        st_ann = _prepare_formal_ready_month(create_demo_state())
        st_ann.counting_rules["allow_surplus_11_proviso"] = True
        set_assistant_annual_leave(st_ann.assistants["Aria"], "2027-01-12", True)
        bad_ann_rows = []
        for wk in tks:
            for a in st_ann.active_assistants():
                if a.is_trainee:
                    continue
                q = compute_assistant_week_quota(st_ann, a, wk)
                cheat = (wk == "2027-01-10" and a.name == "Aria")
                act = (q.required_clinics - 1) if cheat else q.required_clinics
                bad_ann_rows.append(
                    {
                        "assistant_name": a.name,
                        "week_key": wk,
                        "data_complete": True,
                        "required_clinics": q.required_clinics,
                        "actual_clinics": act,
                        "delta": act - q.required_clinics,
                        "negative_target": False,
                        "proviso_11_applied": cheat,
                    }
                )
        ok_ann, msg_ann = result_covers_full_month_formal(
            st_ann,
            {
                "has_incumbent": True,
                "formal_passed": True,
                "target_week_keys": tks,
                "weekly_quota_rows": bad_ann_rows,
                "shortfall_rows": [],
            },
        )
        self.assertFalse(ok_ann, f"Annual-leave 9-of-10 row MUST be rejected! {msg_ann}")

        # Incomplete or empty weekly_quota_rows MUST be rejected even if target_week_keys matches!
        ok_inc, _ = result_covers_full_month_formal(
            st_hol,
            {
                "has_incumbent": True,
                "formal_passed": True,
                "target_week_keys": tks,
                "weekly_quota_rows": bad_hol_rows[:2],
                "shortfall_rows": [],
            },
        )
        self.assertFalse(ok_inc)

    def test_r6_03_p1_3_legacy_sunday_duty_loads_for_history_while_active_clinic_rejected(self):
        from dental_scheduler.models import AppState

        raw = create_demo_state().to_dict()
        raw["imported_duty_slots"] = {
            "2027-01-03_PM_duty": {
                "id": "2027-01-03_PM_duty",
                "date": "2027-01-03",
                "period": "PM",
                "role_type": "duty",
                "start_time": "14:00",
                "end_time": "17:00",
                "assistants": ["Mia"],
            }
        }
        raw["role_locks"] = {"2027-01-03_PM_duty": ["Mia"]}
        loaded = AppState.from_dict(raw)
        self.assertIn("2027-01-03_PM_duty", loaded.imported_duty_slots)
        self.assertEqual(loaded.role_locks["2027-01-03_PM_duty"], ["Mia"])

    def test_r6_04_p1_4_later_month_finalization_keeps_earlier_finalized_month_fresh_in_history(self):
        import copy
        from dental_scheduler.history import load_year_history
        from dental_scheduler.models import AppState, check_result_freshness, compute_external_fingerprint, save_state, state_path_for_month

        with tempfile.TemporaryDirectory() as tmpdir:
            sdir = Path(tmpdir)
            # Finalize Jan 2027 formally
            st_jan = _prepare_formal_ready_month(create_demo_state())
            res_jan = solve_schedule(st_jan, time_limit_sec=12.0, solve_mode="formal")
            self.assertTrue(res_jan.formal_passed, res_jan.formal_status_message)
            st_jan.last_result = res_jan.to_dict()
            st_jan.finalized = True
            save_state(st_jan, state_path_for_month(sdir, 2027, 1))

            # Build Feb 2027 sharing Cycle 2 (2027-01-31..2027-02-06) with a finalized deficit (deep-copied so st_jan stays untouched)
            st_feb = _prepare_formal_ready_month(
                AppState(
                    year=2027,
                    month=2,
                    is_demo_data=False,
                    pending_dates=[],
                    doctor_rules=copy.deepcopy(st_jan.doctor_rules),
                    assistants=copy.deepcopy(st_jan.assistants),
                    finalized=True,
                )
            )
            st_feb.last_result = {
                "has_incumbent": True,
                "formal_passed": True,
                "target_week_keys": ["2027-01-31", "2027-02-07", "2027-02-14", "2027-02-21", "2027-02-28"],
                "weekly_quota_rows": [
                    {
                        "assistant_name": "Aria",
                        "week_key": "2027-02-07",
                        "cycle_index": 2,
                        "data_complete": True,
                        "required_clinics": 12,
                        "actual_clinics": 11,
                        "delta": -1,
                        "proviso_11_applied": True,
                    }
                ],
                "input_fingerprint": "",
                "external_fingerprint": "",
            }
            save_state(st_feb, state_path_for_month(sdir, 2027, 2))

            # Checking Jan with adjacent Feb MUST remain fresh and appear in official annual totals!
            self.assertEqual(compute_external_fingerprint(st_jan, [st_feb]), res_jan.external_fingerprint)
            self.assertEqual(check_result_freshness(st_jan, st_jan.last_result, [st_feb])[0], "fresh")
            month_summaries, annual_summaries = load_year_history(sdir, 2027)
            jan_rows = [m for m in month_summaries if m.month == 1]
            self.assertEqual(len(jan_rows), 1)
            self.assertTrue(jan_rows[0].finalized)
            self.assertEqual(jan_rows[0].freshness, "fresh")
            self.assertTrue(jan_rows[0].counted_in_annual_stats)
            aria_ann = [a for a in annual_summaries if a.name == "Aria"][0]
            self.assertGreater(aria_ann.total_clinics, 0)

    def test_r6_05_p2_1_selected_week_external_fingerprint_and_p2_2_per_cycle_dedup(self):
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DOCTOR_PALETTE,
            DoctorRule,
            check_result_freshness,
            compute_external_fingerprint,
            set_assistant_scheduled_off,
            set_week_locked,
        )
        from dental_scheduler.solver import compute_deduplicated_annual_leave_days

        # P2-1: Feb selected-week solve (['2027-02-07']) tracks finalized Jan's '2027-01-31' cycle-2 deficit
        rules = {
            c: DoctorRule(code=c, name=c, color=DOCTOR_PALETTE[c]["solid"], min_staff=1, desired_staff=3, min_independent=1)
            for c in ("K", "I", "C")
        }
        names = ["Aria", "Mia", "Emily", "Zoey"]
        st_feb = _prepare_formal_ready_month(
            AppState(
                year=2027,
                month=2,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules=rules,
                assistants={nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"]) for nm in names},
            )
        )
        jan_a = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants={nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"]) for nm in names},
            finalized=True,
        )
        jan_a.last_result = {
            "weekly_quota_rows": [
                {"assistant_name": "Aria", "week_key": "2027-01-31", "cycle_index": 2, "data_complete": True, "required_clinics": 12, "actual_clinics": 11, "delta": -1}
            ]
        }
        jan_b = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules=rules,
            assistants={nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"]) for nm in names},
            finalized=True,
        )
        jan_b.last_result = {
            "weekly_quota_rows": [
                {"assistant_name": "Mia", "week_key": "2027-01-31", "cycle_index": 2, "data_complete": True, "required_clinics": 12, "actual_clinics": 11, "delta": -1}
            ]
        }
        res_feb = solve_schedule(st_feb, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-02-07"], adjacent_states=[jan_a])
        self.assertTrue(res_feb.formal_passed, res_feb.formal_status_message)
        st_feb.last_result = res_feb.to_dict()
        self.assertNotEqual(
            compute_external_fingerprint(st_feb, [jan_a], target_week_keys=["2027-02-07"]),
            compute_external_fingerprint(st_feb, [jan_b], target_week_keys=["2027-02-07"]),
        )
        self.assertEqual(check_result_freshness(st_feb, st_feb.last_result, [jan_b])[0], "stale")

        # P2-2: Per-cycle deduplication sums unrelated cycles cleanly (4 in cycle 1 + 2 in cycle 2 -> 6)
        alerts_2cyc = [
            {"alert_kind": "overflow", "week_key": "2027-01-03", "cycle_index": 1, "suggested_annual_leave_days": 4},
            {"alert_kind": "cycle_shortfall", "week_key": "cycle_2", "cycle_index": 2, "suggested_annual_leave_days": 2},
        ]
        self.assertEqual(compute_deduplicated_annual_leave_days(alerts_2cyc), 6)

    def test_r6_06_p2_3_trailing_sunday_closed_precedence_and_p2_4_tk_and_qt_import_clean(self):
        import inspect
        import tkinter as tk
        from dental_scheduler.models import AppState, ClinicSession, add_clinic_session, date_data_status, default_target_week_keys
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.ui.settings_tab import SettingsTab
        from dental_scheduler.ui.theme import FONTS, apply_theme

        # P2-3: Trailing Sunday 2027-01-31 stays sunday_closed even if in pending_dates or with cancelled Sunday clinic
        st = create_demo_state()
        st.pending_dates.append("2027-01-31")
        st.clinics.append(
            ClinicSession(
                id="2027-01-31_AM_K",
                date="2027-01-31",
                period="AM",
                doctor_code="K",
                start_time="09:00",
                end_time="12:00",
                cancelled=True,
            )
        )
        self.assertEqual(date_data_status(st, "2027-01-31"), "sunday_closed")
        self.assertNotIn("2027-01-31", default_target_week_keys(st))

        # P2-4a: Qt MainWindow cross-month import dialog copy contains zero retired 值日 text
        src_import = inspect.getsource(MainWindow.import_adjacent_month)
        self.assertNotIn("值日", src_import)

        # P2-4b: Legacy Tk SettingsTab exposes zero retired duty/counter widgets
        root = tk.Tk()
        tab = None
        try:
            root.withdraw()
            apply_theme(root)
            tab = SettingsTab(root, lambda: st, lambda _b=False: None)
            self.assertEqual(tab._role_widgets, {})
            tab.destroy()
        finally:
            try:
                root.update()
                root.destroy()
            except Exception:
                pass
            FONTS.clear()
            tk._default_root = None
            tab = None
            root = None
            import gc
            gc.collect()
            gc.collect()

    def test_r6_07_default_proviso_false_strict_2clinic_annual_leave_and_daily_surplus_alerts(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            ANNUAL_LEAVE_CLINIC_CREDIT,
            default_counting_rules,
            set_assistant_scheduled_off,
            set_week_locked,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import compute_deduplicated_annual_leave_days, format_deduplicated_overflow_notice

        self.assertEqual(ANNUAL_LEAVE_CLINIC_CREDIT, 2)
        self.assertTrue(default_counting_rules()["allow_surplus_11_proviso"])

        # Strict 2-clinic unit: 4 assistants require 48 clinics total.
        # 18 clinics × base desired=2 (36): adding +11 desired slots -> 47 desired (+1 overflow -> 0 alerts!)
        # adding +9 -> 45 desired (+3 overflow -> 1 day = 2 clinics!); adding +8 -> 44 desired (+4 overflow -> 2 days = 4 clinics!)
        wds = week_workdates_mon_sat("2027-01-03")
        names4 = ["Aria", "Mia", "Emily", "Zoey"]

        def _solve_weekly_excess(extra_slots_for_3: int):
            st_x = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], names4, clinics_per_day=3, desired_staff=2)
            for idx_n, nm_n in enumerate(names4):
                set_assistant_scheduled_off(st_x.assistants[nm_n], wds[idx_n % len(wds)], True)
            for idx_c, cl in enumerate(st_x.clinics):
                if idx_c < extra_slots_for_3:
                    cl.desired_staff = 3
            set_week_locked(st_x, "2027-01-03", True)
            return solve_schedule(st_x, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])

        res_plus1 = _solve_weekly_excess(11)  # 48 req vs 47 desired -> +1 excess (<2)
        self.assertTrue(res_plus1.formal_passed, res_plus1.formal_status_message)
        self.assertEqual([a for a in res_plus1.weekly_overflow_alerts if a.get("alert_kind") == "overflow"], [])

        res_plus3 = _solve_weekly_excess(9)  # 48 req vs 45 desired -> +3 excess -> 1d (2 clinics)
        ov3 = [a for a in res_plus3.weekly_overflow_alerts if a.get("alert_kind") == "overflow"]
        self.assertEqual(len(ov3), 1)
        self.assertEqual(ov3[0]["suggested_annual_leave_days"], 1)
        self.assertEqual(ov3[0]["credit_clinics"], 2)

        res_plus4 = _solve_weekly_excess(8)  # 48 req vs 44 desired -> +4 excess -> 2d (4 clinics)
        ov4 = [a for a in res_plus4.weekly_overflow_alerts if a.get("alert_kind") == "overflow"]
        self.assertEqual(len(ov4), 1)
        self.assertEqual(ov4[0]["suggested_annual_leave_days"], 2)
        self.assertEqual(ov4[0]["credit_clinics"], 4)

        # Every assistant needs Wednesday's AM+PM pair to reach 12.
        # Those clinics have four desired slots combined and require six assignments.
        st_daily = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily"], clinics_per_day=3, desired_staff=2
        )
        st_daily.get_clinic("2027-01-09_AM_C").cancelled = True
        set_assistant_scheduled_off(st_daily.assistants["Aria"], "2027-01-04", True)
        set_assistant_scheduled_off(st_daily.assistants["Mia"], "2027-01-05", True)
        set_assistant_scheduled_off(st_daily.assistants["Emily"], "2027-01-07", True)
        st_daily.get_clinic("2027-01-06_EVE_C").cancelled = True
        set_week_locked(st_daily, "2027-01-03", True)
        res_daily = solve_schedule(st_daily, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_daily.formal_passed, res_daily.formal_status_message)
        daily_alerts = [a for a in res_daily.weekly_overflow_alerts if a.get("alert_kind") == "daily_surplus"]
        self.assertTrue(len(daily_alerts) >= 1, res_daily.weekly_overflow_alerts)
        wed_alert = [a for a in daily_alerts if a.get("date") == "2027-01-06"]
        self.assertEqual(len(wed_alert), 1, daily_alerts)
        self.assertEqual(wed_alert[0]["suggested_annual_leave_days"], 1)
        self.assertEqual(wed_alert[0]["credit_clinics"], 2)

        # Dedup across weekly overflow + daily_surplus in same week (no double counting) + UI display verification
        mix_alerts = [
            {
                "alert_kind": "overflow",
                "week_key": "2027-01-03",
                "week_label": "1/3~1/9",
                "cycle_index": 1,
                "suggested_annual_leave_days": 2,
                "credit_clinics": 4,
                "summary": "週人力過剩",
            },
            {
                "alert_kind": "daily_surplus",
                "date": "2027-01-06",
                "date_label": "1/6(三)",
                "week_key": "2027-01-03",
                "week_label": "1/3~1/9",
                "cycle_index": 1,
                "day_overflow_slots": 4,
                "suggested_annual_leave_days": 2,
                "credit_clinics": 4,
                "summary": "可排日過剩 1/6(三)：過剩 4 診",
            },
        ]
        self.assertEqual(compute_deduplicated_annual_leave_days(mix_alerts), 2)
        notice = format_deduplicated_overflow_notice(mix_alerts)
        self.assertIn("2 人天", notice)
        self.assertIn("折抵 4 診", notice)
        self.assertIn("1/6(三)", notice)

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                res_daily.weekly_overflow_alerts = mix_alerts
                res_daily.overflow_notice = notice
                win.result = res_daily
                win.schedule_tab.result = res_daily
                win.schedule_tab.refresh()
                self.assertIn("1/6(三)", win.schedule_tab.overflow_alert_lbl.text())
                self.assertIn("每 1 天", win.schedule_tab.overflow_alert_lbl.text())
            finally:
                win.close()

    def test_r6_08_paired_mon_fri_full_days_parity_33222_preference(self):
        from collections import Counter
        import datetime as dt
        from dental_scheduler.models import set_assistant_scheduled_off, set_week_locked, week_workdates_mon_sat

        # 1) Synthetic 5-day 12-clinic week with sufficient desired_staff=3 (51 >= 48 desired slots so overflow doesn't push off Sat):
        #    Stage 2 full_over2 strictly prefers 3+3+2+2+2 (2 paired Mon-Fri full days) over 3+3+3+3 (4 full days)!
        st = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily", "Zoey"], clinics_per_day=3, desired_staff=3
        )
        # Remove Sat PM so Sat has 2 clinics <= 2, making all full 3-clinic days strictly Mon-Fri.
        # Give Sat desired_staff=4 (2 clinics * 4 = 8 slots -> 2 slots for each of the 4 assistants) so 3+3+2+2+2 is desired-clean!
        st.clinics = [c for c in st.clinics if not (c.date == "2027-01-09" and c.period == "PM")]
        for c in st.clinics:
            if c.date == "2027-01-09":
                c.desired_staff = 4
        wds = week_workdates_mon_sat("2027-01-03")
        for idx, nm in enumerate(["Aria", "Mia", "Emily", "Zoey"]):
            set_assistant_scheduled_off(st.assistants[nm], wds[idx % 4], True)
        set_week_locked(st, "2027-01-03", True)

        res = solve_schedule(st, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res.formal_passed, res.formal_status_message)
        for nm in ["Aria", "Mia", "Emily", "Zoey"]:
            day_counts = Counter(s["date"] for s in res.assistant_stats[nm].shifts if s.get("task_type", "clinic") == "clinic")
            self.assertEqual(sum(day_counts.values()), 12)
            full_days = [d for d, cnt in day_counts.items() if cnt == 3]
            self.assertEqual(len(full_days) % 2, 0, f"{nm} had odd 3-clinic days: {dict(day_counts)}")
            self.assertEqual(len(full_days), 2, f"Expected paired 3+3+2+2+2 (2 full days) for {nm}, got {dict(day_counts)}")
            for fd in full_days:
                self.assertLess(dt.date.fromisoformat(fd).weekday(), 5, f"Full 3-clinic day on Sat: {fd}")

        # 2) Real full-month Jan 2027 formal solve: zero odd 3-clinic weeks and zero Saturday 3-clinic full days!
        st_real = _prepare_formal_ready_month(create_demo_state())
        res_real = solve_schedule(st_real, time_limit_sec=12.0, solve_mode="formal")
        self.assertTrue(res_real.formal_passed, res_real.formal_status_message)
        combined_r = st_real.counting_rules.get("handoff_1630_count_mode", "combined") == "combined"
        for a_real in st_real.active_assistants():
            if a_real.is_trainee:
                continue
            by_wk: dict[str, dict[str, list[dict]]] = {}
            for s in res_real.assistant_stats[a_real.name].shifts:
                if s.get("task_type", "clinic") != "clinic":
                    continue
                d_str = s["date"]
                from dental_scheduler.models import week_key_for_date
                by_wk.setdefault(week_key_for_date(d_str), {}).setdefault(d_str, []).append(s)
            for wk_r, d_map in by_wk.items():
                eff_ctr = {d: _eff_day_clinic_count(shs, combined_r) for d, shs in d_map.items()}
                fulls_r = [d for d, cnt in eff_ctr.items() if cnt == 3]
                self.assertEqual(len(fulls_r) % 2, 0, f"{a_real.name} week {wk_r} odd 3-clinic days: {eff_ctr}")
                for fd in fulls_r:
                    self.assertLess(dt.date.fromisoformat(fd).weekday(), 5)

    def test_r6_09_mandatory_five_working_days_and_ruby_lily_10_clinic_default(self):
        from collections import Counter
        from dental_scheduler.models import (
            DOCTOR_PALETTE,
            DoctorRule,
            add_clinic_session,
            default_counting_rules,
            set_assistant_scheduled_off,
            set_week_locked,
            week_key_for_date,
            week_workdates_mon_sat,
        )
        from dental_scheduler.solver import validate_locks

        # 1) Default assistants: Ruby & Lily target 10, other 8 regular assistants target 12
        st_def = create_demo_state()
        self.assertEqual(st_def.assistants["Ruby"].weekly_target_clinics, 10)
        self.assertEqual(st_def.assistants["Lily"].weekly_target_clinics, 10)
        for nm, a in st_def.assistants.items():
            if a.active and not a.is_trainee and nm not in ("Ruby", "Lily"):
                self.assertEqual(a.weekly_target_clinics, 12)

        # 2) Full-month Jan 2027 formal solve:
        #    Every regular assistant works <= 5 Mon-Sat days/week (at least 1 off day),
        #    0 single-clinic days, 0 AM+EVE splits, 0 Sat full days, Ruby/Lily get 10/week (2+2+2+2+2),
        #    and Cycle 1 targets 40 for Ruby/Lily vs 48 for 12-clinic teammates!
        st_jan = _prepare_formal_ready_month(create_demo_state())
        res_jan = solve_schedule(st_jan, time_limit_sec=12.0, solve_mode="formal")
        self.assertTrue(res_jan.formal_passed, res_jan.formal_status_message)
        combined_j = st_jan.counting_rules.get("handoff_1630_count_mode", "combined") == "combined"
        for a in st_jan.active_assistants():
            if a.is_trainee:
                continue
            wk_day_shifts: dict[str, dict[str, list[dict]]] = {}
            wk_day_periods: dict[str, dict[str, set[str]]] = {}
            for s in res_jan.assistant_stats[a.name].shifts:
                if s.get("task_type", "clinic") != "clinic":
                    continue
                d_s = s["date"]
                wk = week_key_for_date(d_s)
                wk_day_shifts.setdefault(wk, {}).setdefault(d_s, []).append(s)
                wk_day_periods.setdefault(wk, {}).setdefault(d_s, set()).add(s["period"])
            for wk, dmap in wk_day_shifts.items():
                self.assertLessEqual(len(dmap), 5, f"{a.name} worked {len(dmap)} days in {wk}")
                for d_s, shs in dmap.items():
                    cnt = _eff_day_clinic_count(shs, combined_j)
                    self.assertGreaterEqual(cnt, 2, f"{a.name} had 1-clinic day on {d_s}: {wk_day_periods[wk][d_s]}")
                    pers = wk_day_periods[wk][d_s]
                    self.assertFalse("AM" in pers and "EVE" in pers and "PM" not in pers, f"{a.name} had AM+EVE split on {d_s}")
                    if a.name in ("Ruby", "Lily"):
                        self.assertLessEqual(cnt, 2, f"{a.name} worked {cnt} clinics on {d_s}")
        cyc1_by_name = {r["assistant_name"]: r for r in res_jan.cycle_summary_rows if r.get("cycle_index") == 1}
        # Note: 2027-01-01 (元旦) is a national holiday in Cycle 1 (-2 clinics), so Ruby/Lily = 38 and Aria = 46!
        self.assertEqual(cyc1_by_name["Ruby"]["required_clinics"], 38)
        self.assertEqual(cyc1_by_name["Lily"]["required_clinics"], 38)
        self.assertEqual(cyc1_by_name["Aria"]["required_clinics"], 46)

        # 2b) Ruby/Lily with can_evening=False solve cleanly with 2+2+2+2+2 (AM+PM only, 0 EVE, 0 full days)
        st_rl = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], ["Ruby", "Lily"], clinics_per_day=3, desired_staff=2)
        for nm_rl in ("Ruby", "Lily"):
            st_rl.assistants[nm_rl].can_evening = False
            st_rl.assistants[nm_rl].weekly_target_clinics = 10
            set_assistant_scheduled_off(st_rl.assistants[nm_rl], "2027-01-04", True)
        set_week_locked(st_rl, "2027-01-03", True)
        res_rl = solve_schedule(st_rl, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_rl.formal_passed, res_rl.formal_status_message)
        for nm_rl in ("Ruby", "Lily"):
            self.assertEqual(res_rl.assistant_stats[nm_rl].evening_count, 0)
            dc_rl = Counter(s["date"] for s in res_rl.assistant_stats[nm_rl].shifts if s.get("task_type", "clinic") == "clinic")
            self.assertEqual(sorted(dc_rl.values()), [2, 2, 2, 2, 2])

        # 3) Locking clinics on all 6 Mon-Sat days in a week emits clean LockConflict ("每週須保留至少 1 天排休")
        st_lock = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], ["Aria"], clinics_per_day=2, desired_staff=1)
        for d_s in week_workdates_mon_sat("2027-01-03"):
            cl_am = [c for c in st_lock.clinics if c.date == d_s and c.period == "AM"][0]
            cl_am.locked_assistants = ["Aria"]
        cfs = validate_locks(st_lock)
        self.assertTrue(any("每週須保留至少 1 天排休" in c.reason for c in cfs), cfs)

        # 4) Setting Ruby (can_evening=False) to weekly_target_clinics=12 (Sat 2 periods) detects max_open_eligible=10 & unfillable=2 -> recommends 1d 特休 (2 診)
        st_r12 = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(["2027-01-03"], ["Ruby"], clinics_per_day=3, desired_staff=1)
        st_r12.clinics = [c for c in st_r12.clinics if not (c.date == "2027-01-09" and c.period == "PM")]
        st_r12.assistants["Ruby"].can_evening = False
        st_r12.assistants["Ruby"].weekly_target_clinics = 12
        set_assistant_scheduled_off(st_r12.assistants["Ruby"], "2027-01-04", True)
        set_week_locked(st_r12, "2027-01-03", True)
        res_r12 = solve_schedule(st_r12, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertFalse(res_r12.formal_passed)
        self.assertTrue(
            any(a.get("unfillable_clinics", 0) == 2 and a.get("suggested_annual_leave_days") == 1 for a in res_r12.weekly_overflow_alerts),
            res_r12.weekly_overflow_alerts,
        )

    def test_r6_10_shift_structure_adjacent_2clinic_and_min_full_days(self):
        from collections import Counter
        import datetime as dt
        from dental_scheduler.models import (
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            set_national_holiday,
            set_week_locked,
            week_workdates_mon_sat,
        )

        # Mixed team in 1 week (Sat has 2 periods, desired_staff=4 across clinics):
        # 1) Trial solve where Mia has 1 特休 & 0 explicit 排休 clicked -> hard <= 4 working days (1 特休 + 1 mandatory 排休) -> 3+3+2+2, 0 AM+EVE splits!
        #    Aria (0 特休, 1 排休) -> 5 working days -> 3+3+2+2+2 (2 Mon-Fri full days, 3 adjacent 2-clinic days), 0 splits!
        wds = week_workdates_mon_sat("2027-01-03")
        st_mix = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily", "Zoey"], clinics_per_day=3, desired_staff=4
        )
        st_mix.clinics = [c for c in st_mix.clinics if not (c.date == "2027-01-09" and c.period == "PM")]
        set_assistant_scheduled_off(st_mix.assistants["Aria"], wds[0], True)
        set_assistant_annual_leave(st_mix.assistants["Mia"], wds[1], True)  # 0 explicit 排休 clicked!
        set_assistant_scheduled_off(st_mix.assistants["Emily"], wds[2], True)
        set_assistant_scheduled_off(st_mix.assistants["Zoey"], wds[3], True)
        set_week_locked(st_mix, "2027-01-03", True)

        def _analyze(res_obj, name: str) -> tuple[list[int], int]:
            cnt_d: dict[str, int] = {}
            per_d: dict[str, set[str]] = {}
            for s in res_obj.assistant_stats[name].shifts:
                if s.get("task_type", "clinic") == "clinic":
                    cnt_d[s["date"]] = cnt_d.get(s["date"], 0) + 1
                    per_d.setdefault(s["date"], set()).add(s["period"])
            splits = sum(1 for pers in per_d.values() if "AM" in pers and "EVE" in pers and "PM" not in pers)
            return sorted(cnt_d.values()), splits

        res_diag = solve_schedule(st_mix, time_limit_sec=10.0, solve_mode="diagnostic", target_week_keys=["2027-01-03"])
        self.assertTrue(res_diag.has_incumbent)
        mia_counts, mia_splits = _analyze(res_diag, "Mia")
        self.assertEqual(mia_counts, [2, 2, 3, 3])  # 1 特休 + mandatory 排休 -> hard <= 4 working days!
        self.assertEqual(mia_splits, 0)

        # 2) Formal solve with Mia also selecting her mandatory 排休 -> Aria gets [2,2,2,3,3], Mia gets [2,2,3,3], 0 splits!
        set_assistant_scheduled_off(st_mix.assistants["Mia"], wds[0], True)
        res_mix = solve_schedule(st_mix, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_mix.formal_passed, res_mix.formal_status_message)

        aria_counts, aria_splits = _analyze(res_mix, "Aria")
        self.assertEqual(aria_counts, [2, 2, 2, 3, 3])
        self.assertEqual(aria_splits, 0)

        mia_f_counts, mia_f_splits = _analyze(res_mix, "Mia")
        self.assertEqual(mia_f_counts, [2, 2, 3, 3])
        self.assertEqual(mia_f_splits, 0)

        # 5-working-day 10-clinic week (1 國假 + 1 排休, R=10) -> ZERO full days (2+2+2+2+2, 0 AM+EVE splits)!
        st_hol10 = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily"], clinics_per_day=3, desired_staff=3
        )
        st_hol10.clinics = [c for c in st_hol10.clinics if not (c.date == "2027-01-09" and c.period == "PM")]
        set_national_holiday(st_hol10, wds[5], True, "補假")
        for idx_a, nm_a in enumerate(["Aria", "Mia", "Emily"]):
            set_assistant_scheduled_off(st_hol10.assistants[nm_a], wds[idx_a], True)
        set_week_locked(st_hol10, "2027-01-03", True)

        res_hol10 = solve_schedule(st_hol10, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_hol10.formal_passed, res_hol10.formal_status_message)
        for nm_a in ("Aria", "Mia", "Emily"):
            cnt_h, splits_h = _analyze(res_hol10, nm_a)
            self.assertEqual(cnt_h, [2, 2, 2, 2, 2], f"{nm_a} took unnecessary full day: {cnt_h}")
            self.assertEqual(splits_h, 0)

    def test_r6_11_post_full_day_recovery_and_no_consecutive_full_days(self):
        import datetime as dt
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DOCTOR_PALETTE,
            DoctorRule,
            add_clinic_session,
            compute_assistant_week_quota,
            is_assistant_off_on_date,
            normalize_doctor_code,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            set_week_locked,
            week_key_for_date,
            week_workdates_mon_sat,
        )

        def _eff_day_clinic_count(day_shifts, combined_1630=True):
            cnt = len(day_shifts)
            if not combined_1630:
                return cnt
            i_pm = sum(
                1
                for s in day_shifts
                if s.get("period") == "PM"
                and s.get("end_time") == "16:30"
                and normalize_doctor_code(s.get("task_id", "").rsplit("_", 1)[-1]) == "I"
            )
            k_pm = sum(
                1
                for s in day_shifts
                if s.get("period") == "PM"
                and s.get("start_time") == "16:30"
                and normalize_doctor_code(s.get("task_id", "").rsplit("_", 1)[-1]) == "K"
            )
            return max(0, cnt - min(i_pm, k_pm))

        def _recovery_stats(res_obj, names_list, combined_1630=True):
            consec_full = 0
            f2am = 0
            f2pmeve = 0
            f2off = 0
            for nm in names_list:
                by_d: dict[str, list[dict]] = {}
                for s in res_obj.assistant_stats[nm].shifts:
                    if s.get("task_type", "clinic") == "clinic":
                        by_d.setdefault(s["date"], []).append(s)
                for d_s, day_sh in by_d.items():
                    if _eff_day_clinic_count(day_sh, combined_1630) >= 3:
                        d_next = (dt.date.fromisoformat(d_s) + dt.timedelta(days=1)).isoformat()
                        if dt.date.fromisoformat(d_s).weekday() < 5:
                            n_sh = by_d.get(d_next, [])
                            np = [s["period"] for s in n_sh]
                            if _eff_day_clinic_count(n_sh, combined_1630) >= 3:
                                consec_full += 1
                            if not np:
                                f2off += 1
                            elif "AM" in np:
                                f2am += 1
                            else:
                                f2pmeve += 1
            return consec_full, f2am, f2pmeve, f2off

        # 1) Controlled week: OFF > PM+EVE > AM+PM, consec_full==0, f2am==0
        wds = week_workdates_mon_sat("2027-01-03")
        st_ctrl = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria", "Mia", "Emily"], clinics_per_day=3, desired_staff=3
        )
        st_ctrl.clinics = [c for c in st_ctrl.clinics if not (c.date == "2027-01-09" and c.period == "PM")]
        set_assistant_scheduled_off(st_ctrl.assistants["Aria"], wds[2], True)   # Wed off -> Tue full -> Wed OFF!
        set_assistant_scheduled_off(st_ctrl.assistants["Mia"], wds[3], True)    # Thu off -> Wed full -> Thu OFF!
        set_assistant_scheduled_off(st_ctrl.assistants["Emily"], wds[5], True)  # Sat off -> Fri full -> Sat OFF!
        set_week_locked(st_ctrl, "2027-01-03", True)
        res_ctrl = solve_schedule(st_ctrl, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_ctrl.formal_passed, res_ctrl.formal_status_message)
        cf_c, f2am_c, f2pe_c, f2off_c = _recovery_stats(res_ctrl, ["Aria", "Mia", "Emily"])
        self.assertEqual(cf_c, 0)
        self.assertEqual(f2am_c, 0)
        self.assertGreaterEqual(f2off_c, 3)
        self.assertGreaterEqual(f2pe_c, 1)

        # 1b) Cross-month external full day (2026-12-31 Thu = 3 clinics) -> Jan 2027-01-01 Fri gets OFF!
        rules_cm = {
            c: DoctorRule(code=c, name=c, color=DOCTOR_PALETTE[c]["solid"], min_staff=1, desired_staff=3, min_independent=1)
            for c in ("K", "I", "C")
        }
        assts_cm = {
            nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"])
            for nm in ("Aria", "Mia", "Emily")
        }
        st_dec = AppState(year=2026, month=12, is_demo_data=False, pending_dates=[], doctor_rules=rules_cm, assistants=assts_cm, finalized=True)
        for d_dec in ("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"):
            add_clinic_session(st_dec, d_dec, "AM", "K", "09:00", "12:00")
            add_clinic_session(st_dec, d_dec, "PM", "I", "14:00", "16:30")
            add_clinic_session(st_dec, d_dec, "EVE", "C", "18:00", "21:00")
        st_dec.last_result = {
            "has_incumbent": True,
            "clinic_assignments": {
                "2026-12-28_AM_K": ["Aria", "Mia", "Emily"], "2026-12-28_PM_I": ["Aria", "Mia", "Emily"],
                "2026-12-29_AM_K": ["Aria", "Mia", "Emily"], "2026-12-29_PM_I": ["Aria", "Mia", "Emily"], "2026-12-29_EVE_C": ["Aria", "Mia"],
                "2026-12-30_AM_K": ["Aria", "Mia", "Emily"], "2026-12-30_PM_I": ["Aria", "Mia", "Emily"], "2026-12-30_EVE_C": ["Mia", "Emily"],
                "2026-12-31_AM_K": ["Aria", "Emily"], "2026-12-31_PM_I": ["Aria", "Emily"], "2026-12-31_EVE_C": ["Aria"],
            },
        }
        st_jan_cm = AppState(
            year=2027, month=1, is_demo_data=False, pending_dates=[], doctor_rules=rules_cm,
            assistants={
                nm: Assistant(name=nm, active=True, is_independent=True, qualified_doctors=["K", "I", "C"])
                for nm in ("Aria", "Mia", "Emily")
            },
        )
        for ck in list(st_jan_cm.counting_rules.keys()):
            if ck.endswith("_confirmed"):
                st_jan_cm.counting_rules[ck] = True
        for d_j in ("2027-01-01", "2027-01-02"):
            add_clinic_session(st_jan_cm, d_j, "AM", "K", "09:00", "12:00")
            add_clinic_session(st_jan_cm, d_j, "PM", "I", "14:00", "17:00")
            if dt.date.fromisoformat(d_j).weekday() != 5:
                add_clinic_session(st_jan_cm, d_j, "EVE", "C", "18:00", "21:00")
        set_week_locked(st_jan_cm, "2026-12-27", True)
        res_cm = solve_schedule(st_jan_cm, time_limit_sec=10.0, solve_mode="diagnostic", target_week_keys=["2026-12-27"], adjacent_states=[st_dec])
        self.assertTrue(res_cm.has_incumbent)
        aria_fri = [s for s in res_cm.assistant_stats["Aria"].shifts if s["date"] == "2027-01-01"]
        self.assertEqual(aria_fri, [], f"Expected Aria OFF on 2027-01-01 after 12/31 3-clinic day, got {aria_fri}")

        # 2) Mon 排休 + Tue/Wed 特休 and Sat AM only cannot reach 8 without violating a hard rule.
        st_ext = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
            ["2027-01-03"], ["Aria"], clinics_per_day=3, desired_staff=1
        )
        st_ext.clinics = [c for c in st_ext.clinics if not (c.date == "2027-01-09" and c.period == "PM")]
        set_assistant_scheduled_off(st_ext.assistants["Aria"], wds[0], True)
        set_assistant_annual_leave(st_ext.assistants["Aria"], wds[1], True)
        set_assistant_annual_leave(st_ext.assistants["Aria"], wds[2], True)
        set_week_locked(st_ext, "2027-01-03", True)
        res_ext = solve_schedule(st_ext, time_limit_sec=10.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertFalse(res_ext.formal_passed)
        self.assertFalse(res_ext.has_incumbent)

        # 3) Real full-month Jan 2027 formal solve: zero consec_full, singles, splits, over5, sat_full, bad_parity!
        st_real = _prepare_formal_ready_month(create_demo_state())
        res_real = solve_schedule(st_real, time_limit_sec=12.0, solve_mode="formal")
        self.assertTrue(res_real.formal_passed, res_real.formal_status_message)
        reg_names = [a.name for a in st_real.active_assistants() if not a.is_trainee]
        cf_r, f2am_r, f2pe_r, f2off_r = _recovery_stats(res_real, reg_names)
        self.assertEqual(cf_r, 0, f"Unexpected consecutive 3-clinic days in Jan 2027 formal: {cf_r}")
        open_dates_r = {c.date for c in st_real.active_clinics()}
        combined_r = st_real.counting_rules.get("handoff_1630_count_mode", "combined") == "combined"
        for nm_r in reg_names:
            wk_shifts: dict[str, dict[str, list[dict]]] = {}
            wk_pers: dict[str, dict[str, set[str]]] = {}
            for s in res_real.assistant_stats[nm_r].shifts:
                if s.get("task_type", "clinic") != "clinic":
                    continue
                d_s = s["date"]
                wk = week_key_for_date(d_s)
                wk_shifts.setdefault(wk, {}).setdefault(d_s, []).append(s)
                wk_pers.setdefault(wk, {}).setdefault(d_s, set()).add(s["period"])
            for wk, dmap in wk_shifts.items():
                self.assertLessEqual(len(dmap), 5)
                open_avail_cnt = sum(
                    1
                    for d_s in week_workdates_mon_sat(wk)
                    if d_s in open_dates_r and not is_assistant_off_on_date(st_real, nm_r, d_s)
                )
                req_r = compute_assistant_week_quota(st_real, st_real.assistants[nm_r], wk).required_clinics
                single_cnt = 0
                full_cnt = 0
                for d_s, d_sh in dmap.items():
                    eff_cnt = _eff_day_clinic_count(d_sh, combined_r)
                    if eff_cnt == 1:
                        single_cnt += 1
                    pers = wk_pers[wk][d_s]
                    self.assertFalse("AM" in pers and "EVE" in pers and "PM" not in pers)
                    if eff_cnt >= 3:
                        full_cnt += 1
                        self.assertLess(dt.date.fromisoformat(d_s).weekday(), 5)
                self.assertEqual(single_cnt, 0)
                self.assertEqual((single_cnt + full_cnt) % 2, 0)

    def test_r6_12_four_week_24_workday_cycle_calendar_lock_gray_names_and_print(self):
        import sys
        from PySide6 import QtCore, QtPdf, QtWidgets
        from openpyxl import load_workbook
        from dental_scheduler.exporter import export_schedule_to_excel
        from dental_scheduler.models import (
            default_cycle_index_for_state,
            default_target_week_keys,
            is_assistant_cycle_locked,
            load_demo_leave_data,
        )
        from dental_scheduler.print_sheet import default_week_keys_for_state, generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog, export_weeks_pdf

        # 1) Model + print_sheet: strictly 4 weeks (12/27..1/23), 24 workdays (12/28..1/23), 135 clinics, 0 pending_dates
        st = create_demo_state()
        self.assertEqual(default_cycle_index_for_state(st), 1)
        expected_wks = ["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"]
        self.assertEqual(default_target_week_keys(st), expected_wks)
        self.assertEqual(default_week_keys_for_state(st), expected_wks)
        self.assertEqual(len(st.clinics), 135)
        self.assertEqual(st.pending_dates, [])
        self.assertTrue(all("2026-12-28" <= c.date <= "2027-01-23" for c in st.clinics))

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                cal = win.calendar_tab

                # 2) Both Doctor & Leave calendars show ONLY 28 cells (2026-12-27..2027-01-23), zero "跨月" dimming
                self.assertEqual(len(cal._doctor_cells), 28)
                self.assertEqual(len(cal._leave_cells), 28)
                self.assertEqual(min(cal._doctor_cells), "2026-12-27")
                self.assertEqual(max(cal._doctor_cells), "2027-01-23")
                self.assertEqual(min(cal._leave_cells), "2026-12-27")
                self.assertEqual(max(cal._leave_cells), "2027-01-23")
                for d_out in ("2027-01-24", "2027-01-25", "2027-01-30", "2027-01-31"):
                    self.assertNotIn(d_out, cal._doctor_cells)
                    self.assertNotIn(d_out, cal._leave_cells)
                for lbl in cal.findChildren(QtWidgets.QLabel):
                    self.assertNotIn("跨月", lbl.text())

                # 3) 4/4 per-assistant cycle lock: disabled until 4/4, gray locked vs black unlocked chips, leaves NEVER refresh doctor cal
                doc_calls = []
                orig_doc = cal._render_doctor_calendar
                cal._render_doctor_calendar = lambda: (doc_calls.append(1), orig_doc())[1]
                cal.set_calendar_mode("assistant")
                cal.select_assistant("Aria")
                self.assertFalse(cal.btn_lock_week.isEnabled())
                for d_off in ("2026-12-28", "2027-01-05", "2027-01-12", "2027-01-19"):
                    cal._on_leave_cell_clicked(d_off)
                app.processEvents()
                self.assertTrue(cal.btn_lock_week.isEnabled())
                cal.btn_lock_week.click()
                app.processEvents()
                self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", 1))
                self.assertTrue(bool(cal._assistant_status_chips["Aria"].property("cycle_locked")))
                self.assertFalse(bool(cal._assistant_status_chips["Mia"].property("cycle_locked")))
                self.assertIn("color:#94A3B8", cal._assistant_status_chips["Aria"].styleSheet())
                self.assertIn("color:#0F172A", cal._assistant_status_chips["Mia"].styleSheet())
                self.assertEqual(doc_calls, [])
                cal._render_doctor_calendar = orig_doc

                # 4) Load demo leaves, lock Cycle 1 & confirm counting rules -> formal solve -> 4-page Print Preview, 4-page A4 PDF, and 4-week Excel (NO 1/24-1/31)
                from dental_scheduler.models import set_assistant_cycle_locked, set_week_locked
                load_demo_leave_data(win.state)
                for ck in list(win.state.counting_rules):
                    if ck.endswith("_confirmed"):
                        win.state.counting_rules[ck] = True
                for a_act in win.state.active_assistants():
                    if not a_act.is_trainee:
                        set_assistant_cycle_locked(win.state, a_act.name, 1, True)
                for wk_l in expected_wks:
                    set_week_locked(win.state, wk_l, True)
                res_f = win.run_solve(show_popup=False, solve_mode="formal")
                self.assertIsNotNone(res_f)
                self.assertTrue(res_f.formal_passed, res_f.formal_status_message)
                self.assertEqual(res_f.target_week_keys, expected_wks)
                self.assertEqual(res_f.total_clinics, 135)

                dlg = PrintPreviewDialog(win, win.state, res_f, adjacent_states=win._adjacent_month_states())
                self.assertEqual(dlg._week_keys, expected_wks)
                dlg.close()

                html = generate_printable_html(win.state, res_f)
                self.assertIn("2026/12/27", html)
                self.assertIn("2027/01/23", html)
                self.assertIn("四週變形 12/27–1/23", html)
                self.assertNotIn("2027/01/24", html)
                self.assertNotIn("2027/01/31", html)

                # 5) DoctorMaintenanceTab strictly shows 24 Mon-Sat workdays (12/28..1/23), zero 1/25..1/30, batch applies exact 4 weekdays, and syncs active cycle
                dm = win.doctor_maint_tab
                dm.refresh()
                self.assertEqual(len(dm._cells), 24)
                self.assertEqual(min(dm._cells), "2026-12-28")
                self.assertEqual(max(dm._cells), "2027-01-23")
                for d_out in ("2027-01-25", "2027-01-26", "2027-01-30"):
                    self.assertNotIn(d_out, dm._cells)

                dm.set_active_cycle(2, emit_signal=True)
                app.processEvents()
                self.assertEqual(cal.get_active_cycle(), 2)
                self.assertEqual(win.schedule_tab.current_cycle_index(), 2)
                self.assertEqual(len(dm._cells), 24)
                self.assertEqual(min(dm._cells), "2027-01-25")
                self.assertEqual(max(dm._cells), "2027-02-20")
                dm.set_active_cycle(1, emit_signal=True)
                app.processEvents()
                self.assertEqual(cal.get_active_cycle(), 1)
                self.assertEqual(win.schedule_tab.current_cycle_index(), 1)

                # 6) PrintPreviewDialog defaults to all 4 pages of the 4-week rolling cycle
                dlg_all = PrintPreviewDialog(
                    win, win.state, res_f, adjacent_states=win._adjacent_month_states(), week_keys=expected_wks
                )
                self.assertIn("第 1 週期", dlg_all.windowTitle())
                self.assertIn("四週變形", dlg_all.windowTitle())
                self.assertIsNone(dlg_all.selected_week_key)
                self.assertEqual(dlg_all._week_keys, expected_wks)
                dlg_all.close()

                pdf_path = root / "cycle1_4weeks.pdf"
                export_weeks_pdf(win.state, res_f, pdf_path)
                buf = QtCore.QBuffer()
                buf.setData(QtCore.QByteArray(pdf_path.read_bytes()))
                buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
                doc = QtPdf.QPdfDocument()
                try:
                    doc.load(buf)
                    self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                    self.assertEqual(doc.pageCount(), 4)
                finally:
                    doc.close()
                    buf.close()

                xlsx_path = root / "cycle1_4weeks.xlsx"
                win.export_excel(str(xlsx_path))
                wb = load_workbook(xlsx_path)
                ws1 = wb["週班表"]
                sheet_txt = "\n".join(str(c.value) for r in ws1.iter_rows() for c in r if c.value is not None)
                self.assertIn("2026/12/27", sheet_txt)
                self.assertIn("2027/01/23", sheet_txt)
                self.assertNotIn("2027/01/24", sheet_txt)
                self.assertNotIn("2027/01/31", sheet_txt)
                wb.close()
            finally:
                win.close()



class TestFourWeekScopeRegression(unittest.TestCase):
    def test_native_cycle_two_and_three_navigation_edit_solve_and_output(self):
        from unittest.mock import patch

        from openpyxl import load_workbook
        from PySide6 import QtCore, QtPdf, QtWidgets
        from dental_scheduler.models import (
            check_result_freshness,
            is_assistant_cycle_locked,
            state_path_for_month,
            weeks_in_cycle,
            week_workdates_mon_sat,
        )
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog, export_weeks_pdf

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win = MainWindow(state_dir=root, show_error_popup=False)
            try:
                first_weeks = weeks_in_cycle(1)
                first = solve_schedule(win.state, time_limit_sec=3, target_week_keys=first_weeks)
                win.result = first
                win._store_result(win.state, first, None)
                for cycle in (2, 3):
                    weeks = weeks_in_cycle(cycle)
                    dates = [d for wk in weeks for d in week_workdates_mon_sat(wk)]
                    dm = win.doctor_maint_tab
                    dm.set_active_cycle(cycle, emit_signal=True)
                    self.assertEqual(list(dm._cells), dates)
                    self.assertEqual(win.calendar_tab.get_active_cycle(), cycle)
                    self.assertEqual(win.schedule_tab.current_cycle_index(), cycle)
                    self.assertEqual(win._active_cycle_week_keys(), weeks)
                    self.assertIn(f"第 {cycle} 週期", win.windowTitle())
                    self.assertIsNone(win.export_excel(str(root / "wrong_scope.xlsx")))
                    self.assertEqual(
                        check_result_freshness(win.state, first, target_week_keys=weeks)[0],
                        "mismatch",
                    )

                    dm.edit_lock_switch.setChecked(False)
                    dm._selected_doctor = "X"
                    dm.weekday_group.button(0).setChecked(True)
                    with patch.object(dm, "_stamp_periods", return_value={"AM"}):
                        dm._batch_apply_weekdays()
                    self.assertEqual(
                        sorted(c.date for c in win.state.clinics if c.doctor_code == "X"),
                        dates[::6],
                    )
                    self.assertEqual(check_result_freshness(win.state, first)[0], "fresh")
                    with patch.object(
                        QtWidgets.QMessageBox, "question",
                        return_value=QtWidgets.QMessageBox.StandardButton.Yes,
                    ):
                        dm._clear_doctor_month()
                    self.assertEqual(len(win.state.active_clinics()), 135)

                    cal = win.calendar_tab
                    cal.set_calendar_mode("assistant")
                    cal.select_assistant("Aria")
                    for date in dates[::6]:
                        cal._on_leave_cell_clicked(date)
                    self.assertTrue(cal.btn_lock_week.isEnabled())
                    cal.btn_lock_week.click()
                    self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", cycle))
                    self.assertIn("color:#94A3B8", cal._assistant_status_chips["Aria"].styleSheet())
                    self.assertIn("color:#0F172A", cal._assistant_status_chips["Mia"].styleSheet())
                    if cycle == 3:
                        cal._on_load_demo_leave()
                        cal._on_clear_demo_leave()
                        self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", 2))
                        self.assertFalse(is_assistant_cycle_locked(win.state, "Aria", 3))
                        self.assertEqual(
                            win.state.assistants["Aria"].scheduled_off_dates,
                            [week_workdates_mon_sat(wk)[0] for wk in weeks_in_cycle(2)],
                        )

                    win.open_gaps_tab()
                    win.gaps_tab.refresh()
                    app.processEvents()
                    self.assertEqual({row["week_key"] for row in win.gaps_tab._quota_rows}, set(weeks))
                    self.assertTrue(win.gaps_tab.overflow_banner.isHidden())
                    self.assertEqual(win.gaps_tab.ot_date_cb.count(), 24)
                    result = win.run_solve(time_limit_sec=1)
                    self.assertIsNotNone(result)
                    self.assertEqual(result.target_week_keys, weeks)
                    self.assertEqual(result.total_clinics, 0)
                    self.assertFalse(win.is_result_stale())

                    preview = PrintPreviewDialog(win, win.state, result)
                    try:
                        self.assertEqual(preview._week_keys, weeks)
                        self.assertIsNone(preview.selected_week_key)
                        preview._week_btns[weeks[1]].click()
                        self.assertEqual(preview.selected_week_key, weeks[1])
                    finally:
                        preview.close()
                    self.assertIn(weeks[0].replace("-", "/"), generate_printable_html(win.state, result))
                    pdf = export_weeks_pdf(win.state, result, root / f"cycle{cycle}.pdf")
                    buf = QtCore.QBuffer()
                    buf.setData(QtCore.QByteArray(Path(pdf).read_bytes()))
                    buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
                    doc = QtPdf.QPdfDocument()
                    try:
                        doc.load(buf)
                        self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                        self.assertEqual(doc.pageCount(), 4)
                    finally:
                        doc.close()
                        buf.close()
                    xlsx = win.export_excel(str(root / f"cycle{cycle}.xlsx"))
                    self.assertIsNotNone(xlsx)
                    wb = load_workbook(xlsx)
                    try:
                        self.assertEqual(len(wb.sheetnames), 4)
                        cells = [str(cell.value) for row in wb["週班表"] for cell in row]
                        self.assertTrue(any(weeks[0].replace("-", "/") in value for value in cells))
                        self.assertFalse(any("2026/12/27" in value for value in cells))
                    finally:
                        wb.close()

                self.assertEqual(
                    set(load_state(state_path_for_month(root, 2027, 1)).cycle_results),
                    {weeks_in_cycle(cycle)[0] for cycle in (1, 2, 3)},
                )
                win.schedule_tab.cycle_cb.setCurrentIndex(win.schedule_tab.cycle_cb.findData(2))
                self.assertEqual(win.calendar_tab.get_active_cycle(), 2)
                self.assertEqual(win.schedule_tab.current_cycle_index(), 2)
                self.assertIsNotNone(win.export_excel(str(root / "cycle2_again.xlsx")))
            finally:
                win.close()

    def test_later_cycles_formal_quota_holidays_and_annual_history(self):
        from dental_scheduler.history import load_year_history
        from dental_scheduler.models import (
            AppState, Assistant, DoctorRule, add_clinic_session, check_result_freshness,
            confirm_date_closed, set_assistant_annual_leave, set_assistant_scheduled_off,
            set_national_holiday, set_week_locked, state_path_for_month,
            weeks_in_cycle, week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        state = AppState(
            year=2027, month=1,
            doctor_rules={"C": DoctorRule("C", "C", "#123456", min_staff=1, desired_staff=1)},
            assistants={"Ruby": Assistant(
                name="Ruby", qualified_doctors=["C"], is_independent=True,
                weekly_target_clinics=10, can_evening=False,
            )},
        )
        ruby = state.assistants["Ruby"]
        for key in state.counting_rules:
            if key.endswith("_confirmed"):
                state.counting_rules[key] = True
        results = {}
        for cycle in (2, 3):
            weeks = weeks_in_cycle(cycle)
            for i, wk in enumerate(weeks):
                days = week_workdates_mon_sat(wk)
                set_assistant_scheduled_off(ruby, days[-1], True)
                confirm_date_closed(state, days[-1], True)
                set_week_locked(state, wk, True)
                if i == 1:
                    confirm_date_closed(state, days[0], True)
                for date in days[1:-1] if i == 1 else days[:-1]:
                    add_clinic_session(state, date, "AM", "C", "09:00", "12:00")
                    add_clinic_session(state, date, "PM", "C", "14:00", "16:30")
                if i == 0:
                    set_assistant_annual_leave(ruby, days[0], True)
                if i == 1:
                    set_national_holiday(state, days[0], True)
                    set_national_holiday(state, days[1], True)
            result = solve_schedule(state, solve_mode="formal", time_limit_sec=4, target_week_keys=weeks)
            self.assertTrue(result.formal_passed, result.formal_status_message)
            self.assertEqual(result.target_week_keys, weeks)
            expected_by_cycle = {2: [8, 2, 10, 10], 3: [8, 6, 10, 10]}
            self.assertEqual(
                [r["actual_clinics"] for r in result.weekly_quota_rows],
                expected_by_cycle[cycle],
            )
            MainWindow._store_result(state, result, None)
            results[cycle] = result
        self.assertEqual(check_result_freshness(state, results[2], adjacent_states=[])[0], "fresh")
        with tempfile.TemporaryDirectory() as tmp:
            save_state(state, state_path_for_month(tmp, 2027, 1))
            months, annual = load_year_history(tmp, 2027)
            self.assertTrue(months[0].counted_in_annual_stats)
            ruby_stats = next(row for row in annual if row.name == "Ruby")
            self.assertEqual(ruby_stats.total_clinics, 64)
        date = week_workdates_mon_sat(weeks_in_cycle(2)[0])[0]
        state.get_clinic(f"{date}_AM_C").cancelled = True
        self.assertEqual(check_result_freshness(state, results[2], adjacent_states=[])[0], "stale")
        self.assertEqual(check_result_freshness(state, results[3], adjacent_states=[])[0], "fresh")

    def test_daily_patterns_are_constraints_even_when_clinics_would_otherwise_be_filled(self):
        from dental_scheduler.models import AppState, Assistant, DoctorRule, add_clinic_session

        for periods in (("AM",), ("AM", "EVE"), ("AM", "PM", "EVE")):
            with self.subTest(periods=periods):
                state = AppState(
                    year=2027, month=1,
                    doctor_rules={"C": DoctorRule(code="C", name="C", color="#123456", min_staff=1, desired_staff=1)},
                    assistants={"Aria": Assistant(name="Aria", qualified_doctors=["C"])},
                )
                state.counting_rules["require_min_one_clinic_on_available_day"] = False
                times = {"AM": ("09:00", "12:00"), "PM": ("14:00", "16:30"), "EVE": ("18:00", "21:00")}
                for date in ("2027-01-04", "2027-01-05"):
                    for period in periods:
                        add_clinic_session(state, date, period, "C", *times[period])
                result = solve_schedule(state, time_limit_sec=2, target_week_keys=["2027-01-03"])
                self.assertTrue(result.has_incumbent)
                self.assertLess(result.complete_clinics, len(state.clinics))
                worked = result.assistant_stats["Aria"].shifts
                if len(periods) < 3:
                    self.assertEqual(worked, [])
                else:
                    self.assertGreaterEqual(result.complete_clinics, 4)

    def test_default_doctor_schedule_template_auto_populates_next_month_and_next_cycle(self):
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            add_clinic_session,
            default_doctor_template_path,
            load_default_doctor_schedule_template,
            set_doctor_day_shifts,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                add_clinic_session(win.state, "2026-12-28", "AM", "X", "09:00", "12:00")
                set_doctor_day_shifts(win.state, "C", "2026-12-28", {"PM"})
                win.doctor_maint_tab.refresh()
                win.doctor_maint_tab.btn_save_default_tpl.click()

                self.assertTrue(default_doctor_template_path(root).exists())
                tpl = load_default_doctor_schedule_template(root)
                self.assertIsNotNone(tpl)
                self.assertEqual(len(tpl["cycle_clinics"]), 135)

                # Simulate a later one-off change in Cycle 1 after saving the default template
                set_doctor_day_shifts(win.state, "X", "2026-12-28", set())

                # 1) Navigating to an empty Cycle 2 in DoctorMaintenanceTab auto-populates from saved template
                win.doctor_maint_tab.set_active_cycle(2, emit_signal=True)
                cyc2_ids = {c.id for c in win.state.active_clinics() if "2027-01-24" <= c.date <= "2027-02-20"}
                self.assertIn("2027-01-25_AM_X", cyc2_ids)
                self.assertNotIn("2027-01-25_AM_C", cyc2_ids)
                self.assertIn("2027-01-25_AM_X", {c.id for c in load_state(state_path_for_month(root, 2027, 1)).active_clinics()})

                # 2) Pre-creating future month uses the saved default template (unaffected by Cycle 1 one-off removal)
                created, skipped = win.create_future_months([(2027, 2)], copy_weekday_pattern=True)
                self.assertEqual(created, [(2027, 2)])
                self.assertEqual(skipped, [])
                feb_ids = {c.id for c in load_state(state_path_for_month(root, 2027, 2)).active_clinics()}
                self.assertEqual(len(feb_ids), 135)
                self.assertIn("2027-01-25_AM_X", feb_ids)
                self.assertNotIn("2027-01-25_AM_C", feb_ids)

                # 3) Switching to an uninitialized new month initializes Cycle 3 from the saved default template
                win.switch_month(2027, 3)
                mar_ids = {c.id for c in win.state.active_clinics()}
                self.assertEqual(len(mar_ids), 135)
                self.assertIn("2027-02-22_AM_X", mar_ids)
                self.assertNotIn("2027-02-22_AM_C", mar_ids)

                # 4) Verify layout width stays within 1440px
                win.resize(1440, 900)
                self.assertLessEqual(win.minimumSizeHint().width(), 1440)
            finally:
                win.close()

    def test_assistant_leave_ux_annual_priority_no_off_6day_and_leave_template(self):
        from collections import Counter
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            add_clinic_session,
            default_leave_template_path,
            find_missing_weekly_offs,
            is_assistant_week_no_off,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            set_assistant_week_no_off,
            set_week_locked,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                cal = win.calendar_tab
                cal.set_calendar_mode("assistant")
                cal.select_assistant("Aria")

                # 1) Default click mode is 排休: single click adds purple 排休, clicking again cancels it
                self.assertEqual(cal.get_leave_click_mode(), "scheduled_off")
                self.assertIn("目前選擇本月排休日期", cal.leave_mode_banner.text())
                cal._on_leave_cell_clicked("2027-01-05")
                self.assertIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertEqual(cal._leave_cell_widgets["2027-01-05"]["badge_lbl"].text(), "排休")
                cal._on_leave_cell_clicked("2027-01-05")
                self.assertNotIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(cal._leave_cell_widgets["2027-01-05"]["badge_lbl"].isHidden())

                # 2) Clicking 特休日 enters 特休 mode without mutating dates, displays banner, click toggles red 特休
                cal.btn_annual_leave.click()
                self.assertEqual(cal.get_leave_click_mode(), "annual_leave")
                self.assertIn("目前選擇本月特休日期", cal.leave_mode_banner.text())
                cal._on_leave_cell_clicked("2027-01-06")
                self.assertIn("2027-01-06", win.state.assistants["Aria"].annual_leave_dates)
                self.assertEqual(cal._leave_cell_widgets["2027-01-06"]["badge_lbl"].text(), "特休")
                cal._on_leave_cell_clicked("2027-01-06")
                self.assertNotIn("2027-01-06", win.state.assistants["Aria"].annual_leave_dates)

                # 3) Same-day 特休優先: 排休 -> 特休 turns red, removes 排休, reminds missing 排休
                cal.btn_scheduled_off.click()
                self.assertEqual(cal.get_leave_click_mode(), "scheduled_off")
                cal._on_leave_cell_clicked("2027-01-05")
                self.assertIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
                cal.btn_annual_leave.click()
                cal._on_leave_cell_clicked("2027-01-05")
                self.assertIn("2027-01-05", win.state.assistants["Aria"].annual_leave_dates)
                self.assertNotIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertEqual(cal._leave_cell_widgets["2027-01-05"]["badge_lbl"].text(), "特休")
                self.assertFalse(cal.leave_reminder_banner.isHidden())
                self.assertIn("特休優先", cal.leave_reminder_banner.text())
                self.assertIn("還有一天排休沒有選", cal.leave_reminder_banner.text())
                self.assertTrue(
                    any(
                        m["assistant_name"] == "Aria" and m["week_key"] == "2027-01-03"
                        for m in find_missing_weekly_offs(win.state, ["2027-01-03"])
                    )
                )

                # Clicking existing 特休 day while in 排休 mode preserves red 特休 and still reminds missing 排休
                cal.btn_scheduled_off.click()
                cal._on_leave_cell_clicked("2027-01-05")
                self.assertIn("2027-01-05", win.state.assistants["Aria"].annual_leave_dates)
                self.assertNotIn("2027-01-05", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertEqual(cal._leave_cell_widgets["2027-01-05"]["badge_lbl"].text(), "特休")
                self.assertIn("特休優先", cal.leave_reminder_banner.text())
                self.assertIn("還有一天排休沒有選", cal.leave_reminder_banner.text())

                # Picking another day in that week satisfies 排休 while keeping 2027-01-05 as 特休
                cal._on_leave_cell_clicked("2027-01-07")
                self.assertIn("2027-01-07", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertIn("2027-01-05", win.state.assistants["Aria"].annual_leave_dates)

                # 4) Toggle 特例不排休 on W3 + Save/Auto-load/Apply Leave Default Template
                cal.set_selected_date("2027-01-12")
                cal.btn_week_no_off.click()
                self.assertTrue(is_assistant_week_no_off(win.state, "Aria", "2027-01-10"))
                cal.btn_save_default_leave_tpl.click()
                self.assertTrue(default_leave_template_path(root).exists())

                # Switching to Cycle 2 auto-populates portable offsets:
                # 2027-01-05 (+9) -> 2027-02-02, 2027-01-07 (+11) -> 2027-02-04, W3 (idx 2) -> 2027-02-07
                cal.select_cycle(2)
                self.assertIn("2027-02-02", win.state.assistants["Aria"].annual_leave_dates)
                self.assertIn("2027-02-04", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(is_assistant_week_no_off(win.state, "Aria", "2027-02-07"))

                # Clear Cycle 2 leaves & verify manual 📋 帶入預設排假範本 restores them
                set_assistant_annual_leave(win.state.assistants["Aria"], "2027-02-02", False)
                set_assistant_scheduled_off(win.state.assistants["Aria"], "2027-02-04", False)
                set_assistant_week_no_off(win.state, "Aria", "2027-02-07", False)
                cal.refresh()
                cal.btn_apply_default_leave_tpl.click()
                self.assertIn("2027-02-02", win.state.assistants["Aria"].annual_leave_dates)
                self.assertIn("2027-02-04", win.state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(is_assistant_week_no_off(win.state, "Aria", "2027-02-07"))

                # Pre-creating 2027-02 state file also receives the saved default leave template
                created, _skipped = win.create_future_months([(2027, 2)], copy_weekday_pattern=False)
                self.assertEqual(created, [(2027, 2)])
                feb_state = load_state(state_path_for_month(root, 2027, 2))
                self.assertIn("2027-02-02", feb_state.assistants["Aria"].annual_leave_dates)
                self.assertIn("2027-02-04", feb_state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(is_assistant_week_no_off(feb_state, "Aria", "2027-02-07"))

                win.resize(1440, 900)
                self.assertLessEqual(win.minimumSizeHint().width(), 1440)
            finally:
                win.close()

        # 5) Formal solve verification: Special shortage no-off week works 6 days + up to 三診x2 (= 14 clinics)
        st = AppState(
            year=2027,
            month=1,
            doctor_rules={"I": DoctorRule(code="I", name="林依靜", color="#7E22CE", min_staff=1, desired_staff=1)},
            assistants={"Aria": Assistant(name="Aria", qualified_doctors=["I"], is_independent=True, weekly_target_clinics=12)},
        )
        for ck in list(st.counting_rules):
            if ck.endswith("_confirmed"):
                st.counting_rules[ck] = True
        set_week_locked(st, "2027-01-03", True)
        set_assistant_week_no_off(st, "Aria", "2027-01-03", True)
        self.assertEqual(find_missing_weekly_offs(st, ["2027-01-03"]), [])
        for d in ("2027-01-04", "2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08", "2027-01-09"):
            add_clinic_session(st, d, "AM", "I", "09:00", "12:00")
            add_clinic_session(st, d, "PM", "I", "14:00", "16:30")
        for full_d in ("2027-01-04", "2027-01-07"):
            add_clinic_session(st, full_d, "EVE", "I", "18:00", "21:00")

        res = solve_schedule(st, solve_mode="formal", time_limit_sec=5, target_week_keys=["2027-01-03"])
        self.assertTrue(res.formal_passed, res.formal_status_message)
        self.assertEqual(res.complete_clinics, 14)
        self.assertEqual(len(res.gaps), 0)
        aria_shifts = res.assistant_stats["Aria"].shifts
        by_day = Counter(s["date"] for s in aria_shifts)
        self.assertEqual(len(by_day), 6)
        self.assertEqual(len(aria_shifts), 14)
        self.assertEqual(sum(1 for cnt in by_day.values() if cnt == 3), 2)

    def test_doctor_maint_all_removed_shows_closed_and_lny_6day_holidays(self):
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            TAIWAN_NATIONAL_HOLIDAYS,
            date_data_status,
            default_holidays_for_cycle,
            is_week_data_complete,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Both 2026 and 2027 built-in LNY holidays are strictly 除夕..初五 (6 days), 初六 is workday
        for d_iso, expected_lbl in (
            ("2026-02-16", "農曆除夕"),
            ("2026-02-17", "春節初一"),
            ("2026-02-18", "春節初二"),
            ("2026-02-19", "春節初三"),
            ("2026-02-20", "春節初四"),
            ("2026-02-21", "春節初五"),
            ("2027-02-05", "農曆除夕"),
            ("2027-02-06", "春節初一"),
            ("2027-02-07", "春節初二"),
            ("2027-02-08", "春節初三"),
            ("2027-02-09", "春節初四"),
            ("2027-02-10", "春節初五"),
        ):
            self.assertEqual(TAIWAN_NATIONAL_HOLIDAYS.get(d_iso), expected_lbl)
        self.assertNotIn("2026-02-15", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertNotIn("2026-02-22", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertNotIn("2027-02-04", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertNotIn("2027-02-11", TAIWAN_NATIONAL_HOLIDAYS)

        cyc2_hols = default_holidays_for_cycle(2)
        for d_iso in ("2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09", "2027-02-10"):
            self.assertIn(d_iso, cyc2_hols)
        self.assertNotIn("2027-02-04", cyc2_hols)
        self.assertNotIn("2027-02-11", cyc2_hols)

        # 2) Doctor Maintenance: removing all doctors' clinics on a date shows 「無診」(not 待確認) & marks confirmed_closed
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                dm = win.doctor_maint_tab
                self.assertFalse(hasattr(dm, "month_cb"))
                win.tabs.setCurrentWidget(dm)
                dm.edit_lock_switch.setChecked(False)
                dm._selected_doctor = "K"
                dm._selected_stamp = "OFF"
                dm._stamp_date("2027-01-02")  # Demo state only has Dr.K on 2027-01-02

                self.assertEqual(date_data_status(win.state, "2027-01-02"), "confirmed_closed")
                self.assertTrue(is_week_data_complete(win.state, "2026-12-27")[0])
                self.assertEqual(dm._cell_labels["2027-01-02"][1].text(), "無診")

                # Switching to Cycle 2 auto-seeds 2027-02-05..2027-02-10 into holiday_dates & national_holidays
                dm.set_active_cycle(2, emit_signal=True)
                for d_iso in ("2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09", "2027-02-10"):
                    self.assertIn(d_iso, win.state.holiday_dates)
                    self.assertIn(d_iso, win.state.national_holidays)
                self.assertNotIn("2027-02-04", win.state.holiday_dates)
                self.assertNotIn("2027-02-11", win.state.holiday_dates)
            finally:
                win.close()

    def test_1630_combined_min_one_avail_lny_labels_and_no_teachers_day_or_xiaonianye(self):
        import datetime as dt
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            FIXED_SOLAR_HOLIDAYS_MMDD,
            TAIWAN_NATIONAL_HOLIDAYS,
            add_clinic_session,
            default_counting_rules,
            default_holidays_for_month,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Default counting rules: 16:30 combined (confirmed) + min_one_avail_day (confirmed)
        cr = default_counting_rules()
        self.assertEqual(cr["handoff_1630_count_mode"], "combined")
        self.assertTrue(cr["handoff_1630_confirmed"])
        self.assertTrue(cr["require_min_one_clinic_on_available_day"])
        self.assertTrue(cr["require_min_one_clinic_on_available_day_confirmed"])

        # 2) Official DGPA holidays: exclude Teachers' Day (9/28) and Xiaonianye (2/15, 2/4) while keeping LNY 6 days
        self.assertNotIn("2026-09-28", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertNotIn("2027-09-28", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertNotIn("09-28", FIXED_SOLAR_HOLIDAYS_MMDD)
        self.assertNotIn("2028-09-28", default_holidays_for_month(2028, 9))
        self.assertNotIn("2026-02-15", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertNotIn("2027-02-04", TAIWAN_NATIONAL_HOLIDAYS)
        self.assertEqual(TAIWAN_NATIONAL_HOLIDAYS.get("2027-09-15"), "中秋節")

        # 3) Consecutive Mon+Tue (I_PM 14:00-16:30 + K_PM 16:30-18:00 + K_EVE 18:00-21:00) = 2 effective clinics/day (NOT 3-clinic full day)
        st = AppState(
            year=2027,
            month=1,
            doctor_rules={
                "I": DoctorRule(code="I", name="林依靜", color="#F59E0B", min_staff=1, desired_staff=1, min_independent=1),
                "K": DoctorRule(code="K", name="郭俊良", color="#2563EB", min_staff=1, desired_staff=1, min_independent=1),
            },
            assistants={
                "Aria": Assistant(name="Aria", qualified_doctors=["I", "K"], is_independent=True),
            },
        )
        for d_iso in ("2027-01-04", "2027-01-05"):
            add_clinic_session(st, d_iso, "PM", "I", "14:00", "16:30")
            add_clinic_session(st, d_iso, "PM", "K", "16:30", "18:00")
            add_clinic_session(st, d_iso, "EVE", "K", "18:00", "21:00")
        res = solve_schedule(st, time_limit_sec=5.0, solve_mode="trial", target_week_keys=["2027-01-03"])
        self.assertTrue(res.has_incumbent)
        self.assertEqual(len(res.gaps), 0)
        for d_iso in ("2027-01-04", "2027-01-05"):
            self.assertEqual(res.clinic_assignments.get(f"{d_iso}_PM_I"), ["Aria"])
            self.assertEqual(res.clinic_assignments.get(f"{d_iso}_PM_K"), ["Aria"])
            self.assertEqual(res.clinic_assignments.get(f"{d_iso}_EVE_K"), ["Aria"])
        row_a = next(r for r in res.weekly_quota_rows if r["assistant_name"] == "Aria" and r["week_key"] == "2027-01-03")
        self.assertEqual(row_a["actual_clinics"], 4)

        # 4) Calendar UI cells display exact 除夕..初五 labels on Cycle 2 (2027-02-05..2027-02-10)
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            win = MainWindow(state_dir=Path(tmp), auto_solve_on_empty=False, show_error_popup=False)
            try:
                cal = win.calendar_tab
                dm = win.doctor_maint_tab
                dm.set_active_cycle(2, emit_signal=True)
                cal.select_cycle(2)
                win.open_settings_dialog(initial_tab=dm, show_modal=False)
                app.processEvents()
                expected = (
                    ("2027-02-05", "除夕"),
                    ("2027-02-06", "初一"),
                    ("2027-02-07", "初二"),
                    ("2027-02-08", "初三"),
                    ("2027-02-09", "初四"),
                    ("2027-02-10", "初五"),
                )
                for d_iso, tok in expected:
                    self.assertIn(tok, cal._doc_cell_widgets[d_iso]["tag_lbl"].text())
                    hol_txt = cal._leave_cell_widgets[d_iso]["hol_lbl"].text()
                    self.assertIn("國定假日", hol_txt)
                    self.assertIn(tok, hol_txt)
                    if dt.date.fromisoformat(d_iso).weekday() < 6:
                        self.assertIn(tok, dm._cell_labels[d_iso][0].text())
            finally:
                win.close()

    def test_gaps_tab_table1_clinic_gaps_before_table2_quota_shortfalls(self):
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            win = MainWindow(state_dir=Path(tmp), auto_solve_on_empty=False, show_error_popup=False)
            try:
                gt = win.gaps_tab
                self.assertLess(gt.v_split.indexOf(gt.gap_h_split), gt.v_split.indexOf(gt.quota_group))
                self.assertIn("表 1", gt.gap_group.title())
                self.assertIn("缺口", gt.gap_group.title())
                self.assertIn("表 2", gt.quota_group.title())
                self.assertIn("差額", gt.quota_group.title())
                sizes = gt.v_split.sizes()
                self.assertEqual(len(sizes), 3)
                self.assertLess(sizes[0], sizes[2])
            finally:
                win.close()

    def test_supercomputer_solve_wait_dialog_shows_and_auto_dismisses(self):
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            win = MainWindow(state_dir=Path(tmp), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.show()
                app.processEvents()
                started = win.start_solve_async(time_limit_sec=2.0, show_popup=False, solve_mode="trial")
                self.assertTrue(started)
                self.assertIsNotNone(win._solve_wait_dialog)
                self.assertTrue(win._solve_wait_dialog.isVisible())
                self.assertIn("超級電腦正在排班", win._solve_wait_dialog.title_lbl.text())
                self.assertIn("請等待", win._solve_wait_dialog.title_lbl.text())
                self.assertTrue(win.wait_for_solve(timeout_ms=15000))
                app.processEvents()
                self.assertIsNone(win._solve_wait_dialog)
            finally:
                win.close()

    def test_manual_assistant_fill_busiest_day_and_print_confirmed_roster(self):
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            Assistant,
            DoctorRule,
            add_clinic_session,
            check_result_freshness,
            confirm_date_closed,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
        )
        from dental_scheduler.print_sheet import generate_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import (
            rebuild_result_after_manual_edits,
            suggest_manual_clinics_for_assistant,
        )

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertEqual(app.platformName(), "windows")
        with tempfile.TemporaryDirectory() as tmp:
            win = MainWindow(state_dir=Path(tmp), auto_solve_on_empty=False, show_error_popup=False)
            try:
                # Deterministic week 2027-01-03 (Mon..Sat complete; all other weeks marked unprovided so week shortfalls equal cycle shortfalls):
                # Mon(3), Tue(5 - busiest!), Wed(2), Thu(2), Fri(2), Sat(0 closed)
                # Initial shortfalls: Aria short 5, Nora short 1 (total = 6), Mia already full (0 short).
                st = win.state
                st.counting_rules["allow_surplus_11_proviso"] = False
                st.clinics = []
                st.confirmed_closed_dates = []
                st.pending_dates = [
                    d
                    for wk in ("2026-12-27", "2027-01-10", "2027-01-17")
                    for d in (
                        [f"2026-12-{x}" for x in range(28, 32)]
                        if wk == "2026-12-27"
                        else [
                            f"2027-01-{x:02d}"
                            for x in range(int(wk[-2:]) + 1, int(wk[-2:]) + 7)
                        ]
                    )
                ]
                confirm_date_closed(st, "2027-01-09", True)
                st.doctor_rules = {
                    "C": DoctorRule(code="C", name="張齡之", color="#2563EB", min_staff=1, desired_staff=1),
                    "N": DoctorRule(code="N", name="鈕憶華", color="#16A34A", min_staff=1, desired_staff=1),
                }
                st.assistants = {
                    "Aria": Assistant(name="Aria", qualified_doctors=["C", "N"], is_independent=True),
                    "Mia": Assistant(name="Mia", qualified_doctors=["C", "N"], is_independent=True),
                    "Nora": Assistant(name="Nora", qualified_doctors=["C", "N"], is_independent=True),
                }
                set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-09", True)
                set_assistant_scheduled_off(st.assistants["Mia"], "2027-01-09", True)
                set_assistant_scheduled_off(st.assistants["Nora"], "2027-01-09", True)
                # Mia: 3 days annual leave (6 credits) + 6 clinics = 12 -> 0 short
                for ann_d in ("2027-01-06", "2027-01-07", "2027-01-08"):
                    set_assistant_annual_leave(st.assistants["Mia"], ann_d, True)
                # Nora: 3 days annual leave (6 credits -> target 6) + 5 clinics = 11 -> 1 short
                for ann_d in ("2027-01-06", "2027-01-07", "2027-01-08"):
                    set_assistant_annual_leave(st.assistants["Nora"], ann_d, True)

                # Mon 2027-01-04: 3 clinics
                add_clinic_session(st, "2027-01-04", "AM", "C", "09:00", "12:00")
                add_clinic_session(st, "2027-01-04", "PM", "C", "14:00", "16:30")
                add_clinic_session(st, "2027-01-04", "EVE", "C", "18:00", "21:00")
                # Tue 2027-01-05: 5 clinics (busiest!) — 2027-01-05_AM_N requires 2 staff so it initially has a gap of 1
                add_clinic_session(st, "2027-01-05", "AM", "C", "09:00", "12:00")
                gap_c = add_clinic_session(st, "2027-01-05", "AM", "N", "09:00", "12:00", custom_rule=True)
                gap_c.min_staff = 2
                gap_c.desired_staff = 2
                add_clinic_session(st, "2027-01-05", "PM", "C", "14:00", "16:30")
                add_clinic_session(st, "2027-01-05", "PM", "N", "14:00", "16:30")
                add_clinic_session(st, "2027-01-05", "EVE", "C", "18:00", "21:00")
                # Wed 2027-01-06: 2 clinics
                add_clinic_session(st, "2027-01-06", "AM", "C", "09:00", "12:00")
                add_clinic_session(st, "2027-01-06", "PM", "C", "14:00", "16:30")
                # Thu 2027-01-07: 2 clinics
                add_clinic_session(st, "2027-01-07", "AM", "C", "09:00", "12:00")
                add_clinic_session(st, "2027-01-07", "PM", "C", "14:00", "16:30")
                # Fri 2027-01-08: 2 clinics
                add_clinic_session(st, "2027-01-08", "AM", "C", "09:00", "12:00")
                add_clinic_session(st, "2027-01-08", "PM", "C", "14:00", "16:30")

                # Aria works 7 clinics (short 5 of 12), left OFF Tue 2027-01-05 so busiest day & gap clinic (2027-01-05_AM_N) is clean #1!
                # Nora works 5 (short 1 of 6), leaving 2027-01-05_EVE_C open; Mia works 6 (0 short of 6).
                seed_assignments = {
                    "2027-01-04_AM_C": ["Aria", "Mia", "Nora"],
                    "2027-01-04_PM_C": ["Mia", "Nora"],
                    "2027-01-04_EVE_C": ["Mia", "Nora"],
                    "2027-01-05_AM_C": ["Nora"],
                    "2027-01-05_AM_N": ["Mia"],  # gap: needs 2, has 1
                    "2027-01-05_PM_C": ["Nora"],
                    "2027-01-05_PM_N": ["Mia"],
                    "2027-01-05_EVE_C": ["Mia"],
                    "2027-01-06_AM_C": ["Aria"],
                    "2027-01-06_PM_C": ["Aria"],
                    "2027-01-07_AM_C": ["Aria"],
                    "2027-01-07_PM_C": ["Aria"],
                    "2027-01-08_AM_C": ["Aria"],
                    "2027-01-08_PM_C": ["Aria"],
                }
                res0 = rebuild_result_after_manual_edits(
                    st, None, seed_assignments,
                    target_week_keys=["2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"],
                )
                res0.solve_mode = "trial"
                win.apply_manual_result(res0)
                win.tabs.setCurrentWidget(win.schedule_tab)
                win.schedule_tab.focus_week("2027-01-03")
                win.gaps_tab.refresh()
                win.show()
                app.processEvents()

                # 1) Unfilled assistants sort to TOP of ScheduleTab; completed assistant (Mia) is hidden by default
                wk_tbl = win.schedule_tab.weekly_summary_table
                wk_order = [wk_tbl.item(r, 0).text() for r in range(wk_tbl.rowCount())]
                self.assertEqual(wk_order, ["Aria", "Nora"])
                self.assertIn("未滿法定班數", wk_tbl.item(0, 1).text())

                # 2) GapsTab defaults to showing ONLY unresolved shortfalls (6 total: Aria=5, Nora=1; Mia hidden)
                self.assertTrue(win.gaps_tab.chk_only_shortfalls.isChecked())
                gt_names = [
                    win.gaps_tab.quota_shortfall_table.item(r, 0).text()
                    for r in range(win.gaps_tab.quota_shortfall_table.rowCount())
                ]
                self.assertEqual(gt_names, ["Aria", "Nora"])
                self.assertEqual(win.gaps_tab.gap_table.rowCount(), 1)

                # 3) All 3 weekly shortfall counters report 6 consistently before manual fill
                self.assertIn("週差額：6 班（2 人週）", win.summary_badge.text())
                self.assertIn("週差額：6 班（2 人週）｜本週待補 6 班（2 人）", win.schedule_tab.manual_shortfall_lbl.text())
                self.assertEqual(win.gaps_tab.kpi_labels["shortfalls"].text(), "6 班（2 筆）")
                self.assertIn("尚缺 6 班（2 筆未滿）", win.gaps_tab.quota_hint_lbl.text())

                # Busiest day (2027-01-05, 5 clinics) is prioritized for clean additions (before Mon=3)
                cands = suggest_manual_clinics_for_assistant(st, win.result, "Aria", "2027-01-03")
                clean_add = [c for c in cands if c["can_add"] and not c["warnings"]]
                self.assertGreaterEqual(len(clean_add), 3, cands)
                self.assertEqual(clean_add[0]["date"], "2027-01-05")
                self.assertEqual(clean_add[0]["clinic_id"], "2027-01-05_AM_N")
                self.assertEqual(clean_add[0]["day_clinic_count"], 5)

                self.assertFalse(hasattr(win.schedule_tab, "btn_manual_fill"))
                self.assertFalse(hasattr(win.schedule_tab, "open_manual_fill_dialog"))
                self.assertFalse(hasattr(win.schedule_tab, "btn_open_gaps_from_sidebar"))
                self.assertFalse(hasattr(win.schedule_tab, "btn_manual_print"))
                self.assertFalse(hasattr(win.schedule_tab, "btn_print_preview"))

                # Fill 5 shifts for Aria via ManualClinicCellEditorDialog
                added_ids: list[str] = []
                first_cid = clean_add[0]["clinic_id"]
                for _step_idx in range(5):
                    cur_cands = suggest_manual_clinics_for_assistant(st, win.result, "Aria", "2027-01-03")
                    next_pick = next(c for c in cur_cands if c["can_add"])
                    c_dlg = win.schedule_tab.open_clinic_cell_editor(next_pick["clinic_id"], show_modal=False)
                    self.assertIsNotNone(c_dlg)
                    try:
                        c_dlg.add_assistant("Aria")
                    finally:
                        c_dlg.close()
                        c_dlg.deleteLater()
                    added_ids.append(next_pick["clinic_id"])

                # Now Aria has 12/12 (0 short); Nora still short 1!
                self.assertEqual(win.result.solve_mode, "manual")
                self.assertEqual(check_result_freshness(win.state, win.result)[0], "fresh")

                # In ScheduleTab, Aria (delta==0) disappeared automatically; Nora stays visible!
                wk_order_after5 = [wk_tbl.item(r, 0).text() for r in range(wk_tbl.rowCount())]
                self.assertEqual(wk_order_after5, ["Nora"])
                win.schedule_tab.chk_show_met_quota.setChecked(True)
                app.processEvents()
                self.assertEqual(
                    [wk_tbl.item(r, 0).text() for r in range(wk_tbl.rowCount())],
                    ["Nora", "Aria", "Mia"],
                )
                win.schedule_tab.chk_show_met_quota.setChecked(False)
                app.processEvents()

                # In GapsTab, Aria automatically DISAPPEARED from 表2 & the filled clinic gap disappeared from 表1!
                gt_names_after5 = [
                    win.gaps_tab.quota_shortfall_table.item(r, 0).text()
                    for r in range(win.gaps_tab.quota_shortfall_table.rowCount())
                ]
                self.assertEqual(gt_names_after5, ["Nora"])
                self.assertEqual(win.gaps_tab.gap_table.rowCount(), 0)

                # All 3 weekly shortfall counters IMMEDIATELY reflect 6 - 5 = 1!
                self.assertIn("週差額：1 班（1 人週）", win.summary_badge.text())
                self.assertIn("週差額：1 班（1 人週）｜本週待補 1 班（1 人）", win.schedule_tab.manual_shortfall_lbl.text())
                self.assertEqual(win.gaps_tab.kpi_labels["shortfalls"].text(), "1 班（1 筆）")
                self.assertIn("尚缺 1 班（1 筆未滿）", win.gaps_tab.quota_hint_lbl.text())

                # Fill Nora's remaining 1 clinic -> all 3 counters show 0, GapsTab table empty!
                nora_cand = next(
                    c for c in suggest_manual_clinics_for_assistant(st, win.result, "Nora", "2027-01-03")
                    if c["can_add"]
                )
                nora_dlg = win.schedule_tab.open_clinic_cell_editor(nora_cand["clinic_id"], show_modal=False)
                self.assertIsNotNone(nora_dlg)
                try:
                    nora_dlg.add_assistant("Nora")
                finally:
                    nora_dlg.close()
                    nora_dlg.deleteLater()

                self.assertIn("週差額：0 班", win.summary_badge.text())
                self.assertIn("週差額：0 班", win.schedule_tab.manual_shortfall_lbl.text())
                self.assertEqual(win.gaps_tab.kpi_labels["shortfalls"].text(), "0 班")
                self.assertEqual(win.gaps_tab.quota_shortfall_table.rowCount(), 0)
                self.assertEqual(wk_tbl.rowCount(), 0)
                self.assertTrue(win.schedule_tab.weekly_all_clear_lbl.isVisible())

                html = generate_printable_html(win.state, win.result, week_keys=["2027-01-03"])
                self.assertIn("人工確認班表", html)
                self.assertIn("Aria", html)

                # Removing one clinic from Aria returns her shortfall to 1 across all 3 places & back into GapsTab
                rm_dlg = win.schedule_tab.open_clinic_cell_editor(first_cid, show_modal=False)
                self.assertIsNotNone(rm_dlg)
                try:
                    rm_dlg.remove_assistant("Aria")
                finally:
                    rm_dlg.close()
                    rm_dlg.deleteLater()
                app.processEvents()
                self.assertEqual([wk_tbl.item(r, 0).text() for r in range(wk_tbl.rowCount())], ["Aria"])
                self.assertFalse(win.schedule_tab.weekly_all_clear_lbl.isVisible())
                self.assertIn("週差額：1 班（1 人週）", win.summary_badge.text())
                self.assertIn("週差額：1 班（1 人週）", win.schedule_tab.manual_shortfall_lbl.text())
                self.assertEqual(win.gaps_tab.kpi_labels["shortfalls"].text(), "1 班（1 筆）")
                self.assertEqual(
                    [
                        win.gaps_tab.quota_shortfall_table.item(r, 0).text()
                        for r in range(win.gaps_tab.quota_shortfall_table.rowCount())
                    ],
                    ["Aria"],
                )
            finally:
                win.close()

    def test_v11_audit_p0_p1_p2_remediations(self):
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            add_clinic_session,
            compute_assistant_week_quota,
            confirm_date_closed,
            finalize_month_state,
            set_clinic_cancelled,
            set_national_holiday,
            set_week_locked,
            state_path_for_month,
        )
        from dental_scheduler.print_sheet import build_weekly_sheet_data, export_weeks_pdf
        from dental_scheduler.qt_ui.dialogs import ClinicEditorDialog, DayClinicsDialog
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import (
            check_manual_assignment,
            evaluate_manual_clinic_assignment,
            rebuild_result_after_manual_edits,
            suggest_manual_clinics_for_assistant,
            validate_locks,
        )
        from dental_scheduler.ui.main_window import DentalSchedulerApp
        from dental_scheduler.ui.dialogs import ClinicEditorDialog as TkClinicEditorDialog, DayClinicsDialog as TkDayClinicsDialog

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # P0-1: Qt restore blocked for cancelled Sunday & Saturday EVE; Sat AM restore works; active_clinics/print exclude them
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                sun_c = ClinicSession(id="2027-01-10_AM_C", date="2027-01-10", period="AM", doctor_code="C", start_time="09:00", end_time="12:00", cancelled=True)
                sat_eve_c = ClinicSession(id="2027-01-09_EVE_C", date="2027-01-09", period="EVE", doctor_code="C", start_time="18:00", end_time="21:00", cancelled=True)
                sat_am_c = win.state.get_clinic("2027-01-09_AM_C")
                assert sat_am_c is not None
                sat_am_c.cancelled = True
                win.state.clinics.extend([sun_c, sat_eve_c])

                with self.assertRaises(ValueError):
                    set_clinic_cancelled(win.state, sun_c, False)
                with self.assertRaises(ValueError):
                    set_clinic_cancelled(win.state, sat_eve_c, False)
                self.assertTrue(sun_c.cancelled)
                self.assertTrue(sat_eve_c.cancelled)

                dlg_sun = DayClinicsDialog(win, "2027-01-10", win.state, None, lambda _: None)
                try:
                    dlg_sun._toggle_cancel_clinic(sun_c)
                    self.assertTrue(sun_c.cancelled)
                finally:
                    dlg_sun.close()

                dlg_sat = DayClinicsDialog(win, "2027-01-09", win.state, None, lambda _: None)
                try:
                    dlg_sat._toggle_cancel_clinic(sat_eve_c)
                    self.assertTrue(sat_eve_c.cancelled)
                    dlg_sat._toggle_cancel_clinic(sat_am_c)
                    self.assertFalse(sat_am_c.cancelled)
                finally:
                    dlg_sat.close()

                ed_eve = ClinicEditorDialog(win, win.state, None, lambda _: None, clinic=sat_eve_c)
                try:
                    ed_eve._toggle_cancel()
                    self.assertTrue(sat_eve_c.cancelled)
                finally:
                    ed_eve.close()

                # In-memory rogue non-cancelled Saturday EVE is excluded from active_clinics() and print_sheet
                sat_eve_c.cancelled = False
                self.assertNotIn(sat_eve_c, win.state.active_clinics())
                wdata = build_weekly_sheet_data(win.state, None, "2027-01-03")
                self.assertFalse(wdata["sat_has_eve"])
                sat_eve_c.cancelled = True
                win.state.clinics = [c for c in win.state.clinics if c not in (sun_c, sat_eve_c)]

                # P2-3: apply_manual_result rolls back cleanly if save_current_state fails
                res_bad_save = rebuild_result_after_manual_edits(win.state, None, {})
                res_bad_save.solve_mode = "manual"
                old_res = win.result
                orig_save = win.save_current_state
                win.save_current_state = lambda: False  # type: ignore[method-assign]
                try:
                    self.assertFalse(win.apply_manual_result(res_bad_save))
                    self.assertIs(win.result, old_res)
                finally:
                    win.save_current_state = orig_save  # type: ignore[method-assign]

                # P2-4: wait_for_solve repeated timeouts leave 0 leaked children & cancel button exists
                win._is_solving = True
                before_children = len(win.children())
                for _ in range(3):
                    self.assertFalse(win.wait_for_solve(timeout_ms=10))
                app.processEvents()
                self.assertEqual(len(win.children()), before_children)
                win._is_solving = False
            finally:
                win.close()

            # P0-2: Legacy Tk guards corrupt file preservation, finalized lock, and disallowed slot block
            bad_path = root / "corrupt_tk.json"
            bad_path.write_text("{corrupt-json", encoding="utf-8")
            tk_app = DentalSchedulerApp(state_path=bad_path, auto_solve_on_empty=True)
            try:
                self.assertEqual(tk_app._corrupt_file_guard, bad_path)
                self.assertFalse(tk_app.save_current_state())
                self.assertEqual(bad_path.read_text(encoding="utf-8"), "{corrupt-json")
                tk_app.state.finalized = True
                with self.assertRaises(ValueError):
                    set_clinic_cancelled(tk_app.state, tk_app.state.clinics[0], True)
            finally:
                try:
                    tk_app.root.destroy()
                except Exception:
                    pass
            _ = TkClinicEditorDialog, TkDayClinicsDialog

            # P1-1 & P1-4: Hard block can_evening=False, >3 clinics/day, and allow legal +1 over annual-reduced target
            st1 = AppState(
                year=2027,
                month=1,
                doctor_rules={
                    "C": DoctorRule(code="C", name="張齡之", color="#2563EB", min_staff=1, desired_staff=1, min_independent=1),
                },
                assistants={
                    "Aria": Assistant(name="Aria", qualified_doctors=["C"], is_independent=True, can_evening=False),
                    "Mia": Assistant(name="Mia", qualified_doctors=["C"], is_independent=True, annual_leave_dates=["2027-01-08"]),
                },
            )
            add_clinic_session(st1, "2027-01-04", "AM", "C", "08:00", "09:00")
            c_am2 = add_clinic_session(st1, "2027-01-04", "AM", "C", "10:00", "11:00")
            c_am2.id = "2027-01-04_AM2_C"
            add_clinic_session(st1, "2027-01-04", "PM", "C", "13:00", "14:00")
            add_clinic_session(st1, "2027-01-04", "EVE", "C", "18:00", "19:00")
            ev_eve = evaluate_manual_clinic_assignment(st1, "2027-01-04_EVE_C", "Aria", {})
            self.assertTrue(ev_eve["hard_blocked"])
            self.assertFalse(ev_eve["can_add"])
            with self.assertRaises(ValueError):
                rebuild_result_after_manual_edits(st1, None, {"2027-01-04_EVE_C": ["Aria"]}, target_week_keys=["2027-01-03"])

            four_map = {
                "2027-01-04_AM_C": ["Mia"],
                "2027-01-04_AM2_C": ["Mia"],
                "2027-01-04_PM_C": ["Mia"],
                "2027-01-04_EVE_C": ["Mia"],
            }
            ev_4th = evaluate_manual_clinic_assignment(st1, "2027-01-04_EVE_C", "Mia", four_map)
            self.assertTrue(ev_4th["hard_blocked"])
            with self.assertRaises(ValueError):
                rebuild_result_after_manual_edits(st1, None, four_map, target_week_keys=["2027-01-03"])
            self.assertTrue(any("當日診數上限" in w for w in check_manual_assignment(st1, "2027-01-04_EVE_C", "Mia", four_map)))
            for cl in st1.clinics:
                cl.locked_assistants = ["Mia"]
            self.assertTrue(any("當日診數上限" in cf.reason for cf in validate_locks(st1)))
            for cl in st1.clinics:
                cl.locked_assistants = []
            res_cap = solve_schedule(st1, time_limit_sec=5.0, solve_mode="diagnostic", target_week_keys=["2027-01-03"])
            mia_day = sum(1 for cid, names in res_cap.clinic_assignments.items() if cid.startswith("2027-01-04_") and "Mia" in names)
            self.assertLessEqual(mia_day, 3)

            # Legal +1 over annual-leave-reduced target (Mia target=10 -> 11 <= 12) is allowed in manual rebuild
            add_clinic_session(st1, "2027-01-05", "AM", "C", "09:00", "12:00")
            add_clinic_session(st1, "2027-01-05", "PM", "C", "14:00", "17:00")
            add_clinic_session(st1, "2027-01-06", "AM", "C", "09:00", "12:00")
            add_clinic_session(st1, "2027-01-06", "PM", "C", "14:00", "17:00")
            add_clinic_session(st1, "2027-01-07", "AM", "C", "09:00", "12:00")
            add_clinic_session(st1, "2027-01-07", "PM", "C", "14:00", "17:00")
            add_clinic_session(st1, "2027-01-09", "AM", "C", "09:00", "12:00")
            add_clinic_session(st1, "2027-01-09", "PM", "C", "14:00", "17:00")
            legal_11 = {
                "2027-01-04_AM_C": ["Mia"],
                "2027-01-04_AM2_C": ["Mia"],
                "2027-01-04_PM_C": ["Mia"],
                "2027-01-05_AM_C": ["Mia"],
                "2027-01-05_PM_C": ["Mia"],
                "2027-01-06_AM_C": ["Mia"],
                "2027-01-06_PM_C": ["Mia"],
                "2027-01-07_AM_C": ["Mia"],
                "2027-01-07_PM_C": ["Mia"],
                "2027-01-09_AM_C": ["Mia"],
                "2027-01-09_PM_C": ["Mia"],
            }
            res_11 = rebuild_result_after_manual_edits(st1, None, legal_11, target_week_keys=["2027-01-03"])
            mia_row = next(r for r in res_11.weekly_quota_rows if r["assistant_name"] == "Mia" and r["week_key"] == "2027-01-03")
            self.assertEqual(mia_row["actual_clinics"], 11)
            self.assertEqual(mia_row["delta"], 1)

            # P2-2: export_weeks_pdf rejects stale result by default
            st1.clinics[0].start_time = "08:15"
            with self.assertRaises(ValueError):
                export_weeks_pdf(st1, res_11, root / "stale_blocked.pdf", week_keys=["2027-01-03"])

            # P1-2: Cross-month custom holiday symmetry (2026-12-31 set only in 2026-12)
            dec_st = AppState(year=2026, month=12, assistants={"Aria": Assistant(name="Aria", qualified_doctors=["C"], is_independent=True)})
            set_national_holiday(dec_st, "2026-12-31", True, label="自訂年末假")
            jan_st = AppState(year=2027, month=1, holiday_dates={}, national_holidays=[], assistants={"Aria": Assistant(name="Aria", qualified_doctors=["C"], is_independent=True)})
            jan_st.holiday_dates.pop("2026-12-31", None)
            q_dec = compute_assistant_week_quota(dec_st, "Aria", "2026-12-27", adjacent_states=[jan_st])
            q_jan = compute_assistant_week_quota(jan_st, "Aria", "2026-12-27", adjacent_states=[dec_st])
            self.assertEqual(q_dec.holiday_credit, 2)
            self.assertEqual(q_jan.holiday_credit, 2)
            self.assertEqual(q_dec.required_clinics, q_jan.required_clinics)

            # P1-5: Partial-week result shortfall totals stay identical across MainWindow, ScheduleTab & GapsTab
            win_pw = MainWindow(state_dir=root / "pw", auto_solve_on_empty=False, show_error_popup=False)
            try:
                res_pw = solve_schedule(win_pw.state, time_limit_sec=6.0, solve_mode="diagnostic", target_week_keys=["2027-01-03"])
                win_pw.apply_manual_result(res_pw)
                win_pw.tabs.setCurrentWidget(win_pw.schedule_tab)
                win_pw.gaps_tab.refresh()
                badge_txt = win_pw.summary_badge.text()
                sched_txt = win_pw.schedule_tab.manual_shortfall_lbl.text()
                gaps_txt = win_pw.gaps_tab.kpi_labels["shortfalls"].text()
                from dental_scheduler.solver import compute_shortfall_totals
                exp_c, exp_r = compute_shortfall_totals(res_pw.weekly_quota_rows)
                if exp_c > 0:
                    self.assertIn(f"週差額：{exp_c} 班（{exp_r} 人週）", badge_txt)
                    self.assertIn(f"週差額：{exp_c} 班（{exp_r} 人週）", sched_txt)
                    self.assertEqual(gaps_txt, f"{exp_c} 班（{exp_r} 筆）")
                else:
                    self.assertIn("週差額：0 班", badge_txt)
                    self.assertIn("週差額：0 班", sched_txt)
                    self.assertEqual(gaps_txt, "0 班")
            finally:
                win_pw.close()

            # P1-3: Diagnostic mode with 6 open available days (> rem_mwd=5) enforces >= 5 worked days & stays feasible,
            # and external load leaving rem_cap_wk=1 stays feasible in both formal and diagnostic.
            st_p13 = TestWeekly12SpecAcceptance._build_complete_sun_sat_state(
                ["2027-01-03"], ["Aria"], clinics_per_day=3, desired_staff=1, min_staff=1
            )
            set_week_locked(st_p13, "2027-01-03", True)
            res_p13_diag = solve_schedule(
                st_p13, time_limit_sec=6.0, solve_mode="diagnostic", target_week_keys=["2027-01-03"]
            )
            self.assertTrue(res_p13_diag.has_incumbent)
            worked_dates_p13 = {
                s["date"] for s in res_p13_diag.assistant_stats["Aria"].shifts if s.get("task_type") == "clinic"
            }
            self.assertEqual(len(worked_dates_p13), 5)

            st_ext_dec = AppState(
                year=2026,
                month=12,
                doctor_rules=st_p13.doctor_rules,
                assistants={"Aria": Assistant(name="Aria", qualified_doctors=["K", "C", "N", "I", "P"], is_independent=True, weekly_target_clinics=12)},
            )
            ext_slots_11 = [
                ("2026-12-28", "AM", "K", "09:00", "12:00"),
                ("2026-12-28", "PM", "I", "14:00", "16:30"),
                ("2026-12-28", "EVE", "C", "18:00", "21:00"),
                ("2026-12-29", "AM", "K", "09:00", "12:00"),
                ("2026-12-29", "PM", "I", "14:00", "16:30"),
                ("2026-12-30", "AM", "K", "09:00", "12:00"),
                ("2026-12-30", "PM", "I", "14:00", "16:30"),
                ("2026-12-31", "AM", "K", "09:00", "12:00"),
                ("2026-12-31", "PM", "I", "14:00", "16:30"),
            ]
            ext_asgn = {}
            for d_s, per, doc, s_t, e_t in ext_slots_11:
                c_ext = add_clinic_session(st_ext_dec, d_s, per, doc, s_t, e_t)
                ext_asgn[c_ext.id] = ["Aria"]
            st_ext_dec.last_result = {"clinic_assignments": ext_asgn, "role_assignments": {}}

            st_ext_jan = AppState(
                year=2027,
                month=1,
                pending_dates=[],
                holiday_dates={"2027-01-01": "元旦"},
                doctor_rules={
                    "K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1),
                },
                assistants={
                    "Aria": Assistant(
                        name="Aria",
                        qualified_doctors=["K"],
                        is_independent=True,
                        weekly_target_clinics=12,
                        scheduled_off_dates=["2027-01-01"],
                    )
                },
            )
            for ck in list(st_ext_jan.counting_rules.keys()):
                if ck.endswith("_confirmed"):
                    st_ext_jan.counting_rules[ck] = True
            for closed_d in ("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"):
                confirm_date_closed(st_ext_jan, closed_d, True)
            add_clinic_session(st_ext_jan, "2027-01-02", "AM", "K", "09:00", "12:00")
            set_week_locked(st_ext_jan, "2026-12-27", True)
            for md_name in ("formal", "diagnostic"):
                r_ext1 = solve_schedule(
                    st_ext_jan,
                    time_limit_sec=6.0,
                    solve_mode=md_name,
                    target_week_keys=["2026-12-27"],
                    adjacent_states=[st_ext_dec],
                )
                self.assertTrue(r_ext1.has_incumbent, f"{md_name}: {r_ext1.status_label}")
                self.assertEqual(r_ext1.clinic_assignments.get("2027-01-02_AM_K"), ["Aria"])
                if md_name == "formal":
                    self.assertTrue(r_ext1.formal_passed, r_ext1.formal_status_message)


class TestGuidedPortalFork(unittest.TestCase):
    def test_guided_portal_role_flow_special_leave_priority_partial_lock_and_leader_overview(self):
        import datetime as dt
        import sys
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            is_assistant_cycle_locked,
            load_state,
            save_state,
            state_path_for_month,
        )
        from dental_scheduler.qt_ui.guided_portal import (
            GuidedPortalWindow,
            PAGE_ASSISTANT,
            PAGE_HOME,
            PAGE_PICKER,
            _PinPromptDialog,
        )
        from dental_scheduler.qt_ui.theme import build_app_stylesheet

        app = QtWidgets.QApplication.instance()
        if app is None:
            app = QtWidgets.QApplication(sys.argv[:1])
        app.setStyle("Fusion")
        app.setStyleSheet(build_app_stylesheet(1.0))

        with tempfile.TemporaryDirectory() as tmpdir:
            state_dir = Path(tmpdir)
            st_init = create_demo_state()
            aria_init = st_init.assistants["Aria"]
            aria_init.scheduled_off_dates.clear()
            aria_init.annual_leave_dates.clear()
            st_init.assistant_cycle_locks.pop("Aria", None)
            state_file = state_path_for_month(state_dir, st_init.year, st_init.month)
            save_state(st_init, str(state_file))

            portal = GuidedPortalWindow(state_dir=state_dir, show_popups=False)
            mw = None
            try:
                portal.show()
                app.processEvents()

                # 1) Home page: btn_role_assistant strictly above btn_role_leader
                self.assertEqual(portal.stack.currentIndex(), PAGE_HOME)
                self.assertTrue(portal.btn_role_assistant.isVisible())
                self.assertTrue(portal.btn_role_leader.isVisible())
                self.assertLess(portal.btn_role_assistant.y(), portal.btn_role_leader.y())

                # 2) Clicking 助理專用 opens picker; selecting Aria opens Aria-only 4-week calendar
                portal.btn_role_assistant.click()
                app.processEvents()
                self.assertEqual(portal.stack.currentIndex(), PAGE_PICKER)
                self.assertIn("Aria", portal._picker_buttons)

                def _enter_aria_pin() -> None:
                    for w in app.topLevelWidgets():
                        if isinstance(w, _PinPromptDialog) and w.isVisible():
                            w.pin_edit.setText("0000")
                            w.try_accept()
                            return
                    QtCore.QTimer.singleShot(50, _enter_aria_pin)

                QtCore.QTimer.singleShot(50, _enter_aria_pin)
                portal._picker_buttons["Aria"].click()
                app.processEvents()
                self.assertEqual(portal.stack.currentIndex(), PAGE_ASSISTANT)
                self.assertIn("Aria", portal.asst_header_lbl.text())
                self.assertEqual(len(portal._cal_cells), 28)
                self.assertEqual(len(portal.page_assistant.findChildren(QtWidgets.QComboBox)), 0)
                other_names = [n for n in st_init.assistants.keys() if n != "Aria"]
                page2_btn_texts = [b.text() for b in portal.page_assistant.findChildren(QtWidgets.QPushButton)]
                for other_n in other_names:
                    self.assertFalse(any(other_n in t for t in page2_btn_texts), f"Unexpected {other_n} on Page 2")

                # 3) Purple 排休 toggle & red 特休 toggle match v1.3 rules (max 2 排休/week with overwork warning, Sunday rejected)
                self.assertEqual(dt.date(2027, 1, 3).weekday(), 6)  # Sunday
                self.assertFalse(portal.click_date("2027-01-03"))
                portal.set_click_mode("annual_leave")
                self.assertFalse(portal.click_date("2027-01-03"))

                portal.set_click_mode("scheduled_off")
                self.assertTrue(portal.click_date("2027-01-04"))
                self.assertIn("2027-01-04", portal.state.assistants["Aria"].scheduled_off_dates)
                self.assertFalse(portal.overwork_warning_label.isVisible())
                # Same Sun-Sat week: selecting 2nd 排休 (2027-01-05) keeps BOTH and shows big red overwork warning
                self.assertTrue(portal.click_date("2027-01-05"))
                app.processEvents()
                self.assertIn("2027-01-04", portal.state.assistants["Aria"].scheduled_off_dates)
                self.assertIn("2027-01-05", portal.state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(portal.overwork_warning_label.isVisible())
                warn_txt = portal.overwork_warning_label.text()
                self.assertIn("警告", warn_txt)
                self.assertIn("連續12診", warn_txt)
                self.assertIn("過勞", warn_txt)
                # 3rd 排休 in same week (2027-01-06) replaces earliest (2027-01-04), keeping max 2
                self.assertTrue(portal.click_date("2027-01-06"))
                app.processEvents()
                self.assertNotIn("2027-01-04", portal.state.assistants["Aria"].scheduled_off_dates)
                self.assertIn("2027-01-05", portal.state.assistants["Aria"].scheduled_off_dates)
                self.assertIn("2027-01-06", portal.state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(portal.overwork_warning_label.isVisible())

                # 4) 特休優先: clicking 2027-01-05 in red 特休 mode cancels 排休, sets 特休, hides overwork warning, shows reminder
                portal.set_click_mode("annual_leave")
                self.assertTrue(portal.click_date("2027-01-05"))
                app.processEvents()
                aria_st = portal.state.assistants["Aria"]
                self.assertNotIn("2027-01-05", aria_st.scheduled_off_dates)
                self.assertIn("2027-01-05", aria_st.annual_leave_dates)
                self.assertFalse(portal.overwork_warning_label.isVisible())
                self.assertTrue(portal.reminder_banner.isVisible())
                self.assertIn("特休優先", portal.reminder_banner.text())

                # Clicking 2027-01-05 in purple 排休 mode does NOT overwrite red 特休
                portal.set_click_mode("scheduled_off")
                self.assertFalse(portal.click_date("2027-01-05"))
                self.assertIn("2027-01-05", aria_st.annual_leave_dates)
                self.assertNotIn("2027-01-05", aria_st.scheduled_off_dates)

                # 5) Partial submit & lock: 2/4 排休 + 1 特休 -> submit_and_lock(confirm_partial=True)
                self.assertTrue(portal.click_date("2027-01-12"))
                self.assertTrue(portal.click_date("2027-01-19"))
                self.assertTrue(portal.submit_and_lock(confirm_partial=True))
                app.processEvents()
                self.assertEqual(portal.stack.currentIndex(), PAGE_HOME)

                disk_state = load_state(str(state_file))
                self.assertTrue(is_assistant_cycle_locked(disk_state, "Aria", 1))
                self.assertEqual(
                    sorted(d for d in disk_state.assistants["Aria"].scheduled_off_dates if "2026-12-27" <= d <= "2027-01-23"),
                    ["2027-01-06", "2027-01-12", "2027-01-19"],
                )
                self.assertEqual(
                    sorted(d for d in disk_state.assistants["Aria"].annual_leave_dates if "2026-12-27" <= d <= "2027-01-23"),
                    ["2027-01-05"],
                )
                # Re-opening locked assistant blocks subsequent 排休 and 特休 clicks
                portal.open_assistant("Aria")
                app.processEvents()
                portal.set_click_mode("scheduled_off")
                self.assertFalse(portal.click_date("2027-01-06"))
                portal.set_click_mode("annual_leave")
                self.assertFalse(portal.click_date("2027-01-06"))

                # 6) Leader view 一目瞭然: open_leader_mode reloads from disk, shows Aria locked 2/4 + 1, can unlock
                mw = portal.open_leader_mode()
                app.processEvents()
                cal = mw.calendar_tab
                mw.tabs.setCurrentWidget(cal)
                cal.set_calendar_mode("assistant")
                app.processEvents()

                self.assertTrue(bool(cal._assistant_status_chips["Aria"].property("cycle_locked")))
                self.assertTrue(cal._unlocked_chip_row_widget.isVisible())
                self.assertFalse(cal._locked_chip_row_widget.isVisible())
                self.assertIn("color:#94A3B8", cal._assistant_status_chips["Aria"].styleSheet())
                tbl = cal.team_leave_overview_table
                aria_row = next(
                    (r for r in range(tbl.rowCount()) if tbl.item(r, 0) and tbl.item(r, 0).text() == "Aria"),
                    None,
                )
                self.assertIsNotNone(aria_row)
                self.assertEqual(aria_row, tbl.rowCount() - 1)  # Locked Aria is sorted below unlocked assistants
                self.assertIn("已鎖定", tbl.item(aria_row, 1).text())
                self.assertIn("3/4", tbl.item(aria_row, 2).text())
                self.assertIn("1", tbl.item(aria_row, 3).text())

                # Leader unlocks Aria cleanly -> Aria moves back up to unlocked rows
                cal.select_assistant("Aria")
                app.processEvents()
                cal.btn_lock_week.click()
                app.processEvents()
                self.assertFalse(is_assistant_cycle_locked(mw.state, "Aria", 1))
                self.assertFalse(bool(cal._assistant_status_chips["Aria"].property("cycle_locked")))
                aria_row_after = next(
                    (r for r in range(tbl.rowCount()) if tbl.item(r, 0) and tbl.item(r, 0).text() == "Aria"),
                    None,
                )
                self.assertIsNotNone(aria_row_after)
                self.assertLess(aria_row_after, aria_row)
                self.assertIn("未鎖定", tbl.item(aria_row_after, 1).text())
            finally:
                if mw is not None:
                    mw.close()
                    mw.deleteLater()
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_startup_syncs_scheduling_assistant_roster_add_remove_and_trainee(self):
        import os
        import sys
        import time
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            Assistant,
            create_demo_state,
            create_month_state_from_template,
            load_state,
            save_state,
            set_assistant_scheduled_off,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow, PAGE_HOME

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            set_assistant_scheduled_off(st_jan.assistants["Aria"], "2027-01-12", True)
            p_jan = root / "state.json"
            save_state(st_jan, str(p_jan))

            st_feb = create_month_state_from_template(st_jan, 2027, 2, copy_weekday_pattern=False)
            st_feb.assistants["Kelly"] = Assistant(name="Kelly", active=True, archived=False, is_trainee=False)
            st_feb.assistants["Intern"] = Assistant(name="Intern", active=True, archived=False, is_trainee=True)
            st_feb.assistants["Tina"].active = False
            st_feb.assistants["Zoey"].archived = True
            p_feb = root / "state_2027_02.json"
            save_state(st_feb, str(p_feb))
            # Ensure Feb state has strictly newer mtime than Jan state
            now_ns = time.time_ns() + 2_000_000_000
            os.utime(p_feb, ns=(now_ns, now_ns))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                app.processEvents()
                # Immediately synced on startup
                self.assertIn("Kelly", portal._picker_buttons)
                self.assertNotIn("Tina", portal._picker_buttons)
                self.assertNotIn("Zoey", portal._picker_buttons)
                self.assertNotIn("Intern", portal._picker_buttons)

                # Non-scheduling assistants cannot be opened
                portal.open_assistant("Tina")
                self.assertEqual(portal.stack.currentIndex(), PAGE_HOME)
                portal.open_assistant("Intern")
                self.assertEqual(portal.stack.currentIndex(), PAGE_HOME)

                # Existing leave data for Aria preserved losslessly
                reloaded_jan = load_state(str(p_jan))
                self.assertIn("Kelly", reloaded_jan.assistants)
                self.assertIn("2027-01-12", reloaded_jan.assistants["Aria"].scheduled_off_dates)
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_pin_authentication_for_assistants_4_digit_and_leader_6_digit(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            DEFAULT_ASSISTANT_PIN,
            DEFAULT_LEADER_PIN,
            compute_state_fingerprint,
            create_demo_state,
            save_state,
            validate_pin,
            verify_assistant_pin,
            verify_leader_pin,
        )
        from dental_scheduler.qt_ui.guided_portal import (
            GuidedPortalWindow,
            PAGE_ASSISTANT,
            PAGE_HOME,
            PAGE_PICKER,
            _PinPromptDialog,
        )

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            for a in st.assistants.values():
                self.assertEqual(a.pin, DEFAULT_ASSISTANT_PIN)
            self.assertEqual(st.leader_pin, DEFAULT_LEADER_PIN)

            fp_before = compute_state_fingerprint(st)
            st.assistants["Aria"].pin = "2468"
            st.leader_pin = "13579024"
            self.assertEqual(compute_state_fingerprint(st), fp_before)

            with self.assertRaises(ValueError):
                validate_pin("12a4", 4, "pin")
            with self.assertRaises(ValueError):
                validate_pin("000", 4, "pin")
            with self.assertRaises(ValueError):
                validate_pin("000000", 8, "leader_pin")

            save_state(st, str(root / "state.json"))
            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            mw = None
            try:
                portal.open_assistant_picker()
                app.processEvents()

                # Assistant wrong PINs rejected, stays on picker
                self.assertFalse(portal.verify_and_open_assistant("Aria", "0000"))
                self.assertFalse(portal.verify_and_open_assistant("Aria", "123"))
                self.assertEqual(portal.stack.currentIndex(), PAGE_PICKER)

                # Correct custom 4-digit PIN opens Aria's calendar
                self.assertTrue(portal.verify_and_open_assistant("Aria", "2468"))
                self.assertEqual(portal.stack.currentIndex(), PAGE_ASSISTANT)

                # Other assistant still defaults to "0000"
                portal.open_assistant_picker()
                self.assertFalse(portal.verify_and_open_assistant("Emily", "9999"))
                self.assertTrue(portal.verify_and_open_assistant("Emily", "0000"))
                self.assertEqual(portal.stack.currentIndex(), PAGE_ASSISTANT)

                # PinPromptDialog rejects wrong PIN with error label and accepts right PIN
                dlg = _PinPromptDialog(
                    portal,
                    title="Aria 身份驗證",
                    subtitle="測試密碼視窗",
                    expected_len=4,
                    verify_fn=lambda p: verify_assistant_pin(portal.state, "Aria", p),
                )
                dlg.pin_edit.setText("0000")
                self.assertFalse(dlg.try_accept())
                self.assertFalse(dlg.err_lbl.isHidden())
                self.assertEqual(dlg.pin_edit.text(), "")
                dlg.pin_edit.setText("2468")
                self.assertTrue(dlg.try_accept())
                dlg.close()

                # Leader wrong 8-digit PIN rejected, custom 8-digit PIN opens MainWindow
                portal.open_home()
                self.assertIsNone(portal.verify_and_open_leader("00000000"))
                self.assertIsNone(portal.verify_and_open_leader("0000"))
                self.assertEqual(portal.stack.currentIndex(), PAGE_HOME)

                mw = portal.verify_and_open_leader("13579024")
                self.assertIsNotNone(mw)
                self.assertTrue(verify_leader_pin(mw.state, "13579024"))
            finally:
                if mw is not None:
                    mw.close()
                    mw.deleteLater()
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round1_audit_regressions_corrupt_guard_authority_privacy_keyboard_responsive_and_overview(self):
        import os
        import sys
        import time
        from PySide6 import QtCore, QtGui, QtTest, QtWidgets
        from dental_scheduler.models import (
            Assistant,
            apply_roster_and_credentials_to_state,
            create_demo_state,
            is_assistant_cycle_locked,
            load_roster_authority,
            save_roster_authority,
            save_state,
            set_assistant_annual_leave,
            set_assistant_cycle_locked,
            set_assistant_scheduled_off,
            set_week_locked,
            weeks_in_cycle,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])

        # 1) Finding 1: Corrupt state file is preserved and writes are blocked
        with tempfile.TemporaryDirectory() as tmp1:
            r1 = Path(tmp1)
            corrupt_path = r1 / "state.json"
            corrupt_bytes = "{broken json"
            corrupt_path.write_text(corrupt_bytes, encoding="utf-8")
            p1 = GuidedPortalWindow(state_dir=r1, show_popups=False)
            try:
                self.assertIsNotNone(p1._corrupt_file_guard)
                self.assertEqual(corrupt_path.read_text(encoding="utf-8"), corrupt_bytes)
                self.assertFalse(p1._save_current_state())
                self.assertFalse(p1.click_date("2027-01-04"))
                self.assertFalse(p1.submit_and_lock(confirm_partial=True))
                self.assertEqual(corrupt_path.read_text(encoding="utf-8"), corrupt_bytes)
            finally:
                p1.close()
                p1.deleteLater()
                app.processEvents()

        # 2) Finding 2 & 3: Roster removal archives while preserving leave & pruning orphan locks;
        #    expanding eligibility preserves previous individual locks & clears team weekly_off_locks.
        st_sync = create_demo_state()
        set_assistant_scheduled_off(st_sync.assistants["Aria"], "2027-01-04", True)
        set_assistant_annual_leave(st_sync.assistants["Aria"], "2027-01-05", True)
        for a in [x for x in st_sync.active_assistants() if not getattr(x, "is_trainee", False)]:
            set_assistant_cycle_locked(st_sync, a.name, 1, True)
        for wk in weeks_in_cycle(1):
            set_week_locked(st_sync, wk, True)
        st_sync.assistant_cycle_locks["GhostUser"] = [1]

        src_assts = {k: v for k, v in st_sync.assistants.items() if k != "Aria"}
        src_assts["Kelly"] = Assistant(name="Kelly", active=True, archived=False, is_trainee=False)
        apply_roster_and_credentials_to_state(st_sync, leader_pin=st_sync.leader_pin, src_assistants=src_assts)

        self.assertIn("Aria", st_sync.assistants)
        self.assertTrue(st_sync.assistants["Aria"].archived)
        self.assertFalse(st_sync.assistants["Aria"].active)
        self.assertIn("2027-01-04", st_sync.assistants["Aria"].scheduled_off_dates)
        self.assertIn("2027-01-05", st_sync.assistants["Aria"].annual_leave_dates)
        self.assertNotIn("GhostUser", st_sync.assistant_cycle_locks)
        self.assertFalse(is_assistant_cycle_locked(st_sync, "Kelly", 1))
        self.assertTrue(is_assistant_cycle_locked(st_sync, "Emily", 1))

        # 3) Finding 4 & 5: Authoritative shared record overrides older-month saves and finalized startup PINs
        with tempfile.TemporaryDirectory() as tmp2:
            r2 = Path(tmp2)
            st_fin = create_demo_state()
            st_fin.finalized = True
            save_state(st_fin, str(r2 / "state.json"))

            st_auth = create_demo_state()
            st_auth.assistants["Aria"].pin = "2468"
            st_auth.leader_pin = "13579024"
            save_roster_authority(r2, st_auth)
            self.assertIsNotNone(load_roster_authority(r2))

            # Save an older month with default PINs; must NOT roll back portal_authority.json
            st_old = create_demo_state()
            p_old = r2 / "state_2027_01.json"
            save_state(st_old, str(p_old))
            now_ns = time.time_ns() + 3_000_000_000
            os.utime(p_old, ns=(now_ns, now_ns))

            p2 = GuidedPortalWindow(state_dir=r2, show_popups=False)
            try:
                # Superseded PINs rejected even though state.json is finalized
                self.assertFalse(p2._verify_assistant_credential("Aria", "0000"))
                self.assertTrue(p2._verify_assistant_credential("Aria", "2468"))
                self.assertFalse(p2._verify_leader_credential("00000000"))
                self.assertTrue(p2._verify_leader_credential("13579024"))
            finally:
                p2.close()
                p2.deleteLater()
                app.processEvents()

        # 4) Finding 6, 7, 8, 9, 10, 11: Picker privacy, keyboard cell editing, responsive width,
        #    SettingsTab PIN masking, CalendarTab tooltips/scroll, MainWindow back-to-portal save guard.
        with tempfile.TemporaryDirectory() as tmp3:
            r3 = Path(tmp3)
            st3 = create_demo_state()
            set_assistant_scheduled_off(st3.assistants["Emily"], "2027-01-04", True)
            set_assistant_annual_leave(st3.assistants["Emily"], "2027-01-05", True)
            save_state(st3, str(r3 / "state.json"))

            p3 = GuidedPortalWindow(state_dir=r3, show_popups=False)
            mw3 = None
            try:
                p3.show()
                p3.open_assistant_picker()
                app.processEvents()

                # Finding 6: Picker buttons do NOT leak leave counts or lock state
                emily_btn_txt = p3._picker_buttons["Emily"].text()
                self.assertIn("Emily", emily_btn_txt)
                self.assertNotIn("排休", emily_btn_txt)
                self.assertNotIn("特休", emily_btn_txt)
                self.assertNotIn("已鎖定", emily_btn_txt)
                self.assertNotIn("未鎖定", emily_btn_txt)

                # Finding 7: Keyboard Space toggles leave & arrow navigates
                p3.open_assistant("Aria")
                p3.raise_()
                p3.activateWindow()
                app.processEvents()
                cell_mon = p3._cal_cells["2027-01-04"]
                self.assertEqual(cell_mon.focusPolicy(), QtCore.Qt.FocusPolicy.StrongFocus)
                self.assertIn("2027-01-04", cell_mon.accessibleName())
                cell_mon.setFocus()
                app.processEvents()
                QtTest.QTest.keyClick(cell_mon, QtCore.Qt.Key.Key_Space)
                app.processEvents()
                self.assertIn("2027-01-04", p3.state.assistants["Aria"].scheduled_off_dates)
                QtTest.QTest.keyClick(cell_mon, QtCore.Qt.Key.Key_Right)
                app.processEvents()
                self.assertTrue(p3._cal_cells["2027-01-05"].hasFocus())

                # Finding 9: Portal can resize below 960px without forcing 1080px width
                p3.resize(900, 650)
                app.processEvents()
                self.assertLessEqual(p3.width(), 950)
                self.assertEqual(
                    p3._asst_body_layout.direction(),
                    QtWidgets.QBoxLayout.Direction.TopToBottom,
                )

                # Finding 8, 10, 11 in MainWindow
                back_called = {"count": 0}
                mw3 = MainWindow(
                    state_dir=r3,
                    auto_solve_on_empty=False,
                    show_error_popup=False,
                    on_back_to_portal=lambda: back_called.__setitem__("count", back_called["count"] + 1),
                )
                mw3.show()
                app.processEvents()

                # Finding 10: CalendarTab overview table has tooltips and Interactive horizontal scrolling
                cal3 = mw3.calendar_tab
                cal3.set_calendar_mode("assistant")
                app.processEvents()
                tbl = cal3.team_leave_overview_table
                self.assertEqual(
                    tbl.horizontalHeader().sectionResizeMode(2),
                    QtWidgets.QHeaderView.ResizeMode.Interactive,
                )
                self.assertTrue(bool(tbl.item(0, 2).toolTip()))

                # Finding 8: SettingsTab PIN dialogs mask PINs with EchoMode.Password
                seen_echo = {}

                def _inspect_leader_pin_dlg() -> None:
                    for w in app.topLevelWidgets():
                        if isinstance(w, QtWidgets.QDialog) and w.isVisible():
                            eds = w.findChildren(QtWidgets.QLineEdit)
                            if eds:
                                seen_echo["leader"] = eds[0].echoMode()
                            w.reject()
                            return

                QtCore.QTimer.singleShot(50, _inspect_leader_pin_dlg)
                mw3.settings_tab._open_leader_pin_dialog()
                self.assertEqual(seen_echo.get("leader"), QtWidgets.QLineEdit.EchoMode.Password)

                # Finding 11: _handle_back_to_portal blocks callback when save fails
                mw3._corrupt_file_guard = mw3._current_state_path()
                mw3._handle_back_to_portal()
                self.assertEqual(back_called["count"], 0)
            finally:
                if mw3 is not None:
                    mw3.close()
                    mw3.deleteLater()
                p3.close()
                p3.deleteLater()
                app.processEvents()

    def test_picker_shows_bottom_color_legend_and_gray_vs_black_names(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import create_demo_state, save_state, set_assistant_cycle_locked
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            st.assistant_cycle_locks.clear()
            save_state(st, str(root / "state.json"))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.show()
                portal.open_assistant_picker()
                app.processEvents()

                legend_txt = portal.picker_color_legend_lbl.text()
                self.assertTrue(portal.picker_color_legend_lbl.isVisible())
                self.assertIn("黑色", legend_txt)
                self.assertIn("未選擇排休", legend_txt)
                self.assertIn("灰色", legend_txt)
                self.assertIn("已完成選擇", legend_txt)
                self.assertGreater(portal.picker_legend_box.y(), portal.picker_scroll.y())

                self.assertFalse(bool(portal._picker_buttons["Aria"].property("off_completed")))
                self.assertIn("#111827", portal._picker_buttons["Aria"].styleSheet())
                self.assertFalse(bool(portal._picker_buttons["Emily"].property("off_completed")))
                self.assertIn("#111827", portal._picker_buttons["Emily"].styleSheet())

                # Lock Aria for active cycle -> Aria turns gray (#94A3B8), Emily stays black (#111827)
                c_idx = int(portal._active_cycle)
                set_assistant_cycle_locked(st, "Aria", c_idx, True)
                save_state(st, str(root / "state.json"))
                portal.open_assistant_picker()
                app.processEvents()

                self.assertTrue(bool(portal._picker_buttons["Aria"].property("off_completed")))
                self.assertIn("#94A3B8", portal._picker_buttons["Aria"].styleSheet())
                self.assertFalse(bool(portal._picker_buttons["Emily"].property("off_completed")))
                self.assertIn("#111827", portal._picker_buttons["Emily"].styleSheet())

                # Switching cycle combo to an unlocked cycle reverts Aria back to black
                target_combo_idx = None
                for i in range(portal.picker_cycle_cb.count()):
                    if portal.picker_cycle_cb.itemData(i) != c_idx:
                        target_combo_idx = i
                        break
                self.assertIsNotNone(target_combo_idx)
                portal.picker_cycle_cb.setCurrentIndex(target_combo_idx)
                app.processEvents()
                self.assertFalse(bool(portal._picker_buttons["Aria"].property("off_completed")))
                self.assertIn("#111827", portal._picker_buttons["Aria"].styleSheet())
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round2_audit_regressions_authority_patch_team_lock_toggle_finalized_io_and_800px(self):
        import sys
        from unittest import mock
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            Assistant,
            create_demo_state,
            create_month_state_from_template,
            is_assistant_cycle_locked,
            is_week_locked,
            load_roster_authority,
            load_state,
            save_roster_authority,
            save_state,
            set_week_locked,
            weeks_in_cycle,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow, PAGE_ASSISTANT, PAGE_HOME, PAGE_PICKER
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])

        # 1 & 2 & 3) Authority patch on older month does not rollback newer credentials/roster,
        # Settings Add/Reactivate breaks team locks, and _toggle_selected_asst persists to authority.
        with tempfile.TemporaryDirectory() as tmp1:
            r1 = Path(tmp1)
            st_jan = create_demo_state()
            for wk in weeks_in_cycle(1):
                set_week_locked(st_jan, wk, True)
            save_state(st_jan, str(r1 / "state.json"))

            st_feb = create_month_state_from_template(st_jan, 2027, 2, copy_weekday_pattern=False)
            st_feb.leader_pin = "65432109"
            st_feb.assistants["Emily"].pin = "7777"
            save_state(st_feb, str(r1 / "state_2027_02.json"))
            save_roster_authority(r1, st_feb)

            mw = MainWindow(state_dir=r1, auto_solve_on_empty=False, show_error_popup=False)
            try:
                mw.settings_tab.refresh()
                # Toggle Tina inactive via _toggle_selected_asst -> persisted in portal_authority.json
                tina_row = None
                for row in range(mw.settings_tab.asst_table.rowCount()):
                    if mw.settings_tab.asst_table.item(row, 0).text() == "Tina":
                        tina_row = row
                        break
                self.assertIsNotNone(tina_row)
                mw.settings_tab.asst_table.selectRow(tina_row)
                mw.settings_tab._toggle_selected_asst()
                auth_after_toggle = load_roster_authority(r1)
                self.assertFalse(auth_after_toggle["assistants"]["Tina"].active)
                self.assertEqual(auth_after_toggle["leader_pin"], "65432109")
                self.assertEqual(auth_after_toggle["assistants"]["Emily"].pin, "7777")

                # Add Kelly directly via SettingsTab commit helper on team-locked month -> team locks break
                prev_el = mw.settings_tab._scheduling_eligible_names(mw.state)
                mw.state.assistants["Kelly"] = Assistant(name="Kelly", active=True, archived=False, is_trainee=False)
                mw.settings_tab._commit_assistant_mutation(mw.state, prev_el, ["Kelly"])
                self.assertFalse(is_assistant_cycle_locked(mw.state, "Kelly", 1))
                self.assertTrue(is_assistant_cycle_locked(mw.state, "Aria", 1))
                self.assertFalse(any(is_week_locked(mw.state, wk) for wk in weeks_in_cycle(1)))
                auth_after_add = load_roster_authority(r1)
                self.assertIn("Kelly", auth_after_add["assistants"])
                self.assertEqual(auth_after_add["leader_pin"], "65432109")
                self.assertEqual(auth_after_add["assistants"]["Emily"].pin, "7777")
            finally:
                mw.close()
                mw.deleteLater()
                app.processEvents()

        # 4) Assistant absent from authority cannot authenticate with stale finalized-month PIN
        with tempfile.TemporaryDirectory() as tmp2:
            r2 = Path(tmp2)
            st_fin = create_demo_state()
            st_fin.finalized = True
            save_state(st_fin, str(r2 / "state.json"))

            st_auth = create_demo_state()
            st_auth.assistants.pop("Aria", None)
            save_roster_authority(r2, st_auth)

            p2 = GuidedPortalWindow(state_dir=r2, show_popups=False)
            try:
                self.assertNotIn("Aria", [a.name for a in p2._scheduling_assistants()])
                self.assertFalse(p2._verify_assistant_credential("Aria", "0000"))
                self.assertFalse(p2.verify_and_open_assistant("Aria", "0000"))
            finally:
                p2.close()
                p2.deleteLater()
                app.processEvents()

        # 5 & 6) Portal save failure retains state & blocks navigation until retry succeeds; 800x600 fits
        with tempfile.TemporaryDirectory() as tmp3:
            r3 = Path(tmp3)
            st3 = create_demo_state()
            st3.assistant_cycle_locks.clear()
            save_state(st3, str(r3 / "state.json"))

            p3 = GuidedPortalWindow(state_dir=r3, show_popups=False)
            try:
                p3.show()
                for page_fn in (p3.open_home, p3.open_assistant_picker, lambda: p3.open_assistant("Aria")):
                    page_fn()
                    p3.resize(800, 600)
                    app.processEvents()
                    self.assertLessEqual(p3.width(), 800)
                    self.assertLessEqual(p3.height(), 600)

                p3.open_assistant("Aria")
                p3.resize(800, 600)
                app.processEvents()
                self.assertGreaterEqual(p3.cal_scroll.viewport().height(), 250)
                p3.resize(900, 650)
                app.processEvents()
                self.assertLessEqual(p3.width(), 900)
                self.assertLessEqual(p3.height(), 650)
                self.assertGreaterEqual(p3.cal_scroll.viewport().height(), 250)

                with mock.patch("dental_scheduler.qt_ui.guided_portal.save_state", side_effect=OSError("disk full")):
                    self.assertFalse(p3.click_date("2027-01-04"))
                    self.assertFalse(p3.click_date("2027-01-11"))
                    self.assertTrue(p3._dirty_unsaved)
                    ok_fail = p3.submit_and_lock(confirm_partial=True)
                self.assertFalse(ok_fail)
                self.assertTrue(p3._dirty_unsaved)
                self.assertEqual(p3.stack.currentIndex(), PAGE_ASSISTANT)
                self.assertTrue(p3.reminder_banner.isVisible())
                self.assertTrue(p3.btn_submit_lock.isEnabled())

                # Closing while dirty & disk failing is blocked by closeEvent
                with mock.patch("dental_scheduler.qt_ui.guided_portal.save_state", side_effect=OSError("disk full")):
                    closed = p3.close()
                self.assertFalse(closed)
                self.assertTrue(p3.isVisible())

                # Navigation that would discard unsaved changes is blocked
                p3.open_home()
                self.assertEqual(p3.stack.currentIndex(), PAGE_ASSISTANT)
                p3.open_assistant_picker()
                self.assertEqual(p3.stack.currentIndex(), PAGE_ASSISTANT)

                # Retry after disk recovers succeeds and returns to PAGE_HOME
                ok_retry = p3.submit_and_lock(confirm_partial=True)
                self.assertTrue(ok_retry)
                self.assertFalse(p3._dirty_unsaved)
                self.assertEqual(p3.stack.currentIndex(), PAGE_HOME)
                reloaded = load_state(str(r3 / "state.json"))
                self.assertTrue(is_assistant_cycle_locked(reloaded, "Aria", 1))
            finally:
                p3._dirty_unsaved = False
                p3.close()
                p3.deleteLater()
                app.processEvents()

        # Round 3 P1-1 & P2-5: New month init syncs authority & failed authority write rolls back live state
        with tempfile.TemporaryDirectory() as tmp4:
            r4 = Path(tmp4)
            st_jan = create_demo_state()
            save_state(st_jan, str(r4 / "state.json"))

            st_auth = create_demo_state()
            st_auth.leader_pin = "88888888"
            st_auth.assistants["Aria"].pin = "2468"
            st_auth.assistants["Aria"].qualified_doctors = ["K"]
            save_roster_authority(r4, st_auth)

            mw4 = MainWindow(state_dir=r4, auto_solve_on_empty=False, show_error_popup=False)
            try:
                st_feb_new = mw4._load_or_init_month(2027, 2)
                self.assertEqual(st_feb_new.leader_pin, "88888888")
                self.assertEqual(st_feb_new.assistants["Aria"].pin, "2468")
                self.assertEqual(st_feb_new.assistants["Aria"].qualified_doctors, ["K"])

                mw4.settings_tab.refresh()
                aria_row = next(
                    row
                    for row in range(mw4.settings_tab.asst_table.rowCount())
                    if mw4.settings_tab.asst_table.item(row, 0).text() == "Aria"
                )
                mw4.settings_tab.asst_table.selectRow(aria_row)
                was_active = mw4.state.assistants["Aria"].active
                with mock.patch("dental_scheduler.qt_ui.settings_tab.patch_roster_authority", side_effect=OSError("io fail")):
                    mw4.settings_tab._toggle_selected_asst()
                self.assertEqual(mw4.state.assistants["Aria"].active, was_active)
            finally:
                mw4.close()
                mw4.deleteLater()
                app.processEvents()

    def test_leader_unlocked_above_locked_and_round4_p2_fixes(self):
        import sys
        from unittest import mock
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.models import (
            apply_roster_and_credentials_to_state,
            create_demo_state,
            load_roster_authority,
            save_roster_authority,
            save_state,
            set_assistant_cycle_locked,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])

        # 1) Leader UI sorting: unlocked assistants above locked assistants (chips, table, combo)
        with tempfile.TemporaryDirectory() as tmp1:
            r1 = Path(tmp1)
            st = create_demo_state()
            st.assistant_cycle_locks.clear()
            set_assistant_cycle_locked(st, "Aria", 1, True)
            set_assistant_cycle_locked(st, "Emily", 1, True)
            save_state(st, str(r1 / "state.json"))

            mw = MainWindow(state_dir=r1, auto_solve_on_empty=False, show_error_popup=False)
            try:
                mw.show()
                cal = mw.calendar_tab
                mw.tabs.setCurrentWidget(cal)
                cal.set_calendar_mode("assistant")
                app.processEvents()

                self.assertTrue(cal._unlocked_chip_row_widget.isVisible())
                self.assertFalse(cal._locked_chip_row_widget.isVisible())
                self.assertIn("color:#94A3B8", cal._assistant_status_chips["Aria"].styleSheet())
                self.assertIn("color:#94A3B8", cal._assistant_status_chips["Emily"].styleSheet())
                self.assertIn("color:#0F172A", cal._assistant_status_chips["Mia"].styleSheet())

                tbl = cal.team_leave_overview_table
                unlocked_rows = [r for r in range(tbl.rowCount()) if "未鎖定" in tbl.item(r, 1).text()]
                locked_rows = [r for r in range(tbl.rowCount()) if "已鎖定" in tbl.item(r, 1).text()]
                self.assertTrue(unlocked_rows and locked_rows)
                self.assertLess(max(unlocked_rows), min(locked_rows))
                self.assertEqual({tbl.item(r, 0).text() for r in locked_rows}, {"Aria", "Emily"})

                combo_names = [cal.assistant_combo.itemData(i) for i in range(cal.assistant_combo.count())]
                first_locked_idx = min(combo_names.index("Aria"), combo_names.index("Emily"))
                for u_row in unlocked_rows:
                    u_name = tbl.item(u_row, 0).text()
                    self.assertLess(combo_names.index(u_name), first_locked_idx)
            finally:
                mw.close()
                mw.deleteLater()
                app.processEvents()

        # 2) Round 4 P2 fixes: preferred_doctors/pairings sync, inline periods authority, dialog retry after failure
        with tempfile.TemporaryDirectory() as tmp2:
            r2 = Path(tmp2)
            st2 = create_demo_state()
            save_state(st2, str(r2 / "state.json"))

            st_auth = create_demo_state()
            st_auth.assistants["Aria"].preferred_doctors = ["K"]
            st_auth.assistants["Aria"].preferred_pairings = ["Emily"]
            save_roster_authority(r2, st_auth)

            st_target = create_demo_state()
            apply_roster_and_credentials_to_state(
                st_target,
                leader_pin=st_auth.leader_pin,
                src_assistants=st_auth.assistants,
            )
            self.assertEqual(st_target.assistants["Aria"].preferred_doctors, ["K"])
            self.assertEqual(st_target.assistants["Aria"].preferred_pairings, ["Emily"])

            mw2 = MainWindow(state_dir=r2, auto_solve_on_empty=False, show_error_popup=False)
            try:
                mw2.settings_tab.refresh()
                cb_am, _cb_pm, _cb_eve = mw2.settings_tab._asst_period_checks["Aria"]
                cb_am.setChecked(False)

                # Inline save failure restores state and retains checkbox for retry
                with mock.patch("dental_scheduler.qt_ui.settings_tab.patch_roster_authority", side_effect=OSError("io fail")):
                    mw2.settings_tab.save_assistant_periods(show_popup=False)
                self.assertTrue(mw2.state.assistants["Aria"].can_morning)
                self.assertFalse(cb_am.isChecked())

                # Retry inline save succeeds and persists to authority
                mw2.settings_tab.save_assistant_periods(show_popup=False)
                self.assertFalse(mw2.state.assistants["Aria"].can_morning)
                auth_now = load_roster_authority(r2)
                self.assertFalse(auth_now["assistants"]["Aria"].can_morning)

                # Dialog retry after authority write failure still writes new PIN to live state & authority
                attempts = {"count": 0}
                orig_patch = __import__("dental_scheduler.models", fromlist=["patch_roster_authority"]).patch_roster_authority

                def _fail_once(*args, **kwargs):
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        raise OSError("io fail once")
                    return orig_patch(*args, **kwargs)

                def _drive_dialog() -> None:
                    for w in app.topLevelWidgets():
                        if isinstance(w, QtWidgets.QDialog) and w.isVisible():
                            eds = w.findChildren(QtWidgets.QLineEdit)
                            # Pin field is 2nd line edit (after name_ed)
                            eds[1].setText("4321")
                            ok_btn = next(b for b in w.findChildren(QtWidgets.QPushButton) if b.text() == "存檔")
                            ok_btn.click()  # fails first time -> dialog stays open
                            app.processEvents()
                            ok_btn.click()  # retries -> succeeds
                            return
                    QtCore.QTimer.singleShot(40, _drive_dialog)

                QtCore.QTimer.singleShot(40, _drive_dialog)
                with mock.patch("dental_scheduler.qt_ui.settings_tab.patch_roster_authority", side_effect=_fail_once):
                    mw2.settings_tab._open_asst_dialog(mw2.state.assistants["Aria"])
                self.assertEqual(attempts["count"], 2)
                self.assertEqual(mw2.state.assistants["Aria"].pin, "4321")
                self.assertEqual(load_roster_authority(r2)["assistants"]["Aria"].pin, "4321")
            finally:
                mw2.close()
                mw2.deleteLater()
                app.processEvents()

    def test_future_cycle_leave_persists_to_target_month_and_syncs_to_leader(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            is_assistant_cycle_locked,
            load_state,
            save_state,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            st_jan.assistant_cycle_locks.clear()
            save_state(st_jan, str(root / "state.json"))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            mw = None
            try:
                portal.show()
                portal.open_assistant_picker()
                app.processEvents()

                cycle2_idx = next(
                    i for i in range(portal.picker_cycle_cb.count())
                    if portal.picker_cycle_cb.itemData(i) == 2
                )
                portal.picker_cycle_cb.setCurrentIndex(cycle2_idx)
                app.processEvents()

                self.assertEqual(portal._active_cycle, 2)
                self.assertEqual((portal.state.year, portal.state.month), (2027, 2))
                self.assertTrue((root / "state_2027_02.json").exists())

                self.assertTrue(portal.verify_and_open_assistant("Aria", "0000"))
                app.processEvents()
                self.assertTrue(portal.click_date("2027-02-01"))
                self.assertTrue(portal.click_date("2027-02-08"))
                self.assertTrue(portal.submit_and_lock(confirm_partial=True))

                feb_saved = load_state(str(root / "state_2027_02.json"))
                self.assertIn("2027-02-01", feb_saved.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(is_assistant_cycle_locked(feb_saved, "Aria", 2))

                jan_saved = load_state(str(root / "state.json"))
                self.assertNotIn("2027-02-01", jan_saved.assistants["Aria"].scheduled_off_dates)
                self.assertFalse(is_assistant_cycle_locked(jan_saved, "Aria", 2))

                mw = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
                mw.state = mw._load_or_init_month(2027, 2)
                self.assertIn("2027-02-01", mw.state.assistants["Aria"].scheduled_off_dates)
                self.assertTrue(is_assistant_cycle_locked(mw.state, "Aria", 2))
            finally:
                if mw is not None:
                    mw.close()
                    mw.deleteLater()
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_malformed_portal_authority_does_not_abort_startup(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import create_demo_state, save_state
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            save_state(st, str(root / "state.json"))
            (root / "portal_authority.json").write_text("{broken", encoding="utf-8")

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                self.assertIsNotNone(portal._authority_load_error)
                self.assertTrue(any(a.name == "Aria" for a in portal._scheduling_assistants()))
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round6_leader_cycle_switches_month_authority_error_isolated_and_cycle11_templates(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            create_month_state_from_template,
            cycle_date_range,
            is_assistant_cycle_locked,
            load_default_assistant_leave_template,
            load_default_doctor_schedule_template,
            save_default_assistant_leave_template,
            save_default_doctor_schedule_template,
            save_state,
            set_assistant_scheduled_off,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])

        # 1) P1-1: Cycle 2 locked in portal -> Leader cycle switch to 2 switches month to 2027-02
        with tempfile.TemporaryDirectory() as tmp1:
            r1 = Path(tmp1)
            st1 = create_demo_state()
            st1.assistant_cycle_locks.clear()
            save_state(st1, str(r1 / "state.json"))

            portal = GuidedPortalWindow(state_dir=r1, show_popups=False)
            mw = None
            try:
                portal.open_assistant_picker()
                idx2 = next(i for i in range(portal.picker_cycle_cb.count()) if portal.picker_cycle_cb.itemData(i) == 2)
                portal.picker_cycle_cb.setCurrentIndex(idx2)
                portal.open_assistant("Aria")
                self.assertTrue(portal.click_date("2027-01-25"))
                self.assertTrue(portal.click_date("2027-02-01"))
                self.assertTrue(portal.submit_and_lock(confirm_partial=True))

                # Open Leader directly while portal is on Cycle 1 -> starts on Jan 2027,
                # then switching Leader calendar cycle selector to 2 switches to Feb 2027!
                mw = MainWindow(state_dir=r1, auto_solve_on_empty=False, show_error_popup=False)
                self.assertEqual((mw.current_year, mw.current_month), (2027, 1))
                mw.calendar_tab.select_cycle(2)
                app.processEvents()
                self.assertEqual((mw.current_year, mw.current_month), (2027, 2))
                self.assertTrue(is_assistant_cycle_locked(mw.state, "Aria", 2))
                self.assertIn("2027-01-25", mw.state.assistants["Aria"].scheduled_off_dates)
            finally:
                if mw is not None:
                    mw.close()
                    mw.deleteLater()
                portal.close()
                portal.deleteLater()
                app.processEvents()

        # 2) P1-2: Corrupt portal_authority.json does not flag healthy month corrupt or raise on init month
        with tempfile.TemporaryDirectory() as tmp2:
            r2 = Path(tmp2)
            st2 = create_demo_state()
            set_assistant_scheduled_off(st2.assistants["Aria"], "2027-01-12", True)
            save_state(st2, str(r2 / "state.json"))
            (r2 / "portal_authority.json").write_text("{broken", encoding="utf-8")

            mw2 = MainWindow(state_dir=r2, auto_solve_on_empty=False, show_error_popup=False)
            try:
                self.assertIsNone(mw2._corrupt_file_guard)
                self.assertIsNotNone(mw2._authority_load_error)
                self.assertIn("2027-01-12", mw2.state.assistants["Aria"].scheduled_off_dates)
                st_feb = mw2._load_or_init_month(2027, 2)
                self.assertEqual((st_feb.year, st_feb.month), (2027, 2))
            finally:
                mw2.close()
                mw2.deleteLater()
                app.processEvents()

        # 3) P2-3: Cycle 11 (2027-10-03..2027-10-30) receives saved doctor & leave templates
        with tempfile.TemporaryDirectory() as tmp3:
            r3 = Path(tmp3)
            st3 = create_demo_state()
            set_assistant_scheduled_off(st3.assistants["Aria"], "2027-01-04", True)
            save_state(st3, str(r3 / "state.json"))
            save_default_doctor_schedule_template(st3, r3, cycle_index=1)
            save_default_assistant_leave_template(st3, r3, cycle_index=1)

            st_oct = create_month_state_from_template(
                st3,
                2027,
                10,
                copy_weekday_pattern=True,
                default_template=load_default_doctor_schedule_template(r3),
                default_leave_template=load_default_assistant_leave_template(r3),
                target_cycle_index=11,
            )
            cs11, ce11 = cycle_date_range(11)
            c11_clinics = [c for c in st_oct.active_clinics() if cs11.isoformat() <= c.date <= ce11.isoformat()]
            c11_offs = [d for d in st_oct.assistants["Aria"].scheduled_off_dates if cs11.isoformat() <= d <= ce11.isoformat()]
            self.assertTrue(c11_clinics)
            self.assertTrue(c11_offs)

    def test_round7_leader_cycle2_edits_preserved_when_portal_creates_missing_feb_file(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            is_assistant_cycle_locked,
            is_assistant_week_no_off,
            is_week_locked,
            load_state,
            save_state,
            set_assistant_annual_leave,
            set_assistant_cycle_locked,
            set_assistant_scheduled_off,
            set_assistant_week_no_off,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            st_jan.assistant_cycle_locks.clear()
            save_state(st_jan, str(root / "state.json"))

            mw = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            portal = None
            try:
                mw.calendar_tab.select_cycle(2)
                app.processEvents()
                # state_2027_02.json does not exist yet -> MainWindow remains on Jan
                self.assertFalse((root / "state_2027_02.json").exists())
                self.assertEqual((mw.current_year, mw.current_month), (2027, 1))

                set_assistant_scheduled_off(mw.state.assistants["Aria"], "2027-02-04", True)
                set_assistant_annual_leave(mw.state.assistants["Aria"], "2027-02-02", True)
                set_assistant_week_no_off(mw.state, "Aria", "2027-02-07", True)
                set_assistant_cycle_locked(mw.state, "Aria", 2, True)
                mw.save_current_state()
                mw.close()
                mw.deleteLater()
                mw = None
                app.processEvents()

                portal = GuidedPortalWindow(state_dir=root, show_popups=False)
                portal.open_assistant_picker()
                idx2 = next(
                    i for i in range(portal.picker_cycle_cb.count())
                    if portal.picker_cycle_cb.itemData(i) == 2
                )
                portal.picker_cycle_cb.setCurrentIndex(idx2)
                app.processEvents()

                feb_path = root / "state_2027_02.json"
                self.assertTrue(feb_path.exists())
                feb_disk = load_state(str(feb_path))
                self.assertIn("2027-02-04", feb_disk.assistants["Aria"].scheduled_off_dates)
                self.assertIn("2027-02-02", feb_disk.assistants["Aria"].annual_leave_dates)
                self.assertTrue(is_assistant_week_no_off(feb_disk, "Aria", "2027-02-07"))
                self.assertTrue(is_assistant_cycle_locked(feb_disk, "Aria", 2))
                self.assertEqual(is_week_locked(feb_disk, "2027-02-07"), is_week_locked(load_state(str(root / "state.json")), "2027-02-07"))
            finally:
                if mw is not None:
                    mw.close()
                    mw.deleteLater()
                if portal is not None:
                    portal.close()
                    portal.deleteLater()
                app.processEvents()

    def test_round7_cycle11_templates_populated_and_saved_with_cycle10_last_result_and_roster_diff(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            Assistant,
            create_demo_state,
            create_month_state_from_template,
            cycle_date_range,
            load_state,
            save_default_assistant_leave_template,
            save_default_doctor_schedule_template,
            save_state,
            set_assistant_scheduled_off,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            set_assistant_scheduled_off(st_jan.assistants["Aria"], "2027-01-04", True)
            save_default_doctor_schedule_template(st_jan, root, cycle_index=1)
            save_default_assistant_leave_template(st_jan, root, cycle_index=1)

            # Create 2027-10 state WITHOUT Cycle 11 clinics/leaves, WITH Cycle 10 last_result
            st_oct = create_month_state_from_template(
                st_jan,
                2027,
                10,
                copy_weekday_pattern=False,
                default_template=None,
                default_leave_template=None,
                target_cycle_index=10,
            )
            st_oct.clinics = []
            st_oct.last_result = {"clinic_assignments": {"2027-09-06_AM_I": ["Aria"]}}
            save_state(st_oct, str(root / "state_2027_10.json"))

            # Update Jan state roster so _sync_roster_from_latest_saved returns roster_changed=True
            st_jan.assistants["NewHelper"] = Assistant(
                name="NewHelper",
                qualified_doctors=["I"],
                is_independent=True,
                weekly_target_clinics=8,
            )
            save_state(st_jan, str(root / "state.json"))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal._active_cycle = 10
                portal._reload_state()
                portal.open_assistant_picker()
                idx11 = next(
                    i for i in range(portal.picker_cycle_cb.count())
                    if portal.picker_cycle_cb.itemData(i) == 11
                )
                portal.picker_cycle_cb.setCurrentIndex(idx11)
                app.processEvents()

                cs11, ce11 = cycle_date_range(11)
                cs_iso, ce_iso = cs11.isoformat(), ce11.isoformat()

                # In-memory check
                self.assertIn("NewHelper", portal.state.assistants)
                self.assertTrue(any(cs_iso <= c.date <= ce_iso for c in portal.state.active_clinics()))
                self.assertTrue(any(cs_iso <= d <= ce_iso for d in portal.state.assistants["Aria"].scheduled_off_dates))

                # On-disk check (must be persisted even when roster_changed=True)
                oct_disk = load_state(str(root / "state_2027_10.json"))
                self.assertIn("NewHelper", oct_disk.assistants)
                self.assertTrue(any(cs_iso <= c.date <= ce_iso for c in oct_disk.active_clinics()))
                self.assertTrue(any(cs_iso <= d <= ce_iso for d in oct_disk.assistants["Aria"].scheduled_off_dates))
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round8_cycle2_data_recovered_from_jan_when_cycle3_visited_first(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            is_assistant_cycle_locked,
            is_assistant_week_no_off,
            load_state,
            save_state,
            set_assistant_annual_leave,
            set_assistant_cycle_locked,
            set_assistant_scheduled_off,
            set_assistant_week_no_off,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            st_jan.assistant_cycle_locks.clear()
            set_assistant_scheduled_off(st_jan.assistants["Aria"], "2027-02-04", True)
            set_assistant_annual_leave(st_jan.assistants["Aria"], "2027-02-02", True)
            set_assistant_week_no_off(st_jan, "Aria", "2027-02-07", True)
            set_assistant_cycle_locked(st_jan, "Aria", 2, True)
            st_jan.weekly_off_locks["2027-02-07"] = True
            save_state(st_jan, str(root / "state.json"))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.open_assistant_picker()

                def _select(cycle):
                    idx = next(
                        i for i in range(portal.picker_cycle_cb.count())
                        if portal.picker_cycle_cb.itemData(i) == cycle
                    )
                    portal.picker_cycle_cb.setCurrentIndex(idx)
                    app.processEvents()

                _select(3)
                self.assertTrue((root / "state_2027_03.json").exists())
                self.assertFalse((root / "state_2027_02.json").exists())
                _select(2)

                feb_path = root / "state_2027_02.json"
                self.assertTrue(feb_path.exists())
                feb_disk = load_state(str(feb_path))
                aria = feb_disk.assistants["Aria"]
                self.assertIn("2027-02-04", aria.scheduled_off_dates)
                self.assertIn("2027-02-02", aria.annual_leave_dates)
                self.assertTrue(is_assistant_week_no_off(feb_disk, "Aria", "2027-02-07"))
                self.assertTrue(is_assistant_cycle_locked(feb_disk, "Aria", 2))
                self.assertTrue(bool(feb_disk.weekly_off_locks.get("2027-02-07")))
                # Jan source must remain untouched
                jan_disk = load_state(str(root / "state.json"))
                self.assertIn("2027-02-04", jan_disk.assistants["Aria"].scheduled_off_dates)
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round8_cycle11_saved_cycle_result_keyed_by_first_week_skips_templates(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            create_month_state_from_template,
            cycle_date_range,
            load_state,
            save_default_assistant_leave_template,
            save_default_doctor_schedule_template,
            save_state,
            set_assistant_scheduled_off,
            weeks_in_cycle,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            set_assistant_scheduled_off(st_jan.assistants["Aria"], "2027-01-04", True)
            save_default_doctor_schedule_template(st_jan, root, cycle_index=1)
            save_default_assistant_leave_template(st_jan, root, cycle_index=1)
            save_state(st_jan, str(root / "state.json"))

            first_wk = weeks_in_cycle(11)[0]
            self.assertEqual(first_wk, "2027-10-03")
            st_oct = create_month_state_from_template(
                st_jan,
                2027,
                10,
                copy_weekday_pattern=False,
                default_template=None,
                default_leave_template=None,
                target_cycle_index=11,
            )
            st_oct.clinics = []
            for a in st_oct.assistants.values():
                a.scheduled_off_dates = []
                a.annual_leave_dates = []
            st_oct.assistant_cycle_locks.clear()
            st_oct.cycle_results = {first_wk: {"clinic_assignments": {"2027-10-04_AM_I": ["Aria"]}}}
            oct_path = root / "state_2027_10.json"
            save_state(st_oct, str(oct_path))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                self.assertFalse(portal._maybe_populate_cycle_from_templates(load_state(str(oct_path)), 11))
                portal._active_cycle = 11
                portal._reload_state()
                cs11, ce11 = cycle_date_range(11)
                cs_iso, ce_iso = cs11.isoformat(), ce11.isoformat()
                self.assertFalse(any(cs_iso <= c.date <= ce_iso for c in portal.state.active_clinics()))
                self.assertFalse(any(
                    cs_iso <= d <= ce_iso for d in portal.state.assistants["Aria"].scheduled_off_dates
                ))
                oct_disk = load_state(str(oct_path))
                self.assertFalse(any(cs_iso <= c.date <= ce_iso for c in oct_disk.active_clinics()))
                self.assertIn(first_wk, oct_disk.cycle_results)
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round9_empty_cycle_result_entry_under_either_key_skips_templates(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            create_month_state_from_template,
            load_state,
            save_default_assistant_leave_template,
            save_default_doctor_schedule_template,
            save_state,
            set_assistant_scheduled_off,
            weeks_in_cycle,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            set_assistant_scheduled_off(st_jan.assistants["Aria"], "2027-01-04", True)
            save_default_doctor_schedule_template(st_jan, root, cycle_index=1)
            save_default_assistant_leave_template(st_jan, root, cycle_index=1)
            save_state(st_jan, str(root / "state.json"))

            first_wk = weeks_in_cycle(11)[0]
            st_oct = create_month_state_from_template(
                st_jan,
                2027,
                10,
                copy_weekday_pattern=False,
                default_template=None,
                default_leave_template=None,
                target_cycle_index=11,
            )
            st_oct.clinics = []
            for a in st_oct.assistants.values():
                a.scheduled_off_dates = []
                a.annual_leave_dates = []
            st_oct.assistant_cycle_locks.clear()
            st_oct.cycle_results = {}
            st_oct.last_result = None
            oct_path = root / "state_2027_10.json"
            save_state(st_oct, str(oct_path))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                # Control: with no cycle_results key at all, templates are injected.
                self.assertTrue(portal._maybe_populate_cycle_from_templates(load_state(str(oct_path)), 11))
                # An empty-dict entry (falsy value) under either key style must still block injection.
                for res_key in (first_wk, "11"):
                    st_chk = load_state(str(oct_path))
                    st_chk.cycle_results = {res_key: {}}
                    self.assertFalse(
                        portal._maybe_populate_cycle_from_templates(st_chk, 11),
                        f"templates injected despite cycle_results key {res_key!r}",
                    )
                    self.assertEqual(st_chk.active_clinics(), [])
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round9_scheduled_off_click_clears_week_no_off_override(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            assistant_cycle_off_progress,
            create_demo_state,
            is_assistant_week_no_off,
            load_state,
            max_work_days_for_week,
            save_state,
            set_assistant_week_no_off,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            st_jan.assistant_cycle_locks.clear()
            aria0 = st_jan.assistants["Aria"]
            aria0.scheduled_off_dates.clear()
            aria0.annual_leave_dates.clear()
            set_assistant_week_no_off(st_jan, "Aria", "2027-01-03", True)
            save_state(st_jan, str(root / "state.json"))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.show()
                portal.open_assistant_picker()
                app.processEvents()
                self.assertTrue(portal.verify_and_open_assistant("Aria", "0000"))
                app.processEvents()
                self.assertTrue(is_assistant_week_no_off(portal.state, "Aria", "2027-01-03"))

                portal.set_click_mode("scheduled_off")
                self.assertTrue(portal.click_date("2027-01-04"))
                self.assertFalse(is_assistant_week_no_off(portal.state, "Aria", "2027-01-03"))
                self.assertTrue(portal.click_date("2027-01-04"))  # unselect
                aria = portal.state.assistants["Aria"]
                self.assertNotIn("2027-01-04", aria.scheduled_off_dates)
                self.assertFalse(is_assistant_week_no_off(portal.state, "Aria", "2027-01-03"))
                _done, _total, missing = assistant_cycle_off_progress(portal.state, aria, 1)
                self.assertIn("2027-01-03", missing)
                self.assertLess(max_work_days_for_week(portal.state, aria, "2027-01-03"), 6)

                disk = load_state(str(root / "state.json"))
                self.assertFalse(is_assistant_week_no_off(disk, "Aria", "2027-01-03"))
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_round10_cycle2_clinics_saved_in_jan_carried_into_created_feb_file(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            ClinicSession,
            copy_cycle_clinics,
            create_demo_state,
            cycle_date_range,
            load_state,
            save_default_doctor_schedule_template,
            save_state,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        cid = "2027-02-02_AM_K"
        cs2, ce2 = cycle_date_range(2)
        cs_iso, ce_iso = cs2.isoformat(), ce2.isoformat()

        def _jan_with_cycle2_clinic():
            st = create_demo_state()
            st.assistant_cycle_locks.clear()
            tpl_clinic = next(c for c in st.clinics if c.doctor_code == "K")
            d = tpl_clinic.to_dict()
            d.update(id=cid, date="2027-02-02", period="AM", cancelled=False, locked_assistants=["Aria"])
            st.clinics.append(ClinicSession.from_dict(d))
            return st

        # Pure helper: copies in-range clinics, preserves locks, skips existing ids, never mutates source.
        src = _jan_with_cycle2_clinic()
        src_before = [c.to_dict() for c in src.clinics]
        dst = create_demo_state()
        dst.clinics = [c for c in dst.clinics if not (cs_iso <= c.date <= ce_iso)]
        self.assertEqual(copy_cycle_clinics(src, dst, 2), 1)
        self.assertEqual(copy_cycle_clinics(src, dst, 2), 0)
        got = next(c for c in dst.clinics if c.id == cid)
        self.assertEqual(got.locked_assistants, ["Aria"])
        got.locked_assistants.append("Mia")
        self.assertEqual([c.to_dict() for c in src.clinics], src_before)

        for with_template in (False, True):
            with self.subTest(with_template=with_template), tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                st_jan = _jan_with_cycle2_clinic()
                if with_template:
                    save_default_doctor_schedule_template(create_demo_state(), root, cycle_index=1)
                save_state(st_jan, str(root / "state.json"))
                jan_bytes = (root / "state.json").read_bytes()
                self.assertFalse((root / "state_2027_02.json").exists())

                portal = None
                mw = None
                try:
                    portal = GuidedPortalWindow(state_dir=root, show_popups=False)
                    portal.open_assistant_picker()
                    idx2 = next(
                        i for i in range(portal.picker_cycle_cb.count())
                        if portal.picker_cycle_cb.itemData(i) == 2
                    )
                    portal.picker_cycle_cb.setCurrentIndex(idx2)
                    app.processEvents()

                    feb_path = root / "state_2027_02.json"
                    self.assertTrue(feb_path.exists())
                    feb_disk = load_state(str(feb_path))
                    feb_clinic = next((c for c in feb_disk.clinics if c.id == cid), None)
                    self.assertIsNotNone(feb_clinic, "Cycle 2 clinic saved in Jan missing from new Feb file")
                    self.assertEqual(feb_clinic.locked_assistants, ["Aria"])
                    self.assertTrue(any(c.id == cid for c in portal.state.active_clinics()))
                    # Saved clinics win over the template: cycle-2 clinics match Jan's exactly.
                    self.assertEqual(
                        sorted(c.id for c in feb_disk.clinics if cs_iso <= c.date <= ce_iso),
                        sorted(c.id for c in st_jan.clinics if cs_iso <= c.date <= ce_iso),
                    )
                    self.assertEqual((root / "state.json").read_bytes(), jan_bytes)
                    portal.close()
                    portal.deleteLater()
                    portal = None
                    app.processEvents()

                    mw = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
                    mw.calendar_tab.select_cycle(2)
                    app.processEvents()
                    self.assertEqual((mw.current_year, mw.current_month), (2027, 2))
                    self.assertTrue(any(c.id == cid for c in mw.state.active_clinics()))
                finally:
                    if portal is not None:
                        portal.close()
                        portal.deleteLater()
                    if mw is not None:
                        mw.close()
                        mw.deleteLater()
                    app.processEvents()

    def test_round10_no_off_weeks_render_complete_in_weekly_cards_badges_and_segments(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            assistant_cycle_off_progress,
            assistant_week_off_status,
            create_demo_state,
            save_state,
            set_assistant_week_no_off,
            weeks_in_cycle,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_jan = create_demo_state()
            st_jan.assistant_cycle_locks.clear()
            st_jan.weekly_off_locks.clear()
            aria0 = st_jan.assistants["Aria"]
            aria0.scheduled_off_dates.clear()
            aria0.annual_leave_dates.clear()
            aria0.leave_locked = False
            for wk in weeks_in_cycle(1):
                set_assistant_week_no_off(st_jan, "Aria", wk, True)
            save_state(st_jan, str(root / "state.json"))

            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.show()
                portal.open_assistant_picker()
                app.processEvents()
                self.assertTrue(portal.verify_and_open_assistant("Aria", "0000"))
                app.processEvents()
                aria = portal.state.assistants["Aria"]
                self.assertEqual(assistant_cycle_off_progress(portal.state, aria, 1), (4, 4, []))
                for idx, wk in enumerate(weeks_in_cycle(1)):
                    self.assertEqual(assistant_week_off_status(portal.state, aria, wk), "no_off")
                    body = portal._week_card_bodies[idx].text()
                    self.assertIn("特例不排休", body)
                    self.assertNotIn("尚未選擇", body)
                    self.assertIn("✔", portal._week_status_badges[idx].text())
                    self.assertNotIn("#E2E8F0", portal._progress_segs[idx].styleSheet())
                self.assertNotIn("尚未選擇", portal.summary_weeks_lbl.text())
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()


class TestV13ManualGridEditing(unittest.TestCase):
    """v1.3: Post-solve direct clinic cell editing (add/remove/swap/undo) that reminds without blocking."""

    def test_v13_cell_editor_add_remove_swap_undo_and_override_reminders(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            ClinicSession,
            create_demo_state,
            save_state,
            set_assistant_scheduled_off,
        )
        from dental_scheduler.print_sheet import export_weeks_pdf
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import (
            evaluate_manual_clinic_assignment,
            rebuild_result_after_manual_edits,
            solve_schedule,
        )

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            # Put Aria on 排休 on 2027-01-04 so assigning her to a clinic that day triggers a reminder
            set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
            res0 = solve_schedule(st, time_limit_sec=8.0, solve_mode="trial")
            st.last_result = res0.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.show()
                app.processEvents()

                target_cid = "2027-01-04_PM_K"
                orig_all = copy.deepcopy(win.result.clinic_assignments)
                orig_target = list(orig_all.get(target_cid, []))

                # Ensure Aria is not in target_cid initially, and triggers a soft/rule reminder on 2027-01-04
                ev_aria = evaluate_manual_clinic_assignment(
                    win.state, target_cid, "Aria", current_assignments=orig_all
                )
                self.assertTrue(ev_aria["hard_blocked"])
                self.assertTrue(ev_aria["warnings"])

                dlg = win.schedule_tab.open_clinic_cell_editor(target_cid, show_modal=False)
                self.assertIsNotNone(dlg)
                try:
                    # 1) Candidate table has 4 columns (no replace controls) & sorts available -> coordinate -> blocked
                    self.assertEqual(dlg.cand_table.columnCount(), 4)
                    self.assertFalse(hasattr(dlg, "replace_target_cb"))
                    tiers_seen = []
                    for r in range(dlg.cand_table.rowCount()):
                        rem_text = dlg.cand_table.item(r, 2).text()
                        if rem_text.startswith("✅"):
                            tiers_seen.append(0)
                        elif rem_text.startswith("⚠"):
                            tiers_seen.append(1)
                        elif rem_text.startswith("📞"):
                            tiers_seen.append(2)
                        else:
                            tiers_seen.append(3)
                    self.assertEqual(tiers_seen, sorted(tiers_seen))

                    # 2) Hard-blocked Aria (排休) CANNOT bypass via add_assistant; releasing leave first re-enables!
                    with self.assertRaises(ValueError):
                        dlg.add_assistant("Aria")
                    self.assertNotIn("Aria", win.result.clinic_assignments[target_cid])

                    self.assertTrue(
                        dlg.release_leave_and_recheck("Aria", ev_aria["leave_release_info"])
                    )
                    updated1 = dlg.add_assistant("Aria")
                    self.assertIsNotNone(updated1)
                    self.assertIn("Aria", win.result.clinic_assignments[target_cid])
                    for cid, staff in orig_all.items():
                        if cid != target_cid:
                            self.assertEqual(win.result.clinic_assignments.get(cid), staff)
                    self.assertEqual(win.result.solve_mode, "manual")

                    # Printable even after manual edit (not stale!)
                    pdf_path = root / "manual_override.pdf"
                    export_weeks_pdf(win.state, win.result, pdf_path, week_keys=["2027-01-03"], allow_stale=False)
                    self.assertTrue(pdf_path.exists() and pdf_path.stat().st_size > 0)

                    # 3) Remove Aria
                    updated2 = dlg.remove_assistant("Aria")
                    self.assertIsNotNone(updated2)
                    self.assertNotIn("Aria", win.result.clinic_assignments[target_cid])

                    # 4) Remove existing assigned staff and Undo restores them cleanly
                    if orig_target:
                        old_staff = orig_target[0]
                        updated3 = dlg.remove_assistant(old_staff)
                        self.assertIsNotNone(updated3)
                        self.assertNotIn(old_staff, win.result.clinic_assignments[target_cid])

                        # 5) Undo reverts removal back to before step 4
                        self.assertTrue(win.schedule_tab.btn_undo_manual.isEnabled())
                        self.assertTrue(win.schedule_tab.undo_last_manual_edit())
                        self.assertIn(old_staff, win.result.clinic_assignments[target_cid])
                finally:
                    dlg.close()
                    dlg.deleteLater()

                # 6) Forbidden slot (Saturday EVE) remains strictly blocked even with validate_assignments=False
                sat_eve = ClinicSession(
                    id="2027-01-09_EVE_K",
                    date="2027-01-09",
                    period="EVE",
                    doctor_code="K",
                    start_time="18:30",
                    end_time="21:30",
                    min_staff=1,
                    desired_staff=1,
                )
                win.state.clinics.append(sat_eve)
                bad_ca = dict(win.result.clinic_assignments)
                bad_ca["2027-01-09_EVE_K"] = ["Emily"]
                with self.assertRaises(ValueError):
                    rebuild_result_after_manual_edits(
                        win.state, win.result, bad_ca, validate_assignments=False
                    )

                # 7) Finalized state blocks opening cell editor
                win.state.finalized = True
                self.assertIsNone(win.schedule_tab.open_clinic_cell_editor(target_cid, show_modal=False))
            finally:
                win.close()
                win.deleteLater()
                app.processEvents()

    def test_v13_manual_assistant_fill_dialog_override_checkbox(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import create_demo_state, save_state, set_assistant_scheduled_off
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
            res0 = solve_schedule(st, time_limit_sec=8.0, solve_mode="trial")
            st.last_result = res0.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                self.assertFalse(hasattr(win.schedule_tab, "btn_manual_fill"))
                self.assertFalse(hasattr(win.schedule_tab, "open_manual_fill_dialog"))
                dlg = win.schedule_tab.open_clinic_cell_editor("2027-01-04_PM_K", show_modal=False)
                self.assertIsNotNone(dlg)
                try:
                    with self.assertRaises(ValueError):
                        dlg.add_assistant("Aria", allow_override=True)

                    # Release leave first -> re-evaluates cleanly -> now add_assistant succeeds!
                    from dental_scheduler.solver import evaluate_manual_clinic_assignment
                    ev_fill = evaluate_manual_clinic_assignment(
                        win.state, "2027-01-04_PM_K", "Aria", current_assignments=win.result.clinic_assignments
                    )
                    self.assertEqual(ev_fill["category"], "coordinate_leave")
                    self.assertTrue(dlg.release_leave_and_recheck("Aria", ev_fill["leave_release_info"]))
                    updated = dlg.add_assistant("Aria")
                    self.assertIsNotNone(updated)
                    self.assertIn("Aria", win.result.clinic_assignments["2027-01-04_PM_K"])
                finally:
                    dlg.close()
                    dlg.deleteLater()
            finally:
                win.close()
                win.deleteLater()
                app.processEvents()

    def test_v13_opening_rules_and_equal_role_labels(self):
        import sys
        from datetime import date
        from PySide6 import QtWidgets
        from app_startup import StartupSplashScreen
        from dental_scheduler.models import (
            create_demo_state,
            save_state,
            set_assistant_scheduled_off,
            validate_schedule_inputs,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.solver import solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])

        # 1) Splash screen v1.3 opening rules
        splash = StartupSplashScreen()
        try:
            splash.show()
            app.processEvents()
            self.assertIn("1.4", splash.meta_label.text())
            self.assertEqual(splash.btn_start.text(), "我知道了")
            rules_txt = splash.changelog_box.toPlainText()
            for kw in (
                "12 診",
                "特休",
                "國定假日",
                "連續12診 過勞！！",
                "CP-SAT",
                "2^324",
                "沒有先選先贏",
                "不再介入",
                "即時算出目前排班情形",
                "每一個國定假日",
                "減排 2 診",
                "每選一天特休",
            ):
                self.assertIn(kw, rules_txt)
            splash_html = splash.changelog_box.toHtml().lower()
            for kw in ("連續12診", "過勞", "不健康", "#dc2626"):
                self.assertIn(kw, splash_html)
            self.assertNotIn("上帝視角", rules_txt)
            self.assertNotIn("排班 Leader", rules_txt)
            self.assertNotIn("排版助理", rules_txt)
        finally:
            splash.close()
            splash.deleteLater()
            app.processEvents()

        # 2) Portal home equal role labels + rules card + 800x600 responsiveness
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            save_state(st, str(root / "state.json"))
            portal = GuidedPortalWindow(state_dir=root)
            try:
                portal.show()
                portal.resize(1280, 800)
                app.processEvents()
                self.assertTrue(portal.home_rules_card.isVisible())
                home_rules_txt = "\n".join(
                    lbl.text() for lbl in portal.home_rules_card.findChildren(QtWidgets.QLabel)
                )
                for kw in (
                    "沒有先選先贏",
                    "不再介入",
                    "即時算出目前排班情形",
                    "每一個國定假日",
                    "減排 2 診",
                    "每選一天特休",
                    "連續12診",
                    "過勞",
                    "不健康",
                    "#dc2626",
                ):
                    self.assertIn(kw, home_rules_txt.lower())
                portal.open_assistant_picker()
                app.processEvents()
                self.assertTrue(portal.picker_rules_card.isVisible())
                picker_rules_txt = "\n".join(
                    lbl.text() for lbl in portal.picker_rules_card.findChildren(QtWidgets.QLabel)
                ).lower()
                for kw in ("連續12診", "過勞", "不健康", "#dc2626"):
                    self.assertIn(kw, picker_rules_txt)
                portal.open_home()
                app.processEvents()
                asst_txt = portal.btn_role_assistant.text()
                leader_txt = portal.btn_role_leader.text()
                self.assertIn("我是助理", asst_txt)
                self.assertIn("我是老闆", leader_txt)
                for lbl in portal.findChildren(QtWidgets.QLabel) + portal.findChildren(QtWidgets.QPushButton):
                    txt = lbl.text()
                    self.assertNotIn("上帝視角", txt)
                    self.assertNotIn("排班 Leader", txt)
                    self.assertNotIn("排版助理", txt)

                portal.resize(800, 600)
                app.processEvents()
                self.assertLessEqual(portal.width(), 800)
                self.assertLessEqual(portal.height(), 600)
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

        # 3) validate_schedule_inputs flags 3 scheduled offs in same week, and solver forbids consecutive 3-clinic days in 1-off weeks
        st2 = create_demo_state()
        set_assistant_scheduled_off(st2.assistants["Aria"], "2027-01-04", True)
        set_assistant_scheduled_off(st2.assistants["Aria"], "2027-01-05", True)
        set_assistant_scheduled_off(st2.assistants["Aria"], "2027-01-06", True)
        val_res = validate_schedule_inputs(st2)
        self.assertTrue(bool(val_res.excess_weekly_offs))

        st3 = create_demo_state()
        res = solve_schedule(st3, time_limit_sec=10.0, solve_mode="trial")
        self.assertTrue(res.status in ("OPTIMAL", "FEASIBLE"))
        clinics_by_id = {c.id: c for c in st3.active_clinics()}
        for asst_id in st3.assistants:
            dates_3plus = sorted(
                d
                for d, cids in self._group_clinics_by_date(res, clinics_by_id, asst_id).items()
                if len({clinics_by_id[cid].period for cid in cids}) >= 3
            )
            for i in range(len(dates_3plus) - 1):
                d1 = date.fromisoformat(dates_3plus[i])
                d2 = date.fromisoformat(dates_3plus[i + 1])
                self.assertGreater((d2 - d1).days, 1, f"{asst_id} has consecutive 3-clinic days {d1} -> {d2}")

    @staticmethod
    def _group_clinics_by_date(res, clinics_by_id, asst_id):
        by_date = {}
        for cid, assigned in res.clinic_assignments.items():
            if asst_id in assigned and cid in clinics_by_id:
                by_date.setdefault(clinics_by_id[cid].date, []).append(cid)
        return by_date

    def test_v13_two_scheduled_offs_overwork_warning_and_formal_solve(self):
        import sys
        from datetime import date, timedelta
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            create_demo_state,
            save_state,
            set_week_locked,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.solver import solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])

        # 1) Portal UI: 2 scheduled offs in same week shows big red overwork warning without blocking, 3rd caps at 2
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            save_state(st, str(root / "state.json"))
            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.show()
                portal.open_assistant("Aria")
                app.processEvents()
                portal.set_click_mode("scheduled_off")
                self.assertTrue(portal.click_date("2027-01-04"))
                self.assertFalse(portal.overwork_warning_label.isVisible())
                self.assertTrue(portal.click_date("2027-01-05"))
                app.processEvents()
                self.assertTrue(portal.overwork_warning_label.isVisible())
                self.assertIn("警告", portal.overwork_warning_label.text())
                self.assertIn("連續12診", portal.overwork_warning_label.text())
                self.assertIn("過勞", portal.overwork_warning_label.text())
                self.assertTrue(portal.click_date("2027-01-06"))
                app.processEvents()
                wk1_offs = sorted(
                    d for d in portal.state.assistants["Aria"].scheduled_off_dates
                    if "2027-01-03" <= d <= "2027-01-09"
                )
                self.assertEqual(wk1_offs, ["2027-01-05", "2027-01-06"])
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

        # 2) Formal solve: 2-off (Fri+Sat, 0 annual leave) solves 4x3=12 clinics with formal_passed=True,
        # while 1-off assistant in same state still has 0 consecutive 3-clinic full days
        clinics = []
        periods = [("AM", "09:00", "12:00"), ("PM", "14:00", "17:00"), ("EVE", "18:30", "21:30")]
        cur_d = date(2026, 12, 27)
        while cur_d <= date(2027, 1, 23):
            if cur_d.weekday() != 6:  # skip Sunday
                d_str = cur_d.isoformat()
                for p_code, s_t, e_t in periods:
                    if cur_d.weekday() == 5 and p_code == "EVE":  # skip Saturday EVE
                        continue
                    clinics.append(
                        ClinicSession(
                            id=f"{d_str}_{p_code}_K",
                            date=d_str,
                            period=p_code,
                            doctor_code="K",
                            start_time=s_t,
                            end_time=e_t,
                            min_staff=0,
                            desired_staff=2,
                            min_independent=0,
                        )
                    )
            cur_d += timedelta(days=1)
        st_formal = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={"K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=0, desired_staff=2, min_independent=0)},
            assistants={
                "Aria": Assistant(
                    name="Aria",
                    active=True,
                    is_independent=True,
                    qualified_doctors=["K"],
                    scheduled_off_dates=["2026-12-28", "2027-01-08", "2027-01-09", "2027-01-11", "2027-01-18"],
                ),
                "Bella": Assistant(
                    name="Bella",
                    active=True,
                    is_independent=True,
                    qualified_doctors=["K"],
                    scheduled_off_dates=["2026-12-28", "2027-01-04", "2027-01-11", "2027-01-18"],
                ),
            },
            clinics=clinics,
        )
        for k in list(st_formal.counting_rules.keys()):
            if k.endswith("_confirmed"):
                st_formal.counting_rules[k] = True
        for wk in ("2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17"):
            set_week_locked(st_formal, wk, True)

        res = solve_schedule(st_formal, time_limit_sec=10.0, solve_mode="formal")
        self.assertTrue(res.formal_passed, res.formal_status_message)
        clinics_by_id = {c.id: c for c in st_formal.active_clinics()}
        aria_wk2_by_date = {
            d: cids
            for d, cids in self._group_clinics_by_date(res, clinics_by_id, "Aria").items()
            if "2027-01-03" <= d <= "2027-01-09"
        }
        self.assertEqual(sum(len(v) for v in aria_wk2_by_date.values()), 12)
        self.assertEqual(sorted(len(v) for v in aria_wk2_by_date.values()), [3, 3, 3, 3])

        bella_3plus = sorted(
            d for d, cids in self._group_clinics_by_date(res, clinics_by_id, "Bella").items() if len(cids) >= 3
        )
        for i in range(len(bella_3plus) - 1):
            d1 = date.fromisoformat(bella_3plus[i])
            d2 = date.fromisoformat(bella_3plus[i + 1])
            self.assertGreater((d2 - d1).days, 1, f"Bella has consecutive 3-clinic days {d1} -> {d2}")

    def test_v13_self_unlock_and_blank_leave_installer_defaults(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            create_demo_state,
            is_assistant_cycle_locked,
            load_state,
            save_state,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow

        # 1) Fresh create_demo_state() has zero scheduled_off_dates, zero annual_leave_dates, zero assistant_cycle_locks
        fresh = create_demo_state()
        self.assertEqual(fresh.assistant_cycle_locks, {})
        for asst in fresh.assistants.values():
            self.assertEqual(asst.scheduled_off_dates, [])
            self.assertEqual(asst.annual_leave_dates, [])

        # 2) Self-unlock flow: submit_and_lock -> locked -> click btn_submit_lock -> unlock_self -> click_date allowed -> re-lock -> finalized disables
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            state_path = root / "state.json"
            save_state(fresh, str(state_path))
            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.show()
                portal.open_assistant("Aria")
                app.processEvents()
                portal.set_click_mode("scheduled_off")
                self.assertTrue(portal.click_date("2027-01-04"))
                self.assertTrue(portal.click_date("2027-01-11"))
                self.assertTrue(portal.submit_and_lock(confirm_partial=True))
                app.processEvents()

                # Re-open Aria while locked
                portal.open_assistant("Aria")
                app.processEvents()
                self.assertTrue(is_assistant_cycle_locked(load_state(str(state_path)), "Aria", 1))
                self.assertFalse(portal.click_date("2027-01-05"))
                self.assertIn("解鎖後悔", portal.btn_submit_lock.text())
                self.assertTrue(portal.btn_submit_lock.isEnabled())

                # Click btn_submit_lock -> unlocks on disk and allows click_date again
                portal.btn_submit_lock.click()
                app.processEvents()
                self.assertFalse(is_assistant_cycle_locked(load_state(str(state_path)), "Aria", 1))
                self.assertIn("儲存送出並鎖定", portal.btn_submit_lock.text())
                self.assertTrue(portal.click_date("2027-01-05"))
                app.processEvents()

                # Re-lock cleanly via btn_submit_lock (when confirm_partial=True or submit_and_lock)
                self.assertTrue(portal.submit_and_lock(confirm_partial=True))
                app.processEvents()
                self.assertTrue(is_assistant_cycle_locked(load_state(str(state_path)), "Aria", 1))

                # Finalized state disables btn_submit_lock
                portal.open_assistant("Aria")
                portal.state.finalized = True
                portal._refresh_assistant_page()
                app.processEvents()
                self.assertFalse(portal.btn_submit_lock.isEnabled())
                self.assertIn("定案", portal.btn_submit_lock.text())
            finally:
                portal.close()
                portal.deleteLater()
                app.processEvents()

    def test_v13_cumulative_national_holiday_credit(self):
        from dental_scheduler.models import (
            compute_assistant_week_quota,
            create_demo_state,
            set_national_holiday,
        )

        st = create_demo_state()
        # Week 2027-01-03..2027-01-09: mark 2 holidays -> holiday_credit == 4, required_clinics == 8 for Aria
        set_national_holiday(st, "2027-01-04", True, "國假1")
        set_national_holiday(st, "2027-01-05", True, "國假2")
        q_aria = compute_assistant_week_quota(st, st.assistants["Aria"], "2027-01-03")
        self.assertEqual(q_aria.holiday_credit, 4)
        self.assertEqual(q_aria.required_clinics, 8)

        # Mark 6 holidays (Mon-Sat) -> Ruby (base_target=10, 0 annual leave) clamps to 0 with negative_target=False
        for d in ("2027-01-06", "2027-01-07", "2027-01-08", "2027-01-09"):
            set_national_holiday(st, d, True, f"國假_{d}")
        q_ruby = compute_assistant_week_quota(st, st.assistants["Ruby"], "2027-01-03")
        self.assertEqual(q_ruby.holiday_credit, 12)
        self.assertEqual(q_ruby.required_clinics, 0)
        self.assertFalse(q_ruby.negative_target)

    def test_v13_boss_pin_8_digits_and_legacy_migration(self):
        import json
        from dental_scheduler.models import (
            DEFAULT_LEADER_PIN,
            create_demo_state,
            load_state,
            validate_pin,
        )

        self.assertEqual(DEFAULT_LEADER_PIN, "00000000")
        with self.assertRaises(ValueError):
            validate_pin("000000", 8, "leader_pin")

        st = create_demo_state()
        raw = st.to_dict()
        raw["leader_pin"] = "000000"
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "legacy_v12.json"
            p.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            loaded = load_state(str(p))
            self.assertEqual(loaded.leader_pin, "00000000")

    def test_v13_codex_round1_remediations(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            Assistant,
            ClinicSession,
            check_result_freshness,
            compute_state_fingerprint,
            create_demo_state,
            is_assistant_cycle_locked,
            save_state,
            set_assistant_cycle_locked,
            set_assistant_scheduled_off,
            set_national_holiday,
            set_week_locked,
        )
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import evaluate_manual_clinic_assignment, solve_schedule

        # 1) P1 #1: Rule-revision bump in fingerprint marks pre-v1.3 fingerprint stale
        st_fp = create_demo_state()
        fp_now = compute_state_fingerprint(st_fp)
        res_fp = solve_schedule(st_fp, time_limit_sec=5.0, solve_mode="trial")
        res_fp.input_fingerprint = "0" * len(fp_now)
        self.assertEqual(check_result_freshness(st_fp, res_fp, adjacent_states=[])[0], "stale")

        # 2) P1 #2: Cross-month two_off_weeks across adjacent_states allows 4x3=12 clinics
        st_apr = create_demo_state()
        st_apr.year = 2027
        st_apr.month = 4
        st_apr.assistants = {"Aria": Assistant("Aria", can_evening=True)}
        st_apr.clinics = []
        # Week 2027-03-28..2027-04-03: 03-31 off in March adj state, 04-03 (Sat) off in April state
        set_assistant_scheduled_off(st_apr.assistants["Aria"], "2027-04-03", True)
        # Apr 1 & Apr 2 have 3 clinics each (6 clinics); Mar 29 & Mar 30 have 3 clinics each in March (6 clinics)
        for d_s in ("2027-04-01", "2027-04-02"):
            for p_s, st_t, en_t in (("AM", "09:00", "12:00"), ("PM", "14:00", "17:00"), ("EVE", "18:30", "21:30")):
                st_apr.clinics.append(
                    ClinicSession(
                        id=f"{d_s}_{p_s}_C",
                        date=d_s,
                        period=p_s,
                        doctor_code="C",
                        start_time=st_t,
                        end_time=en_t,
                        min_staff=1,
                        desired_staff=1,
                        locked_assistants=["Aria"],
                    )
                )
        st_mar = copy.deepcopy(st_apr)
        st_mar.year = 2027
        st_mar.month = 3
        st_mar.assistants = {"Aria": Assistant("Aria", can_evening=True)}
        set_assistant_scheduled_off(st_mar.assistants["Aria"], "2027-03-31", True)
        st_mar.clinics = []
        ext_ca: dict[str, list[str]] = {}
        for d_s in ("2027-03-29", "2027-03-30"):
            for p_s, st_t, en_t in (("AM", "09:00", "12:00"), ("PM", "14:00", "17:00"), ("EVE", "18:30", "21:30")):
                cid = f"{d_s}_{p_s}_C"
                st_mar.clinics.append(
                    ClinicSession(
                        id=cid,
                        date=d_s,
                        period=p_s,
                        doctor_code="C",
                        start_time=st_t,
                        end_time=en_t,
                        min_staff=1,
                        desired_staff=1,
                    )
                )
                ext_ca[cid] = ["Aria"]
        st_mar.last_result = {
            "solve_mode": "trial",
            "status_name": "OPTIMAL",
            "clinic_assignments": ext_ca,
            "role_assignments": {},
            "target_week_keys": ["2027-03-28"],
            "input_fingerprint": compute_state_fingerprint(st_mar, target_week_keys=["2027-03-28"]),
        }
        res_cross = solve_schedule(
            st_apr,
            time_limit_sec=6.0,
            solve_mode="trial",
            target_week_keys=["2027-03-28"],
            adjacent_states=[st_mar],
        )
        self.assertIn(res_cross.status, ("OPTIMAL", "FEASIBLE"))

        # 3) P1 #3: Failed self-unlock restores exact lock maps and dirty flag
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_u = create_demo_state()
            set_assistant_cycle_locked(st_u, "Aria", 1, True)
            set_week_locked(st_u, "2027-01-03", True)
            save_state(st_u, str(root / "state.json"))
            portal = GuidedPortalWindow(state_dir=root, show_popups=False)
            try:
                portal.open_assistant("Aria")
                app.processEvents()
                orig_weekly = copy.deepcopy(portal.state.weekly_off_locks)
                orig_cycle = copy.deepcopy(portal.state.assistant_cycle_locks)
                portal._save_current_state = lambda: False  # simulate write failure
                self.assertFalse(portal.unlock_self())
                self.assertEqual(portal.state.weekly_off_locks, orig_weekly)
                self.assertEqual(portal.state.assistant_cycle_locks, orig_cycle)
                self.assertFalse(portal._dirty_unsaved)
                self.assertTrue(is_assistant_cycle_locked(portal.state, "Aria", 1))
                self.assertIn("解鎖後悔", portal.btn_submit_lock.text())
            finally:
                portal.close()
                portal.deleteLater()

        # 4) P1 #4: Cell editor preserves partial target_week_keys (does not expand 1 week -> 4 weeks)
        with tempfile.TemporaryDirectory() as tmpdir2:
            root2 = Path(tmpdir2)
            st_p = create_demo_state()
            res_1w = solve_schedule(st_p, time_limit_sec=8.0, solve_mode="trial", target_week_keys=["2027-01-03"])
            st_p.last_result = res_1w.to_dict()
            save_state(st_p, str(root2 / "state.json"))
            win = MainWindow(state_dir=root2, auto_solve_on_empty=False, show_error_popup=False)
            try:
                dlg = win.schedule_tab.open_clinic_cell_editor("2027-01-04_PM_K", show_modal=False)
                self.assertIsNotNone(dlg)
                try:
                    if evaluate_manual_clinic_assignment(
                        win.state,
                        "2027-01-04_PM_K",
                        "Aria",
                        current_assignments=win.result.clinic_assignments,
                    )["hard_blocked"]:
                        with self.assertRaises(ValueError):
                            dlg.add_assistant("Aria", allow_override=False)
                finally:
                    dlg.close()
                    dlg.deleteLater()

                pick_cid = ""
                pick_asst = ""
                for c in win.state.active_clinics():
                    if not ("2027-01-03" <= c.date <= "2027-01-09"):
                        continue
                    cur_names = set(win.result.clinic_assignments.get(c.id, []))
                    for a in win.state.active_assistants():
                        if a.name in cur_names:
                            continue
                        ev_ok = evaluate_manual_clinic_assignment(
                            win.state,
                            c.id,
                            a.name,
                            current_assignments=win.result.clinic_assignments,
                        )
                        if not ev_ok["hard_blocked"]:
                            pick_cid = c.id
                            pick_asst = a.name
                            break
                    if pick_cid:
                        break
                self.assertTrue(bool(pick_cid and pick_asst))
                dlg2 = win.schedule_tab.open_clinic_cell_editor(pick_cid, show_modal=False)
                self.assertIsNotNone(dlg2)
                try:
                    updated_p = dlg2.add_assistant(pick_asst)
                    self.assertIsNotNone(updated_p)
                    self.assertEqual(updated_p.target_week_keys, ["2027-01-03"])
                    self.assertEqual(len(updated_p.weekly_quota_rows), len(st_p.active_assistants()))
                finally:
                    dlg2.close()
                    dlg2.deleteLater()
            finally:
                win.close()
                win.deleteLater()

        # 5) P2 #5: Headroom recommendation respects cumulative holidays (2 holidays -> cap 8, 9 slots -> 2 assistants)
        st_h = create_demo_state()
        set_national_holiday(st_h, "2027-01-04", True, "國假1")
        set_national_holiday(st_h, "2027-01-05", True, "國假2")
        # Keep exactly 9 min_staff=1 clinics in week 2027-01-03 across Mon-Fri
        st_h.clinics = [c for c in st_h.clinics if "2027-01-03" <= c.date <= "2027-01-09"][:9]
        for c in st_h.clinics:
            c.min_staff = 1
            c.desired_staff = 1
        res_h = solve_schedule(st_h, time_limit_sec=4.0, solve_mode="trial", target_week_keys=["2027-01-03"])
        self.assertGreaterEqual(res_h.recommended_min_assistants, 2)

    def test_v13_codex_round2_remediations(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            Assistant,
            ClinicSession,
            check_result_freshness,
            compute_state_fingerprint,
            create_demo_state,
            save_state,
            set_assistant_scheduled_off,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import solve_schedule, suggest_manual_clinics_for_assistant

        # 1) Round 2 P1 #1: Removing adjacent scheduled_off invalidates cross-month 2-off result
        st_apr = create_demo_state()
        st_apr.year = 2027
        st_apr.month = 4
        st_apr.assistants = {"Aria": Assistant("Aria", can_evening=True)}
        st_apr.clinics = []
        set_assistant_scheduled_off(st_apr.assistants["Aria"], "2027-04-03", True)
        for d_s in ("2027-04-01", "2027-04-02"):
            for p_s, st_t, en_t in (("AM", "09:00", "12:00"), ("PM", "14:00", "17:00"), ("EVE", "18:30", "21:30")):
                st_apr.clinics.append(
                    ClinicSession(
                        id=f"{d_s}_{p_s}_C",
                        date=d_s,
                        period=p_s,
                        doctor_code="C",
                        start_time=st_t,
                        end_time=en_t,
                        min_staff=1,
                        desired_staff=1,
                        locked_assistants=["Aria"],
                    )
                )
        st_mar = copy.deepcopy(st_apr)
        st_mar.year = 2027
        st_mar.month = 3
        st_mar.assistants = {"Aria": Assistant("Aria", can_evening=True)}
        set_assistant_scheduled_off(st_mar.assistants["Aria"], "2027-03-31", True)
        st_mar.clinics = []
        ext_ca: dict[str, list[str]] = {}
        for d_s in ("2027-03-29", "2027-03-30"):
            for p_s, st_t, en_t in (("AM", "09:00", "12:00"), ("PM", "14:00", "17:00"), ("EVE", "18:30", "21:30")):
                cid = f"{d_s}_{p_s}_C"
                st_mar.clinics.append(
                    ClinicSession(
                        id=cid,
                        date=d_s,
                        period=p_s,
                        doctor_code="C",
                        start_time=st_t,
                        end_time=en_t,
                        min_staff=1,
                        desired_staff=1,
                    )
                )
                ext_ca[cid] = ["Aria"]
        st_mar.last_result = {
            "solve_mode": "trial",
            "status_name": "OPTIMAL",
            "clinic_assignments": ext_ca,
            "role_assignments": {},
            "target_week_keys": ["2027-03-28"],
            "input_fingerprint": compute_state_fingerprint(st_mar, target_week_keys=["2027-03-28"]),
        }
        res_cross = solve_schedule(
            st_apr,
            time_limit_sec=6.0,
            solve_mode="trial",
            target_week_keys=["2027-03-28"],
            adjacent_states=[st_mar],
        )
        self.assertEqual(check_result_freshness(st_apr, res_cross, adjacent_states=[st_mar])[0], "fresh")
        set_assistant_scheduled_off(st_mar.assistants["Aria"], "2027-03-31", False)
        self.assertEqual(check_result_freshness(st_apr, res_cross, adjacent_states=[st_mar])[0], "stale")

        # 2 & 3) Round 2 P1 #2 & #3: Partial-week ManualAssistantFillDialog & ManualClinicCellEditorDialog
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st_p = create_demo_state()
            res_full = solve_schedule(st_p, time_limit_sec=8.0, solve_mode="trial")
            MainWindow._store_result(st_p, res_full, res_full)
            res_1w = solve_schedule(st_p, time_limit_sec=8.0, solve_mode="trial", target_week_keys=["2027-01-03"])
            MainWindow._store_result(st_p, res_1w, res_1w)
            other_cid = next(k for k in res_full.clinic_assignments if k.startswith("2027-01-11_") and res_full.clinic_assignments[k])
            other_staff_before = list(st_p.cycle_results["2026-12-27"]["clinic_assignments"][other_cid])
            save_state(st_p, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 2) Partial-week ManualClinicCellEditorDialog preserves 1-week target_week_keys and doesn't wipe week 2027-01-10
                pick_asst = ""
                pick_cid = ""
                for a in win.state.active_assistants():
                    cands = suggest_manual_clinics_for_assistant(win.state, win.result, a.name, "2027-01-03")
                    ok_c = next((c for c in cands if not c["is_assigned"] and not c["hard_blocked"]), None)
                    if ok_c is not None:
                        pick_asst = a.name
                        pick_cid = ok_c["clinic_id"]
                        break
                self.assertTrue(bool(pick_asst and pick_cid))
                in_dlg = win.schedule_tab.open_clinic_cell_editor(pick_cid, show_modal=False)
                self.assertIsNotNone(in_dlg)
                try:
                    updated_f = in_dlg.add_assistant(pick_asst)
                    self.assertIsNotNone(updated_f)
                    self.assertEqual(updated_f.target_week_keys, ["2027-01-03"])
                    self.assertEqual(win.state.cycle_results["2026-12-27"]["clinic_assignments"][other_cid], other_staff_before)
                finally:
                    in_dlg.close()
                    in_dlg.deleteLater()

                # 3) ManualClinicCellEditorDialog refuses edits outside partial-week coverage cleanly (no silent drop)
                out_dlg = win.schedule_tab.open_clinic_cell_editor(other_cid, show_modal=False)
                self.assertIsNotNone(out_dlg)
                try:
                    self.assertIn("尚未納入目前局部班表", out_dlg.header_lbl.text())
                    self.assertIsNone(out_dlg.add_assistant("Aria", allow_override=True))
                finally:
                    out_dlg.close()
                    out_dlg.deleteLater()
            finally:
                win.close()
                win.deleteLater()

    def test_v13_codex_round3_remediation(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import create_demo_state, save_state, set_assistant_scheduled_off
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import evaluate_manual_clinic_assignment, solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-04", True)
            res = solve_schedule(st, time_limit_sec=6.0, solve_mode="trial")
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                pm_dlg = win.schedule_tab.open_clinic_cell_editor("2027-01-04_PM_K", show_modal=False)
                self.assertIsNotNone(pm_dlg)
                try:
                    # Leave conflict is strictly blocked until released via release_leave_and_recheck()
                    with self.assertRaises(ValueError):
                        pm_dlg.add_assistant("Aria", allow_override=True)
                    ev_pm = evaluate_manual_clinic_assignment(
                        win.state, "2027-01-04_PM_K", "Aria", current_assignments=win.result.clinic_assignments
                    )
                    self.assertEqual(ev_pm["category"], "coordinate_leave")
                    self.assertTrue(ev_pm["needs_leave_release"])
                    self.assertTrue(pm_dlg.release_leave_and_recheck("Aria", ev_pm["leave_release_info"]))
                    self.assertIsNotNone(pm_dlg.add_assistant("Aria", allow_override=True))
                finally:
                    pm_dlg.close()
                    pm_dlg.deleteLater()

                eve_dlg = win.schedule_tab.open_clinic_cell_editor("2027-01-04_EVE_K", show_modal=False)
                self.assertIsNotNone(eve_dlg)
                try:
                    self.assertIsNotNone(eve_dlg.add_assistant("Aria", allow_override=True))
                finally:
                    eve_dlg.close()
                    eve_dlg.deleteLater()

                pm_dlg2 = win.schedule_tab.open_clinic_cell_editor("2027-01-04_PM_K", show_modal=False)
                try:
                    self.assertIsNotNone(pm_dlg2.remove_assistant("Aria"))
                    self.assertNotIn("Aria", win.result.clinic_assignments.get("2027-01-04_PM_K", []))
                    self.assertIn("Aria", win.result.clinic_assignments.get("2027-01-04_EVE_K", []))
                finally:
                    pm_dlg2.close()
                    pm_dlg2.deleteLater()
            finally:
                win.close()
                win.deleteLater()

    def test_v13_core_weekly_workspace_tab0_and_side_panel(self):
        import sys
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.models import create_demo_state, save_state
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            res = solve_schedule(st, time_limit_sec=6.0, solve_mode="trial")
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.set_zoom_scale(1.10)
                win.set_zoom_scale(1.0)
                win.resize(1360, 820)
                win.show()
                app.processEvents()

                # 1) Weekly Roster (ScheduleTab) is Tab 0 core workspace; only 2 main tabs; 4 admin tabs in ⚙️ 設定
                self.assertEqual(win.tabs.count(), 2)
                self.assertIs(win.tabs.currentWidget(), win.schedule_tab)
                self.assertEqual(win.tabs.indexOf(win.schedule_tab), 0)
                self.assertEqual(win.tabs.tabText(0), "📋 週班表與調班")
                self.assertEqual(win.tabs.tabText(1), "🗓️ 助理排假月曆")
                self.assertEqual(win.btn_settings_gear.text(), "⚙️ 設定")
                self.assertEqual(win.settings_tabs.count(), 4)
                self.assertIs(win.holiday_btn.parent(), win.settings_dialog)
                import inspect
                from dental_scheduler.qt_ui.main_window import run_qt_app
                self.assertIs(inspect.signature(run_qt_app).parameters["use_guided_portal"].default, False)
                self.assertIn("排班填入 Dr.K 就好", win.doctor_maint_tab.ik_shared_note_lbl.text())
                self.assertTrue(all(b.isHidden() for b in win.schedule_tab._sub_btns))
                self.assertTrue(win.calendar_tab.trial_demo_badge.isHidden())
                self.assertTrue(win.calendar_tab.btn_clear_leave.isHidden())
                self.assertTrue(win.calendar_tab.btn_lock_week.isHidden())
                self.assertTrue(win.calendar_tab.btn_jump_schedule.isHidden())
                self.assertTrue(win.calendar_tab.btn_jump_print.isHidden())
                self.assertTrue(win.calendar_tab.btn_load_demo_leave.isHidden())
                self.assertTrue(win.calendar_tab.btn_clear_demo_leave.isHidden())
                self.assertTrue(win.calendar_tab.btn_prev_cycle.isHidden())
                self.assertTrue(win.calendar_tab.btn_next_cycle.isHidden())
                self.assertTrue(win.doctor_maint_tab.btn_prev_cycle.isHidden())
                self.assertTrue(win.doctor_maint_tab.btn_next_cycle.isHidden())
                self.assertFalse(win.calendar_tab._team_overview_user_resized)
                dlg_settings = win.open_settings_dialog(show_modal=False)
                app.processEvents()
                self.assertTrue(dlg_settings.isVisible())
                dlg_settings.close()
                self.assertEqual(win.calendar_tab.get_calendar_mode(), "assistant")
                self.assertTrue(win.calendar_tab.btn_mode_doctor.isHidden())

                # 2) Wide desktop shows horizontal side-by-side layout; narrow screen collapses vertically
                self.assertEqual(win.schedule_tab.wk_splitter.orientation(), QtCore.Qt.Orientation.Horizontal)
                hdrs = [
                    win.schedule_tab.weekly_summary_table.horizontalHeaderItem(i).text()
                    for i in range(5)
                ]
                self.assertEqual(hdrs, ["助理", "狀態", "實排", "法定", "差額"])
                for hidden_w in (
                    win.schedule_tab.overflow_alert_lbl,
                    win.schedule_tab.notice_banner,
                    win.schedule_tab.trial_badge,
                    win.schedule_tab.incomplete_badge,
                    win.schedule_tab.counting_rules_pill,
                    win.demo_pill,
                ):
                    self.assertTrue(hidden_w.isHidden())
                self.assertFalse(hasattr(win.schedule_tab, "btn_manual_fill"))
                self.assertFalse(hasattr(win.schedule_tab, "open_manual_fill_dialog"))
                self.assertFalse(hasattr(win.schedule_tab, "btn_manual_print"))

                # 3) Verify doctor clinic gap card + under-quota / over-quota / auto-hidden exact-quota rows
                from dental_scheduler.models import compute_assistant_week_quota, week_workdates_mon_sat
                from dental_scheduler.solver import rebuild_result_after_manual_edits

                wk0 = win.schedule_tab.current_week_key()
                wk_dates = [d for d in week_workdates_mon_sat(wk0) if d in {c.date for c in win.state.active_clinics()}]
                wk_clinics = [c for c in win.state.active_clinics() if c.date in wk_dates]
                asst_names = list(win.state.assistants.keys())
                self.assertGreaterEqual(len(asst_names), 3)
                under_a, exact_a, over_a = asst_names[0], asst_names[1], asst_names[2]
                exact_target = int(compute_assistant_week_quota(win.state, exact_a, wk0).required_clinics)
                over_target = int(compute_assistant_week_quota(win.state, over_a, wk0).required_clinics)
                # Leave wk_clinics[0] with 0 staff (doctor clinic gap)
                distinct_clinics = [c for c in wk_clinics[1:] if not (c.doctor_code == "K" and c.period == "PM")]
                seed_map = {c.id: [] for c in wk_clinics}
                for c in distinct_clinics[:exact_target]:
                    seed_map[c.id].append(exact_a)
                for c in distinct_clinics[: over_target + 1]:
                    seed_map[c.id].append(over_a)
                seed_map[wk_clinics[1].id].append(under_a)
                res_q = rebuild_result_after_manual_edits(
                    win.state,
                    win.result,
                    seed_map,
                    target_week_keys=[wk0],
                    validate_assignments=False,
                )
                win.apply_manual_result(res_q)
                win.schedule_tab.focus_week(wk0)
                app.processEvents()

                grid_container = win.schedule_tab.wk_grid.parentWidget()
                grid_texts = [lbl.text() for lbl in grid_container.findChildren(QtWidgets.QLabel)]
                self.assertTrue(
                    any("缺" in t and "點此補人" in t for t in grid_texts),
                    f"Expected gap card with 缺 and 點此補人, got: {grid_texts[:10]}",
                )

                wk_tbl = win.schedule_tab.weekly_summary_table
                shown_rows = {
                    wk_tbl.item(r, 0).text(): wk_tbl.item(r, 1).text()
                    for r in range(wk_tbl.rowCount())
                }
                self.assertIn(under_a, shown_rows)
                self.assertIn("未滿法定班數", shown_rows[under_a])
                self.assertIn(over_a, shown_rows)
                self.assertIn("超排", shown_rows[over_a])
                self.assertNotIn(exact_a, shown_rows)

                # P1 #1 guard: infeasible week NEVER claims everyone met quota
                from dental_scheduler.solver import ScheduleResult
                bad_res = ScheduleResult.from_dict(win.result.to_dict())
                bad_res.has_incumbent = False
                win.result = bad_res
                win.schedule_tab.result = bad_res
                win.schedule_tab.refresh()
                self.assertIn("無可行解", win.schedule_tab.manual_shortfall_lbl.text())
                self.assertNotIn("全員已補滿", win.schedule_tab.manual_shortfall_lbl.text())
                if win.schedule_tab.weekly_all_clear_lbl.isVisible():
                    self.assertIn("無可行解", win.schedule_tab.weekly_all_clear_lbl.text())
                    self.assertNotIn("皆已達法定班數", win.schedule_tab.weekly_all_clear_lbl.text())
                win.result = res_q
                win.schedule_tab.result = res_q
                win.schedule_tab.refresh()

                win.resize(900, 650)
                app.processEvents()
                self.assertEqual(
                    win.schedule_tab.wk_splitter.orientation(),
                    QtCore.Qt.Orientation.Vertical,
                    f"win={win.width()} tab={win.schedule_tab.width()} min={win.minimumSizeHint().width()}",
                )
            finally:
                win.close()
                win.deleteLater()

    def test_v13_k_ik_shared_pm_stamp_and_split_card(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.exporter import export_schedule_to_excel
        from dental_scheduler.models import (
            add_clinic_session,
            apply_doctor_schedule_template_to_cycle,
            compute_state_fingerprint,
            create_demo_state,
            extract_doctor_schedule_template,
            load_state,
            save_state,
            set_doctor_day_shifts,
        )
        from dental_scheduler.print_sheet import generate_printable_html, generate_qt_printable_html
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import solve_schedule

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.set_zoom_scale(1.0)
                win.resize(1440, 860)
                dlg_settings = win.open_settings_dialog(initial_tab=win.doctor_maint_tab, show_modal=False)
                dm = win.doctor_maint_tab
                dm.edit_lock_switch.setChecked(False)
                app.processEvents()

                # 1) PM_IK & PM_EVE_IK visible ONLY for Dr.K; hidden when switching to Dr.C
                dm._select_doctor("K")
                app.processEvents()
                self.assertFalse(dm._stamp_radios["PM_IK"].isHidden())
                self.assertFalse(dm._stamp_radios["PM_EVE_IK"].isHidden())

                dm._select_doctor("C")
                app.processEvents()
                self.assertTrue(dm._stamp_radios["PM_IK"].isHidden())
                self.assertTrue(dm._stamp_radios["PM_EVE_IK"].isHidden())

                # 2) Stamp 2027-01-04 (Mon) with PM_EVE_IK for Dr.K -> PM has ik_shared=True, EVE has ik_shared=False,
                #    AND unlocked 2027-01-04_PM_I is automatically removed (never duplicated).
                self.assertIsNotNone(win.state.get_clinic("2027-01-04_PM_I"))
                fp_before_ik = compute_state_fingerprint(win.state)
                dm._select_doctor("K")
                dm._stamp_radios["PM_EVE_IK"].setChecked(True)
                dm._stamp_date("2027-01-04")
                app.processEvents()

                k_pm = win.state.get_clinic("2027-01-04_PM_K")
                k_eve = win.state.get_clinic("2027-01-04_EVE_K")
                self.assertIsNotNone(k_pm)
                self.assertIsNotNone(k_eve)
                self.assertTrue(k_pm.ik_shared)
                self.assertFalse(k_eve.ik_shared)
                self.assertIsNone(win.state.get_clinic("2027-01-04_PM_I"))
                self.assertIn("I/K", dm._cell_labels["2027-01-04"][1].text())

                # P2 #8: Toggling ik_shared alone preserves compute_state_fingerprint
                fp_ik_true = compute_state_fingerprint(win.state)
                k_pm.ik_shared = False
                fp_ik_false = compute_state_fingerprint(win.state)
                self.assertEqual(fp_ik_true, fp_ik_false)
                k_pm.ik_shared = True

                # P1 #2 lock guard & atomic batch rollback:
                lock_test_st = create_demo_state()
                lock_test_st.get_clinic("2027-01-04_PM_I").locked_assistants = ["Lily"]
                with self.assertRaises(ValueError):
                    set_doctor_day_shifts(lock_test_st, "K", "2027-01-04", {"PM", "EVE"}, pm_ik_shared=True)

                # Batch apply Mondays via DoctorMaintenanceTab when 1/4 Dr.I PM is locked must roll back 12/28 too
                orig_state_snap = copy.deepcopy(win.state.to_dict())
                win.state.get_clinic("2027-01-04_PM_I")  # already removed above -> test on lock_test_st in a fresh window/tab
                saved_orig = win.state
                try:
                    win.state = lock_test_st
                    dm._select_doctor("K")
                    dm._stamp_radios["PM_EVE_IK"].setChecked(True)
                    dm._weekday_radios[0].setChecked(True)
                    before_snap = copy.deepcopy(lock_test_st.to_dict())
                    dm._batch_apply_weekdays()
                    self.assertEqual(lock_test_st.to_dict(), before_snap)
                finally:
                    win.state = saved_orig
                del orig_state_snap

                # P2 #1 & #3: add_clinic_session("I", "PM") clears Dr.K PM ik_shared; bad day_offset preserves cycle clinics
                tmp_add_st = create_demo_state()
                set_doctor_day_shifts(tmp_add_st, "K", "2027-01-04", {"PM", "EVE"}, pm_ik_shared=True)
                self.assertTrue(tmp_add_st.get_clinic("2027-01-04_PM_K").ik_shared)
                add_clinic_session(tmp_add_st, "2027-01-04", "PM", "I")
                self.assertFalse(tmp_add_st.get_clinic("2027-01-04_PM_K").ik_shared)

                bad_tpl = {
                    "cycle_clinics": [
                        {"day_offset": "bad", "period": "PM", "doctor_code": "K", "ik_shared": True}
                    ]
                }
                before_cnt = len(tmp_add_st.clinics)
                apply_doctor_schedule_template_to_cycle(tmp_add_st, bad_tpl, target_cycle_index=1, replace_existing=True)
                self.assertEqual(len(tmp_add_st.clinics), before_cnt)

                # 3) Survives save_state/load_state and template round-trip
                save_state(win.state, str(root / "state.json"))
                reloaded = load_state(str(root / "state.json"))
                self.assertTrue(reloaded.get_clinic("2027-01-04_PM_K").ik_shared)
                tpl = extract_doctor_schedule_template(reloaded, cycle_index=1)
                c2_state = create_demo_state()
                apply_doctor_schedule_template_to_cycle(c2_state, tpl, target_cycle_index=2, replace_existing=True)
                self.assertTrue(c2_state.get_clinic("2027-02-01_PM_K").ik_shared)

                dlg_settings.close()

                # 4) Solve behaves identically to normal Dr.K clinic (4 staff, counts as 1 clinic)
                res = solve_schedule(win.state, time_limit_sec=6.0, solve_mode="trial")
                win.apply_manual_result(res)
                assigned_k_pm = res.clinic_assignments.get("2027-01-04_PM_K", [])
                self.assertGreaterEqual(len(assigned_k_pm), 4)

                win.schedule_tab.focus_week("2027-01-03")
                app.processEvents()
                grid_texts = [
                    lbl.text()
                    for lbl in win.schedule_tab.wk_grid.parentWidget().findChildren(QtWidgets.QLabel)
                ]
                self.assertTrue(any("I+K 共用診" in t for t in grid_texts))

                # 5) Print HTML, native Qt Print HTML, and Excel workbook all carry shared-clinic marker
                html = generate_printable_html(win.state, win.result, week_keys=["2027-01-03"])
                self.assertIn("ik-shared-cell", html)
                self.assertIn("Dr.I", html)
                qt_html = generate_qt_printable_html(win.state, win.result, week_keys=["2027-01-03"])
                self.assertIn("Dr.I／Dr.K 共用", qt_html)
                xlsx_path = root / "ik_shared.xlsx"
                export_schedule_to_excel(win.state, win.result, str(xlsx_path))
                import openpyxl
                wb = openpyxl.load_workbook(str(xlsx_path), data_only=True)
                wb_text = "\n".join(
                    str(v)
                    for ws in wb.worksheets
                    for row in ws.iter_rows(values_only=True)
                    for v in row
                    if v is not None
                )
                self.assertIn("Dr.I／Dr.K 共用", wb_text)
            finally:
                win.close()
                win.deleteLater()

    def test_v13_finalized_clinic_rules_holidays_surplus11_ruby_lily_cap(self):
        import sys
        from unittest import mock
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            add_clinic_session,
            are_counting_rules_confirmed,
            compute_assistant_week_quota,
            compute_state_fingerprint,
            create_demo_state,
            default_counting_rules,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            set_national_holiday,
            set_week_locked,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) All clinic counting rules & surplus-11 release default True
        cr = default_counting_rules()
        self.assertTrue(cr["holiday_open_policy_confirmed"])
        self.assertTrue(cr["whole_week_leave_policy_confirmed"])
        self.assertTrue(cr["allow_surplus_11_proviso"])
        st_demo = create_demo_state()
        self.assertTrue(are_counting_rules_confirmed(st_demo))
        self.assertFalse(st_demo.assistants["Linda"].active)
        self.assertEqual(st_demo.assistants["Ruby"].weekly_target_clinics, 10)
        self.assertEqual(st_demo.assistants["Lily"].weekly_target_clinics, 10)

        # 2) Holidays: 3 holidays = -6 clinics; 6 holidays = 0 clinics
        wds = week_workdates_mon_sat("2027-01-03")
        for d_hol in wds[:3]:
            set_national_holiday(st_demo, d_hol, True, "國假")
        q3 = compute_assistant_week_quota(st_demo, st_demo.assistants["Aria"], "2027-01-03")
        self.assertEqual(q3.holiday_credit, 6)
        self.assertEqual(q3.required_clinics, 6)
        for d_hol in wds[3:]:
            set_national_holiday(st_demo, d_hol, True, "國假")
        q6 = compute_assistant_week_quota(st_demo, st_demo.assistants["Aria"], "2027-01-03")
        self.assertEqual(q6.holiday_credit, 12)
        self.assertEqual(q6.required_clinics, 0)

        # 3) Ruby/Lily (can_evening=False, cap=10) with 2 offs -> 4 available days -> passes formal at 8 clinics;
        #    with 1 off -> 5 available days -> fills full 10 clinics; single-clinic Sat AM does not contradict >=2/day
        st_rl = AppState(
            year=2027,
            month=1,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "C": DoctorRule(code="C", name="張齡之", color="#9333EA", min_staff=1, desired_staff=1, min_independent=1),
            },
            assistants={
                "Ruby": Assistant(
                    name="Ruby",
                    active=True,
                    is_independent=True,
                    can_evening=False,
                    weekly_target_clinics=10,
                    qualified_doctors=["C"],
                ),
            },
        )
        for d_s in wds[:5]:
            add_clinic_session(st_rl, d_s, "AM", "C", "09:00", "12:00")
            add_clinic_session(st_rl, d_s, "PM", "C", "14:00", "17:00")
        add_clinic_session(st_rl, wds[5], "AM", "C", "09:00", "12:00")  # Single-clinic Sat AM
        set_assistant_scheduled_off(st_rl.assistants["Ruby"], wds[0], True)
        set_week_locked(st_rl, "2027-01-03", True)
        res_rl2 = solve_schedule(st_rl, time_limit_sec=6.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_rl2.formal_passed, res_rl2.formal_status_message)
        self.assertEqual(res_rl2.assistant_stats["Ruby"].sun_sat_weekly_clinics["2027-01-03"], 8)

        add_clinic_session(st_rl, wds[5], "PM", "C", "14:00", "17:00")  # Now 5 days * 2 = 10 reachable
        res_rl10 = solve_schedule(st_rl, time_limit_sec=6.0, solve_mode="formal", target_week_keys=["2027-01-03"])
        self.assertTrue(res_rl10.formal_passed, res_rl10.formal_status_message)
        self.assertEqual(res_rl10.assistant_stats["Ruby"].sun_sat_weekly_clinics["2027-01-03"], 10)

        # 4) Post-solve popup shows concise 12-not-full / negative-target hints when present
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=True)
            try:
                win._solve_show_popup = True
                res_pop = solve_schedule(win.state, time_limit_sec=4.0, solve_mode="trial", target_week_keys=["2027-01-03"])
                res_pop.weekly_quota_rows = [
                    {
                        "assistant_name": "Aria",
                        "week_key": "2027-01-03",
                        "required_clinics": 12,
                        "actual_clinics": 11,
                        "proviso_11_applied": True,
                        "negative_target": False,
                    },
                    {
                        "assistant_name": "Mia",
                        "week_key": "2027-01-03",
                        "required_clinics": 0,
                        "actual_clinics": 0,
                        "proviso_11_applied": False,
                        "negative_target": True,
                    },
                ]
                fp_pop = compute_state_fingerprint(win.state, res_pop.target_week_keys)
                res_pop.input_fingerprint = fp_pop
                with mock.patch.object(QtWidgets.QMessageBox, "information") as m_info:
                    win._on_worker_finished(2027, 1, fp_pop, res_pop, None)
                self.assertEqual(m_info.call_count, 1)
                pop_msg = m_info.call_args[0][2]
                self.assertIn("AI 已完成初步排班，請開始人工微調，AI 不會介入。", pop_msg)
                self.assertIn("12 診未排滿", pop_msg)
                self.assertIn("已歸 0 不排診", pop_msg)
            finally:
                win.close()
                win.deleteLater()

    def test_v14_ui_ux_improvements_verification(self):
        import copy
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            ClinicSession,
            DoctorRule,
            add_clinic_session,
            create_demo_state,
            save_state,
            set_assistant_cycle_locked,
            set_assistant_scheduled_off,
            set_week_locked,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import (
            compute_gap_shortage_totals,
            evaluate_manual_clinic_assignment,
            rebuild_result_after_manual_edits,
            solve_schedule,
        )

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules={
                    "K": DoctorRule(code="K", name="郭俊良", color="#15803D", min_staff=1, desired_staff=1, min_independent=1),
                    "C": DoctorRule(code="C", name="張齡之", color="#9333EA", min_staff=1, desired_staff=1, min_independent=1),
                },
                assistants={
                    "Aria": Assistant(name="Aria", active=True, is_independent=True, can_evening=True, qualified_doctors=["K", "C"]),
                    "Ruby": Assistant(name="Ruby", active=True, is_independent=True, can_evening=False, weekly_target_clinics=10, qualified_doctors=["K", "C"]),
                    "Mia": Assistant(name="Mia", active=True, is_independent=True, can_evening=True, qualified_doctors=["K", "C"]),
                },
            )
            wds = week_workdates_mon_sat("2027-01-03")
            for d_s in wds:
                add_clinic_session(st, d_s, "AM", "K", "09:00", "12:00")
                add_clinic_session(st, d_s, "PM", "K", "14:00", "17:00")
                if d_s != wds[-1]:
                    add_clinic_session(st, d_s, "EVE", "C", "18:00", "21:00")
            set_assistant_scheduled_off(st.assistants["Aria"], wds[0], True)
            set_assistant_scheduled_off(st.assistants["Ruby"], wds[0], True)
            set_assistant_scheduled_off(st.assistants["Mia"], wds[1], True)
            set_week_locked(st, "2027-01-03", True)

            # Build assignments where Aria=12, Ruby=10, Mia=12 (all quotas met!), yet wds[2]_EVE_C has min_staff=2 and 0 assigned (gap=1 clinic, 2 seats!)
            ca: dict[str, list[str]] = {c.id: [] for c in st.clinics}
            non_gap_k = [c for c in st.clinics if c.doctor_code == "K"]
            # Give Aria 12 on wds[1..5]
            for c in [x for x in non_gap_k if x.date != wds[0]][:10]:
                ca[c.id].append("Aria")
            for d_s in wds[1:3]:
                ca[f"{d_s}_EVE_C"].append("Aria")
            # Give Ruby 10 AM/PM on wds[1..5]
            for d_s in wds[1:6]:
                ca[f"{d_s}_AM_K"].append("Ruby")
                ca[f"{d_s}_PM_K"].append("Ruby")
            # Give Mia 12 on wds[0,2,3,4,5] leaving wds[2]_EVE_C empty!
            for d_s in (wds[0], wds[2], wds[3], wds[4], wds[5]):
                ca[f"{d_s}_AM_K"].append("Mia")
                ca[f"{d_s}_PM_K"].append("Mia")
            ca[f"{wds[0]}_EVE_C"].append("Mia")
            ca[f"{wds[3]}_EVE_C"].append("Mia")
            # Clear wds[2]_EVE_C and require min_staff=2 so ONLY wds[2]_EVE_C has missing 2 seats!
            st.get_clinic(f"{wds[2]}_EVE_C").min_staff = 2
            st.get_clinic(f"{wds[2]}_EVE_C").desired_staff = 2
            ca[f"{wds[2]}_EVE_C"] = []
            # Remove Aria's extra EVE on wds[2] and replace on wds[4]_EVE_C so Aria still has 12!
            ca[f"{wds[4]}_EVE_C"].append("Aria")

            res = rebuild_result_after_manual_edits(
                st, None, ca, target_week_keys=["2027-01-03"], validate_assignments=False
            )
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.resize(1440, 900)
                win.show()
                win.schedule_tab.focus_week("2027-01-03")
                app.processEvents()

                # 1) Assistant quotas met + clinic gap still present -> NEVER claim full completion!
                gap_c, gap_s = compute_gap_shortage_totals(win.result.gaps)
                self.assertEqual(gap_c, 1)
                self.assertEqual(gap_s, 2)
                self.assertIn("已人工調整", win.optimality_badge.text())
                self.assertNotIn("人工確認班表", win.optimality_badge.text())
                self.assertIn("缺人診次：1 診", win.summary_badge.text())
                self.assertIn("缺 2 人次", win.summary_badge.text())
                self.assertIn("缺人診次：1 診", win.btn_gap_shortcut.text())
                self.assertIn("本週助理目標班數已達標", win.schedule_tab.weekly_all_clear_lbl.text())
                self.assertIn("待補人", win.schedule_tab.weekly_all_clear_lbl.text())

                # 2) Auto-narrowed sidebar + manual expand stays expanded across refreshes
                self.assertTrue(win.schedule_tab._summary_compact_mode)
                win.schedule_tab.btn_toggle_summary.click()
                app.processEvents()
                self.assertFalse(win.schedule_tab._summary_compact_mode)
                self.assertEqual(win.schedule_tab._summary_user_override, True)
                win.schedule_tab.refresh()
                app.processEvents()
                self.assertFalse(win.schedule_tab._summary_compact_mode)

                # 3) Unified cross-year cycle selector & week scope display (never bare "2027 年 1 月")
                self.assertIn("第 1 週期", win.month_cb.currentText())
                self.assertIn("2026/12/27–2027/1/23", win.month_cb.currentText())
                self.assertTrue(win.cycle_status_pill.isHidden())
                self.assertTrue(win.schedule_tab.week_meta_lbl.isVisible())
                self.assertIn("2027/1/3–1/9", win.schedule_tab.week_meta_lbl.text())

                # 4) Redundant sidebar red button removed; direct gap entry from main screen -> locate gap -> rule warnings allow manual override while overlap stays blocked
                self.assertFalse(hasattr(win.schedule_tab, "btn_open_gaps_from_sidebar"))
                self.assertFalse(hasattr(win.schedule_tab, "btn_manual_fill"))
                self.assertFalse(hasattr(win.schedule_tab, "open_manual_fill_dialog"))
                win.btn_gap_shortcut.click()
                app.processEvents()
                self.assertTrue(win.settings_dialog.isVisible())
                self.assertIs(win.settings_tabs.currentWidget(), win.gaps_tab)
                self.assertEqual(win.gaps_tab.kpi_labels["gaps"].text(), "1 診（缺 2 人次）")

                cell_dlg = win.gaps_tab._trigger_locate_selected_gap()
                self.assertIsNotNone(cell_dlg)
                app.processEvents()
                self.assertTrue(cell_dlg.isVisible())
                try:
                    # Ruby has can_evening=False on EVE -> warns ("coordinate_now") with enabled "⚠ 仍要排入" and allows leader override!
                    ev_ruby = evaluate_manual_clinic_assignment(
                        win.state, f"{wds[2]}_EVE_C", "Ruby", current_assignments=win.result.clinic_assignments
                    )
                    self.assertEqual(ev_ruby["category"], "coordinate_now")
                    self.assertFalse(ev_ruby["manual_blocked"])
                    ruby_row = next(
                        r for r in range(cell_dlg.cand_table.rowCount())
                        if cell_dlg.cand_table.item(r, 0).text().startswith("Ruby")
                    )
                    self.assertTrue(cell_dlg.cand_table.cellWidget(ruby_row, 3).isEnabled())
                    self.assertIn("仍要排入", cell_dlg.cand_table.cellWidget(ruby_row, 3).text())
                    cell_dlg.cand_table.selectRow(ruby_row)
                    app.processEvents()
                    self.assertIn("Ruby", cell_dlg.reason_detail_lbl.text())
                    self.assertIn("晚診", cell_dlg.reason_detail_lbl.text())
                    self.assertIsNotNone(cell_dlg.add_assistant("Ruby", allow_override=True))
                    self.assertIn("Ruby", win.result.clinic_assignments.get(f"{wds[2]}_EVE_C", []))

                    # Simultaneous overlap ALSO shows clear side warning ("coordinate_now", manual_blocked=False) so leader can override!
                    st_ov = copy.deepcopy(win.state)
                    c_ov = add_clinic_session(st_ov, wds[2], "EVE", "K", "18:00", "21:00")
                    ca_ov = copy.deepcopy(win.result.clinic_assignments)
                    ca_ov[c_ov.id] = ["Mia"]
                    ev_ov = evaluate_manual_clinic_assignment(
                        st_ov, f"{wds[2]}_EVE_C", "Mia", current_assignments=ca_ov
                    )
                    self.assertEqual(ev_ov["category"], "coordinate_now")
                    self.assertFalse(ev_ov["manual_blocked"])
                    self.assertTrue(any("時段重疊" in w for w in ev_ov["overridable_rule_errors"]))

                    # Fixed closed slot (Sunday) stays strictly blocked
                    sun_id = f"{wds[0].replace(wds[0][-2:], f'{int(wds[0][-2:]) - 1:02d}')}_AM_C"
                    st_ov.clinics.append(
                        ClinicSession(id=sun_id, date=sun_id.split("_")[0], period="AM", doctor_code="C", start_time="09:00", end_time="12:00")
                    )
                    ev_sun = evaluate_manual_clinic_assignment(st_ov, sun_id, "Mia", current_assignments=ca_ov)
                    self.assertEqual(ev_sun["category"], "blocked")
                    self.assertTrue(ev_sun["manual_blocked"])
                finally:
                    cell_dlg.close()
                    cell_dlg.deleteLater()

                # 5) CalendarTab cleanup: no per-cell "已鎖定", filter bar counts, missing weeks & filled-not-locked
                st_cal = create_demo_state()
                for d_s in ["2026-12-28", "2027-01-04", "2027-01-11", "2027-01-18"]:
                    set_assistant_scheduled_off(st_cal.assistants["Aria"], d_s, True)
                    set_assistant_scheduled_off(st_cal.assistants["Mia"], d_s, True)
                set_assistant_cycle_locked(st_cal, "Aria", 1, True)
                win.state = st_cal
                win.refresh_all()
                win.tabs.setCurrentWidget(win.calendar_tab)
                app.processEvents()

                cal = win.calendar_tab
                self.assertTrue(all(w["lock_lbl"].isHidden() for w in cal._leave_cell_widgets.values()))
                self.assertIn("已送出 (1)", cal.btn_roster_filter_submitted.text())
                self.assertIn("未完成 (9)", cal.btn_roster_filter_incomplete.text())

                tbl = cal.team_leave_overview_table
                self.assertLessEqual(tbl.height(), 130)
                self.assertGreaterEqual(tbl.height(), 76)
                unlocked_idxs = [r for r in range(tbl.rowCount()) if "未鎖定" in tbl.item(r, 1).text()]
                locked_idxs = [r for r in range(tbl.rowCount()) if "已鎖定" in tbl.item(r, 1).text()]
                self.assertTrue(unlocked_idxs and locked_idxs)
                self.assertLess(max(unlocked_idxs), min(locked_idxs))
                status_by_name = {
                    tbl.item(r, 0).text(): tbl.item(r, 1).text()
                    for r in range(tbl.rowCount())
                }
                self.assertIn("已送出", status_by_name["Aria"])
                self.assertIn("已填完・未送出", status_by_name["Mia"])
                self.assertIn("缺 W1、W2、W3、W4", status_by_name["Emily"])

                # Check 3 responsive sizes (1440x900, 1920x1080, 1536x864) do not clip
                win.tabs.setCurrentWidget(win.schedule_tab)
                for w_px, h_px in ((1440, 900), (1920, 1080), (1536, 864)):
                    win.resize(w_px, h_px)
                    app.processEvents()
                    self.assertLessEqual(win.minimumSizeHint().width(), w_px)
                    self.assertLessEqual(win.minimumSizeHint().height(), h_px)
            finally:
                win.close()
                win.deleteLater()

    def test_v14_codex_round1_fixes(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            add_clinic_session,
            save_state,
            set_assistant_annual_leave,
            set_assistant_scheduled_off,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import evaluate_manual_clinic_assignment, rebuild_result_after_manual_edits

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules={
                    "C": DoctorRule(code="C", name="張齡之", color="#9333EA", min_staff=1, desired_staff=1, min_independent=1),
                },
                assistants={
                    "Aria": Assistant(name="Aria", active=True, is_independent=True, can_evening=True, qualified_doctors=["C"]),
                    "Ruby": Assistant(name="Ruby", active=True, is_independent=True, can_evening=False, weekly_target_clinics=10, qualified_doctors=["C"]),
                },
                clinics=[],
                unavailabilities=[],
            )
            wds1 = week_workdates_mon_sat("2027-01-03")
            wds2 = week_workdates_mon_sat("2027-01-10")
            c_mon_eve = add_clinic_session(st, wds1[0], "EVE", "C", "18:00", "21:00")
            c_tue_am = add_clinic_session(st, wds1[1], "AM", "C", "09:00", "12:00")
            add_clinic_session(st, wds2[0], "AM", "C", "09:00", "12:00")
            set_assistant_scheduled_off(st.assistants["Aria"], wds1[0], True)
            res = rebuild_result_after_manual_edits(st, None, {c_mon_eve.id: [], c_tue_am.id: []}, target_week_keys=["2027-01-03"])
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) Accepted Ruby EVE override does NOT block subsequent available addition of Aria on Tue AM
                d1 = win.schedule_tab.open_clinic_cell_editor(c_mon_eve.id, show_modal=False)
                try:
                    self.assertIsNotNone(d1.add_assistant("Ruby", allow_override=True))
                finally:
                    d1.close()
                    d1.deleteLater()
                d2 = win.schedule_tab.open_clinic_cell_editor(c_tue_am.id, show_modal=False)
                try:
                    self.assertIsNotNone(d2.add_assistant("Aria"))
                    self.assertIn("Aria", win.result.clinic_assignments.get(c_tue_am.id, []))
                finally:
                    d2.close()
                    d2.deleteLater()

                # 2) GapsTab current-week filter on unsolved week does NOT manufacture fake shortfalls
                win.gaps_tab.set_focus_week("2027-01-10")
                win.gaps_tab.chk_filter_current_week.setChecked(True)
                app.processEvents()
                self.assertEqual(win.gaps_tab.quota_shortfall_table.rowCount(), 0)
                self.assertEqual(win.gaps_tab.kpi_labels["shortfalls"].text(), "0 班")
                win.gaps_tab.chk_filter_current_week.setChecked(False)

                # 3) GapsTab recomputes fresh quotas when stale (annual leave added -> Aria req drops 12 -> 10)
                set_assistant_annual_leave(win.state.assistants["Aria"], wds1[2], True)
                win.gaps_tab.chk_only_shortfalls.setChecked(False)
                win.gaps_tab.refresh()
                aria_q = next(r for r in win.gaps_tab._quota_rows if r["assistant_name"] == "Aria")
                self.assertEqual(aria_q["required_clinics"], 10)

                # 4) release_leave_and_recheck rolls back leave changes if save_current_state fails
                ev_leave = evaluate_manual_clinic_assignment(
                    win.state, c_mon_eve.id, "Aria", current_assignments=win.result.clinic_assignments
                )
                self.assertTrue(ev_leave["needs_leave_release"])
                d3 = win.schedule_tab.open_clinic_cell_editor(c_mon_eve.id, show_modal=False)
                orig_save = win.save_current_state
                win.save_current_state = lambda: False
                try:
                    self.assertFalse(d3.release_leave_and_recheck("Aria", ev_leave["leave_release_info"]))
                    self.assertIn(wds1[0], win.state.assistants["Aria"].scheduled_off_dates)
                finally:
                    win.save_current_state = orig_save
                    d3.close()
                    d3.deleteLater()
            finally:
                win.close()
                win.deleteLater()

    def test_v14_codex_round2_fixes(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            add_clinic_session,
            check_result_freshness,
            save_state,
            set_assistant_annual_leave,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import rebuild_result_after_manual_edits

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules={
                    "C": DoctorRule(code="C", name="張齡之", color="#9333EA", min_staff=1, desired_staff=1, min_independent=1),
                },
                assistants={
                    "Aria": Assistant(name="Aria", active=True, is_independent=True, can_evening=True, qualified_doctors=["C"]),
                    "Mia": Assistant(name="Mia", active=True, is_independent=True, can_evening=True, qualified_doctors=["C"]),
                },
                clinics=[],
                unavailabilities=[],
            )
            wds1 = week_workdates_mon_sat("2027-01-03")
            wds2 = week_workdates_mon_sat("2027-01-10")
            c_mon = add_clinic_session(st, wds1[0], "AM", "C", "09:00", "12:00")
            c_tue = add_clinic_session(st, wds1[1], "AM", "C", "09:00", "12:00")
            add_clinic_session(st, wds2[0], "AM", "C", "09:00", "12:00")
            res = rebuild_result_after_manual_edits(st, None, {c_mon.id: ["Aria"], c_tue.id: []}, target_week_keys=["2027-01-03"])
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) Unrelated addition does NOT certify carried leave conflict as fresh
                set_assistant_annual_leave(win.state.assistants["Aria"], wds1[0], True)
                d_tue = win.schedule_tab.open_clinic_cell_editor(c_tue.id, show_modal=False)
                try:
                    with self.assertRaises(ValueError):
                        d_tue.add_assistant("Mia")
                    self.assertEqual(check_result_freshness(win.state, win.result)[0], "stale")
                finally:
                    d_tue.close()
                    d_tue.deleteLater()

                # 2) Stale GapsTab recomputes newly added unstaffed clinic gap (does not report stale 0 診)
                set_assistant_annual_leave(win.state.assistants["Aria"], wds1[0], False)
                c_wed = add_clinic_session(win.state, wds1[2], "AM", "C", "09:00", "12:00")
                win.gaps_tab.refresh()
                self.assertEqual(win.gaps_tab.kpi_labels["gaps"].text(), "2 診（缺 2 人次）")
                self.assertEqual(win.gaps_tab.gap_table.rowCount(), 2)
                c_wed.cancelled = True

                # 3) Unsolved focused week in GapsTab reports "未求解" instead of "0 診" all-clear
                win.gaps_tab.set_focus_week("2027-01-10")
                win.gaps_tab.chk_filter_current_week.setChecked(True)
                app.processEvents()
                self.assertEqual(win.gaps_tab.kpi_labels["complete"].text(), "未納入本次求解")
                self.assertEqual(win.gaps_tab.kpi_labels["gaps"].text(), "未求解")
                self.assertIn("尚未納入本次局部求解", win.gaps_tab.gap_detail_lbl.text())
                win.gaps_tab.chk_filter_current_week.setChecked(False)

                # 4) Undo after leave change rebuilds fresh quotas (10 -> 12)
                set_assistant_annual_leave(win.state.assistants["Mia"], wds1[3], True)
                d_tue2 = win.schedule_tab.open_clinic_cell_editor(c_tue.id, show_modal=False)
                try:
                    d_tue2.add_assistant("Aria")
                finally:
                    d_tue2.close()
                    d_tue2.deleteLater()
                set_assistant_annual_leave(win.state.assistants["Mia"], wds1[3], False)
                self.assertTrue(win.schedule_tab.undo_last_manual_edit())
                self.assertEqual(check_result_freshness(win.state, win.result)[0], "fresh")
                mia_q = next(r for r in win.result.weekly_quota_rows if r["assistant_name"] == "Mia")
                self.assertEqual(mia_q["required_clinics"], 12)
            finally:
                win.close()
                win.deleteLater()

    def test_v14_codex_round3_fixes(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            add_clinic_session,
            check_result_freshness,
            save_state,
            set_assistant_annual_leave,
            week_workdates_mon_sat,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import rebuild_result_after_manual_edits

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                pending_dates=[],
                doctor_rules={
                    "C": DoctorRule(code="C", name="張齡之", color="#9333EA", min_staff=1, desired_staff=1, min_independent=1),
                },
                assistants={
                    "Aria": Assistant(name="Aria", active=True, is_independent=True, can_evening=True, qualified_doctors=["C"]),
                    "Mia": Assistant(name="Mia", active=True, is_independent=True, can_evening=True, qualified_doctors=["C"]),
                },
                clinics=[],
                unavailabilities=[],
            )
            wds1 = week_workdates_mon_sat("2027-01-03")
            wds2 = week_workdates_mon_sat("2027-01-10")
            c_am = add_clinic_session(st, wds1[0], "AM", "C", "09:00", "12:00")
            c_pm = add_clinic_session(st, wds1[0], "PM", "C", "14:00", "17:00")
            c_w2 = add_clinic_session(st, wds2[0], "AM", "C", "09:00", "12:00")
            res = rebuild_result_after_manual_edits(
                st, None, {c_am.id: ["Aria"], c_pm.id: ["Aria"], c_w2.id: []}, target_week_keys=["2027-01-03", "2027-01-10"]
            )
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) Filtered completion KPI uses focused week's clinic count, not whole-result total
                win.gaps_tab.set_focus_week("2027-01-03")
                win.gaps_tab.chk_filter_current_week.setChecked(True)
                app.processEvents()
                self.assertEqual(win.gaps_tab.kpi_labels["complete"].text(), "2 / 2 診")
                self.assertEqual(win.gaps_tab.kpi_labels["gaps"].text(), "0 診")
                win.gaps_tab.chk_filter_current_week.setChecked(False)

                # 2) Incremental removal of multiple conflicts works and stays stale until last conflict removed
                d_am = win.schedule_tab.open_clinic_cell_editor(c_am.id, show_modal=False)
                d_pm = win.schedule_tab.open_clinic_cell_editor(c_pm.id, show_modal=False)
                try:
                    set_assistant_annual_leave(win.state.assistants["Aria"], wds1[0], True)
                    self.assertIsNotNone(d_am.remove_assistant("Aria"))
                    self.assertNotIn("Aria", win.result.clinic_assignments.get(c_am.id, []))
                    self.assertEqual(check_result_freshness(win.state, win.result)[0], "stale")

                    self.assertIsNotNone(d_pm.remove_assistant("Aria"))
                    self.assertNotIn("Aria", win.result.clinic_assignments.get(c_pm.id, []))
                    self.assertEqual(check_result_freshness(win.state, win.result)[0], "fresh")

                    # 3) Undo into a leave-conflicting snapshot refuses instead of certifying fresh
                    self.assertFalse(win.schedule_tab.undo_last_manual_edit())
                    self.assertNotIn("Aria", win.result.clinic_assignments.get(c_pm.id, []))
                finally:
                    d_am.close()
                    d_am.deleteLater()
                    d_pm.close()
                    d_pm.deleteLater()
            finally:
                win.close()
                win.deleteLater()

    def test_cell_editor_purple_leave_redirects_to_calendar_without_mutating(self):
        import sys
        from unittest import mock
        from PySide6 import QtWidgets
        from dental_scheduler.models import (
            AppState,
            Assistant,
            DoctorRule,
            add_clinic_session,
            save_state,
            week_workdates_mon_sat,
            weeks_in_cycle,
        )
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import rebuild_result_after_manual_edits

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            w1_dates = week_workdates_mon_sat("2026-12-27")
            target_date = w1_dates[1]  # 2026-12-29 (Tue, cross-year inside 2027-01 cycle 1)
            st = AppState(
                year=2027,
                month=1,
                is_demo_data=False,
                pending_dates=[],
                assistants={
                    "Lily": Assistant(
                        name="Lily",
                        active=True,
                        is_independent=True,
                        can_evening=True,
                        qualified_doctors=["K"],
                        scheduled_off_dates=[target_date],
                    ),
                    "Emily": Assistant(
                        name="Emily",
                        active=True,
                        is_independent=True,
                        can_evening=True,
                        qualified_doctors=["K"],
                    ),
                },
                doctor_rules={
                    "K": DoctorRule(code="K", name="郭俊良", color="#2563EB", min_staff=2, desired_staff=2, min_independent=1),
                },
                clinics=[],
                unavailabilities=[],
            )
            c_eve = add_clinic_session(st, target_date, "EVE", "K", "18:00", "21:00")
            cyc1_weeks = weeks_in_cycle(1)
            res = rebuild_result_after_manual_edits(
                st, None, {c_eve.id: ["Emily"]}, target_week_keys=cyc1_weeks
            )
            st.last_result = res.to_dict()
            save_state(st, str(root / "state.json"))

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # Simulate restrictive roster filter & open settings dialog before redirect
                win.calendar_tab._set_roster_filter("incomplete")
                win.settings_dialog.show()
                app.processEvents()

                dlg = win.schedule_tab.open_clinic_cell_editor(c_eve.id, show_modal=False)
                self.assertIsNotNone(dlg)
                try:
                    lily_row = -1
                    for r in range(dlg.cand_table.rowCount()):
                        it0 = dlg.cand_table.item(r, 0)
                        if it0 is not None and it0.text().startswith("Lily"):
                            lily_row = r
                            break
                    self.assertGreaterEqual(lily_row, 0)
                    rem_it = dlg.cand_table.item(lily_row, 2)
                    self.assertIsNotNone(rem_it)
                    self.assertTrue(rem_it.text().startswith("📞"))
                    btn = dlg.cand_table.cellWidget(lily_row, 3)
                    self.assertIsInstance(btn, QtWidgets.QPushButton)
                    self.assertEqual(btn.text(), "🗓️ 前往協調排假")

                    # Clicking purple button does NOT delete leave and does NOT force-assign Lily
                    btn.click()
                    app.processEvents()
                    self.assertIn(target_date, win.state.assistants["Lily"].scheduled_off_dates)
                    self.assertNotIn("Lily", win.result.clinic_assignments.get(c_eve.id, []))
                    self.assertIs(win.tabs.currentWidget(), win.calendar_tab)
                    self.assertEqual(win.calendar_tab._calendar_mode, "assistant")
                    self.assertEqual(win.calendar_tab.get_selected_date(), target_date)
                    self.assertEqual(win.calendar_tab._selected_assistant_name, "Lily")
                    self.assertEqual(win.calendar_tab._roster_filter, "all")
                    self.assertFalse(win.settings_dialog.isVisible())
                finally:
                    dlg.close()
                    dlg.deleteLater()

                # When popup is enabled and user clicks 取消, stay on ScheduleTab and keep leave untouched
                win.tabs.setCurrentWidget(win.schedule_tab)
                win.show_error_popup = True
                dlg2 = win.schedule_tab.open_clinic_cell_editor(c_eve.id, show_modal=False)
                self.assertIsNotNone(dlg2)
                try:
                    with mock.patch("dental_scheduler.qt_ui.schedule_tab.QtWidgets.QMessageBox") as mock_mb:
                        fake_box = mock_mb.return_value
                        go_btn = object()
                        cancel_btn = object()
                        fake_box.addButton.side_effect = [go_btn, cancel_btn]
                        fake_box.clickedButton.return_value = cancel_btn
                        ok = dlg2.coordinate_leave_in_calendar(
                            "Lily",
                            {"date": target_date, "has_scheduled_off": True, "has_annual_leave": False},
                        )
                        self.assertFalse(ok)
                        self.assertIn(target_date, win.state.assistants["Lily"].scheduled_off_dates)
                        self.assertIs(win.tabs.currentWidget(), win.schedule_tab)
                finally:
                    dlg2.close()
                    dlg2.deleteLater()
            finally:
                win.close()
                win.deleteLater()


class TestSwarmFeatureRegressions(unittest.TestCase):
    """Focused regressions for responsive print preview, 2-day leave lock, blank duty/counter row, and Settings toolbar."""

    def test_print_preview_dynamic_sizing_and_toolbar_wrap(self):
        import sys
        from PySide6 import QtCore, QtGui, QtWidgets
        from dental_scheduler.qt_ui.print_preview import PrintPreviewDialog, _FlowLayout

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=6.0, solve_mode="trial")

        parent = QtWidgets.QMainWindow()
        screen = parent.screen() or QtGui.QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        target_w = min(avail.width() - 80, 1080)
        target_h = min(avail.height() - 60, 640)
        parent.resize(target_w, target_h)
        parent.show()
        app.processEvents()
        try:
            dlg = PrintPreviewDialog(parent, st, res, allow_stale=True)
            dlg.show()
            app.processEvents()
            try:
                self.assertIsInstance(dlg._week_bar_layout, _FlowLayout)
                self.assertLess(dlg.minimumSizeHint().width(), 600)
                self.assertLessEqual(dlg.width(), avail.width())
                self.assertLessEqual(dlg.height(), avail.height())
                self.assertEqual(dlg.width(), parent.width())
                self.assertEqual(dlg.height(), parent.height())
                self.assertIn(None, dlg._week_btns)
                self.assertIs(dlg._week_btns[None], dlg.all_btn)
                self.assertTrue(hasattr(dlg, "status_badge_lbl"))

                # Rebuild preserves static widgets and week button mapping
                orig_all = dlg.all_btn
                orig_badge = dlg.status_badge_lbl
                orig_keys = list(dlg._week_keys)
                dlg._rebuild_week_buttons()
                app.processEvents()
                self.assertIs(dlg.all_btn, orig_all)
                self.assertIs(dlg._week_btns[None], orig_all)
                self.assertIs(dlg.status_badge_lbl, orig_badge)
                for wk in orig_keys:
                    self.assertIn(wk, dlg._week_btns)
            finally:
                dlg.close()
                dlg.deleteLater()

            # Maximized parent -> PrintPreviewDialog inherits maximized state
            parent.showMaximized()
            app.processEvents()
            dlg_max = PrintPreviewDialog(parent, st, res, allow_stale=True)
            try:
                self.assertTrue(bool(dlg_max.windowState() & QtCore.Qt.WindowState.WindowMaximized))
                self.assertLess(dlg_max.minimumSizeHint().width(), 600)
            finally:
                dlg_max.close()
                dlg_max.deleteLater()
        finally:
            parent.close()
            parent.deleteLater()

        # parent=None fallback fits inside availableGeometry
        dlg_none = PrintPreviewDialog(None, st, res, allow_stale=True)
        try:
            self.assertLess(dlg_none.minimumSizeHint().width(), 600)
            self.assertLessEqual(dlg_none.width(), avail.width())
            self.assertLessEqual(dlg_none.height(), avail.height())
            self.assertGreaterEqual(dlg_none.width(), 560)
            self.assertGreaterEqual(dlg_none.height(), 420)
        finally:
            dlg_none.close()
            dlg_none.deleteLater()

        # Parent near bottom edge: decorated frameGeometry stays clamped inside availableGeometry
        from PySide6 import QtTest
        edge_parent = QtWidgets.QMainWindow()
        try:
            pw = min(avail.width() - 80, 1152)
            ph = min(avail.height() - 60, 661)
            edge_parent.resize(pw, ph)
            edge_parent.move(avail.x() + 100, avail.y() + max(0, avail.height() - ph - 10))
            edge_parent.show()
            QtTest.QTest.qWait(50)
            dlg_edge = PrintPreviewDialog(edge_parent, st, res, allow_stale=True)
            dlg_edge.show()
            QtTest.QTest.qWait(100)
            try:
                dlg_avail = (dlg_edge.screen() or screen).availableGeometry()
                fg = dlg_edge.frameGeometry()
                self.assertGreaterEqual(fg.top(), dlg_avail.top(), fg)
                self.assertLessEqual(fg.bottom(), dlg_avail.bottom(), fg)
                self.assertGreaterEqual(fg.left(), dlg_avail.left(), fg)
                self.assertLessEqual(fg.right(), dlg_avail.right(), fg)
            finally:
                dlg_edge.close()
                dlg_edge.deleteLater()
        finally:
            edge_parent.close()
            edge_parent.deleteLater()

    def test_assistant_leave_two_day_lock_threshold(self):
        import sys
        from unittest import mock
        from PySide6 import QtCore, QtTest, QtWidgets
        from dental_scheduler.models import is_assistant_cycle_locked
        from dental_scheduler.qt_ui.guided_portal import GuidedPortalWindow
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            save_state(st, root / "state.json")

            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                cal = win.calendar_tab
                win.tabs.setCurrentWidget(cal)
                cal.set_calendar_mode("assistant")
                cal.select_assistant("Aria")
                win.show()
                app.processEvents()

                # 0 days: disabled + visible lock_switch tooltip reflects 2-day rule
                self.assertTrue(cal.lock_switch.isVisible())
                self.assertFalse(cal.lock_switch.isEnabled())
                self.assertFalse(cal.btn_lock_week.isEnabled())
                self.assertIn("0/2 天", cal.btn_lock_week.toolTip())
                self.assertIn("0/2 天", cal.lock_switch.toolTip())

                # 1 day: still disabled
                cal._on_leave_cell_clicked("2026-12-28")
                app.processEvents()
                self.assertFalse(cal.lock_switch.isEnabled())
                self.assertFalse(cal.btn_lock_week.isEnabled())
                self.assertIn("1/2 天", cal.btn_lock_week.toolTip())
                self.assertIn("1/2 天", cal.lock_switch.toolTip())

                # 2 days across 2 weeks: enabled and locks cleanly via visible lock_switch
                cal._on_leave_cell_clicked("2027-01-05")
                app.processEvents()
                self.assertTrue(cal.lock_switch.isEnabled())
                self.assertTrue(cal.btn_lock_week.isEnabled())
                self.assertIn("2 天", cal.lock_switch.toolTip())
                self.assertIn("2/4 週", cal.lock_switch.toolTip())
                QtTest.QTest.mouseClick(cal.lock_switch, QtCore.Qt.MouseButton.LeftButton)
                app.processEvents()
                self.assertTrue(is_assistant_cycle_locked(win.state, "Aria", 1))
                aria_tip = cal._assistant_status_chips["Aria"].toolTip()
                self.assertIn("2 天排休", aria_tip)
                self.assertIn("2/4 週", aria_tip)
                self.assertNotIn("已完成 4 週排休", aria_tip)

                # 2 days in the SAME week (Mia): enabled and locks cleanly; chip reports 2 days & 1/4 week
                cal.select_assistant("Mia")
                cal._on_leave_cell_clicked("2027-01-04")
                cal._on_leave_cell_clicked("2027-01-06")
                app.processEvents()
                self.assertTrue(cal.lock_switch.isEnabled())
                self.assertTrue(cal.btn_lock_week.isEnabled())
                self.assertIn("2 天", cal.lock_switch.toolTip())
                self.assertIn("1/4 週", cal.lock_switch.toolTip())
                QtTest.QTest.mouseClick(cal.lock_switch, QtCore.Qt.MouseButton.LeftButton)
                app.processEvents()
                self.assertTrue(is_assistant_cycle_locked(win.state, "Mia", 1))
                mia_tip = cal._assistant_status_chips["Mia"].toolTip()
                self.assertIn("2 天排休", mia_tip)
                self.assertIn("1/4 週", mia_tip)
                self.assertNotIn("已完成 4 週排休", mia_tip)
            finally:
                win.close()
                win.deleteLater()

        # GuidedPortalWindow: strictly blocks 0 & 1 day (button disabled + returns False), locks at 2 days without confirmation
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            save_state(st, root / "state.json")
            portal = GuidedPortalWindow(state_dir=root, show_popups=True)
            try:
                portal.open_assistant("Aria")
                app.processEvents()
                # 0 days: strictly blocked
                self.assertFalse(portal.btn_submit_lock.isEnabled())
                with mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.warning") as mock_w0:
                    self.assertFalse(portal.submit_and_lock(confirm_partial=True))
                    self.assertEqual(mock_w0.call_count, 1)
                    self.assertIn("尚未選滿兩天排休", mock_w0.call_args.args[1])
                self.assertFalse(portal.submit_and_lock(confirm_partial=False))
                self.assertFalse(is_assistant_cycle_locked(portal.state, "Aria", 1))

                # 1 day: still strictly blocked even with show_popups=False or confirm_partial=False
                portal.click_date("2026-12-28")
                app.processEvents()
                self.assertFalse(portal.btn_submit_lock.isEnabled())
                with mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.warning") as mock_w1:
                    self.assertFalse(portal.submit_and_lock(confirm_partial=True))
                    self.assertEqual(mock_w1.call_count, 1)
                self.assertFalse(portal.submit_and_lock(confirm_partial=False))
                portal.show_popups = False
                self.assertFalse(portal.submit_and_lock(confirm_partial=True))
                portal.show_popups = True
                self.assertFalse(is_assistant_cycle_locked(portal.state, "Aria", 1))

                # Add 2nd day in another week -> button enabled, locks directly with zero partial-warning popup
                portal.click_date("2027-01-05")
                app.processEvents()
                self.assertTrue(portal.btn_submit_lock.isEnabled())
                self.assertIn("2 天", portal.summary_progress_lbl.text())
                self.assertIn("2/4 週", portal.summary_progress_lbl.text())
                with mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.question") as mock_q2, \
                     mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.information") as mock_i2:
                    self.assertTrue(portal.submit_and_lock(confirm_partial=True))
                    mock_q2.assert_not_called()
                    mock_i2.assert_called_once()
                self.assertTrue(is_assistant_cycle_locked(portal.state, "Aria", 1))

                # Mia: 2 days in the same week -> summary clearly says 2 天 & 1/4 週 (both unlocked & locked)
                portal.open_assistant("Mia")
                portal.click_date("2027-01-04")
                with mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.warning") as mock_w3:
                    portal.click_date("2027-01-06")
                    mock_w3.assert_called_once()
                app.processEvents()
                self.assertTrue(portal.btn_submit_lock.isEnabled())
                self.assertIn("2 天", portal.summary_progress_lbl.text())
                self.assertIn("1/4 週", portal.summary_progress_lbl.text())
                with mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.question") as mock_q3, \
                     mock.patch("dental_scheduler.qt_ui.guided_portal.QtWidgets.QMessageBox.information") as mock_i3:
                    self.assertTrue(portal.submit_and_lock(confirm_partial=True))
                    mock_q3.assert_not_called()
                    mock_i3.assert_called_once()
                self.assertTrue(is_assistant_cycle_locked(portal.state, "Mia", 1))

                # Re-open Mia while locked -> locked summary preserves 2 天 & 1/4 週
                portal.open_assistant("Mia")
                app.processEvents()
                self.assertIn("2 天", portal.summary_progress_lbl.text())
                self.assertIn("1/4 週", portal.summary_progress_lbl.text())

                # Verify annual-leave override message also distinguishes days vs weeks
                portal.open_assistant("Aria")
                portal.unlock_self()
                portal.set_click_mode("annual_leave")
                portal.click_date("2027-01-05")
                app.processEvents()
                self.assertIn("1 天", portal._override_reminder)
                self.assertIn("1/4 週", portal._override_reminder)
            finally:
                portal.close()
                portal.deleteLater()

    def test_weekly_roster_blank_duty_and_counter_write_in(self):
        import re
        from PySide6 import QtCore, QtPdf
        from dental_scheduler.print_sheet import (
            build_weekly_sheet_data,
            export_weeks_pdf,
            generate_printable_html,
            generate_single_week_qt_html,
        )

        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=6.0, solve_mode="trial")
        # Even if legacy role_locks are present, duty & counter stay blank write-in
        st.role_locks["2027-01-04_AM_duty"] = ["Aria"]
        st.role_locks["2027-01-04_AM_counter"] = ["Mia"]

        # HTML (stacked: 值日生 row on top, 櫃檯 row directly below)
        html = generate_printable_html(st, res, week_keys=["2027-01-03"])
        self.assertIn("role-row-duty", html)
        self.assertIn("role-row-counter", html)
        self.assertNotIn("role-split", html)
        self.assertNotIn("櫃台", html)
        duty_html_cnt = html.count('class="role-row role-row-duty"')
        counter_html_cnt = html.count('class="role-row role-row-counter"')
        self.assertGreater(duty_html_cnt, 0)
        self.assertEqual(duty_html_cnt, counter_html_cnt)
        self.assertEqual(
            len(re.findall(r'role-row-duty[^>]*><span class="role-lbl">值日生：</span></td></tr><tr><td class="role-row role-row-counter"[^>]*><span class="role-lbl">櫃檯：</span></td></tr>', html)),
            duty_html_cnt,
        )
        for name in st.assistants:
            self.assertNotIn(f"值日生：{name}", html)
            self.assertNotIn(f"櫃檯：{name}", html)

        # Qt rich-text HTML (rowspan="4", 值日生 row above 櫃檯 row)
        wdata = build_weekly_sheet_data(st, res, "2027-01-03")
        qt_html = generate_single_week_qt_html(wdata, st)
        self.assertNotIn("櫃台", qt_html)
        self.assertIn('rowspan="4"', qt_html)
        duty_qt_cnt = qt_html.count("<b>值日生：</b></td>")
        counter_qt_cnt = qt_html.count("<b>櫃檯：</b></td>")
        self.assertGreater(duty_qt_cnt, 0)
        self.assertEqual(duty_qt_cnt, counter_qt_cnt)
        self.assertLess(qt_html.find("<b>值日生：</b></td>"), qt_html.find("<b>櫃檯：</b></td>"))
        self.assertIsNone(re.search(r"<b>(?:值日生|櫃檯)：</b>\s*[^<\s]", qt_html))

        # Native A4 PDF (strictly 1 page per week) + Excel
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            pdf_path = root / "week1.pdf"
            export_weeks_pdf(st, res, pdf_path, week_keys=["2027-01-03"], allow_stale=True)
            buf = QtCore.QBuffer()
            buf.setData(QtCore.QByteArray(pdf_path.read_bytes()))
            buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
            doc = QtPdf.QPdfDocument()
            try:
                doc.load(buf)
                self.assertEqual(doc.error(), QtPdf.QPdfDocument.Error.None_)
                self.assertEqual(doc.pageCount(), 1)
            finally:
                doc.close()
                buf.close()

            xlsx_path = root / "week1.xlsx"
            export_schedule_to_excel(st, res, xlsx_path, week_keys=["2027-01-03"])
            wb = load_workbook(xlsx_path)
            try:
                for sname in wb.sheetnames:
                    ws = wb[sname]
                    svals = [str(c.value) for r in ws.iter_rows() for c in r if c.value is not None]
                    stxt = "\n".join(svals)
                    self.assertNotIn("櫃台", stxt)
                    if sname == "週班表":
                        duty_coords = [(c.row, c.column) for r in ws.iter_rows() for c in r if c.value == "值日生："]
                        counter_coords = [(c.row, c.column) for r in ws.iter_rows() for c in r if c.value == "櫃檯："]
                        self.assertGreater(len(duty_coords), 0)
                        self.assertEqual(len(duty_coords), len(counter_coords))
                        # Each 櫃檯： sits directly beneath 值日生： (r+1, same col) with identical full-period span
                        merged_by_tl = {(m.min_row, m.min_col): (m.max_row, m.max_col) for m in ws.merged_cells.ranges}
                        for r_d, c_d in duty_coords:
                            self.assertEqual(ws.cell(row=r_d + 1, column=c_d).value, "櫃檯：")
                            d_max_r, d_max_c = merged_by_tl[(r_d, c_d)]
                            c_max_r, c_max_c = merged_by_tl[(r_d + 1, c_d)]
                            self.assertEqual(d_max_r, r_d)
                            self.assertEqual(c_max_r, r_d + 1)
                            self.assertEqual(d_max_c, c_max_c)
                        self.assertFalse(any(v.startswith("值日生：") and len(v) > len("值日生：") for v in svals))
                        self.assertFalse(any(v.startswith("櫃檯：") and len(v) > len("櫃檯：") for v in svals))
                    else:
                        self.assertNotIn("櫃檯", stxt)
            finally:
                wb.close()

    def test_settings_assistants_toolbar_removed_toggle_and_leader_pin_buttons(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            save_state(create_demo_state(), root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                st_tab = win.settings_tab
                self.assertFalse(hasattr(st_tab, "btn_leader_pin"))
                self.assertTrue(callable(st_tab._toggle_selected_asst))
                self.assertTrue(callable(st_tab._open_leader_pin_dialog))
                btn_texts = [b.text() for b in st_tab.asst_tab.findChildren(QtWidgets.QPushButton)]
                self.assertFalse(any("啟用／停用" in t or "老闆密碼" in t for t in btn_texts), btn_texts)
                self.assertTrue(any("新增助理" in t for t in btn_texts), btn_texts)
                self.assertTrue(any("編輯選取助理" in t for t in btn_texts), btn_texts)
                self.assertTrue(any("存檔" in t for t in btn_texts), btn_texts)
            finally:
                win.close()
                win.deleteLater()

    def test_assistant_leave_calendar_shows_all_four_weeks_without_scroll(self):
        import sys
        from PySide6 import QtCore, QtWidgets
        from dental_scheduler.models import set_assistant_cycle_locked, set_assistant_scheduled_off
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            st = create_demo_state()
            set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-02", True)
            set_assistant_scheduled_off(st.assistants["Aria"], "2027-01-09", True)
            set_assistant_scheduled_off(st.assistants["Emily"], "2027-01-02", True)
            set_assistant_scheduled_off(st.assistants["Emily"], "2027-01-09", True)
            set_assistant_cycle_locked(st, "Emily", 1, True)
            save_state(st, root / "state.json")
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.tabs.setCurrentWidget(win.calendar_tab)
                win.calendar_tab.set_calendar_mode("assistant")
                win.calendar_tab.select_assistant("Aria")
                win.show()
                app.processEvents()
                cal = win.calendar_tab
                self.assertEqual(len(cal._leave_cells), 28)
                self.assertGreaterEqual(cal.team_leave_overview_table.height(), 76)
                self.assertLessEqual(cal.team_leave_overview_table.height(), 130)
                self.assertTrue(cal._unlocked_chip_row_widget.isVisible())
                self.assertFalse(cal._locked_chip_row_widget.isVisible())
                self.assertTrue(cal.lock_switch.isVisible())
                lock_y = cal.lock_switch.mapTo(cal, QtCore.QPoint(0, cal.lock_switch.height() // 2)).y()
                chips_y = cal._unlocked_chip_row_widget.mapTo(cal, QtCore.QPoint(0, 0)).y()
                self.assertLess(lock_y, chips_y, f"lock_switch ({lock_y}) should sit above chips ({chips_y})")
                self.assertLessEqual(win.minimumSizeHint().width(), 980)
                self.assertEqual(cal.leave_cal_scroll.verticalScrollBar().maximum(), 0)
                self.assertEqual(cal.leave_cal_scroll.horizontalScrollBar().maximum(), 0)

                # Locking Aria only changes chip color/text in place without shifting UI vertically
                cal_y_before = cal.leave_cal_scroll.mapTo(cal, QtCore.QPoint(0, 0)).y()
                aria_x_before = cal._assistant_status_chips["Aria"].x()
                aria_y_before = cal._assistant_status_chips["Aria"].y()
                self.assertIn("color:#0F172A", cal._assistant_status_chips["Aria"].styleSheet())
                cal.lock_switch.setChecked(True)
                app.processEvents()
                self.assertIn("color:#94A3B8", cal._assistant_status_chips["Aria"].styleSheet())
                self.assertTrue(cal._unlocked_chip_row_widget.isVisible())
                self.assertFalse(cal._locked_chip_row_widget.isVisible())
                self.assertLessEqual(abs(cal.leave_cal_scroll.mapTo(cal, QtCore.QPoint(0, 0)).y() - cal_y_before), 2)
                self.assertEqual(cal._assistant_status_chips["Aria"].x(), aria_x_before)
                self.assertLessEqual(abs(cal._assistant_status_chips["Aria"].y() - aria_y_before), 2)
            finally:
                win.close()
                win.deleteLater()


if __name__ == "__main__":
    unittest.main(verbosity=2)
