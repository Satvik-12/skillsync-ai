"""Synthetic source-system data: catalogues, HRMS, schedule feeds, 4 employee cases, ad-hoc docs.

Case 1  E-1001  new hire (resume, interview +/-, JD v2, Week-1 unsaid expectations)
Case 2  E-2001  internal promotion (current vs target JD, appraisals, 360, future-dated leakage traps)
Case 3  E-3001  Snowflake+dbt PoC (current stack, brief, tight delivery window, future outcome labels)
Case 4  E-4001  intentionally malformed (missing JD version, exposed PII, contradictions, bad dates)
+ a truncated/corrupt JSON file (dead-letter path) and a deliberately broken catalogue module.
"""
from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

from . import config as C

# name, aliases, kind, domain, description, task_hint
SKILLS = [
    ("Python", ["python"], "technical", "backend", "General purpose programming in Python for services, scripting and data work.", "implement a small service module with unit tests and packaging"),
    ("Java", ["java"], "technical", "backend", "JVM programming, collections, concurrency and build tooling.", "implement a thread-safe component with JUnit tests"),
    ("SQL", ["sql", "postgres", "postgresql"], "technical", "data", "Relational querying, joins, window functions, indexing and query plans.", "write and tune queries on a provided schema using window functions"),
    ("REST APIs", ["rest api", "restful api"], "technical", "backend", "Designing and consuming REST APIs: resources, status codes, idempotency, pagination, versioning.", "design and implement a versioned, idempotent REST endpoint with contract tests"),
    ("Docker", ["docker", "container", "containerization"], "technical", "infra", "Building images, layering, compose, container networking and security basics.", "containerise a service with a multi-stage build and a health check"),
    ("Kubernetes", ["kubernetes", "k8s"], "technical", "infra", "Deploying workloads to Kubernetes: pods, deployments, services, config, probes, rollouts.", "deploy a service with probes, config maps and a rolling update"),
    ("Kafka", ["kafka", "event streaming"], "technical", "data", "Event streaming with Kafka: topics, partitions, consumer groups, rebalancing, delivery semantics.", "build a producer/consumer pair with a consumer group and handle a poison message"),
    ("AWS", ["aws", "amazon web services"], "technical", "infra", "Core AWS services: IAM, S3, EC2, RDS, networking, cost awareness.", "provision a least-privilege IAM role and an S3-backed workflow"),
    ("CI/CD", ["ci/cd", "cicd", "continuous integration"], "technical", "infra", "Build and release pipelines, test gates, artifact versioning, safe rollouts.", "create a pipeline with test gates, artifact versioning and a rollback step"),
    ("Observability", ["observability", "monitoring", "grafana", "prometheus"], "technical", "infra", "Metrics, logs, traces, dashboards and alerting for production services.", "instrument a service with metrics and an alert tied to an SLO"),
    ("System Design", ["system design", "architecture design", "design review"], "design", "backend", "Designing scalable, resilient systems: trade-offs, failure modes, data flows, capacity.", "produce a design document with trade-offs and a failure-mode analysis"),
    ("Git", ["git"], "technical", "backend", "Branching, rebasing, code review flow, resolving conflicts.", "resolve a conflicted rebase and prepare a clean pull request"),
    ("Spring Boot", ["spring boot", "springboot"], "technical", "backend", "Building services with Spring Boot: configuration, data access, testing.", "build a Spring Boot service with a repository layer and slice tests"),
    ("Snowflake", ["snowflake"], "technical", "data", "Snowflake warehouse sizing, stages, loading, roles, cost control and time travel.", "load a dataset through a stage, size a warehouse and apply role-based access"),
    ("dbt", ["dbt"], "technical", "data", "dbt models, tests, sources, incremental materialisation and documentation.", "build an incremental dbt model with tests and generated docs"),
    ("Data Modeling", ["data modeling", "data modelling", "dimensional modeling"], "technical", "data", "Dimensional modelling, star schemas, slowly changing dimensions, data contracts.", "model a star schema with an SCD2 dimension from a source extract"),
    ("Airflow", ["airflow"], "technical", "data", "Authoring and operating Airflow DAGs: scheduling, retries, sensors, backfills.", "author a DAG with retries, SLAs and a backfill"),
    ("Terraform", ["terraform"], "technical", "infra", "Infrastructure as code with Terraform: modules, state, plans and drift.", "write a module, plan/apply to a sandbox and demonstrate drift detection"),
    ("Mentoring", ["mentoring", "mentor", "coach"], "behavioural", "behaviour", "Coaching junior engineers, giving feedback, delegation and growth plans.", "run a mentoring cycle with documented goals and feedback"),
    ("Technical Leadership", ["technical leadership", "tech lead", "lead design", "leading design"], "behavioural", "behaviour", "Leading cross-team technical decisions, alignment and delivery.", "lead a cross-team design discussion and publish the decision record"),
    ("Stakeholder Updates", ["stakeholder update", "stakeholder", "status update", "product owner"], "behavioural", "behaviour", "Clear, regular communication of status and risks to business stakeholders.", "deliver three consecutive weekly status updates rated by the stakeholder"),
    ("Ops Handoff", ["ops handoff", "handoff", "hand-off", "hand off"], "duty", "behaviour", "Nightly and release handoffs to the Operations team with acknowledgement protocol.", "execute a supervised nightly handoff including acknowledgement"),
    ("Legacy Jenkins", ["legacy jenkins", "jenkins"], "duty", "infra", "Operating and maintaining legacy Jenkins pipelines and their known quirks.", "diagnose and fix a stale-workspace failure on a legacy pipeline"),
    ("Code Review", ["code review", "pull request review"], "technical", "backend", "Giving and receiving effective code reviews.", "review a sample pull request and justify each comment"),
    ("Incident Management", ["incident management", "on-call", "oncall", "incident response"], "technical", "infra", "Responding to production incidents: triage, comms, mitigation, post-mortems.", "run a simulated incident and write the post-mortem"),
]

# skill, code, [(to_level, hours)], cross-skill prerequisites for first module {level: [module ids]}
CHAINS = [
    ("Python", "PY", [(2, 4), (3, 6), (4, 8), (5, 10)], {}),
    ("Java", "JV", [(2, 4), (3, 6), (4, 8)], {}),
    ("SQL", "SQL", [(2, 3), (3, 5), (4, 8)], {}),
    ("REST APIs", "API", [(2, 3), (3, 5), (4, 6)], {}),
    ("Docker", "DK", [(2, 3), (3, 5), (4, 6)], {}),
    ("Kubernetes", "K8", [(2, 5), (3, 8), (4, 10)], {2: ["DK-3"]}),
    ("Kafka", "KF", [(2, 4), (3, 8), (4, 10)], {2: ["API-2"]}),
    ("AWS", "AWS", [(2, 4), (3, 8), (4, 10)], {}),
    ("CI/CD", "CI", [(2, 3), (3, 6), (4, 8)], {3: ["GIT-2"]}),
    ("Observability", "OBS", [(2, 3), (3, 6), (4, 8)], {}),
    ("System Design", "SD", [(2, 4), (3, 8), (4, 10)], {3: ["API-3"]}),
    ("Git", "GIT", [(2, 2), (3, 3)], {}),
    ("Spring Boot", "SB", [(2, 4), (3, 6)], {2: ["JV-3"]}),
    ("Snowflake", "SNF", [(2, 4), (3, 8)], {2: ["SQL-3"]}),
    ("dbt", "DBT", [(2, 3), (3, 6)], {2: ["SQL-3"]}),
    ("Data Modeling", "DM", [(2, 3), (3, 6)], {3: ["SQL-3"]}),
    ("Airflow", "AF", [(2, 4)], {2: ["PY-3"]}),
    ("Terraform", "TF", [(2, 4)], {2: ["AWS-2"]}),
    ("Mentoring", "MEN", [(2, 3), (3, 5)], {}),
    ("Technical Leadership", "TL", [(2, 4), (3, 6), (4, 8)], {3: ["SD-3"]}),
    ("Stakeholder Updates", "SH", [(2, 2), (3, 3)], {}),
    ("Ops Handoff", "OH", [(2, 2)], {}),
    ("Legacy Jenkins", "LJ", [(2, 3)], {2: ["CI-2"]}),
    ("Code Review", "CR", [(2, 2), (3, 4)], {}),
    ("Incident Management", "IM", [(2, 3), (3, 5)], {}),
]
LEVEL_LABEL = {2: "Foundations", 3: "Practitioner", 4: "Advanced", 5: "Expert"}


def _skills_json():
    return [dict(name=n, aliases=a, kind=k, domain=d, description=desc, task_hint=h) for n, a, k, d, desc, h in SKILLS]


def _modules_json():
    kind = {s[0]: (s[2], s[3]) for s in SKILLS}
    mods = []
    for skill, code, levels, cross in CHAINS:
        k, dom = kind[skill]
        for i, (lvl, hrs) in enumerate(levels):
            prereqs = []
            if i == 0:
                prereqs += cross.get(lvl, [])
            else:
                prereqs.append(f"{code}-{levels[i-1][0]}")
                prereqs += cross.get(lvl, [])
            if k in ("behavioural", "duty"):
                tpl, ver = "RB-BEHAV", 1
            elif skill == "System Design":
                tpl, ver = "RB-DESIGN", 1
            else:
                tpl, ver = "RB-HANDS-ON", 3
            if code == "GIT" and lvl == 3:
                ver = 2            # intentionally pinned to a superseded rubric version -> quality gate fallback
            mods.append(dict(module_id=f"{code}-{lvl}", skill=skill, to_level=lvl, hours=float(hrs),
                             prereqs=prereqs, title=f"{skill} L{lvl}: {LEVEL_LABEL[lvl]}",
                             domain=dom, rubric_template=tpl, rubric_version=ver))
    # intentionally broken catalogue entry (missing prerequisite) -> must be quarantined
    mods.append(dict(module_id="OBS-5", skill="Observability", to_level=5, hours=6.0, prereqs=["OBS-9"],
                     title="Observability L5: Expert", domain="infra", rubric_template="RB-HANDS-ON", rubric_version=3))
    return mods


def _rubrics_json():
    def crit(*pairs):
        return [dict(name=n, weight=w) for n, w in pairs]
    return [
        dict(template_id="RB-HANDS-ON", version=2, status="superseded", pass_threshold=0.65, reviewer_role="sme",
             criteria=crit(("Correctness", .5), ("Code quality & tests", .3), ("Explanation", .2)),
             task_template="Hands-on task: {task}."),
        dict(template_id="RB-HANDS-ON", version=3, status="current", pass_threshold=0.70, reviewer_role="sme",
             criteria=crit(("Correctness", .4), ("Code quality & tests", .3), ("Operational awareness", .2), ("Explanation", .1)),
             task_template="Hands-on task: {task}."),
        dict(template_id="RB-DESIGN", version=1, status="current", pass_threshold=0.75, reviewer_role="sme",
             criteria=crit(("Requirements & trade-offs", .3), ("Scalability & failure modes", .3), ("Clarity", .2), ("Decision record", .2)),
             task_template="Design review: {task}."),
        dict(template_id="RB-BEHAV", version=1, status="current", pass_threshold=0.70, reviewer_role="manager",
             criteria=crit(("Evidence of behaviour", .4), ("Stakeholder feedback", .3), ("Consistency over time", .3)),
             task_template="Observed practice: {task}."),
        dict(template_id="RB-DEMO", version=1, status="current", pass_threshold=0.75, reviewer_role="poc_manager",
             criteria=crit(("Working demo", .4), ("Must-have scope met", .3), ("Documentation & handover", .2), ("Q&A", .1)),
             task_template="PoC demo: {task}."),
        dict(template_id="RB-READINESS", version=1, status="current", pass_threshold=0.70, reviewer_role="manager",
             criteria=crit(("Independent delivery", .4), ("Team integration", .3), ("Unsaid-expectation coverage", .3)),
             task_template="30-60-90 readiness review: {task}."),
        dict(template_id="RB-CAPSTONE-PROMO", version=1, status="current", pass_threshold=0.80, reviewer_role="promo_committee",
             criteria=crit(("Scope & impact", .3), ("Technical depth", .3), ("Leadership", .2), ("Peer calibration", .2)),
             task_template="Promotion-readiness capstone (advisory input only): {task}."),
    ]


def _jds_json():
    return [
        dict(jd_id="JD-SWE2", version=1, status="superseded", role="Backend Engineer II", effective_from="2025-01-01",
             requirements={"Python": [4, 2], "SQL": [3, 1], "REST APIs": [3, 1], "Docker": [2, 1], "Git": [3, 1], "AWS": [2, 1], "CI/CD": [2, 1]}),
        dict(jd_id="JD-SWE2", version=2, status="current", role="Backend Engineer II", effective_from="2025-10-01",
             requirements={"Python": [4, 2], "SQL": [3, 1], "REST APIs": [4, 1], "Docker": [3, 1], "Kubernetes": [2, 1], "Kafka": [3, 2],
                           "AWS": [3, 1], "CI/CD": [3, 1], "Observability": [2, 1], "System Design": [3, 1], "Git": [3, 1]}),
        dict(jd_id="JD-SWE3", version=1, status="current", role="Senior Backend Engineer", effective_from="2025-07-01",
             requirements={"Python": [5, 2], "System Design": [4, 2], "Kafka": [3, 1], "Kubernetes": [3, 1], "AWS": [4, 1], "Docker": [4, 1],
                           "CI/CD": [4, 1], "Observability": [4, 1], "Mentoring": [3, 2], "Technical Leadership": [3, 2],
                           "Stakeholder Updates": [3, 1], "Code Review": [3, 1], "Incident Management": [3, 1]}),
    ]


def _directory_json():
    return dict(
        people=[
            dict(id="M-201", name="Neha Rao", role="manager"), dict(id="M-202", name="Vikram Sen", role="manager"),
            dict(id="M-203", name="Anita Das", role="poc_manager"), dict(id="L-101", name="Maya Pillai", role="ld_partner"),
            dict(id="S-301", name="Karan Shah", role="sme"), dict(id="S-302", name="Divya Menon", role="sme"),
            dict(id="S-303", name="Imran Qureshi", role="sme"), dict(id="PC-01", name="Promotion Committee (Chair: Rajiv Bose)", role="promo_committee"),
            dict(id="P-001", name="Sunita Rao", role="privacy_officer"),
        ],
        sme_by_domain={"backend": "S-301", "infra": "S-302", "data": "S-303"},
    )


def _hrms_json():
    base = dict(base_learning_hours=6.0, location="Bengaluru")
    return [
        dict(employee_id="E-1001", name="Aarav Mehta", role="Backend Engineer II", team="payments", manager_id="M-201", join_date="2026-01-05", **base),
        dict(employee_id="E-2001", name="Priya Nair", role="Backend Engineer II", team="payments", manager_id="M-202", join_date="2021-06-14", **base),
        dict(employee_id="E-3001", name="Rohan Iyer", role="Backend Engineer II", team="data-platform", manager_id="M-203", join_date="2022-09-01", **base),
        dict(employee_id="E-4001", name="Test Record", role="Backend Engineer II", team="payments", manager_id="M-201", join_date="2026-01-05", **base),
    ]


def _skill_matrix_json():
    return [
        dict(employee_id="E-2001", history=[
            dict(as_of="2024-12-31", skills={"Python": 4, "Java": 3, "SQL": 4, "REST APIs": 4, "Docker": 3, "Kubernetes": 2, "Kafka": 3, "AWS": 3, "CI/CD": 3, "Observability": 2, "System Design": 3, "Git": 4, "Mentoring": 1, "Technical Leadership": 1, "Stakeholder Updates": 2, "Code Review": 3, "Incident Management": 2}),
            dict(as_of="2025-12-31", skills={"Python": 4, "Java": 3, "SQL": 4, "REST APIs": 4, "Docker": 3, "Kubernetes": 3, "Kafka": 3, "AWS": 3, "CI/CD": 3, "Observability": 3, "System Design": 3, "Git": 4, "Mentoring": 2, "Technical Leadership": 2, "Stakeholder Updates": 2, "Code Review": 3, "Incident Management": 2}),
            dict(as_of="2026-06-30", skills={"Python": 5, "Java": 3, "SQL": 4, "REST APIs": 4, "Docker": 4, "Kubernetes": 3, "Kafka": 4, "AWS": 4, "CI/CD": 4, "Observability": 4, "System Design": 4, "Git": 4, "Mentoring": 3, "Technical Leadership": 3, "Stakeholder Updates": 3, "Code Review": 3, "Incident Management": 3}),
        ]),
        dict(employee_id="E-3001", history=[
            dict(as_of="2025-12-31", skills={"Java": 4, "Spring Boot": 4, "SQL": 4, "Docker": 3, "Kubernetes": 2, "Git": 4, "AWS": 2, "Python": 2, "CI/CD": 3}),
        ]),
    ]


def _profiles():
    p1 = dict(
        record_type="employee_profile", record_id="PROF-E-1001", employee_id="E-1001", track="onboarding",
        as_of="2026-01-12", jd_id="JD-SWE2", jd_version=2,
        resume_text=("Aarav Mehta\nBackend developer with 4 years of experience building payment services.\n"
                     "Skills: Python (4 yrs), SQL (3 yrs), REST APIs (3 yrs), Docker (1 yr), Git (4 yrs), AWS (1 yr), "
                     "Java (2 yrs), CI/CD (2 yrs), Kafka (3 yrs)\n"
                     "Built Grafana dashboards for latency tracking and maintained Jenkins jobs for a small team.\n"),
        interview=dict(
            date="2025-12-10", verdict="hire",
            positives=[dict(skill="Python", note="Clean, idiomatic code in the live exercise"),
                       dict(skill="SQL", note="Strong window-function fluency"),
                       dict(skill="Problem Solving", note="Structured approach to ambiguous problems")],
            gaps=[dict(skill="Kafka", severity="high", note="Could not explain consumer rebalancing or delivery semantics"),
                  dict(skill="Kubernetes", severity="med", note="Only theoretical exposure"),
                  dict(skill="System Design", severity="low", note="Needs more practice on capacity estimation")]),
        week1_notes=dict(date="2026-01-12", text=(
            "Week-1 check-in notes. Nobody documented that the nightly batch handoff to the Ops team must be acknowledged "
            "on Slack before 6 PM IST. We are also expected to maintain the legacy Jenkins pipelines, which have quirks "
            "the JD never mentions. Stakeholders informally expect a weekly status update to the product owner every Thursday. "
            "The team is friendly and the onboarding buddy has been very helpful.")),
    )
    p2 = dict(
        record_type="employee_profile", record_id="PROF-E-2001", employee_id="E-2001", track="promotion",
        as_of="2026-01-12", jd_id="JD-SWE3", jd_version=1, current_jd_id="JD-SWE2", current_jd_version=2,
        appraisals=[
            dict(date="2023-12-15", rating=3, text="Meets expectations. Solid delivery on the ledger service; needs to improve documentation and delegate more."),
            dict(date="2024-12-14", rating=4, text="Exceeds expectations on reliability work. Strong Kafka design skills. Should improve mentoring of junior engineers."),
            dict(date="2025-12-12", rating=4, text="Consistently strong delivery and system ownership. Needs more visibility with stakeholders and should step up technical leadership on cross-team design."),
            dict(date="2026-06-30", rating=5, text="FUTURE: Outstanding year, ready for promotion."),   # leakage trap: after as_of
        ],
        feedback_360=[
            dict(date="2025-11-20", rater_role="peer", score=4, text="Reliable and collaborative. Great code reviews. Could mentor juniors more."),
            dict(date="2025-11-22", rater_role="manager", score=4, text="Strong ownership. Needs to improve stakeholder updates and should lead design discussions."),
            dict(date="2025-11-25", rater_role="skip_level", score=3, text="Technical depth is good; leadership presence in cross-team forums is limited."),
        ],
        projects=[
            dict(name="Payments ledger migration", role="lead", start="2024-03-01", end="2025-06-30", skills=["Kafka", "Python", "System Design"], impact="Zero-downtime cutover"),
            dict(name="Reconciliation hardening", role="contributor", start="2025-07-01", end="2026-03-31", skills=["Observability", "Incident Management"], impact="MTTR -30%"),
        ],
        outcomes=dict(promotion_decision="promoted", outcome_date="2026-07-01"),   # label: must never reach features
    )
    p3 = dict(
        record_type="employee_profile", record_id="PROF-E-3001", employee_id="E-3001", track="work_stack_shift",
        as_of="2026-01-12", jd_id="JD-SWE2", jd_version=2,
        assignment=dict(
            type="poc", title="Snowflake + dbt analytics PoC", start="2026-01-19", deadline="2026-02-27",
            manager_id="M-203", target_platform="Snowflake",
            brief_text=("Snowflake + dbt analytics PoC. Goal: migrate the weekly sales reporting marts to Snowflake with dbt models and deliver "
                        "a working demo. Must-have: Snowflake (L3), dbt (L3). Nice-to-have: Data Modeling (L3), Airflow (L2), Terraform (L2). "
                        "Evaluate Apache Iceberg tables for the raw zone if time permits. The demo is fixed for 27 Feb 2026 with the business sponsor.")),
        outcomes=dict(poc_outcome="success", outcome_date="2026-03-05",
                      post_training_scores={"SNF-3": 82, "DBT-3": 78}, score_date="2026-02-20"),
    )
    p4 = dict(
        record_type="employee_profile", record_id="PROF-E-4001", employee_id="E-4001", track="onboarding",
        as_of="2026-01-12", jd_id="JD-SWE2",                       # jd_version intentionally missing
        resume_text=("Test Record\nEmail: test.record@gmail.com | Phone: +91 98765 43210\nAadhaar: 1234 5678 9012  PAN: ABCDE1234F\n"
                     "Skills: Python (5 yrs), Kafka (4 yrs), SQL (2 yrs)\n"),
        interview=dict(date="2025-12-12", verdict="strong_hire",
                       positives=[dict(skill="Kafka", note="Excellent streaming knowledge")],
                       gaps=[dict(skill="Kafka", severity="high", note="Fundamentals missing")]),   # contradiction
        appraisals=[dict(date="2025-12-01", rating=5, text="Performance was below expectations and unsatisfactory.")],  # rating vs text
        projects=[dict(name="Data Hub", role="contributor", start="2025-06-01", end="2025-01-01", skills=["Kafka"])],   # end < start
        week1_notes=dict(date="2026-01-12", text="Bank a/c 123456789012 shared by mistake. Expected to own the nightly handoff."),
    )
    return {"case1_new_hire.json": p1, "case2_promotion.json": p2, "case3_poc_shift.json": p3, "case4_malformed.json": p4}


def _adhoc():
    return {
        "kt_ops_handoff.md": ("# employees: E-1001\n# doc_type: kt\n\n"
                              "Payments Ops KT notes. The nightly batch handoff to Ops is acknowledged in the #payments-ops Slack channel.\n\n"
                              "The legacy Jenkins pipelines run the reconciliation job and are expected to be retried manually on stale workspace errors. "
                              "Contact kt-owner@example-corp.com or +91 98765 12345 for urgent escalation.\n"),
        "transcript_standup_2026-01-12.txt": ("# employees: E-1001\n# doc_type: transcript\n\n"
                                              "Standup transcript. Lead: we also expect new joiners to learn Kafka topic ownership within the first month.\n\n"
                                              "Lead: informally everyone is expected to join the Friday release-readiness call and speak to their change.\n"),
        "meeting_notes_poc_kickoff.md": ("# employees: E-3001\n# doc_type: meeting_notes\n\n"
                                         "PoC kickoff notes. The sponsor informally expects a weekly demo of the dbt models and a short written data contract.\n"),
        "guide_snowflake_poc.md": ("# doc_type: guide\n\n"
                                   "Snowflake PoC guide. Size the warehouse small and enable auto-suspend. Structure the dbt project into staging, intermediate and marts. "
                                   "Use Terraform to manage roles and warehouses and Airflow to orchestrate dbt runs.\n"),
        "guide_kafka_primer.md": ("# doc_type: guide\n\n"
                                  "Kafka primer. Topics are split into partitions; consumer groups share partitions and trigger a rebalance when members join or leave. "
                                  "Understand at-least-once delivery and idempotent consumers before building event streaming pipelines.\n"),
    }


def generate(root=None, quiet=True) -> Path:
    if root is not None:
        C.set_root(root)
    if C.SRC.exists():
        shutil.rmtree(C.SRC)
    for sub in ("profiles", "catalog", "schedule", "adhoc"):
        (C.SRC / sub).mkdir(parents=True, exist_ok=True)

    def wj(rel, obj):
        (C.SRC / rel).write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")

    wj("catalog/skills.json", _skills_json())
    wj("catalog/jds.json", _jds_json())
    wj("catalog/modules.json", _modules_json())
    wj("catalog/rubrics.json", _rubrics_json())
    wj("catalog/directory.json", _directory_json())
    wj("catalog/hrms_employees.json", _hrms_json())
    wj("catalog/skill_matrix.json", _skill_matrix_json())
    for fn, prof in _profiles().items():
        wj(f"profiles/{fn}", prof)
    (C.SRC / "profiles" / "zz_corrupt.json").write_text('{"record_type": "employee_profile", "employee_id": "E-9999", "track": "onb', encoding="utf-8")  # truncated
    with open(C.SRC / "schedule" / "leave_shift.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["employee_id", "type", "start", "end", "capacity_factor", "created_at", "source", "note"])
        w.writerow(["E-1001", "leave", "2026-02-09", "2026-02-10", "0", "2026-01-08", "hrms_leave", "Approved leave"])
        w.writerow(["E-2001", "shift", "2026-01-26", "2026-01-30", "0.5", "2026-01-05", "hrms_shift", "On-call rotation"])
        w.writerow(["E-3001", "travel", "2026-02-02", "2026-02-04", "0.3", "2026-01-09", "hrms_travel", "Client visit"])
        w.writerow(["E-1001", "leave", "2026-02-12", "2026-02-11", "0", "2026-01-08", "hrms_leave", "Malformed row: end before start"])
    wj("schedule/calendar.json", [
        dict(event_id="CAL-1", type="release", start="2026-02-16", end="2026-02-20", capacity_factor=0.5, created_at="2026-01-05", employees=["E-2001"], note="Q1 release"),
        dict(event_id="CAL-2", type="audit", start="2026-03-02", end="2026-03-06", capacity_factor=0.4, created_at="2026-01-05", employees=["E-2001"], note="Quarterly audit window"),
        dict(event_id="CAL-3", type="poc_milestone", start="2026-02-27", end="2026-02-27", capacity_factor=1.0, created_at="2026-01-05", employees=["E-3001"], note="PoC demo"),
    ])
    wj("schedule/holidays.json", [dict(date="2026-01-26", name="Republic Day"), dict(date="2026-03-04", name="Holi")])
    wj("schedule/feed_meta.json", dict(last_updated="2026-01-11", coverage_start="2026-01-01", coverage_end="2026-12-31",
                                        employees_covered=["E-1001", "E-2001", "E-3001"]))
    for fn, text in _adhoc().items():
        (C.SRC / "adhoc" / fn).write_text(text, encoding="utf-8")
    if not quiet:
        print(f"synthetic source data written to {C.SRC}")
    return C.SRC
