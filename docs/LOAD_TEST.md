# Load test

**Tool:** [Locust](https://locust.io), scenario in [`loadtest/locustfile.py`](../loadtest/locustfile.py).
**Setup:** the API and Postgres 16 ran on one 4-vCPU / 16 GB machine, with the load generator on the same machine.
**Data:** 10 synthetic users × 21 days, which is 302,400 raw events and 60,480 analysed windows, plus every
simulated person who signed up during the run. Rate limiting was switched off (`RATE_LIMIT_ENABLED=false`) so the
test measures capacity rather than the limiter.

The scenario has two personas.

- **Device user** (80% of simulated users): signs up, uploads an hour of readings and runs `/analyze` on their
  own data. After that, every 1–3 s it uploads 5-reading batches or reads its own status, timeline, alerts and
  the community heatmap.
- **Dashboard admin** (20%): signs in and browses the heatmap, clusters, all alerts, 7-day timelines and points.

## Before and after optimisation (100 simulated users, 90 s, 0 failures in both runs)

| Endpoint | Before p50 / p95 / p99 (ms) | After p50 / p95 / p99 (ms) |
|---|---|---|
| `/alerts (all)` | 26 / 1300 / 4300 | 21 / 120 / 760 |
| `/alerts (own)` | 8 / 1700 / 2800 | 7 / 140 / 800 |
| `/analyze (own)` | 3000 / 6900 / 7888 | 1800 / 2400 / 2900 |
| `/auth/login` | 1300 / 4895 / 4895 | 1000 / 1700 / 1700 |
| `/auth/register` | 1900 / 6400 / 8980 | 1100 / 1800 / 2000 |
| `/city_heatmap (admin)` | 31 / 1500 / 3200 | 18 / 380 / 940 |
| `/city_heatmap (user)` | 25 / 990 / 3200 | 8 / 82 / 720 |
| `/clusters` | 120 / 2500 / 3477 | 63 / 190 / 830 |
| `/ingest_batch` | 12 / 2100 / 4400 | 9 / 410 / 1000 |
| `/points` | 93 / 2600 / 3000 | 73 / 740 / 1500 |
| `/users` | 850 / 2378 / 2378 | 410 / 987 / 987 |
| `/users/[id]/timeline 7d` | 140 / 2900 / 5000 | 120 / 790 / 1600 |
| `/users/me/status` | 10 / 1400 / 4400 | 8 / 160 / 730 |
| `/users/me/timeline` | 10 / 1600 / 3900 | 8 / 220 / 970 |
| **All requests** | **23 / 2600 / 5100** | **9 / 860 / 1800** |

Across all requests, p95 fell by 3×. For the high-volume reads (own status, timeline and alerts), p95 fell by
about 10×. Throughput was roughly the same in both runs (41 vs 47 req/s) because it is set by the simulated
users' think time, not by the server.

**Capacity run:** 200 users with 2 workers served **12,434 requests at 83 req/s with 0 failures** (p50 18 ms).
Here the 4 cores, which the load generator also used, were saturated, and p95 rose to 3 s. Most of the slowest
requests were the CPU-bound sign-up (Argon2) and `/analyze` (pandas / scikit-learn) bursts during ramp-up.

Raw Locust CSVs: [`docs/results/load/`](results/load/).

## What changed

| Change | Why |
|---|---|
| 2 Uvicorn worker processes (`WEB_CONCURRENCY`) | The detection pipeline is CPU-bound Python. A second process uses another core instead of contending for the GIL. |
| Argon2 hashing and verification moved off the event loop | Each hash takes about 50 ms of CPU. Running it inline stalled every other request on that worker during sign-up bursts. |
| Per-process TTL cache with single-flight (`backend/cache.py`) for heatmap, user list and environment analysis | These aggregates only change after `/analyze`, which clears the cache. Single-flight means one request recomputes while concurrent ones wait. |
| Column-only queries for clusters, points and timelines | Building full ORM objects for up to 20k rows dominated `/clusters` and `/points`. |
| Indexes on `user_windows(window_end)`, `user_windows(user_id, window_end)` and `alerts(user_id, start)` (migration 0003) | These serve the "as of" lookup every geo request makes, and "my latest window / my alerts". |
| GZip for responses over 1 KB | Timelines and GeoJSON compress 5–10×, which matters on mobile connections. |
| Connection pool `pool_pre_ping`, `pool_recycle=300` and a configurable size | Survives serverless Postgres (Neon) closing idle connections. |

## Limits and next steps

- **Small hosting tier:** Render's free tier gives a fraction of one CPU and 512 MB, so expect a few req/s
  there, plus a cold start of about 30 s after idling. The numbers above show how the code scales on real cores.
- **Shared rate limits:** the limiter and cache are per process. To share them across instances, set
  `RATE_LIMIT_STORAGE=redis://...`.
- **Moving analysis to a background worker:** `/analyze` runs in the request. At scale it belongs on a job queue
  (for example RQ or Celery with Redis), triggered after each ingest batch.
