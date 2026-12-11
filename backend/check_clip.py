"""
check_clip.py — container and pixel-level qualification for a video clip.

Runs BEFORE any pose model is loaded. Cheap, and catches failure modes that no
visibility threshold can see:

  * time-stretched or frame-rate-converted footage, which reports a plausible
    container fps while carrying far fewer unique moments
  * clips too short, too slow, or rotated unexpectedly

This is a container/pixel check only. It says nothing about landmark quality —
run check_gate.py for that.

The verdict comes from qualification.check_container, which the upload
pipeline also calls, so this script and a real upload always agree (DEVLOG
design gap 18). This file only prints. It used to carry its own copy of the
thresholds "so it survives a broken config"; that copy is exactly how two
checks drift apart, so it is gone and the thresholds are read from config.

Usage:
    python check_clip.py IMG_7701.mov
    python check_clip.py IMG_7701.mov --sample-scale 0.25
"""

import argparse
import sys

from config import MAX_DUPLICATE_FRAME_RATIO
from qualification import DUPLICATE_SAMPLE_SCALE, check_container


def analyse(path: str, sample_scale: float = DUPLICATE_SAMPLE_SCALE):
    r = check_container(path, sample_scale=sample_scale)
    if not r.opened or r.decoded_frames < 2:
        for f in r.failures:
            print(f"ERROR: {f}")
        return None

    fps = r.fps
    print(f"file                 {path}")
    print(f"resolution           {r.width} x {r.height}"
          f"  ({'landscape' if r.width >= r.height else 'PORTRAIT'})")
    print(f"orientation meta     {r.orientation:.0f} deg")
    print(f"container fps        {fps:.2f}")
    print(f"frames decoded       {r.decoded_frames}  (container claims {r.declared_frames})")
    print(f"duration             {r.duration:.2f} s")
    print()
    print(f"duplicate ratio      {r.duplicate_ratio:.3f}   (limit {MAX_DUPLICATE_FRAME_RATIO})")
    print(f"unique frames        {r.unique_frames}")
    print(f"effective fps        {r.effective_fps:.1f}")
    print()
    print(f"longest frozen run   {r.longest_frozen_run} frames "
          f"({r.longest_frozen_run / fps if fps > 0 else 0:.2f} s)")
    print()

    for w in r.warnings:
        print(f"WARN  {w}")
    if r.warnings:
        print()

    if r.failures:
        for f in r.failures:
            print(f"FAIL  {f}")
        print()
        print("What the uploader is told:")
        for u in r.user_reasons:
            print(f"  - {u}")
        return False

    print("PASS  container and pixel checks clear. Run check_gate.py next — "
          "this says nothing about landmark quality.")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--sample-scale", type=float, default=DUPLICATE_SAMPLE_SCALE,
                    help="downscale factor for the duplicate-frame comparison")
    args = ap.parse_args()

    result = analyse(args.video, args.sample_scale)
    sys.exit(0 if result else 1)


if __name__ == "__main__":
    main()
