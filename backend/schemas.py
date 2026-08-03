"""
Pydantic schemas for the HTTP layer.

These are deliberately separate from the SQLAlchemy models: ORM objects carry
internal fields (absolute filesystem paths, row ids) that must never reach the
client. The nested result schemas mirror Section 5 of README.md.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------
# Upload / progress
# --------------------------------------------------------------------------


class UploadResponse(BaseModel):
    task_id: str


class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    progress: int = Field(ge=0, le=100)
    stage: Optional[str] = None
    error_message: Optional[str] = None


# --------------------------------------------------------------------------
# Result — Layer 1: state estimation
# --------------------------------------------------------------------------


class StateEstimation(BaseModel):
    raw_trajectories: Dict[str, Any] = {}
    filtered_trajectories: Dict[str, Any] = {}
    kalman_rmse: Optional[float] = None
    low_confidence_frames: List[int] = []


# --------------------------------------------------------------------------
# Result — Layer 2: error analysis
# --------------------------------------------------------------------------


class MaxDeviation(BaseModel):
    joint: str
    phase: str
    value: float


class ErrorAnalysis(BaseModel):
    dtw_distance: Optional[float] = None
    deviation_curve: List[Any] = []
    max_deviation: Optional[MaxDeviation] = None


# --------------------------------------------------------------------------
# Result — Layer 3: control output
# --------------------------------------------------------------------------


class MPCTarget(BaseModel):
    current: float
    target: float
    delta: float


class ControlOutput(BaseModel):
    mpc_targets: Dict[str, MPCTarget] = {}
    priority: List[str] = []
    predicted_improvement: Dict[str, Any] = {}


# --------------------------------------------------------------------------
# Result — score and assembly
# --------------------------------------------------------------------------


class Score(BaseModel):
    total: int
    level: str
    breakdown: Dict[str, Any] = {}


class SwingResult(BaseModel):
    swing_index: int
    start_frame: int
    end_frame: int
    state_estimation: StateEstimation
    error_analysis: ErrorAnalysis
    control_output: ControlOutput
    score: Score


class AnalysisResult(BaseModel):
    task_id: str
    swing_count: int
    consistency_score: Optional[float] = None
    swings: List[SwingResult] = []
    overlay_video_url: Optional[str] = None