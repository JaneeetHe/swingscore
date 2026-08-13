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
    TODO: implement in kalman_filter.py
    """
    raise NotImplementedError("kalman_filter.filter_trajectories")


def _stage_aligning(filtered_frames, segments):
    """
    Per-swing joint angle computation + DTW alignment against the reference.

    BLOCKED: backend/reference/forehand.json is still empty. DTW has nothing to
    align against, so this stage cannot be implemented before a reference
    trajectory exists.

    Returns: list of per-swing error analysis dicts
    TODO: implement in trajectory_aligner.py
    """
    raise NotImplementedError("trajectory_aligner.align_trajectories")


def _stage_controlling(error_analyses):
    """
    MPC correction target generation, one solve per swing.

    Returns: list of per-swing control output dicts
    TODO: implement in mpc_controller.py
    """
    raise NotImplementedError("mpc_controller.SwingMPC.solve")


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
        error_analyses = _stage_aligning(filtered_frames, segments)

        # --- Stage 4: control planning -------------------------------------
        _enter(db, task, TaskStage.CONTROLLING)
        control_outputs = _stage_controlling(error_analyses)

        # --- Assemble ------------------------------------------------------
        # Per-swing payloads are written onto the Swing rows created during
        # perception, then sync_denormalised_fields() mirrors the queryable
        # values (kalman_rmse, dtw_distance, score) out of the JSON blobs.
        #
        # _stage_filtering currently returns whole-clip data rather than a
        # per-swing list, so state_estimation is left for the Phase 3 work that
        # will decide that shape. Writing an empty dict here would look like a
        # successful write of nothing.
        for swing, error, control in zip(
            task.swings, error_analyses, control_outputs
        ):
            swing.error_analysis = error
            swing.control_output = control
            swing.sync_denormalised_fields()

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