# SkillSync AI Application Walkthrough

SkillSync AI runs from the live web app (`https://skillsync-ai-aas.streamlit.app/`), local Streamlit (`streamlit_app.py`), or the CLI (`ldp/cli.py`).
Both interfaces call the same pure Python pipeline, feature store, scheduler, and governance controls.

## System Data Flow and Component Relations

```text
data/source (catalog, profiles, schedule, adhoc)
  -> ingest.ingest_all (retries, dead_letter, bronze envelopes)
  -> curate.run_quality_gates (PII mask, validation, VectorStore, expectations)
       -> Quarantined records -> data/quarantine + OLTP review_queue
       -> Clean data -> data/lake/silver + OLAP dims + fact_quality
  -> feature_store.materialize (single compute path at as_of)
       -> OLAP offline (fact_feature_offline, fact_skill_gap)
       -> OLTP online (feature_online)
  -> planner.generate_plan + scheduler.fit_to_target
       -> planstore.save_plan -> OLTP plans/plan_versions + OLAP fact_plan_module
  -> events.process_inbox + versioning.snapshot
       -> timeline_diffs + manifest + OLAP fact_pipeline_run
```

## 1. Startup and Storage Resolution

1. `streamlit_app.py` configures the page layout (`wide`), reads the `dark_mode` session state or `?theme=dark` query parameter, and calls `bootstrap_if_empty()` in `ldp/ui/backend.py`.
2. Under `_LOCK`, `ensure_writable_root()` tests write access to `data/` at the repository root. If the host is read-only, `config.set_root()` moves all runtime directories under `TMPDIR` or `/tmp/ldp_app`.
3. If `data/source/profiles` does not exist, `synth.generate(quiet=True)` writes synthetic profile, catalogue, schedule, and ad-hoc files.
4. If `OLTP_DB` or active plans do not exist, `orchestrator.run_pipeline(echo=False, replan=False)` executes the initial batch run.
5. `ldp/cli.py` exposes the same operations through `demo`, `run`, `quarantine`, `emit`, `listen`, `approve`, `verify`, `drift`, `rbac`, and `audit`.

## 2. Five-Stage Pipeline (`ldp/orchestrator.py`)

`run_pipeline()` sets the run mode (`batch` when `employee_id` is empty, `on_demand` when `employee_id` is given), initializes SQLite schemas with WAL mode, and runs five sequential stages.

### Stage 1: Ingest (`ldp/ingest.py`)

* Four connectors (`CatalogConnector`, `ProfileConnector`, `ScheduleConnector`, `AdhocConnector`) read files from `data/source`.
* `with_retry` retries `TransientError` faults (including `LDP_FAULTS` simulation timeouts).
* `PermanentError` failures move to the dead-letter store via `S.dead_letter_put`.
* Valid files write once to immutable Bronze envelopes (`S.bronze_put`) keyed by content hash.

### Stage 2: Quality Gates and Curation (`ldp/curate.py`)

* Required catalogues (`skills`, `jds`, `modules`, `rubrics`, `hrms_employees`) must parse cleanly; corrupt or missing required catalogues stop the run (`PermanentError`).
* Profile, catalogue, and schedule validators mask PII fields (`pii.mask_text`), apply documented fallbacks (`JD_REPIN` and `CAPACITY_DEFAULT`), and move failing records (`E-4001`) to `data/quarantine/` and the OLTP `review_queue` table (`OPEN`).
* `VectorStore` indexes skills, job descriptions, rubrics, valid modules, ad-hoc document chunks, and PoC briefs into `data/vector/index.json`.
* `extract_expectations` extracts Week-1 and ad-hoc duties, maps skills by lexicon or `VectorStore` match, reconciles duties against the active JD or brief, and stores provenance links in Silver `expectations` and `unknown_terms`.
* Curated Silver JSONL tables (including `profile_summary`) write to `data/lake/silver/`, and dimension and quality tables (`dim_employee`, `dim_jd`, `dim_module`, `fact_quality`) load into OLAP.

### Stage 3: Feature Store (`ldp/feature_store.py`)

* `FS.write_registry()` writes metadata for all 17 features to `data/feature_store/registry.json` and `registry_history.jsonl`.
* `FS.materialize()` calls `F.compute_all()` once per eligible employee at `C.AS_OF` and persists JSON-normalized values to both OLAP (`fact_feature_offline`, `fact_skill_gap`) and OLTP (`feature_online`).
* Batch runs record `data/feature_store/baseline.json` via `drift.record_baseline()` for distribution monitoring.

### Stage 4: Plan Generation (`ldp/planner.py`, `ldp/scheduler.py`, `ldp/planstore.py`)

* Quarantined records (`E-4001`) are marked `SKIPPED_NOT_ELIGIBLE` and receive no plan.
* For each eligible employee (`E-1001` onboarding, `E-2001` promotion, `E-3001` PoC work stack shift), `FS.serve()` retrieves online features and `PL.generate_plan()` builds ordered modules, evaluation rubrics, human reviewers (`_reviewer`), and a track capstone (`readiness_review`, `promotion_capstone`, or fixed-date `poc_demo`).
* `SCH.fit_to_target()` schedules module hours onto non-zero capacity days, defers low-priority optional leaf modules only for deferrable tracks (`work_stack_shift`), and verifies invariants (`I1` prerequisites, `I2` zero-capacity days, `I3` total hours).
* `PS.save_plan()` saves version 1 in OLTP (`plans`, `plan_versions`) with status `DRAFT_PENDING_HUMAN_APPROVAL` and writes `fact_plan_module` to OLAP.

### Stage 5: Event Inbox and Manifest (`ldp/events.py`, `ldp/versioning.py`)

* The non-critical `event_listener` stage processes files waiting in `data/events/inbox/` in `(received_at, filename)` order.
* `versioning.snapshot()` hashes sources, Silver files, code files, catalogues, feature registry, and initial plans, saves a Silver snapshot, writes a run manifest JSON, and inserts a summary row into OLAP `fact_pipeline_run`.

## 3. UI Flows and Governance Relations (`ldp/ui/views.py`)

* **Overview**: Shows KPI totals (`Profiles passed`, `Quarantined`, `Active plans`, `Pipeline status`), triggers full `batch` or single-employee `on_demand` runs, toggles fault injection (`LDP_FAULTS="schedule:2,adhoc:1"`), and lists stage durations and `audit.jsonl` entries.
* **Quality**: Displays validation results, resolves or dismisses `OPEN` `review_queue` records in OLTP (`L-101`), shows masked PII text for `E-4001`, shows `E-1001` unsaid expectations with source provenance, and prints `profile_summary` metrics.
* **Plans**: Displays module dates, evaluators, capstones, and risk slack. The human approval gate enforces `PS.approve()`: non-human roles and IDs starting with `SYS`, `AI`, or `BOT` raise `PermissionError`, while human approvers (`M-201`) move the plan to `APPROVED_BY_HUMAN`. Disruption presets and custom events call `events.handle_event()`, which checks `processed_events` for idempotency, saves capacity or deadline signals, keeps work earlier than the effective date frozen, creates a `REVISED_PENDING_ACK` plan version, and records `timeline_diffs`.
* **Safeguards**: Executes live `check_skew`, `leakage_probe`, and `fairness_counterfactual` checks per employee, inspects DPDP field access (`rbac.view_profile`, `rbac.view_schedule`, `rbac.view_plan`) logged to `access_log`, verifies bit-for-bit manifest reproducibility (`versioning.verify()`), and runs drift monitoring (`JD_CHANGED`, `STALE_PLAN`, `SCHEDULE_SLIPPAGE`, `NEW_TECH_TERMS`, `RUBRIC_PIN_STALE`, and simulated PSI checks).

## 4. How to Use the Streamlit App

Open `https://skillsync-ai-aas.streamlit.app/` in a desktop or mobile browser.
On first load, the app creates synthetic data, runs the initial batch pipeline, and opens the dashboard.

### Global Header Controls

* **Dark mode**: Flip the top-right **Dark mode** toggle (or append `?theme=dark` to the URL) to switch between light and dark themes.
* **Reset**: Click **Reset** at the top right to clear SQLite databases and files, create fresh synthetic data, and rerun the initial batch pipeline.

### Tab 1: Overview

1. Read the four top metrics (`Profiles passed: 3`, `Quarantined: 1`, `Active plans: 3`, `Pipeline status: SUCCESS`).
2. Click **Run batch pipeline** to reprocess all sources and replan all eligible employees (`E-1001`, `E-2001`, `E-3001`).
3. To run one employee, select an ID in the employee dropdown and click **Run on-demand**.
4. Check **Simulate upstream timeouts** and click **Run batch pipeline** to test transient fault injection (`LDP_FAULTS="schedule:2,adhoc:1"`). Retries recover automatically and finish with `SUCCESS`.
5. Review **Stage execution** durations and expand **Recent audit trail** to inspect recorded stage events.

### Tab 2: Quality

1. Inspect **Validation gates** to see passed records (`E-1001`), fallback warnings (`E-2001` JD re-pin, `E-3001` capacity default), and quarantined profile `E-4001`.
2. In **Quarantine review queue**, pick an `OPEN` record ID and click **Resolve item** or **Dismiss item** to update OLTP status as reviewer `L-101`.
3. Expand **Masked PII evidence (E-4001)** to verify emails, phone numbers, and IDs are redacted before storage.
4. Check **Week-1 unsaid expectations (E-1001)** to inspect extracted duties, JD matches (`lexicon` or `vector`), and source provenance.
5. Expand **Dataset profiling summary** to view track totals, core field completeness, and PII detection counts.

### Tab 3: Plans

1. Pick an employee in **Select employee plan** (`E-1001`, `E-2001`, or `E-3001`) to view modules, hours, evaluation dates, human reviewers, capstone details, and slack days.
2. Under **Human approval gate**, click **Test AI approval (must fail)** to verify automated approval (`AI-planner`) fails with `PermissionError`. Next, click **Approve as human (M-201)** to set the plan status to `APPROVED_BY_HUMAN`.
3. Under **Live schedule disruption**, trigger any preset button:
   * **Release crunch (E-1001)**: Drops weekly capacity to `1.5 h/week` for two weeks and pushes onboarding dates forward.
   * **Approved leave (E-2001)**: Zeroes capacity across leave dates and shifts affected modules.
   * **PoC deadline + crunch (E-3001)**: Pulls the demo deadline forward, applies capacity crunch, and defers optional leaf modules to keep must-have modules inside the fixed PoC window.
4. Expand **Custom schedule event** to choose an employee, event type (`release_crunch`, `leave`, `shift_change`), date window, and weekly hours, then click **Apply custom event**.
5. Check the timeline diff table (`Old window`, `New window`, `End shift`, and latency in ms). Repeating the same preset event returns `DUPLICATE_IGNORED`; use **Reset** in the header to replay presets cleanly.

### Tab 4: Safeguards

1. Check **Feature store safeguards** to confirm zero online/offline skew (`OK`), `Leak-free = True`, and `Fairness = True` (`Hrs/wk` stays unchanged with or without schedule signals). Expand **Feature registry metadata (17 features)** to inspect definitions.
2. Under **RBAC and DPDP field access**, change **Subject employee**, **Requester role**, and **Requester ID** (for example, `manager` `M-201` shows permitted fields for `E-1001`, whereas `manager` `M-202` or `promo_committee` `PC-01` shows `Access DENIED`) and observe `access_log` count increase.
3. Click **Verify manifest reproducibility** to confirm sources, Silver tables, code, and initial plans match bit-for-bit (`True`).
4. Click **Check drift triggers** (optionally check **Simulate PSI population shift** first) to inspect `JD_CHANGED`, `SCHEDULE_SLIPPAGE`, `NEW_TECH_TERMS`, `RUBRIC_PIN_STALE`, and PSI distribution checks.
