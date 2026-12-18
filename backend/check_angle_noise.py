"""
Does the Kalman filter help the quantity the pipeline actually consumes?

WHY THIS EXISTS
---------------
check_filter.py measured bone-length CV and found filtering makes it slightly
WORSE on both test clips, at every accel_std tried. That is a real result but a
narrow one: bone length is not consumed anywhere downstream. DTW aligns joint
ANGLES, and an angle depends only on the DIRECTION of the two bone vectors, not
on their lengths. Direction and length are orthogonal degrees of freedom, so
the filter can perfectly well be hurting one while helping the other. Nothing
has measured the one that matters.

This script measures two things, both in degrees, neither needing ground truth.

  1. QUASI-STATIC JITTER
     In frames where the wrist is barely moving, the true joint angles are
     approximately constant, so frame-to-frame variation is measurement noise.
     Removing exactly that is what a filter is for. Reported as the median
     absolute first difference: median so one bad frame cannot set the number,
     and first difference rather than standard deviation because a slow genuine
     drift across a two-second window is not noise and should not be counted as
     though it were.

  2. CONTACT PERTURBATION
     How many degrees filtering moves each angle at the contact instant. This
     is the number with teeth. swing_analysis.locate_contact samples a SINGLE instant
     and hands it to MPC, and check_filter.py measured the filter removing 40%
     of peak wrist speed while barely touching the median -- it acts hardest
     exactly where the pipeline reads. Compared against CONTACT_NOISE_FLOOR_DEG
     and the CONTACT_SIGNIFICANCE_RATIO band, because if the filter's own
     perturbation is the size of the floor, then the filter is helping decide
     which recommendations get published.

NEITHER NUMBER IS AN ERROR MEASUREMENT
--------------------------------------
There is no ground-truth joint angle here. Lower jitter is better only under
the assumption that the true angle really is constant in the chosen windows,
which is why the window criterion and the run count are both printed. A filter
that froze its output entirely would score a perfect zero on part 1 and be
useless. Read the two parts together: the first says how much noise came out,
the second says how much signal went with it.

FRAME ALIGNMENT, WHICH IS EASY TO GET WRONG
-------------------------------------------
trajectory_aligner._dense drops any frame where ANY joint is unusable, and it
drops a DIFFERENT set of frames for raw and filtered -- the raw path applies
angles.py's visibility gate, the filtered path deliberately does not (see
filtered_angle_series). Comparing the two dense outputs index by index would
silently compare different frames to each other. This script therefore computes
angle samples per frame WITHOUT densifying, and masks to frames usable in BOTH
series, so every comparison below is same-frame.

USAGE
-----
    python check_angle_noise.py IMG_7718.mov
    python check_angle_noise.py IMG_7718.mov IMG_7704.mov
    python check_angle_noise.py IMG_7718.mov --accel 40
    python check_angle_noise.py IMG_7718.mov --static-percentile 40
"""

from __future__ import annotations

import argparse
from typing import Dict, List, Optional, Tuple

import numpy as np

import analyzer
import angles
import kalman_filter
from config import (
    CONTACT_NOISE_FLOOR_DEFAULT_DEG,
    CONTACT_NOISE_FLOOR_DEG,
    CONTACT_NOISE_RATIO,
    CONTACT_SIGNIFICANCE_RATIO,
    KALMAN_ACCEL_STD_M_S2,
)

# The four series angles.compute_series returns. Every one is reachable from
# TRACKED_JOINTS alone -- build_chains uses shoulder/elbow/wrist and
# hip/knee/ankle, compute_trunk_rotation needs both shoulders and both hips --
# so raw and filtered are comparable joint for joint with nothing missing on
# the filtered side. Verified against config.TRACKED_JOINTS rather than assumed.
ANGLE_NAMES = ("elbow", "knee", "shoulder", "trunk")

# A quiet run shorter than this is not used: too few first differences for a
# median to mean anything, and more likely a momentary pause mid-stroke than a
# genuine rest.
MIN_QUIET_RUN_SECONDS = 0.30


def raw_angle_frames(frames: List[dict]) -> List[dict]:
    """Frames shaped for angles.compute_series from RAW world landmarks."""
    return analyzer.to_angle_frames(frames)


def filtered_angle_frames(frames: List[dict]) -> List[dict]:
    """
    Frames shaped for angles.compute_series from FILTERED world landmarks.

    Mirrors trajectory_aligner.filtered_angle_series exactly, including the
    absence of a visibility key: angles.compute_angle then skips its gate,
    because re-applying MediaPipe's raw visibility score to an already-filtered
    coordinate would gate on the wrong thing. Copying that decision rather than
    inventing a new one keeps this measurement on the same footing as the
    series the pipeline really aligns.
    """
    out = []
    for f in frames:
        wf = f.get("world_filtered") or {}
        out.append({"world": {j: v for j, v in wf.items() if v is not None}})
    return out


def angle_arrays(
    raw_frames: List[dict], filt_frames: List[dict]
) -> Tuple[Dict[str, np.ndarray], Dict[str, np.ndarray], Dict[str, np.ndarray]]:
    """
    Per-frame angle values for both sources plus a shared usability mask.

    Returns (raw, filtered, usable), each keyed by angle name and each the same
    length as the input frame lists. Entries where the mask is False are NaN.
    Deliberately not densified -- see the module docstring.
    """
    raw_series = angles.compute_series(raw_frames, side="right")
    filt_series = angles.compute_series(filt_frames, side="right")

    raw, filt, usable = {}, {}, {}
    for name in ANGLE_NAMES:
        r, f = raw_series[name], filt_series[name]
        mask = np.array([a.usable and b.usable for a, b in zip(r, f)], dtype=bool)
        raw[name] = np.array(
            [s.value if m else np.nan for s, m in zip(r, mask)], dtype=float
        )
        filt[name] = np.array(
            [s.value if m else np.nan for s, m in zip(f, mask)], dtype=float
        )
        usable[name] = mask
    return raw, filt, usable


def quiet_runs(
    frames: List[dict], fps: float, percentile: float
) -> Tuple[List[Tuple[int, int]], float]:
    """
    Contiguous frame ranges where the wrist is near-stationary.

    Built from analyzer.compute_wrist_speed -- the same signal detect_swings
    works from -- so "quiet" here means the same thing it means to
    segmentation. The threshold is a percentile of the clip's own distribution
    rather than an absolute speed, so it adapts to how hard the player swings,
    for the same reason SEGMENT_PEAK_STD_FACTOR is relative.

    Returns (inclusive (start, end) pairs, the threshold used).
    """
    speed = analyzer.compute_wrist_speed(frames, fps)
    finite = speed[np.isfinite(speed)]
    if finite.size == 0:
        return [], float("nan")
    threshold = float(np.percentile(finite, percentile))

    min_len = max(3, int(round(MIN_QUIET_RUN_SECONDS * fps)))
    runs: List[Tuple[int, int]] = []
    start: Optional[int] = None
    for i, v in enumerate(speed):
        is_quiet = bool(np.isfinite(v) and v <= threshold)
        if is_quiet and start is None:
            start = i
        elif not is_quiet and start is not None:
            if i - start >= min_len:
                runs.append((start, i - 1))
            start = None
    if start is not None and len(speed) - start >= min_len:
        runs.append((start, len(speed) - 1))
    return runs, threshold


def jitter(
    values: np.ndarray, mask: np.ndarray, runs: List[Tuple[int, int]]
) -> Optional[float]:
    """
    Median absolute frame-to-frame angle change over the quiet runs, in degrees.

    A difference is counted only when BOTH of its frames are usable, so a gap
    never contributes a spurious jump across it.
    """
    diffs: List[float] = []
    for start, end in runs:
        seg, seg_mask = values[start:end + 1], mask[start:end + 1]
        for i in range(1, len(seg)):
            if seg_mask[i] and seg_mask[i - 1]:
                diffs.append(abs(float(seg[i] - seg[i - 1])))
    return float(np.median(diffs)) if diffs else None


def contact_frames(frames: List[dict], fps: float) -> List[int]:
    """
    Peak wrist-speed frame for each detected swing.

    analyzer.describe_peaks rather than a fresh peak search, so these are the
    same instants segmentation treats as contact.
    """
    return [int(p["peak_frame"]) for p in analyzer.describe_peaks(frames, fps)]


def floor_for(name: str) -> float:
    return CONTACT_NOISE_FLOOR_DEG.get(name, CONTACT_NOISE_FLOOR_DEFAULT_DEG)


def analyse(
    frames: List[dict], fps: float, accel: float, percentile: float
) -> Dict:
    """Run the filter at one accel_std and collect both measurements."""
    kalman_filter.KALMAN_ACCEL_STD_M_S2 = accel  # read at call time by the bank
    filtered, _ = kalman_filter.filter_trajectories(frames, fps)

    raw_vals, filt_vals, usable = angle_arrays(
        raw_angle_frames(frames), filtered_angle_frames(filtered)
    )

    runs, threshold = quiet_runs(frames, fps, percentile)
    peaks = contact_frames(frames, fps)

    contact_delta: Dict[str, Dict[int, float]] = {n: {} for n in ANGLE_NAMES}
    for name in ANGLE_NAMES:
        for idx in peaks:
            if idx < len(usable[name]) and usable[name][idx]:
                contact_delta[name][idx] = abs(
                    float(filt_vals[name][idx] - raw_vals[name][idx])
                )

    return {
        "accel": accel,
        "percentile": percentile,
        "threshold": threshold,
        "runs": runs,
        "peaks": peaks,
        "jitter_raw": {n: jitter(raw_vals[n], usable[n], runs) for n in ANGLE_NAMES},
        "jitter_filt": {n: jitter(filt_vals[n], usable[n], runs) for n in ANGLE_NAMES},
        "contact_delta": contact_delta,
        "usable_rate": {n: float(usable[n].mean()) for n in ANGLE_NAMES},
    }


def report(label: str, meta: Dict, res: Dict) -> None:
    fps = meta["fps"]
    runs, peaks = res["runs"], res["peaks"]
    quiet_frames = sum(e - s + 1 for s, e in runs)

    print(f"\n{'=' * 74}")
    print(f"{label}   {meta['frame_count']} frames @ {fps:.2f} fps   "
          f"accel_std={res['accel']:g}")
    print("=" * 74)

    print("\nCOMPARABLE FRAMES  (usable in BOTH the raw and filtered series)")
    for name in ANGLE_NAMES:
        rate = res["usable_rate"][name]
        flag = "   <-- thin basis" if rate < 0.5 else ""
        print(f"    {name:<10}{rate:>7.1%}{flag}")

    # ---- part 1 ----------------------------------------------------------
    print("\nQUASI-STATIC JITTER   median |angle change| per frame, degrees")
    print(f"  {len(runs)} quiet run(s), {quiet_frames} frames "
          f"({quiet_frames / max(1, meta['frame_count']):.0%} of clip); "
          f"wrist speed at or below")
    print(f"  the {res['percentile']:g}th percentile "
          f"({res['threshold']:.3f} m/s), runs of at least "
          f"{MIN_QUIET_RUN_SECONDS:g}s")

    if not runs:
        print("\n  No run long enough to measure. Raise --static-percentile.")
    else:
        if quiet_frames < 60:
            print(f"\n  THIN BASIS: {quiet_frames} frames is few enough that "
                  f"the medians below")
            print("  are unstable. Raise --static-percentile and check whether "
                  "the numbers")
            print("  move. If they do, they were describing the window choice, "
                  "not the filter.")
        print(f"\n    {'angle':<10}{'raw':>9}{'filtered':>10}{'change':>10}")
        for name in ANGLE_NAMES:
            r, f = res["jitter_raw"][name], res["jitter_filt"][name]
            if r is None or f is None:
                print(f"    {name:<10}{'-':>9}{'-':>10}{'-':>10}")
                continue
            delta = (f - r) / r if r else float("nan")
            if delta < -0.02:
                tag = "   <-- filter helps"
            elif delta > 0.02:
                tag = "   <-- WORSE"
            else:
                tag = ""
            print(f"    {name:<10}{r:>9.3f}{f:>10.3f}{delta:>9.1%}{tag}")
        print("\n    True angles are assumed constant in these runs, so this is")
        print("    a noise measurement only to the extent that holds. A filter")
        print("    that froze its output would score zero here.")

    # ---- part 2 ----------------------------------------------------------
    print("\nCONTACT PERTURBATION   |filtered - raw| at the speed peak, degrees")
    if not peaks:
        print("  No peaks detected -- nothing to report.")
    else:
        times = ", ".join(f"f{p} ({p / fps:.2f}s)" for p in peaks)
        print(f"  {len(peaks)} peak(s): {times}")
        head = f"\n    {'angle':<10}" + "".join(
            f"{'swing ' + str(i + 1):>10}" for i in range(len(peaks))
        ) + f"{'floor':>9}{'worst':>9}"
        print(head)
        for name in ANGLE_NAMES:
            cells, values = "", []
            for idx in peaks:
                v = res["contact_delta"][name].get(idx)
                if v is None:
                    cells += f"{'-':>10}"
                else:
                    cells += f"{v:>10.2f}"
                    values.append(v)
            floor = floor_for(name)
            if values and floor:
                ratio = max(values) / floor
                if ratio >= CONTACT_SIGNIFICANCE_RATIO:
                    tail = f"{ratio:>8.2f}x  <-- exceeds the 'clear fault' band"
                elif ratio >= CONTACT_NOISE_RATIO:
                    tail = f"{ratio:>8.2f}x  <-- inside the marginal band"
                else:
                    tail = f"{ratio:>8.2f}x"
            else:
                tail = f"{'-':>9}"
            print(f"    {name:<10}{cells}{floor:>9.2f}{tail}")

        print(f"\n    Floors are CONTACT_NOISE_FLOOR_DEG. A deviation below "
              f"{CONTACT_NOISE_RATIO}x its")
        print(f"    floor is discarded as noise; at or above "
              f"{CONTACT_SIGNIFICANCE_RATIO}x it is published as a")
        print("    clear fault. Those bands apply to a deviation-from-reference,")
        print("    not to this number, so the comparison is a scale check and")
        print("    not a significance test. But if the filter's own "
              "perturbation")
        print("    reaches the band a fault must clear, then which "
              "recommendations")
        print("    get published depends on the filter as much as on the "
              "stroke.")

        print("\n  These peak frames come from analyzer.describe_peaks, so they "
              "are the")
        print("  instants SEGMENTATION calls contact. swing_analysis.locate_contact "
              "picks its")
        print("  instant from the DTW path against the reference instead, so "
              "the two")
        print("  can differ by a few frames. Right order of magnitude, not the")
        print("  exact sample.")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Angle jitter and contact perturbation, raw vs "
                    "Kalman-filtered."
    )
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--accel", type=float, default=KALMAN_ACCEL_STD_M_S2,
                    help="Override KALMAN_ACCEL_STD_M_S2 (default: config "
                         "value).")
    ap.add_argument("--static-percentile", type=float, default=25.0,
                    help="Wrist-speed percentile at or below which a frame "
                         "counts as quiet. Raise for more windows, at the cost "
                         "of including real motion.")
    args = ap.parse_args()

    for video in args.videos:
        print(f"\nExtracting landmarks from {video} ...")
        frames, meta = analyzer.extract_landmarks(video)
        frames = analyzer.interpolate_missing(frames, meta["fps"])
        print(f"  detection rate {meta['detection_rate']:.1%}")

        res = analyse(frames, meta["fps"], args.accel, args.static_percentile)
        report(video, meta, res)

    print("\nNeither table is an error measurement: there is no ground-truth "
          "angle here.")
    print("Part 1 says how much noise the filter removed under a stated "
          "assumption;")
    print("part 2 says how much it moved the one instant the pipeline "
          "reads.\n")


if __name__ == "__main__":
    main()