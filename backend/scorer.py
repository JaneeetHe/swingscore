"""
Composite scoring.

WHAT THIS SCORES, AND WHAT IT DOES NOT
---------------------------------------
The reference is a FIXED ASSET shared by every upload: one recorded forehand
stored as backend/reference/forehand.json. It was never validated as good
technique — it is the cleanest of three takes on the only qualifying clip
available. A distance against it measures similarity to THAT stroke, so a
deviation means "unlike the reference", not "wrong".

The score is therefore a REPEATABILITY score, and `basis` says so on every
result. Two things support that reading: the pairwise matrix, which compares a
user's swings to each other and needs no reference at all, and the contact
deviation, which is relative to a fixed yardstick of unknown absolute accuracy.
README section 5's worked example labels a swing "intermediate", implying a
comparison against a population of players this project does not have.

A correctness score needs a professional reference plus subsequence alignment
(DEVLOG blocker 2), and should not be faked in the meantime by relabelling this
one.

DEGREES, NOT ARBITRARY UNITS
-----------------------------
A bare DTW distance means nothing on its own, so every distance is converted
to a degree-equivalent through config.DTW_DISTANCE_PER_DEGREE, which was
measured by injecting faults of known size (see the config note). The 0-100
number is derived from the degree-equivalent, not the other way round, and
both are returned — the degrees are the measurement and the 0-100 is the
presentation.

TWO FLOORS, DELIBERATELY NOT MERGED
------------------------------------
config.DTW_NOISE_FLOOR (29.41) is the floor for a WHOLE-SWING distance.
config.CONTACT_NOISE_FLOOR_DEG is per joint, inside the contact window only.
They are different measurements of different things and a value below either
one is not evidence of anything.
"""

from typing import Dict, List, Optional

import numpy as np

from paths import basename_any
from swing_analysis import ContactAnchor
from config import (
    CONTACT_NOISE_FLOOR_DEFAULT_DEG,
    CONTACT_NOISE_FLOOR_DEG,
    CONTACT_NOISE_RATIO,
    CONTACT_REPORT_MIN_DEG,
    CONTACT_SIGNIFICANCE_RATIO,
    DTW_DISTANCE_PER_DEGREE,
    DTW_NOISE_FLOOR,
    PAIRWISE_MAX_SWINGS,
    REPEATABILITY_LEVELS,
    SCORE_ZERO_AT_DEG,
)


# --------------------------------------------------------------------------
# Conversions
# --------------------------------------------------------------------------


def degrees_from_distance(distance: Optional[float]) -> Optional[float]:
    """DTW distance -> equivalent uniform joint offset, in degrees."""
    if distance is None or DTW_DISTANCE_PER_DEGREE <= 0:
        return None
    return float(distance) / float(DTW_DISTANCE_PER_DEGREE)


def score_from_degrees(
    degrees: Optional[float], floor_deg: Optional[float] = None
) -> Optional[int]:
    """
    Degree-equivalent -> 0-100. Linear from floor_deg to SCORE_ZERO_AT_DEG.

    floor_deg defaults to the whole-swing DTW floor, which is right for a
    distance. Pass 0.0 for a quantity that already has its floor subtracted,
    such as the contact excess — subtracting it twice would let a real fault
    score as clean.

    Starting the ramp at the floor rather than at zero matters for distances:
    without it the best achievable score is capped below 100 by a measurement
    artefact, and the cap moves whenever the reference is rebuilt.
    """
    if degrees is None:
        return None
    floor = (
        floor_deg if floor_deg is not None
        else (degrees_from_distance(DTW_NOISE_FLOOR) or 0.0)
    )
    if SCORE_ZERO_AT_DEG <= floor:
        return None
    fraction = (float(degrees) - floor) / (SCORE_ZERO_AT_DEG - floor)
    return int(round(100 * (1.0 - min(max(fraction, 0.0), 1.0))))


def reference_swing_window(reference_id: Optional[str]):
    """
    Recover (start, end) from a reference_id, or None if it cannot be read.

    Used only as a fallback when the reference carries no provenance; the
    authoritative source is provenance["window_frames"]. Every failure path
    returns None so the caller says nothing rather than guessing.
    """
    if not reference_id:
        return None
    for part in str(reference_id).split("_"):
        if not part.startswith("f") or "-" not in part:
            continue
        head, _, tail = part[1:].partition("-")
        if head.isdigit() and tail.isdigit():
            return int(head), int(tail)
    return None


def level_for_degrees(degrees: Optional[float]) -> Optional[str]:
    """Repeatability band. Named for what is measured — never a skill level."""
    if degrees is None:
        return None
    for threshold, name in REPEATABILITY_LEVELS:
        if degrees < threshold:
            return name
    return REPEATABILITY_LEVELS[-1][1]


def is_reference_swing(
    error_analysis: Optional[Dict],
    original_filename: Optional[str],
    start_frame: Optional[int],
    end_frame: Optional[int],
) -> bool:
    """
    Is THIS swing the one the reference was cut from?

    Normally no. The reference is a fixed asset shared by every upload, so this
    returns False for every user except someone re-uploading the clip the
    reference happens to have been built from.

    BOTH the source video and the frame window must agree. The window alone is
    not enough: a segment is a fixed span either side of a detected peak, so its
    start frame is essentially arbitrary and another person's upload can land on
    [94, 253] by coincidence. The failure would be SILENT — that swing would be
    treated as the identity case and every recommendation for it suppressed — so
    it has to be ruled out rather than merely made unlikely.

    Returns False whenever either fact is missing. A missing flag costs one
    tautological score on the developer's own clip; a wrong flag hides a real
    result from a real user.
    """
    error_analysis = error_analysis or {}
    source = basename_any(error_analysis.get("reference_source_video"))
    if not source or not original_filename:
        return False
    if source.lower() != basename_any(original_filename).lower():
        return False

    window = error_analysis.get("reference_window_frames")
    if not window:
        window = reference_swing_window(error_analysis.get("reference_id"))
    if not window or len(window) != 2:
        return False
    return int(window[0]) == start_frame and int(window[1]) == end_frame


def noise_floor_for(joint: str) -> float:
    """Measured identity residual for one joint at contact, in degrees."""
    if isinstance(CONTACT_NOISE_FLOOR_DEG, dict):
        return float(
            CONTACT_NOISE_FLOOR_DEG.get(joint, CONTACT_NOISE_FLOOR_DEFAULT_DEG)
        )
    return float(CONTACT_NOISE_FLOOR_DEG)


def report_min_for(joint: str) -> float:
    """
    Smallest contact deviation worth reporting for one joint, in degrees.

    A DIFFERENT QUESTION FROM THE NOISE FLOOR, which is the whole reason this
    exists separately. The floor answers "below this I cannot tell"; this
    answers "above this it is worth a player's attention". Deriving the second
    from the first — as a pure ratio test does — lets a joint's REPORTING
    sensitivity be set by its MEASUREMENT precision.

    trunk is the case that forced the split. Its floor is 0.71, so a 2.34 deg
    deviation reads as 3.29x and publishes as a clear fault, while the same
    2.34 deg at the elbow reads as 1.34x and says nothing. The joint that is
    measured most precisely ends up the most talkative, which is backwards.

    Missing joints return 0.0, which disables the threshold and leaves the
    ratio test alone in charge for that joint. That is the conservative
    direction: a joint nobody has set a threshold for keeps reporting rather
    than falling silent, because a silence is indistinguishable from "no fault
    found" and would be the more misleading default.
    """
    if isinstance(CONTACT_REPORT_MIN_DEG, dict):
        return float(CONTACT_REPORT_MIN_DEG.get(joint, 0.0))
    return float(CONTACT_REPORT_MIN_DEG)


# --------------------------------------------------------------------------
# Per swing
# --------------------------------------------------------------------------


def classify_joint(joint: str, target: Dict) -> Dict:
    """
    Decide whether one joint's contact deviation is reportable.

    Four non-reportable-or-not outcomes, and the two silent ones are NOT the
    same state:

      clear          — above its floor by CONTACT_SIGNIFICANCE_RATIO and above
                       its reporting threshold, so report the magnitude
      marginal       — above both, but inside CONTACT_SIGNIFICANCE_RATIO of the
                       floor: report it as a possibility rather than a fault
      sub_threshold  — comfortably MEASURABLE but below CONTACT_REPORT_MIN_DEG,
                       so say nothing. The deviation is real; it is being
                       withheld by a reporting policy
      noise          — within CONTACT_NOISE_RATIO of the floor, so it cannot be
                       told apart from measurement error. The cutoff is
                       slightly above 1.0 on purpose: a deviation sitting on
                       its own floor is indistinguishable from it, and
                       reporting "possibly, by about 1 deg" for a ratio of
                       1.002 is a sentence with no information in it

    WHY sub_threshold IS NOT FOLDED INTO noise. They have different causes and
    a report that conflates them tells the player something false. IMG_7718
    swing 2's elbow at 4.88 deg is 2.79x its floor — comfortably resolvable,
    withheld only because 4.88 < 5.0. Calling that "below what the measurement
    can resolve" would be a wrong-but-plausible explanation, which is worse
    than a vague one. `suppression_reason` carries the distinction so the
    report can give the true reason.

    ORDER MATTERS: the noise test runs BEFORE the threshold test, so a joint
    failing both is reported as noise. The measurement limit is the more
    fundamental fact, and it is the one that does not change if someone edits
    a threshold.

    A saturated action overrides all of it: the magnitude is pinned at the
    bound and only the sign carries information (DEVLOG design gap 9).

    NOTE ON THE SCORE. `score_swing` sums excesses over `clear` joints only, so
    raising a reporting threshold also RAISES the score — the same stroke looks
    better because fewer joints qualify. That follows the precedent already set
    by `marginal`, which has always been excluded, but it does mean the score
    moves when a presentation constant moves. Worth knowing before reading a
    score change as a change in the stroke.
    """
    deviation = float(target.get("current_deviation") or 0.0)
    floor = target.get("noise_floor")
    floor = float(floor) if floor is not None else noise_floor_for(joint)
    ratio = abs(deviation) / floor if floor > 0 else float("inf")
    report_min = report_min_for(joint)

    suppression_reason = None
    # DEVLOG design gap 17: no deviation could be read for this joint (DTW
    # excluded it), so its 0.0 means "not measured", not "no deviation".
    # Checked first: neither the noise test nor saturation means anything
    # for a number that was never measured.
    if target.get("excluded"):
        return {
            "joint": joint,
            "deviation_deg": None,
            "correction_deg": None,
            "noise_floor_deg": floor,
            "ratio_to_floor": None,
            "report_min_deg": report_min,
            "excess_deg": 0.0,
            "direction": None,
            "verdict": "unmeasured",
            "suppression_reason": "joint_not_aligned",
            "reportable": False,
        }
    if target.get("saturated"):
        verdict = "saturated"
    elif ratio <= CONTACT_NOISE_RATIO:
        verdict = "noise"
        suppression_reason = "below_noise_floor"
    elif abs(deviation) <= report_min:
        verdict = "sub_threshold"
        suppression_reason = "below_reporting_threshold"
    elif ratio < CONTACT_SIGNIFICANCE_RATIO:
        verdict = "marginal"
    else:
        verdict = "clear"

    return {
        "joint": joint,
        "deviation_deg": deviation,
        "correction_deg": float(target.get("recommended_correction") or 0.0),
        "noise_floor_deg": floor,
        "ratio_to_floor": float(ratio) if np.isfinite(ratio) else None,
        # The policy threshold this joint was judged against, carried so a
        # reader can tell a withheld-by-policy result from an unmeasurable one
        # without re-deriving it from config.
        "report_min_deg": report_min,
        # Excess over the floor, never negative. Conservative on purpose: both
        # numbers are magnitudes of a noisy measurement, so subtracting the
        # floor understates a real fault rather than inventing one.
        "excess_deg": max(0.0, abs(deviation) - floor),
        "direction": "increase" if deviation < 0 else "decrease",
        "verdict": verdict,
        # None when the joint IS reported. feedback.py should branch on this
        # rather than on `verdict`, so that adding a future suppression cause
        # does not silently inherit the wrong explanatory sentence.
        "suppression_reason": suppression_reason,
        "reportable": verdict in ("clear", "marginal", "saturated"),
    }


def score_swing(
    swing_index: int,
    error_analysis: Optional[Dict],
    control_output: Optional[Dict],
    is_reference_swing: bool = False,
) -> Dict:
    """
    Score one swing.

    Two independent measurements, kept separate because they can disagree and
    the disagreement is informative:

      typicality  — this swing's mean DTW distance to the OTHER swings, which
                    needs no reference at all
      contact     — the size of its contact-phase deviation from the baseline
                    swing, counting only joints clear of their own noise floor

    is_reference_swing: this swing IS the one the fixed reference was built
    from, which happens only when that clip is re-uploaded. Its contact
    deviation is then an identity residual and its score a tautology. Scored
    anyway, and flagged, rather than skipped — a missing score is
    indistinguishable from a failure, and every swing has to show something.
    """
    error_analysis = error_analysis or {}
    control_output = control_output or {}

    # --- typicality: reference-independent -------------------------------
    row = error_analysis.get("pairwise_distances") or {}
    others = [float(v) for v in row.values() if v is not None]
    typicality_distance = float(np.mean(others)) if others else None
    typicality_degrees = degrees_from_distance(typicality_distance)

    # --- contact deviation ------------------------------------------------
    targets = control_output.get("mpc_targets") or {}
    joints = [classify_joint(name, data) for name, data in targets.items()]

    # The baseline swing's deviations ARE the noise floor — the floor was
    # measured from this swing aligned against a reference built from it. So
    # nothing here can be signal, by construction, and every joint is forced to
    # "noise" regardless of what the ratio says.
    #
    # This is not defensive rounding. The stored floors are rounded to two
    # decimals, so the baseline's own knee came out at ratio 1.0024 and was
    # classified "marginal", which had the baseline stroke recommending a
    # correction to itself. More decimals would move that particular case and
    # not the principle: a swing compared against itself has no residual that
    # means anything.
    if is_reference_swing:
        for joint in joints:
            if joint["suppression_reason"] == "joint_not_aligned":
                continue  # not measured at all; "noise" would claim it was
            joint["verdict"] = "noise"
            joint["reportable"] = False
            joint["excess_deg"] = 0.0
            # Kept consistent with the forced verdict. "below_noise_floor" is
            # the literally correct reason here: this swing's deviations ARE
            # the floor, so it is the measurement limit and not a policy
            # threshold that silences them.
            joint["suppression_reason"] = "below_noise_floor"

    # A swing whose contact window landed away from its own contact (DEVLOG
    # design gap 14, decided in swing_analysis.check_anchor) has no contact
    # measurement at all: its window compares two different phases of the
    # stroke. Every joint is withheld, and the swing gets no score. Forcing
    # the joints to "noise" as for the baseline swing would be false here, and
    # leaving the score to the formula would be worse: with every joint
    # withheld the excess is zero and the swing would score 100.
    contact_unreliable = ContactAnchor.from_dict(
        control_output.get("anchor")
    ).unreliable
    if contact_unreliable:
        for joint in joints:
            joint["verdict"] = "unmeasured"
            joint["reportable"] = False
            joint["excess_deg"] = 0.0
            joint["suppression_reason"] = "contact_not_located"

    reportable = [j for j in joints if j["reportable"]]

    # L2 over the floor-clearing excesses, matching how the known-fault
    # calibration behaved when several joints were offset at once.
    excesses = [j["excess_deg"] for j in joints if j["verdict"] == "clear"]
    contact_degrees = (
        float(np.linalg.norm(excesses)) if excesses else 0.0
    )

    # The headline is the CONTACT deviation, not typicality, and the reason is
    # structural rather than a preference. At n = 3 there are only three pairs,
    # so any two swings' mean-to-others share two thirds of their data:
    # measured here, typicality came out 6.97 / 7.06 / 6.82 deg for three
    # visibly different strokes. It cannot discriminate between swings at this
    # sample size, and a per-swing score that returns the same number for every
    # swing is not a score. Typicality stays in the breakdown, and it is the
    # right basis for the VIDEO-level number where the pooling is the point.
    #
    # The cost is that this headline depends on the reference, so it is a
    # tautology for the swing the reference came from — hence
    # is_reference_swing and the caveat below.
    total = score_from_degrees(contact_degrees, floor_deg=0.0)
    level = level_for_degrees(contact_degrees)
    if contact_unreliable:
        total = None
        level = None
        contact_degrees = None

    caveats: List[str] = []
    if contact_unreliable:
        caveats.append(
            "This swing could not be measured reliably: the point matched to "
            "contact is far from where the swing was fastest, which usually "
            "means the start or end of the swing was cut off by the video. It "
            "has no score and no corrections."
        )
    elif is_reference_swing:
        caveats.append(
            "This is the exact stroke the reference was built from, so its "
            "deviation is a measurement residual rather than a difference in "
            "movement."
        )
    if not excesses and not contact_unreliable:
        # Wording matters here. The old text said nothing cleared "measurement
        # noise", which is only true when every joint was silenced by the
        # floor. A joint held back by CONTACT_REPORT_MIN_DEG was measured
        # perfectly well, so claiming otherwise would misattribute a policy
        # decision to the equipment.
        held_back = [j for j in joints
                     if j.get("suppression_reason") == "below_reporting_threshold"]
        if held_back:
            caveats.append(
                "No joint deviated far enough at contact to be worth "
                "reporting. Some differences were measured but fell below the "
                "reporting threshold for their joint."
            )
        else:
            caveats.append(
                "No joint deviated further than its own measurement noise at "
                "contact."
            )
    if any(j["verdict"] == "saturated" for j in joints):
        caveats.append(
            "At least one correction is pinned at the controller's limit, so "
            "its direction is meaningful but its size is not."
        )

    # The "measured but not reported" sentence for joints withheld by
    # CONTACT_REPORT_MIN_DEG is NOT added here. feedback.build_control_layer
    # owns it (control.lines), and emitting it here as well printed it twice
    # in every report (DEVLOG design gap 22). Scoring decides; feedback words.

    return {
        "total": total,
        "level": level,
        "basis": "repeatability",
        "is_reference_swing": bool(is_reference_swing),
        "breakdown": {
            "typicality_distance": typicality_distance,
            "typicality_deg": typicality_degrees,
            "contact_deviation_deg": contact_degrees,
            "dtw_distance_to_reference": error_analysis.get("dtw_distance"),
            "joints": sorted(
                # An unmeasured joint (deviation None) sorts last.
                joints, key=lambda j: abs(j["deviation_deg"] or 0.0),
                reverse=True
            ),
            "joints_clear": [j["joint"] for j in joints
                             if j["verdict"] == "clear"],
            "joints_marginal": [j["joint"] for j in joints
                                if j["verdict"] == "marginal"],
            # Listed separately from joints_noise on purpose: these were
            # measurable and are absent by policy. Collapsing the two lists
            # would make an editable constant look like a measurement limit.
            "joints_sub_threshold": [j["joint"] for j in joints
                                     if j["verdict"] == "sub_threshold"],
            "joints_noise": [j["joint"] for j in joints
                             if j["verdict"] == "noise"],
            "joints_unmeasured": [j["joint"] for j in joints
                                  if j["verdict"] == "unmeasured"],
            "contact_reliable": not contact_unreliable,
        },
        "caveats": caveats,
    }


# --------------------------------------------------------------------------
# Per video
# --------------------------------------------------------------------------


def unique_pairwise_distances(rows) -> List[float]:
    """
    Every swing-to-swing distance once, from per-swing matrix rows.

    rows: iterable of (swing_index, error_analysis). Each swing stores its own
    row of the pairwise matrix (error_analysis["pairwise_distances"], keyed by
    the other swing's index as a string), so each unordered pair appears twice;
    only the copy held by the lower index is counted. None entries (a pair that
    could not be aligned) are skipped rather than read as zero.

    The one implementation of this rule. pipeline's consistency score and the
    two read-time summaries in models.py each used to carry a copy.
    """
    values: List[float] = []
    for index, error_analysis in rows:
        row = (error_analysis or {}).get("pairwise_distances") or {}
        for other, distance in row.items():
            if distance is not None and int(other) > int(index):
                values.append(float(distance))
    return values


def score_video(pairwise_values: List[float], swing_count: int) -> Dict:
    """
    Video-level repeatability, from the pairwise distances only.

    README section 2 defines the consistency score as "the mean DTW distance
    across all swings, measuring stroke repeatability". Those two halves pull
    apart: the mean distance TO THE REFERENCE does not measure repeatability,
    and collapses entirely when the reference is one of the swings. The
    pairwise mean honours the stated purpose, which is the half worth keeping.

    Returns None-valued fields below two swings rather than a number, because
    repeatability is undefined for a single stroke and a zero there would read
    as perfect consistency.
    """
    values = [float(v) for v in pairwise_values if v is not None]
    if len(values) < 1 or swing_count < 2:
        # Three different causes, each with its own true sentence. Above the
        # cap the matrix is deliberately left empty (pairwise_distances), so
        # "needs at least two swings" would be false there (design gap 19).
        if swing_count > PAIRWISE_MAX_SWINGS:
            note = (
                f"Repeatability is not computed for more than "
                f"{PAIRWISE_MAX_SWINGS} swings in one video ({swing_count} "
                f"were found). Upload a shorter clip to get this score."
            )
        elif swing_count < 2:
            note = "Repeatability needs at least two swings."
        else:
            note = "Repeatability could not be computed: no two swings could be aligned."
        return {
            "total": None,
            "level": None,
            "basis": "repeatability",
            "pairs": len(values),
            "note": note,
        }

    mean = float(np.mean(values))
    degrees = degrees_from_distance(mean)
    floor_degrees = degrees_from_distance(DTW_NOISE_FLOOR)

    return {
        "total": score_from_degrees(degrees),
        "level": level_for_degrees(degrees),
        "basis": "repeatability",
        "pairs": len(values),
        "pairwise_mean": mean,
        # Reported but NOT scored on. cv describes the spread of the pairwise
        # distances, so it is small whenever the swings are uniformly far
        # apart as well as when they are uniformly close — it says the
        # differences are consistent, not that they are small.
        "pairwise_cv": (
            float(np.std(values, ddof=1) / mean) if len(values) > 1 and mean
            else None
        ),
        "degree_equivalent": degrees,
        "noise_floor_deg": floor_degrees,
        "above_noise_floor": bool(
            degrees is not None and floor_degrees is not None
            and degrees > floor_degrees
        ),
    }


# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import json
    import sys

    path = sys.argv[1] if len(sys.argv) > 1 else "result.json"
    result = json.load(open(path, encoding="utf-8"))

    pairs = []
    for swing in result["swings"]:
        row = (swing.get("error_analysis") or {}).get("pairwise_distances") or {}
        for other, distance in row.items():
            if distance is not None and int(other) > swing["swing_index"]:
                pairs.append(distance)

    video = score_video(pairs, result.get("swing_count") or 0)
    print(f"VIDEO   {video['total']}/100   {video['level']}")
    print(f"  pairwise mean {video['pairwise_mean']:.2f} -> "
          f"{video['degree_equivalent']:.2f} deg equivalent   "
          f"(floor {video['noise_floor_deg']:.2f} deg)")

    source_name = (result.get("video_meta") or {}).get("original_filename")

    for swing in result["swings"]:
        frames = swing.get("frame_range") or [None, None]
        identity = is_reference_swing(
            swing.get("error_analysis"), source_name, frames[0], frames[1]
        )
        score = score_swing(
            swing["swing_index"],
            swing.get("error_analysis"),
            swing.get("control_output"),
            is_reference_swing=identity,
        )
        breakdown = score["breakdown"]
        flag = "   [BASELINE]" if score["is_reference_swing"] else ""
        print(f"\nswing {swing['swing_index']}   {score['total']}/100   "
              f"{score['level']}{flag}")
        print(f"  typicality {breakdown['typicality_deg']:.2f} deg   "
              f"contact deviation {breakdown['contact_deviation_deg']:.2f} deg")
        for joint in breakdown["joints"]:
            dev = joint['deviation_deg']
            dev_text = f"{dev:7.2f}" if dev is not None else "    n/a"
            print(f"    {joint['joint']:<9}{dev_text} deg"
                  f"   floor {joint['noise_floor_deg']:.2f}"
                  f"   {joint['verdict']}")