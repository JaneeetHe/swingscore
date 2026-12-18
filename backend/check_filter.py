"""
Measure what the Kalman filter actually does to a real clip.

WHY THIS EXISTS
---------------
Nothing currently answers "does filtering reduce geometric error". The two
numbers that look like they should:

  filter_trajectories() -> rmse
      This is the distance between raw and filtered positions. It measures how
      much the filter CHANGED the data, not how much error it removed. It rises
      monotonically as smoothing increases, so "RMSE went down" and "the
      estimate got better" are not the same claim -- they are close to opposite
      ones. Reported below as adjustment_m, never as error.

  bone_cv.py -> cv_3d
      Reads f["world"] only. It never touches world_filtered, so it cannot see
      the filter at all.

Bone-length CV is the right instrument, for the reason bone_cv.py's own
docstring gives: a rigid bone cannot change length, so variation in its
measured length is pure measurement artefact. It needs no ground truth and no
anatomical constant -- CV divides by the subject's own mean, so it is
comparable across people of different builds. This script computes it on both
raw and filtered coordinates over an IDENTICAL frame mask, which is the
comparison that was missing.

WHAT IT CANNOT TELL YOU
-----------------------
Bone CV will not reach zero however the filter is tuned. The filter bank is 18
independent per-(joint, axis) filters with nothing coupling them, so no filter
knows that elbow and wrist are joined by a bone. Smoothing each coordinate
separately reduces variance incidentally; it cannot constrain a length. A
residual CV floor is structural, not a tuning failure.

Legs are the control, per bone_cv.py: they do not sweep during a forehand, so
if thigh/shank CV moves the same way as forearm/upper_arm, the cause is the
setup rather than the swing geometry.

USAGE
-----
    python check_filter.py IMG_7718.mov
    python check_filter.py IMG_7718.mov IMG_7704.mov
    python check_filter.py IMG_7718.mov --sweep
    python check_filter.py IMG_7718.mov --accel 40
"""

from __future__ import annotations

import argparse
from typing import Dict, List, Optional

import numpy as np

import analyzer
import kalman_filter
from config import (
    KALMAN_ACCEL_STD_M_S2,
    LANDMARK_INDICES,
    TRACKED_JOINTS,
    VISIBILITY_GATE,
)

# Same bones as bone_cv.py, and the same reasoning: the first two sweep through
# the camera axis during a forehand, the last two are the control. All four use
# joints that are in TRACKED_JOINTS, so all four have filtered coordinates.
BONES = {
    "forearm": ("right_elbow", "right_wrist"),
    "upper_arm": ("right_shoulder", "right_elbow"),
    "thigh": ("right_hip", "right_knee"),
    "shank": ("right_knee", "right_ankle"),
}

# Sweep values for --sweep. Bracketed around the config default so the shape of
# the response is visible rather than just the value at one point.
SWEEP_ACCEL = [200.0, 80.0, 40.0, 20.0, 10.0, 5.0, 2.0]


def observation_mask(frames: List[dict], joints: List[str]) -> np.ndarray:
    """
    Frames where EVERY named joint is a genuine observation.

    Uses kalman_filter._is_observation directly rather than reimplementing the
    criterion, so this can never drift from what the filter itself trusted.
    A private import is the lesser evil here: a second copy of the rule is how
    two components end up disagreeing about which frames were real.
    """
    idxs = [LANDMARK_INDICES[j] for j in joints]
    return np.array(
        [all(kalman_filter._is_observation(f, i) for i in idxs) for f in frames],
        dtype=bool,
    )


def bone_lengths(
    frames: List[dict], a: str, b: str, mask: np.ndarray, source: str
) -> Optional[np.ndarray]:
    """
    Per-frame length of bone (a, b) over the masked frames.

    source="raw"      -> frame["world"][landmark_idx]
    source="filtered" -> frame["world_filtered"][joint_name]

    The SAME mask is passed for both, which is the point: comparing a raw CV
    computed over one frame population against a filtered CV computed over
    another measures the difference in populations, not the filter.
    """
    ia, ib = LANDMARK_INDICES[a], LANDMARK_INDICES[b]
    out = []
    for keep, f in zip(mask, frames):
        if not keep:
            continue
        if source == "raw":
            pa, pb = f["world"][ia], f["world"][ib]
        else:
            wf = f.get("world_filtered") or {}
            pa, pb = wf.get(a), wf.get(b)
            if pa is None or pb is None:
                continue
        out.append(float(np.linalg.norm(np.asarray(pa) - np.asarray(pb))))
    return np.array(out) if out else None


def cv(values: Optional[np.ndarray]) -> float:
    if values is None or values.size == 0 or not values.mean():
        return float("nan")
    return float(values.std() / values.mean())


def wrist_speed(
    frames: List[dict], fps: float, source: str, warmup_seconds: float = 0.25
) -> np.ndarray:
    """
    Wrist speed by consecutive differencing, from raw or filtered coordinates.

    Deliberately NOT analyzer.compute_wrist_speed: that applies its own
    smoothing and trusts interpolated frames by design (Day 9), both of which
    would blur the raw-vs-filtered contrast this function exists to show.
    Steps spanning a frame with no usable position are dropped rather than
    bridged.

    warmup_seconds drops the head of the clip, and it is not cosmetic. Each
    axis filter seeds at its first observation with velocity ZERO, so the
    estimate lurches while the velocity state catches up. Measured on synthetic
    frames: the filtered peak landed on frame 0 for every accel_std value
    tested, pinning "peak retained" at a constant 0.74x and hiding the fact
    that the real peak falls monotonically with smoothing. Dropping the head
    recovered the trend. The same transient exists for every joint; the wrist
    is where it is loud enough to become the maximum.
    """
    idx = LANDMARK_INDICES["right_wrist"]
    pos: List[Optional[np.ndarray]] = []
    for f in frames:
        if source == "raw":
            ok = f["detected"] and f["world"] is not None
            pos.append(np.asarray(f["world"][idx]) if ok else None)
        else:
            p = (f.get("world_filtered") or {}).get("right_wrist")
            pos.append(np.asarray(p) if p is not None else None)

    warmup = int(round(warmup_seconds * fps))
    speeds = []
    for i in range(max(1, warmup), len(pos)):
        if pos[i] is None or pos[i - 1] is None:
            continue
        speeds.append(float(np.linalg.norm(pos[i] - pos[i - 1]) * fps))
    return np.array(speeds) if speeds else np.array([])


def estimate_lag(frames: List[dict], max_lag: int = 12) -> Optional[int]:
    """
    Filter delay in frames, by best alignment of filtered wrist position to raw.

    A forward-only Kalman filter is causal, so its estimate trails the true
    motion. The size of that lag is what decides whether contact -- the single
    instant the whole pipeline reads (swing_analysis.locate_contact) -- is being smoothed off
    its peak. Reported in frames; divide by fps for seconds.
    """
    idx = LANDMARK_INDICES["right_wrist"]
    raw, filt = [], []
    for f in frames:
        p = (f.get("world_filtered") or {}).get("right_wrist")
        if not f["detected"] or f["world"] is None or p is None:
            continue
        raw.append(np.asarray(f["world"][idx]))
        filt.append(np.asarray(p))
    if len(raw) < 3 * max_lag:
        return None

    raw_a, filt_a = np.array(raw), np.array(filt)
    raw_c = raw_a - raw_a.mean(0)
    filt_c = filt_a - filt_a.mean(0)

    best, best_lag = -np.inf, 0
    for lag in range(max_lag + 1):
        # filtered[lag:] against raw[:len-lag] -- a positive lag means the
        # filtered signal reproduces the raw signal that many frames later.
        a = filt_c[lag:] if lag else filt_c
        b = raw_c[: len(raw_c) - lag] if lag else raw_c
        score = float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b)))
        if score > best:
            best, best_lag = score, lag
    return best_lag


def analyse(frames: List[dict], fps: float, accel: float) -> Dict:
    """Run the filter at one accel_std and collect every reported number."""
    kalman_filter.KALMAN_ACCEL_STD_M_S2 = accel  # read at call time in the bank
    filtered, adjustment = kalman_filter.filter_trajectories(frames, fps)

    bones = {}
    for name, (a, b) in BONES.items():
        mask = observation_mask(frames, [a, b])
        bones[name] = {
            "n": int(mask.sum()),
            "raw": cv(bone_lengths(frames, a, b, mask, "raw")),
            "filtered": cv(bone_lengths(filtered, a, b, mask, "filtered")),
        }

    return {
        "accel": accel,
        "bones": bones,
        "adjustment": adjustment,
        "speed_raw": wrist_speed(frames, fps, "raw"),
        "speed_filtered": wrist_speed(filtered, fps, "filtered"),
        "lag_frames": estimate_lag(filtered),
        "coverage": {
            j: float(observation_mask(frames, [j]).mean()) for j in TRACKED_JOINTS
        },
    }


def report_single(label: str, meta: Dict, res: Dict) -> None:
    fps = meta["fps"]
    print(f"\n{'=' * 72}")
    print(f"{label}   {meta['frame_count']} frames @ {fps:.2f} fps   "
          f"accel_std={res['accel']:g}")
    print("=" * 72)

    print("\nOBSERVATION COVERAGE  (fraction of frames that were real "
          "measurements)")
    print("  Everything else was predict-only: extrapolation, not smoothing.")
    for joint, frac in res["coverage"].items():
        bar = "#" * int(round(frac * 30))
        flag = "  <-- mostly extrapolated" if frac < 0.5 else ""
        print(f"    {joint:<16}{frac:6.1%}  {bar}{flag}")

    print("\nBONE-LENGTH CV  (lower is better; a rigid bone cannot change "
          "length)")
    print(f"    {'bone':<12}{'n':>6}{'raw':>9}{'filtered':>10}{'change':>10}")
    for name, r in res["bones"].items():
        if not r["n"]:
            print(f"    {name:<12}{'-':>6}{'-':>9}{'-':>10}{'-':>10}")
            continue
        delta = (r["filtered"] - r["raw"]) / r["raw"] if r["raw"] else float("nan")
        tag = "" if delta < 0 else "   <-- WORSE"
        print(f"    {name:<12}{r['n']:>6}{r['raw']:>9.4f}"
              f"{r['filtered']:>10.4f}{delta:>9.1%}{tag}")
    print("    (thigh and shank are the control: they do not sweep during a "
          "forehand)")

    print("\nADJUSTMENT MAGNITUDE  (metres the filter moved each joint)")
    print("  NOT an error measurement. This is what filter_trajectories calls")
    print("  'rmse'. It grows with smoothing by construction, so it can never")
    print("  show that filtering helped.")
    for joint in TRACKED_JOINTS:
        v = res["adjustment"].get(joint, float("nan"))
        print(f"    {joint:<16}{v:8.4f}")

    sr, sf = res["speed_raw"], res["speed_filtered"]
    if sr.size and sf.size:
        print("\nWRIST SPEED  (m/s)")
        print(f"    {'':<12}{'peak':>9}{'median':>9}")
        print(f"    {'raw':<12}{sr.max():>9.2f}{np.median(sr):>9.2f}")
        print(f"    {'filtered':<12}{sf.max():>9.2f}{np.median(sf):>9.2f}")
        print(f"    peak retained: {sf.max() / sr.max():.2f}x")
        print("    A raw peak inflated by noise differencing SHOULD come down.")
        print("    Neither number is ground truth -- this shows the direction "
              "and size")
        print("    of the change, not which one is correct.")

    lag = res["lag_frames"]
    if lag is not None:
        print(f"\nFILTER LAG   {lag} frames ({lag / fps * 1000:.0f} ms)")
        print("    A forward-only filter trails the true motion. This is the")
        print("    number to weigh against contact: swing_analysis.locate_contact samples one")
        print("    instant, and a lag comparable to the contact window moves")
        print("    which instant that is.")


def report_sweep(label: str, meta: Dict, results: List[Dict]) -> None:
    print(f"\n{'=' * 72}")
    print(f"{label}   accel_std sweep   (config default = "
          f"{KALMAN_ACCEL_STD_M_S2:g})")
    print("=" * 72)
    print("\nLower accel_std = trust the model more = smoother and slower.\n")

    head = f"{'accel':>8}" + "".join(f"{b:>11}" for b in BONES)
    print(head + f"{'lag_f':>8}{'peak_ret':>10}{'adjust_m':>10}")
    print("-" * len(head + " " * 28))

    raw_row = next(iter(results))["bones"]
    print(f"{'raw':>8}" + "".join(f"{raw_row[b]['raw']:>11.4f}" for b in BONES)
          + f"{'-':>8}{'1.00x':>10}{'0.0000':>10}")

    for res in results:
        sr, sf = res["speed_raw"], res["speed_filtered"]
        ret = sf.max() / sr.max() if sr.size and sf.size and sr.max() else float("nan")
        adj = np.nanmean([res["adjustment"].get(j, np.nan) for j in TRACKED_JOINTS])
        lag = res["lag_frames"]
        mark = "  <-- config" if res["accel"] == KALMAN_ACCEL_STD_M_S2 else ""
        print(f"{res['accel']:>8.0f}"
              + "".join(f"{res['bones'][b]['filtered']:>11.4f}" for b in BONES)
              + f"{(lag if lag is not None else -1):>8}"
              + f"{ret:>9.2f}x{adj:>10.4f}" + mark)

    print("\nRead the forearm and upper_arm columns for a minimum. If the "
          "minimum sits")
    print("at the config value, the knob is already spent and further gains "
          "need a")
    print("model change, not a smaller number. Watch thigh/shank: if they move "
          "in")
    print("step, you are seeing the setup, not the swing.")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Measure what the Kalman filter does to bone geometry."
    )
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--accel", type=float, default=None,
                    help="Override KALMAN_ACCEL_STD_M_S2 for a single run.")
    ap.add_argument("--sweep", action="store_true",
                    help="Sweep accel_std instead of a single run. Landmark "
                         "extraction happens once and is reused.")
    args = ap.parse_args()

    for video in args.videos:
        print(f"\nExtracting landmarks from {video} ...")
        frames, meta = analyzer.extract_landmarks(video)
        frames = analyzer.interpolate_missing(frames, meta["fps"])

        interpolated = sum(1 for f in frames if f.get("interpolated"))
        undetected = sum(1 for f in frames if not f["detected"])
        print(f"  detection rate {meta['detection_rate']:.1%}, "
              f"{interpolated} interpolated, {undetected} undetected")

        if args.sweep:
            results = [analyse(frames, meta["fps"], a) for a in SWEEP_ACCEL]
            report_sweep(video, meta, results)
        else:
            accel = args.accel if args.accel is not None else KALMAN_ACCEL_STD_M_S2
            report_single(video, meta, analyse(frames, meta["fps"], accel))

    print("\nNote: bone CV cannot reach zero here. The 18 filters are "
          "independent")
    print("per (joint, axis), so none of them knows that two joints share a "
          "bone.")
    print("A residual floor is structural, not a tuning failure.\n")


if __name__ == "__main__":
    main()