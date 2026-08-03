"""
Central configuration for SwingScore.

All filesystem paths are resolved as absolute paths from this file's location,
so the project behaves identically on Windows (development) and Linux (Railway).
All tunable algorithm constants live here — do not hardcode them in modules.
"""

from pathlib import Path

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

# backend/config.py -> backend/ -> project root
BACKEND_DIR = Path(__file__).resolve().parent
BASE_DIR = BACKEND_DIR.parent

UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
REFERENCE_DIR = BACKEND_DIR / "reference"

POSE_MODEL_PATH = BASE_DIR / "pose_landmarker.task"
REFERENCE_FOREHAND_PATH = REFERENCE_DIR / "forehand.json"

# Created at import time so no module has to worry about missing directories.
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
REFERENCE_DIR.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

DATABASE_URL = f"sqlite:///{BASE_DIR / 'swingscore.db'}"

# --------------------------------------------------------------------------
# Upload constraints
# --------------------------------------------------------------------------

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}
MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB

# --------------------------------------------------------------------------
# Perception (MediaPipe)
# --------------------------------------------------------------------------

# The 6 joints tracked by the Kalman filter bank (6 joints x 2 axes = 12 filters).
TRACKED_JOINTS = [
    "right_shoulder",
    "right_elbow",
    "right_wrist",
    "right_hip",
    "right_knee",
    "right_ankle",
]

# MediaPipe landmark indices for the joints above.
LANDMARK_INDICES = {
    "right_shoulder": 12,
    "right_elbow": 14,
    "right_wrist": 16,
    "right_hip": 24,
    "right_knee": 26,
    "right_ankle": 28,
}

# Frames with visibility below this are flagged in Layer 1 of the report.
MIN_LANDMARK_VISIBILITY = 0.5

# --------------------------------------------------------------------------
# State estimation (Kalman filter)
# --------------------------------------------------------------------------

KALMAN_PROCESS_NOISE = 1e-3      # Q
KALMAN_MEASUREMENT_NOISE = 1e-1  # R

# --------------------------------------------------------------------------
# Swing segmentation
# --------------------------------------------------------------------------

SEGMENT_PRE_FRAMES = 30          # frames kept before the velocity peak
SEGMENT_POST_FRAMES = 50         # frames kept after the velocity peak
SEGMENT_SMOOTH_WINDOW = 5        # moving-average window on the velocity signal
SEGMENT_PEAK_STD_FACTOR = 1.5    # threshold = mean + factor * std
SEGMENT_MIN_GAP_SECONDS = 1.0    # minimum separation between two swings

# --------------------------------------------------------------------------
# Control (MPC)
# --------------------------------------------------------------------------

MPC_HORIZON = 10                 # N, prediction horizon in frames
MPC_Q_WEIGHTS = [2.0, 1.5, 1.0]  # state cost: elbow, knee, trunk
MPC_R_WEIGHT = 0.1               # control cost
MPC_MAX_CORRECTION_DEG = 15.0    # |u_k| bound
MPC_MAX_RATE_DEG = 5.0           # |du_k| bound

# --------------------------------------------------------------------------
# Pipeline stages (must stay in sync with the frontend progress page)
# --------------------------------------------------------------------------

STAGE_PERCEIVING = "perceiving"
STAGE_FILTERING = "filtering"
STAGE_ALIGNING = "aligning"
STAGE_CONTROLLING = "controlling"

PIPELINE_STAGES = [
    STAGE_PERCEIVING,
    STAGE_FILTERING,
    STAGE_ALIGNING,
    STAGE_CONTROLLING,
]