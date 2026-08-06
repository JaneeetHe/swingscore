# backend/models.py
"""SQLAlchemy ORM models for SwingScore.

Two tables:

    tasks   one row per uploaded video: lifecycle state + video-level summary
    swings  one row per detected stroke inside that video: analysis payload

Design note
-----------
The per-swing analysis output (trajectories, deviation curves, MPC targets) is
deeply nested and read as a whole, never queried field by field, so it is stored
in JSON columns rather than normalised into further tables. The few values that
are worth querying or sorting on later (dtw_distance, kalman_rmse, score_total)
are also mirrored into typed columns.

JSON is portable across SQLite and PostgreSQL; on PostgreSQL it maps to json,
which can be swapped for JSONB later without touching call sites.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------
# Enums
# --------------------------------------------------------------------------

class TaskStatus(str, enum.Enum):
    """Coarse lifecycle state, what the frontend branches on."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class TaskStage(str, enum.Enum):
    """Fine-grained pipeline position, what the progress page displays.

    The four stages named in the README (perceiving / filtering / aligning /
    controlling) are the ones shown to the user; the rest are internal.
    """

    QUEUED = "queued"
    PERCEIVING = "perceiving"      # MediaPipe joint extraction
    FILTERING = "filtering"        # Kalman filter smoothing
    SEGMENTING = "segmenting"      # wrist velocity peak detection
    ALIGNING = "aligning"          # DTW alignment against reference
    CONTROLLING = "controlling"    # MPC correction targets
    RENDERING = "rendering"        # overlay video encoding
    DONE = "done"
    FAILED = "failed"


# Nominal progress percentage on entering each stage. Within a stage the worker
# may interpolate (e.g. frame i of N during PERCEIVING).
STAGE_PROGRESS: dict[TaskStage, int] = {
    TaskStage.QUEUED: 0,
    TaskStage.PERCEIVING: 5,
    TaskStage.FILTERING: 40,
    TaskStage.SEGMENTING: 50,
    TaskStage.ALIGNING: 60,
    TaskStage.CONTROLLING: 75,
    TaskStage.RENDERING: 85,
    TaskStage.DONE: 100,
    TaskStage.FAILED: 100,
}


def _enum_column(enum_cls: type[enum.Enum]) -> Enum:
    """Store the enum *value* (lowercase string), not the member name."""
    return Enum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda e: [m.value for m in e],
    )


def _new_uuid() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------------
# Task
# --------------------------------------------------------------------------

class Task(Base):
    """One uploaded video and its processing lifecycle."""

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)

    # --- input ---
    original_filename: Mapped[Optional[str]] = mapped_column(String(255))
    video_path: Mapped[Optional[str]] = mapped_column(String(512))
    file_size_bytes: Mapped[Optional[int]] = mapped_column(Integer)

    # --- lifecycle ---
    status: Mapped[TaskStatus] = mapped_column(
        _enum_column(TaskStatus), default=TaskStatus.PENDING, index=True, nullable=False
    )
    stage: Mapped[TaskStage] = mapped_column(
        _enum_column(TaskStage), default=TaskStage.QUEUED, nullable=False
    )
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text)

    # --- perception metadata (filled during PERCEIVING) ---
    fps: Mapped[Optional[float]] = mapped_column(Float)
    frame_count: Mapped[Optional[int]] = mapped_column(Integer)
    detection_rate: Mapped[Optional[float]] = mapped_column(Float)  # 0.0 - 1.0

    # --- video-level results ---
    swing_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consistency_score: Mapped[Optional[float]] = mapped_column(Float)
    overlay_video_url: Mapped[Optional[str]] = mapped_column(String(512))

    # --- timestamps ---
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    swings: Mapped[list["Swing"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="Swing.swing_index",
        lazy="selectin",
    )

    # ---------------- state transitions ----------------

    def set_stage(self, stage: TaskStage, progress: Optional[int] = None) -> None:
        """Advance the pipeline stage and keep status/progress consistent."""
        self.stage = stage
        self.progress = STAGE_PROGRESS[stage] if progress is None else max(0, min(100, progress))

        if stage is TaskStage.DONE:
            self.status = TaskStatus.COMPLETED
            self.completed_at = datetime.now()
        elif stage is TaskStage.FAILED:
            self.status = TaskStatus.FAILED
        elif stage is TaskStage.QUEUED:
            self.status = TaskStatus.PENDING
        else:
            self.status = TaskStatus.PROCESSING

    def fail(self, message: str) -> None:
        self.error_message = message
        self.set_stage(TaskStage.FAILED)

    # ---------------- serialisation ----------------

    def to_status_dict(self) -> dict[str, Any]:
        """Payload for GET /api/task/{task_id}."""
        return {
            "task_id": self.id,
            "status": self.status.value,
            "stage": self.stage.value,
            "progress": self.progress,
            "error_message": self.error_message,
        }

    def to_result_dict(self) -> dict[str, Any]:
        """Payload for GET /api/result/{task_id}."""
        return {
            "task_id": self.id,
            "status": self.status.value,
            "swing_count": self.swing_count,
            "consistency_score": self.consistency_score,
            "video_meta": {
                "fps": self.fps,
                "frame_count": self.frame_count,
                "detection_rate": self.detection_rate,
            },
            "swings": [s.to_dict() for s in self.swings],
            "overlay_video_url": self.overlay_video_url,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Task {self.id[:8]} {self.status.value}/{self.stage.value} {self.progress}%>"


# --------------------------------------------------------------------------
# Swing
# --------------------------------------------------------------------------

class Swing(Base):
    """One detected stroke and its three-layer analysis result."""

    __tablename__ = "swings"
    __table_args__ = (
        UniqueConstraint("task_id", "swing_index", name="uq_swing_task_index"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True, nullable=False
    )

    # --- segmentation ---
    swing_index: Mapped[int] = mapped_column(Integer, nullable=False)
    start_frame: Mapped[Optional[int]] = mapped_column(Integer)
    end_frame: Mapped[Optional[int]] = mapped_column(Integer)
    peak_frame: Mapped[Optional[int]] = mapped_column(Integer)

    # --- Layer 1: state estimation ---
    # {"raw_trajectories": {...}, "filtered_trajectories": {...}, "kalman_rmse": float}
    state_estimation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    kalman_rmse: Mapped[Optional[float]] = mapped_column(Float)

    # --- Layer 2: error analysis ---
    # {"dtw_distance": float, "deviation_curve": [...], "max_deviation": {...},
    #  "alignment_path": [...]}
    error_analysis: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    dtw_distance: Mapped[Optional[float]] = mapped_column(Float)

    # --- Layer 3: control output ---
    # {"mpc_targets": {...}, "priority": [...], "predicted_improvement": {...}}
    control_output: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    # --- score ---
    # {"total": int, "level": str, "breakdown": {...}}
    score: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    score_total: Mapped[Optional[int]] = mapped_column(Integer)
    score_level: Mapped[Optional[str]] = mapped_column(String(32))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    task: Mapped["Task"] = relationship(back_populates="swings")

    # ---------------- convenience ----------------

    def sync_denormalised_fields(self) -> None:
        """Mirror the few queryable values out of the JSON payloads.

        Call this after assigning the JSON blobs so that sorting/filtering by
        dtw_distance or score does not require loading every trajectory.
        """
        self.kalman_rmse = self.state_estimation.get("kalman_rmse", self.kalman_rmse)
        self.dtw_distance = self.error_analysis.get("dtw_distance", self.dtw_distance)
        self.score_total = self.score.get("total", self.score_total)
        self.score_level = self.score.get("level", self.score_level)

    def to_dict(self) -> dict[str, Any]:
        return {
            "swing_index": self.swing_index,
            "frame_range": [self.start_frame, self.end_frame],
            "peak_frame": self.peak_frame,
            "state_estimation": self.state_estimation,
            "error_analysis": self.error_analysis,
            "control_output": self.control_output,
            "score": self.score,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Swing task={self.task_id[:8]} idx={self.swing_index} dtw={self.dtw_distance}>"