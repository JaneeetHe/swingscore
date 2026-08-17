"""
Perception module: video -> per-frame joint data -> swing segments.

Pure functions, kept separate so each can be tested independently and called
from notebooks:

    extract_landmarks(video_path)         -> (frames, meta)
    interpolate_missing(frames, fps)      -> frames
    detect_swings(frames, fps)            -> [(start, end), ...]

Nothing here touches the database. pipeline.py owns orchestration and progress.

WORKING RESOLUTION
------------------
Every frame is downscaled to config.ANALYSIS_LONG_EDGE_PX before it reaches
MediaPipe. The Phase 3 gate runs through this same function for a reason:
landmark stability is resolution-dependent, so a gate result obtained at 4K
would not transfer to a 1080p analysis pass.

COORDINATE CONVENTIONS
----------------------
Two coordinate systems are stored per frame, for two different consumers.

1. `joints` — aspect-corrected 2D image coordinates:

       x_stored = x_normalised * (width / height)
       y_stored = y_normalised

   Resolution-independent, so nothing needs retuning per video. Multiply by
   `height` from meta to recover pixel coordinates for overlay rendering.

   NOTE: an earlier version of this docstring claimed the aspect correction
   makes three-point angle computation "geometrically correct". That is FALSE.
   It corrects non-square pixel scaling and nothing else. It does nothing about
   depth collapse, which is the problem that actually breaks 2D angles.

2. `world` — pose_world_landmarks, metric, hip-centred, in METRES. This is
   what angles are computed from. When a limb rotates through the camera axis
   its 2D projection collapses (the forearm shrinks to 3% of its own median
   length) and the shoulder-elbow-wrist triple appears collinear while the real
   arm is bent. Measured on one frame: all three landmark visibilities above
   0.99, and the 2D and 3D elbow angles differing by 114 degrees. Confidence
   and correctness are independent, and no visibility filter can fix this.

Angle computation itself lives in angles.py — it is NOT duplicated here.
"""

from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from scipy.signal import find_peaks

from config import (
    ANALYSIS_ALLOW_UPSCALE,
    ANALYSIS_LONG_EDGE_PX,
    LANDMARK_INDICES,
    MAX_INTERPOLATION_GAP_SECONDS,
    POSE_MODEL_PATH,
    SEGMENT_MIN_GAP_SECONDS,
    SEGMENT_PEAK_STD_FACTOR,
    SEGMENT_POST_SECONDS,
    SEGMENT_PRE_SECONDS,
    SEGMENT_SMOOTH_SECONDS,
    SEGMENT_SPEED_SOURCE,
    TRACKED_JOINTS,
    VISIBILITY_GATE,
    VISIBILITY_REPORT_FLAG,
    frames_from_seconds,
    odd_frames_from_seconds,
)

# angles.py indexes landmarks BY NAME. config.LANDMARK_INDICES covers only the
# right side — the six joints the Kalman bank tracks — which is not enough for
# side="left". Both sides are listed here rather than widening the config
# constant, because the filter bank genuinely only needs six.
ANGLE_LANDMARK_INDICES = {
    "left_shoulder": 11,  "right_shoulder": 12,
    "left_elbow": 13,     "right_elbow": 14,
    "left_wrist": 15,     "right_wrist": 16,
    "left_hip": 23,       "right_hip": 24,
    "left_knee": 25,      "right_knee": 26,
    "left_ankle": 27,     "right_ankle": 28,
}


class VideoOpenError(RuntimeError):
    """Raised when a video cannot be decoded, with the reason distinguished."""


# --------------------------------------------------------------------------
# Frame preparation
# --------------------------------------------------------------------------


def analysis_resize(frame: np.ndarray) -> np.ndarray:
    """
    Downscale a frame to the working resolution, preserving aspect ratio.

    Two details are not optional.

    INTER_AREA rather than the default INTER_LINEAR: bilinear 2x downscaling
    aliases, and the worst aliasing lands on small fast-moving objects — which
    is exactly the wrist, the one landmark this project cannot afford to lose.

    Even output dimensions: odd sizes break some encoders when the overlay
    video is written back out.
    """
    h, w = frame.shape[:2]
    long_edge = max(h, w)
    if long_edge <= ANALYSIS_LONG_EDGE_PX and not ANALYSIS_ALLOW_UPSCALE:
        return frame
    scale = ANALYSIS_LONG_EDGE_PX / long_edge
    new_w = max(2, int(round(w * scale / 2)) * 2)
    new_h = max(2, int(round(h * scale / 2)) * 2)
    return cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)


def open_video(video_path: str) -> cv2.VideoCapture:
    """
    Open a video, distinguishing the ways it can fail.

    cv2.VideoCapture returns False from isOpened() for every failure mode and
    tells you nothing about which one. That ambiguity cost real debugging time:
    a missing file and an undecodable codec produce identical output. Separate
    them here so pipeline.py can write a useful error_message.
    """
    import os

    if not os.path.isfile(video_path):
        raise VideoOpenError(f"No such file: {os.path.abspath(video_path)}")

    if os.path.getsize(video_path) == 0:
        raise VideoOpenError(f"File is empty: {os.path.abspath(video_path)}")

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise VideoOpenError(
            f"File exists but no OpenCV backend could decode it: {video_path}. "
            "The most likely cause is HEVC/H.265, which iPhone records by "
            "default and which the bundled FFmpeg often cannot open. Transcode "
            "to H.264 first — and do not pass any frame-rate argument while "
            "doing so, or the transcode will manufacture duplicate frames."
        )
    return cap


# --------------------------------------------------------------------------
# Perception
# --------------------------------------------------------------------------


def extract_landmarks(video_path: str, progress_callback=None):
    """
    Run MediaPipe pose detection over every frame of a video.

    Uses the Tasks API in VIDEO running mode rather than IMAGE mode: VIDEO mode
    carries tracking state between frames, which produces noticeably steadier
    landmarks on fast motion than treating each frame independently.

    Args:
        video_path: path to the input video.
        progress_callback: optional fn(fraction: float) called during decoding.

    Returns:
        frames: list of per-frame dicts, one entry per decoded frame:
            {
              "frame_index": int,
              "timestamp_ms": int,
              "detected": bool,
              "joints": {joint_name: {"x", "y", "visibility"}} or None,
              "world": np.ndarray (33, 3) in metres, or None,
              "visibility": np.ndarray (33,), or None,
              "interpolated": bool,
              "low_confidence": bool,
            }
        meta: fps, source/working dimensions, frame_count, detection_rate,
              rotation.

    The full 33-landmark `world` and `visibility` arrays are kept rather than
    just the six tracked joints, because different consumers need different
    subsets and the memory cost is trivial (786 frames is well under 1 MB).
    """
    # Imported here so that importing this module for detect_swings in a
    # notebook does not pay the MediaPipe import cost.
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision as mp_vision

    if not POSE_MODEL_PATH.exists():
        raise FileNotFoundError(
            f"MediaPipe model not found at {POSE_MODEL_PATH}. "
            "It belongs in backend/, beside the code — not the project root."
        )

    cap = open_video(video_path)

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    src_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    rotation = cap.get(cv2.CAP_PROP_ORIENTATION_META)

    options = mp_vision.PoseLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(POSE_MODEL_PATH)),
        running_mode=mp_vision.RunningMode.VIDEO,
        num_poses=1,
        min_pose_detection_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    frames: List[dict] = []
    detected_count = 0
    width = height = 0

    try:
        with mp_vision.PoseLandmarker.create_from_options(options) as landmarker:
            idx = 0
            while True:
                ok, frame_bgr = cap.read()
                if not ok:
                    break

                # Resize BEFORE computing aspect: the coordinate convention
                # must be built from the dimensions MediaPipe actually saw.
                frame_bgr = analysis_resize(frame_bgr)
                if not width:
                    height, width = frame_bgr.shape[:2]
                aspect = width / height if height else 1.0

                timestamp_ms = int(idx * 1000 / fps)
                frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(
                    image_format=mp.ImageFormat.SRGB, data=frame_rgb
                )

                result = landmarker.detect_for_video(mp_image, timestamp_ms)

                record = {
                    "frame_index": idx,
                    "timestamp_ms": timestamp_ms,
                    "detected": False,
                    "joints": None,
                    "world": None,
                    "visibility": None,
                    "interpolated": False,
                    "low_confidence": True,
                }

                if result.pose_landmarks:
                    landmarks = result.pose_landmarks[0]
                    world_lms = result.pose_world_landmarks[0]

                    joints = {}
                    min_vis = 1.0
                    for name in TRACKED_JOINTS:
                        lm = landmarks[LANDMARK_INDICES[name]]
                        joints[name] = {
                            "x": lm.x * aspect,
                            "y": lm.y,
                            "visibility": lm.visibility,
                        }
                        min_vis = min(min_vis, lm.visibility)

                    record.update(
                        detected=True,
                        joints=joints,
                        world=np.array([[p.x, p.y, p.z] for p in world_lms],
                                       dtype=float),
                        visibility=np.array([p.visibility for p in landmarks],
                                            dtype=float),
                        # Layer 1 report flag only. This is NOT the gate that
                        # decides whether an angle is computed — that lives in
                        # angles.py and uses a stricter threshold.
                        low_confidence=min_vis < VISIBILITY_REPORT_FLAG,
                    )
                    detected_count += 1

                frames.append(record)

                idx += 1
                if progress_callback and total and idx % 10 == 0:
                    progress_callback(min(1.0, idx / total))
    finally:
        cap.release()

    if not frames:
        raise VideoOpenError(f"No frames decoded from {video_path}")

    meta = {
        "fps": fps,
        "width": width,
        "height": height,
        "source_width": src_width,
        "source_height": src_height,
        "frame_count": len(frames),
        "detection_rate": detected_count / len(frames),
        # 90 or 270 means the source was shot in a rotated orientation. OpenCV
        # applies this automatically by default, but that is a default and not
        # a guarantee — it can be disabled, and other backends differ. It
        # matters because MediaPipe does not error on an upside-down person; it
        # returns confident, entirely wrong landmarks. Verify with --dump-frame.
        "rotation": rotation,
    }
    return frames, meta


# --------------------------------------------------------------------------
# Gap handling
# --------------------------------------------------------------------------


def interpolate_missing(frames: List[dict], fps: float,
                        max_gap_seconds: float = MAX_INTERPOLATION_GAP_SECONDS
                        ) -> List[dict]:
    """
    Linearly interpolate across short runs of undetected frames.

    MediaPipe occasionally drops a frame or two during fast motion. Leaving
    holes would break the velocity signal used for segmentation. Longer gaps
    are genuine tracking losses and are left alone rather than invented.

    The budget is expressed in SECONDS, not frames. The previous hardcoded
    5-frame limit was chosen at 29 fps, where it spans 0.17 s; at 60 fps the
    same 5 frames span only 0.083 s — narrower than the admission gate allows,
    which would have produced the contradiction of a gate calling a gap
    repairable that this function could not actually bridge.

    Both the 2D `joints` and the 3D `world` arrays are interpolated.
    Interpolated frames are flagged (interpolated=True, visibility zeroed) so
    Layer 1 can distinguish them from real observations.

    Returns a new list; the input is not mutated.
    """
    out = [dict(f) for f in frames]
    n = len(out)
    max_gap = frames_from_seconds(max_gap_seconds, fps, minimum=1)

    i = 0
    while i < n:
        if out[i]["detected"]:
            i += 1
            continue

        gap_start = i
        while i < n and not out[i]["detected"]:
            i += 1
        gap_end = i  # first detected frame after the gap

        prev_idx = gap_start - 1
        gap_len = gap_end - gap_start
        if prev_idx < 0 or gap_end >= n or gap_len > max_gap:
            continue  # cannot bridge, or too long to trust

        before, after = out[prev_idx], out[gap_end]

        for k in range(gap_start, gap_end):
            t = (k - prev_idx) / (gap_end - prev_idx)

            joints = {}
            for name in TRACKED_JOINTS:
                b, a = before["joints"][name], after["joints"][name]
                joints[name] = {
                    "x": b["x"] + t * (a["x"] - b["x"]),
                    "y": b["y"] + t * (a["y"] - b["y"]),
                    "visibility": 0.0,  # interpolated, not observed
                }

            out[k]["joints"] = joints
            out[k]["world"] = (
                before["world"] + t * (after["world"] - before["world"])
            )
            # Zeroed rather than interpolated: a synthesised coordinate has no
            # observational confidence, and angles.py must gate it out.
            out[k]["visibility"] = np.zeros_like(before["visibility"])
            out[k]["detected"] = True
            out[k]["interpolated"] = True
            out[k]["low_confidence"] = True

    return out


# --------------------------------------------------------------------------
# Swing segmentation
# --------------------------------------------------------------------------


def compute_wrist_speed(frames: List[dict], fps: float,
                        joint: str = "right_wrist",
                        source: str = SEGMENT_SPEED_SOURCE) -> np.ndarray:
    """
    Smoothed wrist speed per frame, in units per SECOND.

    source="world_3d" (default) uses metric world landmarks. This is the
    correct choice: the 2D projection understates true wrist speed exactly
    when the wrist moves toward the camera, which is precisely the moment peak
    detection needs to see. World landmarks are hip-centred, which as a side
    effect removes whole-body translation from the signal — desirable here,
    since footwork should not register as a swing.

    source="projected_2d" reproduces the old behaviour so the two can be
    compared on real footage. The difference has never been measured.

    VISIBILITY GATING (closes DEVLOG Day 8 design gap 2):
    A frame's position is trusted only if it is a genuine observation with
    joint visibility >= VISIBILITY_GATE, or a short interpolated fill
    (interpolated=True — already bounded by MAX_INTERPOLATION_GAP_SECONDS and
    left untouched here). `detected=True` alone is not enough: self-occlusion
    makes MediaPipe return a confident detection carrying an inferred,
    low-visibility coordinate rather than reporting a miss. Letting that
    coordinate into the differencing produced a phantom speed peak on
    IMG_7701 (13.03 vs two genuine peaks around 5) — 2.5x the real signal,
    from the same swing repeated. Untrusted frames become NaN here; a NaN
    position poisons both the diff into it and the diff out of it, which
    widens the resulting zero-notch by one extra frame on each side. That is
    an accepted cost — a short flat notch in the speed signal is a much
    smaller failure mode than a fabricated peak.

    Returns an array of len(frames); entry 0 is 0. Speed is divided by dt so
    the magnitude is comparable across frame rates rather than shrinking as
    fps rises.
    """
    if source not in ("world_3d", "projected_2d"):
        raise ValueError(f"Unknown SEGMENT_SPEED_SOURCE: {source}")

    n = len(frames)
    if n == 0:
        return np.zeros(0)

    def _trusted(f: dict, vis: float) -> bool:
        return f["interpolated"] or vis >= VISIBILITY_GATE

    if source == "world_3d":
        idx = LANDMARK_INDICES[joint]
        positions = np.full((n, 3), np.nan)
        for i, f in enumerate(frames):
            if f["detected"] and f["world"] is not None and f["visibility"] is not None:
                vis = float(f["visibility"][idx])
                if _trusted(f, vis):
                    positions[i] = f["world"][idx]
    else:
        positions = np.full((n, 2), np.nan)
        for i, f in enumerate(frames):
            if f["detected"] and f["joints"]:
                vis = f["joints"][joint]["visibility"]
                if _trusted(f, vis):
                    positions[i] = (f["joints"][joint]["x"], f["joints"][joint]["y"])

    dt = 1.0 / fps if fps else 1.0
    diffs = np.diff(positions, axis=0)
    speed = np.linalg.norm(diffs, axis=1) / dt
    speed = np.nan_to_num(speed, nan=0.0)
    speed = np.concatenate([[0.0], speed])

    window = odd_frames_from_seconds(SEGMENT_SMOOTH_SECONDS, fps, minimum=3)
    if window > 1 and len(speed) >= window:
        speed = np.convolve(speed, np.ones(window) / window, mode="same")

    return speed


# Backwards-compatible alias — the old name said "velocity" but returned a
# scalar speed, which caused confusion in the notebooks.
compute_wrist_velocity = compute_wrist_speed


def detect_swings(
    frames: List[dict],
    fps: float,
    pre_seconds: float = SEGMENT_PRE_SECONDS,
    post_seconds: float = SEGMENT_POST_SECONDS,
) -> List[Tuple[int, int]]:
    """
    Detect individual swings as peaks in wrist speed.

    Each forehand produces one dominant wrist-speed spike around contact. The
    threshold is mean + k*std of the speed signal, so it adapts to the scale of
    each video rather than relying on an absolute value.

    That adaptivity is worth being honest about: it does NOT protect against a
    clip whose content is wrong. On footage of someone walking, gesturing, or
    demonstrating slowly, the same code happily reports "3 swings" — local
    maxima are local maxima. Clip content is a qualification problem, handled
    upstream by check_clip.py and check_gate.py, not a threshold problem.

    Windows are given in seconds and converted here, so the same values behave
    identically at 29 and 60 fps.

    Returns (start_frame, end_frame) tuples, inclusive, clipped to bounds.
    """
    pre_frames = frames_from_seconds(pre_seconds, fps)
    post_frames = frames_from_seconds(post_seconds, fps)

    if len(frames) < pre_frames + post_frames:
        return []

    speed = compute_wrist_speed(frames, fps)

    finite = speed[np.isfinite(speed)]
    if finite.size == 0 or np.allclose(finite, 0):
        return []

    threshold = float(np.mean(finite) + SEGMENT_PEAK_STD_FACTOR * np.std(finite))
    min_distance = frames_from_seconds(SEGMENT_MIN_GAP_SECONDS, fps)

    peaks, _ = find_peaks(speed, height=threshold, distance=min_distance)

    segments = []
    for peak in peaks:
        start = max(0, int(peak) - pre_frames)
        end = min(len(frames) - 1, int(peak) + post_frames)
        # Discard stubs at the video edges. Note this also drops a genuine
        # swing that happens within pre_seconds of the start — a reason to
        # leave a couple of idle seconds at the head of a take.
        if end - start >= pre_frames:
            segments.append((start, end))

    return segments


def describe_peaks(frames: List[dict], fps: float) -> List[dict]:
    """
    Report every detected peak with the numbers needed to judge it.

    Segmentation tuning is impossible from segment bounds alone, because two
    peaks close together produce overlapping windows that look like one long
    stretch. This exposes peak positions, spacing and prominence directly, so
    a double-count can be told apart from two genuine strokes.
    """
    speed = compute_wrist_speed(frames, fps)
    if speed.size == 0:
        return []

    threshold = float(np.mean(speed) + SEGMENT_PEAK_STD_FACTOR * np.std(speed))
    min_distance = frames_from_seconds(SEGMENT_MIN_GAP_SECONDS, fps)
    peaks, props = find_peaks(speed, height=threshold, distance=min_distance)

    out = []
    for n, p in enumerate(peaks):
        out.append({
            "peak_frame": int(p),
            "time_s": float(p / fps),
            "speed": float(speed[p]),
            "gap_from_prev_s": (float((p - peaks[n - 1]) / fps)
                                if n else None),
        })
    return out


# --------------------------------------------------------------------------
# Joint angles
#
# Deliberately NOT implemented here. angles.py owns ANGLE_DEFINITIONS, the
# visibility gate, the per-frame status enum and the quality report. Keeping a
# second copy of the angle code in this module is what allowed the 2D version
# to survive after the 3D decision had been made.
# --------------------------------------------------------------------------


def to_angle_frames(frames: List[dict]) -> List[dict]:
    """
    Adapt perception output into the shape angles.compute_series expects.

    angles.py indexes landmarks BY NAME — it evaluates
    `name not in points for name in chain`. Passing the raw (33, 3) array made
    `not points` hit numpy's ambiguous-truth-value error. The full array stays
    on the frame record for the speed signal and the Kalman bank; this adapter
    projects it down to the named subset.
    """
    out = []
    for f in frames:
        if not f["detected"] or f["world"] is None:
            out.append({"world": None, "visibility": None})
            continue
        w, v = f["world"], f["visibility"]
        out.append({
            "world": {n: w[i] for n, i in ANGLE_LANDMARK_INDICES.items()},
            "visibility": {n: float(v[i])
                           for n, i in ANGLE_LANDMARK_INDICES.items()},
        })
    return out


def compute_joint_angles(frames: List[dict], side: str = "right") -> Dict:
    """Thin delegate to angles.compute_series. See that module for semantics."""
    from angles import compute_series

    return compute_series(to_angle_frames(frames), side=side)


# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--dump-frame", type=int, default=None,
                    help="Write this frame to orient_check.jpg and exit. Use "
                         "it to confirm the picture is the right way up before "
                         "trusting any landmark output.")
    ap.add_argument("--speed-csv", default=None,
                    help="Write the wrist-speed signal to a CSV for plotting. "
                         "Faster than guessing at segmentation parameters.")
    args = ap.parse_args()

    if args.dump_frame is not None:
        cap = open_video(args.video)
        cap.set(cv2.CAP_PROP_POS_FRAMES, args.dump_frame)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            raise SystemExit(f"Could not read frame {args.dump_frame}")
        cv2.imwrite("orient_check.jpg", analysis_resize(frame))
        print(f"Wrote orient_check.jpg from frame {args.dump_frame}. "
              "Open it and confirm the athlete is upright.")
        raise SystemExit(0)

    frames, meta = extract_landmarks(args.video)
    print(f"Frames decoded : {meta['frame_count']}")
    print(f"FPS            : {meta['fps']:.2f}")
    print(f"Source         : {meta['source_width']}x{meta['source_height']}")
    print(f"Working        : {meta['width']}x{meta['height']}")
    print(f"Rotation meta  : {meta['rotation']:.0f} deg")
    print(f"Detection rate : {meta['detection_rate'] * 100:.1f}%")

    if meta["rotation"] not in (0.0, 180.0):
        print("  NOTE non-zero rotation metadata — verify orientation with "
              "--dump-frame before trusting anything below.")

    frames = interpolate_missing(frames, meta["fps"])
    n_interp = sum(1 for f in frames if f["interpolated"])
    budget = frames_from_seconds(MAX_INTERPOLATION_GAP_SECONDS, meta["fps"])
    print(f"Interpolated   : {n_interp} frames (budget {budget} per gap)")

    segments = detect_swings(frames, meta["fps"])
    print(f"Swings detected: {len(segments)}  "
          f"[speed source: {SEGMENT_SPEED_SOURCE}]")
    for i, (s, e) in enumerate(segments):
        print(f"  Swing {i + 1}: frames {s}-{e} "
              f"({s / meta['fps']:.2f}s - {e / meta['fps']:.2f}s)")

    print("\nPeaks (segment windows overlap, peaks do not — judge here):")
    for i, p in enumerate(describe_peaks(frames, meta["fps"])):
        gap = ("" if p["gap_from_prev_s"] is None
               else f"  gap {p['gap_from_prev_s']:.2f}s")
        print(f"  peak {i + 1}: frame {p['peak_frame']:4d} "
              f"({p['time_s']:5.2f}s)  speed {p['speed']:6.2f}{gap}")

    if args.speed_csv:
        speed = compute_wrist_speed(frames, meta["fps"])
        with open(args.speed_csv, "w", encoding="utf-8") as fh:
            fh.write("frame,time_s,speed\n")
            for i, v in enumerate(speed):
                fh.write(f"{i},{i / meta['fps']:.4f},{v:.6f}\n")
        print(f"\nWrote {args.speed_csv} ({len(speed)} rows)")

    try:
        series = compute_joint_angles(frames)
    except ImportError:
        print("angles.py not importable; skipping angle summary")
    else:
        print()
        for name, samples in series.items():
            vals = [s.value for s in samples
                    if getattr(s, "usable", False)
                    and getattr(s, "value", None) is not None]
            if vals:
                print(f"  {name:16s} n={len(vals):4d} "
                      f"min={min(vals):6.1f} max={max(vals):6.1f}")