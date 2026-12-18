"""Command line interface:  python -m ldp <command>      (python -m ldp demo  runs the whole story end to end)"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import config as C
from . import drift, events
from . import feature_store as FS
from . import features as F
from . import planstore as PS
from . import rbac, render, storage as S, synth, versioning
from .context import Context
from .orchestrator import run_pipeline
from .util import jdump, pdate, read_jsonl, write_json


def H(title: str) -> None:
    print("\n" + "=" * 100 + f"\n{title}\n" + "=" * 100)


def write_before_after() -> str:
    C.OUTPUTS.mkdir(parents=True, exist_ok=True)
    md = ["# Before vs after a schedule disruption (all three journeys)\n"]
    summary = {}
    for p in PS.list_plans():
        pid = p["plan_id"]
        vers = PS.list_versions(pid)
        v1, last = PS.load_plan(pid, 1), PS.load_plan(pid)
        if len(vers) < 2:
            continue
        md.append(f"\n## {pid} - {last['employee_name']} ({last['track']})\n")
        md.append("### BEFORE (v1)\n```\n" + render.plan_table(v1) + "\n```\n")
        for d in PS.list_diffs(pid):
            md.append("### EVENT\n```\n" + render.diff_table(d["diff"]) + f"\nlatency {d['latency_ms']} ms\n```\n")
        md.append(f"### AFTER (v{last['version']})\n```\n" + render.plan_table(last) + "\n```\n")
        summary[pid] = {"track": last["track"], "v1": {"projected_end": v1["risk"]["projected_end"], "capstone": v1["capstone"]["date"], "scheduled": v1["summary"]["modules_scheduled"],
                                                       "at_risk": v1["risk"]["at_risk"]},
                        f"v{last['version']}": {"projected_end": last["risk"]["projected_end"], "capstone": last["capstone"]["date"],
                                                "scheduled": sum(1 for m in last["modules"] if m["status"] == "scheduled"), "at_risk": last["risk"]["at_risk"],
                                                "deferred": [m["module_id"] for m in last["modules"] if m["status"] == "deferred"]},
                        "invariants_ok": last["invariants"]["ok"]}
        write_json(C.OUTPUTS / f"timeline_{pid}.json", {"v1": v1, "latest": last, "diffs": [d["diff"] for d in PS.list_diffs(pid)]})
    path = C.OUTPUTS / "before_after_all_cases.md"
    path.write_text("\n".join(md), encoding="utf-8")
    write_json(C.OUTPUTS / "before_after_summary.json", summary)
    return str(path)


def cmd_demo(a):
    os.environ["LDP_FAULTS"] = "schedule:2,adhoc:1"       # simulate flaky upstreams to show retries
    S.reset_all()
    H("1. SYNTHETIC SOURCES + ORCHESTRATED RUN  (ingest -> quality gates -> feature store -> plans -> listener)")
    synth.generate(quiet=True)
    print("  source systems: profiles(4 cases + 1 corrupt file), catalogue, schedule feeds, ad-hoc docs; injecting transient faults: schedule x2, adhoc x1")
    run = run_pipeline(echo=True)
    os.environ.pop("LDP_FAULTS", None)
    print("  ingest summary:", jdump(run["ingest"]))
    retries = [r for r in read_jsonl(C.LOGS / "audit.jsonl") if r["event"] == "retry"]
    print(f"  retries logged: {len(retries)} (see data/logs/audit.jsonl)  e.g. {retries[0]['what'] if retries else '-'} attempt {retries[0]['attempt'] if retries else '-'}")

    H("2. QUALITY GATES  -  pass vs quarantine")
    print(render.quality_table({"profiles": run["quality_profiles"]}))
    print("\n  counts:", jdump(run["quality"]))
    print("\n  quarantined catalogue modules / schedule rows / dead letters:")
    for ent in ("catalog_module", "schedule_signal"):
        for r in read_jsonl(C.QUARANTINE / f"{ent}.jsonl"):
            print(f"    [{ent}] {r['record_id']}: {[x['code'] for x in r['reasons']]}")
    for cat in ("profiles",):
        for r in read_jsonl(C.DEAD_LETTER / f"{cat}.jsonl"):
            print(f"    [dead_letter:{cat}] {r['source_id']}: {r['error']}")
    print("\n  fallbacks applied (WARN, record continues):")
    for r in read_jsonl(C.LOGS / "audit.jsonl"):
        if r["event"] == "fallback_applied":
            print(f"    {r.get('entity', 'profile')}:{r.get('record')}  {r.get('code') or r.get('type')}  {r.get('message', '')}")
    q = [r for r in read_jsonl(C.QUARANTINE / "profile.jsonl")][0]
    print(f"\n  E-4001 quarantine detail (payload stored PII-masked only): reasons={[ (x['code'], x['field']) for x in q['reasons']]}")
    print(f"    masked resume: {q['payload_masked']['resume_text'].splitlines()[1:3]}")
    with S.oltp() as c:
        print("  human review queue:", [dict(r) for r in c.execute("SELECT record_id, entity, reasons_json, status FROM review_queue")][:3], "...")

    ctx = Context()
    H("3. UNSAID EXPECTATIONS  -  parsed, reconciled against the JD, stored with provenance")
    for e in ctx.expectations("E-1001", C.AS_OF):
        print(f"  {e['exp_id']} skill={e['skill']!s:<18} in_JD={e['in_jd']!s:<5} match={e['match']['method']:<8} conf={e['confidence']}  sources={[p['ref'] for p in e['provenance']]}")

    H("4. FEATURE STORE  -  unified offline/online features, skew + leakage + fairness controls")
    rows = []
    for emp in ctx.employees():
        f = FS.get_online(emp)
        rows.append([emp, f["fit_score"], f["gap_count"], f["max_gap"], f["unsaid_delta"], f["promotion_readiness_gap"], f["ramp_urgency"], f["avg_weekly_hours"], f["target_date"]])
    print(render.table(rows, ["employee", "fit", "gaps", "maxgap", "unsaid", "promo_gap", "ramp_urg", "hrs/wk", "target"]))
    for emp in ctx.employees():
        sk = FS.check_skew(ctx, emp)
        lk = FS.leakage_probe(ctx, emp, C.AS_OF)
        fr = FS.fairness_counterfactual(ctx, emp, C.AS_OF)
        print(f"  {emp}: skew={sk['status']}  leak_free={lk['leak_free']}  fairness_invariant={fr['invariant']} "
              f"(hrs/wk {fr['avg_weekly_hours_with_signals']} with leave/shift/crunch vs {fr['avg_weekly_hours_without']} without; fitment unchanged)")
    p2 = ctx.profile("E-2001")
    late = [a for a in p2["appraisals"] if pdate(a["date"]) > C.AS_OF]
    print(f"  leakage trap: E-2001 has a future appraisal ({late[0]['date']}, rating {late[0]['rating']}) + promotion outcome label; features ignore both")
    rowsb = FS.build_training_frame(ctx, [("E-2001", C.AS_OF)])
    print(f"  training frame row keeps label separate: label={rowsb[0]['label']} label_date={rowsb[0]['label_date']} (strictly after as_of)")

    H("5. GENERATED PLANS (v1, DRAFT - pending human approval)")
    for pid in ("PLAN-E-1001", "PLAN-E-2001", "PLAN-E-3001"):
        print(render.plan_table(PS.load_plan(pid)) + "\n")
    p = PS.load_plan("PLAN-E-1001")["modules"][0]
    print("  evaluation attached to first onboarding module:", jdump({k: p["eval"][k] for k in ("template_id", "rubric_version", "task", "pass_threshold", "reviewer", "signoff")}))
    print("  no plan exists for E-4001:", PS.load_plan("PLAN-E-4001") is None)

    H("6. HUMAN-IN-THE-LOOP GATE")
    for who, role in (("AI-planner", "ld_partner"), ("M-201", "manager")):
        try:
            print(" ", PS.approve("PLAN-E-1001", who, role, "APPROVE", "looks right"))
        except PermissionError as e:
            print(f"  REFUSED: {e}")

    H("7. EVENT-DRIVEN SCHEDULE RECALCULATION")
    for name in ("crunch", "leave", "deadline", "poc_crunch"):
        ev = events.preset(name)
        events.emit(ev)
        print(f"  emitted {ev['event_id']}: {ev['note']}")
    bad = {"event_id": "EVT-bad-1", "type": "leave", "employee_id": "E-4001", "start": "2026-02-09", "end": "2026-02-10", "received_at": "2026-01-30"}
    events.emit(bad)
    results = events.process_inbox(once=True)
    for r in results:
        print("  ->", jdump({k: r[k] for k in r if k != "summary"}))
    dup = events.preset("crunch")
    events.emit(dup)
    print("  replay of crunch event ->", events.process_inbox(once=True)[0]["status"])
    for d in PS.list_diffs():
        print("\n" + render.diff_table(d["diff"]) + f"\n  recalculation latency: {d['latency_ms']} ms")
    path = write_before_after()
    print(f"\n  before/after artefacts: {path}")

    H("8. BEFORE vs AFTER SUMMARY")
    s = json.loads((C.OUTPUTS / "before_after_summary.json").read_text(encoding="utf-8"))
    rows = []
    for pid, v in s.items():
        last = [k for k in v if k.startswith("v") and k != "v1"][0]
        rows.append([pid, v["track"], v["v1"]["projected_end"], v[last]["projected_end"], v["v1"]["capstone"], v[last]["capstone"],
                     f"{v['v1']['scheduled']}->{v[last]['scheduled']}", f"{v['v1']['at_risk']}->{v[last]['at_risk']}", ",".join(v[last].get("deferred", [])) or "-", v["invariants_ok"]])
    print(render.table(rows, ["plan", "track", "end v1", "end now", "capstone v1", "capstone now", "modules", "at_risk", "deferred", "prereqs ok"]))
    for pid in ("PLAN-E-1001", "PLAN-E-2001", "PLAN-E-3001"):
        print(f"  {pid} versions:", [(v["version"], v["content_hash"][:8], v["reason"][:38]) for v in PS.list_versions(pid)])

    H("9. RBAC / DPDP  -  who sees what (E-1001's data)")
    ctx = Context()
    rows = []
    for role, who in (("employee", "E-1001"), ("manager", "M-201"), ("manager", "M-202"), ("ld_partner", "L-101"), ("promo_committee", "PC-01"), ("sme_assessor", "S-302"), ("privacy_officer", "P-001")):
        v = rbac.view_profile(ctx, "E-1001", role, who)
        rows.append([f"{role} ({who})", "DENIED" if v.get("_access") else ", ".join(f"{k}[{rbac.MATRIX[role][k]}]" for k in v if k in rbac.FIELDS) or "(no content)"])
    print(render.table(rows, ["role (requester)", "profile fields released [level]"], [28, 90]))
    print("  L&D partner view of interview (verdict + gap skills only):", jdump(rbac.view_profile(ctx, "E-1001", "ld_partner", "L-101")["interview"]))
    print("  schedule for manager (types/notes withheld):", jdump(rbac.view_schedule(ctx, "E-1001", "manager", "M-201", ctx.signals("E-1001", C.AS_OF))["availability"][:2]))
    with S.oltp() as c:
        print("  access_log entries:", c.execute("SELECT COUNT(*) n FROM access_log").fetchone()["n"])

    H("10. VERSIONING, REPRODUCIBILITY, DRIFT")
    rep = versioning.verify()
    print("  reproducibility:", jdump(rep["checks"]), "->", "REPRODUCIBLE" if rep["reproducible"] else "NOT REPRODUCIBLE")
    ver = PS.rollback("PLAN-E-1001", 1, "L-101", "ld_partner")
    print(f"  rollback demo: PLAN-E-1001 restored v1 content as v{ver}  (hash equal to v1: "
          f"{PS.list_versions('PLAN-E-1001')[0]['content_hash'] == PS.list_versions('PLAN-E-1001')[-1]['content_hash']})")
    dr = drift.report()
    for t in dr["triggers"]:
        print(f"  TRIGGER {t['trigger']:<18} {t['signal']}  ->  {t['action']}")
    print("  feature PSI:", jdump(dr["feature_psi"]))
    sim = drift.report(simulate=True)
    print("  simulated population shift:", [t["signal"] for t in sim["triggers"] if t["trigger"] == "FEATURE_DISTRIBUTION"])
    print(f"\nartefacts: {C.DATA}  (audit log: data/logs/audit.jsonl, outputs: data/outputs/, quarantine: data/quarantine/)")


def cmd_generate(a):
    synth.generate(quiet=False)


def cmd_run(a):
    run = run_pipeline(echo=True, replan=a.replan, employee_id=a.employee)
    print(render.quality_table({"profiles": run["quality_profiles"]}))


def cmd_reset(a):
    S.reset_all()
    print("lake, warehouse, oltp, vector, logs, events, versions cleared (source data kept)")


def cmd_plan(a):
    plan = PS.load_plan(f"PLAN-{a.employee}", a.version)
    print(render.plan_table(plan) if plan else "no such plan")
    if plan and a.json:
        print(json.dumps(plan, indent=2))


def cmd_emit(a):
    ev = json.load(open(a.preset, encoding="utf-8")) if os.path.exists(a.preset) else events.preset(a.preset)
    print("emitted", events.emit(ev))


def cmd_listen(a):
    for r in events.process_inbox(once=a.once, max_idle=a.max_idle):
        print(jdump(r))


def cmd_approve(a):
    print(PS.approve(a.plan, a.by, a.role, a.decision, a.comment))


def cmd_drift(a):
    print(json.dumps(drift.report(simulate=a.simulate), indent=2))


def cmd_verify(a):
    print(json.dumps(versioning.verify(a.run), indent=2))


def cmd_rollback(a):
    print("new version:", PS.rollback(a.plan, a.to_version, a.by, a.role))


def cmd_features(a):
    ctx = Context()
    if a.describe:
        print(render.table([[d["name"], d["version"], ",".join(t[:5] for t in d["tracks"]), "Y" if d["schedule_dependent"] else "", d["formula"][:70]] for d in F.describe()],
                           ["feature", "v", "tracks", "sched", "formula"]))
        print("registry version:", F.registry_version())
    for emp in ctx.employees():
        print(emp, "skew:", FS.check_skew(ctx, emp)["status"], "| leak-free:", FS.leakage_probe(ctx, emp, C.AS_OF)["leak_free"],
              "| fairness invariant:", FS.fairness_counterfactual(ctx, emp, C.AS_OF)["invariant"])


def cmd_rbac(a):
    ctx = Context()
    print(json.dumps(rbac.view_profile(ctx, a.employee, a.role, a.requester), indent=2))


def cmd_eval(a):
    print(drift.record_eval(a.plan, a.module, a.score, a.reviewer, a.threshold))


def cmd_audit(a):
    for r in read_jsonl(C.LOGS / "audit.jsonl")[-a.n:]:
        print(jdump(r))


def cmd_quarantine(a):
    if a.resolve_id is not None:
        print(json.dumps(S.resolve_review_item(a.resolve_id, a.resolution, a.by, a.role, a.note), indent=2))
    else:
        print(json.dumps(S.list_review_queue(status=a.status), indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ldp", description="L&D competency / onboarding / career-progression pipeline prototype")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="reset + generate + run everything and narrate it").set_defaults(fn=cmd_demo)
    sub.add_parser("generate", help="write synthetic source data").set_defaults(fn=cmd_generate)
    r = sub.add_parser("run", help="run the orchestrated pipeline")
    r.add_argument("--replan", action="store_true")
    r.add_argument("--employee", help="on-demand single employee ID")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("reset", help="clear generated state").set_defaults(fn=cmd_reset)
    p = sub.add_parser("plan", help="show a plan")
    p.add_argument("employee")
    p.add_argument("--version", type=int)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_plan)
    e = sub.add_parser("emit", help="emit a schedule event (preset: crunch|leave|deadline|poc_crunch, or a JSON file)")
    e.add_argument("preset")
    e.set_defaults(fn=cmd_emit)
    l = sub.add_parser("listen", help="process the event inbox")
    l.add_argument("--once", action="store_true")
    l.add_argument("--max-idle", type=float, default=5.0)
    l.set_defaults(fn=cmd_listen)
    ap2 = sub.add_parser("approve", help="human approval of a plan")
    ap2.add_argument("plan")
    ap2.add_argument("--by", required=True)
    ap2.add_argument("--role", required=True)
    ap2.add_argument("--decision", default="APPROVE")
    ap2.add_argument("--comment", default="")
    ap2.set_defaults(fn=cmd_approve)
    d = sub.add_parser("drift", help="drift / continual-learning trigger report")
    d.add_argument("--simulate", action="store_true")
    d.set_defaults(fn=cmd_drift)
    v = sub.add_parser("verify", help="verify a run is reproducible")
    v.add_argument("run", nargs="?")
    v.set_defaults(fn=cmd_verify)
    rb = sub.add_parser("rollback", help="restore an earlier plan version (human)")
    rb.add_argument("plan")
    rb.add_argument("to_version", type=int)
    rb.add_argument("--by", required=True)
    rb.add_argument("--role", default="ld_partner")
    rb.set_defaults(fn=cmd_rollback)
    f = sub.add_parser("features", help="feature registry + skew/leakage/fairness checks")
    f.add_argument("--describe", action="store_true")
    f.set_defaults(fn=cmd_features)
    rb2 = sub.add_parser("rbac", help="field-level access view of a profile")
    rb2.add_argument("employee")
    rb2.add_argument("--role", required=True)
    rb2.add_argument("--requester", required=True)
    rb2.set_defaults(fn=cmd_rbac)
    ev = sub.add_parser("eval-record", help="record a human reviewer's evaluation score")
    ev.add_argument("plan")
    ev.add_argument("module")
    ev.add_argument("score", type=float)
    ev.add_argument("--reviewer", required=True)
    ev.add_argument("--threshold", type=float, default=0.7)
    ev.set_defaults(fn=cmd_eval)
    au = sub.add_parser("audit", help="tail the structured audit log")
    au.add_argument("-n", type=int, default=20)
    au.set_defaults(fn=cmd_audit)
    qr = sub.add_parser("quarantine", help="list or resolve quarantine review_queue items")
    qr.add_argument("--status", help="filter by status (OPEN|RESOLVED|DISMISSED)")
    qr.add_argument("--resolve-id", type=int, help="review_queue ID to resolve")
    qr.add_argument("--resolution", default="RESOLVED")
    qr.add_argument("--by", default="L-101")
    qr.add_argument("--role", default="ld_partner")
    qr.add_argument("--note", default="")
    qr.set_defaults(fn=cmd_quarantine)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
