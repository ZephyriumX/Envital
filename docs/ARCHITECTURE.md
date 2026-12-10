# Architecture

```mermaid
flowchart LR
  subgraph Sources
    W[Wearable stream<br/>HR · HRV · SpO2 · steps · sleep · GPS]
    E[Environment<br/>temp · humidity · PM2.5/10 · AQI]
  end
  W --> I[POST /ingest_event · /ingest_batch]
  E --> I
  I --> DB[(raw_events<br/>SQLite or Postgres)]
  DB --> P[envital_core.pipeline]
  subgraph core [envital_core]
    P --> C1[preprocess<br/>mask · Hampel · 1-min grid · 5-min windows]
    C1 --> C2[baseline<br/>robust per state × time band]
    C2 --> C3[context model<br/>heat / PM2.5 shift]
    C3 --> C4[detect<br/>robust z → S · Isolation Forest]
    C4 --> C5[alerts<br/>N-of-M persistence · tiers · confidence]
    C5 --> C6[explain<br/>non-diagnostic text]
    C1 --> R[recovery score]
    C4 --> A[environment association]
  end
  C5 --> O[(user_windows · alerts · recovery)]
  O --> API[FastAPI: /alerts · /users · /city_heatmap · /clusters · /analysis/environment]
  O --> EV[GET /evacusense/health_risk<br/>contract only]
  API --> D[Streamlit dashboard]
```

## Module map

| Module | Responsibility |
|---|---|
| `envital_core/simulator.py` | Labelled synthetic wearable + environment generator (truth columns `gt_*`) |
| `envital_core/preprocess.py` | Normalise schema, mask impossible values, Hampel outlier filter, 1-min grid, 5-min windows, activity state, exposure features |
| `envital_core/baseline.py` | `PersonalBaseline` (robust median/MAD per context bucket) and `ContextModel` (sign-constrained, prior-regularised exposure effect) |
| `envital_core/detect.py` | Context-adjusted robust deviation score `S`, Isolation-Forest percentile, flag rule |
| `envital_core/alerts.py` | N-of-M persistence with hysteresis, severity tiers, confidence, INFO "context-associated shift" alerts |
| `envital_core/explain.py` | Plain-language, non-diagnostic explanations |
| `envital_core/recovery.py` | Personalised nightly recovery score |
| `envital_core/association.py` | Exposure–deviation association with block-bootstrap CIs |
| `envital_core/evacusense.py` | Payload contract for EvacuSense (**not** an integration) |
| `envital_core/evaluate.py` | Event/window-level metrics and ablations on labelled data |
| `backend/` | FastAPI app, async SQLAlchemy models, analysis service, routes, clustering |
| `dashboard/app.py` | Streamlit UI (demo snapshot or live API) |

## Key design decisions (and why)

1. **Personal, context-bucketed baselines instead of population thresholds.** A resting HR of 85 is normal for one person and alarming for another; HR while jogging is not comparable with HR asleep. Buckets = (sleep / rest / light / vigorous / recovery) × 4-hour time band (time band only for sleep/rest). Sparse buckets fall back to the state level and then the global level, and bucket spreads are shrunk toward the state spread.
2. **Robust statistics (median / MAD).** Wearable data are heavy-tailed and contaminated by artifacts; mean/SD baselines get dragged by exactly the events we want to detect.
3. **Causal, adaptive baseline.** Day *d* is scored using only days before *d* (7-day rolling history), excluding windows that were flagged (+30-min buffer) so events cannot teach the baseline that they are normal. A test (`test_no_look_ahead`) enforces causality.
4. **Context adjustment is learned, bounded and sign-constrained.** Heat and PM2.5 can legitimately raise HR / lower HRV. For each person we fit a robust, ridge-to-prior regression of baseline residuals on *relative* exposure (exposure minus the person's usual exposure for that time-of-day bucket), with physiological sign constraints and coefficient caps. Only *strong* deviations are excluded from this fit so real events cannot be absorbed into "context".
5. **Persistence before alerting.** An alert needs ≥ 4 flagged of the last 6 valid windows (≈ 20–30 min). Missing windows neither count for nor against. Hysteresis (4 clean windows) prevents flapping.
6. **Two kinds of alerts.** *Physiological deviation* (WATCH→HIGH) = what remains after context adjustment. *Context-associated shift* (INFO) = persistent deviation that the environment largely explains. This is how "don't alert on heat" and "tell the user heat is affecting them" are both satisfied.
7. **Absolute SpO₂ guardrail.** A personal baseline can be wrong or drifted; a floor (92 % → flag, <88 % sustained → HIGH) is a safety net independent of the baseline. It is deliberately simple and documented as such.
8. **Isolation Forest has a narrow, measured role.** Fit per day on the person's own recent history over the adverse z-features; used only to rescue *joint mild deviations* (top 0.5 % IF percentile and S ≥ 2.2). The ablation shows what it adds and what it costs.
9. **Synthetic data with ground truth, real-data entry point.** See `DATA.md`.
10. **SQLite by default, Postgres in production.** Zero-setup local runs; async SQLAlchemy; Alembic migration verified on SQLite and Postgres 16.

## Database

`raw_events` (incl. H3 res-8 `tile_id` computed at ingest) → `user_windows` (5-min windows with scores, expected values, flags, `tier_rank`) → `alerts` (episode + JSON details incl. explanation) → `recovery` → `analysis_results` (cached association table). `POST /analyze` is idempotent: it replaces windows/alerts/recovery for the affected users.
