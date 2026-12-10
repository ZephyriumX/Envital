import numpy as np
import pandas as pd

from envital_core import Config
from envital_core.baseline import ContextModel, PersonalBaseline
from envital_core.preprocess import make_windows
from envital_core.simulator import drop_truth


def _hist(sim):
    raw, _ = sim
    w = make_windows(drop_truth(raw[raw["user_id"] == "user_1"]), Config())
    return w[w["day_index"] < 5]


def test_baseline_medians_are_physiological_and_state_ordered(sim):
    b = PersonalBaseline(Config()).fit(_hist(sim))
    st = b.tables["hr"]["state"]["med"]
    assert st["sleep"] < st["rest"] < st["light"] < st["vigorous"]
    assert (b.tables["hr"]["state"]["sig"] >= Config().sigma_floor["hr"]).all()


def test_expected_has_no_nans(sim):
    h = _hist(sim)
    b = PersonalBaseline(Config()).fit(h)
    e = b.expected(h)
    assert e.notna().all().all()


def test_context_coefficients_are_sign_constrained_and_bounded(sim):
    cfg = Config()
    h = _hist(sim)
    b = PersonalBaseline(cfg).fit(h)
    c = ContextModel(cfg).fit(h, b)
    for m, coefs in c.coef.items():
        for k, v in coefs.items():
            assert v >= 0
            assert v <= cfg.context_max_coef_mult * cfg.context_priors[m][k] + 0.03


def test_context_falls_back_to_priors_with_little_data(sim):
    cfg = Config()
    h = _hist(sim).head(50)
    b = PersonalBaseline(cfg).fit(h)
    c = ContextModel(cfg).fit(h, b)
    assert c.coef["hr"] == cfg.context_priors["hr"] and not any(c.fitted.values())
