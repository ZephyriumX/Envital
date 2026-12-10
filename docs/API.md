# API reference (interactive docs at `/docs`)

## Authentication

| Who | How |
|---|---|
| People (dashboard, scripts) | `POST /auth/register` or `POST /auth/login` returns a JWT. Send it as `Authorization: Bearer <token>`. In `/docs`, use **Authorize** with your email and password. |
| Devices (phone app, wearable bridge) | Create a key with `POST /auth/api-keys` and send it as `X-API-Key: evk_...`. A key can **only ingest**, always into its owner's account. |

- Every data endpoint needs a signed-in user. Each person sees only their own data, and `me` works anywhere a user id is
  expected. Admins (created from `ADMIN_EMAIL` / `ADMIN_PASSWORD`) can see everyone.
- Community map views (`/city_heatmap`, `/regions/{tile_id}`, `/clusters`) hide areas with fewer than `MIN_TILE_USERS` distinct people.
  For non-admins they also use fixed time buckets and rounded values.
- Rate limits are per client IP: 300/min overall, 10/min for login and password endpoints, 5/min for sign-up,
  120/min for ingest and 6/min for analysis. Going over returns `429`.
- Bodies over 5 MB return `413`. Every response carries an `X-Request-ID`, which you can quote in bug reports.

| Method & path | Who | Purpose |
|---|---|---|
| `POST /auth/register` · `POST /auth/login` | anyone | create an account / sign in (password ≥ 10 chars, Argon2id-hashed) |
| `GET /auth/me` · `POST /auth/change-password` | user | profile; changing the password signs out every other session |
| `DELETE /auth/me` | user | delete the account **and all of its health data** |
| `POST /auth/api-keys` · `GET /auth/api-keys` · `DELETE /auth/api-keys/{id}` | user | device keys (shown once, stored hashed) |
| `GET /health` | anyone | liveness + database check |
| `POST /ingest_event` · `POST /ingest_batch` | user or device key | one reading / up to 5,000 (`timestamp`, `lat`, `lon`, optional `hr`, `hrv`, `spo2`, `steps`, `sleep`, `ambient_temp`, `humidity`, `pm25`, `pm10`, `aqi`); idempotent per user on `id` or timestamp |
| `POST /analyze` | user (own data) · admin (everyone + environment association) | recompute windows, baselines, alerts, recovery |
| `GET /alerts?min_tier=&kind=&limit=` · `GET /alerts/{id}` | user (own) · admin (all, or `user_id=`) | alerts with explanation, confidence, metrics, environment |
| `GET /users/me/status` · `/users/me/timeline?hours=` · `/users/me/recovery` | user (`me`) · admin (any id) | personal views |
| `GET /users` | admin | everyone with data |
| `GET /city_heatmap?hours=` | user (k-anonymised) · admin | H3 res-8 GeoJSON: mean vitals, mean deviation score, max alert tier, share of unusual readings, tile centre |
| `GET /regions/{tile_id}?hours=` | user (k-anonymised) · admin | One tile vs the whole city: unusual-reading share, vitals, PM2.5, temperature, hour-of-day profile, activity mix, neighbours (404 when too few people) |
| `GET /points?min_tier=&bbox=` | user (own) · admin (all) | alert windows as points |
| `GET /clusters?eps_meters=&min_tier=` | user (k-anonymised) · admin | DBSCAN (haversine) clusters |
| `GET /analysis/environment` | user | population exposure–deviation association (with CIs and caveat) |
| `GET /evacusense/health_risk` | admin | **interface contract only** payload for EvacuSense |
| `POST /demo/seed?users=&days=&seed=` | admin | synthetic demo cohort `user_1..N` (reset only touches those) |
| `GET /config` | anyone | active detector configuration |

## Example
```bash
API=http://localhost:8000
TOKEN=$(curl -s -X POST $API/auth/register -H 'content-type: application/json' \
  -d '{"email":"me@example.com","password":"a-long-password"}' | jq -r .access_token)
curl -s -X POST $API/ingest_event -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"timestamp":"2026-12-01T10:00:00Z","hr":74,"spo2":97,"lat":28.61,"lon":77.2}'
curl -s -X POST $API/analyze -H "Authorization: Bearer $TOKEN"
curl -s "$API/users/me/status" -H "Authorization: Bearer $TOKEN"
```
Stream the simulator into a running API, the way a real device would:
```bash
KEY=$(curl -s -X POST $API/auth/api-keys -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"name":"sim"}' | jq -r .api_key)
python -m envital_core.simulator --users 1 --days 8 --no-truth --out /tmp/x.csv --post-url $API/ingest_event --api-key $KEY
```
