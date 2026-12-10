"""Generate the demo snapshot used by the dashboard (data/demo/).  Deterministic for a given seed."""
import argparse, sys, time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from envital_core import Config, __version__
from envital_core.demo_io import save_snapshot
from envital_core.pipeline import run_pipeline
from envital_core.simulator import generate_dataset

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=6)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="data/demo")
    a = ap.parse_args()
    t = time.time()
    raw, ev, _ = generate_dataset(a.users, a.days, seed=a.seed)
    cfg = Config()
    res = run_pipeline(raw, cfg)
    meta = {"users": a.users, "days": a.days, "seed": a.seed, "version": __version__, "data": "synthetic (labelled simulator)",
            "generated_at": datetime.now(timezone.utc).isoformat(), "config": cfg.to_dict(), "baseline_days": cfg.baseline_days}
    save_snapshot(a.out, res, ev, meta)
    print(f"saved demo snapshot to {a.out} in {time.time()-t:.1f}s: {len(res.windows)} windows, {len(res.alerts)} alerts")

if __name__ == "__main__":
    main()
