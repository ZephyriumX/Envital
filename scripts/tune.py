"""Threshold tuning on *dev* seeds only (never on the test seeds used in the report).

Objective (documented in docs/EVALUATION.md):  event_recall - 0.3 * false_alerts_per_user_day
"""
import itertools, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from envital_core.config import Config
from envital_core.evaluate import make_datasets, evaluate_config

DEV_SEEDS = [0, 1, 2]

def main(out="docs/tuning_log.csv", n_users=4, days=14):
    ds = make_datasets(DEV_SEEDS, n_users=n_users, days=days)
    rows, cache = [], {}
    grid = itertools.product([2.5, 3.0, 3.5, 4.0], [(3, 5), (4, 6), (5, 8)])
    for thr, (n, m) in grid:
        cfg = Config(detector="stat", flag_threshold=thr, persist_n=n, persist_m=m)
        t = time.time()
        a = evaluate_config(ds, cfg, "pipeline", cache)
        score = a["event_recall"] - 0.3 * a["false_alerts_per_user_day"]
        rows.append(dict(flag_threshold=thr, persist=f"{n}of{m}", event_recall=round(a["event_recall"], 3),
                         false_per_user_day=round(a["false_alerts_per_user_day"], 3),
                         median_latency_min=a["median_latency_min"], window_f1=round(a["window_f1"], 3),
                         objective=round(score, 3), secs=round(time.time() - t, 1)))
        print(rows[-1], flush=True)
    df = pd.DataFrame(rows).sort_values("objective", ascending=False)
    df.to_csv(out, index=False)
    print(df.head(5).to_string())

if __name__ == "__main__":
    main()
