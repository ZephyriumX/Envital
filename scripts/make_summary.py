"""Render docs/results/SUMMARY.md from the CSV/JSON produced by run_evaluation.py (no hand-typed numbers)."""
import json, pandas as pd
from pathlib import Path
R = Path(__file__).resolve().parent.parent / "docs" / "results"
ab = pd.read_csv(R/"ablation.csv"); pt = pd.read_csv(R/"per_type.csv")
rb = pd.read_csv(R/"robustness.csv"); asc = pd.read_csv(R/"association_check.csv")
s = json.load(open(R/"summary.json"))
def md(df):
    cols = list(df.columns); out = ["| "+" | ".join(cols)+" |", "|"+"---|"*len(cols)]
    for _, r in df.iterrows():
        out.append("| "+" | ".join(f"{v:.3f}" if isinstance(v, float) else str(v) for v in r)+" |")
    return "\n".join(out)
a = ab[["variant","event_recall","event_recall_ci_lo","event_recall_ci_hi","median_latency_min","false_alerts/user/day","window_precision","window_recall","window_f1"]]
f = s["full_system"]
txt = f"""# Held-out evaluation (synthetic data - simulator assumptions, NOT clinical performance)

Test seeds {s['test_seeds']}, {s['users_per_seed']} users x {s['days']} days each, {s['events']} injected events.
Thresholds were tuned on separate dev seeds (0-2).

**Full system:** event recall {f['event_recall']:.3f} (95% Wilson CI {f['event_recall_ci'][0]:.3f}-{f['event_recall_ci'][1]:.3f}),
median latency {f['median_latency_min']:.1f} min, false alerts {f['false_alerts_per_user_day']:.3f} per user-day, window F1 {f['window_f1']:.3f}.

## Ablation
{md(a)}

## Recall by event type (full system)
{md(pt)}

## Robustness
{md(rb)}

## Environment-association planted-effect check
{md(asc)}

Association = recovers the sign of effects planted in the simulator; it is not causal evidence.
"""
(R/"SUMMARY.md").write_text(txt)
