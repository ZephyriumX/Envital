# Held-out evaluation (synthetic data - simulator assumptions, NOT clinical performance)

Test seeds [100, 101, 102, 103, 104], 6 users x 14 days each, 131 injected events.
Thresholds were tuned on separate dev seeds (0-2).

**Full system:** event recall 0.977 (95% Wilson CI 0.935-0.992),
median latency 24.2 min, false alerts 0.111 per user-day, window F1 0.915.

## Ablation
| variant | event_recall | event_recall_ci_lo | event_recall_ci_hi | median_latency_min | false_alerts/user/day | window_precision | window_recall | window_f1 |
|---|---|---|---|---|---|---|---|---|
| A. Fixed thresholds, single reading (HR>100 or SpO2<94) | 0.573 | 0.487 | 0.654 | 11.500 | 1.522 | 0.259 | 0.151 | 0.189 |
| B. Personal baseline z-score, no persistence, no context | 0.992 | 0.958 | 0.999 | 8.600 | 5.237 | 0.444 | 0.838 | 0.563 |
| C. + persistence (N-of-M) | 0.977 | 0.935 | 0.992 | 23.900 | 0.681 | 0.514 | 0.903 | 0.627 |
| D. + context adjustment | 0.947 | 0.894 | 0.974 | 25.000 | 0.044 | 0.944 | 0.777 | 0.851 |
| E. + Isolation Forest agreement (full system) | 0.977 | 0.935 | 0.992 | 24.200 | 0.111 | 0.896 | 0.937 | 0.915 |

## Recall by event type (full system)
| event_type | recall | n_events |
|---|---|---|
| autonomic_stress | 1.000 | 35 |
| illness_like_drift | 1.000 | 15 |
| low_spo2_episode | 1.000 | 41 |
| resting_tachycardia | 0.925 | 40 |

## Robustness
| setting | system | event_recall | false_alerts/user/day | window_f1 | median_latency_min |
|---|---|---|---|---|---|
| default | fixed thresholds | 0.651 | 1.599 | 0.198 | 12.667 |
| default | full system | 0.976 | 0.086 | 0.920 | 24.167 |
| 3x sensor artifacts | fixed thresholds | 0.687 | 3.080 | 0.186 | 14.167 |
| 3x sensor artifacts | full system | 0.988 | 0.130 | 0.890 | 24.500 |
| 4x wear gaps (missing data) | fixed thresholds | 0.578 | 1.500 | 0.173 | 13.167 |
| 4x wear gaps (missing data) | full system | 0.940 | 0.148 | 0.888 | 24.333 |
| 3x artifacts + 4x gaps | fixed thresholds | 0.687 | 2.840 | 0.167 | 19.500 |
| 3x artifacts + 4x gaps | full system | 0.904 | 0.167 | 0.822 | 24.833 |

## Environment-association planted-effect check
| environment | metric | mean_rho | seeds_reliable | seeds | planted_adverse_effect |
|---|---|---|---|---|---|
| PM2.5 (µg/m³) | HRV | 0.327 | 2 | 3 | + |
| PM2.5 (µg/m³) | Heart rate | 0.241 | 2 | 3 | + |
| PM2.5 (µg/m³) | SpO₂ | 0.101 | 2 | 3 | ~0 (tiny +) |
| Temperature (°C) | HRV | 0.185 | 2 | 3 | + |
| Temperature (°C) | Heart rate | 0.295 | 2 | 3 | + |
| Temperature (°C) | SpO₂ | -0.019 | 0 | 3 | 0 |

Association = recovers the sign of effects planted in the simulator; it is not causal evidence.
