# Methods (what the code actually does)

All thresholds live in `envital_core/config.py` and are echoed by `GET /config`.

## 1. Cleaning (`preprocess.py`)
1. Normalise column aliases, parse UTC timestamps, drop duplicate `(user, timestamp)`.
2. Mask impossible values: HR ∉ [30, 230], SpO₂ ∉ [60, 100], HRV ≤ 0 or > 300 ms, steps ∉ [0, 300]/min, invalid GPS.
3. Aggregate to a regular **1-minute grid** per user — gaps stay `NaN` (no imputation of physiology).
4. **Hampel filter** (±3 min, 3.5 robust SD, with absolute floors) on HR, ln HRV, SpO₂ removes isolated glitches while preserving sustained shifts.
5. Environment forward-filled ≤ 30 min; GPS ≤ 60 min.

## 2. Windows & features
5-minute tumbling windows: `hr_mean/std`, `lnhrv_mean`, `spo2_mean/min`, `steps_sum`, `sleep_frac`, environment means, lat/lon, `coverage` (valid HR minutes / 5), `valid = coverage ≥ 0.6`.
Activity **state**: `sleep` (device sleep ≥ 50 %), `vigorous` (≥ 400 steps/window), `recovery` (next 3 windows), `light` (≥ 40), else `rest`.
Exposure features: `heat_excess = max(0, T − 30 °C)`, `pm_excess = max(0, PM2.5 − 60 µg/m³)`.

## 3. Personal baseline (`baseline.py`)
For metric *m* ∈ {HR, ln HRV, SpO₂} and bucket *b*: centre = median, spread σ = 1.4826·MAD, with
σ_b² ← (n σ_b² + k σ_state²)/(n + k) (k = 30) and floors (HR 2 bpm, ln HRV 0.10, SpO₂ 0.6 pp).

## 4. Context model
Residual `r = x − median_b`. Adverse direction `d_m` = +1 (HR), −1 (ln HRV), −1 (SpO₂).
Fit `β ≥ 0` minimising a **soft-L1** loss of `d_m·r/σ − (heat_rel·β_heat + pm_rel·β_pm)/σ` plus a ridge penalty toward population priors, with upper bounds of 4× prior. `heat_rel`/`pm_rel` are exposure minus the person's usual exposure in that bucket. Fit on sleep/rest windows only (activity confounds otherwise). If < 100 usable windows → priors are used unchanged.
Adjusted deviation: `a_m = max(0, d_m (x − median_b − shift_m)/σ)`, never larger than the unadjusted one.

## 5. Scores
`S = sqrt(Σ_m w_m a_m²)` (w = 1). `S_raw` is the same without context. `ctx_fraction = 1 − S/S_raw`. A missing metric contributes 0 (no evidence).
Isolation Forest (100 trees) is fit each day on the person's own history features `[a_hr, a_lnhrv, a_spo2]`; `p_if` = percentile of today's window score within that history.

## 6. Flag rule (`detector="ensemble"`, default)
`flag = S ≥ 3.5  OR  (p_if ≥ 0.995 AND S ≥ 2.2)`, restricted to valid windows. `guard = SpO₂ < 92 %` (valid windows) is OR-ed in.

## 7. Persistence, tiers, confidence (`alerts.py`)
* Open: ≥ 4 flagged of last 6 valid windows. Close: 4 consecutive unflagged valid windows or > 90 min data gap.
* Tier from `n_flagged` and median `S` of flagged windows: WATCH (default); ELEVATED (≥ 8 windows & S ≥ 4.0, or ≥ 6 & S ≥ 5.5); HIGH (≥ 12 & S ≥ 5.0, or ≥ 6 & S ≥ 7.0, or ≥ 3 guard windows with SpO₂ < 88 %).
* INFO alerts: persistent windows with `S_raw ≥ 3.5` that are *not* flagged after context adjustment.
* **Confidence** (heuristic, *not* a calibrated probability): geometric mean of data quality, baseline support, deviation strength, persistence, detector agreement, context certainty.

## 8. Threshold selection
`flag_threshold` and the N-of-M rule were chosen on **dev seeds 0–2** (`scripts/tune.py`, log in `docs/tuning_log.csv`) by maximising `event_recall − 0.3·false_alerts_per_user_day`; the objective was flat across 5 settings so we picked the lowest-latency one within 0.02 of the best (3.5, 4-of-6). Final numbers are reported on **separate test seeds 100–104**. Context-model hyper-parameters (ridge strength, coefficient cap, prior scale) were checked and results were insensitive to them.

## 9. Recovery & association
See `RECOVERY.md`; association safeguards are listed at the top of `association.py` (relative exposure, rest/sleep only, own-baseline deviations, block bootstrap over person-days, lags exploratory).
