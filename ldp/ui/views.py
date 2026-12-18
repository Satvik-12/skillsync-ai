"""Minimalist Streamlit tab views implementing the four core operational workflows."""
from __future__ import annotations

import json
from datetime import date

import streamlit as st

from ldp import config as C
from ldp import events
from ldp import features as F
from ldp import planstore as PS
from ldp import storage as S
from ldp.context import Context
from ldp.ui import backend as B
from ldp.ui.components import pill, render_kpis, render_table, status_tone


def render_overview(data: dict) -> None:
    run = data["latest_run"] or {}
    q = run.get("quality", {})
    render_kpis(
        [
            ("Profiles passed", str(q.get("profiles_pass", 0) + q.get("profiles_pass_with_warnings", 0))),
            ("Quarantined", str(q.get("profiles_quarantined", 0))),
            ("Active plans", str(len(data["plans"]))),
            ("Pipeline status", str(run.get("status", "IDLE"))),
        ]
    )

    c_batch, c_emp, c_ondemand, c_fault = st.columns([1.35, 1.0, 1.25, 1.4], vertical_alignment="center")
    with c_batch:
        if st.button("Run batch pipeline", type="primary", use_container_width=True):
            res = B.trigger_pipeline(replan=True, inject_faults=bool(st.session_state.get("fault_sim", False)))
            st.session_state["last_msg"] = f"Batch run {res['run_id']} finished: {res['status']}"
            st.rerun()
    with c_emp:
        target_emp = st.selectbox("On-demand employee", ["E-1001", "E-2001", "E-3001"], label_visibility="collapsed")
    with c_ondemand:
        if st.button("Run on-demand", use_container_width=True):
            res = B.trigger_pipeline(
                replan=True,
                employee_id=target_emp,
                inject_faults=bool(st.session_state.get("fault_sim", False)),
            )
            st.session_state["last_msg"] = f"On-demand run {res['run_id']} for {target_emp}: {res['status']}"
            st.rerun()
    with c_fault:
        st.checkbox("Simulate upstream timeouts", value=False, key="fault_sim")

    if st.session_state.get("last_msg"):
        st.info(st.session_state.pop("last_msg"))

    st.header("Stage execution")
    stages = run.get("stages", [])
    render_table(
        ["Stage", "Status", "Duration (s)"],
        [[s["stage"], s["status"], f"{s['seconds']:.3f}"] for s in stages],
        pill_cols={1},
        mono_cols={2},
    )

    with st.expander("Recent audit trail"):
        audit_rows = [
            [r.get("ts", "")[:19], r.get("stage"), r.get("event"), r.get("level")]
            for r in data["audit_tail"][:15]
        ]
        render_table(["Timestamp", "Stage", "Event", "Level"], audit_rows, pill_cols={3}, mono_cols={0})


def render_quality(data: dict) -> None:
    st.header("Validation gates")
    prof_rows = [
        [
            r["record_id"],
            r.get("employee_id") or "-",
            r["status"],
            ", ".join(sorted(set(r.get("errors", [])))) or "-",
            ", ".join(r.get("fallbacks", [])) or "-",
        ]
        for r in data["quality_report"]
        if r.get("record_id", "").startswith("PROF-") or "corrupt" in str(r.get("record_id", ""))
    ]
    render_table(["Record", "Employee", "Result", "Errors", "Fallbacks"], prof_rows, pill_cols={2}, mono_cols={0, 1})

    st.header("Quarantine review queue")
    queue = data["review_queue"]
    open_items = [q for q in queue if q["status"] == "OPEN"]
    if not queue:
        st.caption("No records in quarantine review queue.")
    else:
        render_table(
            ["ID", "Record", "Entity", "Reasons", "Status", "Resolved by"],
            [
                [q["id"], q["record_id"], q["entity"], ", ".join(json.loads(q["reasons_json"])), q["status"], q.get("resolved_by") or "-"]
                for q in queue
            ],
            pill_cols={4},
            mono_cols={0, 1},
        )
        if open_items:
            col_sel, col_btn1, col_btn2 = st.columns([2, 1, 1])
            with col_sel:
                selected_id = st.selectbox(
                    "Open item",
                    [q["id"] for q in open_items],
                    format_func=lambda i: next(f"#{x['id']} {x['record_id']}" for x in open_items if x["id"] == i),
                    label_visibility="collapsed",
                )
            with col_btn1:
                if st.button("Resolve item", use_container_width=True):
                    S.resolve_review_item(selected_id, "RESOLVED", "L-101", "ld_partner", "Reviewed in UI")
                    st.rerun()
            with col_btn2:
                if st.button("Dismiss item", use_container_width=True):
                    S.resolve_review_item(selected_id, "DISMISSED", "L-101", "ld_partner", "Dismissed in UI")
                    st.rerun()

    if data["quarantined_profiles"]:
        with st.expander("Masked PII evidence (E-4001)"):
            qrec = data["quarantined_profiles"][0]
            st.code(qrec["payload_masked"].get("resume_text", ""), language="text")

    st.header("Week-1 unsaid expectations (E-1001)")
    ctx = Context()
    if "E-1001" in ctx.employees():
        exp_rows = [
            [
                e["skill"] or "(Unmapped duty)",
                "Yes" if e["in_jd"] else "No",
                e["match"]["method"],
                f"{e['confidence']:.2f}",
                ", ".join(p["ref"] for p in e["provenance"]),
            ]
            for e in ctx.expectations("E-1001", C.AS_OF)
        ]
        render_table(["Skill", "In JD", "Match", "Confidence", "Sources"], exp_rows, mono_cols={3})

    with st.expander("Dataset profiling summary"):
        ps = data["profile_summary"]
        if ps:
            render_table(
                ["Metric", "Value"],
                [
                    ["Tracks", json.dumps(ps.get("tracks", {}))],
                    ["Core field completeness", f"{ps.get('avg_core_completeness', 0) * 100:.0f}%"],
                    ["PII detections masked", json.dumps(ps.get("pii_detections_by_type", {}))],
                    ["Valid schedule signals", ps.get("schedule_signals_valid", 0)],
                    ["Valid catalogue modules", ps.get("catalog_modules_valid", 0)],
                ],
                mono_cols={1},
            )


def render_plans() -> None:
    plans = PS.list_plans()
    if not plans:
        st.warning("No active plans found. Run the pipeline from Overview.")
        return

    labels = {"PLAN-E-1001": "E-1001: Aarav Mehta (Onboarding)", "PLAN-E-2001": "E-2001: Priya Nair (Promotion)", "PLAN-E-3001": "E-3001: Rohan Iyer (PoC Shift)"}
    plan_ids = [p["plan_id"] for p in plans]
    sel_pid = st.selectbox("Select employee plan", plan_ids, format_func=lambda x: labels.get(x, x))
    plan = PS.load_plan(sel_pid)
    if not plan:
        return

    risk = plan["risk"]
    cap = plan["capstone"]
    st.markdown(
        f"{pill(plan['status'], status_tone(plan['status']))} &nbsp; "
        f'<span class="ldp-meta-line">Version {plan["version"]} | Target {risk["target_date"]} | '
        f'Projected end {risk["projected_end"]} | Slack {risk["slack_days"]}d</span>',
        unsafe_allow_html=True,
    )

    mod_rows = [
        [
            m["order"],
            m["module_id"],
            f"{m['hours']:g}h",
            m["start"] or "DEFERRED",
            m["end"] or "-",
            m["eval"]["checkpoint_date"] or "-",
            m["eval"]["reviewer"]["name"],
            f"{m['eval']['template_id']} >= {m['eval']['pass_threshold']}",
        ]
        for m in plan["modules"]
    ]
    render_table(
        ["#", "Module", "Hours", "Start", "End", "Eval date", "Reviewer", "Rubric"],
        mod_rows,
        pill_cols={3} if any(m["status"] != "scheduled" for m in plan["modules"]) else set(),
        mono_cols={0, 1, 2, 3, 4, 5},
    )
    st.caption(f"Capstone: {cap['type']} on {cap['date']} (Reviewer: {cap['reviewer']['name']}, sign-off required).")

    st.header("Human approval gate")
    c_ai, c_mgr = st.columns(2)
    with c_ai:
        if st.button("Test AI approval (must fail)", use_container_width=True):
            try:
                PS.approve(sel_pid, "AI-planner", "ld_partner", "APPROVE")
            except PermissionError as exc:
                st.session_state["gate_feedback"] = ("err", str(exc))
            st.rerun()
    with c_mgr:
        if st.button("Approve as human (M-201)", type="primary", use_container_width=True):
            res = PS.approve(sel_pid, "M-201", "manager", "APPROVE", "Approved in UI")
            st.session_state["gate_feedback"] = ("ok", f"{res['plan_id']} v{res['version']} -> {res['status']}")
            st.rerun()

    if st.session_state.get("gate_feedback"):
        kind, msg = st.session_state.pop("gate_feedback")
        if kind == "err":
            st.error(msg)
        else:
            st.success(msg)

    st.header("Live schedule disruption")
    b1, b2, b3 = st.columns(3)
    with b1:
        if st.button("Release crunch (E-1001)", use_container_width=True):
            res = B.apply_schedule_event(events.preset("crunch"))
            st.session_state["event_feedback"] = res
            st.rerun()
    with b2:
        if st.button("Approved leave (E-2001)", use_container_width=True):
            res = B.apply_schedule_event(events.preset("leave"))
            st.session_state["event_feedback"] = res
            st.rerun()
    with b3:
        if st.button("PoC deadline + crunch (E-3001)", use_container_width=True):
            r1 = B.apply_schedule_event(events.preset("deadline"))
            r2 = B.apply_schedule_event(events.preset("poc_crunch"))
            st.session_state["event_feedback"] = r2 if r2.get("status") == "APPLIED" else r1
            st.rerun()

    with st.expander("Custom schedule event"):
        with st.form("custom_evt"):
            ce1, ce2 = st.columns(2)
            emp_id = ce1.selectbox("Employee", ["E-1001", "E-2001", "E-3001"])
            etype = ce2.selectbox("Event type", ["release_crunch", "leave", "shift_change"])
            d1, d2, hrs = st.columns(3)
            start_d = d1.date_input("Start", value=date(2026, 2, 2))
            end_d = d2.date_input("End", value=date(2026, 2, 13))
            hpw = hrs.number_input("Hours/week", min_value=0.0, max_value=10.0, value=1.5, step=0.5)
            if st.form_submit_button("Apply custom event"):
                ev = {
                    "event_id": f"EVT-UI-{emp_id}-{etype}-{start_d.isoformat()}",
                    "type": etype,
                    "employee_id": emp_id,
                    "start": start_d.isoformat(),
                    "end": end_d.isoformat(),
                    "hours_per_week": float(hpw),
                    "received_at": date(2026, 1, 29).isoformat(),
                    "source": "streamlit_ui",
                    "note": "Custom disruption from UI",
                }
                st.session_state["event_feedback"] = B.apply_schedule_event(ev)
                st.rerun()

    if st.session_state.get("event_feedback"):
        ev_res = st.session_state["event_feedback"]
        st.caption(f"Last event: {ev_res.get('event_id')} -> {ev_res.get('status')} (latency: {ev_res.get('latency_ms', '-')} ms)")

    diffs = PS.list_diffs(sel_pid)
    if diffs:
        latest_diff = diffs[-1]["diff"]
        changed = [m for m in latest_diff["modules"] if m["change"] != "unchanged"]
        st.caption(
            f"Latest timeline diff v{latest_diff['from_version']} -> v{latest_diff['to_version']} "
            f"| Rescheduled: {latest_diff['summary']['modules_rescheduled']} "
            f"| Max delay: {latest_diff['summary']['max_delay_days']}d "
            f"| Invariants OK: {latest_diff['invariants']['ok']} "
            f"| Latency: {diffs[-1]['latency_ms']} ms"
        )
        render_table(
            ["Module", "Change", "Old window", "New window", "End shift"],
            [
                [
                    m["module_id"],
                    m["change"],
                    f"{m['old']['start']} to {m['old']['end']}",
                    f"{m['new']['start']} to {m['new']['end']}",
                    f"+{m['end_shift_days']}d" if m["end_shift_days"] is not None else "-",
                ]
                for m in changed
            ],
            pill_cols={1},
            mono_cols={0, 2, 3, 4},
        )


def render_governance() -> None:
    st.header("Feature store safeguards")
    sg_rows = B.load_safeguards()
    render_table(
        ["Employee", "Fit score", "Gaps", "Unsaid", "Skew", "Leak-free", "Fairness", "Hrs/wk (with vs without signals)"],
        [
            [
                r["employee_id"],
                r["fit_score"],
                r["gaps"],
                r["unsaid"],
                r["skew"],
                str(r["leak_free"]),
                str(r["fairness_invariant"]),
                f"{r['hrs_with_signals']} vs {r['hrs_without']}",
            ]
            for r in sg_rows
        ],
        pill_cols={4, 5, 6},
        mono_cols={0, 1, 2, 3, 7},
    )

    with st.expander("Feature registry metadata (17 features)"):
        reg = F.describe()
        render_table(
            ["Feature", "Ver", "Schedule-dependent", "Source"],
            [[d["name"], d["version"], "Yes" if d["schedule_dependent"] else "No", d["source"]] for d in reg],
            mono_cols={0, 1},
        )

    st.header("RBAC and DPDP field access")
    c1, c2, c3 = st.columns(3)
    subj = c1.selectbox("Subject employee", ["E-1001", "E-2001", "E-3001"], key="rbac_subj")
    role = c2.selectbox(
        "Requester role",
        ["manager", "employee", "ld_partner", "promo_committee", "sme_assessor", "privacy_officer", "poc_manager"],
        key="rbac_role",
    )
    default_req = {"manager": "M-201", "employee": subj, "ld_partner": "L-101", "promo_committee": "PC-01", "sme_assessor": "S-301", "privacy_officer": "P-001", "poc_manager": "M-203"}[role]
    req_id = c3.text_input("Requester ID", value=default_req, key="rbac_req")

    preview = B.rbac_preview(subj, role, req_id)
    prof_view = preview["profile"]
    if prof_view.get("_access") == "DENIED":
        st.error(f"Access DENIED for {role} ({req_id}) viewing {subj}.")
    else:
        st.caption(f"Access log entries recorded: {preview['access_log_count']}")
        with st.expander("Released profile and schedule JSON", expanded=True):
            st.json({"profile": prof_view, "schedule": preview["schedule"]})

    st.header("Reproducibility and drift checks")
    v_col, d_col = st.columns(2)
    with v_col:
        if st.button("Verify manifest reproducibility", use_container_width=True):
            st.session_state["verify_res"] = B.run_verify()
        if st.session_state.get("verify_res"):
            vr = st.session_state["verify_res"]
            st.markdown(f"Reproducible: {pill(str(vr['reproducible']), status_tone(str(vr['reproducible'])))}", unsafe_allow_html=True)
    with d_col:
        sim_psi = st.checkbox("Simulate PSI population shift", value=False)
        if st.button("Check drift triggers", use_container_width=True):
            st.session_state["drift_res"] = B.run_drift(simulate=sim_psi)
        if st.session_state.get("drift_res"):
            dr = st.session_state["drift_res"]
            render_table(
                ["Trigger", "Signal", "Action"],
                [[t["trigger"], t["signal"], t["action"]] for t in dr["triggers"]],
                mono_cols={0, 1},
            )
