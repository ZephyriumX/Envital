# Envital+ — context-aware personal health-anomaly detection

[![CI](https://github.com/ZephyriumX/Envital/actions/workflows/ci.yml/badge.svg)](https://github.com/ZephyriumX/Envital/actions/workflows/ci.yml)
![Python 3.13](https://img.shields.io/badge/python-3.13-blue)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![Postgres](https://img.shields.io/badge/DB-PostgreSQL%2016-336791)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Live:** [API docs](https://envital-api.onrender.com/docs) · [Dashboard](https://envital.streamlit.app) (free tier: the API sleeps when idle, so the first request can take ~50 s)

Envital+ combines **wearable physiology** (HR, HRV, SpO₂, sleep, activity) with **environmental context** (temperature, PM2.5/PM10, AQI, location) to flag *sustained, personally unusual* changes while avoiding alerts that heat, smog, exercise or sensor artifacts already explain.

> **Not a medical device.** Envital+ does not diagnose, treat or predict disease. Alerts are "worth paying attention to" signals with plain-language explanations. If you feel unwell, contact a clinician.

## Status — what is real and what is not

| Area | Status |
|---|---|
| Cleaning, windows, personal baselines, context model, detector, persistence, tiers, explanations | **Implemented & tested** |
| Personalised, explainable nightly recovery score | **Implemented & tested** |
| Environment-association analysis (block bootstrap) | **Implemented**; validated only on planted synthetic effects |
| FastAPI backend (SQLite / Postgres, Alembic), H3 heatmap, DBSCAN clusters | **Implemented & tested** (SQLite and Postgres 16 in CI) |
| User accounts, JWT + device API keys, per-user data isolation, rate limits | **Implemented & tested** (see Security) |
| Streamlit dashboard (demo snapshot, or live API with sign-in) | **Implemented** (Streamlit AppTest in the test suite) |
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

## Architecture

```mermaid
flowchart LR
  subgraph Clients
    D[Wearable / phone bridge<br/>X-API-Key, ingest only]
    U[Dashboard - Streamlit<br/>JWT sign-in]
    S[Scripts / curl<br/>JWT]
  end
  subgraph API["FastAPI on Render (Docker, uvicorn workers)"]
    MW[Middleware<br/>rate limit · CORS · gzip · security headers · request id · JSON logs]
    AUTH[/auth<br/>Argon2id · JWT · device keys/]
    ING[/ingest_*/]
    AN[/analyze/]
    RD[/alerts · /users/me/* · geo/]
    C[(TTL cache)]
  end
  CORE[envital_core pipeline<br/>clean → windows → personal baselines → context model<br/>→ detector + persistence → tiers → explanations · recovery]
  DB[(PostgreSQL - Neon<br/>Alembic migrations)]
  D --> MW
  U --> MW
  S --> MW
  MW --> AUTH & ING & AN & RD
  ING --> DB
  AN --> CORE --> DB
  RD --> C --> DB
  AUTH --> DB
```

Design details: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · methods: [`docs/METHODS.md`](docs/METHODS.md).

## Security

- **Accounts.** Passwords are hashed with Argon2id. Access tokens are short-lived HS256 JWTs (60 min) carrying a
  `token_version`, so a password change revokes every older token. Users can delete their account, which removes
  all of their health data with it.
- **Device keys.** Each key is 256-bit random, stored only as a SHA-256 hash, can only ingest, and can be revoked.
- **Isolation.** Every data endpoint is scoped to the caller, and admin-only routes are enforced on the server.
  Event ids are namespaced per user, so one user's uploads can never suppress another's.
- **Privacy.** Community heatmap tiles and clusters are k-anonymised (≥ 3 distinct people). Non-admins also get
  fixed time buckets and rounded values, so comparing time ranges can't single anyone out.
- **Abuse limits.** Per-IP rate limits (stricter on login and sign-up), a 5 MB body limit and capped page sizes.
- **Headers.** CSP `default-src 'none'`, `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, HSTS in
  production, and no server banner.
- **Fail-safe configuration.** `ENV=production` refuses to start without a strong `SECRET_KEY`. The admin bootstrap
  never promotes a self-registered account, and the admin email can't be registered by anyone else.
- **Verification.** Tests cover authentication, ownership, rate limits and headers. CI runs `pip-audit` (dependency
  CVEs), Bandit (static analysis) and Grype (container image CVEs). A manual security review found 3 issues
  (admin-bootstrap takeover, k-anonymity bypass, users wiping shared analysis), and all 3 are fixed with
  regression tests.

## Performance

Measured with a Locust load test against Postgres 16 holding 302k raw events, with 100 simulated users (device
uploads mixed with dashboard reads):

| | Before | After |
|---|---|---|
| p50 / p95 / p99 (all requests) | 23 / 2,600 / 5,100 ms | **9 / 860 / 1,800 ms** |
| own status / timeline p95 | 1,400 / 1,600 ms | **160 / 220 ms** |
| errors | 0 | 0 |

At 200 users it served **83 req/s with 0 errors** on 4 vCPUs. The gains came from multiple workers, moving Argon2
hashing off the event loop, a single-flight TTL cache for aggregates, column-only queries, read-path indexes and
gzip. Full numbers and method: [`docs/LOAD_TEST.md`](docs/LOAD_TEST.md).

## Quickstart
```bash
python -m venv .venv && source .venv/bin/activate     # Python 3.13
pip install -r requirements-dev.txt
pytest -q                                              # 52 tests (SQLite); CI also runs them on Postgres 16
cp .env.example .env                                   # set ADMIN_EMAIL / ADMIN_PASSWORD
uvicorn backend.main:app --reload                      # API: http://localhost:8000/docs -> Authorize
streamlit run dashboard/app.py                         # dashboard (demo snapshot, or Live API with sign-in)
```
- **Docker:** `docker compose up --build` starts Postgres, the API and the dashboard. The local admin is
  `admin@example.com` / `change-me-locally-123`.
- **Demo data:** sign in as admin, then `POST /demo/seed?users=4&days=14&seed=7`.
- **Reproduce the evaluation:** `python scripts/run_evaluation.py` (about 12 min), then `python scripts/make_summary.py`.
- **Load test:** `locust -f loadtest/locustfile.py --host http://localhost:8000`.

## Docs
[Architecture](docs/ARCHITECTURE.md) · [Methods](docs/METHODS.md) · [Recovery](docs/RECOVERY.md) · [Data](docs/DATA.md) · [Evaluation](docs/EVALUATION.md) · [API](docs/API.md) · [Deploy](docs/DEPLOY.md) · [Load test](docs/LOAD_TEST.md)

## License
MIT, see [`LICENSE`](LICENSE).
