"""
Measure bone-length stability — the geometry ruler that visibility cannot give.

WHY THIS EXISTS
---------------
Once a camera angle drives wrist visibility to 100%, visibility stops
discriminating between setups: every candidate scores the same. But a clean
confidence score says nothing about whether the coordinates are geometrically
stable, and Day 7 established that the two are independent (a frame with all
three landmark visibilities above 0.99 had a 2D-vs-3D elbow angle disagreement
of 114 degrees).

A rigid bone cannot change length. So the coefficient of variation of a bone's
measured length is PURE MEASUREMENT ARTEFACT — no modelling assumption, no
threshold to tune. That makes it the right instrument for comparing camera
angles after visibility has saturated.

WHAT TO READ
------------
CV_3D is the number that matters, because angles are computed from world
landmarks. Lower is better.

CV_2D and the 2D min/median ratio are reported alongside as the projection
collapse diagnostic from Day 7: a forearm whose 2D projection shrinks to a few
percent of its own median length is pointing at the camera. That column should
NOT be used to judge a camera angle on its own — a low 2D CV can simply mean
the swing plane happens to lie in the image plane, which says nothing about z
noise.

Expect a trade: rotating the camera to unblock the wrist may push more of the
swing onto z, where MediaPipe is weakest. Day 7 measured roughly doubled CV on
limbs that do not collapse (thigh 0.031 -> 0.060) purely from moving 2D to 3D.
If CV_3D rises sharply at a new angle, the angle bought visibility with
geometry.

Usage
-----
    python backend/bone_cv.py IMG_7701.mov
    python backend/bone_cv.py IMG_7701.mov IMG_7704.mov      # side by side
    python backend/bone_cv.py IMG_7704.mov --min-visibility 0.7
"""

from __future__ import annotations

import argparse

import numpy as np

from analyzer import ANGLE_LANDMARK_INDICES, extract_landmarks

# Bones worth measuring, and why each one is here.
#
# forearm and upper_arm are the swing limbs — they sweep through the camera
# axis and are where collapse shows up. thigh and shank are the control: legs
# do not sweep during a forehand, so if their CV moves between two clips, the
# cause is the setup (distance, framing, lighting), not the swing geometry.
BONES = {
    "forearm": ("right_elbow", "right_wrist"),
    "upper_arm": ("right_shoulder", "right_elbow"),
    "thigh": ("right_hip", "right_knee"),
    "shank": ("right_knee", "right_ankle"),
}


def bone_stats(video: str, min_visibility: float):
    frames, meta = extract_landmarks(video)

    rows = {}
    for bone, (a, b) in BONES.items():
        ia, ib = ANGLE_LANDMARK_INDICES[a], ANGLE_LANDMARK_INDICES[b]

        len3d, len2d = [], []
        for f in frames:
            if not f["detected"]:
                continue
            vis = f["visibility"]
            if min(vis[ia], vis[ib]) < min_visibility:
                continue

            w = f["world"]
            len3d.append(float(np.linalg.norm(w[ia] - w[ib])))

            j = f["joints"]
            if j and a in j and b in j:
                p = np.array([j[a]["x"], j[a]["y"]])
                q = np.array([j[b]["x"], j[b]["y"]])
                len2d.append(float(np.linalg.norm(p - q)))

        if not len3d:
            rows[bone] = None
            continue

        l3 = np.array(len3d)
        l2 = np.array(len2d) if len2d else None
        rows[bone] = {
            "n": len(l3),
            "cv_3d": float(l3.std() / l3.mean()) if l3.mean() else float("nan"),
            "cv_2d": (float(l2.std() / l2.mean())
                      if l2 is not None and l2.mean() else None),
            # How far the 2D projection collapses at its worst. Day 7 measured
            # 0.032 on the portrait clip: the forearm shrank to 3% of its own
            # median length while every landmark stayed high-confidence.
            "min_over_median_2d": (float(np.min(l2) / np.median(l2))
                                   if l2 is not None and np.median(l2) else None),
        }

    return rows, meta


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--min-visibility", type=float, default=0.5,
                    help="Exclude frames whose bone endpoints fall below this. "
                         "Keeps the CV from being inflated by frames the angle "
                         "series would have gated out anyway.")
    args = ap.parse_args()

    results = {}
    for v in args.videos:
        rows, meta = bone_stats(v, args.min_visibility)
        results[v] = (rows, meta)
        print(f"{v}: {meta['frame_count']} frames, {meta['fps']:.2f} fps, "
              f"working {meta['width']}x{meta['height']}")

    print()
    print(f"{'bone':<11}{'clip':<22}{'n':>6}{'CV_3D':>9}{'CV_2D':>9}"
          f"{'2D min/med':>12}")
    print("-" * 69)
    for bone in BONES:
        for v, (rows, _) in results.items():
            r = rows.get(bone)
            label = v if len(v) <= 20 else "..." + v[-17:]
            if r is None:
                print(f"{bone:<11}{label:<22}{'-':>6}{'-':>9}{'-':>9}{'-':>12}")
                continue
            cv2s = f"{r['cv_2d']:.3f}" if r["cv_2d"] is not None else "-"
            mms = (f"{r['min_over_median_2d']:.3f}"
                   if r["min_over_median_2d"] is not None else "-")
            print(f"{bone:<11}{label:<22}{r['n']:>6}{r['cv_3d']:>9.3f}"
                  f"{cv2s:>9}{mms:>12}")
        if len(results) > 1:
            print()

    print("CV_3D is the number to compare between camera angles — angles are "
          "computed from world landmarks.")
    print("Legs are the control: if thigh/shank CV also moved, the cause is "
          "the setup, not the swing geometry.")


if __name__ == "__main__":
    main()