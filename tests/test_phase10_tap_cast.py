"""Phase 10 A2 (tap consensus) and B (colour cast, field records) pure helpers."""
import numpy as np

from src.mobile import tap_consensus as tc
from src.mobile import tap_jitter as tj
from src.mobile.field_records import bangladesh_split
from src.uncertainty import colour_cast as cc

THR = {"low_max": 0.05, "medium_max": 0.20}
THREE = {"t1": 1.9, "t2": 4.9}


def test_user_taps_deterministic_and_within_radius():
    a = tj.user_taps((100, 200), (400, 600), "img.jpg")
    assert a == tj.user_taps((100, 200), (400, 600), "img.jpg") and len(a) == tj.N_USER
    assert all(np.hypot(x - 100, y - 200) <= tj.USER_RADIUS * 400 + 1 for x, y in a)


def test_majority_and_disagreement():
    m = np.zeros((4, 4), bool); m[:2] = True
    other = np.zeros((4, 4), bool); other[2:] = True
    vote = tj.majority([m, m, m, other, other])
    assert (vote == m).all()
    assert tj.disagreement([m] * 5, m) == 0.0 and 0 < tj.disagreement([m, m, m, other, other], vote) <= 1


def test_fit_d1_and_card_rule():
    d = np.array([0.0, 0.1, 0.2, 0.3]); u = np.array([0, 0, 1, 1.0])
    assert tc.fit_d1(d, u, 0.5) == 0.0 and tc.fit_d1(d, np.zeros(4), 0.2) == float("inf")
    tap = {"d1": 0.15, "d2": 0.4}
    assert tc.card(30.0, 1.0, 0.0, THREE, tap, THR) == "contact_kvk"
    assert tc.card(30.0, 1.0, 0.2, THREE, tap, THR) == "scan_more_leaves"
    assert tc.card(30.0, 1.0, 0.5, THREE, tap, THR) == "tap_middle"
    assert tc.card(30.0, 1.0, 0.5, THREE, None, THR) == "contact_kvk"
    assert tc.card(1.0, 6.0, 0.0, THREE, tap, THR) == "contact_kvk_unreliable"


def test_cast_features_shift_with_warm_cast():
    rng = np.random.default_rng(0)
    img = rng.integers(40, 200, (64, 64, 3)).astype(np.uint8)
    warm = np.clip(img * np.array([1.3, 1.0, 0.7]), 0, 255).astype(np.uint8)
    f0, f1 = cc.features(img), cc.features(warm)
    assert set(f0) == set(cc.NAMES)
    assert f1["mean_rg"] > f0["mean_rg"] and f1["mean_bg"] < f0["mean_bg"]


def test_cast_probability_matches_sklearn():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(80, len(cc.NAMES))); y = (x[:, 0] > 0).astype(int)
    model, oof = cc.fit(x, y, np.arange(80) % 10, folds=2)
    w = cc.export(model)
    f = dict(zip(cc.NAMES, x[3]))
    assert abs(cc.probability(f, w) - model.predict_proba(x[3:4])[0, 1]) < 1e-9 and oof.shape == (80,)


def test_bangladesh_split_keeps_near_duplicates_together():
    names = [f"p{i}.jpg" for i in range(50)]
    s = bangladesh_split(names, [[3, 17, 40]])
    assert s["p3.jpg"] == s["p17.jpg"] == s["p40.jpg"]
    assert s == bangladesh_split(names, [[3, 17, 40]]) and set(s.values()) <= {"train", "val", "test"}


def test_stage_a_threshold_and_probability():
    from src.uncertainty import stage_a as sa

    p = np.linspace(0.01, 1.0, 100)
    t = sa.threshold_keep(p, 0.95)
    assert (p > t).mean() >= 0.95 and (p > t + 0.011).mean() < 0.95
    rng = np.random.default_rng(0)
    x = rng.normal(size=(60, len(sa.FEATURES) + 3)); y = (x[:, 0] > 0).astype(int)
    model, c = sa.fit_model(x, y, np.arange(60) % 6)
    w = sa.export(model, c)
    assert abs(sa.probability(x[0], w) - model.predict_proba(x[:1])[0, 1]) < 1e-9


def test_stage_a_vector_has_group_one_hot():
    from src.uncertainty import stage_a as sa

    feats = {f: 0.5 for f in sa.FEATURES}
    v = sa.vector(feats, "mildew")
    assert v.shape == (len(sa.FEATURES) + 3,) and v[-3:].tolist() == [0.0, 0.0, 1.0]
