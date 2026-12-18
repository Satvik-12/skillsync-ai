"""Bronze -> Silver curation with quality gates.

Parses raw payloads, validates (schema, mandatory fields, versions, conflicts, schedule coverage, PII),
quarantines failures, applies documented fallbacks to warnings, builds provenance-tracked expectation records,
and populates the vector/document store and OLAP dimensions."""
from __future__ import annotations

import csv
import io
import json
import re

from . import config as C
from . import pii
from . import storage as S
from .nlp import Lexicon, extract_expectations, parse_brief, unknown_terms
from .quality import QCtx, Result, validate_catalog, validate_profile, validate_signal
from .util import PermanentError, audit, jdump, pdate, sha
from .vectorstore import VectorStore

CATALOG_REQUIRED = ["skills", "jds", "modules", "rubrics", "hrms_employees"]


def _parse_json(cat: str, sid: str, text: str, run_id: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        S.dead_letter_put(cat, sid, f"JSON parse error: {e}", text, run_id)
        audit("quality", "dead_letter", "ERROR", source=sid, error=str(e))
        return None


def _stem(sid: str) -> str:
    return sid.replace("\\", "/").split("/")[-1].rsplit(".", 1)[0]


def run_quality_gates(ing: dict, run_id: str) -> dict:
    raw = ing["raw"]
    report: dict = {"profiles": [], "catalog": [], "schedule": [], "adhoc": [], "counts": {}}
    fact_quality: list[tuple] = []

    # ------------------------------------------------------------------ catalogues
    cat: dict = {}
    for sid, text in raw["catalog"].items():
        obj = _parse_json("catalog", sid, text, run_id)
        if obj is None and _stem(sid) in CATALOG_REQUIRED:
            raise PermanentError(f"required catalogue {sid} is unreadable")
        cat[_stem(sid)] = obj
    for k in CATALOG_REQUIRED:
        if cat.get(k) is None:
            raise PermanentError(f"required catalogue {k} missing")
    skills = cat["skills"]
    skill_names = {s["name"] for s in skills}
    valid_mods, quarantined_mods, rubric_warn = validate_catalog(cat["modules"], cat["rubrics"], skill_names)
    for m, fs in quarantined_mods:
        S.quarantine_put("catalog_module", m["module_id"], fs, m, run_id)
        report["catalog"].append({"record_id": m["module_id"], "status": "QUARANTINE", "errors": [f["code"] for f in fs]})
        fact_quality.append((run_id, "catalog_module", m["module_id"], "QUARANTINE", len(fs), 0, jdump(fs)))
        audit("quality", "quarantine", "WARN", entity="catalog_module", record=m["module_id"], reasons=[f["code"] for f in fs])
    for mid, f in rubric_warn:
        report["catalog"].append({"record_id": mid, "status": "PASS_WITH_WARNINGS", "warnings": [f["code"]]})
        fact_quality.append((run_id, "catalog_module", mid, "PASS_WITH_WARNINGS", 0, 1, jdump([f])))
        audit("quality", "fallback_applied", "WARN", entity="catalog_module", record=mid, code=f["code"], message=f["message"])
    S.silver_put("skills", skills)
    S.silver_put("jds", cat["jds"])
    S.silver_put("modules", valid_mods)
    S.silver_put("rubrics", cat["rubrics"])
    S.silver_put("directory", [cat.get("directory") or {"people": [], "sme_by_domain": {}}])
    S.silver_put("hrms", cat["hrms_employees"])
    S.silver_put("skill_matrix", cat.get("skill_matrix") or [])
    hrms = {h["employee_id"]: h for h in cat["hrms_employees"]}
    lex = Lexicon(skills)

    # ------------------------------------------------------------------ schedule feeds
    sig_rows: list[dict] = []
    feed_meta = None
    cand: list[dict] = []
    for sid, text in raw["schedule"].items():
        name = _stem(sid)
        try:
            if name == "leave_shift":
                for r in csv.DictReader(io.StringIO(text)):
                    cand.append({"employee_id": r["employee_id"], "type": r["type"], "start": r["start"], "end": r["end"],
                                 "capacity_factor": r["capacity_factor"], "created_at": r["created_at"], "source": r["source"], "note": r["note"]})
            elif name == "calendar":
                for ev in json.loads(text):
                    for emp in ev["employees"]:
                        cand.append({"employee_id": emp, "type": ev["type"], "start": ev["start"], "end": ev["end"],
                                     "capacity_factor": ev["capacity_factor"], "created_at": ev.get("created_at"), "source": ev["event_id"], "note": ev.get("note", "")})
            elif name == "holidays":
                for h in json.loads(text):
                    cand.append({"employee_id": "*", "type": "holiday", "start": h["date"], "end": h["date"], "capacity_factor": 0.0,
                                 "created_at": None, "source": "holidays", "note": h["name"]})
            elif name == "feed_meta":
                feed_meta = json.loads(text)
        except Exception as e:  # malformed feed file -> dead letter, pipeline continues with fallbacks
            S.dead_letter_put("schedule", sid, f"parse error: {e}", text, run_id)
            audit("quality", "dead_letter", "ERROR", source=sid, error=str(e))
    for r in cand:
        fs = validate_signal(r, hrms)
        rid = f"{r['employee_id']}:{r['type']}:{r['start']}"
        if any(f["severity"] == "ERROR" for f in fs):
            S.quarantine_put("schedule_signal", rid, fs, r, run_id)
            report["schedule"].append({"record_id": rid, "status": "QUARANTINE", "errors": [f["code"] for f in fs]})
            fact_quality.append((run_id, "schedule_signal", rid, "QUARANTINE", len(fs), 0, jdump(fs)))
            audit("quality", "quarantine", "WARN", entity="schedule_signal", record=rid, reasons=[f["code"] for f in fs])
        else:
            r["capacity_factor"] = float(r["capacity_factor"])
            sig_rows.append(r)
    S.silver_put("schedule_signals", sig_rows)
    S.silver_put("feed_meta", [feed_meta] if feed_meta else [])

    # ------------------------------------------------------------------ profiles
    jds = {(j["jd_id"], j["version"]): j for j in cat["jds"]}
    jd_current = {j["jd_id"]: j for j in cat["jds"] if j["status"] == "current"}
    sm_ids = {r["employee_id"] for r in (cat.get("skill_matrix") or [])}
    q = QCtx(jds=jds, jd_current=jd_current, hrms=hrms, skill_matrix_ids=sm_ids, feed_meta=feed_meta)
    silver_profiles, labels = [], []
    track_counts: dict[str, int] = {}
    pii_counts: dict[str, int] = {}
    complete_scores: list[float] = []
    for sid in sorted(raw["profiles"]):
        rec = _parse_json("profiles", sid, raw["profiles"][sid], run_id)
        if rec is None:
            report["profiles"].append({"record_id": sid, "employee_id": None, "status": "DEAD_LETTER", "errors": ["UNPARSEABLE_JSON"], "warnings": []})
            continue
        res: Result = validate_profile(rec, q)
        tr = rec.get("track") or "unknown"
        track_counts[tr] = track_counts.get(tr, 0) + 1
        for f_item in res.findings:
            if f_item["code"].startswith("PII_"):
                ptype = f_item["message"].split(" ", 1)[0]
                pii_counts[ptype] = pii_counts.get(ptype, 0) + 1
        core_fields = ("employee_id", "track", "as_of", "jd_id", "jd_version")
        complete_scores.append(sum(1 for k in core_fields if rec.get(k) not in (None, "", [])) / len(core_fields))
        errs, warns = [f["code"] for f in res.errors], [f["code"] for f in res.warnings]
        fact_quality.append((run_id, "profile", res.record_id, res.status, len(errs), len(warns), jdump(res.findings)))
        report["profiles"].append({"record_id": res.record_id, "employee_id": rec.get("employee_id"), "status": res.status,
                                   "errors": errs, "warnings": warns, "fallbacks": [f["type"] for f in res.fallbacks], "source": sid})
        if res.status == "QUARANTINE":
            S.quarantine_put("profile", res.record_id, res.findings, res.masked, run_id)
            audit("quality", "quarantine", "WARN", entity="profile", record=res.record_id, reasons=errs)
            continue
        row = dict(res.masked)
        outcomes = row.pop("outcomes", None)
        if outcomes:
            labels.append({"employee_id": row["employee_id"], "outcomes": outcomes})
        for fb in res.fallbacks:
            if fb["type"] == "JD_REPIN":
                row["jd_version_effective"] = fb["to"]
            if fb["type"] == "CAPACITY_DEFAULT":
                row["capacity_fallback"] = fb["factor"]
            audit("quality", "fallback_applied", "WARN", record=res.record_id, **fb)
        row["_quality"] = {"status": res.status, "warnings": warns, "fallbacks": res.fallbacks, "run_id": run_id}
        silver_profiles.append(row)
        audit("quality", "pass" if res.status == "PASS" else "pass_with_warnings", record=res.record_id, warnings=warns)
    S.silver_put("profiles", silver_profiles)
    S.silver_put("labels", labels)

    # ------------------------------------------------------------------ ad-hoc documents
    chunks: list[dict] = []
    for sid in sorted(raw["adhoc"]):
        text = raw["adhoc"][sid]
        fname = sid.split("/")[-1]
        meta: dict = {}
        body: list[str] = []
        for line in text.splitlines():
            m = re.match(r"#\s*(\w+):\s*(.+)$", line)
            if m and not body:
                meta[m.group(1)] = m.group(2).strip()
            else:
                body.append(line)
        paras = [p.strip() for p in "\n".join(body).split("\n\n") if p.strip()]
        for i, p in enumerate(paras):
            masked, f = pii.mask_text(p)
            if f:
                audit("quality", "adhoc_pii_masked", "WARN", doc=fname, chunk=i, types=sorted({x['type'] for x in f}))
            chunks.append({"chunk_id": f"adhoc:{fname}#{i}", "doc": fname, "doc_type": meta.get("doc_type", "note"),
                           "employees": [e.strip() for e in meta.get("employees", "").split(",") if e.strip()],
                           "text": masked, "pii_masked": sorted({x["type"] for x in f}),
                           "provenance": {"source": sid, "chunk_index": i, "content_hash": sha(p)[:12], "bronze": ing["bronze"]["adhoc"].get(sid)},
                           "observed_at": meta.get("date", C.AS_OF.isoformat())})
        report["adhoc"].append({"record_id": fname, "status": "PASS", "chunks": len(paras)})
        fact_quality.append((run_id, "adhoc", fname, "PASS", 0, 0, "[]"))
    S.silver_put("adhoc_chunks", chunks)

    # ------------------------------------------------------------------ vector / document store
    vs = VectorStore()
    for s in skills:
        vs.add(f"skill:{s['name']}", f"{s['name']} {s['description']}", {"doc_type": "skill", "skill": s["name"]})
    for j in cat["jds"]:
        vs.add(f"jd:{j['jd_id']}@v{j['version']}", f"{j['role']} requires " + ", ".join(f"{k} level {v[0]}" for k, v in j["requirements"].items()),
               {"doc_type": "jd", "jd_id": j["jd_id"], "version": j["version"], "status": j["status"]})
    for r in cat["rubrics"]:
        vs.add(f"rubric:{r['template_id']}@v{r['version']}", f"{r['template_id']} " + " ".join(c["name"] for c in r["criteria"]),
               {"doc_type": "rubric", "template_id": r["template_id"], "version": r["version"]})
    for m in valid_mods:
        vs.add(f"module:{m['module_id']}", f"{m['title']} {next(s['description'] for s in skills if s['name'] == m['skill'])}",
               {"doc_type": "module", "module_id": m["module_id"]})
    for c in chunks:
        vs.add(c["chunk_id"], c["text"], {"doc_type": c["doc_type"], "doc": c["doc"], "employees": c["employees"], "provenance": c["provenance"]})
    unknown_rows = []
    for p in silver_profiles:
        a = p.get("assignment")
        if a:
            vs.add(f"brief:{p['employee_id']}", a["brief_text"], {"doc_type": "poc_brief", "employee_id": p["employee_id"], "provenance": {"source": p.get("source")}})
            for t in unknown_terms(a["brief_text"], lex):
                unknown_rows.append({"term": t, "employee_id": p["employee_id"], "source": f"brief:{p['employee_id']}"})
    vs.build()
    vs.save()

    # ------------------------------------------------------------------ unsaid expectations (provenance + JD reconciliation)
    exps: dict[tuple, dict] = {}
    for p in silver_profiles:
        emp = p["employee_id"]
        jd = jds.get((p["jd_id"], int(p.get("jd_version_effective") or p["jd_version"]))) if p.get("jd_id") else None
        known = set(jd["requirements"]) if jd else set()
        if p.get("assignment"):
            b = parse_brief(p["assignment"]["brief_text"], lex)
            known |= set(b["must"]) | set(b["nice"])
        sources = []
        if (p.get("week1_notes") or {}).get("text"):
            sources.append(("week1_note", f"profile:{p['record_id']}", p["week1_notes"]["text"], p["week1_notes"].get("date", C.AS_OF.isoformat())))
        for c in chunks:
            if emp in c["employees"] and c["doc_type"] in ("kt", "meeting_notes", "transcript"):
                sources.append(("adhoc", c["chunk_id"], c["text"], c["observed_at"]))
        for stype, ref, text, observed in sources:
            for ex in extract_expectations(text, lex):
                skills_found = ex["skills"]
                method, score = "lexicon", 0.9
                if not skills_found:
                    hit = vs.search(ex["sentence"], k=1, doc_type="skill", min_score=0.3)
                    if hit:
                        skills_found, method, score = [hit[0]["meta"]["skill"]], "vector", hit[0]["score"]
                    else:
                        skills_found, method, score = [None], "none", 0.0
                for sk in skills_found:
                    key = (emp, sk if sk else ex["sentence"])
                    prov = {"type": stype, "ref": ref, "offset": ex["offset"], "sentence": ex["sentence"]}
                    if key in exps:
                        exps[key]["provenance"].append(prov)
                        exps[key]["confidence"] = round(min(0.99, exps[key]["confidence"] + 0.05), 3)
                        continue
                    exps[key] = {"exp_id": f"EXP-{emp}-{len(exps) + 1:03d}", "employee_id": emp, "skill": sk, "text": ex["sentence"],
                                 "in_jd": bool(sk and sk in known), "reconciled_against": (f"{jd['jd_id']}@v{jd['version']}" if jd else None),
                                 "match": {"method": method, "score": round(score, 3)}, "confidence": round(score, 3),
                                 "observed_at": observed, "provenance": [prov], "extractor_version": C.EXTRACTOR_VERSION}
                    if sk is None:
                        unknown_rows.append({"term": ex["sentence"][:60], "employee_id": emp, "source": ref})
    S.silver_put("expectations", list(exps.values()))
    S.silver_put("unknown_terms", unknown_rows)

    # ------------------------------------------------------------------ OLAP dimensions + quality facts
    with S.olap() as c:
        for t in ("dim_employee", "dim_jd", "dim_module"):
            c.execute(f"DELETE FROM {t}")
        c.executemany("INSERT INTO dim_employee VALUES(?,?,?,?,?,?,?)",
                      [(h["employee_id"], h["name"], h["role"], h["team"], h["manager_id"], h["join_date"], h["base_learning_hours"]) for h in cat["hrms_employees"]])
        c.executemany("INSERT INTO dim_jd VALUES(?,?,?,?,?,?,?)",
                      [(j["jd_id"], j["version"], j["status"], j["role"], k, v[0], v[1]) for j in cat["jds"] for k, v in j["requirements"].items()])
        c.executemany("INSERT INTO dim_module VALUES(?,?,?,?,?,?,?)",
                      [(m["module_id"], m["skill"], m["to_level"], m["hours"], m["rubric_template"], m["rubric_version"], ",".join(m["prereqs"])) for m in valid_mods])
        c.executemany("INSERT INTO fact_quality VALUES(?,?,?,?,?,?,?)", fact_quality)

    counts = {
        "profiles_total": len(report["profiles"]),
        "profiles_pass": sum(1 for r in report["profiles"] if r["status"] == "PASS"),
        "profiles_pass_with_warnings": sum(1 for r in report["profiles"] if r["status"] == "PASS_WITH_WARNINGS"),
        "profiles_quarantined": sum(1 for r in report["profiles"] if r["status"] == "QUARANTINE"),
        "profiles_dead_lettered": sum(1 for r in report["profiles"] if r["status"] == "DEAD_LETTER"),
        "catalog_modules_quarantined": len(quarantined_mods),
        "schedule_rows_quarantined": sum(1 for r in report["schedule"] if r["status"] == "QUARANTINE"),
        "expectations": len(exps),
        "unmapped_expectations": sum(1 for e in exps.values() if e["skill"] is None),
    }
    profile_summary = {
        "run_id": run_id,
        "tracks": track_counts,
        "avg_core_completeness": round(sum(complete_scores) / len(complete_scores), 3) if complete_scores else 0.0,
        "pii_detections_by_type": pii_counts,
        "schedule_signals_valid": len(sig_rows),
        "schedule_signals_quarantined": counts["schedule_rows_quarantined"],
        "catalog_modules_valid": len(valid_mods),
        "catalog_modules_quarantined": len(quarantined_mods),
        "adhoc_chunks": len(chunks),
    }
    report["counts"] = counts
    report["profile_summary"] = profile_summary
    audit("quality", "gates_done", **counts)
    S.silver_put("profile_summary", [profile_summary])
    S.silver_put("quality_report", report["profiles"] + report["catalog"] + report["schedule"] + report["adhoc"])
    return report
