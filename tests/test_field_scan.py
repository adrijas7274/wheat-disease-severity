"""Phase 10 Part C (post hoc): field summary, adaptive rule, progression and simulation plumbing."""

import numpy as np

from src.mobile import field_scan as fs

THR = {"low_max": 0.05, "medium_max": 0.20}
CFG = {"min_leaves": 3, "step": 2, "max_leaves": 10, "max_scans": 20, "fixed_sizes": [3, 5], "interval_coverage": 0.8,
       "incidences": [0.5, 1.0], "n_fields": 30}


def leaf(s, h=3.6):
    return {"tier": "reliable", "severity": s, "lo": max(0.0, s - h), "hi": s + h}


def test_order_index():
    assert fs.order_index(3, 0.8) == 1      # best possible coverage for n=3 is 0.75
    assert fs.order_index(10, 0.8) == 3     # P(3 <= B(10) <= 7) = 0.89; k=4 gives 0.66
    assert all(fs.order_index(n, 0.8) >= 1 for n in range(1, 12))


def test_summary_confident_sides():
    low = fs.summary([leaf(0.5), leaf(1.0), leaf(0.2)], THR, 0.8)
    assert low["confident"] and not low["spray"] and low["incidence"] == 1.0
    high = fs.summary([leaf(20), leaf(25), leaf(30)], THR, 0.8)
    assert high["confident"] and high["spray"]
    mixed = fs.summary([leaf(2), leaf(6), leaf(9)], THR, 0.8)
    assert not mixed["confident"]
    healthy = fs.summary([{"tier": "none_found", "severity": 0.0, "lo": 0.0, "hi": 0.0}] * 3, THR, 0.8)
    assert healthy["incidence"] == 0.0 and healthy["median"] == 0.0 and healthy["confident"]


def test_next_step_and_final_action():
    assert fs.next_step(None, CFG) == "scan_more"
    unsure = fs.summary([leaf(2), leaf(6), leaf(9)], THR, 0.8)
    assert fs.next_step(unsure, CFG) == "scan_more"
    assert fs.final_action(unsure, CFG) == "uncertain_contact_kvk"
    assert fs.final_action(fs.summary([leaf(1)], THR, 0.8), CFG) == "gave_up"
    assert fs.final_action(fs.summary([leaf(20)] * 3, THR, 0.8), CFG) == "contact_kvk"


def test_progression():
    a, b = fs.summary([leaf(10)] * 3, THR, 0.8), fs.summary([leaf(16)] * 3, THR, 0.8)
    p = fs.progression(a, b, 3.0)
    assert abs(p["change"] - 6) < 1e-9 and abs(p["per_day"] - 2) < 1e-9
    assert fs.progression(a, b, 0.5) is None
    assert fs.progression(fs.summary([leaf(2), leaf(6), leaf(9)], THR, 0.8), b, 3) is None


def test_weighted_median():
    assert fs.weighted_median(np.array([1.0, 2.0, 3.0]), np.array([1.0, 1.0, 1.0])) == 2.0
    assert fs.weighted_median(np.array([0.0, 10.0]), np.array([0.8, 0.2])) == 0.0


def test_simulation_runs_and_is_seeded():
    rng = np.random.default_rng(0)
    dis = {"wheat leaf rust": [leaf(float(s)) for s in rng.uniform(0, 30, 20)] + [{"tier": "retake", "severity": None, "lo": None, "hi": None}]}
    hea = {"rust": [{"tier": "none_found", "severity": 0.0, "lo": 0.0, "hi": 0.0}] * 10 + [leaf(1.0)] * 5}
    a = fs.run_simulation(dis, hea, CFG, THR, 1)
    b = fs.run_simulation(dis, hea, CFG, THR, 1)
    assert a == b
    r = a["wheat leaf rust|1.0"]
    assert 3 <= r["adaptive"]["leaves"] <= 10 and r["fixed_3"]["leaves"] == 3


def test_app_fixed_scan_rule():
    """Post-test app rule: fixed 5 leaves; contact KVK / scan again in a few days / monitor (placeholders)."""
    h = {"tier": "none_found", "severity": 0.0, "lo": 0.0, "hi": 0.0}
    s = fs.app_summary([leaf(1.0), leaf(7.0), h, leaf(3.0), h])
    assert s == {"n": 5, "diseased": 3, "median": 1.0, "range": [0.0, 7.0]}
    assert fs.app_action(s, THR, 5) == "scan_again"
    assert fs.app_action(fs.app_summary([leaf(1.0)] * 5), THR, 5) == "monitor"
    assert fs.app_action(fs.app_summary([leaf(6.0)] * 3 + [h] * 2), THR, 5) == "contact_kvk"
    assert fs.app_action(fs.app_summary([leaf(20.0)] * 4), THR, 5) == "scan_more"
    assert fs.app_summary([]) is None
    a, b = fs.app_summary([leaf(2.0)] * 5), fs.app_summary([leaf(8.0)] * 5)
    assert fs.app_progression(a, b, 3.0, 5)["per_day"] == 2.0
    assert fs.app_progression(a, b, 0.5, 5) is None
    assert fs.app_progression(fs.app_summary([leaf(2.0)] * 4), b, 3.0, 5) is None
