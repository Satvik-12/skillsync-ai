"""Plain-text rendering (no dependencies) for the CLI / demo outputs."""
from __future__ import annotations


def table(rows: list[list], header: list[str], widths: list[int] | None = None) -> str:
    rows = [[("" if c is None else str(c)) for c in r] for r in rows]
    w = widths or [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(header)]
    line = "  ".join("-" * x for x in w)
    fmt = lambda r: "  ".join(c[:x].ljust(x) for c, x in zip(r, w))
    return "\n".join([fmt(header), line] + [fmt(r) for r in rows])


def plan_table(plan: dict) -> str:
    rows = []
    for m in plan["modules"]:
        if m["status"] == "scheduled":
            rows.append([m["order"], m["module_id"], f"{m['hours']:g}h", m["start"], m["end"], m["eval"]["checkpoint_date"],
                         m["eval"]["reviewer"]["name"], f"{m['eval']['template_id']}>={m['eval']['pass_threshold']}", "*" if m["essential"] else ""])
        else:
            rows.append([m["order"], m["module_id"], f"{m['hours']:g}h", "DEFERRED", "", "", "", "", ""])
    head = ["#", "module", "hrs", "start", "end", "eval", "reviewer", "rubric>=pass", "ess"]
    r = plan["risk"]
    cap = plan["capstone"]
    foot = (f"capstone: {cap['type']} on {cap['date']} (reviewer {cap['reviewer']['name']}, sign-off required)\n"
            f"target {r['target_date']}  projected end {r['projected_end']}  slack {r['slack_days']}d  at_risk={r['at_risk']}  "
            f"hours beyond target={r['hours_beyond_target']}")
    title = f"{plan['plan_id']} v{plan.get('version')} [{plan.get('status')}] {plan['employee_name']} - {plan['track']}"
    return f"{title}\n{table(rows, head)}\n{foot}"


def diff_table(d: dict) -> str:
    rows = []
    for m in d["modules"]:
        if m["change"] == "unchanged":
            continue
        rows.append([m["module_id"], m["change"], f"{m['old']['start']}->{m['old']['end']}", f"{m['new']['start']}->{m['new']['end']}",
                     m["end_shift_days"], m["evaluation_shift_days"]])
    s = d["summary"]
    head = (f"timeline diff {d['plan_id']} v{d['from_version']} -> v{d['to_version']}  event={d['event_id']}\n"
            f"rescheduled={s['modules_rescheduled']}  max_delay={s['max_delay_days']}d  deferred={s['deferred']}  reinstated={s['reinstated']}  "
            f"projected_end_shift={s['projected_end_shift_days']}d  invariants_ok={d['invariants']['ok']}")
    body = table(rows, ["module", "change", "old start->end", "new start->end", "end +d", "eval +d"]) if rows else "(no module dates changed)"
    cp = d["capstone"]
    return f"{head}\n{body}\ncapstone {cp['old']} -> {cp['new']} ({cp['shift_days']:+d}d)   at_risk {d['risk']['old']['at_risk']} -> {d['risk']['new']['at_risk']}"


def quality_table(report: dict) -> str:
    rows = [[r["record_id"], r.get("employee_id") or "-", r["status"], ",".join(sorted(set(r.get("errors", [])))) or "-",
             ",".join(sorted(set(r.get("warnings", [])))) or "-", ",".join(r.get("fallbacks", [])) or "-"] for r in report["profiles"]]
    return table(rows, ["record", "employee", "gate result", "errors", "warnings", "fallbacks"], [22, 9, 18, 78, 42, 16])
