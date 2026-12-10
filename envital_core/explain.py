"""Human-readable, non-diagnostic explanations for alerts."""
from __future__ import annotations

from typing import Dict, List

from .config import Config, DISCLAIMER

_NAMES = {"hr": "Heart rate", "lnhrv": "Heart rate variability (HRV)", "spo2": "Blood oxygen (SpO₂)"}
_DIR = {"hr": "above", "lnhrv": "below", "spo2": "below"}


def _fmt_dur(minutes: int) -> str:
    if minutes < 90:
        return f"{minutes} minutes"
    return f"{minutes / 60:.1f} hours"


def reasons(rec: Dict, min_z: float = 1.5) -> List[Dict]:
    out = []
    for m, d in rec["metrics"].items():
        if d["observed"] is None or d["expected"] is None:
            continue
        if d["z_adj"] >= min_z or d["z_raw"] >= min_z:
            out.append({"metric": m, **d})
    out.sort(key=lambda x: -x["z_raw"])
    return out


def explain_alert(rec: Dict, cfg: Config) -> Dict:
    """Return ``{"headline", "details", "context", "caveats", "disclaimer"}`` for an alert record."""
    rs = reasons(rec)
    dur = _fmt_dur(rec["duration_min"])
    details = []
    for r in rs:
        delta = abs(r["observed"] - r["expected"])
        unit = r["unit"]
        nd = 1 if unit == "%" else 0
        details.append(
            f"{_NAMES[r['metric']]} averaged {r['observed']:.{nd}f} {unit}, {delta:.{nd}f} {unit} {_DIR[r['metric']]} "
            f"your typical level for this time and activity ({r['expected']:.{nd}f} {unit}); "
            f"{r['z_raw']:.1f} robust SDs from your own baseline."
        )
    ctx_bits = []
    env = rec["env"]
    if env.get("ambient_temp") is not None and env["ambient_temp"] >= cfg.heat_threshold_c:
        ctx_bits.append(f"temperature around {env['ambient_temp']:.0f}°C")
    if env.get("pm25") is not None and env["pm25"] >= cfg.pm25_threshold:
        ctx_bits.append(f"PM2.5 around {env['pm25']:.0f} µg/m³ (AQI ~{env['aqi']:.0f})")
    cf = rec["ctx_fraction"]
    if rec["kind"] == "context_associated_shift":
        headline = (f"Your readings were shifted for {dur}, but this is largely in line with current "
                    f"conditions ({', '.join(ctx_bits) or 'environmental load'}).")
        context = ("About {:.0f}% of the shift is consistent with heat / air-quality exposure; "
                   "no unexplained deviation remains.").format(100 * cf)
        tier_text = "Informational: no action implied."
    else:
        if rec["guardrail"] and rec["tier"] == "HIGH" and rec["min_spo2"] is not None and rec["min_spo2"] < cfg.spo2_guard_high:
            headline = (f"Blood-oxygen readings stayed very low (down to {rec['min_spo2']:.0f}%) for {dur}.")
        else:
            lead = rs[0]["metric"] if rs else "hr"
            headline = f"{_NAMES[lead]} and related signals stayed unusual for {dur} relative to your own baseline."
        if ctx_bits:
            context = (f"Conditions during this period: {', '.join(ctx_bits)}. About {100 * cf:.0f}% of the raw "
                       f"deviation is attributed to this context; the remainder is unexplained by it.")
        else:
            context = "No notable heat or air-quality load was recorded; the deviation is not attributed to environment."
        tier_text = {
            "WATCH": "Worth keeping an eye on.",
            "ELEVATED": "Persistent and stronger than usual; consider checking in on how you feel.",
            "HIGH": "Long-lasting and strong; if you feel unwell, consider seeking medical advice.",
        }.get(rec["tier"], "")
    caveats = [
        "Wearable sensors are noisy; SpO₂ in particular can read several points off.",
        "This is a pattern relative to your own history, not a medical finding.",
    ]
    if rec["confidence"]["label"] == "low":
        caveats.append("Confidence is low (limited data or baseline support).")
    return {
        "headline": headline,
        "details": details,
        "context": context,
        "guidance": tier_text,
        "caveats": caveats,
        "disclaimer": DISCLAIMER,
    }
