# API reference (interactive docs at `/docs`)

| Method & path | Purpose |
|---|---|
| `GET /health` | liveness |
| `POST /ingest_event` | one reading (`timestamp`, `user_id`, `lat`, `lon`, optional `hr`, `hrv`, `spo2`, `steps`, `sleep`, `ambient_temp`, `humidity`, `pm25`, `pm10`, `aqi`); idempotent on `id` or `user|timestamp` |
| `POST /ingest_batch` | up to 5 000 readings |
| `POST /analyze?user_id=&association=` | recompute windows, baselines, alerts, recovery |
| `GET /alerts?user_id=&min_tier=&kind=&limit=` · `GET /alerts/{id}` | alerts with headline / full explanation, confidence, metrics, environment |
| `GET /users` · `/users/{id}/status` · `/users/{id}/timeline?hours=` · `/users/{id}/recovery` | per-person views |
| `GET /city_heatmap?hours=` | H3 res-8 GeoJSON polygons: mean vitals, mean deviation score, **max alert tier** |
| `GET /points?min_tier=&bbox=` · `GET /clusters?eps_meters=&min_tier=` | alert windows as points; DBSCAN (haversine) clusters |
| `GET /analysis/environment` | exposure–deviation association table (with CIs and caveat) |
| `GET /evacusense/health_risk?active_within_min=` | **interface contract only** payload for EvacuSense |
| `POST /demo/seed?users=&days=&seed=` | generate labelled synthetic data in the DB and analyse it |
| `GET /config` | the full active configuration |

## Example
```bash
curl -X POST localhost:8000/demo/seed -G -d users=4 -d days=14 -d seed=7
curl 'localhost:8000/alerts?min_tier=ELEVATED&limit=3'
curl localhost:8000/evacusense/health_risk?active_within_min=720
```
Stream the simulator into a running API (as a real device would):
```bash
python -m envital_core.simulator --users 2 --days 8 --no-truth --out /tmp/x.csv --post-url http://localhost:8000/ingest_event --post-rate 0   # slow: one request per row
```
(For bulk loads prefer `/demo/seed` or `/ingest_batch`.)
