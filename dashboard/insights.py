"""Plain-language reading of the numbers: what is off, why it may be, and what a person could do.

Pure functions (no Streamlit), so they are unit-tested. Wording is deliberately careful: Envital+ is a research
prototype, it describes changes relative to a person's own usual, and never diagnoses.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

TZ = "Asia/Kolkata"
TIER_RANK = {"NONE": 0, "INFO": 1, "WATCH": 2, "ELEVATED": 3, "HIGH": 4}
FLAG_SCORE = 3.5          # deviation score above which a 5-minute window counts as unusual
SPO2_LOW = 94.0           # sustained readings below this are worth checking with a doctor
PM25_POOR, PM25_VERY_POOR = 55.0, 90.0     # µg/m³ (roughly India AQI "poor" / "very poor" bands)
HOT = 35.0

# Approximate centres of well-known Delhi localities, used only to give tiles a human name.
LOCALITIES = [
    ("Connaught Place", 28.6315, 77.2167), ("Karol Bagh", 28.6519, 77.1909), ("Patel Nagar", 28.6505, 77.1680),
    ("Rajouri Garden", 28.6415, 77.1209), ("Janakpuri", 28.6219, 77.0878), ("Punjabi Bagh", 28.6683, 77.1313),
    ("Paschim Vihar", 28.6692, 77.1006), ("Tilak Nagar", 28.6366, 77.0966), ("Moti Nagar", 28.6573, 77.1424),
    ("Kirti Nagar", 28.6550, 77.1500), ("Naraina", 28.6280, 77.1420), ("Dhaula Kuan", 28.5918, 77.1615),
    ("Delhi Cantonment", 28.5975, 77.1310), ("Vasant Vihar", 28.5603, 77.1610), ("Vasant Kunj", 28.5200, 77.1580),
    ("R.K. Puram", 28.5660, 77.1767), ("Munirka", 28.5580, 77.1730), ("Hauz Khas", 28.5494, 77.2001),
    ("Green Park", 28.5590, 77.2070), ("Safdarjung Enclave", 28.5640, 77.1950), ("Sarojini Nagar", 28.5770, 77.1990),
    ("Chanakyapuri", 28.5960, 77.1870), ("Lodhi Colony", 28.5850, 77.2210), ("Defence Colony", 28.5740, 77.2310),
    ("Lajpat Nagar", 28.5677, 77.2433), ("South Extension", 28.5680, 77.2200), ("Malviya Nagar", 28.5330, 77.2090),
    ("Saket", 28.5245, 77.2066), ("Jangpura", 28.5830, 77.2420), ("India Gate", 28.6129, 77.2295),
    ("Rajendra Place", 28.6420, 77.1780), ("Paharganj", 28.6440, 77.2130), ("Jhandewalan", 28.6440, 77.2010),
    ("Pusa", 28.6400, 77.1600), ("Inderpuri", 28.6300, 77.1500), ("Subroto Park", 28.5850, 77.1500),
    ("Mehrauli", 28.5244, 77.1855), ("Chandni Chowk", 28.6506, 77.2303), ("Greater Kailash", 28.5482, 77.2380),
    ("Nehru Place", 28.5491, 77.2533), ("Kalkaji", 28.5490, 77.2590),
]


def _km(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def place_name(lat, lon) -> str:
    """'near Karol Bagh' style label; falls back to coordinates outside the known list."""
    if lat is None or lon is None or (isinstance(lat, float) and math.isnan(lat)):
        return "an unknown place"
    name, d = min(((n, _km(lat, lon, a, b)) for n, a, b in LOCALITIES), key=lambda x: x[1])
    return f"near {name}" if d <= 4.0 else f"around {lat:.3f}, {lon:.3f}"


def when(ts) -> str:
    t = pd.Timestamp(ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t
    return t.tz_convert(TZ).strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


def _num(x) -> Optional[float]:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


# ===================================================================== person: status, what's off, actions
METRIC_TEXT = {
    "hr": ("heart rate", "beats a minute"),
    "lnhrv": ("heart rate variability (HRV)", "ms"),
    "spo2": ("blood oxygen", "%"),
}
MEANING = {
    ("hr", "higher"): "Your heart was working a little harder than it usually does at this time. Common everyday causes: a late "
                      "meal or drink, caffeine, stress, a warm room, or your body fighting off a cold.",
    ("hr", "lower"): "Your heart was beating more slowly than usual. On its own this is rarely a concern, especially if you feel fine.",
    ("lnhrv", "lower"): "HRV is the natural tiny variation between heartbeats; it tends to dip when you're tired, stressed or run down.",
    ("lnhrv", "higher"): "HRV was higher than usual, which is generally a good sign.",
    ("spo2", "lower"): "Watches often read oxygen a little low when they slip or your hands are cold, so it's worth re-checking.",
    ("spo2", "higher"): "Blood oxygen was higher than usual, which is fine.",
}
STATE_WORD = {"sleep": "while you slept", "rest": "while you were resting", "light": "during light activity",
              "vigorous": "while you exercised", "recovery": "after exercise"}


def _main_state(detail: Dict) -> str:
    mix = detail.get("state_mix") or {}
    return STATE_WORD.get(max(mix, key=mix.get), "") if mix else ""


def duration_words(minutes) -> str:
    m = int(_num(minutes) or 0)
    if m < 60:
        return f"{m} minutes"
    h = m / 60
    return f"about {h:.0f} hour{'s' if round(h) != 1 else ''}" if h >= 1.5 else "about an hour"


def whats_off(detail: Dict) -> List[Dict]:
    """The signals that were clearly away from the person's usual during an alert, strongest first, in everyday words."""
    out = []
    state = _main_state(detail)
    for key, m in (detail.get("metrics") or {}).items():
        if key not in METRIC_TEXT or not m:
            continue
        obs, exp, z = _num(m.get("observed")), _num(m.get("expected")), _num(m.get("z_raw"))
        if obs is None or exp is None or z is None or z < 2:
            continue
        name, unit = METRIC_TEXT[key]
        direction = "higher" if obs >= exp else "lower"
        diff = abs(obs - exp)
        amount = "much" if z >= 6 else "noticeably" if z >= 4 else "a bit"
        fmt = (lambda v: f"{v:.1f}") if key == "spo2" else (lambda v: f"{v:.0f}")
        if key == "hr":
            gap = (f"about {fmt(diff)} extra beats every minute" if direction == "higher"
                   else f"about {fmt(diff)} fewer beats every minute")
        elif key == "spo2":
            gap = f"{fmt(diff)} points {direction}"
        else:
            gap = f"{fmt(diff)} {unit} {direction}"
        text = (f"Your {name} was {fmt(obs)} {unit}{' ' + state if state else ''}. You're usually around {fmt(exp)}, "
                f"so it was {amount} {direction} than normal for you ({gap}). {MEANING[(key, direction)]}")
        short = {"hr": f"heart rate ~{fmt(diff)} beats/min {direction}", "spo2": f"oxygen {fmt(diff)} points {direction}",
                 "lnhrv": f"HRV {fmt(diff)} ms {direction}"}[key]
        out.append({"metric": key, "name": name, "z": z, "direction": direction, "text": text, "short": short})
    return sorted(out, key=lambda x: -x["z"])


def friendly_headline(detail: Dict) -> str:
    off = whats_off(detail)
    names = [o["name"] for o in off][:2]
    what = " and ".join(names) if names else "readings"
    state = _main_state(detail)
    return (f"Your {what} {'were' if len(names) > 1 or not names else 'was'} different from your usual for "
            f"{duration_words(detail.get('duration_min'))}{' ' + state if state else ''}.")


def chart_note(n: int, detail: Dict, metric: str) -> str:
    """A short callout for one alert on one chart, e.g. '1 · heart rate ~8 beats/min higher<br>while you slept'."""
    off = {o["metric"]: o for o in whats_off(detail)}
    state = _main_state(detail)
    if metric in off:
        body = off[metric]["short"]
    elif metric == "score":
        body = f"stayed above the line for {duration_words(detail.get('duration_min'))}"
    else:
        return ""
    return f"<b>{n}</b> · {body}" + (f"<br>{state}" if state else "")


def likely_reasons(detail: Dict) -> List[str]:
    env = detail.get("env") or {}
    pm, temp = _num(env.get("pm25")), _num(env.get("ambient_temp"))
    ctx = _num(detail.get("ctx_fraction")) or 0.0
    out = []
    if pm is not None and pm >= PM25_VERY_POOR:
        out.append(f"The air was very polluted at the time (PM2.5 about {pm:.0f}), which can put extra load on the body.")
    elif pm is not None and pm >= PM25_POOR:
        out.append(f"The air quality was poor at the time (PM2.5 about {pm:.0f}).")
    if temp is not None and temp >= HOT:
        out.append(f"It was hot (about {temp:.0f}°C). Heat alone makes the heart beat a little faster.")
    mix = detail.get("state_mix") or {}
    if mix:
        state = max(mix, key=mix.get)
        wording = {"sleep": "It happened while you slept, when readings are usually at their calmest, so even small changes stand out.",
                   "rest": "It happened while you were resting, so exercise doesn't explain it.",
                   "light": "It happened during light activity.", "vigorous": "It happened during exercise.",
                   "recovery": "It happened while you were recovering after exercise."}
        if state in wording:
            out.append(wording[state])
    if detail.get("kind") == "context_associated_shift" or ctx >= 0.5:
        out.append(f"About {ctx:.0%} of the change is explained by heat or air, so it's most likely just your body reacting to the weather.")
    elif ctx < 0.25:
        out.append("The weather and air don't explain it, so it's more likely something everyday: a short night, stress, a late meal "
                   "or drink, being a bit dehydrated, or the watch sitting loosely.")
    return out


def _act(icon, title, text):
    return {"icon": icon, "title": title, "text": text}


def actions_for(tier: str, guardrail: bool = False, metrics: Sequence[str] = (), env: Optional[Dict] = None) -> List[Dict]:
    """Suggested next steps, most important first. Never more than five."""
    env = env or {}
    pm, temp = _num(env.get("pm25")), _num(env.get("ambient_temp"))
    out: List[Dict] = []
    if guardrail or tier == "HIGH":
        out.append(_act("🩺", "Consider a quick check with a doctor",
                        "This change was bigger and lasted longer than usual. It may well be nothing, but if it happens again or "
                        "you don't feel quite right, a check-up is sensible. If you ever feel breathless, faint or have chest pain, "
                        "get help straight away (112)."))
    elif tier == "ELEVATED":
        out.append(_act("🛋️", "Take it easy today",
                        "Choose lighter activity, drink some water and aim for a good sleep tonight. If it keeps happening or you feel unwell, "
                        "mention it to a doctor."))
    elif tier == "WATCH":
        out.append(_act("👀", "Keep an eye on it",
                        "One unusual stretch is usually nothing to worry about. Rest well and see whether it shows up again."))
    if "spo2" in metrics:
        out.append(_act("🫁", "Re-check your blood oxygen",
                        f"Sit still for a minute, warm your hands and make sure the watch is snug. If it keeps reading below "
                        f"{SPO2_LOW:.0f}%, mention it to a doctor."))
    if "hr" in metrics:
        out.append(_act("💧", "Hydrate and slow down",
                        "Drink water, cut back on caffeine and alcohol today, and take a few minutes of slow breathing."))
    if "lnhrv" in metrics:
        out.append(_act("😴", "Prioritise recovery",
                        "Aim for a full night's sleep at your usual bedtime and keep exercise light until it recovers."))
    if pm is not None and pm >= PM25_POOR:
        out.append(_act("😷", "Protect yourself from the air",
                        "Limit time outdoors when the air is bad, wear an N95 mask outside, and use a purifier or keep windows shut."))
    if temp is not None and temp >= HOT:
        out.append(_act("🌡️", "Stay cool", "Avoid the midday sun, stay in shade or air-conditioning, and drink regularly."))
    if tier in ("NONE", "INFO") and not out:
        out += [_act("✅", "Keep your habits", "Your readings are in line with your own usual. Keep doing what you are doing."),
                _act("🚶", "Stay active", "Regular walks and movement keep your baseline healthy."),
                _act("🛏️", "Keep a regular sleep schedule", "Going to bed and waking at similar times helps your heart recover.")]
    seen, uniq = set(), []
    for a in out:
        if a["title"] not in seen:
            seen.add(a["title"])
            uniq.append(a)
    return uniq[:5]


def person_status(alerts: pd.DataFrame) -> Dict:
    """Overall verdict for a period from its alerts (columns: tier, kind, start, headline)."""
    if alerts is None or alerts.empty:
        return {"tier": "NONE", "title": "Everything looks normal",
                "text": "Your heart rate, HRV and blood oxygen stayed close to your own usual levels in this period. "
                        "Nothing unusual lasted long enough to raise an alert."}
    act = alerts[alerts["tier"] != "INFO"]
    if act.empty:
        n = len(alerts)
        return {"tier": "INFO", "title": "Small changes, explained by your surroundings",
                "text": f"Your readings shifted {n} time{'s' if n != 1 else ''}, but heat or poor air explains most of it. "
                        "This is how bodies normally react to the environment, not a sign that something is wrong with you."}
    worst = act.loc[act["tier"].map(TIER_RANK).idxmax()]
    n = len(act)
    tier = worst["tier"]
    title = {"WATCH": "Mostly normal, with one small change", "ELEVATED": "Mostly normal, but your body seemed a bit stressed",
             "HIGH": "Mostly normal, with one change worth checking"}[tier]
    if n > 1:
        title = title.replace("one small change", "a few small changes").replace("one change", "some changes")
    return {"tier": tier, "title": title,
            "text": f"We found {n} stretch{'es' if n != 1 else ''} of time when your readings were different from your usual pattern "
                    f"(the biggest on {when(worst['start'])}). Changes like this are common and often have everyday causes. "
                    f"Below you'll see what changed, where you were, and a few simple things you can do."}


# ===================================================================== chart narratives
def _share(mask) -> float:
    return float(np.mean(mask)) if len(mask) else 0.0


def hr_story(d: pd.DataFrame) -> str:
    hr = d["hr"].dropna() if "hr" in d else pd.Series(dtype=float)
    if hr.empty:
        return "No heart-rate readings in this period."
    s = f"Your heart rate averaged {hr.mean():.0f} bpm (from {hr.min():.0f} to {hr.max():.0f})."
    if {"exp_hr", "sig_hr"} <= set(d.columns) and d["sig_hr"].notna().any():
        dd = d.dropna(subset=["hr", "exp_hr", "sig_hr"])
        inside = _share((dd["hr"] - dd["exp_hr"]).abs() <= 3 * dd["sig_hr"])
        s += f" It stayed inside your normal range {inside:.0%} of the time."
        gap = dd["hr"] - dd["exp_hr"]
        if len(gap) and gap.max() > 0:
            i = gap.idxmax()
            s += f" The biggest jump was {gap.max():.0f} bpm above your usual on {when(dd.loc[i, 't'])}."
    elif "exp_hr" in d and d["exp_hr"].notna().any():
        gap = (d["hr"] - d["exp_hr"]).dropna()
        s += f" On average it was {gap.mean():+.0f} bpm compared with what we expect for you."
    return s


def hrv_story(d: pd.DataFrame) -> str:
    v = d["hrv"].dropna() if "hrv" in d else pd.Series(dtype=float)
    if v.empty:
        return "No HRV readings in this period."
    s = f"HRV averaged {v.mean():.0f} ms. Higher is generally better: it means your body is relaxed and recovering."
    if "exp_hrv" in d and d["exp_hrv"].notna().any():
        ratio = (d["hrv"] / d["exp_hrv"]).dropna()
        low = _share(ratio < 0.75)
        s += (f" It was well below your usual ({low:.0%} of the time), which often follows stress, poor sleep or illness."
              if low > 0.1 else " It was mostly close to your usual.")
    return s


def spo2_story(d: pd.DataFrame) -> str:
    v = d["spo2"].dropna() if "spo2" in d else pd.Series(dtype=float)
    if v.empty:
        return "No blood-oxygen readings in this period."
    low = v < SPO2_LOW
    s = f"Blood oxygen was typically {v.median():.1f}% (healthy readings are usually 95–100%). The lowest reading was {v.min():.1f}%."
    if low.any():
        s += (f" It was below {SPO2_LOW:.0f}% for about {int(low.sum()) * 5} minutes in total"
              f"{', starting ' + when(d.loc[low[low].index[0], 't']) if 't' in d else ''}. Single low readings are often sensor noise; "
              "long stretches are worth discussing with a doctor.")
    return s


def score_story(d: pd.DataFrame) -> str:
    v = d["S"].dropna() if "S" in d else pd.Series(dtype=float)
    if v.empty:
        return "No deviation scores yet: the first 5 days calibrate your personal baseline."
    hi = _share(v >= FLAG_SCORE)
    calm = _share(v < 2)
    return (f"{calm:.0%} of the time the score sat in the green zone (normal for you). "
            f"{hi:.0%} of the time it crossed the red line, which only becomes an alert when it stays there for a while.")


def env_story(d: pd.DataFrame) -> str:
    parts = []
    if "temp" in d and d["temp"].notna().any():
        parts.append(f"Temperature ranged from {d['temp'].min():.0f}°C to {d['temp'].max():.0f}°C.")
    if "pm25" in d and d["pm25"].notna().any():
        poor = _share(d["pm25"].dropna() >= PM25_POOR)
        parts.append(f"PM2.5 air pollution averaged {d['pm25'].mean():.0f} µg/m³ and was at a poor level or worse {poor:.0%} of the time.")
        if poor > 0.3:
            parts.append("That is a lot of exposure: on bad-air days heart rate tends to rise and HRV to drop slightly, "
                         "which Envital+ accounts for before alerting.")
    return " ".join(parts) or "No environment readings in this period."


# ===================================================================== regions
def region_story(p: Dict, place: str) -> str:
    r, c = p.get("region") or {}, p.get("city") or {}
    parts = []
    fs, cfs = r.get("flagged_share"), c.get("flagged_share")
    if fs is not None and cfs is not None:
        if cfs > 0 and fs >= 1.5 * cfs and fs > 0.01:
            parts.append(f"Readings taken {place} were unusual {fs:.1%} of the time, about {fs / cfs:.1f}× the city average ({cfs:.1%}).")
        elif fs <= 0.5 * cfs or fs < 0.005:
            parts.append(f"Readings taken {place} were rarely unusual ({fs:.1%} of the time, city average {cfs:.1%}).")
        else:
            parts.append(f"Readings taken {place} were unusual {fs:.1%} of the time, close to the city average ({cfs:.1%}).")
    pm, cpm = r.get("avg_pm25"), c.get("avg_pm25")
    if pm is not None and cpm:
        rel = "higher than" if pm > cpm * 1.1 else "lower than" if pm < cpm * 0.9 else "about the same as"
        parts.append(f"Air pollution here averaged {pm:.0f} µg/m³ PM2.5, {rel} the city ({cpm:.0f}).")
    t, ct = r.get("avg_temp"), c.get("avg_temp")
    if t is not None and ct is not None:
        parts.append(f"It averaged {t:.0f}°C ({t - ct:+.1f}°C vs the city).")
    hours = [h for h in p.get("hourly", []) if h.get("windows") and (h.get("flagged_share") or 0) > 0]
    if hours:
        peak = max(hours, key=lambda h: h["flagged_share"])
        parts.append(f"Unusual readings here peaked around {peak['hour']:02d}:00.")
    n = r.get("users") or 0
    parts.append(f"Estimate based on {r.get('windows', 0):,} readings from {n} {'person' if n == 1 else 'people'}"
                 + (", so treat it as rough." if n < 3 else "."))
    return " ".join(parts)


# ===================================================================== recovery
REC_LABELS = {"hrv": "Sleep HRV", "rhr": "Sleeping heart rate", "sleep": "Sleep duration", "spo2": "Sleeping SpO₂"}
REC_UNITS = {"hrv": "ms", "rhr": "bpm", "sleep": "min", "spo2": "%"}


def recovery_band(score: Optional[float]) -> str:
    if score is None:
        return "unknown"
    return "low" if score < 35 else "high" if score > 65 else "typical"


def recovery_contributions(components: Dict, score: float) -> List[Dict]:
    """Split (score - 50) fairly across the components (Shapley values of the score formula), so they sum to it.

    score = 100 * Phi(Z / SCALE) with Z = sum(weight * z) / sum(weight); each component's points are its average
    marginal effect over all orders of adding the components."""
    from itertools import combinations

    used = {k: v for k, v in (components or {}).items() if v and v.get("z_favourable") is not None}
    keys = list(used)
    wsum = sum(v["weight"] for v in used.values()) or 1.0
    c = {k: used[k]["weight"] * used[k]["z_favourable"] / wsum for k in keys}
    scale = math.sqrt(sum(w ** 2 for w in (0.40, 0.30, 0.20, 0.10)))

    def v(sub) -> float:
        return 100 * 0.5 * (1 + math.erf(sum(c[k] for k in sub) / scale / math.sqrt(2))) - 50

    n = len(keys)
    shap = {k: 0.0 for k in keys}
    for k in keys:
        rest = [x for x in keys if x != k]
        for size in range(n):
            wt = math.factorial(size) * math.factorial(n - size - 1) / math.factorial(n)
            for sub in combinations(rest, size):
                shap[k] += wt * (v(sub + (k,)) - v(sub))
    model = v(tuple(keys))
    delta = (score if score is not None else 50.0) - 50.0
    out = []
    for k, v_ in used.items():
        # tiny rescale absorbs rounding of the stored score
        pts = shap[k] * (delta / model) if abs(model) > 1e-6 else 0.0
        out.append({"key": k, "label": REC_LABELS.get(k, k), "points": round(float(pts), 1), "value": v_.get("value"),
                    "usual": v_.get("usual"), "z": v_["z_favourable"], "weight": v_["weight"], "unit": REC_UNITS.get(k, "")})
    return out


def _fmt_val(k, v):
    if v is None:
        return "–"
    if k == "sleep":
        return f"{int(v) // 60}h {int(v) % 60:02d}m"
    return f"{v:.1f}" if k == "spo2" else f"{v:.0f}"


def component_sentence(c: Dict) -> str:
    k = c["key"]
    val, usual = _fmt_val(k, c["value"]), _fmt_val(k, c["usual"])
    unit = "" if k == "sleep" else f" {c['unit']}"
    pts = c.get("points", 0.0)
    if abs(pts) < 3:
        verdict = "about the same as usual"
    elif pts > 0:
        verdict = "better than usual"
    else:
        verdict = "worse than usual"
    return f"{c['label']}: {val}{unit} vs your usual {usual}{unit}, {verdict}."


def recovery_story(score: Optional[float], contribs: List[Dict]) -> str:
    band = recovery_band(score)
    if band == "unknown":
        return "Not enough nights yet to score recovery."
    opener = {"low": "Your body recovered less than usual last night.",
              "typical": "Your body recovered about as well as it usually does.",
              "high": "Your body recovered better than usual last night."}[band]
    if not contribs:
        return opener
    helped = [c for c in contribs if c["points"] >= 1]
    hurt = [c for c in contribs if c["points"] <= -1]
    s = opener
    if hurt:
        s += " Pulling it down: " + ", ".join(f"{c['label'].lower()} ({c['points']:+.0f})" for c in sorted(hurt, key=lambda c: c["points"])) + "."
    if helped:
        s += " Helping: " + ", ".join(f"{c['label'].lower()} ({c['points']:+.0f})" for c in sorted(helped, key=lambda c: -c["points"])) + "."
    return s


def recovery_tips(contribs: List[Dict], score: Optional[float]) -> List[Dict]:
    tips = []
    bad = {c["key"] for c in contribs if c["z"] <= -0.75}
    if "sleep" in bad:
        tips.append(_act("🛏️", "Get to bed a little earlier", "You slept less than usual. Try to keep tonight's bedtime regular and screens off 30 minutes before."))
    if "hrv" in bad:
        tips.append(_act("🧘", "Go easy on your body today", "Low sleep HRV means your nervous system is still stressed. Choose a walk or yoga over a hard workout."))
    if "rhr" in bad:
        tips.append(_act("💧", "Hydrate, skip late alcohol and heavy meals", "A higher sleeping heart rate often follows dehydration, alcohol, late meals or a coming illness."))
    if "spo2" in bad:
        tips.append(_act("🫁", "Watch your night-time oxygen", f"If sleeping SpO₂ is often below {SPO2_LOW:.0f}% or you snore heavily and wake tired, mention it to a doctor."))
    if score is not None and score < 20:
        tips.append(_act("🩺", "If you also feel unwell, rest and check in with a doctor", "Several nights like this in a row can be an early sign of illness."))
    if not tips:
        tips.append(_act("✅", "Keep it up", "Your sleep signals are at or above your usual. Keep your routine steady."))
    return tips
