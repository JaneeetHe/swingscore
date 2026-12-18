"""
Contact analysis for one swing: where contact is on the alignment path, how
far the swing deviates from the reference there, whether that location can be
trusted, and what the controller recommends.

WHY THIS IS ITS OWN MODULE. This logic used to live in pipeline.py as private
functions (_contact_error, _check_anchor, _stage_controlling), while the
calibration scripts (measure_noise_floor.py) and the comments of three other
modules depended on them by name. A private function that other files call is
an interface nobody declared. Here it is declared:

    locate_contact(error_analysis, joints)            -> (deviations, ContactAnchor)
    check_anchor(anchor, true_contact_offset, kept_offsets, fps)
    plan_corrections(error_analyses, fps, true_contact_offsets, kept_offsets)
                                                      -> [control_output dict]
    ContactAnchor.from_dict(stored).unreliable        what readers ask

Everything here is pure: data in, data out, no database, no video. pipeline.py
owns stage order and persistence; this module owns what the numbers mean.

The stored shape of `control_output["anchor"]` is unchanged by the move, so
results written before it read the same. tests/test_golden.py holds that.
"""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import config
from config import CONTACT_SMOOTHING_STEPS, CONTACT_WINDOW_FRACTION


# --------------------------------------------------------------------------
# The anchor
# --------------------------------------------------------------------------

# Persisted key order, kept as it was when the anchor was a bare dict.
_ANCHOR_KEYS = (
    "anchor",
    "fallback_reason",
    "aggregation",
    "reference_contact_index",
    "window_half_samples",
    "path_steps",
    "user_frame_offsets",
    "peak_by_joint",
    "excluded_joints",
    "max_drift_seconds",
    "true_contact_offset",
    "anchor_centre_offset",
    "drift_frames",
    "drift_seconds",
    "reliable",
    "unreliable_reason",
)


@dataclass
class ContactAnchor:
    """
    Where the contact deviation was read, and whether that place is trusted.

    `anchor` is "contact" when the reference's contact sample was found on the
    alignment path, or "path_mean" when it was not (fallback_reason says why).
    The two are different quantities and must never share a field silently.

    Indices in path_steps are DTW path steps; user_frame_offsets and
    peak_by_joint[*]["user_frame_offset"] are DENSE indices (frames with an
    unusable joint removed), not frame offsets. check_anchor maps them back
    through kept_offsets before comparing them with a frame.

    reliable is three-valued on purpose: True (drift measured, within limit),
    False (measured, beyond limit: the swing gets no score or advice), None
    (could not be measured; nothing downstream suppresses on None).
    """

    anchor: str
    fallback_reason: Optional[str] = None
    aggregation: Optional[str] = None
    reference_contact_index: Optional[int] = None
    window_half_samples: Optional[int] = None
    path_steps: Optional[List[int]] = None
    user_frame_offsets: Optional[List[int]] = None
    peak_by_joint: Optional[Dict[str, Dict[str, Any]]] = None
    # DEVLOG design gap 17: MPC joints with no deviation to read (excluded by
    # DTW, or no path step in the window). They still enter the solver at
    # zero so the other joints get a plan, but are marked, never passed off
    # as "no deviation".
    excluded_joints: List[str] = field(default_factory=list)
    max_drift_seconds: Optional[float] = None
    true_contact_offset: Optional[int] = None
    anchor_centre_offset: Optional[float] = None
    drift_frames: Optional[float] = None
    drift_seconds: Optional[float] = None
    reliable: Optional[bool] = None
    unreliable_reason: Optional[str] = None
    # Whether check_anchor has run. Decides whether `reliable` (which can
    # legitimately be None) and max_drift_seconds are written out.
    checked: bool = False

    @property
    def unreliable(self) -> bool:
        """True only when drift was MEASURED and exceeded the limit."""
        return self.reliable is False

    def to_dict(self) -> Dict[str, Any]:
        """The persisted form. Absent rather than null for unset fields."""
        out: Dict[str, Any] = {}
        for key in _ANCHOR_KEYS:
            value = getattr(self, key)
            if key in ("reliable", "max_drift_seconds"):
                if self.checked:
                    out[key] = value
            elif key == "excluded_joints":
                if value:
                    out[key] = list(value)
            elif value is not None:
                out[key] = value
        return out

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ContactAnchor":
        """
        Read a stored anchor, including ones written before this class
        existed. An empty or missing anchor reads as an unchecked path_mean,
        which is never `unreliable`: absence of evidence suppresses nothing.
        """
        data = data or {}
        kwargs = {k: data[k] for k in _ANCHOR_KEYS if k in data}
        kwargs.setdefault("anchor", "path_mean")
        kwargs["excluded_joints"] = list(kwargs.get("excluded_joints") or [])
        return cls(checked="reliable" in data, **kwargs)


# --------------------------------------------------------------------------
# Aggregation primitives
# --------------------------------------------------------------------------

# CONTACT_WINDOW_FRACTION and CONTACT_SMOOTHING_STEPS live in config.py, which
# records how each was chosen from measured curves rather than argued for.
# They are imported rather than redeclared here: main.py once redeclared
# UPLOAD_DIR and MAX_UPLOAD_BYTES locally, which made config only nominally the
# single source of truth, and this is the same mistake one module over.


def smoothed(values: Sequence[float]) -> np.ndarray:
    """Moving average, used only to stop a single bad step being crowned."""
    array = np.asarray(values, dtype=float)
    if array.size < CONTACT_SMOOTHING_STEPS:
        return array
    kernel = np.ones(CONTACT_SMOOTHING_STEPS) / CONTACT_SMOOTHING_STEPS
    return np.convolve(array, kernel, mode="same")


def signed_extremum(values: Sequence[float]) -> Tuple[float, Optional[int]]:
    """
    The value furthest from zero, WITH its sign, and its index.

    Signed rather than absolute because the sign is the actionable half: an
    elbow 16 deg over the reference and one 16 deg under it call for opposite
    corrections, and MPC consumes a signed error.
    """
    array = np.asarray(values, dtype=float)
    if array.size == 0:
        return 0.0, None
    index = int(np.argmax(np.abs(array)))
    return float(array[index]), index


# --------------------------------------------------------------------------
# Contact deviation
# --------------------------------------------------------------------------


def locate_contact(
    error_analysis: Optional[Dict[str, Any]],
    joints: Sequence[str],
) -> Tuple[Dict[str, float], ContactAnchor]:
    """
    Deviation per joint at the CONTACT-aligned part of the alignment path.

    README section 3.4 specifies "current_error: joint angle deviation at
    CURRENT FRAME" — a single instant, and the instant that matters is
    contact, where README section 3.3's primary constraint (elbow 130-150 deg)
    and the largest MPC state weight (Q = 2.0, elbow) both live.

    The previous implementation used the mean over the whole aligned path.
    That is not a smaller version of this — it is a different number, and it
    destroys the signal. The DTW notebook measured swing 1's elbow deviation
    as BIPOLAR: about -10 deg early in the stroke and +16 deg at contact. Their
    mean is near zero, so the controller received ~0.5 deg of error and
    published ~1.2 deg of correction: not "the swing is good" but "the two
    halves cancelled". Any phase-dependent fault, which is most real technique
    faults, is invisible to a path mean.

    Aggregation is the SMOOTHED SIGNED EXTREMUM over the window, not the mean
    and not the median. Measured on all three swings of IMG_7718: the
    contact-phase deviation is a 5-6 step peak, not a plateau and not a
    single-step spike. A median over the window averages the peak away
    (swing 1's elbow: median 2.63 against a true peak of 15.93). A raw
    extremum would crown one noisy step; smoothing first is the check that the
    peak has width — the smoothed value retains 82-88% of the raw extremum on
    all three swings, where a one-step artefact would drop to about a third.

    NOISE FLOOR, which the caller must not forget. The reference's own swing,
    aligned against the reference, should read zero and does not: the residual
    is the per-joint contact noise floor (config.CONTACT_NOISE_FLOOR_DEG,
    measured by measure_noise_floor.py in the deployment image; about 0.7-1.8
    deg since Day 16, and 7-8 deg before Day 14's adaptive filter). It
    concentrates where the angle changes fastest, just after contact, and a
    deviation below it says nothing. Reported alongside the value rather than
    silently thresholded, because the floor is a property of THIS reference and
    would have to be re-measured for another one.

    Falls back to the path mean, and SAYS SO in the returned anchor, when the
    reference carries no contact index or the path does not reach it. A silent
    fallback would leave two different quantities sharing one field name.

    joints: the joints the caller needs a value for (the MPC state). Every one
    of them gets a value; any that had nothing to read is 0.0 AND is listed in
    anchor.excluded_joints (DEVLOG design gap 17), so that a zero which means
    "not measured" can never be read as a zero which means "no deviation".

    Returns: (deviation by joint, ContactAnchor). check_anchor has not run.
    """
    error_analysis = error_analysis or {}
    curve = error_analysis.get("deviation_curve") or {}
    path = error_analysis.get("alignment_path") or []
    contact = error_analysis.get("reference_contact_index")
    n_samples = error_analysis.get("reference_n_samples")

    def finish(values: Dict[str, float], anchor: ContactAnchor):
        for joint in joints:
            if joint not in values:
                values[joint] = 0.0
                anchor.excluded_joints.append(joint)
        return values, anchor

    def by_mean(reason: str):
        values: Dict[str, float] = {}
        anchor = ContactAnchor(anchor="path_mean", fallback_reason=reason)
        for joint, series in curve.items():
            if series:
                values[joint] = float(np.mean(series))
        return finish(values, anchor)

    if not curve or not path:
        return by_mean("no deviation curve or alignment path")
    if contact is None:
        return by_mean("reference carries no contact_index")

    # path entries are (user_index, reference_index); the reference side is
    # what the contact index is expressed in.
    reference_steps = [int(pair[1]) for pair in path]
    if not (min(reference_steps) <= contact <= max(reference_steps)):
        return by_mean(
            f"contact sample {contact} outside the aligned reference range "
            f"[{min(reference_steps)}, {max(reference_steps)}]"
        )

    half = 5
    if n_samples:
        half = max(1, int(round(CONTACT_WINDOW_FRACTION * n_samples)))

    steps = [k for k, j in enumerate(reference_steps) if abs(j - contact) <= half]
    if not steps:
        # A reference sample can be skipped by the warping path, so an exact
        # match is not guaranteed even when contact is inside the range.
        steps = [min(range(len(reference_steps)),
                     key=lambda k: abs(reference_steps[k] - contact))]

    values: Dict[str, float] = {}
    peaks: Dict[str, Dict[str, Any]] = {}
    for joint, series in curve.items():
        picked = [float(series[k]) for k in steps if k < len(series)]
        if not picked:
            continue  # nothing to read: excluded by finish(), not zeroed
        value, offset = signed_extremum(smoothed(picked))
        values[joint] = value
        if offset is not None:
            step = steps[offset]
            peaks[joint] = {
                "path_step": int(step),
                "user_frame_offset": int(path[step][0]),
                "reference_sample": int(reference_steps[step]),
                # Unsmoothed value at the same step, so the report can show how
                # much of the number came from the smoothing.
                "raw": float(series[step]) if step < len(series) else None,
            }

    user_indices = [int(path[k][0]) for k in steps]
    anchor = ContactAnchor(
        anchor="contact",
        aggregation=(f"signed extremum of a {CONTACT_SMOOTHING_STEPS}-step "
                     f"moving average"),
        reference_contact_index=int(contact),
        window_half_samples=int(half),
        path_steps=[int(steps[0]), int(steps[-1])],
        user_frame_offsets=[min(user_indices), max(user_indices)],
        # Where each joint's extremum actually landed. A mis-anchored window is
        # only detectable by comparing this against the swing's own peak_frame,
        # so it has to be persisted rather than recomputed.
        peak_by_joint=peaks,
    )
    return finish(values, anchor)


def check_anchor(
    anchor: ContactAnchor,
    true_contact_offset: Optional[int],
    kept_offsets: Optional[Sequence[int]],
    fps: Optional[float],
) -> ContactAnchor:
    """
    Compare where DTW put contact with where the swing says contact was, and
    record the verdict on `anchor` (DEVLOG design gap 14).

    DTW never sees where contact is; it aligns four angle curves. On a whole
    swing that works well (within 0.5-3.5 frames on five swings of two clips).
    On a swing whose takeback is truncated by the clip edge, the path shifts
    and the window lands in the follow-through: IMG_7704 swing 0 was 46.5
    frames late and still produced four confident recommendations. The
    numbers needed to catch that were computed and printed by
    check_control.py, and nothing acted on them.

    true_contact_offset is the wrist-speed peak relative to the segment start,
    which is what segments are built around. anchor.user_frame_offsets is in
    DTW's DENSE index space, where frames with an unusable joint have been
    dropped, so it is mapped back through kept_offsets before comparing.
    Without that mapping the comparison is only right on clips that drop no
    frames, which is exactly the kind of fallback that looks correct on the
    one clip it was tested on.

    Sets: true_contact_offset, anchor_centre_offset, drift_frames,
    drift_seconds, max_drift_seconds and `reliable`. `reliable` is False only
    when the drift was measured and exceeds the limit; when it cannot be
    measured it is None, and nothing downstream suppresses on None.
    Mutates and returns the same anchor.
    """
    anchor.checked = True
    anchor.max_drift_seconds = float(config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS)
    offsets = anchor.user_frame_offsets
    if (anchor.anchor != "contact" or not offsets
            or true_contact_offset is None or not fps):
        anchor.reliable = None
        return anchor

    lo, hi = int(offsets[0]), int(offsets[1])
    if kept_offsets:
        if not (0 <= lo < len(kept_offsets) and 0 <= hi < len(kept_offsets)):
            anchor.reliable = None
            anchor.unreliable_reason = (
                "anchor window outside the kept-frame mapping"
            )
            return anchor
        lo, hi = int(kept_offsets[lo]), int(kept_offsets[hi])

    centre = (lo + hi) / 2.0
    drift_frames = abs(centre - float(true_contact_offset))
    drift_seconds = drift_frames / float(fps)
    anchor.true_contact_offset = int(true_contact_offset)
    anchor.anchor_centre_offset = centre
    anchor.drift_frames = drift_frames
    anchor.drift_seconds = drift_seconds
    anchor.reliable = bool(
        drift_seconds <= config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS
    )
    if not anchor.reliable:
        anchor.unreliable_reason = (
            f"the aligned contact window sits {drift_seconds:.2f} s from the "
            f"swing's own contact (limit "
            f"{config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS:.2f} s)"
        )
    return anchor


# --------------------------------------------------------------------------
# Control
# --------------------------------------------------------------------------


def solve_with_timeout(mpc, current_error, timeout_seconds: float = 10.0):
    """
    Wall-clock timeout around a single MPC solve.

    Does NOT use ThreadPoolExecutor as a context manager: `with ... as ex:`
    calls ex.__exit__() -> ex.shutdown(wait=True) on exit, which blocks until
    the submitted thread finishes — including a thread that is genuinely
    hung, which defeats the entire point of the timeout. shutdown(wait=False)
    lets a hung thread leak (harmless: it dies with the process) instead of
    blocking the caller forever.
    """
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = ex.submit(mpc.solve_plan, current_error)
    try:
        result = future.result(timeout=timeout_seconds)
    except concurrent.futures.TimeoutError:
        ex.shutdown(wait=False)
        raise TimeoutError(
            f"MPC solve exceeded {timeout_seconds}s for error={current_error}. "
            "This should be numerically impossible for a 4-joint, 10-step "
            "problem (independently verified in isolation) — if this "
            "fires, it points to an environment-level issue (likely a "
            "BLAS/threading deadlock specific to running scipy inside a "
            "background thread) rather than the optimisation itself. "
            "Check that main.py's single-threaded BLAS env vars are set "
            "before any other import."
        )
    else:
        ex.shutdown(wait=False)
        return result


def plan_corrections(
    error_analyses: Sequence[Optional[Dict[str, Any]]],
    fps: Optional[float],
    true_contact_offsets: Optional[Sequence[Optional[int]]] = None,
    kept_offsets: Optional[Sequence[Optional[Sequence[int]]]] = None,
) -> List[Dict[str, Any]]:
    """
    MPC correction targets, one solve per swing: the control_output dict that
    is stored on each Swing.

    current_error is the deviation at the contact-aligned path window — see
    locate_contact. This closes the half of DEVLOG design gap 1 that the
    control stage depends on: the gate is still phase-blind, but the
    controller is no longer averaging contact away.

    fps is passed to SwingMPC even though the default (angle-unit) dynamics do
    not use it, so that flipping dt_in_dynamics=True to reproduce pre-design-
    gap-10 numbers needs no change at this call site.

    true_contact_offsets / kept_offsets: per swing, in the same order, for the
    contact-anchor drift check (check_anchor). Optional; without them the
    drift is recorded as unmeasured and nothing is suppressed.

    Returns: one control output dict per swing, in the order given.
    """
    import mpc_controller
    import scorer

    mpc = mpc_controller.SwingMPC(dt=1.0 / fps if fps else 1.0 / 30)
    outputs = []
    for index, error in enumerate(error_analyses):
        current_error, anchor = locate_contact(error, mpc.joints)
        check_anchor(
            anchor,
            true_contact_offsets[index] if true_contact_offsets else None,
            kept_offsets[index] if kept_offsets else None,
            fps,
        )

        # A joint with nothing to read (DEVLOG design gap 17) enters the solve
        # at zero, so the OTHER joints still get a plan: a correct
        # recommendation for three joints is more useful than none. Its target
        # is marked `excluded`, and scorer.classify_joint reports it as not
        # assessed instead of as "no deviation".
        plan = solve_with_timeout(mpc, current_error)

        targets = {}
        for joint in mpc.joints:
            target = {
                "current_deviation": current_error[joint],
                # Degrees of joint angle, not degrees per frame: B = -I,
                # so applying this value changes the deviation by exactly
                # this value (mpc_controller, design gap 10).
                "recommended_correction": plan["correction"][joint],
                # True means the action is pinned at the bound and only
                # its SIGN is informative (design gap 9). The report must
                # present direction only for these.
                "saturated": plan["saturated"][joint],
                # The identity-swing residual for this joint AT THE TIME
                # OF ANALYSIS. Stored as a snapshot because the report is
                # derived at read time: scorer.classify_joint reads this
                # value, so a later recalibration does not silently
                # re-judge old results. The significance decision itself
                # is made only in scorer.classify_joint, never here.
                "noise_floor": scorer.noise_floor_for(joint),
            }
            if joint in anchor.excluded_joints:
                target["excluded"] = True
            targets[joint] = target

        outputs.append({
            # Named first because it is what the rest of this dict means:
            # a correction anchored at contact and one averaged over the whole
            # path are different quantities.
            "anchor": anchor.to_dict(),
            "model": plan["model"],
            "solver_ok": plan["solver_ok"],
            "solver_message": plan["solver_message"],
            "mpc_targets": targets,
            # Sorted by the size of the deviation rather than by the
            # Q-weighted cost the solver actually minimises. feedback.py does
            # NOT use this list (it filters by significance first); it is kept
            # for diagnostics and for results that predate that rule.
            "priority": sorted(
                mpc.joints, key=lambda j: abs(current_error[j]), reverse=True
            ),
            # README section 3.6 Layer 3's "predicted improvement curve if
            # targets are followed". This is the MODEL's own rollout under the
            # returned plan, so it is a statement about the controller, not a
            # prediction about the athlete — under A = I, B = -I it necessarily
            # reaches zero, which is a property of the linearisation and not
            # evidence about anything.
            "predicted_improvement": {
                "per_joint": plan["predicted_error"],
                "norm": [
                    float(np.linalg.norm([step[j] for j in mpc.joints]))
                    for step in plan["predicted_error"]
                ],
                "horizon": mpc.N,
            },
        })
    return outputs
