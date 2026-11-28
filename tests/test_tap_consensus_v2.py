"""Phase 10 A2-v2 (post hoc): card rule, photo check and ship rule."""

from src.mobile import tap_consensus_v2 as v2

THREE = {"t1": 1.9, "t2": 4.9}
THR = {"low_max": 0.05, "medium_max": 0.20}


def _rec(auto_d: float, sevs: list[float], spread: float = 0.5) -> dict:
    tap = lambda s: {"single": {"severity": s, "spread": spread}, "consensus": {"severity": s, "spread": spread, "disagreement": 0.9}}
    return {"failed": [], "auto": {"single": {"severity": sevs[0]}, "consensus": {"severity": sevs[0], "disagreement": auto_d}},
            "users": [tap(s) for s in sevs]}


def test_card_photo_flag_caps_at_provisional():
    assert v2.card(0.02, 0.5, False, THREE, THR) == "monitor"
    assert v2.card(0.02, 0.5, True, THREE, THR) == "scan_more_leaves"
    assert v2.card(0.02, 6.0, True, THREE, THR) == "contact_kvk_unreliable"
    assert v2.card(None, 0.5, False, THREE, THR) == "contact_kvk_unreliable"


def test_per_tap_disagreement_is_ignored():
    m = v2.image_metrics(_rec(0.0, [0.02] * 5), "consensus", 0.1, THREE, THR, 3.64)
    assert m["card_change"] == 0.0 and m["flagged"] == 0.0 and set(m["cards"]) == {"monitor"}


def test_photo_flag_same_for_all_taps():
    m = v2.image_metrics(_rec(0.5, [0.02, 0.03, 0.025, 0.022, 0.028]), "consensus", 0.1, THREE, THR, 3.64)
    assert m["flagged"] == 1.0 and set(m["cards"]) == {"scan_more_leaves"} and m["card_change"] == 0.0


def test_ship_rule():
    b = {"card_change": 0.12, "wrong_side_per_100": 1.0}
    assert v2.ship({"before": b, "after": {"card_change": 0.10, "wrong_side_per_100": 1.0}})
    assert not v2.ship({"before": b, "after": {"card_change": 0.12, "wrong_side_per_100": 0.5}})
    assert not v2.ship({"before": b, "after": {"card_change": 0.05, "wrong_side_per_100": 1.1}})
