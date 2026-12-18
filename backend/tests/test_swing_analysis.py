"""Contact location, anchor check and the stored anchor shape, on synthetic data."""

import pytest

import config
import swing_analysis
from swing_analysis import ContactAnchor, check_anchor, locate_contact

JOINTS = ("elbow", "shoulder", "knee", "trunk")
N = 200          # reference samples
CONTACT = 75     # reference contact sample


def diagonal_error(curves, contact=CONTACT, n_samples=N):
    """An error_analysis whose path is the identity: step k = (k, k)."""
    length = len(next(iter(curves.values())))
    return {
        "deviation_curve": curves,
        "alignment_path": [[k, k] for k in range(length)],
        "reference_contact_index": contact,
        "reference_n_samples": n_samples,
    }


def bipolar(length=N, early=-10.0, at_contact=16.0, width=6):
    """-10 deg through the early stroke, a 16 deg peak at contact, 0 after."""
    curve = [early if k < CONTACT - 20 else 0.0 for k in range(length)]
    for k in range(CONTACT - width // 2, CONTACT + width // 2):
        curve[k] = at_contact
    return curve


def test_contact_peak_survives_where_a_path_mean_cancels():
    curve = bipolar()
    flat = {j: [0.0] * N for j in JOINTS}
    values, anchor = locate_contact(diagonal_error({**flat, "elbow": curve}),
                                    JOINTS)
    assert anchor.anchor == "contact"
    assert values["elbow"] > 10.0                   # the contact fault, signed
    assert abs(sum(curve) / len(curve)) < 3.0       # what a mean would report


def test_single_step_spike_is_not_crowned():
    curve = [0.0] * N
    curve[CONTACT] = 30.0
    values, _ = locate_contact(diagonal_error({"elbow": curve}), ["elbow"])
    # A 3-step moving average keeps a third of a one-step spike.
    assert values["elbow"] == pytest.approx(10.0)


def test_falls_back_to_path_mean_and_says_so():
    error = diagonal_error({"elbow": [2.0] * N}, contact=None)
    values, anchor = locate_contact(error, ["elbow"])
    assert anchor.anchor == "path_mean"
    assert "contact_index" in anchor.fallback_reason
    assert values["elbow"] == pytest.approx(2.0)


def test_contact_outside_the_path_falls_back():
    error = diagonal_error({"elbow": [1.0] * 50}, contact=150)
    _, anchor = locate_contact(error, ["elbow"])
    assert anchor.anchor == "path_mean"
    assert "outside" in anchor.fallback_reason


def test_missing_joint_is_excluded_not_silently_zero():
    """DEVLOG design gap 17."""
    error = diagonal_error({"elbow": bipolar(), "shoulder": [0.0] * N})
    values, anchor = locate_contact(error, JOINTS)
    assert set(values) == set(JOINTS)
    assert anchor.excluded_joints == ["knee", "trunk"]
    assert values["knee"] == 0.0


def test_measured_zero_is_not_excluded():
    error = diagonal_error({j: [0.0] * N for j in JOINTS})
    _, anchor = locate_contact(error, JOINTS)
    assert anchor.excluded_joints == []


def contact_anchor(lo, hi):
    return ContactAnchor(anchor="contact", user_frame_offsets=[lo, hi])


def test_anchor_within_limit_is_reliable():
    anchor = check_anchor(contact_anchor(58, 62), 60, None, 60.0)
    assert anchor.reliable is True and not anchor.unreliable
    assert anchor.drift_frames == 0.0


def test_anchor_beyond_limit_is_unreliable_with_a_reason():
    frames = 60.0 * (config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS + 0.3)
    anchor = check_anchor(contact_anchor(int(60 + frames), int(60 + frames)),
                          60, None, 60.0)
    assert anchor.unreliable
    assert "from the swing's own contact" in anchor.unreliable_reason


def test_anchor_maps_dense_indices_back_to_frames():
    # Frames 10-29 were dropped, so dense index 50 is frame 70.
    kept = list(range(0, 10)) + list(range(30, 200))
    anchor = check_anchor(contact_anchor(50, 50), 70, kept, 60.0)
    assert anchor.drift_frames == 0.0
    unmapped = check_anchor(contact_anchor(50, 50), 70, None, 60.0)
    assert unmapped.drift_frames == 20.0


def test_unmeasurable_drift_suppresses_nothing():
    anchor = check_anchor(contact_anchor(58, 62), None, None, 60.0)
    assert anchor.reliable is None and not anchor.unreliable
    path_mean = check_anchor(ContactAnchor(anchor="path_mean"), 60, None, 60.0)
    assert path_mean.reliable is None


def test_stored_shape_round_trips():
    _, anchor = locate_contact(diagonal_error({"elbow": bipolar()}), JOINTS)
    check_anchor(anchor, 75, None, 60.0)
    stored = anchor.to_dict()
    assert ContactAnchor.from_dict(stored).to_dict() == stored
    assert stored["excluded_joints"] == ["shoulder", "knee", "trunk"]
    assert stored["reliable"] is True


def test_reading_old_or_empty_anchors():
    assert not ContactAnchor.from_dict(None).unreliable
    assert not ContactAnchor.from_dict({}).unreliable
    assert ContactAnchor.from_dict({"anchor": "contact",
                                    "reliable": False}).unreliable
    # An unchecked anchor does not write `reliable` at all.
    assert "reliable" not in ContactAnchor(anchor="contact").to_dict()


def test_plan_marks_excluded_targets():
    error = diagonal_error({"elbow": bipolar(), "shoulder": [0.0] * N,
                            "knee": [0.0] * N})
    (control,) = swing_analysis.plan_corrections([error], 60.0, [75], [None])
    targets = control["mpc_targets"]
    assert targets["trunk"].get("excluded") is True
    assert "excluded" not in targets["elbow"]
    assert control["anchor"]["excluded_joints"] == ["trunk"]
