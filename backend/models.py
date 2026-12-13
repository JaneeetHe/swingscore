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
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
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

    Values match config.STAGE_* exactly. config holds the strings the frontend
    binds to; this enum holds the same strings plus the internal stages that
    never reach the progress page. If one changes, the other must.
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
#
# This is the SINGLE source of truth for stage entry progress. pipeline.py used
# to carry a second, disagreeing set of numbers (it entered FILTERING at 45
# while this table said 40), which meant the progress bar's meaning depended on
# which module you read.
#
# Perception owns 5..35 because it is by far the longest step — minutes on a 4K
# clip — and reports sub-progress inside that band.
STAGE_PROGRESS: dict[TaskStage, int] = {
    TaskStage.QUEUED: 0,
    TaskStage.PERCEIVING: 5,
    TaskStage.SEGMENTING: 35,
    TaskStage.FILTERING: 45,
    TaskStage.ALIGNING: 65,
    TaskStage.CONTROLLING: 85,
    TaskStage.RENDERING: 92,
    TaskStage.DONE: 100,
    TaskStage.FAILED: 100,
}

# Upper bound of the perception sub-progress band, so pipeline.py does not need
# to hardcode where perception ends.
PERCEIVE_PROGRESS_END = STAGE_PROGRESS[TaskStage.SEGMENTING]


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

    # --- research consent (unchecked by default on the upload form) ---
    # True: keep the original video and a landmark archive to improve the
    # analysis. False: delete the original once the analysis ends. The wording
    # version is stored with the answer, because what someone agreed to is the
    # text they saw, not whatever the form says later.
    research_consent: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    consent_text_version: Mapped[Optional[str]] = mapped_column(String(32))
    consent_recorded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )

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

    # Everything else perception learns about the clip: source and working
    # resolution, rotation metadata, interpolated frame count. A JSON blob
    # rather than a column each, because these are diagnostic values read as a
    # group and never filtered on — and because rotation in particular is the
    # kind of field that is worth having in the record when an analysis later
    # turns out to have been computed on an upside-down video.
    perception_meta: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )

    # --- video-level results ---
    swing_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consistency_score: Mapped[Optional[float]] = mapped_column(Float)
    # A render of the WHOLE take, which v1 deliberately does not produce: on
    # the test clips about 74% of frames belong to no swing, so the useful
    # artifact is one clip per swing and that URL is derived per row in
    # Swing.overlay_url. Left null rather than pointed at one swing's clip,
    # because "the overlay for this video" and "the overlay for swing 0" are
    # different claims and only one of them would be true.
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
            # Timezone-aware: the column is DateTime(timezone=True), and a naive
            # value written into it is silently reinterpreted as local time on
            # read, which makes completed_at - created_at wrong by the UTC
            # offset.
            self.completed_at = datetime.now(timezone.utc)
        elif stage is TaskStage.FAILED:
            self.status = TaskStatus.FAILED
        elif stage is TaskStage.QUEUED:
            self.status = TaskStatus.PENDING
        else:
            self.status = TaskStatus.PROCESSING

    def fail(self, message: str) -> None:
        """Record a failure. Keeps `stage` at the point of failure is NOT the
        behaviour here — stage becomes FAILED. Callers that need to know where
        it failed should include it in the message."""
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
            "consistency": self.consistency_detail(),
            "video_meta": {
                # The uploaded filename, needed downstream to recognise the one
                # case where the upload IS the clip the fixed reference was
                # built from. Without it the offline CLI path cannot make that
                # check and the API path can, which is the kind of divergence
                # that misleads debugging later.
                "original_filename": self.original_filename,
                "research_consent": bool(self.research_consent),
                "fps": self.fps,
                "frame_count": self.frame_count,
                "detection_rate": self.detection_rate,
                **(self.perception_meta or {}),
            },
            "summary": self.summary_detail(),
            "swings": [s.to_dict() for s in self.swings],
            "overlay_video_url": self.overlay_video_url,
        }

    def summary_detail(self) -> dict[str, Any]:
        """Video-level headline and its wording, derived at read time.

        Same argument as consistency_detail below: a pure function of values
        the swings already own, so storing it would create a second copy that
        can fall out of step with the first, and the column could not be added
        to an existing database without a migration create_all cannot perform.

        Returns {} rather than raising if the swings have not been scored yet
        — a perception-only run has no scores, and that is a normal state, not
        an error.
        """
        scores = [s.score for s in self.swings if s.score]
        if not scores:
            return {}

        import feedback
        import scorer

        pairs: list[float] = []
        for swing in self.swings:
            row = (swing.error_analysis or {}).get("pairwise_distances") or {}
            for other, distance in row.items():
                if distance is not None and int(other) > swing.swing_index:
                    pairs.append(float(distance))

        video_score = scorer.score_video(pairs, len(self.swings))
        return feedback.build_summary(video_score, scores)

    def consistency_detail(self) -> dict[str, Any]:
        """Repeatability across this video's swings, derived at read time.

        Two different questions, kept apart because conflating them is what
        made the earlier version misleading.

        pairwise — distance between the swings THEMSELVES. This is
        repeatability, and it holds whether or not the reference is correct,
        present, or drawn from one of these same swings.

        to_reference — distance from each swing to the reference. This is
        accuracy, and it is only as meaningful as the reference is. When the
        reference was built from one of these swings, that swing's entry is
        near zero by construction and must not be read as a good score.

        Derived rather than stored: it is a pure function of values the swings
        already own, so a column would be a second copy that can fall out of
        step with the first — and adding one would need a migration that
        create_all cannot perform.
        """
        def summarise(values: list[float]) -> dict[str, Any]:
            if len(values) < 2:
                return {"n": len(values), "mean": None, "std": None, "cv": None}
            mean = sum(values) / len(values)
            var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
            std = var ** 0.5
            return {
                "n": len(values),
                "mean": mean,
                "std": std,
                "cv": (std / mean) if mean else None,
                "values": values,
            }

        pairs: list[float] = []
        matrix: dict[str, dict[str, Any]] = {}
        for swing in self.swings:
            row = (swing.error_analysis or {}).get("pairwise_distances") or {}
            matrix[str(swing.swing_index)] = row
            for other, distance in row.items():
                if distance is not None and int(other) > swing.swing_index:
                    pairs.append(float(distance))

        to_reference = [
            s.dtw_distance for s in self.swings if s.dtw_distance is not None
        ]

        return {
            "pairwise": summarise(pairs),
            "to_reference": summarise(to_reference),
            "matrix": matrix,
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
        self.kalman_rmse = (self.state_estimation or {}).get("kalman_rmse", self.kalman_rmse)
        self.dtw_distance = (self.error_analysis or {}).get("dtw_distance", self.dtw_distance)
        self.score_total = (self.score or {}).get("total", self.score_total)
        self.score_level = (self.score or {}).get("level", self.score_level)

    def to_dict(self) -> dict[str, Any]:
        return {
            "swing_index": self.swing_index,
            "frame_range": [self.start_frame, self.end_frame],
            "peak_frame": self.peak_frame,
            "state_estimation": self.state_estimation,
            "error_analysis": self.error_analysis,
            "control_output": self.control_output,
            "score": self.score,
            "overlay_video_url": self.overlay_url(),
            "feedback": self.feedback_detail(),
        }

    def overlay_url(self) -> Optional[str]:
        """
        URL of this swing's overlay clip, or None if it was not rendered.

        Derived from the filename rather than stored, for the same reason as
        Task.summary_detail: it is a pure function of values this row already
        owns, a stored copy could fall out of step with what is actually on
        disk, and the column could not be added to an existing database
        without a migration create_all cannot perform.

        The file is checked for rather than assumed. A render that failed, a
        task analysed before overlay.py existed, and an outputs directory that
        was cleared all produce the same correct answer: no video.
        """
        import config
        import overlay

        path = overlay.overlay_path(
            config.OUTPUT_DIR, self.task_id, self.swing_index
        )
        if not path.exists():
            return None
        return overlay.overlay_url(self.task_id, self.swing_index)

    def feedback_detail(self) -> dict[str, Any]:
        """Three-layer structured feedback, derived at read time.

        Not stored, for the reason given on Task.summary_detail. Returns {}
        when this swing has no score yet, which is the normal state after a
        perception-only run.
        """
        if not self.score:
            return {}

        import feedback

        return feedback.build_swing_feedback(
            self.swing_index,
            self.state_estimation,
            self.error_analysis,
            self.control_output,
            self.score,
            self.task.perception_meta if self.task is not None else None,
        )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Swing task={self.task_id[:8]} idx={self.swing_index} dtw={self.dtw_distance}>"