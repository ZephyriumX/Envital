"""Central, documented configuration for the Envital+ pipeline.

Every threshold lives here so that it can be tuned (see ``envital_core.evaluate``)
and reported honestly. Values are engineering defaults, *not* clinical constants.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict, replace
from typing import Any, Dict


@dataclass
class Config:
    # ------------------------------------------------------------------ time
    tz: str = "Asia/Kolkata"           # local timezone used for time-of-day baselines
    window_minutes: int = 5            # tumbling window length
    min_window_coverage: float = 0.6   # share of minutes with valid HR for a window to count

    # ------------------------------------------------------------- cleaning
    hampel_window: int = 7             # minutes (centered) for the outlier filter
    hampel_k: float = 3.5              # robust-sigma multiplier
    hampel_floor: Dict[str, float] = field(
        default_factory=lambda: {"hr": 3.0, "lnhrv": 0.25, "spo2": 1.5}
    )

    # ------------------------------------------------------------ activity
    steps_light: float = 40.0          # steps / window above which we call it "light" activity
    steps_vigorous: float = 400.0      # steps / window above which we call it "vigorous"
    recovery_windows: int = 3          # windows after vigorous activity treated as "recovery"

    # ------------------------------------------------------------- baseline
    baseline_days: int = 5             # calibration period (days) before scoring starts
    baseline_window_days: int = 7      # rolling history used for the daily refit
    adaptive_baseline: bool = True     # refit daily from *unflagged* history
    min_bucket_windows: int = 30       # min windows for a (state, time-band) bucket
    mad_shrink_k: float = 30.0         # shrinkage of bucket sigma toward state-level sigma
    time_band_hours: int = 4           # width of the time-of-day band
    sigma_floor: Dict[str, float] = field(
        default_factory=lambda: {"hr": 2.0, "lnhrv": 0.10, "spo2": 0.6}
    )

    # -------------------------------------------------------------- context
    use_context: bool = True
    heat_threshold_c: float = 30.0     # temperature above which heat load is counted
    pm25_threshold: float = 60.0       # PM2.5 (ug/m3) above which pollution load is counted
    # Population *priors* for the context effect (adverse-direction units per unit excess):
    #   hr: bpm per degC / per ug/m3 ; lnhrv: ln-ms ; spo2: percentage points.
    # They are only a starting point: the per-user ridge fit pulls toward the user's own data.
    context_priors: Dict[str, Dict[str, float]] = field(
        default_factory=lambda: {
            "hr": {"heat": 0.5, "pm": 0.02},
            "lnhrv": {"heat": 0.010, "pm": 0.0012},
            "spo2": {"heat": 0.0, "pm": 0.0015},
        }
    )
    context_ridge: float = 40.0        # strength of the pull toward the priors
    context_max_coef_mult: float = 4.0  # coefficient cap = mult * prior (+ small floor)

    # ------------------------------------------------------------ detection
    detector: str = "ensemble"         # "stat" | "iforest" | "ensemble"
    flag_threshold: float = 3.5        # S (robust adverse z-score) to flag a window (tuned on dev seeds)
    strong_threshold: float = 7.0      # S that flags even without IF agreement
    iforest_gate: float = 0.90         # IF percentile (vs. own history) required in ensemble
    iforest_flag_pct: float = 0.995    # IF percentile to flag in "iforest"-only mode
    iforest_low_s: float = 2.2         # joint-deviation rule: IF top-percentile AND S >= this
    iforest_hi_pct: float = 0.995      # IF percentile for the joint-deviation rule
    iforest_trees: int = 100
    iforest_max_train: int = 1500
    metric_weights: Dict[str, float] = field(
        default_factory=lambda: {"hr": 1.0, "lnhrv": 1.0, "spo2": 1.0}
    )

    # ---------------------------------------------------------- persistence
    use_persistence: bool = True
    persist_n: int = 4                 # N flagged ...
    persist_m: int = 6                 # ... out of the last M valid windows
    close_after: int = 4               # unflagged valid windows needed to close an alert
    max_gap_minutes: int = 90          # data gap that force-closes an alert

    # ------------------------------------------------------------- severity
    elevated_windows: int = 8
    elevated_s: float = 4.0
    elevated_s_fast: float = 5.5       # strong deviation, shorter duration
    elevated_fast_windows: int = 6
    high_windows: int = 12
    high_s: float = 5.0
    high_s_fast: float = 7.0
    high_fast_windows: int = 6
    info_ctx_fraction: float = 0.6     # share of deviation explained by context to emit INFO only

    # ------------------------------------------------------------ guardrail
    spo2_guard: float = 92.0           # absolute low-SpO2 safety floor (any baseline)
    spo2_guard_high: float = 88.0
    guard_min_windows: int = 3

    # ------------------------------------------------------------- recovery
    recovery_min_nights: int = 3
    recovery_history_nights: int = 14

    # --------------------------------------------------------------- helpers
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def with_updates(self, **kw: Any) -> "Config":
        return replace(self, **kw)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Config":
        return cls(**d)


DISCLAIMER = (
    "Envital+ is a research prototype and NOT a medical device. It flags unusual patterns "
    "relative to a person's own baseline and surrounding context. It does not diagnose, "
    "treat, or rule out any condition."
)
