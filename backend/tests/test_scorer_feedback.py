"""The significance ladder, its overrides, and the sentences built from it."""

import pytest

import feedback
import scorer
from config import (CONTACT_NOISE_RATIO, CONTACT_REPORT_MIN_DEG,
                    CONTACT_SIGNIFICANCE_RATIO, PAIRWISE_MAX_SWINGS)

FLOOR = 1.0


def target(deviation, **extra):
    return {"current_deviation": deviation, "recommended_correction":
            -0.95 * deviation, "saturated": False, "noise_floor": FLOOR,
            **extra}


def verdict(joint, deviation, **extra):
    return scorer.classify_joint(joint, target(deviation, **extra))


def test_ladder_in_order():
    elbow_min = CONTACT_REPORT_MIN_DEG["elbow"]
    assert verdict("elbow", CONTACT_NOISE_RATIO * FLOOR)["verdict"] == "noise"
    assert verdict("elbow", elbow_min - 0.1)["verdict"] == "sub_threshold"
    assert verdict("elbow", elbow_min + 0.5)["verdict"] == "clear"
    assert verdict("elbow", 3.0, saturated=True)["verdict"] == "saturated"


def test_marginal_needs_a_floor_close_to_the_threshold():
    floor = 4.0  # 5.5 deg is above elbow's 5.0 threshold but < 1.5x floor
    result = scorer.classify_joint("elbow", {**target(5.5), "noise_floor": floor})
    assert 5.5 / floor < CONTACT_SIGNIFICANCE_RATIO
    assert result["verdict"] == "marginal" and result["reportable"]


def test_noise_and_policy_silences_keep_different_reasons():
    assert verdict("elbow", 1.0)["suppression_reason"] == "below_noise_floor"
    assert verdict("elbow", 4.0)["suppression_reason"] == (
        "below_reporting_threshold")


def test_excluded_joint_is_unmeasured_not_fine():
    result = verdict("knee", 0.0, excluded=True)
    assert result["verdict"] == "unmeasured"
    assert result["suppression_reason"] == "joint_not_aligned"
    assert result["deviation_deg"] is None and not result["reportable"]


def control(targets, reliable=True):
    return {"anchor": {"anchor": "contact", "reliable": reliable},
            "mpc_targets": targets}


def test_reference_swing_does_not_relabel_an_unmeasured_joint():
    score = scorer.score_swing(0, {}, control({
        "elbow": target(9.0), "knee": target(0.0, excluded=True)}),
        is_reference_swing=True)
    verdicts = {j["joint"]: j["verdict"] for j in score["breakdown"]["joints"]}
    assert verdicts == {"elbow": "noise", "knee": "unmeasured"}


def test_unreliable_contact_withholds_everything():
    score = scorer.score_swing(1, {}, control({"elbow": target(9.0)},
                                              reliable=False))
    assert score["total"] is None
    assert all(j["verdict"] == "unmeasured"
               for j in score["breakdown"]["joints"])


def control_lines(targets):
    ctrl = control(targets)
    return feedback.build_control_layer(ctrl, scorer.score_swing(1, {}, ctrl))


def test_withheld_sentence_appears_once():
    """DEVLOG design gap 22."""
    ctrl = control({"elbow": target(4.0), "knee": target(6.0)})
    score = scorer.score_swing(1, {}, ctrl)
    text = score["caveats"] + feedback.build_control_layer(ctrl, score)["lines"]
    assert sum("Measured but not reported" in t for t in text) == 1


def test_unmeasured_joint_is_named_in_the_report():
    layer = control_lines({"elbow": target(9.0),
                           "knee": target(0.0, excluded=True)})
    assert any("Not assessed" in line and "knee" in line
               for line in layer["lines"])
    assert "knee" not in layer["suppressed"]


def test_pairs_counted_once_and_none_skipped():
    rows = [(0, {"pairwise_distances": {"1": 10.0, "2": None}}),
            (1, {"pairwise_distances": {"0": 10.0, "2": 30.0}}),
            (2, {"pairwise_distances": {"0": None, "1": 30.0}})]
    assert sorted(scorer.unique_pairwise_distances(rows)) == [10.0, 30.0]


def test_too_many_swings_says_so():
    """DEVLOG design gap 19."""
    note = scorer.score_video([], PAIRWISE_MAX_SWINGS + 3)["note"]
    assert str(PAIRWISE_MAX_SWINGS) in note and "at least two" not in note
    assert "at least two" in scorer.score_video([], 1)["note"]
