"""
calibrate_dtw_scale.py — re-derive the two whole-swing DTW constants for the
ACTIVE reference, and print a block to paste into config.py.

  DTW_DISTANCE_PER_DEGREE   how much DTW distance one degree of joint-angle
                            difference adds. Known-fault calibration: the
                            reference aligned against itself with a constant
                            +5 deg and +20 deg added to the elbow, fitted
                            through the origin. Needs no video.

  DTW_NOISE_FLOOR           the identity residual: the reference's own source
                            swing, run through the full pipeline and aligned
                            against the reference built from it. Should be
                            zero and is not. Needs the source video.

Both are properties of THIS reference in THIS environment. They were measured
once in a notebook on Windows (12.66 and 29.41) and never again, so by Dec 13
DTW_NOISE_FLOOR was stale even on Windows (the identity distance had fallen to
22.30 after Day 14's filter change). Run this whenever the reference, the
filter or the runtime image changes, next to measure_noise_floor.py, which
re-derives the per-joint contact floors.

Usage (inside the deployment image, from backend/):
    python calibrate_dtw_scale.py --video /work/IMG_7718.mov
    python calibrate_dtw_scale.py --skip-identity      # per-degree only
"""

from __future__ import annotations

import argparse
from pathlib import PurePosixPath, PureWindowsPath

import numpy as np

import config
import trajectory_aligner

KNOWN_FAULTS_DEG = (5.0, 20.0)
FAULT_JOINT = "elbow"


def per_degree(reference: dict) -> tuple[float, list[tuple[float, float]]]:
    points = []
    for offset in KNOWN_FAULTS_DEG:
        shifted = {
            joint: [v + (offset if joint == FAULT_JOINT else 0.0) for v in series]
            for joint, series in reference.items()
        }
        distance = trajectory_aligner.align_trajectories(shifted, reference)["distance"]
        points.append((offset, float(distance)))
    x = np.array([p[0] for p in points])
    y = np.array([p[1] for p in points])
    slope = float((x @ y) / (x @ x))  # least squares through the origin
    return slope, points


def identity_distance(video: str, document: dict) -> tuple[float, tuple[int, int]]:
    import pipeline

    raw, meta, segments, _peaks = pipeline._stage_perceiving(video)
    filtered, _ = pipeline._stage_filtering(raw, meta["fps"])
    window = (document.get("provenance") or {}).get("window_frames")
    if not window:
        raise SystemExit("reference has no provenance.window_frames; cannot find the identity swing")
    start = int(window[0])
    # The segment the detector cut around the same stroke. Its start can move
    # by a frame between environments, so take the nearest rather than demand
    # an exact match, and say how far it was.
    nearest = min(segments, key=lambda s: abs(int(s[0]) - start))
    aligned = pipeline._stage_aligning(filtered, [nearest])
    return float(aligned[0][1]["dtw_distance"]), (int(nearest[0]), int(nearest[1]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=None,
                    help="the reference's source video; default: the path in its provenance")
    ap.add_argument("--skip-identity", action="store_true")
    args = ap.parse_args()

    document = trajectory_aligner.load_reference_document()
    reference = document["joints"]
    reference_id = document.get("reference_id")

    slope, points = per_degree(reference)
    print(f"reference      {reference_id}")
    for offset, distance in points:
        print(f"known fault    +{offset:.0f} deg {FAULT_JOINT:<8} distance {distance:8.2f}"
              f"   ratio {distance / offset:.3f}")
    print(f"fitted         {slope:.2f} per degree   (current config {config.DTW_DISTANCE_PER_DEGREE})")

    identity = None
    if not args.skip_identity:
        video = args.video or (document.get("provenance") or {}).get("source_video")
        if not video:
            raise SystemExit("no --video given and none recorded in the reference")
        identity, segment = identity_distance(video, document)
        window = (document.get("provenance") or {}).get("window_frames")
        print(f"identity       segment {list(segment)} vs reference window {window}")
        print(f"               distance {identity:.2f} = {identity / slope:.2f} deg equivalent"
              f"   (current config {config.DTW_NOISE_FLOOR})")

    source = (document.get("provenance") or {}).get("source_video") or "?"
    source_name = PureWindowsPath(source).name if "\\" in source else PurePosixPath(source).name
    print()
    print("=" * 72)
    print("REPLACEMENT FOR config.DTW_DISTANCE_PER_DEGREE / DTW_NOISE_FLOOR")
    print("=" * 72)
    print(f"# Re-derived by calibrate_dtw_scale.py for reference {reference_id}.")
    print(f"# Known-fault fit through the origin: "
          + ", ".join(f"+{o:.0f} deg {FAULT_JOINT} -> {d:.2f}" for o, d in points) + ".")
    print(f"DTW_DISTANCE_PER_DEGREE = {slope:.2f}")
    if identity is not None:
        print()
        print(f"# Identity residual: {source_name} swing at {window} aligned against the")
        print(f"# reference built from it. {identity / slope:.2f} deg equivalent. Two whole-swing")
        print(f"# distances closer together than this are indistinguishable.")
        print(f"DTW_NOISE_FLOOR = {identity:.2f}")


if __name__ == "__main__":
    main()
