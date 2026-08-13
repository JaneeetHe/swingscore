"""
check_clip.py — container and pixel-level qualification for a video clip.

Runs BEFORE any pose model is loaded. Cheap, and catches failure modes that no
visibility threshold can see:

  * time-stretched or frame-rate-converted footage, which reports a plausible
    container fps while carrying far fewer unique moments
  * clips too short, too slow, or rotated unexpectedly

This is a container/pixel check only. It says nothing about landmark quality —
run check_gate.py for that.

Standalone by design: depends only on opencv + numpy and imports no project
module, so it stays runnable while config.py is mid-migration.

Usage:
    python check_clip.py IMG_7701.mov
    python check_clip.py IMG_7701.mov --sample-scale 0.25
"""

import argparse
import sys

import cv2
import numpy as np

# Kept in sync with backend/config.py by hand. Duplicated rather than imported
# so this script survives a broken config.
DUPLICATE_FRAME_MEAN_ABS_DIFF = 0.6
MAX_DUPLICATE_FRAME_RATIO = 0.05
MIN_CLIP_FPS = 24.0
TARGET_CLIP_FPS = 60.0
MIN_CLIP_DURATION_SECONDS = 2.0


def analyse(path: str, sample_scale: float = 0.3):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        print(f"ERROR: could not open {path}")
        return None

    fps = cap.get(cv2.CAP_PROP_FPS)
    declared_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    orientation = cap.get(cv2.CAP_PROP_ORIENTATION_META)

    grays = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        small = cv2.resize(frame, (0, 0), fx=sample_scale, fy=sample_scale)
        grays.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    cap.release()

    n = len(grays)
    if n < 2:
        print(f"ERROR: only {n} frame(s) decoded")
        return None

    stack = np.asarray(grays, dtype=np.int16)
    diffs = np.abs(np.diff(stack, axis=0)).mean(axis=(1, 2))
    dup_mask = diffs < DUPLICATE_FRAME_MEAN_ABS_DIFF
    dup_ratio = float(dup_mask.mean())
    unique_frames = int(n - dup_mask.sum())

    duration = n / fps if fps > 0 else 0.0
    effective_fps = unique_frames / duration if duration > 0 else 0.0

    # Frames the container claims vs frames actually decoded. A mismatch means
    # the index is unreliable, which makes every frame-based window suspect.
    frame_count_mismatch = abs(declared_frames - n)

    print(f"file                 {path}")
    print(f"resolution           {width} x {height}"
          f"  ({'landscape' if width >= height else 'PORTRAIT'})")
    print(f"orientation meta     {orientation:.0f} deg")
    print(f"container fps        {fps:.2f}")
    print(f"frames decoded       {n}  (container claims {declared_frames})")
    print(f"duration             {duration:.2f} s")
    print()
    print(f"duplicate ratio      {dup_ratio:.3f}   (limit {MAX_DUPLICATE_FRAME_RATIO})")
    print(f"unique frames        {unique_frames}")
    print(f"effective fps        {effective_fps:.1f}")
    print()

    # Longest run of consecutive duplicated frames. A long run is a frozen
    # stretch, which is worse than the same number of duplicates scattered.
    longest_dup_run = 0
    run = 0
    for is_dup in dup_mask:
        run = run + 1 if is_dup else 0
        longest_dup_run = max(longest_dup_run, run)
    print(f"longest frozen run   {longest_dup_run} frames "
          f"({longest_dup_run / fps if fps > 0 else 0:.2f} s)")
    print()

    failures = []
    warnings = []

    if dup_ratio > MAX_DUPLICATE_FRAME_RATIO:
        failures.append(
            f"duplicate ratio {dup_ratio:.3f} exceeds {MAX_DUPLICATE_FRAME_RATIO}. "
            f"The clip has been time-stretched or frame-rate converted: the "
            f"container says {fps:.1f} fps but only ~{effective_fps:.1f} fps of "
            f"unique content is present. Every time-derived quantity — wrist "
            f"speed, peak spacing, segment windows — is invalid."
        )
    if fps < MIN_CLIP_FPS:
        failures.append(f"fps {fps:.1f} below minimum {MIN_CLIP_FPS}")
    if duration < MIN_CLIP_DURATION_SECONDS:
        failures.append(f"duration {duration:.2f}s below minimum "
                        f"{MIN_CLIP_DURATION_SECONDS}s")
    if width < height:
        failures.append("portrait orientation; shoot landscape")

    if fps < TARGET_CLIP_FPS - 1:
        warnings.append(
            f"fps {fps:.1f} is below the {TARGET_CLIP_FPS:.0f} target. Not fatal "
            f"on its own, but 60 fps is the practical lever for a shorter "
            f"shutter, and shutter is what drives wrist landmark confidence."
        )
    if frame_count_mismatch > 2:
        warnings.append(
            f"container frame count is off by {frame_count_mismatch}; the index "
            f"is unreliable, so prefer decoded counts over seeks."
        )

    for w in warnings:
        print(f"WARN  {w}")
    if warnings:
        print()

    if failures:
        for f in failures:
            print(f"FAIL  {f}")
        return False

    print("PASS  container and pixel checks clear. Run check_gate.py next — "
          "this says nothing about landmark quality.")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--sample-scale", type=float, default=0.3,
                    help="downscale factor for the duplicate-frame comparison")
    args = ap.parse_args()

    result = analyse(args.video, args.sample_scale)
    sys.exit(0 if result else 1)


if __name__ == "__main__":
    main()