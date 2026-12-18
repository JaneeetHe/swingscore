"""
Three-layer structured feedback (README section 3.6).

    Layer 1  state   — what the estimator did to the raw measurements
    Layer 2  error   — where this swing differs from the baseline, and by how
                       much relative to what the measurement can resolve
    Layer 3  control — what to change, in priority order

Each layer returns structured data for the frontend plus short prose lines the
report can show directly. Nothing here computes: it reads what the pipeline
already produced and decides what is fit to SAY, which is a separate judgement
and the reason this is not part of scorer.py.

WHAT THE WORDING MAY AND MAY NOT CLAIM
---------------------------------------
The reference is a fixed asset shared by every upload — one recorded forehand,
never validated as good technique. So a deviation means "unlike the reference
stroke", never "wrong". Every line below is phrased that way, and the phrasing
is load-bearing rather than decorative: the same numbers under a verified
professional reference would license "incorrect", and these do not.

Do NOT say "your own baseline" here. That is true only when the upload happens
to be the clip the reference was built from, and false for every real user.

THE PRIORITY RULE IS TWO STEPS, NOT ONE
----------------------------------------
Filter by significance FIRST, then sort by magnitude. Sorting by magnitude
alone — which is what control_output["priority"] does — puts the joints in
almost the reverse of their signal-to-noise order, because the noise floor is
per joint and varies about tenfold across them. On the measured data, swing 1
by magnitude reads shoulder > elbow > trunk > knee, while by ratio to floor it
reads trunk (6.1x) > shoulder (2.3x) > elbow (2.0x) > knee (0.9x). Presenting
the raw magnitude order would lead with a joint whose reading is barely above
its own noise and would list a knee that is below it.

Magnitude is still the sort key AFTER filtering, because it is what a player
can act on: a 15 deg shoulder difference is worth more attention than a 3.7 deg
trunk difference even though the trunk measurement is cleaner.
"""

from typing import Dict, List, Optional

import numpy as np

import scorer
from swing_analysis import ContactAnchor


# --------------------------------------------------------------------------
# Layer 1 — state estimation
# --------------------------------------------------------------------------


def build_state_layer(
    state_estimation: Optional[Dict], perception_meta: Optional[Dict] = None
) -> Dict:
    """
    What the Kalman filter did, described as what it IS.

    kalman_rmse is the mean displacement between the raw and filtered series —
    how far the filter MOVED the data, not how much error it REMOVED. There is
    no ground truth in this pipeline, so the second quantity is not available,
    and README section 9's "RMSE reduced by X%" cannot be substantiated as
    written. The wording here says displacement, and the bone-length check in
    kalman_validation.ipynb is the falsifiable test — it came out slightly
    NEGATIVE, so this layer does not claim the filter removed noise.
    """
    state_estimation = state_estimation or {}
    by_joint = state_estimation.get("kalman_rmse_by_joint") or {}
    mean = state_estimation.get("kalman_rmse")

    ordered = sorted(by_joint.items(), key=lambda item: item[1] or 0.0)
    lines: List[str] = []
    if mean is not None:
        lines.append(
            f"The filter moved the tracked joints by {mean * 1000:.1f} mm on "
            f"average."
        )
    if len(ordered) >= 2:
        lines.append(
            f"Least moved: {ordered[0][0]} ({ordered[0][1] * 1000:.1f} mm). "
            f"Most moved: {ordered[-1][0]} ({ordered[-1][1] * 1000:.1f} mm). "
            f"Distal joints move faster and are measured worse, so this "
            f"ordering is the expected one."
        )

    interpolated = (perception_meta or {}).get("interpolated_frames")
    if interpolated is not None:
        lines.append(
            "No frames needed interpolation." if not interpolated
            else f"{interpolated} frames were bridged by interpolation and are "
                 f"marked as estimates rather than observations."
        )

    return {
        "displacement_m": mean,
        "displacement_by_joint": by_joint,
        "raw_trajectories": state_estimation.get("raw_trajectories") or {},
        "filtered_trajectories": state_estimation.get("filtered_trajectories")
                                 or {},
        "note": (
            "This is how far filtering moved the measurements, not how much "
            "error it removed — no ground truth exists to measure that."
        ),
        "lines": lines,
    }


# --------------------------------------------------------------------------
# Layer 2 — error
# --------------------------------------------------------------------------


def build_error_layer(
    error_analysis: Optional[Dict], swing_score: Optional[Dict] = None
) -> Dict:
    """Where and how far this swing departs from the reference stroke."""
    error_analysis = error_analysis or {}
    swing_score = swing_score or {}
    breakdown = swing_score.get("breakdown") or {}

    distance = error_analysis.get("dtw_distance")
    degrees = scorer.degrees_from_distance(distance)
    floor_degrees = scorer.degrees_from_distance(scorer.DTW_NOISE_FLOOR)

    lines: List[str] = []
    if degrees is not None:
        lines.append(
            f"Overall this stroke sits about {degrees:.1f} deg of joint angle "
            f"away from the reference stroke, against a measurement floor of "
            f"{floor_degrees:.1f} deg."
        )
    if swing_score.get("is_reference_swing"):
        lines.append(
            "This is the stroke the reference was built from, so that distance "
            "is the measurement's own residual and not a difference in "
            "movement."
        )

    excluded = error_analysis.get("joints_excluded") or []
    if excluded:
        lines.append(
            f"Not compared, because tracking was not usable throughout: "
            f"{', '.join(excluded)}."
        )

    row = error_analysis.get("pairwise_distances") or {}
    if row:
        values = [v for v in row.values() if v is not None]
        if values:
            lines.append(
                f"Compared with the other strokes in this video it is "
                f"{scorer.degrees_from_distance(float(np.mean(values))):.1f} "
                f"deg away on average — this number does not depend on the "
                f"reference at all."
            )

    return {
        "dtw_distance": distance,
        "degree_equivalent": degrees,
        "noise_floor_deg": floor_degrees,
        "reference_id": error_analysis.get("reference_id"),
        "max_deviation": error_analysis.get("max_deviation"),
        # The curve itself is Layer 2's chart; the report plots it rather than
        # reducing it, because max_deviation reports a single global extremum
        # and discards the phase structure the curve carries (DEVLOG design
        # gap 1).
        "deviation_curve": error_analysis.get("deviation_curve") or {},
        "alignment_path": error_analysis.get("alignment_path") or [],
        "contact_deviation_deg": breakdown.get("contact_deviation_deg"),
        "pairwise_distances": row,
        "lines": lines,
    }


# --------------------------------------------------------------------------
# Layer 3 — control
# --------------------------------------------------------------------------


DIRECTION_WORDS = {
    "elbow": ("straighten your elbow", "bend your elbow more"),
    "shoulder": ("open the shoulder further", "keep the shoulder closer in"),
    "knee": ("straighten the knee", "bend the knee more"),
    "trunk": ("rotate the torso further", "rotate the torso less"),
}


def phrase_for(joint: str, deviation: float) -> str:
    """Plain-language direction, falling back to the joint name if unknown."""
    increase, decrease = DIRECTION_WORDS.get(
        joint, (f"increase the {joint} angle", f"reduce the {joint} angle")
    )
    return increase if deviation < 0 else decrease


def build_control_layer(
    control_output: Optional[Dict], swing_score: Optional[Dict] = None
) -> Dict:
    """
    What to change, filtered for significance and then sorted by size.

    control_output["priority"] is deliberately NOT reused: it sorts by raw
    magnitude across joints whose noise floors differ about tenfold, so it
    ranks joints in close to the reverse of their reliability. See the module
    docstring.
    """
    control_output = control_output or {}
    swing_score = swing_score or {}
    joints = ((swing_score.get("breakdown") or {}).get("joints")) or []
    anchor = control_output.get("anchor") or {}

    reportable = [j for j in joints if j["reportable"]]
    reportable.sort(key=lambda j: abs(j["deviation_deg"]), reverse=True)

    items: List[Dict] = []
    for rank, joint in enumerate(reportable, start=1):
        if joint["verdict"] == "saturated":
            text = (
                f"{phrase_for(joint['joint'], joint['deviation_deg']).capitalize()}"
                f" — the difference is larger than the planner can size, so "
                f"treat this as a direction only."
            )
        elif joint["verdict"] == "marginal":
            text = (
                f"Possibly {phrase_for(joint['joint'], joint['deviation_deg'])}"
                f" by about {abs(joint['correction_deg']):.0f} deg, though this "
                f"one is close enough to the measurement noise that it may not "
                f"be real."
            )
        else:
            text = (
                f"{phrase_for(joint['joint'], joint['deviation_deg']).capitalize()}"
                f" by about {abs(joint['correction_deg']):.0f} deg at contact."
            )
        items.append({
            "rank": rank,
            "joint": joint["joint"],
            "deviation_deg": joint["deviation_deg"],
            "correction_deg": joint["correction_deg"],
            "noise_floor_deg": joint["noise_floor_deg"],
            "ratio_to_floor": joint["ratio_to_floor"],
            "confidence": joint["verdict"],
            "text": text,
        })

    # Two reasons a joint can be absent, and they are not interchangeable.
    #
    #   below_noise_floor          the deviation cannot be told apart from
    #                              measurement error
    #   below_reporting_threshold  it was measured perfectly well and is being
    #                              withheld by CONTACT_REPORT_MIN_DEG
    #
    # This used to be one list with one sentence, which said the measurement
    # could not resolve the difference. For a policy-suppressed joint that is
    # false and specific — IMG_7718 swing 2's elbow was 2.79x its own floor,
    # entirely resolvable, held back only because 4.88 < 5.0. A wrong reason a
    # reader can act on is worse than a vague one, so the cause is branched on
    # here rather than assumed.
    #
    # Branching on suppression_reason and not on verdict: a future third cause
    # would otherwise inherit whichever sentence its verdict happened to match.
    # The fallback covers a score dict produced before scorer.py grew the
    # field, and infers only the case that was possible then.
    def _reason(j: Dict) -> str:
        r = j.get("suppression_reason")
        if r:
            return r
        return ("below_reporting_threshold"
                if j.get("verdict") == "sub_threshold"
                else "below_noise_floor")

    unresolvable = sorted(j["joint"] for j in joints
                          if not j["reportable"]
                          and _reason(j) == "below_noise_floor")
    withheld = sorted(j["joint"] for j in joints
                      if not j["reportable"]
                      and _reason(j) == "below_reporting_threshold")
    # DEVLOG design gap 17: a joint that could not be compared with the
    # reference at all. Listed separately and NOT folded into `suppressed`,
    # whose two causes both mean "measured"; this one was never measured.
    not_aligned = sorted(j["joint"] for j in joints
                         if _reason(j) == "joint_not_aligned")
    suppressed = sorted(unresolvable + withheld)

    lines = [item["text"] for item in items]
    if ContactAnchor.from_dict(anchor).unreliable:
        # DEVLOG design gap 14. Every joint was withheld by scorer because the
        # contact window is in the wrong phase, so the "nothing differed"
        # sentences below would be false: nothing was measured at all.
        drift = anchor.get("drift_seconds")
        where = f" {drift:.1f} s" if drift is not None else ""
        lines = [
            f"This swing could not be measured reliably, so no corrections are "
            f"given for it. The moment the analysis matched to contact is"
            f"{where} away from where the swing was fastest, which usually "
            f"means the start or end of the swing was cut off by the video. "
            f"Leave about 2 seconds before the first swing and after the last."
        ]
    elif not items:
        # The old wording blamed the measurement unconditionally. When a joint
        # was withheld by policy that misattributes a reporting decision to the
        # equipment, so the claim is now made only when it is true.
        if withheld:
            lines.append(
                "Nothing at contact differed enough from the reference to be "
                "worth reporting."
            )
        else:
            lines.append(
                "Nothing at contact differed from the reference by more than "
                "the measurement can resolve."
            )
    if unresolvable:
        lines.append(
            f"Not shown, because the difference was smaller than what the "
            f"measurement can resolve for that joint: "
            f"{', '.join(unresolvable)}."
        )
    if withheld:
        # The closing clause is the point of the sentence. A joint whose
        # threshold is high enough that it never publishes reads as "fine" to
        # anyone shown only what was published, and for knee and trunk those
        # thresholds are stop-losses for a dropout and an untrustworthy floor —
        # not findings that the legs were correct.
        lines.append(
            f"Measured but not reported, being below the reporting threshold "
            f"for that joint: {', '.join(withheld)}. That is not a finding "
            f"that they were correct."
        )

    if not_aligned and not ContactAnchor.from_dict(anchor).unreliable:
        lines.append(
            f"Not assessed, because this joint could not be compared with "
            f"the reference: {', '.join(not_aligned)}."
        )

    return {
        "targets": items,
        # Kept as the union so the existing field contract does not move.
        # confidence on a target still takes exactly three values (clear,
        # marginal, saturated): sub_threshold is never reportable, so it cannot
        # reach a target and no renderer needs a new case.
        "suppressed": suppressed,
        # The same joints split by cause, for a renderer that wants to show
        # them differently. "withheld" is the one that must not be presented as
        # a clean result.
        "suppressed_unresolvable": unresolvable,
        "suppressed_withheld": withheld,
        "anchor": anchor,
        # The model's own rollout under the returned plan. A statement about
        # the controller, not a prediction about the athlete: under A = I,
        # B = -I it necessarily reaches zero, which is a property of the
        # linearisation and evidence of nothing.
        "predicted_improvement": control_output.get("predicted_improvement")
                                 or {},
        "model_note": (
            "Corrections are angle changes at the contact phase, computed by a "
            "constrained optimiser. They describe what the model would change, "
            "not what a player can execute in a single stroke."
        ),
        "lines": lines,
    }


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------


def build_swing_feedback(
    swing_index: int,
    state_estimation: Optional[Dict],
    error_analysis: Optional[Dict],
    control_output: Optional[Dict],
    swing_score: Optional[Dict],
    perception_meta: Optional[Dict] = None,
) -> Dict:
    """All three layers for one swing."""
    return {
        "swing_index": swing_index,
        "score": swing_score,
        "state": build_state_layer(state_estimation, perception_meta),
        "error": build_error_layer(error_analysis, swing_score),
        "control": build_control_layer(control_output, swing_score),
    }


def build_summary(video_score: Optional[Dict], swing_scores: List[Dict]) -> Dict:
    """
    Video-level headline.

    Says what was measured before it says the number. A bare "63/100" invites
    the reading "your technique is 63% correct", which this cannot support: the
    baseline is one of the player's own strokes, so the only claim available is
    about how alike the strokes are.
    """
    video_score = video_score or {}
    lines: List[str] = []

    degrees = video_score.get("degree_equivalent")
    if degrees is not None:
        lines.append(
            f"Your strokes differ from one another by about {degrees:.1f} deg "
            f"of joint angle on average — {video_score.get('level')}."
        )
        floor = video_score.get("noise_floor_deg")
        if floor is not None:
            lines.append(
                f"The measurement itself is only good to about {floor:.1f} deg, "
                f"so differences smaller than that are not real."
            )
    elif video_score.get("note"):
        lines.append(video_score["note"])

    lines.append(
        "This measures repeatability, not correctness. Each stroke is compared "
        "against one stored reference forehand, and that reference has not been "
        "verified as correct technique — so a difference means your stroke is "
        "unlike the reference, not that it is wrong."
    )

    baseline = [s["swing_index"] for s in swing_scores
                if s.get("is_reference_swing")]
    if baseline:
        indices = ", ".join(str(i + 1) for i in baseline)
        lines.append(
            f"Swing {indices} is the stroke the reference was built from, so it "
            f"scores at the top by construction and carries no information."
        )

    return {
        "score": video_score,
        "basis": "repeatability",
        "lines": lines,
    }


# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import json
    import sys

    path = sys.argv[1] if len(sys.argv) > 1 else "result.json"
    result = json.load(open(path, encoding="utf-8"))

    # perception_meta is nested inside video_meta by Task.to_result_dict, not
    # exposed at the top level. Reading the wrong key here silently dropped the
    # interpolation line, so this CLI showed less than the frontend would —
    # exactly the kind of divergence that misleads later debugging.
    perception_meta = result.get("video_meta") or {}
    source_name = perception_meta.get("original_filename")

    pairs = []
    for swing in result["swings"]:
        row = (swing.get("error_analysis") or {}).get("pairwise_distances") or {}
        for other, distance in row.items():
            if distance is not None and int(other) > swing["swing_index"]:
                pairs.append(distance)

    video_score = scorer.score_video(pairs, result.get("swing_count") or 0)

    swing_scores = []
    for swing in result["swings"]:
        frames = swing.get("frame_range") or [None, None]
        score = scorer.score_swing(
            swing["swing_index"],
            swing.get("error_analysis"),
            swing.get("control_output"),
            is_reference_swing=scorer.is_reference_swing(
                swing.get("error_analysis"), source_name, frames[0], frames[1]
            ),
        )
        score["swing_index"] = swing["swing_index"]
        swing_scores.append(score)

    summary = build_summary(video_score, swing_scores)
    print("=" * 72)
    print(f"OVERALL   {video_score.get('total')}/100")
    for line in summary["lines"]:
        print(f"  {line}")

    for swing, score in zip(result["swings"], swing_scores):
        feedback = build_swing_feedback(
            swing["swing_index"],
            swing.get("state_estimation"),
            swing.get("error_analysis"),
            swing.get("control_output"),
            score,
            perception_meta,
        )
        print("\n" + "=" * 72)
        flag = "   [BASELINE]" if score.get("is_reference_swing") else ""
        print(f"SWING {swing['swing_index'] + 1}   {score['total']}/100   "
              f"{score['level']}{flag}")
        for name in ("state", "error", "control"):
            lines = feedback[name]["lines"]
            if not lines:
                continue
            print(f"\n  [{name}]")
            for line in lines:
                print(f"    - {line}")
        for caveat in score.get("caveats") or []:
            print(f"\n  ! {caveat}")