import numpy as np

from envital_core.recovery import SCALE, WEIGHTS


def test_weights_sum_to_one_and_scale():
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9
    assert abs(SCALE - np.sqrt(sum(w * w for w in WEIGHTS.values()))) < 1e-9


def test_recovery_scores_bounded_and_explained(result):
    r = result.recovery
    assert set(r["status"].unique()) <= {"ok", "calibrating", "insufficient_data"}
    ok = r[r["status"] == "ok"]
    assert len(ok) > 10
    assert ok["score"].between(0, 100).all()
    assert (ok["components"].map(lambda c: any(v is not None for v in c.values()))).all()
    assert ok["label"].isin(["below your usual", "about your usual", "above your usual"]).all()


def test_first_nights_are_calibrating(result):
    r = result.recovery
    first = r.sort_values("night_of").groupby("user_id").head(2)
    assert (first["status"].isin(["calibrating", "insufficient_data"])).all()


def test_association_recovers_planted_direction_and_labels_confounding(result):
    t = result.association["table"]
    t0 = t[t["lag_min"] == 0]
    heat_hr = t0[(t0["environment"].str.startswith("Temp")) & (t0["metric"] == "Heart rate")].iloc[0]
    assert heat_hr["spearman_rho"] > 0 and heat_hr["reliable"]          # simulator plants heat -> higher HR
    assert "Associations only" in result.association["caveat"]
    assert {"rho_ci_lo", "rho_ci_hi", "reliable", "reading"} <= set(t.columns)
