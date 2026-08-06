"""
Standalone angle-outlier diagnostic for SwingScore Phase 2.

Purpose
-------
Resolve the DEVLOG Day 6 OPEN ISSUE: all angle series report max == 180.0
exactly, and right_elbow reports min == 4.0 degrees.

This script depends ONLY on mediapipe / opencv / numpy. It does not import
analyzer.py, config.py or any project module, so it can be run before the
angle bug is fixed and its verdict is independent of the code under suspicion.

It tests four competing hypotheses:

  H1  Dirty frames. MediaPipe never reports "not detected"; it emits
      low-confidence guessed coordinates. Low visibility -> garbage angles.
      Discriminator: section [1], visibility p05 per landmark.

  H2  Out-of-frame landmarks. Normalised coordinates outside [0, 1] mean the
      joint was extrapolated beyond the image border.
      Discriminator: section [2], out-of-frame rate.

  H3  2D projection collapse. MediaPipe's (x, y) is a camera projection. When
      a limb swings along the camera axis, the projected shoulder-elbow-wrist
      triple becomes collinear or folds back on itself even though the real
      3D arm is bent. A 2D angle is NOT an anatomical angle. This is not
      fixable by visibility filtering.
      Discriminator: section [3], limb-length coefficient of variation in 2D
      vs 3D, and section [4], per-frame 2D-vs-3D angle disagreement.

  H4  Genuine code bug in landmark selection or the dot-product formula.
      Discriminator: everything above is clean but outliers persist, plus
      section [5] cosine-saturation counts.

Usage
-----
    python diagnose_angles.py --video path/to/clip.mp4 \
                              --model pose_landmarker.task

Optional:
    --side right|left        which arm/leg to analyse (default: right)
    --dump-worst 5           dump raw landmark rows for the N worst frames
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision as mp_vision

# --- BlazePose 33-landmark indices -----------------------------------------
LM = {
    "left_shoulder": 11,
    "right_shoulder": 12,
    "left_elbow": 13,
    "right_elbow": 14,
    "left_wrist": 15,
    "right_wrist": 16,
    "left_hip": 23,
    "right_hip": 24,
    "left_knee": 25,
    "right_knee": 26,
    "left_ankle": 27,
    "right_ankle": 28,
}

EPS = 1e-8
# A cosine this close to +-1 means arccos saturated; the reported 0 / 180 is
# an artefact of clipping rather than a measured value.
SATURATION_EPS = 1e-6


# --- geometry ---------------------------------------------------------------
def joint_angle(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> tuple[float, float]:
    """
    Interior angle at vertex b, in degrees, plus the RAW (unclipped) cosine.

    Returning the raw cosine is the point of this function: a reported angle of
    exactly 180.0 is ambiguous between "the limb really is straight" and "the
    cosine overshot -1 and was clipped". The caller needs to tell them apart.

    Returns (nan, nan) for degenerate input rather than a plausible-looking
    number, so bad frames stay visible instead of silently entering the series.
    """
    v1 = a - b
    v2 = c - b
    n1 = float(np.linalg.norm(v1))
    n2 = float(np.linalg.norm(v2))
    if n1 < EPS or n2 < EPS:
        return float("nan"), float("nan")
    cos_raw = float(np.dot(v1, v2) / (n1 * n2))
    angle = float(np.degrees(np.arccos(np.clip(cos_raw, -1.0, 1.0))))
    return angle, cos_raw


def limb_length(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.linalg.norm(a - b))


# --- collection -------------------------------------------------------------
@dataclass
class FrameRecord:
    index: int
    # normalised 2D, aspect-corrected (x * width / height, y)
    xy: dict[str, np.ndarray] = field(default_factory=dict)
    # metric 3D world landmarks, origin at hip centre, units = metres
    xyz: dict[str, np.ndarray] = field(default_factory=dict)
    visibility: dict[str, float] = field(default_factory=dict)
    raw_x: dict[str, float] = field(default_factory=dict)
    raw_y: dict[str, float] = field(default_factory=dict)
    detected: bool = False


def collect(video_path: str, model_path: str) -> tuple[list[FrameRecord], float, int, int]:
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        sys.exit(f"ERROR: cannot open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    aspect = width / height

    options = mp_vision.PoseLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=model_path),
        running_mode=mp_vision.RunningMode.VIDEO,
        num_poses=1,
        min_pose_detection_confidence=0.5,
        min_pose_presence_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    records: list[FrameRecord] = []
    with mp_vision.PoseLandmarker.create_from_options(options) as landmarker:
        idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            timestamp_ms = int(idx / fps * 1000)
            result = landmarker.detect_for_video(mp_image, timestamp_ms)

            rec = FrameRecord(index=idx)
            if result.pose_landmarks:
                rec.detected = True
                lms = result.pose_landmarks[0]
                worlds = result.pose_world_landmarks[0] if result.pose_world_landmarks else None
                for name, i in LM.items():
                    lm = lms[i]
                    # aspect-corrected 2D, matching the project's stated convention
                    rec.xy[name] = np.array([lm.x * aspect, lm.y], dtype=np.float64)
                    rec.raw_x[name] = float(lm.x)
                    rec.raw_y[name] = float(lm.y)
                    rec.visibility[name] = float(lm.visibility)
                    if worlds is not None:
                        w = worlds[i]
                        rec.xyz[name] = np.array([w.x, w.y, w.z], dtype=np.float64)
            records.append(rec)
            idx += 1

    cap.release()
    return records, fps, width, height


# --- reporting helpers ------------------------------------------------------
def pct(values: np.ndarray, q: float) -> float:
    v = values[~np.isnan(values)]
    return float(np.percentile(v, q)) if v.size else float("nan")


def cv_of(values: np.ndarray) -> float:
    """Coefficient of variation, ignoring NaN. Scale-free, so 2D and 3D compare."""
    v = values[~np.isnan(values)]
    if v.size == 0 or np.mean(v) < EPS:
        return float("nan")
    return float(np.std(v) / np.mean(v))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--model", default="pose_landmarker.task")
    ap.add_argument("--side", default="right", choices=["right", "left"])
    ap.add_argument("--dump-worst", type=int, default=5)
    args = ap.parse_args()

    s = args.side
    chains = {
        "elbow": (f"{s}_shoulder", f"{s}_elbow", f"{s}_wrist"),
        "knee": (f"{s}_hip", f"{s}_knee", f"{s}_ankle"),
        "shoulder": (f"{s}_elbow", f"{s}_shoulder", f"{s}_hip"),
    }
    limbs = {
        "upper_arm": (f"{s}_shoulder", f"{s}_elbow"),
        "forearm": (f"{s}_elbow", f"{s}_wrist"),
        "thigh": (f"{s}_hip", f"{s}_knee"),
        "shank": (f"{s}_knee", f"{s}_ankle"),
    }

    records, fps, width, height = collect(args.video, args.model)
    n = len(records)
    detected = [r for r in records if r.detected]
    has_world = bool(detected and detected[0].xyz)

    print("=" * 72)
    print(f"SwingScore angle diagnostic  |  {args.video}")
    print(f"{n} frames, {fps:.2f} fps, {width}x{height}, side={s}")
    print(f"detection rate: {len(detected)}/{n} = {100*len(detected)/max(n,1):.1f}%")
    print(f"world landmarks available: {has_world}")
    print("=" * 72)

    # --- [1] visibility ----------------------------------------------------
    print("\n[1] VISIBILITY DISTRIBUTION  (tests H1: dirty frames)")
    print(f"{'landmark':<16}{'min':>8}{'p05':>8}{'p25':>8}{'median':>9}")
    joint_names = sorted({name for chain in chains.values() for name in chain})
    vis_flag = False
    for name in joint_names:
        vals = np.array([r.visibility.get(name, np.nan) for r in detected])
        p05 = pct(vals, 5)
        print(f"{name:<16}{np.nanmin(vals):>8.3f}{p05:>8.3f}"
              f"{pct(vals,25):>8.3f}{pct(vals,50):>9.3f}")
        if p05 < 0.5:
            vis_flag = True
    print(f"  -> H1 {'SUPPORTED' if vis_flag else 'not supported'}: "
          f"{'some landmark p05 < 0.5' if vis_flag else 'all p05 >= 0.5'}")

    # --- [2] out of frame --------------------------------------------------
    print("\n[2] OUT-OF-FRAME LANDMARKS  (tests H2)")
    oof_flag = False
    for name in joint_names:
        oof = sum(
            1 for r in detected
            if not (0.0 <= r.raw_x.get(name, 0.5) <= 1.0
                    and 0.0 <= r.raw_y.get(name, 0.5) <= 1.0)
        )
        rate = 100 * oof / max(len(detected), 1)
        print(f"{name:<16}{oof:>6} frames  {rate:>6.1f}%")
        if rate > 1.0:
            oof_flag = True
    print(f"  -> H2 {'SUPPORTED' if oof_flag else 'not supported'}")

    # --- [3] limb length stability ----------------------------------------
    print("\n[3] LIMB LENGTH STABILITY  (tests H3: 2D projection collapse)")
    print("    A rigid bone cannot change length. High CV in 2D but low CV in")
    print("    3D means the limb is rotating through the camera axis and the")
    print("    2D angle is a projection artefact, not an anatomical angle.")
    print(f"{'limb':<12}{'CV_2D':>9}{'CV_3D':>9}{'min/med_2D':>12}")
    proj_flag = False
    for lname, (p, q) in limbs.items():
        l2 = np.array([limb_length(r.xy[p], r.xy[q]) if r.detected else np.nan
                       for r in records])
        l3 = (np.array([limb_length(r.xyz[p], r.xyz[q]) if r.detected and r.xyz else np.nan
                        for r in records]) if has_world else np.full(n, np.nan))
        cv2d, cv3d = cv_of(l2), cv_of(l3)
        med = pct(l2, 50)
        ratio = (np.nanmin(l2) / med) if med > EPS else np.nan

        # Two independent triggers. The CV comparison catches sustained
        # collapse; the min/med ratio catches brief but total collapse, which
        # the CV can miss because a handful of frames barely move the standard
        # deviation. A bone that projects to 11% of its median length is
        # collapsed regardless of what the CV says.
        cv_trigger = cv2d > 0.20 and (np.isnan(cv3d) or cv3d < cv2d / 2)
        collapse_trigger = ratio < 0.30
        mark = ""
        if collapse_trigger:
            mark = "  <- collapses to " + f"{100*ratio:.0f}% of median"
        print(f"{lname:<12}{cv2d:>9.3f}{cv3d:>9.3f}{ratio:>12.3f}{mark}")
        if cv_trigger or collapse_trigger:
            proj_flag = True
    print(f"  -> H3 {'SUPPORTED' if proj_flag else 'not supported'}")

    # --- [4] 2D vs 3D angle -------------------------------------------------
    print("\n[4] ANGLE SERIES: 2D vs 3D  (tests H3 and H4)")
    worst: list[tuple[float, int, str]] = []
    for jname, (a, b, c) in chains.items():
        ang2, cos2, ang3 = [], [], []
        for r in records:
            if not r.detected:
                ang2.append(np.nan); cos2.append(np.nan); ang3.append(np.nan)
                continue
            v2, cr2 = joint_angle(r.xy[a], r.xy[b], r.xy[c])
            ang2.append(v2); cos2.append(cr2)
            if has_world and r.xyz:
                v3, _ = joint_angle(r.xyz[a], r.xyz[b], r.xyz[c])
            else:
                v3 = np.nan
            ang3.append(v3)
        ang2 = np.array(ang2); cos2 = np.array(cos2); ang3 = np.array(ang3)
        diff = np.abs(ang2 - ang3)

        print(f"\n  {jname}:")
        print(f"    2D  min={np.nanmin(ang2):7.2f}  max={np.nanmax(ang2):7.2f}  "
              f"median={pct(ang2,50):7.2f}")
        if has_world:
            print(f"    3D  min={np.nanmin(ang3):7.2f}  max={np.nanmax(ang3):7.2f}  "
                  f"median={pct(ang3,50):7.2f}")
            print(f"    |2D-3D|  median={pct(diff,50):6.2f}  p95={pct(diff,95):6.2f}  "
                  f"max={np.nanmax(diff):6.2f}")
        sat_hi = int(np.sum(cos2 <= -1.0 + SATURATION_EPS))
        sat_lo = int(np.sum(cos2 >= 1.0 - SATURATION_EPS))
        over = int(np.sum((cos2 < -1.0) | (cos2 > 1.0)))
        print(f"    cosine saturated at -1: {sat_hi} frames   at +1: {sat_lo} frames"
              f"   outside [-1,1] before clip: {over}")
        nan_2d = int(np.sum(np.isnan(ang2)))
        print(f"    degenerate (NaN) frames: {nan_2d}")

        for i in np.argsort(-np.nan_to_num(diff))[: args.dump_worst]:
            if not np.isnan(diff[i]):
                worst.append((float(diff[i]), int(i), jname))

    # --- [5] worst-frame dump ----------------------------------------------
    if has_world and worst:
        print("\n[5] WORST DISAGREEMENT FRAMES  (raw rows for manual inspection)")
        worst.sort(reverse=True)
        for d, i, jname in worst[: args.dump_worst]:
            a, b, c = chains[jname]
            r = records[i]
            print(f"\n  frame {i} ({i/fps:.2f}s)  {jname}  |2D-3D| = {d:.1f} deg")
            for name in (a, b, c):
                print(f"    {name:<16} raw_xy=({r.raw_x[name]:.3f},{r.raw_y[name]:.3f}) "
                      f"vis={r.visibility[name]:.3f} "
                      f"world=({r.xyz[name][0]:+.3f},{r.xyz[name][1]:+.3f},"
                      f"{r.xyz[name][2]:+.3f})")

    # --- verdict ------------------------------------------------------------
    print("\n" + "=" * 72)
    print("VERDICT")
    if vis_flag:
        print("  H1 dirty frames: gate angle computation on visibility >= 0.5,")
        print("     emit NaN instead of a number, and flag the frame for Layer 1.")
    if oof_flag:
        print("  H2 out-of-frame: the framing is wrong. Re-shoot with the whole")
        print("     body inside the frame for the entire stroke.")
    if proj_flag:
        print("  H3 projection collapse: switch angle computation to")
        print("     pose_world_landmarks (3D). A 2D angle is not anatomical and")
        print("     no amount of filtering will fix it.")
    if not (vis_flag or oof_flag or proj_flag):
        print("  H1-H3 all clean. If outliers persist the fault is in landmark")
        print("  selection or the dot-product itself -> H4, real bug.")
    print("=" * 72)


if __name__ == "__main__":
    main()