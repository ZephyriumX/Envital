# Evaluation protocol

* **Data:** simulator, 6 users × 14 days per seed, first 5 days event-free (calibration).
* **Split:** thresholds tuned on dev seeds 0–2 (`scripts/tune.py`, `docs/tuning_log.csv`; objective `event_recall − 0.3·false_alerts/user-day`); reported on **unseen seeds 100–104** (`scripts/run_evaluation.py`).
* **Event recall:** an event counts as detected if a physiological alert overlaps it; 95 % Wilson CI. **Latency:** onset → alert open. **False alert:** physiological alert with no overlapping truth event, attributed to cause (context / artifact / activity / other) from ground truth. **Window metrics:** precision/recall/F1 of flagged windows vs truth windows.
* **Ablations A→E** add one component at a time (see README table). **Robustness:** 3× artifacts, 4× wear gaps, both. **Association check:** do estimated signs match planted effects.

## Findings (see `docs/results/SUMMARY.md` for all numbers)
* Persistence is the largest single false-alert reducer (5.24 → 0.68 /user-day) at ~15 min extra latency.
* Context adjustment removes most remaining false alerts (→ 0.044) but costs event recall (0.947) and window recall.
* The Isolation-Forest OR rule restores recall (0.977) at the cost of more false alerts (0.111). It is a trade-off, not a free win.
* Weakest event type: resting tachycardia (recall 0.925); remaining false alerts mostly come from heat/smog stronger than the context model learned.
* Under 3× artifacts + 4× gaps recall falls to 0.904 while false alerts stay low.

## Limits
Synthetic data; the simulator and detector share the same family of assumptions (HR/HRV shifts), so results are optimistic relative to reality. Baseline of 131 events gives wide-ish CIs. Confidence scores are heuristics, not calibrated probabilities.
