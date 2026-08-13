"""
Render a debug overlay video so landmark quality can be judged by eye.

This is not the user-facing overlay from README section 3.5. Its only job is to
answer "which landmarks is MediaPipe guessing, and when".

The distinction matters because MediaPipe never reports a miss. On IMG_7701 the
detection rate is 100% and zero frames needed interpolation, yet 99 elbow-chain
frames are unusable. Those frames are not missing — they are confident-looking
coordinates that were inferred rather than observed. A plain white skeleton
hides exactly the failure being investigated, so every joint here is coloured
by its visibility:

    green   >= VISIBILITY_REPORT_FLAG   observed
    yellow  >= VISIBILITY_GATE          weak but admitted
    red      < VISIBILITY_GATE          GATED - excluded from the angle series

A bone is drawn red if either endpoint is gated, because an angle needs all
three points of its chain.

The strip along the bottom is the wrist visibility for the whole clip with a
playhead, so a run of red is visible as a block rather than having to be
noticed frame by frame.

Usage
-----
    python backend/overlay_debug.py IMG_7701.mov
    python backend/overlay_debug.py IMG_7701.mov --start 440 --end 560
    python backend/overlay_debug.py IMG_7701.mov --out debug.mp4 --scale 0.5
"""

from __future__ import annotations

import argparse

import cv2
import numpy as np

from analyzer import (
    ANGLE_LANDMARK_INDICES,
    analysis_resize,
    compute_wrist_speed,
    describe_peaks,
    extract_landmarks,
    interpolate_missing,
    open_video,
)
from config import VISIBILITY_GATE, VISIBILITY_REPORT_FLAG

# BGR
GREEN = (80, 220, 100)
YELLOW = (40, 210, 240)
RED = (60, 60, 240)
WHITE = (245, 245, 245)
DARK = (35, 35, 35)

# The right-side chain the analysis actually uses. Deliberately not the full
# 33-point skeleton: the question is about these joints, and a full skeleton
# adds clutter that makes the colour coding harder to read.
BONES = [
    ("right_shoulder", "right_elbow"),
    ("right_elbow", "right_wrist"),
    ("right_shoulder", "right_hip"),
    ("right_hip", "right_knee"),
    ("right_knee", "right_ankle"),
]

STRIP_H = 54


def colour_for(vis: float):
    if vis >= VISIBILITY_REPORT_FLAG:
        return GREEN
    if vis >= VISIBILITY_GATE:
        return YELLOW
    return RED


def build_strip(vis_series: np.ndarray, width: int) -> np.ndarray:
    """One column per frame, coloured by wrist visibility, stretched to width."""
    n = len(vis_series)
    raw = np.zeros((1, n, 3), dtype=np.uint8)
    for i, v in enumerate(vis_series):
        raw[0, i] = colour_for(float(v))
    strip = cv2.resize(raw, (width, STRIP_H), interpolation=cv2.INTER_NEAREST)
    return strip


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", default="overlay_debug.mp4")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--scale", type=float, default=1.0,
                    help="Scale the OUTPUT only. Landmarks are still computed "
                         "at the working resolution, so this changes file size "
                         "and nothing else.")
    ap.add_argument("--no-interpolate", action="store_true")
    args = ap.parse_args()

    frames, meta = extract_landmarks(args.video)
    fps = meta["fps"]
    if not args.no_interpolate:
        frames = interpolate_missing(frames, fps)

    speed = compute_wrist_speed(frames, fps)
    peaks = {p["peak_frame"] for p in describe_peaks(frames, fps)}

    wrist_idx = ANGLE_LANDMARK_INDICES["right_wrist"]
    vis_series = np.array([
        f["visibility"][wrist_idx] if f["detected"] else 0.0 for f in frames
    ])

    start = max(0, args.start)
    end = min(len(frames) - 1, args.end if args.end is not None
              else len(frames) - 1)

    cap = open_video(args.video)
    writer = None
    strip = None
    written = 0

    try:
        idx = 0
        while True:
            ok, raw = cap.read()
            if not ok:
                break
            if idx > end:
                break
            if idx < start:
                idx += 1
                continue

            img = analysis_resize(raw)
            h, w = img.shape[:2]

            if strip is None:
                strip = build_strip(vis_series, w)

            rec = frames[idx]
            pts, vis = {}, {}
            if rec["detected"] and rec["joints"]:
                for name, j in rec["joints"].items():
                    # joints store x = x_norm * (w/h) and y = y_norm, so pixels
                    # come back by multiplying BOTH by the frame height.
                    pts[name] = (int(j["x"] * h), int(j["y"] * h))
                    vis[name] = j["visibility"]

            for a, b in BONES:
                if a in pts and b in pts:
                    worst = min(vis[a], vis[b])
                    cv2.line(img, pts[a], pts[b], colour_for(worst), 4)

            for name, p in pts.items():
                c = colour_for(vis[name])
                cv2.circle(img, p, 9, c, -1)
                cv2.circle(img, p, 9, DARK, 2)

            # Wrist visibility as a number, next to the wrist itself — the one
            # joint whose confidence drives every gate failure so far.
            if "right_wrist" in pts:
                wx, wy = pts["right_wrist"]
                v = vis["right_wrist"]
                cv2.putText(img, f"{v:.2f}", (wx + 14, wy - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.9, DARK, 5)
                cv2.putText(img, f"{v:.2f}", (wx + 14, wy - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.9, colour_for(v), 2)

            gated = vis.get("right_wrist", 0.0) < VISIBILITY_GATE
            lines = [
                f"frame {idx}  t={idx / fps:5.2f}s",
                f"wrist speed {speed[idx]:6.2f}",
                "GATED - wrist coordinate is inferred" if gated else "",
                "PEAK" if idx in peaks else "",
            ]
            y0 = 44
            for line in lines:
                if not line:
                    continue
                col = RED if line.startswith("GATED") else WHITE
                cv2.putText(img, line, (24, y0), cv2.FONT_HERSHEY_SIMPLEX,
                            1.0, DARK, 6)
                cv2.putText(img, line, (24, y0), cv2.FONT_HERSHEY_SIMPLEX,
                            1.0, col, 2)
                y0 += 42

            canvas = np.vstack([img, strip.copy()])
            playhead = int(idx / max(1, len(frames) - 1) * (w - 1))
            cv2.line(canvas, (playhead, h), (playhead, h + STRIP_H), WHITE, 3)

            if args.scale != 1.0:
                canvas = cv2.resize(canvas, (0, 0), fx=args.scale, fy=args.scale,
                                    interpolation=cv2.INTER_AREA)

            if writer is None:
                fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                writer = cv2.VideoWriter(args.out, fourcc, fps,
                                         (canvas.shape[1], canvas.shape[0]))
                if not writer.isOpened():
                    raise RuntimeError(f"Could not open writer for {args.out}")

            writer.write(canvas)
            written += 1
            idx += 1
    finally:
        cap.release()
        if writer is not None:
            writer.release()

    gated_total = int((vis_series < VISIBILITY_GATE).sum())
    print(f"Wrote {args.out}: {written} frames, {fps:.2f} fps")
    print(f"Frames {start}-{end} of {len(frames)}")
    print(f"Wrist gated (<{VISIBILITY_GATE}) over the whole clip: "
          f"{gated_total} frames ({gated_total / len(frames) * 100:.1f}%)")
    print("Green = observed, yellow = weak, red = inferred and excluded.")


if __name__ == "__main__":
    main()