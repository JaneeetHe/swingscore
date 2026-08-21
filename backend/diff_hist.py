"""
Report the frame-to-frame difference distribution of a clip.

Duplicate frames sit near zero; genuine frames sit in a separate cluster.
If the distribution is bimodal the correct dedup threshold is the gap
between them, which is a property of the clip - not a constant to be
guessed once and reused.

Uses the same signature function as dedup_frames.py so the two agree.

Usage:
    python diff_hist.py INPUT.mp4
"""
import sys

import cv2
import numpy as np

from dedup_frames import frame_signature


def main(path):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        sys.exit(f"cannot open: {path}")

    prev, diffs = None, []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        sig = frame_signature(frame)
        if prev is not None:
            diffs.append(float(np.mean(np.abs(sig - prev))))
        prev = sig
    cap.release()

    arr = np.array(diffs)
    print(f"{path}: {len(arr) + 1} frames")
    print("\npercentiles of frame-to-frame diff")
    for p in (1, 5, 10, 20, 25, 30, 33, 35, 40, 50, 75, 95):
        print(f"  p{p:<3} {np.percentile(arr, p):.4f}")

    print("\nkept count vs threshold")
    for t in (0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50):
        kept = int((arr >= t).sum()) + 1
        print(f"  threshold {t:.2f} -> kept {kept:4d} / {len(arr) + 1}")


if __name__ == "__main__":
    main(sys.argv[1])