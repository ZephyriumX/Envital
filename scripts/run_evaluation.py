"""Held-out evaluation on synthetic test seeds (never used for tuning).

Writes docs/results/{ablation.csv, per_type.csv, robustness.csv, association_check.csv, summary.json, SUMMARY.md}.
All numbers are produced by this script; none are typed by hand.
"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
from envital_core import Config
from envital_core.evaluate import ablation_table, evaluate_config, make_datasets
from envital_core.pipeline import run_pipeline
from envital_core.simulator import generate_dataset

TEST_SEEDS = [100, 101, 102, 103, 104]
N_USERS, DAYS = 6, 14
OUT = Path("docs/results")

def main(quick=False):
    OUT.mkdir(parents=True, exist_ok=True)
    seeds = TEST_SEEDS[:2] if quick else TEST_SEEDS
    t0 = time.time()
    cfg = Config()
    ds = make_datasets(seeds, N_USERS, DAYS)
    cache = {}
    print("ablation...", flush=True)
    tab = ablation_table(ds, cfg, cache)
    tab.to_csv(OUT / "ablation.csv", index=False)
    full = evaluate_config(ds, cfg, "pipeline", cache)
    pt = pd.DataFrame([{"event_type": k, "recall": v[0], "n_events": v[1]} for k, v in full["per_type_recall"].items()])
    pt.to_csv(OUT / "per_type.csv", index=False)
    print(tab.round(3).to_string(), flush=True)

    print("robustness...", flush=True)
    rob = []
    settings = [("default", {}), ("3x sensor artifacts", {"artifact_rate": 9.0}), ("4x wear gaps (missing data)", {"wear_gap_rate": 3.2}),
                ("3x artifacts + 4x gaps", {"artifact_rate": 9.0, "wear_gap_rate": 3.2})]
    for name, kw in settings:
        d2 = make_datasets(seeds[:3], N_USERS, DAYS, **kw)
        for label, c2, mode in [("fixed thresholds", cfg, "naive"), ("full system", cfg, "pipeline")]:
            a = evaluate_config(d2, c2, mode, None)
            rob.append({"setting": name, "system": label, "event_recall": a["event_recall"], "false_alerts/user/day": a["false_alerts_per_user_day"],
                        "window_f1": a["window_f1"], "median_latency_min": a["median_latency_min"]})
        print(rob[-1], flush=True)
    pd.DataFrame(rob).to_csv(OUT / "robustness.csv", index=False)

    print("association check...", flush=True)
    rows = []
    for s in seeds[:3]:
        raw, ev, _ = generate_dataset(N_USERS, DAYS, seed=s)
        res = run_pipeline(raw, cfg, with_association=True, with_recovery=False, seed=s)
        t = res.association["table"]
        t = t[t["lag_min"] == 0].assign(seed=s)
        rows.append(t)
    at = pd.concat(rows)
    planted = {("Temperature (°C)", "Heart rate"): "+", ("Temperature (°C)", "HRV"): "+", ("Temperature (°C)", "SpO₂"): "0",
               ("PM2.5 (µg/m³)", "Heart rate"): "+", ("PM2.5 (µg/m³)", "HRV"): "+", ("PM2.5 (µg/m³)", "SpO₂"): "~0 (tiny +)"}
    chk = (at.groupby(["environment", "metric"]).agg(mean_rho=("spearman_rho", "mean"), seeds_reliable=("reliable", "sum"), seeds=("seed", "nunique")).reset_index())
    chk["planted_adverse_effect"] = [planted[(e, m)] for e, m in zip(chk["environment"], chk["metric"])]
    chk.to_csv(OUT / "association_check.csv", index=False)
    print(chk.round(3).to_string(), flush=True)

    summary = {"test_seeds": seeds, "users_per_seed": N_USERS, "days": DAYS, "baseline_days": cfg.baseline_days,
               "events": int(full["events"]), "full_system": {k: full[k] for k in ["event_recall", "event_recall_ci", "median_latency_min", "alerts_per_user_day",
                    "false_alerts_per_user_day", "window_precision", "window_recall", "window_f1", "true_watch", "true_elevated_plus", "false_watch",
                    "false_elevated_plus", "info_alerts", "false_cause_context", "false_cause_artifact", "false_cause_activity", "false_cause_other"]},
               "config": cfg.to_dict(), "runtime_s": round(time.time() - t0, 1)}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=float))
    print("done in", round(time.time() - t0, 1), "s", flush=True)

if __name__ == "__main__":
    main(quick="--quick" in sys.argv)
