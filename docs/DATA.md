# Data

## Why synthetic (for now)
Envital+ needs *simultaneous* wearable vitals (HR, HRV, SpO₂, sleep, activity), **location/time-aligned environmental exposure**, and **labelled events** at per-person scale with weeks of history. In the research done for this project, no public dataset I could verify provides all three together; the dataset hosts that might hold candidates (Mendeley Data, PhysioNet) were not reachable from the build sandbox, so **no public dataset was downloaded or evaluated**. This is a statement about what was checked, not a claim that none exists.

Therefore `envital_core/simulator.py` generates labelled data where ground truth is known: events (resting tachycardia, low-SpO₂, autonomic stress, illness-like drift), sensor artifacts, wear gaps, activity, heat waves and smog episodes with person-specific sensitivity, and spatial H3-cell pollution differences. Truth columns are prefixed `gt_` and removed before scoring (`--no-truth`).

**Consequence:** every metric describes how well the pipeline handles *the simulator's* world. It shows the method works as designed and lets us ablate components; it does not show real-world accuracy.

## Using real data
`envital_core/io.read_events(path)` accepts CSV/Parquet with columns `timestamp, user_id` plus any of `hr, hrv (RMSSD ms), spo2, steps, sleep, lat, lon, ambient_temp, humidity, pm25, pm10, aqi` (aliases normalised in `preprocess.normalise_raw`). Environmental fields can be joined from a public AQ/weather source by time and location before ingest. Steps: load → `run_pipeline(raw)` or `POST /ingest_batch` + `POST /analyze`. Without labels you can still inspect alerts, recovery and association, but cannot compute recall.

Real-data caveats to expect: consumer HRV is sparse/nightly-only, SpO₂ is intermittent, and baselines need ≥ 5 days.
