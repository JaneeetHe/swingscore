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

STATUS: perception is implemented. Filtering, alignment and control still raise
NotImplementedError, so a full run ends as FAILED at the filtering stage. That
is the expected Phase 2 outcome, not a bug — it proves the
upload -> task row -> background task -> perception path works end to end.
Pass stop_after=TaskStage.PERCEIVING to complete with perception-only results.
"""

import traceback
from typing import Optional
import numpy as np
import concurrent.futures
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
    segments = analyzer.detect_swings(frames, meta["fps"])
    peaks = analyzer.describe_peaks(frames, meta["fps"])

    if not segments:
        raise ValueError(
            "No swings detected. The video may be too short, too dark, or the "
            "player may not be fully visible."
        )

    return frames, meta, segments, peaks


def _stage_filtering(raw_frames, fps):
    """
    Kalman filter bank: 6 joints x 3 axes (x, y, z) = 18 filters.

    Not 12 as README section 3.1 says — that figure predates the move to
    pose_world_landmarks. The three axes must not share noise parameters; R on
    z is higher than on x and y.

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

    results = []
    all_filtered = []
    for start, end in segments:
        raw_series = trajectory_aligner.raw_angle_series(
            filtered_frames, start, end, side=side
        )
        filtered_series = trajectory_aligner.filtered_angle_series(
            filtered_frames, start, end, side=side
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
        }

        alignment = trajectory_aligner.align_trajectories(filtered_series, reference)
        error_analysis = {
            # First, because it is the only key that says what these numbers
            # were computed against.
            "reference_id": reference_id,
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
    future = ex.submit(mpc.solve_dict, current_error)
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


def _stage_controlling(error_analyses, fps, side="right"):
    """
    MPC correction target generation, one solve per swing.

    current_error is the MEAN deviation per joint across the full aligned
    path, not the deviation at a single contact frame. README section 3.4
    literally says "current_error: joint angle deviation at CURRENT FRAME",
    which implies a single instant (presumably contact) — but no phase
    segmentation exists yet (DEVLOG design gap 1 is still open), so there is
    no principled way to pick "the contact-aligned path step" over any other
    step yet. The mean is a documented v1 simplification: once phase
    segmentation exists, this should change to the deviation at the path
    step aligned to the swing's peak_frame.

    Returns: list of control output dicts, one per swing, in the same order
    as error_analyses.
    """
    import mpc_controller

    mpc = mpc_controller.SwingMPC(dt=1.0 / fps if fps else 1.0 / 30)
    outputs = []
    for error in error_analyses:
        curve = error["deviation_curve"]
        current_error = {
            joint: float(np.mean(values)) if values else 0.0
            for joint, values in curve.items()
        }
        # A joint in MPC_STATE_JOINTS that DTW excluded (joints_excluded —
        # e.g. missing from the reference series) defaults to zero error
        # rather than raising: a correct v1 recommendation for the OTHER
        # joints is more useful than no recommendation at all.
        for joint in mpc.joints:
            current_error.setdefault(joint, 0.0)

        correction = _solve_with_timeout(mpc, current_error)
        outputs.append({
            "mpc_targets": {
                joint: {
                    "current_deviation": current_error[joint],
                    "recommended_correction": correction[joint],
                }
                for joint in mpc.joints
            },
            "priority": sorted(
                mpc.joints, key=lambda j: abs(current_error[j]), reverse=True
            ),
            "predicted_improvement": {},
        })
    return outputs


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------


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


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def run_pipeline(task_id: str, stop_after: Optional[str] = None):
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
    try:
        task = _load_task(db, task_id)
        if task is None:
            return

        # --- Stage 1: perception -------------------------------------------
        _enter(db, task, TaskStage.PERCEIVING)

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
        control_outputs = _stage_controlling(error_analyses, meta["fps"])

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

        _enter(db, task, TaskStage.DONE)

    except Exception as exc:  # noqa: BLE001 — must never leave task hanging
        traceback.print_exc()
        try:
            db.rollback()
            task = _load_task(db, task_id)
            if task is not None:
                # The stage where it failed is included in the message, because
                # set_stage(FAILED) overwrites `stage` itself.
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