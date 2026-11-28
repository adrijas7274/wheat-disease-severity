"""Phase 10 Part A: three-level output (pure functions only, no data)."""
import numpy as np
import pytest

from src.uncertainty import three_level as tl

CONFIG = {"severity_thresholds": {"low_max": 0.05, "medium_max": 0.2},
          "decision_mapping": {"none": "no_action", "low": "monitor", "medium": "treat", "high": "treat_urgently"}}
FIT = {"t1": 1.0, "t2": 3.0, "half_width": {"reliable": 2.0, "provisional": 5.0}}


def test_fit_t1_largest_threshold_within_target():
    score = np.array([0.0, 0.5, 1.0, 2.0, 3.0])
    unrel = np.array([0, 0, 1, 0, 1])
    # shares: 0, 0, 1/3, 1/4, 2/5 -> <= 0.25 up to score 2.0
    assert tl.fit_t1(score, unrel, 0.25) == 2.0
    assert tl.fit_t1(score, unrel, 0.0) == 0.5
    assert tl.fit_t1(np.array([1.0]), np.array([1]), 0.1) == float("-inf")


def test_fit_t1_keeps_ties_together():
    score = np.array([0.0, 1.0, 1.0])
    unrel = np.array([0, 0, 1])
    # a threshold at 1.0 must include both ties (share 1/3), so with target 0.2 only 0.0 qualifies
    assert tl.fit_t1(score, unrel, 0.2) == 0.0


@pytest.mark.parametrize("score,tier", [(0.0, "reliable"), (1.0, "reliable"), (1.01, "provisional"), (3.0, "provisional"),
                                        (3.01, "unreliable"), (float("nan"), "unreliable")])
def test_tier_of(score, tier):
    assert tl.tier_of(score, 1.0, 3.0) == tier


def test_new_output_actions_and_ranges():
    assert tl.new_output(True, 0.0, 10.0, FIT, CONFIG) == {"tier": "retake", "action": "retake_natural_light", "range": None}
    assert tl.new_output(False, 0.5, 3.0, FIT, CONFIG) == {"tier": "reliable", "action": "monitor", "range": (1.0, 5.0)}
    assert tl.new_output(False, 0.5, 1.0, FIT, CONFIG)["range"] == (0.0, 3.0)           # clipped at 0
    assert tl.new_output(False, 0.5, 12.0, FIT, CONFIG)["action"] == "contact_kvk"      # medium -> contact, never "spray"
    assert tl.new_output(False, 2.0, 12.0, FIT, CONFIG) == {"tier": "provisional", "action": "scan_more_leaves", "range": (7.0, 17.0)}
    assert tl.new_output(False, 9.0, 12.0, FIT, CONFIG) == {"tier": "unreliable", "action": "contact_kvk", "range": None}
    assert tl.new_output(False, 0.5, float("nan"), FIT, CONFIG)["tier"] == "unreliable"


def test_old_action_matches_final_v1():
    assert tl.old_action(True, 0.0, 10.0, 3.0, CONFIG) == "retake"
    assert tl.old_action(False, 3.5, 10.0, 3.0, CONFIG) == "consult"
    assert tl.old_action(False, 3.0, 10.0, 3.0, CONFIG) == "treat"
    assert tl.old_action(False, 0.0, 0.0, 3.0, CONFIG) == "no_action"


def test_summarise_counts_wrong_side_advice():
    rows = [
        # clean 3% (low), corrupted 12% (medium), reliable: a false spray-side answer under both policies
        {"name": "a", "severity": 12.0, "clean_severity": 3.0, "shift": 9.0, "old": "treat",
         "new": {"tier": "reliable", "action": "contact_kvk", "range": (10.0, 14.0)}},
        # provisional in the new policy: no treatment decision, so no wrong-side advice there
        {"name": "b", "severity": 12.0, "clean_severity": 3.0, "shift": 9.0, "old": "treat",
         "new": {"tier": "provisional", "action": "scan_more_leaves", "range": (7.0, 17.0)}},
    ]
    clean = {"a": {"old": "monitor", "new": "monitor"}, "b": {"old": "monitor", "new": "monitor"}}
    s = tl.summarise(rows, CONFIG, clean)
    assert s["old"]["wrong_direction_per_100"] == 100.0
    assert s["new"]["wrong_direction_per_100"] == 50.0
    assert s["new"]["provisional"] == 0.5
    assert s["range"]["provisional"]["covers_clean"] == 0.0
    assert s["old"]["action_change_vs_clean"] == 1.0
