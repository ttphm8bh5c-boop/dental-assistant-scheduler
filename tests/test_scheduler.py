from __future__ import annotations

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
        self.assertEqual(len(state.clinics), 136)

        counts = {}
        for c in state.clinics:
            self.assertLessEqual(c.date, "2027-01-30")
            self.assertGreaterEqual(c.date, "2027-01-01")
            counts[c.doctor_code] = counts.get(c.doctor_code, 0) + 1

        self.assertEqual(counts, {"K": 33, "C": 38, "N": 27, "L": 22, "P": 16})

        # Verify exact clinic doctor colors
        self.assertEqual(state.doctor_rules["K"].color.upper(), "#018B00")
        self.assertEqual(state.doctor_rules["C"].color.upper(), "#CE3178")
        self.assertEqual(state.doctor_rules["N"].color.upper(), "#CD8500")
        self.assertEqual(state.doctor_rules["L"].color.upper(), "#EE7500")
        self.assertEqual(state.doctor_rules["P"].color.upper(), "#8EE5EE")
        self.assertEqual(DOCTOR_PALETTE["P"]["fg"].upper(), "#0C4A56")

        # 1/31 is in pending_dates and supports manually adding a clinic
        self.assertIn("2027-01-31", state.pending_dates)
        jan31_before = [c for c in state.clinics if c.date == "2027-01-31"]
        self.assertEqual(len(jan31_before), 0)

        added = add_clinic_session(state, "2027-01-31", "AM", "Dr.I")
        self.assertEqual(added.doctor_code, "L")
        self.assertEqual(added.date, "2027-01-31")
        self.assertEqual(len(state.clinics), 137)

        # Dr.I alias normalizes to L
        for alias in ("Dr.I", "DR.I", "dr.i", "I"):
            self.assertEqual(normalize_doctor_code(alias), "L")

        # Roster: 11 active assistants
        active_names = {a.name for a in state.active_assistants()}
        self.assertEqual(len(state.assistants), 11)
        self.assertEqual(len(active_names), 11)

    # ------------------------------------------------------------------
    # 2. Initial Trial Solve & Optimality
    # ------------------------------------------------------------------
    def test_02_initial_trial_solve_and_optimality(self):
        state = create_demo_state()
        result = solve_schedule(state, time_limit_sec=10.0)

        self.assertLess(result.solve_time_sec, 10.0)
        self.assertEqual(result.total_clinics, 136)
        self.assertEqual(result.complete_clinics, 136)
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
            self.assertIn("尚未取得可行解", tiny_res.status_label)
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
        # Focus on 2027-01-04 AM: cancel L AM so C AM is the sole clinic in AM
        l_am = state.get_clinic("2027-01-04_AM_L")
        self.assertIsNotNone(l_am)
        l_am.cancelled = True

        # Make all 9 independent active assistants unavailable on 2027-01-04 AM,
        # leaving ONLY Linda & Tina (is_independent=False) available.
        for a in state.active_assistants():
            if a.is_independent:
                state.unavailabilities.append(
                    make_unavailability(a.name, "2027-01-04", "AM", note="獨立助理休假測試")
                )

        res = solve_schedule(state, time_limit_sec=10.0)
        assigned_c = res.clinic_assignments["2027-01-04_AM_C"]
        self.assertEqual(sorted(assigned_c), ["Linda", "Tina"])

        # Clinic MUST NOT be counted as complete
        self.assertEqual(res.incomplete_clinics, 1)
        self.assertEqual(res.complete_clinics, res.total_clinics - 1)

        gap_map = {g.task_id: g for g in res.gaps}
        self.assertIn("2027-01-04_AM_C", gap_map)
        gap = gap_map["2027-01-04_AM_C"]
        self.assertEqual(gap.short_min, 0)
        self.assertEqual(gap.short_indep, 1)
        self.assertIn("缺 1 位可獨立跟診的助理", gap.summary)

        # Ranked backup candidates must exist and be independent qualified assistants
        self.assertGreater(len(gap.candidates), 0)
        for cand in gap.candidates:
            self.assertTrue(cand.is_independent)
            self.assertEqual(cand.tier, 2)
            self.assertEqual(cand.action_type, "cancel_leave")

        # Also verify Tier 1 overtime backup candidate when an independent assistant hits daily cap
        state2 = create_demo_state()
        state2.get_clinic("2027-01-04_AM_L").cancelled = True
        for a in state2.active_assistants():
            if a.is_independent:
                if a.name == "Aria":
                    a.daily_max_hours = 0.0  # Over daily cap (available, not on leave)
                else:
                    state2.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))

        res2 = solve_schedule(state2, time_limit_sec=10.0)
        gap2 = {g.task_id: g for g in res2.gaps}["2027-01-04_AM_C"]
        self.assertIn("缺 1 位可獨立跟診的助理", gap2.summary)
        self.assertEqual(gap2.candidates[0].assistant_name, "Aria")
        self.assertEqual(gap2.candidates[0].tier, 1)
        self.assertEqual(gap2.candidates[0].action_type, "relax_daily_hours")

    # ------------------------------------------------------------------
    # 5. 16:30 Seamless Handoff vs 16:31 Overlap Block
    # ------------------------------------------------------------------
    def test_05_1630_seamless_handoff_vs_1631_overlap_block(self):
        state = create_demo_state()
        l_pm = state.get_clinic("2027-01-04_PM_L")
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
        self.assertEqual(len(state.clinics), 137)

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

        self.assertEqual(len(reloaded.clinics), 137)
        self.assertIsNotNone(reloaded.get_clinic("2027-01-04_AM_K"))
        reloaded_k_pm = reloaded.get_clinic("2027-01-04_PM_K")
        self.assertEqual(reloaded_k_pm.start_time, "16:30")
        self.assertEqual(reloaded_k_pm.locked_assistants, ["Zoey"])
        self.assertEqual(len(reloaded.unavailabilities), 5)
        self.assertIsNotNone(reloaded.last_result)
        restored_res = ScheduleResult.from_dict(reloaded.last_result)
        self.assertEqual(restored_res.total_clinics, 137)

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

        # reset_demo_data restores clean 136-clinic demo state
        clean = reset_demo_data()
        self.assertEqual(len(clean.clinics), 136)
        self.assertEqual(len(clean.unavailabilities), 0)
        self.assertTrue(all(not c.locked_assistants for c in clean.clinics))
        self.assertTrue(clean.is_demo_data)

    # ------------------------------------------------------------------
    # 8. Duty Role (Concurrent & Non-Concurrent) & Counter Exclusion
    # ------------------------------------------------------------------
    def test_08_duty_and_counter_roles(self):
        state = create_demo_state()
        for key, rule in state.role_rules.items():
            self.assertEqual(rule.status, "unset", f"Expected {key} default status='unset'")
        self.assertNotIn("AM_counter", state.role_rules)

        # Even if legacy state injects counter rule/lock, counter must be excluded from solver
        from dental_scheduler.models import RoleRule
        state.role_rules["AM_counter"] = RoleRule(
            role_type="counter", label="櫃台", period="AM", status="enabled",
            required_count=1, allow_concurrent_chairside=False, start_time="09:00", end_time="12:00",
        )
        state.role_locks["2027-01-04_AM_counter"] = ["Aria"]

        # Enable AM duty (concurrent allowed)
        state.role_rules["AM_duty"].status = "enabled"
        state.role_rules["AM_duty"].required_count = 1
        state.role_rules["AM_duty"].allow_concurrent_chairside = True

        # Lock Linda to BOTH 2027-01-04_AM_C and 2027-01-04_AM_duty (concurrent -> ALLOWED)
        c_am = state.get_clinic("2027-01-04_AM_C")
        c_am.locked_assistants = ["Linda"]
        state.role_locks["2027-01-04_AM_duty"] = ["Linda"]

        self.assertEqual(validate_locks(state), [])
        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(res.conflicts, [])
        self.assertNotIn("2027-01-04_AM_counter", res.role_assignments)
        self.assertIn("Linda", res.clinic_assignments["2027-01-04_AM_C"])
        self.assertIn("Linda", res.role_assignments["2027-01-04_AM_duty"])

        # Verify concurrent duty did NOT double-count Linda's hours on 2027-01-04 AM
        linda_jan4_am_shifts = [
            s for s in res.assistant_stats["Linda"].shifts
            if s["date"] == "2027-01-04" and s["period"] == "AM"
        ]
        self.assertEqual(round(sum(s["hours"] for s in linda_jan4_am_shifts), 2), 3.0)

        # Non-concurrent AM duty (allow_concurrent_chairside=False) must NOT overlap chairside clinic
        state.role_rules["AM_duty"].allow_concurrent_chairside = False
        conflicts = validate_locks(state)
        self.assertTrue(any(cf.assistant_name == "Linda" and "重疊" in cf.reason for cf in conflicts))

        res_blk = solve_schedule(state, time_limit_sec=10.0)
        in_clinic = "Linda" in res_blk.clinic_assignments["2027-01-04_AM_C"]
        in_duty = "Linda" in res_blk.role_assignments["2027-01-04_AM_duty"]
        self.assertFalse(in_clinic and in_duty, "Non-concurrent duty must NOT overlap chairside clinic")

    # ------------------------------------------------------------------
    # 9. Excel Export Integrity
    # ------------------------------------------------------------------
    def test_09_excel_export_integrity(self):
        state = create_demo_state()
        # Create 1 non-independent gap so Sheet 3 has real gap + backup rows too
        state.get_clinic("2027-01-04_AM_L").cancelled = True
        for a in state.active_assistants():
            if a.is_independent:
                state.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))

        res = solve_schedule(state, time_limit_sec=10.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "schedule_2027_01.xlsx"
            written = export_schedule_to_excel(state, res, xlsx_path)
            self.assertTrue(Path(written).exists())

            wb = load_workbook(written)
            for sheet_name in ("週班表", "助理工時統計", "缺口與協調清單", "逐診明細"):
                self.assertIn(sheet_name, wb.sheetnames)

            # Sheet 1: 週班表 -> header row 4 + 31 date rows (rows 5..35)
            ws_week = wb["週班表"]
            self.assertEqual(ws_week.cell(4, 2).value, "日期")
            date_vals = [ws_week.cell(r, 2).value for r in range(5, 36)]
            self.assertEqual(len(date_vals), 31)
            self.assertEqual(date_vals[0], "2027-01-01")
            self.assertEqual(date_vals[-1], "2027-01-31")
            self.assertIn("待確認", str(ws_week.cell(35, 4).value))

            # Sheet 2: 助理工時統計 -> header row 3 + 11 assistants
            ws_stats = wb["助理工時統計"]
            self.assertEqual(ws_stats.cell(3, 1).value, "助理姓名")
            asst_rows = [
                ws_stats.cell(r, 1).value
                for r in range(4, ws_stats.max_row + 1)
                if ws_stats.cell(r, 1).value
            ]
            self.assertEqual(len(asst_rows), len(state.assistants))
            self.assertIn("Aria", asst_rows)

            # Sheet 3: 缺口與協調清單 -> contains exact gap summary & backup candidates
            ws_gaps = wb["缺口與協調清單"]
            all_gap_text = "\n".join(
                str(cell.value)
                for row in ws_gaps.iter_rows()
                for cell in row
                if cell.value is not None
            )
            self.assertIn("缺 1 位可獨立跟診的助理", all_gap_text)
            self.assertIn("Tier 2", all_gap_text)

            # Sheet 4: 逐診明細 -> 136 clinic rows
            ws_det = wb["逐診明細"]
            self.assertEqual(ws_det.cell(3, 1).value, "門診編號")
            det_rows = [
                ws_det.cell(r, 1).value
                for r in range(4, ws_det.max_row + 1)
                if ws_det.cell(r, 1).value
            ]
            self.assertEqual(len(det_rows), 136)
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
                self.assertEqual(res0.complete_clinics, 136)
                self.assertIn("最佳解", app.optimality_badge.cget("text"))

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
                app.state.get_clinic("2027-01-04_AM_L").cancelled = True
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
                    root.destroy()
                except Exception:
                    pass
                FONTS.clear()
                app = None
                root = None
                day_dlg = None
                edit_dlg = None
                reset_dlg = None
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
                    root.destroy()
                except Exception:
                    pass
                FONTS.clear()
                app = None
                root = None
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

                # 1) 6 tabs (including History & Annual Review), no reset button + Mon-Sat 6-col calendars + initial 136/136 solve
                self.assertEqual(win.tabs.count(), 6)
                btn_texts = [b.text() for b in win.findChildren(QtWidgets.QPushButton)]
                self.assertFalse(any("還原示範資料" in t for t in btn_texts))
                self.assertFalse(any("一鍵清空" in t for t in btn_texts))
                self.assertEqual(len(win.calendar_tab._doctor_cells), 26)
                self.assertEqual(len(win.calendar_tab._leave_cells), 26)
                self.assertIsNotNone(win.result)
                self.assertEqual(win.result.complete_clinics, 136)

                # 2) Clicking assistant leave date & lock switch must NOT refresh Top Doctor Calendar
                doc_calls = []
                orig_doc = win.calendar_tab._render_doctor_calendar
                win.calendar_tab._render_doctor_calendar = lambda: (doc_calls.append(1), orig_doc())[1]

                win.calendar_tab.select_assistant("Aria")
                self.assertTrue(win.calendar_tab.toggle_leave_date("2027-01-11"))
                win.calendar_tab.lock_switch.setChecked(True)
                app.processEvents()
                # Locked WITH leave -> Red switch + Red chip
                self.assertEqual(win.calendar_tab.lock_switch._on_color, COLORS["danger"])
                self.assertIn("#DC2626", win.calendar_tab._assistant_chips["Aria"].styleSheet())
                # Locked while Aria is locked blocks further clicks
                self.assertFalse(win.calendar_tab.toggle_leave_date("2027-01-12"))

                # Locked WITHOUT leave -> Green switch + Green chip
                win.calendar_tab.select_assistant("Oreo")
                win.calendar_tab.lock_switch.setChecked(True)
                app.processEvents()
                self.assertEqual(win.calendar_tab.lock_switch._on_color, COLORS["success"])
                self.assertIn("#047857", win.calendar_tab._assistant_chips["Oreo"].styleSheet())
                # Unlocked -> Gray chip
                self.assertIn("#64748B", win.calendar_tab._assistant_chips["Emily"].styleSheet())
                self.assertEqual(doc_calls, [], "Leave/lock actions must NOT refresh Top Doctor Calendar")
                win.calendar_tab._render_doctor_calendar = orig_doc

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
                res_feb = win.run_solve(show_popup=False)
                self.assertEqual(res_feb.complete_clinics, res_feb.total_clinics)

                win.switch_month(2027, 4)
                self.assertEqual((win.current_year, win.current_month), (2027, 4))
                win.switch_month(2027, 1)
                self.assertEqual((win.current_year, win.current_month), (2027, 1))
                self.assertEqual(len(win.state.active_clinics()), 136)
                res_jan2 = win.run_solve(show_popup=False)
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
                self.assertIn("值日生", html_str)
                self.assertIn("櫃台", html_str)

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
            ws_stats = wb["助理工時統計"]
            headers = [ws_stats.cell(row=3, column=c).value for c in range(1, ws_stats.max_column + 1)]
            self.assertIn("W6診數", headers)
            self.assertIn("W6工時(h)", headers)

    def test_16_concurrent_duty_union_hours_cap(self):
        from dental_scheduler.models import AppState, Assistant, DoctorRule, ClinicSession, RoleRule
        # 1h clinic (09:00-10:00) + 9h concurrent duty (09:00-18:00) = 9h union total!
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
                    end_time="10:00",
                    min_staff=1,
                    desired_staff=1,
                    min_independent=1,
                )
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
                    qualified_doctors=["K"],
                    is_independent=True,
                    can_duty=True,
                    daily_max_hours=3.0,
                    weekly_max_hours=40.0,
                )
            },
        )
        res = solve_schedule(state, time_limit_sec=5.0)
        # Daily cap 3h must prevent assigning 9h duty alongside 1h clinic
        self.assertEqual(res.clinic_assignments["2027-01-04_AM_K"], ["Aria"])
        self.assertEqual(res.role_assignments["2027-01-04_AM_duty"], [])

        # Raise daily cap to 9h -> both can be assigned, and stats must record 9.0h (not 1h or 10h)
        state.assistants["Aria"].daily_max_hours = 9.0
        res9 = solve_schedule(state, time_limit_sec=5.0)
        self.assertEqual(res9.clinic_assignments["2027-01-04_AM_K"], ["Aria"])
        self.assertEqual(res9.role_assignments["2027-01-04_AM_duty"], ["Aria"])
        self.assertAlmostEqual(res9.assistant_stats["Aria"].total_hours, 9.0, places=2)
        self.assertAlmostEqual(res9.assistant_stats["Aria"].max_daily_hours_worked, 9.0, places=2)

    def test_17_clinic_completeness_priority_over_roles_and_counter_excluded(self):
        from dental_scheduler.models import AppState, Assistant, DoctorRule, ClinicSession, RoleRule
        # 1 assistant can cover EITHER 1 clinic (09:00-12:00) OR two non-concurrent duties (09:00-10:00, 11:00-12:00).
        # Stage 1 MUST pick the clinic (1/1 complete clinic), NOT sacrifice it for 2 duty slots!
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
        self.assertNotIn("2027-01-04_AM_counter", res.role_assignments)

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
                win.state.get_clinic("2027-01-04_AM_L").cancelled = True
                for a in win.state.active_assistants():
                    if a.is_independent:
                        if a.name == "Aria":
                            a.weekly_max_hours = 2.0
                        else:
                            win.state.unavailabilities.append(make_unavailability(a.name, "2027-01-04", "AM"))

                res1 = win.run_solve(show_popup=False)
                gap = {g.task_id: g for g in res1.gaps}["2027-01-04_AM_C"]
                rw_cand = next(c for c in gap.candidates if c.assistant_name == "Aria" and c.action_type == "relax_weekly_hours")

                # Click-through via _apply_candidate_action MUST update Aria.weekly_max_hours and re-solve
                ok = win._apply_candidate_action(rw_cand.action_type, rw_cand.action_payload)
                self.assertTrue(ok)
                self.assertGreater(win.state.assistants["Aria"].weekly_max_hours, 2.0)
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
                self.assertEqual(jan_reloaded.last_result["complete_clinics"], 136)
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
        self.assertEqual(len(all_cols), 9)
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
                self.assertEqual(res_on.total_clinics, 138)
                self.assertIn("2027-01-05_AM_W", res_on.clinic_assignments)
                self.assertIn("Dr.W", generate_printable_html(win.state, res_on, week_indices=[2]))

                # Toggle OFF -> W's clinics are preserved in state.clinics, but excluded from active_clinics & solver!
                win.doctor_maint_tab.doc_active_switch.setChecked(False)
                app.processEvents()
                self.assertFalse(rule_w.active)
                self.assertNotIn("W", win.state.active_doctor_codes())
                self.assertTrue(any(c.doctor_code == "W" for c in win.state.clinics))
                self.assertEqual(len(win.state.active_clinics()), 136)
                self.assertTrue(win.is_result_stale())

                res_off = win.run_solve(show_popup=False)
                self.assertEqual(res_off.total_clinics, 136)
                self.assertNotIn("2027-01-05_AM_W", res_off.clinic_assignments)
                self.assertNotIn("Dr.W", generate_printable_html(win.state, res_off, week_indices=[2]))

                # Toggle back ON -> preserved clinics participate in scheduling again!
                win.doctor_maint_tab.doc_active_switch.setChecked(True)
                app.processEvents()
                self.assertTrue(rule_w.active)
                self.assertEqual(len(win.state.active_clinics()), 138)
                res_back = win.run_solve(show_popup=False)
                self.assertEqual(res_back.total_clinics, 138)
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

                # Exclusive QRadioButton group + yellow highlight box across entire column for selected weekday
                self.assertTrue(win.doctor_maint_tab._weekday_radios[0].isChecked())
                self.assertIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-04"].styleSheet())
                self.assertNotIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-05"].styleSheet())

                win.doctor_maint_tab._weekday_radios[1].setChecked(True)
                app.processEvents()
                self.assertFalse(win.doctor_maint_tab._weekday_radios[0].isChecked())
                self.assertTrue(win.doctor_maint_tab._weekday_radios[1].isChecked())
                self.assertEqual(win.doctor_maint_tab.weekday_group.checkedId(), 1)
                self.assertNotIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-04"].styleSheet())
                self.assertIn("#F59E0B", win.doctor_maint_tab._cells["2027-01-05"].styleSheet())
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
                self.assertIn("休診", win.doctor_maint_tab._cell_labels["2027-01-06"][1].text())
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

            # 1) Create an older month (2026-12) and test auto_finalize_past_months when today is 2027-01-10
            past_st = create_demo_state()
            past_st.year, past_st.month = 2026, 12
            past_st.finalized = False
            save_state(past_st, str(state_path_for_month(state_dir, 2026, 12)))

            newly_locked = auto_finalize_past_months(state_dir, today=dt.date(2027, 1, 10))
            self.assertIn((2026, 12), newly_locked)
            self.assertTrue(load_state(str(state_path_for_month(state_dir, 2026, 12))).finalized)

            # 2) Solve Jan 2027, add leave, finalize & advance to Feb 2027, solve Feb 2027
            win = MainWindow(state_dir=state_dir, auto_solve_on_empty=True, show_error_popup=False)
            try:
                app.processEvents()
                win.calendar_tab.select_assistant("Aria")
                self.assertTrue(win.calendar_tab.toggle_leave_date("2027-01-11"))
                win.run_solve(show_popup=False)

                ny, nm = win.finalize_current_and_advance_next_month(copy_weekday_pattern=True, confirm=False)
                self.assertEqual((ny, nm), (2027, 2))
                self.assertFalse(win.state.finalized)
                win.run_solve(show_popup=False)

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
                self.assertEqual(aria_row.leave_days, 1)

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

        # 2) Full 136-clinic fairness check: <= 12 clinics/week per assistant & balanced monthly load
        st = create_demo_state()
        res = solve_schedule(st, time_limit_sec=10.0)
        self.assertEqual(res.complete_clinics, 136)
        self.assertLess(res.solve_time_sec, 5.0)

        active_totals = []
        for a in st.active_assistants():
            ast = res.assistant_stats[a.name]
            active_totals.append(ast.total_clinics)
            for w_str, cnt in ast.weekly_clinics.items():
                self.assertLessEqual(cnt, 12, f"{a.name} exceeded 12 clinics in W{w_str}: {cnt}")
            self.assertLessEqual(ast.total_hours, 120.0)

        spread = max(active_totals) - min(active_totals)
        self.assertLessEqual(spread, 6, f"Monthly clinics too imbalanced: {active_totals}")

    def test_25_monthly_over_under_balance_and_next_month_carryover(self):
        from dental_scheduler.models import create_month_state_from_template

        # 1) Give Lily 3 weeks leave in Jan 2027 (2027-01-01..24) -> Lily works noticeably fewer clinics than average
        jan = create_demo_state()
        for day in range(1, 25):
            jan.unavailabilities.append(make_unavailability("Lily", f"2027-01-{day:02d}", "ALL_DAY"))

        jan_res = solve_schedule(jan, time_limit_sec=10.0)
        jan.last_result = jan_res.to_dict()

        lily_st = jan_res.assistant_stats["Lily"]
        self.assertLess(lily_st.delta_clinics_vs_avg, -0.5)
        self.assertIn("少上", lily_st.next_month_note)
        self.assertIn("下月可補排", lily_st.next_month_note)

        over_assts = [
            st for a in jan.active_assistants()
            if (st := jan_res.assistant_stats[a.name]).delta_clinics_vs_avg >= 0.5
        ]
        self.assertGreater(len(over_assts), 0)
        self.assertIn("多上", over_assts[0].next_month_note)

        # Verify Excel Sheet 2 includes monthly delta & next-month suggestion columns
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "jan_balance.xlsx"
            written = export_schedule_to_excel(jan, jan_res, xlsx_path)
            wb = load_workbook(written)
            ws_stats = wb["助理工時統計"]
            headers = [ws_stats.cell(row=3, column=c).value for c in range(1, ws_stats.max_column + 1)]
            self.assertIn("本月差額(診)", headers)
            self.assertIn("下月排班建議", headers)

        # 2) Create Feb 2027 carrying over Jan 2027 balance -> Lily gets negative carryover and more clinics in Feb
        feb = create_month_state_from_template(jan, 2027, 2, copy_weekday_pattern=True)
        self.assertLess(feb.carryover_balance.get("Lily", 0.0), -0.5)
        feb_res = solve_schedule(feb, time_limit_sec=10.0)
        feb_lily = feb_res.assistant_stats["Lily"].total_clinics
        feb_over_peer = feb_res.assistant_stats[over_assts[0].name].total_clinics
        self.assertGreater(feb_lily, feb_over_peer)

    def test_26_dr_l_k_1630_handoff_and_minimal_headroom(self):
        import datetime as dt
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import find_overtime_standby_candidates

        state = create_demo_state()
        # Verify Dr. L PM = 14:00-16:30, Dr. K Mon/Tue/Thu PM = 16:30-18:00, Fri/Sat PM = 14:00-17:00
        l_pms = [c for c in state.clinics if c.doctor_code == "L" and c.period == "PM"]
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
                self.assertIn("尚可多上（未達上限）", hdrs)
                self.assertIn("週二早診機動（植牙加班）", hdrs)

                win.gaps_tab.refresh()
                win.gaps_tab.show_subview(1)
                self.assertEqual(win.gaps_tab.ot_table.rowCount(), len(win.state.active_assistants()))
                self.assertIn("最佳化", win.gaps_tab.overtime_summary_lbl.text())

                xlsx_path = Path(tmpdir) / "headroom.xlsx"
                written = export_schedule_to_excel(win.state, win.result, xlsx_path)
                wb = load_workbook(written)
                ws_stats = wb["助理工時統計"]
                s_headers = [ws_stats.cell(row=3, column=c).value for c in range(1, ws_stats.max_column + 1)]
                self.assertIn("本月尚可多上(診)", s_headers)
                self.assertIn("週二早診可機動日期", s_headers)
            finally:
                win.close()

    def test_27_national_holiday_week_10_clinic_cap_and_red_calendars(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DoctorRule, add_clinic_session
        from dental_scheduler.qt_ui.main_window import MainWindow

        # 1) Solver cap test: Oct 2027 W2 (10/4-10/9) has holiday 2027-10-10 (國慶日) -> cap 10;
        #    W4 (10/18-10/23) has NO holiday -> cap 12.
        st = AppState(
            year=2027,
            month=10,
            is_demo_data=False,
            pending_dates=[],
            doctor_rules={
                "K": DoctorRule(code="K", name="K 醫師", color="#018B00", min_staff=1, desired_staff=1, min_independent=1)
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
        # Pack 14 clinics into W2 (10/4..10/9) and 14 clinics into W4 (10/18..10/23)
        for day in (4, 5, 6, 7, 8):
            for p, (s_t, e_t) in [("AM", ("09:00", "11:00")), ("PM", ("14:00", "16:00")), ("EVE", ("18:00", "20:00"))]:
                add_clinic_session(st, f"2027-10-{day:02d}", p, "K", s_t, e_t)
        for day in (18, 19, 20, 21, 22):
            for p, (s_t, e_t) in [("AM", ("09:00", "11:00")), ("PM", ("14:00", "16:00")), ("EVE", ("18:00", "20:00"))]:
                add_clinic_session(st, f"2027-10-{day:02d}", p, "K", s_t, e_t)

        res = solve_schedule(st, time_limit_sec=10.0)
        aria_st = res.assistant_stats["Aria"]
        self.assertEqual(aria_st.weekly_clinics["2"], 10, "National holiday week must strictly cap at 10 clinics")
        self.assertEqual(aria_st.weekly_clinics["4"], 12, "Non-holiday week allows 12 clinics")

        # 2) UI verification: calendars automatically turn holiday dates RED
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                app.processEvents()
                # Jan 2027 default includes 2027-01-01 元旦 -> red in Tab 1 doc & leave calendars and Tab 2
                self.assertIn("2027-01-01", win.state.holiday_dates)
                doc_d_lbl, doc_g_lbl, _ = win.calendar_tab._doc_cell_info["2027-01-01"]
                self.assertIn("#DC2626", doc_d_lbl.styleSheet() + doc_g_lbl.styleSheet() + win.calendar_tab._doctor_cells["2027-01-01"].styleSheet())

                leave_cell_style = win.calendar_tab._leave_cells["2027-01-01"].styleSheet()
                leave_d_style = win.calendar_tab._leave_cell_labels["2027-01-01"][0].styleSheet()
                self.assertTrue("#FEE2E2" in leave_cell_style or "#DC2626" in leave_d_style or "#B91C1C" in leave_d_style)

                win.doctor_maint_tab.refresh()
                maint_d_lbl = win.doctor_maint_tab._cell_labels["2027-01-01"][0]
                self.assertIn("#DC2626", maint_d_lbl.styleSheet())
                self.assertIn("元旦", maint_d_lbl.text())

                # Verify HolidayManagerDialog can toggle a custom date (e.g. 2027-01-15) and updates button & cells
                self.assertIn("W1", win.holiday_btn.text())
                win.state.holiday_dates["2027-01-15"] = "診所休假紀念"
                win._on_state_changed(False)
                app.processEvents()
                self.assertIn("W3", win.holiday_btn.text())
                self.assertEqual(win.state.week_clinic_cap(win.state.assistants["Aria"], 3), 10)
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

        # 1) Full solve keeps 136/136 complete clinics with 0 evening shifts for Ruby & Lily
        res = solve_schedule(state, time_limit_sec=10.0)
        self.assertEqual(res.complete_clinics, 136)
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
                old_res = win.run_solve(show_popup=False)
                self.assertIsNotNone(old_res)
                orig_fp = compute_state_fingerprint(win.state)
                orig_clinics_cnt = len(win.state.clinics)
                orig_unavail_cnt = len(win.state.unavailabilities)
                orig_aria_am = win.state.assistants["Aria"].can_morning

                # 1) Finalize month & test all UI mutation entrypoints remain blocked
                win.set_month_finalized(2027, 1, True)
                self.assertTrue(win.state.finalized)

                win.settings_tab.refresh()
                win.settings_tab._asst_period_checks["Aria"][0].setChecked(not orig_aria_am)
                win.settings_tab.save_assistant_periods(show_popup=False)
                self.assertEqual(win.state.assistants["Aria"].can_morning, orig_aria_am)

                win.settings_tab._save_doc_rule("K")
                win.settings_tab._save_roles()
                win.calendar_tab.toggle_leave_date("2027-01-05")
                win.calendar_tab._set_all_locks(False)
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
            # 2027-01: verified finalized; 2027-02: unverified (empty fingerprint); 2027-03: stale
            s1 = create_demo_state()
            s1.year, s1.month = 2027, 1
            r1 = solve_schedule(s1, time_limit_sec=5.0)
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
                target_c = next(c for c in win.state.clinics if not c.cancelled)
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
        from dental_scheduler.models import AppState, Assistant, ClinicSession, DoctorRule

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
            ClinicSession(id="2027-06-07_AM_K", date="2027-06-07", period="AM", doctor_code="K", start_time="08:00", end_time="17:00", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
            ClinicSession(id="2027-06-08_AM_K", date="2027-06-08", period="AM", doctor_code="K", start_time="08:00", end_time="17:00", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
            ClinicSession(id="2027-06-09_AM_K", date="2027-06-09", period="AM", doctor_code="K", start_time="09:00", end_time="10:00", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
            ClinicSession(id="2027-06-10_AM_K", date="2027-06-10", period="AM", doctor_code="K", start_time="09:00", end_time="10:00", min_staff=1, desired_staff=1, min_independent=1, preferred_assistants=["Aria"]),
        ]
        st_bal = AppState(year=2027, month=6, doctor_rules=rules, assistants=assts2, clinics=clinics2)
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

                # 2) Switch back to Jan, solve, finalize & advance -> must populate Feb carryover WITHOUT erasing Feb custom edits
                win.switch_month(2027, 1)
                jan_res = win.run_solve(show_popup=False)
                self.assertIsNotNone(jan_res)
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
                win.set_month_finalized(2027, 1, True)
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
        self.assertEqual(SCHEMA_VERSION, 2)

    def test_40_p2_7_blank_and_all_cancelled_month_export_no_assertion_error(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            win = MainWindow(state_dir=root, auto_solve_on_empty=False, show_error_popup=False)
            try:
                # 1) All clinics cancelled with result=None -> export_excel MUST NOT raise AssertionError
                for c in win.state.clinics:
                    c.cancelled = True
                win.result = None
                out1 = win.export_excel(str(root / "all_cancelled.xlsx"))
                self.assertIsNotNone(out1)
                self.assertTrue(Path(out1).exists())
                wb1 = load_workbook(out1)
                self.assertEqual(wb1["週班表"]["A2"].value.count("0/0"), 1)

                # 2) Blank 0-clinic future month with result=None -> exports cleanly
                win.create_future_months([(2027, 4)], copy_weekday_pattern=False)
                win.switch_month(2027, 4)
                win.result = None
                out2 = win.export_excel(str(root / "blank_month.xlsx"))
                self.assertIsNotNone(out2)
                self.assertTrue(Path(out2).exists())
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
        from dental_scheduler.models import Unavailability
        from dental_scheduler.qt_ui.main_window import MainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.state.unavailabilities.append(
                    Unavailability(
                        id="u_r02",
                        assistant_name="Aria",
                        date="2027-01-05",
                        scope="ALL_DAY",
                        start_time="00:00",
                        end_time="23:59",
                    )
                )
                win.calendar_tab.select_assistant("Aria")
                win.calendar_tab.leave_table.selectRow(0)
                win.show()
                app.processEvents()

                def _finalize_and_click_save():
                    dlg = app.activeModalWidget()
                    if dlg is None:
                        return
                    win.state.finalized = True
                    cb = dlg.findChild(QtWidgets.QComboBox)
                    if cb is not None:
                        cb.setCurrentText("AM")
                    for btn in dlg.findChildren(QtWidgets.QPushButton):
                        if "儲存" in btn.text():
                            btn.click()
                            break

                QtCore.QTimer.singleShot(80, _finalize_and_click_save)
                win.calendar_tab._edit_selected_leave()
                still = next(u for u in win.state.unavailabilities if u.id == "u_r02")
                self.assertEqual(still.scope, "ALL_DAY")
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

    def test_48_r05_saturday_evening_rejected_everywhere(self):
        import sys
        from PySide6 import QtWidgets
        from dental_scheduler.models import ClinicSession, add_clinic_session, set_doctor_day_shifts
        from dental_scheduler.qt_ui.main_window import MainWindow
        from dental_scheduler.solver import find_overtime_standby_candidates

        st = create_demo_state()
        # 2027-01-02 is Saturday
        with self.assertRaises(ValueError):
            add_clinic_session(st, date="2027-01-02", period="EVE", doctor_code="C", start_time="18:00", end_time="19:00")
        with self.assertRaises(ValueError):
            set_doctor_day_shifts(st, "C", "2027-01-02", {"EVE"})
        with self.assertRaises(ValueError):
            ClinicSession.from_dict({
                "id": "2027-01-02_EVE_C",
                "date": "2027-01-02",
                "period": "EVE",
                "doctor_code": "C",
                "start_time": "18:00",
                "end_time": "19:00",
            })

        # Standby candidates on Saturday EVE must all be blocked
        standby = find_overtime_standby_candidates(st, None, "2027-01-09", period="EVE", doctor_code="C")
        self.assertTrue(all(not r["can_take_now"] for r in standby))

        # Even if injected in-memory, solver & lock validator & manual check must reject Saturday EVE
        st.clinics.append(
            ClinicSession(
                id="2027-01-02_EVE_C",
                date="2027-01-02",
                period="EVE",
                doctor_code="C",
                start_time="18:00",
                end_time="19:00",
                min_staff=1,
                desired_staff=1,
                min_independent=1,
                locked_assistants=["Aria"],
            )
        )
        warns = check_manual_assignment(st, "2027-01-02_EVE_C", "Aria")
        self.assertTrue(any("週六" in w for w in warns))
        confs = validate_locks(st)
        self.assertTrue(any(c.task_id == "2027-01-02_EVE_C" and "週六" in c.reason for c in confs))
        res = solve_schedule(st, time_limit_sec=5.0)
        self.assertEqual(res.clinic_assignments["2027-01-02_EVE_C"], [])

        # UI doctor maintenance stamp must not add Saturday EVE
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory() as tmpdir:
            win = MainWindow(state_dir=Path(tmpdir), auto_solve_on_empty=False, show_error_popup=False)
            try:
                win.doctor_maint_tab.edit_lock_switch.setChecked(False)
                win.doctor_maint_tab._selected_doctor = "C"
                win.doctor_maint_tab._selected_stamp = "EVE"
                win.doctor_maint_tab._stamp_date("2027-01-02")
                self.assertFalse(
                    any(c.date == "2027-01-02" and c.period == "EVE" and not c.cancelled for c in win.state.clinics)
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
        self.assertIn("尚未取得可行解", res.status_label)
        self.assertEqual(res.complete_clinics, 0)
        self.assertEqual(res.total_clinics, 136)
        self.assertEqual(len(res.gaps), 136)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
