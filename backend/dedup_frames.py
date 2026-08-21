"""
Remove duplicate frames from a screen-recorded / frame-duplicated clip.

A screen recording captures the display at a fixed rate regardless of the
source's true frame rate, so identical frames repeat. Repeats are not
observations: they drag the Kalman velocity state toward zero and make
wrist-speed peak detection meaningless (DEVLOG Day 8).

Angles are time-independent, so dropping duplicates is safe for building a
REFERENCE trajectory. It does NOT rescue the clip for time-derived analysis:
the surviving frames are unevenly spaced in real time, so the output fps is
NOMINAL ONLY and must never be used to tune segmentation parameters.

Usage:
    python dedup_frames.py INPUT.mp4 OUTPUT.mp4 [--threshold 0.5] [--fps 30]
"""
import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np


def frame_signature(frame):
    """Downscaled grayscale signature, cheap and robust to codec noise."""
    small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)


def dedup(in_path, out_path, threshold, out_fps):
    cap = cv2.VideoCapture(str(in_path))
    if not cap.isOpened():
        if not Path(in_path).exists():
            sys.exit(f"file does not exist: {Path(in_path).resolve()}")
        sys.exit(f"file exists but is undecodable (HEVC?): {in_path}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    src_fps = cap.get(cv2.CAP_PROP_FPS)

    writer = cv2.VideoWriter(
        str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), out_fps, (width, height)
    )
    if not writer.isOpened():
        sys.exit(f"cannot open writer: {out_path}")

    prev_sig = None
    read_count = 0
    kept_indices = []
    diffs = []

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        sig = frame_signature(frame)
        if prev_sig is None:
            is_dup = False
        else:
            d = float(np.mean(np.abs(sig - prev_sig)))
            diffs.append(d)
            is_dup = d < threshold
        if not is_dup:
            writer.write(frame)
            kept_indices.append(read_count)
        prev_sig = sig          # compare against previous READ frame
        read_count += 1

    cap.release()
    writer.release()

    ratio = 1.0 - len(kept_indices) / read_count if read_count else 0.0
    arr = np.array(diffs) if diffs else np.array([0.0])

    print(f"source          {in_path}")
    print(f"  {width}x{height} @ {src_fps:.2f} fps, {read_count} frames")
    print(f"  frame diff     min {arr.min():.3f}  median {np.median(arr):.3f}")
    print(f"  threshold      {threshold}")
    print(f"output          {out_path}")
    print(f"  kept           {len(kept_indices)} / {read_count}  "
          f"(dropped {ratio:.3f})")
    print(f"  nominal fps    {out_fps}  <-- NOMINAL, not a real capture rate")

    sidecar = Path(out_path).with_suffix(".dedup.json")
    sidecar.write_text(json.dumps({
        "source": str(in_path),
        "source_frame_count": read_count,
        "source_container_fps": src_fps,
        "threshold": threshold,
        "kept_frame_indices": kept_indices,
        "output_fps_is_nominal": True,
    }, indent=2))
    print(f"  provenance     {sidecar}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--threshold", type=float, default=0.5)
    ap.add_argument("--fps", type=float, default=30.0)
    args = ap.parse_args()
    dedup(args.input, args.output, args.threshold, args.fps)