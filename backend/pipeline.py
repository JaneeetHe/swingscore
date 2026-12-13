"""
Pipeline orchestrator.

This is the only module that knows the ORDER of the analysis stages. Individual
algorithm modules (analyzer, kalman_filter, trajectory_aligner, mpc_controller,
scorer, feedback) stay pure: they take data and return data, and never touch the
database.

Runs in a background thread, so it opens its own session rather than reusing the
request-scoped one.

Stage ENTRY PROGRESS is not defined here — models.STAGE_PROGRESS owns it, and
`task.set_stage()` applies it. This module previously carried a second set of
numbers that disagreed with that table (entering FILTERING at 45 while the table
said 40), so the meaning of the progress bar depended on which file you read.

STATUS: all four stages are implemented and run end to end (DEVLOG Day 10).
Pass stop_after=TaskStage.PERCEIVING to skip Phase 3 and complete with
perception-only results — a 4K clip costs minutes of MediaPipe time and there
is no reason to spend it when only segmentation is being checked.

The numbers downstream of _stage_aligning are only as meaningful as
backend/reference/forehand.json. The active reference is a SELF-baseline
(IMG_7718 swing 0), so dtw_distance and every MPC correction derived from it
measure similarity to one of this player's own strokes, NOT correctness of
technique. error_analysis["reference_id"] records which reference produced
each number.
"""

import gzip
import json
import os
import subprocess
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import numpy as np
import concurrent.futures

import config
from config import (
    CONTACT_NOISE_FLOOR_DEFAULT_DEG,
    CONTACT_NOISE_FLOOR_DEG,
    CONTACT_SMOOTHING_STEPS,
    CONTACT_WINDOW_FRACTION,
)
from database import SessionLocal
from models import (
    PERCEIVE_PROGRESS_END,
    STAGE_PROGRESS,
    Swing,
    Task,
    TaskStage,
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _load_task(db, task_id: str) -> Optional[Task]:
    """
    Fetch a task by primary key.

    The column is `id`, not `task_id` — `task_id` is the WIRE format name,
    produced by to_status_dict() / to_result_dict(). Writing
    `Task.task_id == task_id` raises AttributeError, and because the same
    expression also appeared in the error handler, a single failure used to
    raise a second exception that swallowed the first and left the task stuck
    in PROCESSING forever.
    """
    return db.get(Task, task_id)


def _enter(db, task: Task, stage: TaskStage) -> None:
    """Advance to a stage at its canonical entry progress and commit."""
    task.set_stage(stage)
    db.commit()


def _progress(db, task: Task, value: int) -> None:
    """Report sub-progress within the current stage."""
    task.progress = max(0, min(100, value))
    db.commit()


# --------------------------------------------------------------------------
# Stages
# --------------------------------------------------------------------------


def _stage_perceiving(video_path, on_progress=None):
    """
    MediaPipe joint extraction, gap interpolation, and swing segmentation.

    Returns: (frames, meta, segments, peaks)
    """
    import analyzer

    frames, meta = analyzer.extract_landmarks(
        video_path, progress_callback=on_progress
    )

    # fps is required: the interpolation budget is expressed in seconds and
    # converted per clip, so the same constant behaves correctly at 29 and
    # 60 fps.
    frames = analyzer.interpolate_missing(frames, meta["fps"])

    # Landmark gate (DEVLOG gap 18), on the frames already extracted, so
    # MediaPipe never runs twice. Before segmentation: a clip whose arm is
    # hidden through contact must not reach DTW at all.
    import qualification
    gate = qualification.check_landmarks(frames, meta["fps"])
    if not gate.passed:
        print("[qualification] landmark gate failed: " + " | ".join(gate.failures))
    gate.raise_if_failed()

    segments = analyzer.detect_swings(frames, meta["fps"])
    peaks = analyzer.describe_peaks(frames, meta["fps"])

    if not segments:
        raise qualification.ClipRejected(
            ["No forehand swing was found in the video. It needs at least one "
             "full swing with your whole body in frame."],
            ["detect_swings returned no segments"],
        )

    return frames, meta, segments, peaks


def _stage_filtering(raw_frames, fps):
    """
    Kalman filter bank: 8 joints x 3 axes (x, y, z) = 24 filters.

    Not 12 as README section 3.1 says — that figure predates the move to
    pose_world_landmarks, and 18 (6 joints) predates the Day 10 trunk
    redefinition, which needs left_shoulder and left_hip tracked as well. The
    three axes must not share noise parameters; R on z is higher than on x
    and y.

    Returns: (filtered_frames, rmse)
    """
    import kalman_filter

    return kalman_filter.filter_trajectories(raw_frames, fps)


def _stage_aligning(filtered_frames, segments, side="right"):
    """
    Per-swing joint angle computation + DTW alignment against the reference.

    For each swing this computes BOTH the raw-vs-filtered angle trajectories
    (state_estimation, Layer 1) and the DTW deviation against the reference
    (error_analysis, Layer 2) from the same underlying angle-series pass, to
    avoid recomputing angles twice.

    Requires backend/reference/forehand.json to exist — raises
    FileNotFoundError (via trajectory_aligner.load_reference) if it does not.
    That is the correct failure mode while DEVLOG blocker 2 is open, not a
    bug: it fails for the real reason instead of a generic NotImplementedError.

    Returns: list of (state_estimation_dict, error_analysis_dict) tuples,
    one per segment, in segment order.
    """
    import kalman_filter
    import trajectory_aligner

    reference_doc = trajectory_aligner.load_reference_document()
    reference = reference_doc["joints"]

    # Stamped into every error_analysis below. Without it a dtw_distance cannot
    # be traced to the reference that produced it, so rebuilding the reference
    # silently orphans every earlier result — the numbers keep looking
    # comparable while no longer being comparable.
    #
    # "unversioned" rather than None: a reference built before ids existed is a
    # real, distinguishable state, and a sentinel says so where a null would
    # look like a write that failed.
    reference_id = reference_doc.get("reference_id") or "unversioned"

    # The reference's own contact sample, needed by _stage_controlling to pick
    # the contact-aligned path step rather than averaging the whole path.
    # load_reference_document() is the only place this is available: a bare
    # load_reference() returns just the joint series and dropped these keys,
    # which is the bug DEVLOG Day 11 found at this exact boundary.
    reference_contact_index = reference_doc.get("contact_index")
    reference_n_samples = reference_doc.get("n_samples")
    # Which swing this reference was cut from, so _write_scores can recognise
    # the identity case when the developer's own test clip is the upload. For
    # every other upload these simply never match, which is the point.
    reference_identity = trajectory_aligner.reference_identity(reference_doc)
    if reference_n_samples is None and reference:
        reference_n_samples = len(next(iter(reference.values())))

    results = []
    all_filtered = []
    for start, end in segments:
        raw_series = trajectory_aligner.raw_angle_series(
            filtered_frames, start, end, side=side
        )
        filtered_series, kept_offsets = (
            trajectory_aligner.filtered_angle_series_with_offsets(
                filtered_frames, start, end, side=side
            )
        )
        rmse_by_joint = kalman_filter.swing_rmse(filtered_frames, start, end)
        mean_rmse = (
            float(np.mean(list(rmse_by_joint.values()))) if rmse_by_joint else None
        )

        state_estimation = {
            "raw_trajectories": raw_series,
            "filtered_trajectories": filtered_series,
            "kalman_rmse": mean_rmse,
            "kalman_rmse_by_joint": rmse_by_joint,
            # Which window-relative frame each dense sample came from.
            # _dense drops any frame where some joint is unusable, so without
            # this every index in error_analysis and control_output is a dense
            # index that LOOKS like a frame offset. Nothing noticed because
            # IMG_7718 drops no frames; the overlay renderer is the first
            # consumer that would draw on the wrong frames if it were absent.
            "kept_frame_offsets": kept_offsets,
        }

        alignment = trajectory_aligner.align_trajectories(filtered_series, reference)
        error_analysis = {
            # First, because it is the only key that says what these numbers
            # were computed against.
            "reference_id": reference_id,
            "reference_contact_index": reference_contact_index,
            "reference_n_samples": reference_n_samples,
            "reference_source_video": reference_identity["source_video"],
            "reference_window_frames": reference_identity["window_frames"],
            "dtw_distance": alignment["distance"],
            "deviation_curve": alignment["deviation_curve"],
            "max_deviation": alignment["max_deviation"],
            "alignment_path": alignment["path"],
            "joints_used": alignment["joints_used"],
            "joints_excluded": alignment["joints_excluded"],
        }

        results.append((state_estimation, error_analysis))
        all_filtered.append(filtered_series)

    # Swing-to-swing distances, computed once and stored per swing as that
    # swing's row of the matrix. Storing it row-wise means no new column and no
    # migration (create_all cannot alter tables — DEVLOG design gap 6), and
    # Task.to_result_dict can reassemble the whole matrix at read time from
    # data each swing already owns.
    matrix = trajectory_aligner.pairwise_distances(all_filtered)
    for index, (_state, error) in enumerate(results):
        error["pairwise_distances"] = (
            {str(j): matrix[index][j] for j in range(len(matrix)) if j != index}
            if matrix else {}
        )

    return results


def _consistency_score(swings) -> Optional[float]:
    """
    README section 2's consistency score, computed pairwise rather than against
    the reference.

    README defines it as "the mean DTW distance across all swings, measuring
    stroke repeatability". Those two halves pull apart once you try to
    implement them: the mean distance to the reference does not measure
    repeatability at all. It is dominated by how far the player is from the
    reference, it scores two mutually-identical swings badly if both differ
    from the reference, and it collapses entirely when the reference was built
    from one of these same swings - that swing then scores near zero against
    itself and drags the mean down for a reason unrelated to consistency.
    Observed directly: with the reference taken from swing 0, the three
    distances were 29.4 / 101.5 / 94.8 and the resulting cv was 53%, which
    described the reference's provenance rather than the player.

    The pairwise mean honours the stated PURPOSE, which is the half worth
    keeping, and it is independent of whether the reference is correct,
    present, or drawn from this very video.

    Returns None below two swings: repeatability is undefined for a single
    stroke, and returning a number there would imply evidence that does not
    exist.
    """
    values = []
    for swing in swings:
        row = (swing.error_analysis or {}).get("pairwise_distances") or {}
        for other, distance in row.items():
            # Each unordered pair appears twice in the matrix; count it once.
            if distance is not None and int(other) > swing.swing_index:
                values.append(float(distance))
    if not values:
        return None
    return float(np.mean(values))


def _solve_with_timeout(mpc, current_error, timeout_seconds=10.0):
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
            "This should be numerically impossible for a 3-joint, 10-step "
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


# CONTACT_WINDOW_FRACTION and CONTACT_SMOOTHING_STEPS live in config.py, which
# records how each was chosen from measured curves rather than argued for.
# They are imported rather than redeclared here: main.py once redeclared
# UPLOAD_DIR and MAX_UPLOAD_BYTES locally, which made config only nominally the
# single source of truth, and this is the same mistake one module over.


def _smoothed(values):
    """Moving average, used only to stop a single bad step being crowned."""
    array = np.asarray(values, dtype=float)
    if array.size < CONTACT_SMOOTHING_STEPS:
        return array
    kernel = np.ones(CONTACT_SMOOTHING_STEPS) / CONTACT_SMOOTHING_STEPS
    return np.convolve(array, kernel, mode="same")


def _signed_extremum(values):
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


def _contact_error(error, joints):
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

    NOISE FLOOR, which the caller must not forget. The active reference is
    built from swing 0 of this same clip, so swing 0's deviation against it is
    an identity residual and should be zero. It is not: it reads about 7-8 deg
    at elbow and shoulder, peaking at the same place as the other two swings.
    That is the cost of resampling a 160-frame segment to 200 samples, and it
    concentrates where the angle changes fastest, which is just after contact.
    So roughly 7-8 deg is the per-joint floor at contact on this footage, and a
    deviation below it says nothing. Reported alongside the value rather than
    silently thresholded, because the floor is a property of THIS reference and
    would have to be re-measured for another one.

    Falls back to the path mean, and SAYS SO in the returned metadata, when the
    reference carries no contact index or the path does not reach it. A silent
    fallback would leave two different quantities sharing one field name.

    Returns: (current_error dict, anchor metadata dict)
    """
    curve = error.get("deviation_curve") or {}
    path = error.get("alignment_path") or []
    contact = error.get("reference_contact_index")
    n_samples = error.get("reference_n_samples")

    def by_mean(reason):
        values = {
            joint: float(np.mean(series)) if series else 0.0
            for joint, series in curve.items()
        }
        return values, {"anchor": "path_mean", "fallback_reason": reason}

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

    values = {}
    peaks = {}
    for joint, series in curve.items():
        picked = [float(series[k]) for k in steps if k < len(series)]
        if not picked:
            values[joint] = 0.0
            continue
        value, offset = _signed_extremum(_smoothed(picked))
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
    return values, {
        "anchor": "contact",
        "aggregation": f"signed extremum of a {CONTACT_SMOOTHING_STEPS}-step "
                       f"moving average",
        "reference_contact_index": int(contact),
        "window_half_samples": int(half),
        "path_steps": [int(steps[0]), int(steps[-1])],
        "user_frame_offsets": [min(user_indices), max(user_indices)],
        # Where each joint's extremum actually landed. A mis-anchored window is
        # only detectable by comparing this against the swing's own peak_frame,
        # so it has to be persisted rather than recomputed.
        "peak_by_joint": peaks,
    }


def _check_anchor(anchor, true_contact_offset, kept_offsets, fps):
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
    which is what segments are built around. anchor["user_frame_offsets"] is in
    DTW's DENSE index space, where frames with an unusable joint have been
    dropped, so it is mapped back through kept_offsets before comparing.
    Without that mapping the comparison is only right on clips that drop no
    frames, which is exactly the kind of fallback that looks correct on the
    one clip it was tested on.

    Adds to anchor: true_contact_offset, anchor_centre_offset, drift_frames,
    drift_seconds, max_drift_seconds and `reliable`. `reliable` is False only
    when the drift was measured and exceeds the limit; when it cannot be
    measured it is None, and nothing downstream suppresses on None.
    """
    anchor["max_drift_seconds"] = float(config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS)
    offsets = anchor.get("user_frame_offsets")
    if (anchor.get("anchor") != "contact" or not offsets
            or true_contact_offset is None or not fps):
        anchor["reliable"] = None
        return anchor

    lo, hi = int(offsets[0]), int(offsets[1])
    if kept_offsets:
        if not (0 <= lo < len(kept_offsets) and 0 <= hi < len(kept_offsets)):
            anchor["reliable"] = None
            anchor["unreliable_reason"] = (
                "anchor window outside the kept-frame mapping"
            )
            return anchor
        lo, hi = int(kept_offsets[lo]), int(kept_offsets[hi])

    centre = (lo + hi) / 2.0
    drift_frames = abs(centre - float(true_contact_offset))
    drift_seconds = drift_frames / float(fps)
    anchor["true_contact_offset"] = int(true_contact_offset)
    anchor["anchor_centre_offset"] = centre
    anchor["drift_frames"] = drift_frames
    anchor["drift_seconds"] = drift_seconds
    anchor["reliable"] = bool(
        drift_seconds <= config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS
    )
    if not anchor["reliable"]:
        anchor["unreliable_reason"] = (
            f"the aligned contact window sits {drift_seconds:.2f} s from the "
            f"swing's own contact (limit "
            f"{config.CONTACT_ANCHOR_MAX_DRIFT_SECONDS:.2f} s)"
        )
    return anchor


def _floor_for(joint: str) -> float:
    """Measured identity residual for a joint, or the conservative default."""
    if isinstance(CONTACT_NOISE_FLOOR_DEG, dict):
        return float(CONTACT_NOISE_FLOOR_DEG.get(
            joint, CONTACT_NOISE_FLOOR_DEFAULT_DEG))
    return float(CONTACT_NOISE_FLOOR_DEG)


def _stage_controlling(error_analyses, fps, side="right",
                       true_contact_offsets=None, kept_offsets=None):
    """
    MPC correction target generation, one solve per swing.

    current_error is the deviation at the contact-aligned path window — see
    _contact_error. This closes the half of DEVLOG design gap 1 that the
    control stage depends on: the gate is still phase-blind, but the
    controller is no longer averaging contact away.

    fps is passed to SwingMPC even though the default (angle-unit) dynamics do
    not use it, so that flipping dt_in_dynamics=True to reproduce pre-design-
    gap-10 numbers needs no change at this call site.

    true_contact_offsets / kept_offsets: per swing, in the same order, for the
    contact-anchor drift check (_check_anchor). Optional so the debug scripts
    that call this stage directly keep working; without them the drift is
    recorded as unmeasured and nothing is suppressed.

    Returns: list of control output dicts, one per swing, in the same order
    as error_analyses.
    """
    import mpc_controller

    mpc = mpc_controller.SwingMPC(dt=1.0 / fps if fps else 1.0 / 30)
    outputs = []
    for index, error in enumerate(error_analyses):
        current_error, anchor = _contact_error(error, mpc.joints)
        _check_anchor(
            anchor,
            true_contact_offsets[index] if true_contact_offsets else None,
            kept_offsets[index] if kept_offsets else None,
            fps,
        )

        # A joint in MPC_STATE_JOINTS that DTW excluded (joints_excluded —
        # e.g. missing from the reference series) defaults to zero error
        # rather than raising: a correct v1 recommendation for the OTHER
        # joints is more useful than no recommendation at all.
        for joint in mpc.joints:
            current_error.setdefault(joint, 0.0)

        plan = _solve_with_timeout(mpc, current_error)

        outputs.append({
            # Named first because it is what the rest of this dict means:
            # a correction anchored at contact and one averaged over the whole
            # path are different quantities.
            "anchor": anchor,
            "model": plan["model"],
            "solver_ok": plan["solver_ok"],
            "solver_message": plan["solver_message"],
            "mpc_targets": {
                joint: {
                    "current_deviation": current_error[joint],
                    # Degrees of joint angle, not degrees per frame: B = -I,
                    # so applying this value changes the deviation by exactly
                    # this value (mpc_controller, design gap 10).
                    "recommended_correction": plan["correction"][joint],
                    # True means the action is pinned at the bound and only
                    # its SIGN is informative (design gap 9). The report must
                    # present direction only for these.
                    "saturated": plan["saturated"][joint],
                    # The identity-swing residual for this joint. Carried into
                    # the result rather than applied as a filter here: the
                    # report needs to distinguish "no fault" from "a fault too
                    # small to distinguish from noise", and a value silently
                    # zeroed at this layer cannot say which it was.
                    "noise_floor": _floor_for(joint),
                    "above_noise_floor": bool(
                        abs(current_error[joint]) > _floor_for(joint)
                    ),
                }
                for joint in mpc.joints
            },
            # Sorted by the size of the deviation rather than by the
            # Q-weighted cost the solver actually minimises: this list is
            # shown to a player, and "your biggest error" is the ordering a
            # player can act on. Q's ordering is already visible in the
            # correction magnitudes.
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


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------


def _stage_rendering(db, task: Task, filtered_frames, fps, swings) -> None:
    """
    Render one overlay clip per swing (README section 3.5).

    A render failure does NOT fail the task. Every number a report needs is
    already committed by the time this runs, and throwing away a completed
    analysis because an encoder was missing would be the wrong trade. The
    reason is recorded and the report simply has no video.

    Diagnostics land in perception_meta because Swing has no column for them
    and create_all cannot add one (DEVLOG design gap 6). That is a compromise,
    not a home: they belong in a proper column once Alembic exists. The URL
    itself needs no storage at all — Swing.overlay_url derives it from the
    filename, the same read-time pattern as Task.summary_detail.
    """
    import overlay

    payload = []
    for swing in swings:
        state = swing.state_estimation or {}
        error = swing.error_analysis or {}
        payload.append({
            "swing_index": swing.swing_index,
            "start": swing.start_frame,
            "end": swing.end_frame,
            "peak_frame": swing.peak_frame,
            "angles": state.get("filtered_trajectories") or {},
            "kept_offsets": state.get("kept_frame_offsets"),
            "alignment_path": error.get("alignment_path") or [],
            "deviation_curve": error.get("deviation_curve") or {},
            "dtw_distance": error.get("dtw_distance"),
            "anchor": (swing.control_output or {}).get("anchor") or {},
            "score": swing.score or {},
        })

    meta = dict(task.perception_meta or {})
    try:
        results = overlay.render_swing_overlays(
            task.video_path,
            filtered_frames,
            fps,
            payload,
            config.OUTPUT_DIR,
            task.id,
        )
        meta["overlay"] = {
            "clips": len(results),
            "codecs": sorted({r["codec"] for r in results}),
            # False means the file downloads fine and shows a black box in a
            # <video> element, because OpenCV fell back to MPEG-4 Part 2 and
            # no ffmpeg was on PATH. Recorded because that looks like a
            # rendering bug and is not one.
            "browser_safe": all(r["browser_safe"] for r in results),
            # False means kept_frame_offsets was missing — a task analysed
            # before that field existed — so the renderer used the identity
            # map and the marks are only right if no frame was dropped.
            "index_mapped": all(r["index_mapped"] for r in results),
        }
    except Exception as exc:  # noqa: BLE001 — a missing video is not a failed analysis
        traceback.print_exc()
        meta["overlay"] = {"error": f"{type(exc).__name__}: {exc}"}

    task.perception_meta = meta
    db.commit()


def _peak_for(segment, peaks) -> Optional[int]:
    """
    The speed peak a segment was built around.

    Segments are a fixed window either side of a peak, so the peak is the only
    frame in the window whose position is meaningful — it is contact. Storing
    it means Phase 3 does not have to re-derive it, and the report can label
    the contact frame without recomputing the speed signal.
    """
    start, end = segment
    for p in peaks:
        if start <= p["peak_frame"] <= end:
            return int(p["peak_frame"])
    return None


def _write_perception(db, task: Task, meta, segments, peaks, frames) -> None:
    """
    Persist perception output into the real schema.

    There is no result_json blob on Task — video-level values go into typed
    columns, per-swing values into Swing rows, and the remaining diagnostic
    fields into perception_meta. An earlier version of this module called a
    `task.set_result()` that does not exist; the line had simply never been
    reached before today.
    """
    task.fps = meta["fps"]
    task.frame_count = meta["frame_count"]
    task.detection_rate = meta["detection_rate"]
    task.swing_count = len(segments)
    task.perception_meta = {
        "source_resolution": f"{meta['source_width']}x{meta['source_height']}",
        "working_resolution": f"{meta['width']}x{meta['height']}",
        "rotation": meta["rotation"],
        "interpolated_frames": sum(1 for f in frames if f.get("interpolated")),
    }

    # Re-running a task must not accumulate duplicate rows; the unique
    # constraint on (task_id, swing_index) would reject the second attempt.
    for existing in list(task.swings):
        db.delete(existing)
    db.flush()

    for index, (start, end) in enumerate(segments):
        swing = Swing(
            task_id=task.id,
            swing_index=index,
            start_frame=int(start),
            end_frame=int(end),
            peak_frame=_peak_for((start, end), peaks),
        )
        swing.sync_denormalised_fields()
        db.add(swing)

    db.commit()


def _write_scores(db, task: Task, swings) -> None:
    """
    Composite score for every swing.

    Only the SCORE is written. The three-layer feedback and the video summary
    are pure functions of the score and the JSON blobs the swings already own,
    so they are derived at read time in models.py rather than stored — the same
    reasoning models.consistency_detail() records for itself. A stored copy of
    a derived value is a second version that can fall out of step with the
    first, and it would need a column that create_all cannot add to an existing
    database (DEVLOG design gap 6).

    sync_denormalised_fields is called again here: the assemble loop already
    ran it, but score_total and score_level are mirrored out of `score`, which
    did not exist yet at that point.

    The reference is a fixed asset shared by every upload, so for a normal user
    NO swing is the baseline and this check never fires. It exists for the one
    case where the upload happens to be the clip the reference was built from —
    currently IMG_7718, the only qualifying footage available — where that
    swing's deviation is an identity residual and a score for it would be a
    tautology. Both the source video and the frame window must agree; see
    scorer.is_reference_swing for why the window alone is not enough.
    """
    import scorer

    for swing in swings:
        error_analysis = swing.error_analysis or {}
        is_reference = scorer.is_reference_swing(
            error_analysis,
            task.original_filename,
            swing.start_frame,
            swing.end_frame,
        )
        score = scorer.score_swing(
            swing.swing_index,
            error_analysis,
            swing.control_output,
            is_reference_swing=is_reference,
        )
        score["swing_index"] = swing.swing_index
        swing.score = score
        swing.sync_denormalised_fields()

    db.commit()


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


# One analysis at a time. MediaPipe on a 4K clip plus a full second decode for
# the overlay is the whole of a small server's memory; two at once is how a
# beta box gets its process killed mid-analysis and loses both. Uploads are
# still accepted while one runs: the extra tasks wait here, in stage QUEUED,
# which the progress page already shows. Not FIFO-guaranteed, which is fine
# for a handful of beta users.
_ANALYSIS_LOCK = threading.Lock()


def run_pipeline(task_id: str, stop_after: Optional[str] = None):
    """Entry point for POST /api/upload: _run_pipeline_locked, one at a time."""
    with _ANALYSIS_LOCK:
        _run_pipeline_locked(task_id, stop_after)


def _git_commit() -> Optional[str]:
    """The code version an archive was produced by, best effort.

    Railway sets RAILWAY_GIT_COMMIT_SHA; SWINGSCORE_GIT_COMMIT can be set
    anywhere else. Falls back to asking git, which works in a checkout and not
    in an image without .git, where it returns None rather than failing.
    """
    for name in ("SWINGSCORE_GIT_COMMIT", "RAILWAY_GIT_COMMIT_SHA"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() or None
    except Exception:
        return None


def _archive_landmarks(task: Task, raw_frames, meta) -> Optional[Path]:
    """
    Write the per-frame landmarks of a consented upload to
    LANDMARK_DIR/{task_id}.json.gz.

    This is the research dataset, so it records what produced it: code commit,
    MediaPipe version, reference id, consent wording version. Without those an
    archive cannot be told apart from one made by a different pipeline, which
    is the Windows-versus-Linux difference found on Dec 13 in a new place.

    Stores the 3D world landmarks and visibilities after gap interpolation,
    which is what every later stage consumes. No image data and no 2D pixel
    positions, so no face. Rounded to 0.1 mm and 1e-4 visibility.
    """
    try:
        from importlib.metadata import version
        mediapipe_version = version("mediapipe")
    except Exception:
        mediapipe_version = None
    try:
        import trajectory_aligner
        reference_id = trajectory_aligner.load_reference_document().get("reference_id")
    except Exception:
        reference_id = None

    frames_out = []
    for f in raw_frames:
        world = f.get("world")
        vis = f.get("visibility")
        frames_out.append({
            "i": f.get("frame_index"),
            "t_ms": f.get("timestamp_ms"),
            "detected": bool(f.get("detected")),
            "interpolated": bool(f.get("interpolated")),
            "world": None if world is None
                     else np.round(np.asarray(world, dtype=float), 4).tolist(),
            "visibility": None if vis is None
                          else np.round(np.asarray(vis, dtype=float), 4).tolist(),
        })

    document = {
        "task_id": task.id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "original_filename": task.original_filename,
        "consent_text_version": task.consent_text_version,
        "versions": {
            "git_commit": _git_commit(),
            "mediapipe": mediapipe_version,
            "reference_id": reference_id,
            "pose_model": Path(config.POSE_MODEL_PATH).name,
        },
        "meta": meta,
        "landmark_layout": "MediaPipe pose, 33 landmarks, world metres, hip-centred",
        "frames": frames_out,
    }
    config.LANDMARK_DIR.mkdir(parents=True, exist_ok=True)
    path = config.LANDMARK_DIR / f"{task.id}.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as out:
        json.dump(document, out, default=float)
    return path


def _run_pipeline_locked(task_id: str, stop_after: Optional[str] = None):
    """
    Full perception -> estimation -> alignment -> control pass for one task.

    Called via BackgroundTasks from POST /api/upload. Any exception is caught
    and recorded on the task row, so a failed video never leaves the task stuck
    in 'processing'.

    stop_after: optional stage VALUE (e.g. "perceiving") to halt at. Passing
    the perceiving stage marks the task DONE with perception-only results
    instead of failing on the unimplemented filtering stage. Useful while
    Phase 3 is open — a 4K clip costs minutes of MediaPipe time, and throwing
    that away on a known NotImplementedError wastes it.
    """
    db = SessionLocal()
    # Read once, at the start, so the finally block can act on them even when
    # the session has been rolled back by a failure.
    video_path = None
    keep_original = True
    try:
        task = _load_task(db, task_id)
        if task is None:
            return
        video_path = task.video_path
        keep_original = bool(task.research_consent)

        # --- Stage 1: perception -------------------------------------------
        _enter(db, task, TaskStage.PERCEIVING)

        # Container and pixel check (DEVLOG gap 18) BEFORE MediaPipe, so a
        # slowed-down, portrait or too-short clip is rejected in seconds
        # instead of after minutes of pose extraction. Not its own TaskStage:
        # that would mean a new enum value and a new progress anchor for a
        # step that finishes inside the perception band's first percent.
        import qualification
        clip = qualification.check_container(task.video_path)
        for warning in clip.warnings:
            print(f"[qualification] warning: {warning}")
        if not clip.passed:
            print("[qualification] container check failed: " + " | ".join(clip.failures))
        clip.raise_if_failed()

        start = STAGE_PROGRESS[TaskStage.PERCEIVING]
        span = PERCEIVE_PROGRESS_END - start
        last = [start]

        def on_progress(fraction: float):
            # Throttled to whole percentage points. extract_landmarks calls
            # back every 10 frames; committing that often would hammer SQLite
            # for no visible benefit.
            pct = start + int(fraction * span)
            if pct > last[0]:
                last[0] = pct
                _progress(db, task, pct)

        raw_frames, meta, segments, peaks = _stage_perceiving(
            task.video_path, on_progress=on_progress
        )

        _enter(db, task, TaskStage.SEGMENTING)
        _write_perception(db, task, meta, segments, peaks, raw_frames)

        # Research archive, consented uploads only. A failure here must not
        # cost the user their report, so it is logged and the analysis goes on.
        if task.research_consent:
            try:
                path = _archive_landmarks(task, raw_frames, meta)
                print(f"[consent] landmarks archived to {path}")
            except Exception:
                traceback.print_exc()

        if stop_after == TaskStage.PERCEIVING.value:
            _enter(db, task, TaskStage.DONE)
            return

        # --- Stage 2: state estimation -------------------------------------
        _enter(db, task, TaskStage.FILTERING)
        filtered_frames, kalman_rmse = _stage_filtering(raw_frames, meta["fps"])

        # --- Stage 3: trajectory alignment ---------------------------------
        _enter(db, task, TaskStage.ALIGNING)
        aligned = _stage_aligning(filtered_frames, segments)
        state_estimations = [s for s, _ in aligned]
        error_analyses = [e for _, e in aligned]

        # --- Stage 4: control planning -------------------------------------
        _enter(db, task, TaskStage.CONTROLLING)
        # The swing's own contact, relative to its segment start: segments
        # are built around the wrist-speed peak. Passed in so the control
        # stage can check where DTW put contact against it (gap 14).
        true_contact_offsets = []
        for segment in segments:
            peak = _peak_for(segment, peaks)
            true_contact_offsets.append(
                None if peak is None else peak - segment[0]
            )
        control_outputs = _stage_controlling(
            error_analyses,
            meta["fps"],
            true_contact_offsets=true_contact_offsets,
            kept_offsets=[s.get("kept_frame_offsets") for s in state_estimations],
        )

        # --- Assemble ------------------------------------------------------
        swings = (
            db.query(Swing)
            .filter(Swing.task_id == task.id)
            .order_by(Swing.swing_index)
            .all()
        )
        for swing, state, error, control in zip(
            swings, state_estimations, error_analyses, control_outputs
        ):
            swing.state_estimation = state
            swing.error_analysis = error
            swing.control_output = control
            swing.sync_denormalised_fields()

        # After sync_denormalised_fields, not before: it is what populates
        # Swing.dtw_distance from the error_analysis blob, and this reads that
        # column rather than reaching back into the JSON.
        task.consistency_score = _consistency_score(swings)

        # --- Scoring and feedback ------------------------------------------
        # Not a pipeline STAGE: no perception, no solving, nothing that can be
        # slow or fail on the data. Adding a stage would mean touching
        # models.STAGE_PROGRESS and the frontend progress page for a step that
        # takes microseconds, and Day 8 already had to fix two progress tables
        # disagreeing with each other.
        _write_scores(db, task, swings)

        # --- Stage 5: overlay rendering ------------------------------------
        # This one IS a stage, unlike scoring: it decodes the video a second
        # time and writes files, so it is slow enough and failure-prone enough
        # that a progress page showing nothing for a minute would be wrong.
        # TaskStage.RENDERING and its 92% anchor already existed in
        # models.STAGE_PROGRESS, unused, waiting for this.
        _enter(db, task, TaskStage.RENDERING)
        _stage_rendering(db, task, filtered_frames, meta["fps"], swings)

        _enter(db, task, TaskStage.DONE)

    except Exception as exc:  # noqa: BLE001 — must never leave task hanging
        traceback.print_exc()
        try:
            db.rollback()
            task = _load_task(db, task_id)
            if task is not None:
                import qualification
                if isinstance(exc, qualification.ClipRejected):
                    # A verdict on the footage, not a bug: the uploader reads
                    # this message, so it carries no stage or exception type.
                    task.fail(exc.user_message())
                else:
                    # The stage where it failed is included in the message,
                    # because set_stage(FAILED) overwrites `stage` itself.
                    failed_at = task.stage.value if task.stage else "unknown"
                    task.fail(f"[{failed_at}] {type(exc).__name__}: {exc}")
                db.commit()
        except Exception:
            # A failure here would otherwise replace the real error with a
            # meaningless one and leave the row in PROCESSING. Print and move
            # on; the original traceback is already on stdout.
            traceback.print_exc()
    finally:
        db.close()
        # No research consent: the original video goes as soon as the analysis
        # ends, whether it succeeded, was rejected or crashed. The overlay
        # clips are already written by then; they show the uploader's own
        # stroke back to them and are not part of the research data.
        if video_path and not keep_original:
            try:
                Path(video_path).unlink(missing_ok=True)
                print(f"[consent] no research consent; deleted {video_path}")
            except Exception:
                traceback.print_exc()