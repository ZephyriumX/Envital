# Personalised recovery score

Computed per night (sleep windows of the evening → morning), compared **only with the person's own previous nights** (up to 14, minimum 3; before that the status is `calibrating`).

| Component | Feature | Favourable direction | Weight | Prior SD (stabiliser) |
|---|---|---|---|---|
| Sleep HRV | median ln RMSSD over sleep windows | higher | 0.40 | 0.15 |
| Sleeping HR | mean of lowest 30 % of sleep-window HR | lower | 0.30 | 3 bpm |
| Sleep duration | minutes in sleep state | longer (capped at +1 SD) | 0.20 | 45 min |
| Sleeping SpO₂ | median sleep SpO₂ | higher | 0.10 | 0.7 pp |

For each component: `z = favourable-signed (value − median_history)/SD`, clipped to ±3; SD is the robust history SD shrunk toward the prior SD (k = 6 pseudo-nights, floor 0.7× prior). `Z = Σ w z`, `score = 100·Φ(Z / 0.55)` where 0.55 = √Σw² restores unit variance for independent components. **50 = typical for this person.** Labels: < 35 "below your usual", > 65 "above your usual".

Every score returns its components, the top drivers in words, and an environment note (warm night / high PM2.5) that is *shown but not adjusted for*.

**Honest limits:** weights are engineering choices, not clinically validated; components are correlated so the 0.55 scaling is approximate; on the synthetic data scores swing together across users on heat/smog nights because those nights genuinely shift HRV/HR in the simulator.
