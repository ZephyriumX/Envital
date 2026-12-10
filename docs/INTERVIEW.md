# Interview notes

**One-liner:** personalised, context-aware anomaly detection on wearable + environmental streams, with an honest ablation-based evaluation on labelled synthetic data.

**Why personal baselines?** Between-person variance dwarfs the effects of interest; robust median/MAD per activity state × time band.
**Why persistence?** Single-reading z-scores gave 5.2 false alerts/user-day; N-of-M cut it to 0.68 at ~15 min latency cost.
**Why context adjustment, and what is the risk?** Heat/PM2.5 shift HR/HRV in healthy people; adjusting cut false alerts to 0.044 but lowered recall to 0.947 — a real trade-off, and a context model that over-absorbs could hide a true event, so it is sign-constrained, capped, and fit excluding strong deviations.
**Why Isolation Forest, honestly?** Narrow role: rescue joint mild deviations. Ablation E vs D shows recall +0.03 for +0.067 false alerts/user-day.
**Biggest caveat?** All metrics are synthetic; no clinical validation. Association ≠ causation. EvacuSense is an interface contract only.
**What next?** Evaluate on real data with environmental joins; calibrate confidence; user feedback loop; HRV/SpO₂ sparsity handling.
