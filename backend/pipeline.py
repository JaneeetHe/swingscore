"""
Pipeline orchestrator.

This is the only module that knows the order of the analysis stages. Individual
algorithm modules (analyzer, kalman_filter, trajectory_aligner, mpc_controller,
scorer, feedback) stay pure: they take data and return data, and never touch the
database.

Runs in a background thread, so it opens its own session rather than reusing the
request-scoped one.

STATUS: skeleton. Each _stage_* function returns placeholder data until the
corresponding algorithm module is implemented (Phase 2-3).
"""

import traceback
from datetime import datetime, timezone

from config import (
    STAGE_ALIGNING,
    STAGE_CONTROLLING,
    STAGE_FILTERING,
    STAGE_PERCEIVING,
)
from database import SessionLocal
from models import Task, TaskStatus


# --------------------------------------------------------------------------
# Progress helper
# --------------------------------------------------------------------------


def _update(db, task, stage=None, progress=None, status=None):
    """Write progress back to the database so GET /api/task/{id} can see it."""
    if stage is not None:
        task.stage = stage
    if progress is not None:
        task.progress = progress
    if status is not None:
        task.status = status
    db.commit()


# --------------------------------------------------------------------------
# Stages — to be implemented in Phase 2-3
# --------------------------------------------------------------------------


def _stage_perceiving(video_path):
    """
    MediaPipe joint extraction + swing segmentation.
    Returns: (raw_frames, meta, segments)
    """
    import analyzer

    frames, meta = analyzer.extract_landmarks(video_path)
    frames = analyzer.interpolate_missing(frames)
    segments = analyzer.detect_swings(frames, meta["fps"])

    if not segments:
        raise ValueError(
            "No swings detected. The video may be too short, too dark, or the "
            "player may not be fully visible."
        )

    return frames, meta, segments


def _stage_filtering(raw_frames):
    """
    Kalman filter bank over 6 joints x 2 axes.
    Returns: (filtered_frames, rmse)
    TODO: implement in kalman_filter.py
    """
    raise NotImplementedError("kalman_filter.filter_trajectories")


def _stage_aligning(filtered_frames, segments):
    """
    Per-swing joint angle computation + DTW alignment against the reference.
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
# Entry point
# --------------------------------------------------------------------------


def run_pipeline(task_id: str):
    """
    Full perception -> estimation -> alignment -> control pass for one task.

    Called via BackgroundTasks from POST /api/upload. Any exception is caught
    and recorded on the task row, so a failed video never leaves the task stuck
    in 'processing'.
    """
    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.task_id == task_id).first()
        if task is None:
            return

        _update(db, task, status=TaskStatus.PROCESSING, progress=0)

        # --- Stage 1: perception -------------------------------------------
        _update(db, task, stage=STAGE_PERCEIVING, progress=5)
        raw_frames, meta, segments = _stage_perceiving(task.video_path)
        _update(db, task, progress=40)

        # --- Stage 2: state estimation -------------------------------------
        _update(db, task, stage=STAGE_FILTERING, progress=45)
        filtered_frames, kalman_rmse = _stage_filtering(raw_frames)
        _update(db, task, progress=60)

        # --- Stage 3: trajectory alignment ---------------------------------
        _update(db, task, stage=STAGE_ALIGNING, progress=65)
        error_analyses = _stage_aligning(filtered_frames, segments)
        _update(db, task, progress=80)

        # --- Stage 4: control planning -------------------------------------
        _update(db, task, stage=STAGE_CONTROLLING, progress=85)
        control_outputs = _stage_controlling(error_analyses)
        _update(db, task, progress=95)

        # --- Assemble ------------------------------------------------------
        result = {
            "task_id": task_id,
            "swing_count": len(segments),
            "consistency_score": None,
            "swings": [],
            "overlay_video_url": None,
        }
        task.set_result(result)
        task.completed_at = datetime.now(timezone.utc)
        _update(db, task, status=TaskStatus.COMPLETED, progress=100)

    except Exception as exc:  # noqa: BLE001 — must never leave task hanging
        db.rollback()
        task = db.query(Task).filter(Task.task_id == task_id).first()
        if task is not None:
            task.status = TaskStatus.FAILED
            task.error_message = f"{type(exc).__name__}: {exc}"
            db.commit()
        traceback.print_exc()
    finally:
        db.close()