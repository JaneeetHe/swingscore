"""
Plot the four joint angle series plus the wrist-speed signal for one clip.

check_gate.py answers "is this footage admissible". This answers the questions
that decide what to DO with an admissible clip:

  1. Where is contact?  The speed peak is the only frame in a swing whose
     position carries meaning (DEVLOG Day 8). build_reference.py needs its
     index, and on a de-duplicated clip the time sampling is uneven, so the
     peak must be confirmed by eye rather than trusted from find_peaks.

  2. Is the takeback present?  If trunk rotation falls monotonically from
     frame 0, peak coil happened before the clip starts and the reference is
     missing its most important backswing feature. If it rises then falls,
     coil was captured and any disagreement with README 3.3 is a magnitude
     question, not a missing-data question.

  3. Where do the extremes sit?  An elbow minimum on frame 0 means the true
     minimum was cut off. An elbow minimum mid-swing is a property of the
     player, not of the crop.

Deliberately reuses the exact call sequence in check_gate.py — extract,
interpolate, to_angle_frames, compute_series — so the curves shown are the
same numbers the gate scored and the pipeline will consume. A separate
extraction path here would be a second source of truth.

Usage
-----
    python plot_angles.py --video ..\\Roger_dedup.mp4
    python plot_angles.py --video ..\\Roger_dedup.mp4 --out roger_angles.png
    python plot_angles.py --video ..\\Roger_dedup.mp4 --no-interpolate
"""

from __future__ import annotations

import argparse
import csv
import sys

import numpy as np

import matplotlib
matplotlib.use("Agg")          # no display in a terminal session
import matplotlib.pyplot as plt

from angles import compute_series, summarise
from analyzer import (
    compute_wrist_speed,
    extract_landmarks,
    interpolate_missing,
    to_angle_frames,
)
from config import VISIBILITY_GATE

JOINT_ORDER = ("elbow", "knee", "shoulder", "trunk")


def values_of(samples) -> np.ndarray:
    """Angle values with unusable frames as NaN, so gaps show as breaks."""
    return np.array(
        [s.value if s.usable else np.nan for s in samples], dtype=np.float64
    )


def describe_extremes(name: str, vals: np.ndarray) -> str:
    finite = ~np.isnan(vals)
    if not finite.any():
        return f"  {name:<10} no usable frames"
    idx = np.arange(len(vals))[finite]
    v = vals[finite]
    i_min = int(idx[int(np.argmin(v))])
    i_max = int(idx[int(np.argmax(v))])
    n = len(vals)

    # An extreme sitting on either boundary is the signature of a crop that
    # cut the real extreme off, not of the movement itself.
    def edge(i: int) -> str:
        if i <= 2:
            return "  <-- AT CLIP START, true extreme probably cut off"
        if i >= n - 3:
            return "  <-- AT CLIP END, true extreme probably cut off"
        return ""

    return (
        f"  {name:<10} min {np.min(v):6.1f} at frame {i_min:4d}{edge(i_min)}\n"
        f"  {'':<10} max {np.max(v):6.1f} at frame {i_max:4d}{edge(i_max)}"
    )


def trunk_verdict(vals: np.ndarray) -> str:
    """
    Decide whether peak coil is inside the clip.

    Compares the maximum's position against the clip. A trunk maximum in the
    opening frames means the shoulders were already maximally turned when
    recording began, so the coil built up off-camera.
    """
    finite = ~np.isnan(vals)
    if not finite.any():
        return "trunk: no usable frames, cannot judge"
    idx = np.arange(len(vals))[finite]
    v = vals[finite]
    i_max = int(idx[int(np.argmax(v))])
    n = len(vals)
    frac = i_max / max(n - 1, 1)

    if frac < 0.10:
        return (
            f"trunk: maximum {np.max(v):.1f} deg at frame {i_max} "
            f"({frac * 100:.0f}% into the clip)\n"
            "  -> peak coil is at or before the clip start. The takeback is "
            "TRUNCATED; the README 3.3 backswing constraint cannot be checked "
            "against this reference."
        )
    return (
        f"trunk: maximum {np.max(v):.1f} deg at frame {i_max} "
        f"({frac * 100:.0f}% into the clip)\n"
        "  -> the curve rises before it falls, so peak coil IS captured. Any "
        "disagreement with README 3.3 is a magnitude question (measurement or "
        "threshold), not missing data."
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--side", default="right", choices=["right", "left"])
    ap.add_argument("--visibility-floor", type=float, default=VISIBILITY_GATE)
    ap.add_argument("--no-interpolate", action="store_true")
    ap.add_argument("--out", default="angles.png")
    ap.add_argument("--csv", default="angles.csv")
    args = ap.parse_args()

    frames, meta = extract_landmarks(args.video)
    fps = meta["fps"]
    if not args.no_interpolate:
        frames = interpolate_missing(frames, fps)

    series = compute_series(
        to_angle_frames(frames),
        side=args.side,
        visibility_floor=args.visibility_floor,
    )
    report = summarise(series)
    speed = compute_wrist_speed(frames, fps)

    curves = {name: values_of(series[name]) for name in JOINT_ORDER
              if name in series}
    n = meta["frame_count"]
    x = np.arange(n)

    # Candidate contact. On a de-duplicated clip the sampling is uneven, so
    # this is a starting point for the eye, not an answer.
    peak_frame = int(np.argmax(speed)) if len(speed) else 0

    fig, axes = plt.subplots(
        len(curves) + 1, 1, figsize=(12, 2.1 * (len(curves) + 1)), sharex=True
    )
    for ax, (name, vals) in zip(axes, curves.items()):
        ax.plot(x[:len(vals)], vals, linewidth=1.4)
        ax.axvline(peak_frame, color="crimson", linestyle="--", linewidth=1.0)
        ax.set_ylabel(f"{name}\n(deg)")
        ax.grid(alpha=0.3)
        r = report[name]
        ax.set_title(
            f"{name}  usable {r['usable_rate']:.3f}  "
            f"min {r['min']:.1f}  median {r['median']:.1f}  max {r['max']:.1f}",
            fontsize=9, loc="left",
        )

    axes[-1].plot(x[:len(speed)], speed, linewidth=1.4, color="darkorange")
    axes[-1].axvline(peak_frame, color="crimson", linestyle="--", linewidth=1.0)
    axes[-1].set_ylabel("wrist speed\n(m/s)")
    axes[-1].set_xlabel("frame")
    axes[-1].grid(alpha=0.3)
    axes[-1].set_title(
        f"wrist speed  peak at frame {peak_frame}  (candidate contact)",
        fontsize=9, loc="left",
    )

    fig.suptitle(f"{args.video}  |  {n} frames @ {fps:.2f} fps", fontsize=11)
    fig.tight_layout()
    fig.savefig(args.out, dpi=130)
    print(f"wrote {args.out}")

    with open(args.csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["frame", "wrist_speed"] + list(curves.keys())
                   + [f"{k}_status" for k in curves.keys()])
        for i in range(n):
            w.writerow(
                [i, f"{speed[i]:.4f}" if i < len(speed) else ""]
                + [f"{curves[k][i]:.2f}" if i < len(curves[k])
                   and not np.isnan(curves[k][i]) else "" for k in curves]
                + [series[k][i].status.value if i < len(series[k]) else ""
                   for k in curves]
            )
    print(f"wrote {args.csv}")

    print("\n" + "=" * 72)
    print(f"candidate contact: frame {peak_frame} "
          f"({peak_frame / fps:.2f}s), speed {speed[peak_frame]:.2f}")
    print("  Confirm this against overlay_debug.py before using it. On a "
          "de-duplicated clip\n  the time sampling is uneven, so peak position "
          "is not trustworthy on its own.")
    print("\nextremes:")
    for name, vals in curves.items():
        print(describe_extremes(name, vals))
    if "trunk" in curves:
        print("\n" + trunk_verdict(curves["trunk"]))
    print("=" * 72)


if __name__ == "__main__":
    main()