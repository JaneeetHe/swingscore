"""
Perception module: video -> per-frame joint coordinates -> swing segments.

Two responsibilities, kept as separate pure functions so each can be tested
independently and called from notebooks:

    extract_landmarks(video_path)         -> (frames, meta)
    detect_swings(frames, fps)            -> [(start, end), ...]

Neither function touches the database. pipeline.py is responsible for
orchestration and progress reporting.

COORDINATE CONVENTION
---------------------
MediaPipe returns landmarks normalised to [0, 1] independently on each axis,
which distorts angles on non-square video (a 16:9 frame squeezes x). We store
aspect-corrected coordinates:

    x_stored = x_normalised * (width / height)
    y_stored = y_normalised

This keeps the data resolution-independent (so Kalman noise parameters do not
need retuning per video) while making three-point angle computation geometrically
correct. Multiply by `height` from meta to recover pixel coordinates for overlay
rendering.
"""

from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from scipy.signal import find_peaks

from config import (
    LANDMARK_INDICES,
    MIN_LANDMARK_VISIBILITY,
    POSE_MODEL_PATH,
    SEGMENT_MIN_GAP_SECONDS,
    SEGMENT_PEAK_STD_FACTOR,
    SEGMENT_POST_FRAMES,
    SEGMENT_PRE_FRAMES,
    SEGMENT_SMOOTH_WINDOW,
    TRACKED_JOINTS,
)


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
              "joints": {joint_name: {"x": float, "y": float,
                                      "visibility": float}} or None,
              "low_confidence": bool,
            }
        meta: {"fps", "width", "height", "frame_count", "detection_rate"}
    """
    # Imported here so that importing this module (e.g. for detect_swings in a
    # notebook) does not pay the MediaPipe import cost.
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision as mp_vision

    if not POSE_MODEL_PATH.exists():
        raise FileNotFoundError(
            f"MediaPipe model not found at {POSE_MODEL_PATH}. "
            "Download pose_landmarker.task into the project root."
        )

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    aspect = width / height if height else 1.0

    options = mp_vision.PoseLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(POSE_MODEL_PATH)),
        running_mode=mp_vision.RunningMode.VIDEO,
        num_poses=1,
        min_pose_detection_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    frames: List[dict] = []
    detected_count = 0

    try:
        with mp_vision.PoseLandmarker.create_from_options(options) as landmarker:
            idx = 0
            while True:
                ok, frame_bgr = cap.read()
                if not ok:
                    break

                timestamp_ms = int(idx * 1000 / fps)
                frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(
                    image_format=mp.ImageFormat.SRGB, data=frame_rgb
                )

                result = landmarker.detect_for_video(mp_image, timestamp_ms)

                if result.pose_landmarks:
                    landmarks = result.pose_landmarks[0]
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

                    frames.append(
                        {
                            "frame_index": idx,
                            "timestamp_ms": timestamp_ms,
                            "detected": True,
                            "joints": joints,
                            "low_confidence": min_vis < MIN_LANDMARK_VISIBILITY,
                        }
                    )
                    detected_count += 1
                else:
                    frames.append(
                        {
                            "frame_index": idx,
                            "timestamp_ms": timestamp_ms,
                            "detected": False,
                            "joints": None,
                            "low_confidence": True,
                        }
                    )

                idx += 1
                if progress_callback and total and idx % 10 == 0:
                    progress_callback(idx / total)
    finally:
        cap.release()

    if not frames:
        raise ValueError(f"No frames decoded from {video_path}")

    meta = {
        "fps": fps,
        "width": width,
        "height": height,
        "frame_count": len(frames),
        "detection_rate": detected_count / len(frames),
    }
    return frames, meta


# --------------------------------------------------------------------------
# Gap handling
# --------------------------------------------------------------------------


def interpolate_missing(frames: List[dict], max_gap: int = 5) -> List[dict]:
    """
    Linearly interpolate joints across short runs of undetected frames.

    MediaPipe occasionally drops a frame or two during fast motion. Leaving
    those as holes would break the velocity signal used for segmentation. Gaps
    longer than max_gap are left undetected: those are genuine tracking losses
    and should not be invented.

    Returns a new list; the input is not mutated.
    """
    out = [dict(f) for f in frames]
    n = len(out)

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
            continue  # cannot bridge, or gap too long to trust

        before = out[prev_idx]["joints"]
        after = out[gap_end]["joints"]

        for k in range(gap_start, gap_end):
            t = (k - prev_idx) / (gap_end - prev_idx)
            joints = {}
            for name in TRACKED_JOINTS:
                joints[name] = {
                    "x": before[name]["x"] + t * (after[name]["x"] - before[name]["x"]),
                    "y": before[name]["y"] + t * (after[name]["y"] - before[name]["y"]),
                    "visibility": 0.0,  # interpolated, not observed
                }
            out[k]["joints"] = joints
            out[k]["detected"] = True
            out[k]["interpolated"] = True
            out[k]["low_confidence"] = True

    return out


# --------------------------------------------------------------------------
# Swing segmentation
# --------------------------------------------------------------------------


def compute_wrist_velocity(frames: List[dict], joint: str = "right_wrist") -> np.ndarray:
    """
    Frame-to-frame speed of a joint, smoothed with a moving average.

    Returns an array of length len(frames); entry i is the speed between frame
    i-1 and i, with entry 0 set to 0. Undetected frames contribute 0.
    """
    positions = np.full((len(frames), 2), np.nan)
    for i, f in enumerate(frames):
        if f["detected"] and f["joints"]:
            positions[i] = (f["joints"][joint]["x"], f["joints"][joint]["y"])

    diffs = np.diff(positions, axis=0)
    speed = np.linalg.norm(diffs, axis=1)
    speed = np.nan_to_num(speed, nan=0.0)
    speed = np.concatenate([[0.0], speed])

    window = SEGMENT_SMOOTH_WINDOW
    if window > 1 and len(speed) >= window:
        kernel = np.ones(window) / window
        speed = np.convolve(speed, kernel, mode="same")

    return speed


def detect_swings(
    frames: List[dict],
    fps: float,
    pre_frames: int = SEGMENT_PRE_FRAMES,
    post_frames: int = SEGMENT_POST_FRAMES,
) -> List[Tuple[int, int]]:
    """
    Detect individual swings as peaks in wrist speed.

    Each forehand produces one dominant wrist-speed spike around contact. The
    threshold is mean + k*std of the speed signal, so it adapts to the scale of
    each video rather than relying on an absolute value. A minimum separation of
    one second prevents a single swing's shoulder from being counted twice.

    Returns a list of (start_frame, end_frame) tuples, inclusive, clipped to the
    video bounds and sorted by time.
    """
    if len(frames) < pre_frames + post_frames:
        return []

    speed = compute_wrist_velocity(frames)

    finite = speed[np.isfinite(speed)]
    if finite.size == 0 or np.allclose(finite, 0):
        return []

    threshold = float(np.mean(finite) + SEGMENT_PEAK_STD_FACTOR * np.std(finite))
    min_distance = max(1, int(fps * SEGMENT_MIN_GAP_SECONDS))

    peaks, _ = find_peaks(speed, height=threshold, distance=min_distance)

    segments = []
    for peak in peaks:
        start = max(0, int(peak) - pre_frames)
        end = min(len(frames) - 1, int(peak) + post_frames)
        if end - start >= pre_frames:  # discard truncated stubs at video edges
            segments.append((start, end))

    return segments


# --------------------------------------------------------------------------
# Joint angles
# --------------------------------------------------------------------------


def compute_angle(a: Tuple[float, float], b: Tuple[float, float],
                  c: Tuple[float, float]) -> float:
    """
    Interior angle at vertex b formed by points a-b-c, in degrees.

    Uses the dot product of the two bone vectors. Returns NaN if either bone has
    zero length (degenerate landmarks).
    """
    v1 = np.array(a, dtype=float) - np.array(b, dtype=float)
    v2 = np.array(c, dtype=float) - np.array(b, dtype=float)

    n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
    if n1 == 0 or n2 == 0:
        return float("nan")

    cosine = np.clip(np.dot(v1, v2) / (n1 * n2), -1.0, 1.0)
    return float(np.degrees(np.arccos(cosine)))


# Angle definitions: name -> (proximal, vertex, distal)
ANGLE_DEFINITIONS = {
    "right_elbow": ("right_shoulder", "right_elbow", "right_wrist"),
    "right_knee": ("right_hip", "right_knee", "right_ankle"),
    "trunk": ("right_shoulder", "right_hip", "right_knee"),
}


def compute_joint_angles(frames: List[dict]) -> Dict[str, np.ndarray]:
    """
    Per-frame joint angle time series.

    Returns {angle_name: array of shape (len(frames),)}, with NaN wherever the
    frame had no detection.
    """
    series = {name: np.full(len(frames), np.nan) for name in ANGLE_DEFINITIONS}

    for i, f in enumerate(frames):
        if not f["detected"] or not f["joints"]:
            continue
        j = f["joints"]
        for name, (p, v, d) in ANGLE_DEFINITIONS.items():
            series[name][i] = compute_angle(
                (j[p]["x"], j[p]["y"]),
                (j[v]["x"], j[v]["y"]),
                (j[d]["x"], j[d]["y"]),
            )

    return series


# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python analyzer.py <video_path>")
        sys.exit(1)

    frames, meta = extract_landmarks(sys.argv[1])
    print(f"Frames decoded : {meta['frame_count']}")
    print(f"FPS            : {meta['fps']:.2f}")
    print(f"Resolution     : {meta['width']}x{meta['height']}")
    print(f"Detection rate : {meta['detection_rate'] * 100:.1f}%")

    frames = interpolate_missing(frames)
    segments = detect_swings(frames, meta["fps"])
    print(f"Swings detected: {len(segments)}")
    for i, (s, e) in enumerate(segments):
        print(f"  Swing {i + 1}: frames {s}-{e} "
              f"({s / meta['fps']:.2f}s - {e / meta['fps']:.2f}s)")

    angles = compute_joint_angles(frames)
    for name, arr in angles.items():
        valid = arr[~np.isnan(arr)]
        if valid.size:
            print(f"  {name:14s} min={valid.min():6.1f} max={valid.max():6.1f}")