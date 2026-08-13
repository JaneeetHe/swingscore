"""
Run the Phase 3 admission gate against a real clip.

diagnose.py answers "is the angle code correct". This answers a different
question: "is THIS FOOTAGE good enough to feed DTW". A clip can be shot with
perfect framing and still fail, because MediaPipe's wrist confidence collapses
under motion blur and gated frames leave holes in the angle series.

WHY THIS GOES THROUGH analyzer.extract_landmarks
------------------------------------------------
It previously called diagnose.collect, which reads frames at their native
resolution. That made the gate qualify a pipeline that is not the one being
run: the analysis pass downscales to config.ANALYSIS_LONG_EDGE_PX first, and
landmark stability is resolution-dependent. A pass at 4K says nothing about a
1080p analysis. Routing through the real perception function also means gap
interpolation is applied exactly as it will be in production, so the gate
measures the holes that actually survive rather than the raw ones.

diagnose.py keeps its independence — it deliberately imports no project module,
which is what makes its verdict trustworthy when the project code is suspect.
This script has the opposite job and should share the production path.

Angles come from pose_world_landmarks (3D). The 2D projection collapses to as
little as 3% of the forearm's median length when it points at the camera,
making the 2D elbow angle meaningless on exactly the frames that matter most.

Usage
-----
    python backend/check_gate.py --video IMG_7701.mov
    python backend/check_gate.py --video IMG_7701.mov --visibility-floor 0.4
    python backend/check_gate.py --video IMG_7701.mov --no-interpolate
"""

from __future__ import annotations

import argparse
import sys

from angles import compute_series, summarise
from analyzer import extract_landmarks, interpolate_missing, to_angle_frames
from config import (
    ANALYSIS_LONG_EDGE_PX,
    GATE_MAX_CONTIGUOUS_GAP_SECONDS,
    GATE_MIN_USABLE_RATE,
    GATE_REQUIRED_JOINTS,
    MAX_INTERPOLATION_GAP_SECONDS,
    VISIBILITY_GATE,
    frames_from_seconds,
)


def longest_gated_run(samples) -> tuple[int, int]:
    """Return (length, start_index) of the longest unbroken unusable run."""
    best = best_start = run = start = 0
    for i, s in enumerate(samples):
        if not getattr(s, "usable", False):
            if run == 0:
                start = i
            run += 1
            if run > best:
                best, best_start = run, start
        else:
            run = 0
    return best, best_start


def match_joint(report_keys, wanted: str) -> str | None:
    """
    Resolve a gate joint name against whatever angles.py actually reports.

    The gate is configured with bare names ("elbow"), while angles.py may key
    its report by side ("right_elbow"). Matching on suffix keeps the two from
    having to agree on a naming convention, and makes a genuine mismatch
    visible as a missing joint rather than a silent pass.
    """
    if wanted in report_keys:
        return wanted
    matches = [k for k in report_keys if k == wanted or k.endswith("_" + wanted)]
    return matches[0] if len(matches) == 1 else None


def evaluate(report, runs, fps) -> tuple[bool, list[str]]:
    """
    Apply the gate.

    Two criteria, and the second is the one that matters.

    The usable-rate criterion alone passed a clip whose elbow scored 0.795 —
    read as "nearly good enough". It was not. The 86 gated frames were not
    scattered: motion blur peaks when the wrist is fastest, which is contact,
    so they clustered into a single 23-frame run. A hole that long swallows an
    entire contact phase, and DTW would then align a swing with no contact in
    it — while contact is where the primary biomechanical constraint and the
    largest MPC state weight both live.

    The gap limit is in seconds, so it means the same thing at 29 and 60 fps.
    Expressed in frames it would silently tighten by half when the shooting
    protocol moved to 60 fps.
    """
    max_gap_frames = frames_from_seconds(GATE_MAX_CONTIGUOUS_GAP_SECONDS, fps)
    reasons: list[str] = []

    for wanted in GATE_REQUIRED_JOINTS:
        key = match_joint(report.keys(), wanted)
        if key is None:
            reasons.append(
                f"{wanted}: not found in the angle report "
                f"(reported: {', '.join(sorted(report.keys())) or 'nothing'})"
            )
            continue

        rate = report[key]["usable_rate"]
        if rate < GATE_MIN_USABLE_RATE:
            reasons.append(
                f"{key}: usable_rate {rate:.3f} below {GATE_MIN_USABLE_RATE}"
            )

        run, at = runs.get(key, (0, 0))
        if run > max_gap_frames:
            reasons.append(
                f"{key}: longest contiguous gated run {run} frames "
                f"({run / fps:.2f}s) exceeds {max_gap_frames} "
                f"({GATE_MAX_CONTIGUOUS_GAP_SECONDS:.2f}s), starting at frame "
                f"{at}. This is the criterion that matters — a hole this long "
                f"probably contains a whole contact phase."
            )

    return (not reasons), reasons


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--side", default="right", choices=["right", "left"])
    ap.add_argument(
        "--visibility-floor",
        type=float,
        default=VISIBILITY_GATE,
        help="Lower this to see how much of the loss is the gate rather than "
             "the footage. Lowering it for real does not recover information — "
             "it just lets low-confidence guesses into the series.",
    )
    ap.add_argument(
        "--no-interpolate",
        action="store_true",
        help="Skip gap interpolation, to see the raw holes. The default "
             "matches production, where short gaps are bridged before DTW.",
    )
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
    runs = {name: longest_gated_run(s) for name, s in series.items()}
    passed, reasons = evaluate(report, runs, fps)

    max_gap_frames = frames_from_seconds(GATE_MAX_CONTIGUOUS_GAP_SECONDS, fps)
    interp_budget = frames_from_seconds(MAX_INTERPOLATION_GAP_SECONDS, fps)
    n_interp = sum(1 for f in frames if f.get("interpolated"))

    print("=" * 72)
    print(f"Phase 3 admission gate  |  {args.video}")
    print(f"{meta['frame_count']} frames, {fps:.2f} fps, side={args.side}")
    print(f"source {meta['source_width']}x{meta['source_height']} -> "
          f"working {meta['width']}x{meta['height']} "
          f"(long edge {ANALYSIS_LONG_EDGE_PX})")
    print(f"rotation meta {meta['rotation']:.0f} deg | "
          f"detection {meta['detection_rate'] * 100:.1f}% | "
          f"visibility_floor {args.visibility_floor}")
    print(f"interpolated {n_interp} frames "
          f"(budget {interp_budget} frames per gap)"
          + ("  [SKIPPED]" if args.no_interpolate else ""))
    print("=" * 72)

    print(f"{'joint':<16}{'usable':>9}{'sat':>8}{'oor':>8}{'lowvis':>9}"
          f"{'min':>8}{'median':>9}{'max':>8}")
    for name, r in report.items():
        fmt = lambda v: f"{v:8.1f}" if v is not None else f"{'-':>8}"
        print(f"{name:<16}{r['usable_rate']:>9.3f}{r['saturated_rate']:>8.3f}"
              f"{r['out_of_range_rate']:>8.3f}{r['low_visibility_rate']:>9.3f}"
              f"{fmt(r['min'])}{fmt(r['median']):>9}{fmt(r['max'])}")

    print(f"\nthresholds: usable >= {GATE_MIN_USABLE_RATE}, "
          f"longest gated run <= {max_gap_frames} frames "
          f"({GATE_MAX_CONTIGUOUS_GAP_SECONDS:.2f}s at {fps:.1f} fps)")
    print(f"required joints: {', '.join(GATE_REQUIRED_JOINTS)}")

    # Where the loss comes from. If low_visibility dominates, the fix is a
    # shutter or lighting change, not a code change.
    print("\nstatus breakdown (frames):")
    for name, r in report.items():
        counts = {k: v for k, v in r["status_counts"].items() if v}
        print(f"  {name:<16}{counts}")

    # DTW tolerates scattered holes; a long contiguous hole through contact
    # removes the part of the stroke the whole analysis is about.
    print("\nlongest contiguous gated run:")
    for name, (run, at) in runs.items():
        marker = "   <-- OVER LIMIT" if run > max_gap_frames else ""
        print(f"  {name:<16}{run:>4} frames ({run / fps:5.2f}s) "
              f"starting at frame {at}{marker}")

    print("\n" + "=" * 72)
    if passed:
        print("PASS - this clip may feed DTW.")
    else:
        print("FAIL - do not feed this clip to DTW.")
        for r in reasons:
            print(f"  - {r}")
        print("\n  Do not fix this by lowering the thresholds. Lowering "
              "--visibility-floor admits guessed coordinates into the series, "
              "which is the failure this gate exists to prevent. The levers "
              "that work are light, shutter speed, and frame rate.")
    print("=" * 72)

    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()