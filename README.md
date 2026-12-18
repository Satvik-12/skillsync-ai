# SkillSync AI (`ldp`)

Governed data pipeline, unified feature store, and dynamic learning-plan scheduler for onboarding, promotion readiness, and project stack shifts, paired with a responsive Streamlit web interface.

## Repository Structure

```text
skillsync-ai/
├── .streamlit/
│   └── config.toml          # Streamlit runtime and light theme settings
├── ldp/
│   ├── ui/                  # Minimalist light/dark Streamlit views & OKLCH theme
│   │   ├── backend.py
│   │   ├── components.py
│   │   ├── theme.py
│   │   └── views.py
│   ├── capacity.py          # Weekly capacity solver and fallback logic
│   ├── cli.py               # CLI entry points (demo, run, quarantine, verify, drift)
│   ├── config.py            # Deterministic clock and storage path resolution
│   ├── context.py           # Point-in-time profile and signal context
│   ├── curate.py            # Quality gates, silver layer, and dataset profiling
│   ├── curriculum.py        # Prerequisite graph, catalogue checks, rubric validation
│   ├── drift.py             # PSI population shift and drift trigger checks
│   ├── events.py            # Schema-validated, idempotent event listener
│   ├── feature_store.py     # Offline/online parity, skew, leakage, fairness probes
│   ├── features.py          # Competency and gap feature computation
│   ├── ingest.py            # Retries, dead-letter queue, idempotent bronze ingestion
│   ├── nlp.py               # Unsaid expectation extraction and JD reconciliation
│   ├── orchestrator.py      # Batch and on-demand single-employee orchestration
│   ├── pii.py               # PII classification and field masking
│   ├── planner.py           # Milestone and capstone learning-plan generation
│   ├── planstore.py         # Versioning, human approval gate, diffs, rollback
│   ├── quality.py           # Input schema and catalogue quality checks
│   ├── rbac.py              # Role-based field filtering and audit logging
│   ├── render.py            # CLI table and plan formatters
│   ├── scheduler.py         # Dynamic schedule recalculation on live events
│   ├── storage.py           # SQLite (WAL mode) OLTP/OLAP + Bronze/Silver storage
│   ├── synth.py             # Synthetic source dataset generator
│   ├── util.py              # UTF-8 JSON/JSONL helpers and structured audit log
│   ├── vectorstore.py       # Local vector index for semantic JD matching
│   └── versioning.py        # Run manifest snapshots and reproducibility checks
├── tests/
│   ├── __init__.py
│   └── test_pipeline.py     # Unit and integration tests (37 cases)
├── .gitignore
├── pyproject.toml
├── requirements.txt         # Runtime dependencies for Streamlit Community Cloud
├── streamlit_app.py         # Streamlit entry point
└── WALKTHROUGH.md           # Runtime flow and data relations walkthrough
```

See [WALKTHROUGH.md](WALKTHROUGH.md) for the stage-by-stage execution flow, component relations, and app usage guide.

Live App: [skillsync-ai-aas.streamlit.app](https://skillsync-ai-aas.streamlit.app/)

## Run Locally

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
streamlit run streamlit_app.py
```

The app automatically creates synthetic source data and executes the initial batch pipeline on first load. Use the top-right **Dark mode** toggle to switch between light and dark themes.

## Run Tests and CLI

```bash
python -m unittest discover -s tests -v
python -m ldp demo
python -m ldp run --employee E-1001 --replan
python -m ldp quarantine
```

## Deploy on Streamlit Community Cloud

1. Open [share.streamlit.io](https://share.streamlit.io/) and sign in with GitHub.
2. Click **Create app** (or **New app**) and choose **Deploy a public app from GitHub**.
3. Set:
   - **Repository**: `Satvik-12/skillsync-ai`
   - **Branch**: `main`
   - **Main file path**: `streamlit_app.py`
4. Open **Advanced settings** and select Python `3.12` (or `3.11`).
5. Click **Deploy**. Streamlit installs `requirements.txt` and starts `streamlit_app.py` automatically.
