"""Behavioural tests for the pipeline. Run:  python3 -m unittest discover -s tests -v"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ldp import config as C                       # noqa: E402
from ldp import drift, events, ingest, pii, rbac, storage as S, synth, versioning  # noqa: E402
from ldp import feature_store as FS               # noqa: E402
from ldp import features as F                     # noqa: E402
from ldp import planstore as PS                   # noqa: E402
from ldp import scheduler as SCH                  # noqa: E402
from ldp.context import Context                   # noqa: E402
from ldp.orchestrator import run_pipeline         # noqa: E402
from ldp.quality import QCtx, validate_catalog, validate_profile  # noqa: E402
from ldp.util import read_jsonl, set_run          # noqa: E402


def fresh_root():
    d = tempfile.mkdtemp(prefix="ldp_test_")
    C.set_root(d)
    synth.generate()
    return d


class Base(unittest.TestCase):
    pipe = None

    @classmethod
    def boot(cls):
        os.environ.pop("LDP_FAULTS", None)
        cls.root = fresh_root()
        cls.pipe = run_pipeline(echo=False)
        cls.ctx = Context()

    @classmethod
    def setUpClass(cls):
        cls.boot()


class TestQualityGates(Base):
    def status(self, emp):
        return next(r for r in self.pipe["quality_profiles"] if r.get("employee_id") == emp)

    def test_valid_cases_pass(self):
        for e in ("E-1001", "E-2001", "E-3001"):
            self.assertEqual(self.status(e)["status"], "PASS", e)

    def test_malformed_case_is_quarantined_for_all_planted_defects(self):
        r = self.status("E-4001")
        self.assertEqual(r["status"], "QUARANTINE")
        for code in ("MISSING_JD_VERSION", "CONFLICTING_FEEDBACK", "PII_SENSITIVE_ID", "INVALID_DATE_RANGE"):
            self.assertIn(code, r["errors"])
        self.assertIsNone(PS.load_plan("PLAN-E-4001"), "quarantined record must never produce a plan")
        self.assertTrue(any(x["record_id"] == "PROF-E-4001" for x in read_jsonl(C.QUARANTINE / "profile.jsonl")))

    def test_quarantine_and_silver_hold_only_masked_pii(self):
        blob = (
            (C.QUARANTINE / "profile.jsonl").read_text(encoding="utf-8")
            + (C.SILVER / "profiles.jsonl").read_text(encoding="utf-8")
            + (C.SILVER / "adhoc_chunks.jsonl").read_text(encoding="utf-8")
        )
        for raw in ("1234 5678 9012", "ABCDE1234F", "test.record@gmail.com", "98765 43210", "kt-owner@example-corp.com"):
            self.assertNotIn(raw, blob)
        self.assertIn("[REDACTED:AADHAAR]", blob)

    def test_corrupt_file_dead_lettered_and_pipeline_continues(self):
        self.assertEqual(self.pipe["status"], "SUCCESS")
        dl = read_jsonl(C.DEAD_LETTER / "profiles.jsonl")
        self.assertEqual([d["source_id"] for d in dl], ["profiles/zz_corrupt.json"])

    def test_catalogue_gate(self):
        ids = {r["record_id"] for r in read_jsonl(C.QUARANTINE / "catalog_module.jsonl")}
        self.assertEqual(ids, {"OBS-5"})
        self.assertNotIn("OBS-5", self.ctx.modules)
        self.assertEqual(self.ctx.modules["GIT-3"]["rubric_version"], 3)            # outdated v2 pin repaired
        self.assertEqual(self.ctx.modules["GIT-3"]["rubric_version_pinned"], 2)

    def test_malformed_schedule_row_quarantined(self):
        self.assertEqual({r["record_id"] for r in read_jsonl(C.QUARANTINE / "schedule_signal.jsonl")}, {"E-1001:leave:2026-02-12"})

    def test_outdated_jd_is_repinned_not_rejected(self):
        rec = json.loads((C.SRC / "profiles" / "case1_new_hire.json").read_text(encoding="utf-8"))
        rec["jd_version"] = 1
        q = QCtx(jds=self.ctx.jds, jd_current=self.ctx.jd_current, hrms=self.ctx.hrms, skill_matrix_ids=set(), feed_meta=self.ctx.feed_meta)
        res = validate_profile(rec, q)
        self.assertEqual(res.status, "PASS_WITH_WARNINGS")
        self.assertEqual(res.fallbacks[0], {"type": "JD_REPIN", "from": 1, "to": 2})

    def test_missing_schedule_feed_uses_capacity_fallback(self):
        rec = json.loads((C.SRC / "profiles" / "case1_new_hire.json").read_text(encoding="utf-8"))
        q = QCtx(jds=self.ctx.jds, jd_current=self.ctx.jd_current, hrms=self.ctx.hrms, skill_matrix_ids=set(),
                 feed_meta={**self.ctx.feed_meta, "employees_covered": []})
        res = validate_profile(rec, q)
        self.assertIn("SCHEDULE_FEED_MISSING_FOR_EMPLOYEE", [w["code"] for w in res.warnings])
        self.assertEqual(res.fallbacks[0]["type"], "CAPACITY_DEFAULT")

    def test_catalogue_cycle_and_dangling_prereq_detected(self):
        r = [dict(template_id="R", version=1, status="current")]
        mk = lambda i, p: dict(module_id=i, skill="Python", hours=1, prereqs=p, rubric_template="R", rubric_version=1)
        valid, quar, _ = validate_catalog([mk("A", ["B"]), mk("B", ["A"]), mk("C", ["Z"]), mk("D", [])], r, {"Python"})
        self.assertEqual([m["module_id"] for m in valid], ["D"])
        self.assertEqual({m["module_id"] for m, _ in quar}, {"A", "B", "C"})

    def test_pii_classes(self):
        _, f = pii.mask_text("mail a@b.com call +91 98765 43210 aadhaar 1234 5678 9012 pan ABCDE1234F")
        self.assertEqual({x["type"] for x in f}, {"EMAIL", "PHONE", "AADHAAR", "PAN"})

    def test_unsaid_expectations_have_provenance_and_jd_reconciliation(self):
        ex = {e["skill"]: e for e in self.ctx.expectations("E-1001", C.AS_OF)}
        for sk in ("Ops Handoff", "Legacy Jenkins", "Stakeholder Updates"):
            self.assertFalse(ex[sk]["in_jd"])
        self.assertTrue(ex["Kafka"]["in_jd"])
        self.assertEqual(len(ex["Legacy Jenkins"]["provenance"]), 2)                # Week-1 note + KT doc merged
        self.assertTrue(all(p["ref"] for e in ex.values() for p in e["provenance"]))
        self.assertIn(None, ex)                                                       # unmapped duty kept for human review


class TestFeatures(Base):
    def test_no_leakage_from_future_records_or_labels(self):
        for emp in self.ctx.employees():
            self.assertTrue(FS.leakage_probe(self.ctx, emp, C.AS_OF)["leak_free"], emp)

    def test_future_data_would_change_features_if_it_leaked(self):
        early = F.compute_all(self.ctx, "E-2001", C.AS_OF)
        late = F.compute_all(self.ctx, "E-2001", date(2026, 7, 1))        # at a later as_of the 2026-06-30 appraisal is legitimately visible
        self.assertNotEqual(early["promotion_readiness_gap"], late["promotion_readiness_gap"])
        self.assertNotEqual(early["current_skill_levels"], late["current_skill_levels"])

    def test_training_frame_rejects_label_leakage(self):
        row = FS.build_training_frame(self.ctx, [("E-2001", C.AS_OF)])[0]
        self.assertNotIn("promotion_decision", json.dumps(row["features"]))
        with self.assertRaises(ValueError):
            FS.build_training_frame(self.ctx, [("E-2001", date(2026, 7, 2))])

    def test_no_training_serving_skew(self):
        for emp in self.ctx.employees():
            self.assertEqual(FS.check_skew(self.ctx, emp)["status"], "OK", emp)

    def test_fairness_leave_and_shift_do_not_change_fitment(self):
        res = [FS.fairness_counterfactual(self.ctx, e, C.AS_OF) for e in self.ctx.employees()]
        self.assertTrue(all(r["invariant"] for r in res))
        self.assertTrue(all(r["capacity_changed"] for r in res))                       # ...but capacity (timing) does change

    def test_evidence_discount_and_unsaid_targets(self):
        g = FS.get_online("E-1001")["skill_gaps"]
        self.assertEqual(g["Kafka"]["current"], 2)                                    # claimed 3 yrs but interview flagged a high gap
        self.assertTrue(g["Ops Handoff"]["unsaid"])
        self.assertEqual(FS.get_online("E-1001")["unsaid_delta"], 4)

    def test_registry_documents_every_feature(self):
        for d in F.describe():
            self.assertTrue(d["source"] and d["formula"] and d["version"])
        fit = [d["name"] for d in F.describe() if not d["schedule_dependent"]]
        self.assertIn("skill_gaps", fit)
        self.assertNotIn("daily_capacity_hours", fit)


class TestPlans(Base):
    def test_plans_are_prerequisite_ordered_and_valid(self):
        for p in PS.list_plans():
            plan = PS.load_plan(p["plan_id"])
            self.assertTrue(plan["invariants"]["ok"], plan["invariants"])
            seen = set()
            for m in plan["modules"]:
                if m["status"] == "scheduled":
                    for pre in m["prereqs"]:
                        in_plan = [x for x in plan["modules"] if x["module_id"] == pre]
                        if in_plan:
                            self.assertIn(pre, seen, f"{m['module_id']} before prerequisite {pre}")
                    seen.add(m["module_id"])

    def test_every_module_has_rubric_reviewer_and_human_signoff(self):
        for p in PS.list_plans():
            plan = PS.load_plan(p["plan_id"])
            self.assertEqual(plan["status"], "DRAFT_PENDING_HUMAN_APPROVAL")
            for m in [m for m in plan["modules"] if m["status"] == "scheduled"] + [plan["capstone"]]:
                ev = m.get("eval", m)
                self.assertEqual(ev["signoff"], "HUMAN_REQUIRED")
                self.assertTrue(ev["reviewer"]["id"] and ev["criteria"] and 0 < ev["pass_threshold"] <= 1)
            self.assertNotIn("promotion_decision", json.dumps(plan))

    def test_poc_defers_nice_to_have_and_keeps_must_haves(self):
        plan = PS.load_plan("PLAN-E-3001")
        st = {m["module_id"]: m["status"] for m in plan["modules"]}
        for must in ("SNF-2", "SNF-3", "DBT-2", "DBT-3"):
            self.assertEqual(st[must], "scheduled")
        self.assertEqual((st["AF-2"], st["PY-3"]), ("deferred", "deferred"))            # prerequisite-only module descoped with its dependent
        self.assertFalse(plan["risk"]["at_risk"])

    def test_human_gate_rejects_non_human_approvers(self):
        with self.assertRaises(PermissionError):
            PS.approve("PLAN-E-1001", "AI-planner", "ld_partner")
        with self.assertRaises(PermissionError):
            PS.approve("PLAN-E-1001", "S-301", "sme_assessor")

    def test_rbac(self):
        c = self.ctx
        self.assertEqual(rbac.view_profile(c, "E-1001", "manager", "M-202"), {"_access": "DENIED"})
        self.assertEqual(rbac.view_profile(c, "E-1001", "promo_committee", "PC-01"), {"_access": "DENIED"})
        ld = rbac.view_profile(c, "E-1001", "ld_partner", "L-101")
        self.assertEqual(ld["interview"]["notes"], "[withheld]")
        self.assertNotIn("feedback_360", rbac.view_profile(c, "E-2001", "ld_partner", "L-101"))
        pc = rbac.view_profile(c, "E-2001", "promo_committee", "PC-01")
        self.assertIn("feedback_360", pc)
        self.assertNotIn("interview", pc)
        self.assertNotIn("type", json.dumps(rbac.view_schedule(c, "E-1001", "manager", "M-201", c.signals("E-1001", C.AS_OF))["availability"]))

    def test_run_is_reproducible_from_manifest(self):
        rep = versioning.verify(self.pipe["run_id"])
        self.assertTrue(rep["reproducible"], rep)


class TestEvents(Base):
    """Mutates plans: every test gets a brand-new root."""

    @classmethod
    def setUpClass(cls):
        pass

    def setUp(self):
        type(self).boot()

    def test_release_crunch_recalculation(self):
        before = PS.load_plan("PLAN-E-1001")
        res = events.handle_event(events.preset("crunch"))
        self.assertEqual(res["status"], "APPLIED")
        after = PS.load_plan("PLAN-E-1001")
        self.assertEqual((before["version"], after["version"]), (1, 2))
        self.assertTrue(res["invariants_ok"])
        self.assertEqual([m["module_id"] for m in before["modules"]], [m["module_id"] for m in after["modules"]])   # order (prereqs) kept
        # 6h/week -> 1.5h/week during the crunch window
        daily = FS.get_online("E-1001")["daily_capacity_hours"]
        crunch = [v for k, v in daily.items() if "2026-02-02" <= k <= "2026-02-13"]
        working = [v for v in crunch if v > 0]          # weekends/holidays are 0 regardless
        self.assertTrue(working and all(abs(v - 0.3) < 1e-6 for v in working))
        # completed work frozen, remaining work pushed out
        eff = date(2026, 1, 28)
        for b, a in zip(before["modules"], after["modules"]):
            if b["end"] and date.fromisoformat(b["end"]) < eff:
                self.assertEqual((b["start"], b["end"], b["eval"]["checkpoint_date"]), (a["start"], a["end"], a["eval"]["checkpoint_date"]))
        self.assertGreater(after["risk"]["projected_end"], before["risk"]["projected_end"])
        d = PS.list_diffs("PLAN-E-1001")[-1]["diff"]
        self.assertGreater(d["summary"]["modules_rescheduled"], 0)
        self.assertEqual((d["from_version"], d["to_version"]), (1, 2))

    def test_leave_event_pushes_timeline_and_no_work_on_leave_days(self):
        events.handle_event(events.preset("leave"))
        plan = PS.load_plan("PLAN-E-2001")
        days = {d for m in plan["modules"] if m["status"] == "scheduled" for d, _ in m["alloc"]}
        self.assertFalse({d for d in days if "2026-02-09" <= d <= "2026-02-20"})
        self.assertTrue(plan["invariants"]["ok"])

    def test_poc_events_apply_in_event_time_order_and_flag_risk_for_humans(self):
        events.emit(events.preset("poc_crunch"))
        events.emit(events.preset("deadline"))
        res = events.process_inbox(once=True)
        self.assertEqual([r["status"] for r in res if "E-3001" in r["event_id"]], ["APPLIED", "APPLIED"])
        self.assertEqual([r["event_id"] for r in res], ["EVT-E-3001-poc_deadline_shift-2026-01-28", "EVT-E-3001-capacity_override-2026-01-30"])
        plan = PS.load_plan("PLAN-E-3001")
        self.assertEqual(plan["version"], 3)
        self.assertEqual(plan["risk"]["target_date"], "2026-02-20")
        self.assertEqual(plan["capstone"]["date"], "2026-02-20")
        self.assertTrue(plan["invariants"]["ok"])
        if plan["risk"]["at_risk"]:
            self.assertIn("escalate", plan["risk"]["recommended_human_action"])

    def test_idempotent_and_validated(self):
        ev = events.preset("crunch")
        events.handle_event(ev)
        self.assertEqual(events.handle_event(ev)["status"], "DUPLICATE_IGNORED")
        bad = dict(ev, event_id="E-x", employee_id="E-4001")
        self.assertEqual(events.handle_event(bad)["reasons"], ["NO_ACTIVE_PLAN"])
        bad2 = dict(ev, event_id="E-y", type="poc_deadline_shift", new_deadline="2026-02-20")
        self.assertEqual(events.handle_event(bad2)["status"], "REJECTED")           # deadline shift on a non-PoC plan

    def test_listener_survives_garbage_files(self):
        inbox = C.EVENTS / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "garbage.json").write_text("{not json")
        res = events.process_inbox(once=True)
        self.assertEqual(res[0]["status"], "ERROR")

    def test_rollback_restores_content_as_new_version(self):
        events.handle_event(events.preset("crunch"))
        v = PS.rollback("PLAN-E-1001", 1, "L-101", "ld_partner")
        vs = PS.list_versions("PLAN-E-1001")
        self.assertEqual(vs[0]["content_hash"], vs[-1]["content_hash"])
        self.assertEqual(v, vs[-1]["version"])

    def test_drift_triggers(self):
        events.handle_event(events.preset("crunch"))
        events.handle_event(events.preset("deadline"))
        events.handle_event(events.preset("poc_crunch"))
        kinds = {t["trigger"] for t in drift.report()["triggers"]}
        self.assertTrue({"JD_CHANGED", "NEW_TECH_TERMS", "RUBRIC_PIN_STALE", "SCHEDULE_SLIPPAGE"} <= kinds)
        self.assertGreater(drift.psi([0.7] * 50 + [0.75] * 50, [0.5] * 50 + [0.55] * 50), 0.25)
        self.assertLess(drift.psi([0.5, 0.6, 0.7] * 30, [0.5, 0.6, 0.7] * 30), 0.01)


class TestIngestResilience(unittest.TestCase):
    def setUp(self):
        self.root = fresh_root()
        set_run("R-test")

    def tearDown(self):
        os.environ.pop("LDP_FAULTS", None)

    def test_transient_faults_are_retried(self):
        os.environ["LDP_FAULTS"] = "schedule:2"
        out = ingest.ingest_all("R-test")
        self.assertEqual(out["summary"]["schedule"]["dead_lettered"], 0)
        self.assertEqual(out["summary"]["schedule"]["retried"], 2)

    def test_exhausted_retries_dead_letter_one_source_and_continue(self):
        os.environ["LDP_FAULTS"] = "profiles:3"
        out = ingest.ingest_all("R-test")
        self.assertEqual(out["summary"]["profiles"]["dead_lettered"], 1)
        self.assertEqual(out["summary"]["profiles"]["written"], 4)

    def test_bronze_is_idempotent(self):
        a = ingest.ingest_all("R-1")
        b = ingest.ingest_all("R-2")
        self.assertEqual(sum(v["written"] for v in b["summary"].values()), 0)
        self.assertEqual(sum(v["unchanged"] for v in b["summary"].values()), sum(v["written"] for v in a["summary"].values()))


class TestCodeGapEnhancements(Base):
    def test_data_profiling_summary_generated(self):
        summary = read_jsonl(C.SILVER / "profile_summary.jsonl")[0]
        self.assertEqual(summary["tracks"], {"onboarding": 2, "promotion": 1, "work_stack_shift": 1})
        self.assertGreater(summary["avg_core_completeness"], 0.8)
        self.assertIn("AADHAAR", summary["pii_detections_by_type"])

    def test_on_demand_single_employee_run(self):
        res = run_pipeline(echo=False, replan=True, employee_id="E-1001")
        self.assertEqual(res["mode"], "on_demand")
        self.assertEqual(list(res["plans"]), ["PLAN-E-1001"])
        self.assertEqual(res["plans"]["PLAN-E-1001"]["status"], "GENERATED")

    def test_quarantine_review_queue_resolution(self):
        open_items = S.list_review_queue(status="OPEN")
        self.assertGreaterEqual(len(open_items), 3)
        with self.assertRaises(PermissionError):
            S.resolve_review_item(open_items[0]["id"], "RESOLVED", "AI-bot", "ld_partner")
        updated = S.resolve_review_item(open_items[0]["id"], "RESOLVED", "L-101", "ld_partner", "Fixed upstream")
        self.assertEqual(updated["status"], "RESOLVED")
        self.assertEqual(updated["resolved_by"], "L-101")


if __name__ == "__main__":
    unittest.main()
