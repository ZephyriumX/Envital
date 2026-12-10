# Envital+ — context-aware personal health-anomaly detection

Envital+ combines **wearable physiology** (HR, HRV, SpO₂, sleep, activity) with **environmental context** (temperature, PM2.5/PM10, AQI, location) to flag *sustained, personally unusual* changes while avoiding alerts that heat, smog, exercise or sensor artifacts already explain.

> **Not a medical device.** Envital+ does not diagnose, treat or predict disease. Alerts are "worth paying attention to" signals with plain-language explanations. If you feel unwell, contact a clinician.

## Status — what is real and what is not

| Area | Status |
|---|---|
| Cleaning, windows, personal baselines, context model, detector, persistence, tiers, explanations | **Implemented & tested** |
| Personalised, explainable nightly recovery score | **Implemented & tested** |
| Environment-association analysis (block bootstrap) | **Implemented**; validated only on planted synthetic effects |
| FastAPI backend (SQLite / Postgres, Alembic), H3 heatmap, DBSCAN clusters | **Implemented & tested** (SQLite and Postgres 16) |
| Streamlit dashboard (demo snapshot or live API) | **Implemented** (smoke-tested with Streamlit AppTest) |
| Labelled synthetic simulator + evaluation harness + ablations | **Implemented** |
| Evaluation on **real** wearable data | **Not done** — no real data used. All metrics are on synthetic data and reflect simulator assumptions |
| EvacuSense | **Interface contract only** (`GET /evacusense/health_risk`); no integration exists |
| Clinical validation, regulatory status | **None** |

## Results (held-out synthetic data; test seeds 100–104, 131 events)
| Variant | Event recall | False alerts / user-day | Window F1 |
|---|---|---|---|
| A. Fixed thresholds, single reading | 0.573 | 1.522 | 0.189 |
| B. Personal baseline z-score only | 0.992 | 5.237 | 0.563 |
| C. + persistence (N-of-M) | 0.977 | 0.681 | 0.627 |
| D. + context adjustment | 0.947 | 0.044 | 0.851 |
| **E. + Isolation Forest (full system)** | **0.977** (CI 0.935–0.992) | **0.111** | **0.915** |

Median detection latency of the full system is ~24 min (persistence trades latency for fewer false alarms). Details, robustness sweeps and caveats: `docs/results/SUMMARY.md`, `docs/EVALUATION.md`.

## Quickstart
```bash
python -m venv .venv && source .venv/bin/activate     # Python 3.13 recommended
pip install -r requirements-dev.txt
pytest -q                                              # tests (SQLite)
uvicorn backend.main:app --reload                      # API: http://localhost:8000/docs
curl -X POST 'localhost:8000/demo/seed?users=4&days=14&seed=7'
streamlit run dashboard/app.py                         # dashboard (uses data/demo snapshot by default)
```
Docker: `docker compose up` (Postgres + API + dashboard). Reproduce results: `python scripts/run_evaluation.py` (~12 min), then `python scripts/make_summary.py`.

## Docs
`docs/ARCHITECTURE.md` · `METHODS.md` · `RECOVERY.md` · `DATA.md` · `EVALUATION.md` · `API.md` · `DEPLOY.md` · `PUSH_GUIDE.md` · `INTERVIEW.md`

## Credits
Project author credits are kept as in the original repository README (to be finalised by the author). License: see `LICENSE`.
