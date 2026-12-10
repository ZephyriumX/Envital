import numpy as np
import pandas as pd

from envital_core import Config
from envital_core.alerts import build_alerts, find_episodes, severity_tier


def eps(flags, valid=None, n=4, m=6, close=4, gap=18):
    f = np.array(flags, dtype=bool)
    v = np.ones(len(f), dtype=bool) if valid is None else np.array(valid, dtype=bool)
    return find_episodes(f, v, n, m, close, gap)


def test_isolated_readings_never_alert():
    assert eps([0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 0, 0]) == []
    assert eps([1, 1, 1, 0, 0, 0, 0, 0]) == []          # 3 in a row is still below N=4


def test_n_of_m_opens_alert_and_start_is_first_flag():
    e = eps([0, 0, 1, 1, 0, 1, 1, 0, 0, 0, 0, 0])
    assert len(e) == 1
    start, end, opened = e[0]
    assert start == 2 and end == 6 and opened == 6


def test_hysteresis_keeps_alert_through_short_dip():
    e = eps([1, 1, 1, 1, 0, 0, 1, 1, 0, 0, 0, 0, 0])
    assert len(e) == 1 and e[0][1] == 7


def test_missing_windows_do_not_count_as_evidence():
    flags = [1, 1, 0, 0, 1, 1]
    valid = [1, 1, 0, 0, 1, 1]
    assert len(eps(flags, valid)) == 1                    # 4 flagged out of last 4 *valid* windows


def test_long_data_gap_closes_alert():
    flags = [1, 1, 1, 1] + [0] * 25 + [1, 1, 1, 1]
    valid = [1, 1, 1, 1] + [0] * 25 + [1, 1, 1, 1]
    assert len(eps(flags, valid, gap=18)) == 2


def test_severity_tiers():
    cfg = Config()
    assert severity_tier(5, 3.8, 0, 97, cfg) == "WATCH"
    assert severity_tier(9, 4.2, 0, 97, cfg) == "ELEVATED"
    assert severity_tier(13, 5.2, 0, 97, cfg) == "HIGH"
    assert severity_tier(6, 8.0, 0, 97, cfg) == "HIGH"
    assert severity_tier(4, 3.6, 3, 86, cfg) == "HIGH"       # sustained very low SpO2 guardrail
    assert severity_tier(4, 3.6, 2, 86, cfg) == "WATCH"      # not sustained long enough


def test_tiers_are_monotonic_in_duration_and_strength():
    cfg = Config()
    order = {"WATCH": 0, "ELEVATED": 1, "HIGH": 2}
    for s in (3.6, 4.5, 6.0, 8.0):
        prev = -1
        for n in range(4, 30):
            t = order[severity_tier(n, s, 0, 97, cfg)]
            assert t >= prev
            prev = t


def test_build_alerts_info_when_context_explains(result):
    a = result.alerts
    info = a[a["kind"] == "context_associated_shift"]
    assert (info["tier"] == "INFO").all()
    if len(info):
        assert info["ctx_fraction"].mean() > 0.15
