"""
Central configuration for SwingScore.

All filesystem paths are resolved as absolute paths from this file's location,
so the project behaves identically on Windows (development) and Linux (Railway).
All tunable algorithm constants live here — do not hardcode them in modules.

This module is CONSTANTS ONLY. It imports nothing beyond os and pathlib and
performs no filesystem side effects at import time (reading an environment
variable is not one), so standalone diagnostic scripts
(diagnose.py, check_clip.py, check_gate.py) can read thresholds from it
without pulling in opencv or creating directories. Helper functions that need
opencv belong in analyzer.py.

TIMING CONVENTION
    Every duration is declared in SECONDS, never in frames. Frame counts are
    derived at runtime via frames_from_seconds(). Footage is now shot at
    60 fps while every earlier measurement was taken at ~29 fps; any constant
    stored as a frame count silently changes meaning when fps changes.

UNIT CONVENTION
    Joint angles are computed from pose_world_landmarks — metric, hip-centred,
    in METRES. The normalised 2D projection is retained only for overlay
    rendering and for the aspect-correction convention. See Day 7 of
    DEVLOG.md: the 2D projection collapses when a limb rotates through the
    camera axis (forearm length drops to 3% of its median), producing
    anatomically impossible angles on frames where every landmark reports
    >0.99 visibility. Confidence and correctness are independent.
"""

import os
from pathlib import Path

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

# backend/config.py -> backend/ -> project root
BACKEND_DIR = Path(__file__).resolve().parent
BASE_DIR = BACKEND_DIR.parent

# Runtime data: everything the running service writes. Unset (local
# development), the layout is exactly what it has always been: uploads/ and
# outputs/ at the project root, the SQLite file in backend/. Set it (for
# example SWINGSCORE_DATA_DIR=/data on Railway, where /data is a persistent
# volume) and every runtime file moves under that one directory, so a redeploy
# keeps them. Code and shipped assets (the model file, the reference) are not
# runtime data and never move.
DATA_DIR_ENV = "SWINGSCORE_DATA_DIR"
_data_dir_value = os.getenv(DATA_DIR_ENV, "").strip()
DATA_DIR = Path(_data_dir_value).resolve() if _data_dir_value else None
_RUNTIME_ROOT = DATA_DIR if DATA_DIR is not None else BASE_DIR

UPLOAD_DIR = _RUNTIME_ROOT / "uploads"
OUTPUT_DIR = _RUNTIME_ROOT / "outputs"
# Per-frame landmark archives for uploads whose owner consented to keep them.
LANDMARK_DIR = _RUNTIME_ROOT / "landmarks"
REFERENCE_DIR = BACKEND_DIR / "reference"

# The SQLite file. database.py builds its default URL from this; it is the
# only module that decides the database location (DEVLOG design gap 5).
SQLITE_PATH = (
    DATA_DIR / "swingscore.db" if DATA_DIR is not None
    else BACKEND_DIR / "swingscore.db"
)

# The model file lives beside the code, not at the project root. It was moved
# into backend/ during the Day 7 repository cleanup; this constant was the
# known regression left behind by that move.
POSE_MODEL_PATH = BACKEND_DIR / "pose_landmarker.task"

# The built frontend (`npm run build` in frontend/). main.py serves it from the
# same origin as the API, so the deployed site is one service with no CORS and
# overlay videos load from the same origin as the page. Absent (no build yet),
# the API still runs and the frontend is reached through `npm run dev`.
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
REFERENCE_FOREHAND_PATH = REFERENCE_DIR / "forehand.json"


def ensure_directories() -> None:
    """
    Create the runtime directories.

    Deliberately NOT executed at import time — see the module docstring.
    main.py calls this once from the lifespan startup hook, which is where
    directory creation already happened anyway.
    """
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LANDMARK_DIR.mkdir(parents=True, exist_ok=True)
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    REFERENCE_DIR.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------
# Timing helpers
# --------------------------------------------------------------------------

def frames_from_seconds(seconds: float, fps: float, minimum: int = 1) -> int:
    """Convert a duration in seconds to a frame count for a given clip fps."""
    return max(minimum, int(round(seconds * fps)))


def odd_frames_from_seconds(seconds: float, fps: float, minimum: int = 3) -> int:
    """
    Same, but forced odd — moving-average and Savitzky-Golay windows must be
    odd to stay phase-centred. An even window shifts the velocity signal by
    half a frame, which biases every detected peak in the same direction.
    """
    n = frames_from_seconds(seconds, fps, minimum=minimum)
    return n if n % 2 == 1 else n + 1


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

# The database URL is decided in database.py, not here: SWINGSCORE_DATABASE_URL
# if set, otherwise SQLite at SQLITE_PATH above. A DATABASE_URL constant used
# to live here pointing at the project root while database.py actually used
# backend/ (DEVLOG design gap 5); nothing read it, and its comment told the
# reader to delete the live database. Removed so there is one source.

# --------------------------------------------------------------------------
# Upload constraints
# --------------------------------------------------------------------------

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}
# 100 MB: a 1080p60 clip of three swings with idle time either side is well
# under this, and a beta server with about 1 GB of memory should not be asked
# to decode anything much larger. Was 200 MB. frontend/src/pages/Upload.jsx
# mirrors this value so an oversized file is refused before it is sent.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB

# Invite code for the closed beta. Unset or empty (local development), uploads
# are not checked. Set on the server, every upload must carry it. Read from the
# environment, never committed: anyone holding the repository would hold the
# code.
INVITE_CODE_ENV = "SWINGSCORE_INVITE_CODE"
INVITE_CODE = os.getenv(INVITE_CODE_ENV, "").strip()

# Version of the consent wording shown beside the research checkbox. Stored on
# every task with the answer, so a later change of wording does not silently
# reinterpret what earlier users agreed to. Bump it whenever that text in
# frontend/src/pages/Upload.jsx changes.
CONSENT_TEXT_VERSION = "2026-12-13"

# Measured: 4K60 HEVC from an iPhone runs ~6.7 MB/s, so a 60-second take of
# 5-8 forehands is ~400 MB and would be rejected by the cap above. Shooting
# at 1080p60 instead lands near 100 MB. Since the analysis pass downscales to
# 1080p anyway (see ANALYSIS_LONG_EDGE_PX), 4K buys almost nothing here.

# --------------------------------------------------------------------------
# Working resolution
#
# Every frame is resized to this long edge before it reaches MediaPipe, and
# the Phase 3 gate MUST run at the same size. Landmark stability is
# resolution-dependent, so a gate result obtained at 4K does not transfer to
# a 1080p analysis pass.
#
# Resizing does not affect any tuned parameter: stored coordinates are
# normalised (x * width / height, y unchanged), so they are already
# resolution-independent, and world landmarks are metric. Kalman noise values
# therefore do not need retuning when this changes.
#
# The resize itself lives in analyzer.py (it needs opencv). Two details there
# are not optional: use INTER_AREA rather than the default INTER_LINEAR,
# because bilinear 2x downscaling aliases and the worst aliasing lands on
# small fast-moving objects — which is exactly the wrist; and round both
# dimensions to even numbers, because odd sizes break some encoders when the
# overlay video is written back out.
# --------------------------------------------------------------------------

# Long edge, not a fixed WxH — a hardcoded 1920x1080 would distort non-16:9
# input, and distortion propagates straight into the angle computation.
ANALYSIS_LONG_EDGE_PX = 1920

# Downscale only. A 720p upload is never upscaled: interpolation adds no
# information, and it changes the noise characteristics the filter sees.
ANALYSIS_ALLOW_UPSCALE = False

# The overlay video is rendered at the working resolution too, so analysis and
# output stay consistent and a 4K upload does not produce a 4K download.

# --------------------------------------------------------------------------
# Clip qualification
#
# Container and pixel checks that run before any pose model is loaded. Cheap,
# and they catch failure modes no visibility threshold can see.
# --------------------------------------------------------------------------

# Duplicate-frame detection.
#
# A clip that has been time-stretched, speed-ramped, or frame-rate converted
# reports a plausible container fps while carrying far fewer unique moments.
# Two clips have already failed this: a downloaded instructional clip at 55%
# duplicates (~13.6 fps effective against a claimed 30.1), and IMG_7684 at
# 63.5% (~10.8 effective against 29.4). IMG_7701 measured 0.000.
#
# Note this ratio cannot distinguish a genuine high-speed capture exported
# with time stretching from a normal clip slowed by frame duplication. The
# two have very different consequences — the former keeps its short shutter
# and stays sharp — so a clip that fails here still deserves a human look
# before being discarded as a REFERENCE source. It is disqualifying either
# way for anything time-derived.
DUPLICATE_FRAME_MEAN_ABS_DIFF = 0.6
MAX_DUPLICATE_FRAME_RATIO = 0.05

MIN_CLIP_FPS = 24.0
TARGET_CLIP_FPS = 60.0
MIN_CLIP_DURATION_SECONDS = 2.0

# --------------------------------------------------------------------------
# Perception (MediaPipe)
# --------------------------------------------------------------------------

# The 8 joints carried through the pipeline.
#
# Filter count: 8 joints x 3 axes (x, y, z) = 24 Kalman filters. Not the 12
# stated in README section 3.1 (predates world landmarks) nor the 18 recorded
# earlier (predates left_shoulder/left_hip). left_shoulder and left_hip were
# added so trunk rotation could be computed as a genuine four-point, two-line
# measurement (shoulder line vs hip line) rather than the old three-point
# (shoulder, hip, knee) angle, which is near-collinear standing upright and
# measures torso LEAN, not ROTATION. See angles.compute_trunk_rotation.
TRACKED_JOINTS = [
    "right_shoulder",
    "right_elbow",
    "right_wrist",
    "right_hip",
    "right_knee",
    "right_ankle",
    "left_shoulder",
    "left_hip",
]

# MediaPipe landmark indices for the joints above.
LANDMARK_INDICES = {
    "right_shoulder": 12,
    "right_elbow": 14,
    "right_wrist": 16,
    "right_hip": 24,
    "right_knee": 26,
    "right_ankle": 28,
    "left_shoulder": 11,
    "left_hip": 23,
}

# VIDEO running mode carries tracking state between frames and is visibly
# steadier on fast motion than treating each frame independently.
MEDIAPIPE_RUNNING_MODE = "VIDEO"

# Two DIFFERENT thresholds that used to be conflated into one constant.
#
# GATE: below this the frame's angle is not computed and the frame is excluded
# from the DTW input. Lowering this does not recover information — it admits
# guessed coordinates into the series, which is the Day 6 failure mode.
#
# REPORT: below this the frame is merely marked in Layer 1 so the user can see
# where tracking was weak. Cosmetic, so it can be looser with no effect on the
# analysis.
VISIBILITY_GATE = 0.5
VISIBILITY_REPORT_FLAG = 0.7

# Short tracking gaps are linearly interpolated and flagged
# (interpolated=True, visibility=0.0) so Layer 1 can distinguish them from
# real observations. Longer gaps are genuine tracking losses, left alone
# rather than invented.
#
# Declared in seconds. The previous hardcoded 5 frames was chosen at 29 fps,
# where it spans 0.17 s; at 60 fps the same 5 frames span only 0.083 s, which
# is NARROWER than the gate below allows — the gate would call a gap
# repairable that interpolation could not actually bridge.
MAX_INTERPOLATION_GAP_SECONDS = 0.10

# --------------------------------------------------------------------------
# Phase 3 admission gate
#
# Answers "is this clip good enough to run DTW on". PROVISIONAL — chosen
# before any qualifying footage existed, and no clip has yet passed.
# --------------------------------------------------------------------------

# Fraction of frames with a usable angle, per joint.
GATE_MIN_USABLE_RATE = 0.85

# The number that actually matters, and which the usable-rate criterion misses.
#
# On the landscape test clip the elbow scored 0.795 usable — a near miss on
# the rate — but the 86 gated frames were not scattered. Motion blur peaks
# when the wrist is fastest, which is contact, so they clustered there: one
# contiguous run of 23 frames (0.79 s). A hole that long swallows an entire
# contact phase. DTW would then align a swing containing no contact, and
# contact is where README section 3.3's primary constraint (elbow 130-150 deg)
# and the largest MPC state weight both live.
#
# In seconds for the usual reason: 5 frames is 0.17 s at 29 fps but 0.083 s at
# 60 fps, so a frame-based criterion silently tightens when the shooting
# protocol changes. At 60 fps this threshold is 6 frames.
GATE_MAX_CONTIGUOUS_GAP_SECONDS = 0.10

# Joints that must pass. The knee chain (hip-knee-ankle) and shoulder chain
# (elbow-shoulder-hip) contain no wrist and have measured 100% clean; the
# elbow chain contains the wrist and is the only one that has ever failed. It
# is also the joint the analysis is about.
GATE_REQUIRED_JOINTS = ("elbow", "knee", "shoulder")

# Geometry-quality limits, per required joint, as a fraction of ALL frames.
# Both statuses count as "usable" in angles.py (a straight knee really is 180
# deg), so GATE_MIN_USABLE_RATE cannot see them: a clip could pass at 100%
# usable while feeding artefact angles into DTW. These close that hole.
#
#   saturated     cosine within 1e-6 of +-1 (angle within ~0.08 deg of 0 or
#                 180). In 2D this was the signature of projection collapse;
#                 in 3D it should essentially never happen, so a sustained
#                 rate means the landmark triple has gone collinear.
#   out of range  outside angles.ANATOMICAL_RANGE (the one range definition;
#                 the unused ANGLE_VALID_RANGE_DEG / ELBOW_PLAUSIBLE_MIN_DEG
#                 that used to sit here disagreed with it and were removed
#                 Day 17). A sustained rate means mis-tracked landmarks.
#
# PROVISIONAL values, inherited from the retired angles.PHASE3_GATE. Measured
# Day 17 on the consented IMG_7718 landmark archive (727 frames, 3D): 0.000
# saturated and 0.000 out of range on all four joints; the closest any angle
# came to a bound was 16 deg (knee max 163.7 against 180), so they do not
# reject the reference footage.
# Re-check against beta uploads before tightening.
GATE_MAX_SATURATED_RATE = 0.05
GATE_MAX_OUT_OF_RANGE_RATE = 0.02

# --------------------------------------------------------------------------
# State estimation (Kalman filter)
#
# Constant-velocity model per axis: state [position, velocity].
#
# Noise is declared in PHYSICAL units rather than as bare covariance numbers,
# for two reasons.
#
# 1. The README values (Q=1e-3, R=1e-1) are guesses never checked against
#    data. Read as a variance in metres, R=1e-1 implies a measurement standard
#    deviation of 0.32 m — 32 cm of jitter on a joint. That is not a plausible
#    description of MediaPipe.
#
# 2. Declaring an acceleration standard deviation makes Q FRAME-RATE
#    INDEPENDENT. Q is built from dt at runtime, so one constant behaves
#    correctly at 29 fps and 60 fps. A raw Q number does not: at 60 fps the
#    true per-frame displacement halves, so an unchanged Q assumes relatively
#    more process noise and therefore smooths less.
#
# Build per axis at runtime, with dt = 1 / fps:
#     G = [[dt**2 / 2], [dt]]
#     Q = G @ G.T * KALMAN_ACCEL_STD_M_S2**2
#     R = [[KALMAN_MEASUREMENT_STD_M[axis]**2]]
# --------------------------------------------------------------------------

# Unmodelled acceleration the filter should tolerate. Primary smoothing knob:
# higher tracks faster and smooths less. Wrist acceleration through contact is
# far higher than this, so expect to raise it, or to split it per joint, once
# the Day 13 RMSE comparison exists.
KALMAN_ACCEL_STD_M_S2 = 20.0

# Per-axis measurement noise. The three axes MUST NOT share a value.
#
# MediaPipe's depth estimate is its weakest axis, measured rather than
# assumed: on limbs that do not sweep through the camera axis, moving from 2D
# to 3D roughly doubled the bone-length coefficient of variation (thigh
# 0.031 -> 0.060, upper arm 0.109 -> 0.127). R is a variance, so a doubled
# standard deviation is a quadrupled R. Hence z = 2 * xy.
#
# This is the accepted cost of the 3D switch: z noise is a wobble, forearm
# projection collapse is a catastrophe.
KALMAN_MEASUREMENT_STD_M = {
    "x": 0.03,
    "y": 0.03,
    "z": 0.06,
}

# Initial state covariance, per axis: [position, velocity].
KALMAN_INITIAL_COVARIANCE = [0.10, 1.0]

# --------------------------------------------------------------------------
# Swing segmentation
#
# All windows in seconds. Frame counts are derived per clip.
# --------------------------------------------------------------------------

# Which coordinates the wrist-speed signal is computed from.
#
# "world_3d" is the correct choice now that world landmarks are collected: the
# 2D projection understates true wrist speed exactly when the wrist moves
# toward the camera, which is precisely the moment peak detection needs to
# see. "projected_2d" is kept only so the two can be compared on IMG_7701 —
# the difference has never been measured.
SEGMENT_SPEED_SOURCE = "world_3d"  # "world_3d" | "projected_2d"

SEGMENT_PRE_SECONDS = 1.00        # window kept before the velocity peak
SEGMENT_POST_SECONDS = 1.65       # window kept after the velocity peak
SEGMENT_SMOOTH_SECONDS = 0.17     # moving-average window on the speed signal
SEGMENT_MIN_GAP_SECONDS = 1.00    # minimum separation between two peaks

# Adaptive peak threshold: mean + factor * std of the speed signal, so the
# same code works across shooting distances and resolutions. Note it scales
# with the whole signal, so it does NOT protect against a clip where the
# subject is mostly walking and gesturing — those local maxima are found just
# as happily. Clip content is a qualification problem, not a threshold one.
SEGMENT_PEAK_STD_FACTOR = 1.5

# UNVALIDATED. Every value above is a placeholder converted from the original
# frame counts at 29 fps (30 pre / 50 post / 5 smooth). IMG_7701 is the first
# clip with a trustworthy time axis, so it is the first clip on which these
# can be tuned at all.

# --------------------------------------------------------------------------
# Control (MPC)
# --------------------------------------------------------------------------

# The MPC state vector, in order. Declared explicitly because the weights
# below used to be a bare positional list whose meaning lived only in a
# comment — a reordering in angles.py would have swapped the weights silently.
#
# The old "UNRESOLVED" note here is settled: trunk was redefined as the angle
# between the shoulder line and the hip line (four points, two lines), which
# is genuine rotation rather than the near-collinear three-point lean angle.
# See angles.compute_trunk_rotation and the TRACKED_JOINTS note above.
#
# "shoulder" (the elbow-shoulder-hip chain) was ADDED to the state vector
# after it turned out to carry the largest measured contact deviation while
# being invisible to the controller: DTW aligned on four joints and MPC
# consumed three. On IMG_7718 shoulder was the max_deviation joint in two of
# the three swings (7.94 and 17.00 deg). A joint the analysis reports as the
# worst fault and the controller cannot act on is not a defensible split.
MPC_STATE_JOINTS = ("elbow", "shoulder", "knee", "trunk")

# State cost, keyed by joint name so it cannot desynchronise from the order.
#
# Elbow keeps the largest weight because contact elbow angle is README section
# 3.3's primary biomechanical constraint. Shoulder sits just below it: it
# measures larger deviations in practice, but "measured largest" is not the
# same as "matters most", and the constraint literature this project cites is
# about the elbow. Knee and trunk keep their original relative order.
#
# These are PRIORITIES, not magnitude scalers. Under the B = -I dynamics the
# solver nearly fully corrects every joint inside the horizon regardless of
# weight, so Q sets the ORDER of the corrections and only weakly their size —
# at an equal 3 deg error the four corrections span roughly 2.86 to 2.75 deg.
# Under the old B = -I*dt model the same errors spanned 7.68 to 4.14, so any
# intuition about Q's strength formed before that change no longer holds.
MPC_Q_WEIGHTS = {
    "elbow": 2.0,
    "shoulder": 1.75,
    "knee": 1.5,
    "trunk": 1.0,
}

MPC_R_WEIGHT = 0.1               # control cost
MPC_HORIZON = 10                 # N, prediction horizon in steps
MPC_MAX_CORRECTION_DEG = 15.0    # |u_k| bound
MPC_MAX_RATE_DEG = 5.0           # |du_k| bound

# The horizon is in STEPS, and those steps are DIMENSIONLESS. This used to be
# an awkward exception to the seconds convention — the model carried
# B = -I*dt, so a step was a video frame and 10 steps meant 0.33 s at 30 fps
# but 0.17 s at 60 fps. That also made the published correction a RATE while
# README section 5's result structure specifies a plain angle, so the same
# swing shot at a different frame rate produced a different recommendation
# (10.95 / 7.68 / 4.31 deg at 30 / 60 / 120 fps for an unchanged 3 deg
# deviation).
#
# B is now -I: u is a correction in DEGREES, applying it changes the deviation
# by exactly that amount, and nothing here depends on fps. A step is a step of
# the correction plan. If session-level MPC (README section 3.4, Direction 2)
# is built, one step becomes one training session and this keeps its meaning.
# mpc_controller.SwingMPC(dt_in_dynamics=True) reproduces the old model for
# comparison against numbers recorded before the change.

# Deviation above which the first action pins at MPC_MAX_CORRECTION_DEG, so
# only its SIGN is informative. NOT a tunable — it is a CONSEQUENCE of the
# weights, horizon and bounds above, and must be re-measured with
# mpc_controller.saturation_threshold() whenever any of them changes. Recorded
# here so the report layer has a number to compare against.
#
# Measured at the current settings: about 27.7 deg for every state joint (the
# rate bound dominates, so Q barely moves it). Under the old B = -I*dt model
# it was 5.86 deg for elbow, which is why every MPC output produced before the
# self-reference existed was saturated and carried no magnitude.
MPC_SATURATION_DEG = 27.7

# --------------------------------------------------------------------------
# Contact window (control input selection)
# --------------------------------------------------------------------------

# current_error for the MPC is the deviation at the CONTACT-aligned part of the
# DTW path, not the mean over the whole path. The mean is not a smaller version
# of the same thing: the contact-phase deviation is bipolar on real footage
# (IMG_7718 swing 1's elbow runs about -10 deg early and +16 deg at contact),
# so averaging reports near zero and the controller sees a swing with no fault.
#
# Half-width, each side, as a FRACTION of the reference's sample count rather
# than a sample count, so it survives a reference rebuilt at a different
# n_samples — the same reasoning as the seconds convention above.
#
# CHOSEN FROM MEASURED CURVES. probe_contact.py swept +/-2, 5, 10 and 20
# samples across all three swings:
#   * For a joint WITH a real contact fault the reported extremum does not
#     depend on this constant at all — swing 1's elbow reads 15.93 at +/-5,
#     +/-10 and +/-20 alike.
#   * For a joint WITHOUT one it does. Swing 1's knee stays inside +/-3 deg,
#     so the extremum picks the largest noise excursion and its SIGN flips
#     between +/-5 (+1.69) and +/-10 (-2.30). +/-5 is the widest window at
#     which every joint's sign is stable.
# At the reference's 200 samples this is +/-5, about 11 path steps (~0.18 s).
CONTACT_WINDOW_FRACTION = 0.025

# Width of the moving average applied inside the window before the extremum is
# taken. Odd, so it does not shift the series by half a step — the same
# reasoning as odd_frames_from_seconds for the velocity signal.
#
# Its job is to stop one bad step being crowned, and it doubles as the test of
# whether the peak is real: a genuine multi-step peak survives smoothing, a
# single-step artefact drops to about a third. Measured on IMG_7718 the
# smoothed value retains 82-88% of the raw extremum on all three swings, so
# the contact peak is real structure roughly 5-6 steps wide.
CONTACT_SMOOTHING_STEPS = 3

# Largest gap, in SECONDS, allowed between where DTW placed contact and where
# the swing's own wrist-speed peak says contact was (DEVLOG design gap 14).
# Beyond it the swing gets no corrections and no score: its contact window
# compares two different phases of the stroke, so every number drawn from it
# is confidently wrong.
#
# Measured: IMG_7718's three swings drift 0.5 / 2.5 / 3.0 frames, IMG_7704's
# swings 1 and 2 drift 3.5 / 2.0 frames, all under 0.06 s at 57.5-60 fps.
# IMG_7704 swing 0, whose takeback was cut off by the start of the clip,
# drifts 46.5 frames (0.81 s) and still published four recommendations.
# 0.15 s sits about 2.5x above the worst good swing and 5x below the bad one,
# and is close to the full width of the contact window (+/-5 samples, about
# 0.18 s), so a drift beyond it means the window no longer contains contact.
# Five good swings and one bad one on a single player: a starting value, to
# be re-read once beta uploads add more swings on either side of it.
CONTACT_ANCHOR_MAX_DRIFT_SECONDS = 0.15

# Noise floor for a contact-window deviation, PER JOINT, in degrees.
#
# CURRENT VALUES (Dec 13, 2026): measured by measure_noise_floor.py INSIDE the
# deployment Docker image, against reference img7718-s0-linux_..._956ced5f,
# which was itself built in that image. Reference and runtime must come from
# the same environment: a reference built on Windows and used on Linux gave
# elbow 2.30, shoulder 5.42, knee 4.04, trunk 2.55, inflated 2-3.5x by the
# platform difference rather than by anything in the measurement. The
# Windows-native values before this were 1.75 / 1.88 / 1.58 / 0.71.
#
# The reasoning below still holds; its specific numbers are Day 12's, before
# Day 14's adaptive filter, and are kept as history.
#
# The active reference is built from swing 0 of IMG_7718, so swing 0 aligned
# against it is an IDENTITY test and its deviation should be zero. It is not.
# Measured on Day 12 (contact window, smoothed extremum, the same path the
# pipeline takes):
#
#     elbow 6.67    shoulder 6.40    knee 1.49    trunk 0.60
#
# That is the residual of resampling a 160-frame segment to 200 samples, and
# it is NOT uniform across joints — it scales with how fast the angle is
# changing at contact. Elbow and shoulder move fastest there and carry a floor
# an order of magnitude above trunk's. A single scalar floor would therefore
# be wrong in both directions at once: it would admit elbow noise as a fault
# and reject genuine trunk signal.
#
# The consequence is counter-intuitive and worth stating, because the raw
# magnitudes suggest the opposite. TRUNK IS THE CLEANEST SIGNAL HERE: its
# deviations are only 3.3-3.7 deg but its floor is 0.6, so it sits 5-6x clear.
# Knee at -3.56 against a 1.49 floor is 2.4x clear. Elbow at 12.99 against
# 6.67 is only 1.9x, and swing 2's shoulder (8.37 against 6.40) is 1.3x, which
# is marginal and should be presented as such.
#
# The floor peaks at the same reference samples as the faults do (77-79, just
# past contact at 75), so the two are not independent and the ratio below is a
# first-order read, not a significance test.
#
# A LOWER BOUND FOR OTHER UPLOADS, not a calibrated precision. These were
# measured on ONE clip — the one the reference was cut from — so they capture
# only the resampling residual, the error that arises from comparing a segment
# against a 200-sample reference. A different player brings error sources this
# measurement never saw: different build, camera distance, stance, swing speed.
#
# So for a normal upload the true floor is AT LEAST this, probably more, and
# above_noise_floor is correspondingly permissive — some noise will be reported
# as a real difference. Tightening it would need the same identity measurement
# repeated on other subjects, which needs other subjects.
#
# PROPERTY OF THIS REFERENCE, not of the method. Re-measure whenever the
# reference changes by running the identity swing through the pipeline and
# reading its contact deviations — that is exactly how these were obtained.
#
# ROUNDED TO TWO DECIMALS, which means the baseline swing's own deviations sit
# a hair either side of their own floor rather than exactly on it: its knee
# landed at ratio 1.0024 and was classified "marginal", so the baseline stroke
# recommended a correction to itself. scorer.score_swing therefore forces every
# joint on the baseline swing to "noise" instead of relying on the comparison.
# Adding decimals here would move that one case and not the principle.
CONTACT_NOISE_FLOOR_DEG = {
    "elbow": 1.52,
    "shoulder": 1.52,
    "knee": 1.79,
    "trunk": 0.69,
}

# Fallback for a joint with no measured floor, e.g. one just added to
# MPC_STATE_JOINTS. Deliberately the largest measured value rather than the
# mean: an unmeasured joint should be treated as noisy until shown otherwise,
# so the report stays silent rather than inventing a fault. Was 6.67, Day 12's
# elbow floor, left behind when Day 14 re-measured the four joints.
CONTACT_NOISE_FLOOR_DEFAULT_DEG = 1.79

# --------------------------------------------------------------------------
# Scoring
#
# Everything here converts measured quantities into something presentable. The
# conversions below are MEASURED; the presentation constants after them are
# CHOICES, and are marked as such. Keeping the two kinds apart matters because
# only the first kind survives a change of reference unexamined.
# --------------------------------------------------------------------------

# DTW distance per degree of joint-angle offset.
#
# Measured by injecting faults of known size into the reference and aligning
# the result against the reference. Now re-derived by calibrate_dtw_scale.py,
# which prints a replacement for this block. Current value, Dec 13, 2026, for
# the Linux-built reference inside the deployment image:
#
#     +5 deg elbow  -> 61.42     ratio 12.283
#     +20 deg elbow -> 256.00    ratio 12.800      fitted 12.77
#
# The Windows-built reference gave 12.66 (62.83 and 253.31, dtw_alignment
# notebook, Day 11): this scale barely depends on the platform.
#
# The two ratios agree to 0.8%, so the relationship is linear through the
# origin and a distance can be honestly reported as a number of degrees. The
# +10-deg-on-all-joints case (observed 271.46) predicts 253.2 if faults
# combine as an L2 norm over joints, which is 7% out — close enough to support
# that reading, not close enough to rely on for multi-joint faults.
#
# REFERENCE-SPECIFIC. The scale depends on the reference's length, sample
# count and joint set, so it must be re-derived whenever the reference
# changes. It is not a property of DTW.
DTW_DISTANCE_PER_DEGREE = 12.77

# Self-alignment residual: swing 0 aligned against a reference built from
# swing 0, which should be zero and is not. It is 22.11, or 1.73 deg
# equivalent, because the 160-frame segment is resampled to 200 samples.
# Measured by calibrate_dtw_scale.py inside the deployment image, Dec 13,
# 2026. The old 29.41 was Day 11's, before Day 14's adaptive filter brought
# the residual to about 22 on Windows too, and was never updated.
#
# This is the floor for a WHOLE-SWING distance, and is a different quantity
# from CONTACT_NOISE_FLOOR_DEG above, which is the floor for a single joint
# inside the contact window. Two distances closer together than this are
# indistinguishable.
DTW_NOISE_FLOOR = 22.11

# COST LIMIT, not a measurement: above this many swings the pairwise matrix
# (n^2 / 2 DTW solves) is not computed, and repeatability is reported as
# skipped for that reason rather than as "needs at least two swings"
# (DEVLOG design gap 19). trajectory_aligner.pairwise_distances and
# scorer.score_video both read it, so the cap and its explanation cannot drift.
PAIRWISE_MAX_SWINGS = 12

# PRESENTATION CHOICE, not a measurement: the degree-equivalent at which the
# 0-100 score reaches zero.
#
# Anchored to README section 3.3's contact elbow band (130-150 deg), which is
# 20 deg wide. A player whose swings vary by 15 deg equivalent is moving
# across most of that band from one stroke to the next, which is a reasonable
# place to put "no longer repeatable in any useful sense". There is no
# population data behind it — n=1 player, 3 swings — and it should be revisited
# the moment a second subject exists.
SCORE_ZERO_AT_DEG = 15.0

# Repeatability bands, in degree-equivalent. Named for what is actually
# measured. README section 5's example uses "intermediate", which implies a
# comparison against a population of players that this project does not have;
# with a self-derived reference the only defensible claim is about how alike
# a player's own strokes are.
REPEATABILITY_LEVELS = (
    (3.0, "highly repeatable"),   # at or near the 2.32 deg measurement floor
    (8.0, "repeatable"),
    (15.0, "variable"),
    (float("inf"), "inconsistent"),
)

# Ratio to the per-joint noise floor at which a contact deviation is called
# real rather than marginal. PRESENTATION CHOICE. 1.5 leaves swing 2's
# shoulder (1.31x) marginal and swing 1's elbow (1.95x) clear, which matches
# how those two read by eye on the deviation curves.
CONTACT_SIGNIFICANCE_RATIO = 1.5

# Ratio below which a deviation is treated as noise outright, with nothing
# said about it. PRESENTATION CHOICE.
#
# Not 1.0. The floors are stored rounded to two decimals, so a deviation that
# genuinely sits ON its floor lands a fraction either side of it — the
# reference swing's own knee measured a ratio of 1.0024 and was reported as
# "possibly bend the knee more by about 1 deg". That is a statement with no
# information in it, and rounding is not the real problem: a ratio of 1.02 is
# not meaningfully different from 1.00 whoever the player is.
#
# 1.1 is deliberately narrow. It only removes the band where the deviation and
# its own floor are indistinguishable; the marginal band (1.1 to 1.5) still
# reports, hedged. On the measured data it changes nothing — swing 1's knee is
# 0.87 and swing 2's shoulder is 1.31, both already on the correct side.
CONTACT_NOISE_RATIO = 1.1


# Minimum contact deviation, in degrees, before a joint is reported at all.
# Applied ON TOP OF the ratio test: a deviation must clear both its own noise
# floor (measurable) and this value (worth saying).
#
# WHY BOTH. The ratio test alone lets a joint's REPORTING sensitivity be set by
# its MEASUREMENT precision, which are different questions. The floor answers
# "below this I cannot tell"; it should not also answer "above this it is worth
# mentioning". trunk shows why: floor 0.71 makes a 2.34 deg deviation read as
# 3.29x and publish as a clear fault, while the same 2.34 deg at the elbow
# reads as 1.34x and says nothing. The joint measured most precisely ends up
# the most talkative, which is backwards.
#
# TWO KINDS OF VALUE HERE, and the distinction outlives the numbers:
#
#   elbow, shoulder = 5.0   BIOMECHANICAL. Upper-body form is what the report
#     is for, matching MPC_Q_WEIGHTS' existing ordering (elbow 2.0, shoulder
#     1.75). Durable.
#
#   knee, trunk = 8.0       STOP-LOSS, NOT A JUDGEMENT THAT THE LEGS MATTER
#     LESS. knee's contact excursions are one frame wide, narrower than its own
#     angle noise, with no drop in MediaPipe visibility — a raw dropout the
#     visibility gate cannot see. trunk's floor (0.71) sits BELOW its own
#     measured noise excursion (0.89), so it can clear a ratio test on noise
#     alone. Both suppress real faults along with the artefacts. REVISIT when
#     width-aware outlier rejection exists (knee) or the floor is trustworthy
#     (trunk).
#
# MEASURED on 5 non-identity swings across 2 clips, one player. At these values
# 9 deviations publish, 1.5 per swing, 89% upper body, no swing silenced.
# Chosen at 5.0 over 4.0 (11 published) and over 6.0, at which IMG_7718 swing 3
# goes SILENT — its largest deviation across all four joints is 5.63, and that
# same 5.63 is the only thing it publishes at 5.0. This setting therefore sits
# 0.63 deg from silencing a swing; re-check when new footage exists.
#
# Dropped by choosing 5.0 over 4.0: IMG_7718 swing 2 elbow 4.88 (2.79x floor),
# swing 3 shoulder 4.55 (2.42x floor).
#
# NOT DERIVED FROM BIOMECHANICS. 5.0 was chosen against what it publishes on
# this footage, not from a coaching standard. README 3.3's contact elbow band
# is 130-150 deg, so 5 deg is a quarter of it — a sanity check, not a
# derivation. A coach should set this.
#
# A joint absent from this dict gets 0.0, which disables the threshold and
# leaves the ratio test alone in charge. That is the conservative direction:
# silence is indistinguishable from "no fault found" and is the more
# misleading default.
CONTACT_REPORT_MIN_DEG = {
    "elbow": 5.0,
    "shoulder": 5.0,
    "knee": 8.0,
    "trunk": 8.0,
}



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




# ==========================================================================
# APPEND THIS TO config.py, immediately after KALMAN_ACCEL_STD_M_S2.
# ==========================================================================

# Speed-scaled process noise. See kalman_filter._accel_schedule for the
# mechanism; this block records where the two endpoints came from.
#
# WHY A RANGE INSTEAD OF A BETTER CONSTANT
# ----------------------------------------
# The accel_std sweep in kalman_diagnostics.ipynb (part D) found NO interior
# optimum on either clip. Quiet-frame angle jitter and contact disturbance
# trade off against each other monotonically across the whole range, with no
# elbow anywhere:
#
#   IMG_7718   accel 200 -> jitter -10.8%, contact move 0.34 deg
#              accel  20 -> jitter -14.2%, contact move 1.98 deg
#              accel   2 -> jitter  -7.9%, contact move 5.73 deg
#
# A curve with no knee means the single constant is being asked to serve two
# regimes that want opposite things: roughly 75% of a clip is the player
# standing still, where the constant-velocity model is nearly exact, and the
# contact instant, where wrist acceleration peaks and the model is violated
# hardest. Splitting the constant in two is the smallest change that lets each
# regime have its own answer.

# Floor: applied where the joint is near-stationary. The current
# KALMAN_ACCEL_STD_M_S2 value, kept unchanged because part B measured it
# reducing quiet-frame angle jitter by 13-28% on 7 of 8 (clip, angle) pairs,
# stable across window percentiles 25/40/60. Whatever else is wrong with the
# filter, it earns its place in the quiet stretches and this is the setting
# that was measured doing so.
KALMAN_ACCEL_STD_QUIET_M_S2 = 20.0

# Ceiling: applied at the fastest measured motion. 200 retained 85% of the raw
# peak wrist speed against 59% at 20, while costing only 3.4 percentage points
# of the quiet-frame jitter gain on IMG_7718. It is the highest value in the
# measured sweep, so it is an endpoint of the evidence rather than an
# extrapolation beyond it.
#
# NOT VALIDATED AS A PAIR. Both numbers come from runs where ONE constant
# applied to the whole clip. Nothing has yet measured them working as a
# schedule, which is what check_adaptive (or the notebook's part F) is for.
# Until that runs, treat this as a hypothesis with well-chosen endpoints.
KALMAN_ACCEL_STD_FAST_M_S2 = 200.0

# Percentile of wrist speed treated as "full speed" for normalisation.
# Not the maximum: a single dropout frame can produce a speed spike several
# times the real peak (IMG_7701 measured 13.03 against genuine peaks around 5),
# and dividing by that would flatten the schedule across the whole clip.
KALMAN_ADAPTIVE_REFERENCE_PERCENTILE = 95.0

# Master switch. False reproduces the fixed-Q filter bit for bit.
#
# DEFAULTS TO FALSE ON PURPOSE. Every other constant in this file was set
# after a measurement; this one has not been through that yet. Turn it on when
# the A/B in the notebook says it should be on, and record the numbers here
# when you do.
KALMAN_ADAPTIVE_ACCEL = True

# Percentile of a joint's OWN speed treated as its noise-only baseline, and
# subtracted before normalising. Without this the scheme fails outright: on
# synthetic frames every joint including the hip sat near the accel ceiling
# for the whole clip, because landmark noise differenced frame to frame reads
# as motion. 50 (the median) works because roughly 75% of a clip is the player
# standing between strokes, so the median frame IS a quiet frame. On footage
# that is mostly motion this assumption breaks and the value needs revisiting.
KALMAN_ADAPTIVE_FLOOR_PERCENTILE = 50.0