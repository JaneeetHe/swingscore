"""
Golden test: recompute the analysis layer from IMG_7718's stored inputs and
require production's stored outputs back.

Inputs taken from the fixture: error_analysis (deviation curves, alignment
path, reference contact sample), kept_frame_offsets, frame range and peak
frame. Outputs compared: control_output (anchor + MPC targets), score and
the three-layer feedback, in full.

This is the safety net for refactoring swing_analysis, scorer and feedback:
any change that moves a number or a sentence on real data fails here. A
change that is MEANT to move one has to regenerate the fixture in the image,
which makes the change visible in review.

Tolerance. Anchors, deviations and scores reproduce exactly. MPC solutions
differ in the 6th decimal between scipy versions (1.15 vs the image's 1.17:
largest observed 1e-5 deg), so floats compare at 1e-4 deg absolute, far
below any difference the report could express.
"""

import json
import math

import feedback
import scorer
import swing_analysis

ABS_TOL = 1e-4
REL_TOL = 1e-6


def assert_same(actual, expected, path="result"):
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: not a dict"
        assert set(actual) == set(expected), (
            f"{path}: keys differ: missing {set(expected) - set(actual)}, "
            f"extra {set(actual) - set(expected)}"
        )
        for key in expected:
            assert_same(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: not a list"
        assert len(actual) == len(expected), f"{path}: length differs"
        for i, (a, e) in enumerate(zip(actual, expected)):
            assert_same(a, e, f"{path}[{i}]")
    elif isinstance(expected, float) or isinstance(actual, float):
        assert math.isclose(actual, expected, rel_tol=REL_TOL,
                            abs_tol=ABS_TOL), f"{path}: {actual} != {expected}"
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def as_stored(value):
    """What a value looks like after the JSON round trip the database does."""
    return json.loads(json.dumps(value))


def recompute(result):
    swings = result["swings"]
    fps = result["video_meta"]["fps"]
    controls = swing_analysis.plan_corrections(
        [s["error_analysis"] for s in swings],
        fps,
        [s["peak_frame"] - s["frame_range"][0] for s in swings],
        [s["state_estimation"]["kept_frame_offsets"] for s in swings],
    )
    return [as_stored(c) for c in controls]


def test_control_output_reproduces(img7718_result):
    for swing, control in zip(img7718_result["swings"],
                              recompute(img7718_result)):
        assert_same(control, swing["control_output"],
                    f"swing{swing['swing_index']}.control_output")


def test_score_and_feedback_reproduce(img7718_result):
    name = img7718_result["video_meta"]["original_filename"]
    for swing, control in zip(img7718_result["swings"],
                              recompute(img7718_result)):
        index = swing["swing_index"]
        is_reference = scorer.is_reference_swing(
            swing["error_analysis"], name, *swing["frame_range"])
        score = scorer.score_swing(index, swing["error_analysis"], control,
                                   is_reference_swing=is_reference)
        score["swing_index"] = index  # added by pipeline._write_scores
        score = as_stored(score)
        assert_same(score, swing["score"], f"swing{index}.score")

        built = feedback.build_swing_feedback(
            index, swing["state_estimation"], swing["error_analysis"],
            control, score, img7718_result["video_meta"])
        assert_same(as_stored(built), swing["feedback"],
                    f"swing{index}.feedback")


def test_only_swing_zero_is_the_reference_swing(img7718_result):
    name = img7718_result["video_meta"]["original_filename"]
    flags = [scorer.is_reference_swing(s["error_analysis"], name,
                                       *s["frame_range"])
             for s in img7718_result["swings"]]
    assert flags == [True, False, False]


def test_consistency_reproduces(img7718_result):
    swings = img7718_result["swings"]
    pairs = scorer.unique_pairwise_distances(
        (s["swing_index"], s["error_analysis"]) for s in swings)
    assert sorted(round(p, 2) for p in pairs) == [85.31, 90.30, 99.63]
    mean = sum(pairs) / len(pairs)
    assert math.isclose(mean, img7718_result["consistency_score"],
                        abs_tol=1e-9)
