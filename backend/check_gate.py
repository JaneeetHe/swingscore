"""
Run the Phase 3 admission gate against a real clip.

diagnose.py answers "is the angle code correct". This answers a different
question: "is THIS FOOTAGE good enough to feed DTW". A clip can be shot with
perfect framing and still fail, because MediaPipe's wrist confidence collapses
under motion blur and gated frames leave holes in the angle series.

Angles are computed from pose_world_landmarks (3D), which the IMG_7684
diagnostic established is required: the forearm's 2D projection collapses to
as little as 3% of its median length when it points at the camera, making the
2D elbow angle meaningless on exactly the frames that matter most.

Usage
-----
    python check_gate.py --video ..\\IMG_7684.mov
    python check_gate.py --video ..\\clip.mov --visibility-floor 0.4
"""

from __future__ import annotations

import argparse

import numpy as np

from angles import (
    DEFAULT_VISIBILITY_FLOOR,
    PHASE3_GATE,
    AngleStatus,
    compute_series,
    gate_for_phase3,
    summarise,
)
from diagnose import collect


def to_frames(records) -> list[dict]:
    """Adapt diagnose.FrameRecord into the shape compute_series expects."""
    return [
        {"world": r.xyz if r.detected else None,
         "visibility": r.visibility if r.detected else None}
        for r in records
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--model", default="pose_landmarker.task")
    ap.add_argument("--side", default="right", choices=["right", "left"])
    ap.add_argument(
        "--visibility-floor",
        type=float,
        default=DEFAULT_VISIBILITY_FLOOR,
        help="Lower this to see how much of the loss is the gate rather than "
             "the footage. Lowering it for real does not recover information - "
             "it just lets low-confidence guesses into the series.",
    )
    args = ap.parse_args()

    records, fps, width, height = collect(args.video, args.model)
    series = compute_series(
        to_frames(records), side=args.side, visibility_floor=args.visibility_floor
    )
    report = summarise(series)
    passed, reasons = gate_for_phase3(report)

    print("=" * 68)
    print(f"Phase 3 admission gate  |  {args.video}")
    print(f"{len(records)} frames, {fps:.2f} fps, {width}x{height}, "
          f"visibility_floor={args.visibility_floor}")
    print("=" * 68)

    hdr = f"{'joint':<10}{'usable':>9}{'sat':>8}{'oor':>8}{'lowvis':>9}" \
          f"{'min':>8}{'median':>9}{'max':>8}"
    print(hdr)
    for name, r in report.items():
        fmt = lambda v: f"{v:>8.1f}" if v is not None else f"{'-':>8}"
        print(f"{name:<10}{r['usable_rate']:>9.3f}{r['saturated_rate']:>8.3f}"
              f"{r['out_of_range_rate']:>8.3f}{r['low_visibility_rate']:>9.3f}"
              f"{fmt(r['min'])}{fmt(r['median']):>9}{fmt(r['max'])}")

    print(f"\nthresholds: usable >= {PHASE3_GATE['min_usable_rate']}, "
          f"saturated <= {PHASE3_GATE['max_saturated_rate']}, "
          f"out_of_range <= {PHASE3_GATE['max_out_of_range_rate']}")

    # Where the loss actually comes from. If low_visibility dominates, the fix
    # is a shutter/frame-rate change, not a code change.
    print("\nstatus breakdown (frames):")
    for name, r in report.items():
        counts = {k: v for k, v in r["status_counts"].items() if v}
        print(f"  {name:<10}{counts}")

    # Longest unbroken run of gated frames. DTW can tolerate scattered holes;
    # a long contiguous hole through the contact phase removes the part of the
    # stroke the whole analysis is about.
    print("\nlongest contiguous gated run:")
    for name, samples in series.items():
        best = run = 0
        start = best_start = 0
        for i, s in enumerate(samples):
            if not s.usable:
                if run == 0:
                    start = i
                run += 1
                if run > best:
                    best, best_start = run, start
            else:
                run = 0
        print(f"  {name:<10}{best:>4} frames ({best/fps:.2f}s) "
              f"starting at frame {best_start}")

    print("\n" + "=" * 68)
    if passed:
        print("PASS - this clip may feed DTW.")
    else:
        print("FAIL - do not feed this clip to DTW.")
        for r in reasons:
            print(f"  - {r}")
    print("=" * 68)


if __name__ == "__main__":
    main()