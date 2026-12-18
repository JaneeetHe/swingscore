"""
Re-measure CONTACT_NOISE_FLOOR_DEG by running the identity swing.

WHY THIS HAS TO BE RE-RUN
-------------------------
config.py says of those four values:

    PROPERTY OF THIS REFERENCE, not of the method. Re-measure whenever the
    reference changes by running the identity swing through the pipeline and
    reading its contact deviations — that is exactly how these were obtained.

Enabling KALMAN_ADAPTIVE_ACCEL changes the reference just as surely as
rebuilding forehand.json would. The floors are the residual left when a swing
is compared against a reference built from ITSELF, so they measure everything
sitting between the raw video and the deviation number: resampling, DTW, and
the filter. Change the filter and that residual changes.

Until they are re-measured, every above_noise_floor decision compares a
deviation produced by the NEW filter against a floor measured under the OLD
one. Both numbers look fine and the comparison between them is meaningless,
which is the failure mode this project keeps running into.

WHAT IT DOES
------------
Drives pipeline's stages directly rather than run_pipeline, which needs a
database task row. Same stages in the same order, so the deviations are the
ones the real pipeline would produce:

    _stage_perceiving -> _stage_filtering -> _stage_aligning -> swing_analysis.locate_contact

Then reads the contact deviation for the IDENTITY swing — the one the active
reference was cut from — and reports it per joint. That residual IS the floor.

WHAT IT CANNOT TELL YOU
-----------------------
The floors are a LOWER BOUND for other uploads, not a calibrated precision,
and re-measuring does not change that. They come from one swing of one clip
compared against a reference cut from that same swing, so they capture only
the resampling and alignment residual. A different player brings error sources
this measurement never sees: different build, camera distance, stance, swing
speed. config.py already says this; re-running does not upgrade it.

USAGE
-----
    python measure_noise_floor.py
    python measure_noise_floor.py --video IMG_7718.mov
    python measure_noise_floor.py --compare          # also run with the
                                                     # filter setting flipped
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

import config
import pipeline
import swing_analysis
import trajectory_aligner
from config import (
    CONTACT_NOISE_FLOOR_DEG,
    KALMAN_ADAPTIVE_ACCEL,
    MPC_STATE_JOINTS,
    REFERENCE_FOREHAND_PATH,
)


def reference_provenance():
    """Which video and frame window the active reference was cut from."""
    doc = trajectory_aligner.load_reference_document()
    identity = trajectory_aligner.reference_identity(doc) or {}
    return {
        "reference_id": doc.get("reference_id") or "unversioned",
        "source_video": identity.get("source_video")
                        or doc.get("source_video"),
        "window": identity.get("window_frames")
                  or doc.get("window_frames"),
        "contact_index": doc.get("contact_index"),
        "n_samples": doc.get("n_samples"),
    }


def identity_swing_index(segments, window, fps):
    """
    Which segment is the one the reference was built from.

    Matched on the frame window rather than assumed to be swing 0. Segment
    order follows peak order, and a change to detection parameters could
    reorder or add peaks — silently measuring the wrong swing would produce
    floors that look plausible and describe a different stroke.

    A nearest match is accepted only within half a pre-window, because
    segment boundaries shift by a few frames when detection parameters or the
    filter change, but not by a whole stroke. Beyond that the honest answer is
    that the identity swing was not found: an unbounded nearest match would
    always return SOMETHING, which is exactly the silent-wrong-answer failure
    this function exists to prevent.

    Returns (index, exact, distance_frames).
    """
    if not window or len(window) != 2:
        return None, False, None
    target = (int(window[0]), int(window[1]))
    for i, (start, end) in enumerate(segments):
        if (int(start), int(end)) == target:
            return i, True, 0
    if not segments:
        return None, False, None

    dists = [abs(int(s) - target[0]) for s, _ in segments]
    i = int(np.argmin(dists))
    tolerance = int(round(config.SEGMENT_PRE_SECONDS * fps / 2)) if fps else 30
    if dists[i] > tolerance:
        return None, False, dists[i]
    return i, False, dists[i]


def measure(video_path: str, adaptive: bool | None = None):
    """Run the stages and return the identity swing's contact deviations."""
    raw_frames, meta, segments, _peaks = pipeline._stage_perceiving(video_path)

    import kalman_filter
    if adaptive is None:
        filtered_frames, _ = kalman_filter.filter_trajectories(
            raw_frames, meta["fps"]
        )
    else:
        filtered_frames, _ = kalman_filter.filter_trajectories(
            raw_frames, meta["fps"], adaptive=adaptive
        )

    aligned = pipeline._stage_aligning(filtered_frames, segments)
    error_analyses = [e for _, e in aligned]

    prov = reference_provenance()
    idx, exact, dist = identity_swing_index(segments, prov["window"],
                                            meta.get("fps"))
    if idx is None:
        raise SystemExit(
            "Could not identify which segment the reference was cut from.\n"
            f"  reference window : {prov['window']}\n"
            f"  detected segments: {segments}\n"
            + (f"  nearest start is {dist} frames away, beyond tolerance.\n"
               if dist is not None else "")
            + "Without a match the identity residual cannot be measured, and "
              "guessing would\nproduce floors that describe a different "
              "swing. Rebuild the reference, or\ncheck that this is the clip "
              "it was cut from."
        )

    current_error, anchor = swing_analysis.locate_contact(
        error_analyses[idx], list(MPC_STATE_JOINTS)
    )
    return {
        "meta": meta,
        "segments": segments,
        "swing_index": idx,
        "exact_match": exact,
        "match_distance": dist,
        "provenance": prov,
        "deviations": {j: float(current_error.get(j, 0.0))
                       for j in MPC_STATE_JOINTS},
        "anchor": anchor.to_dict(),
        "n_swings": len(segments),
    }


def report(result, label):
    prov = result["provenance"]
    print(f"\n{'=' * 68}\n{label}\n{'=' * 68}")
    print(f"  reference_id   {prov['reference_id']}")
    print(f"  cut from       {prov['source_video']}  frames {prov['window']}")
    print(f"  contact sample {prov['contact_index']} of {prov['n_samples']}")
    print(f"  detected       {result['n_swings']} swing(s); identity is "
          f"index {result['swing_index']}"
          + ("" if result["exact_match"]
             else f"   <-- NEAREST MATCH ({result['match_distance']} frames "
                  f"off), not exact"))

    anchor = result["anchor"] or {}
    if anchor.get("anchor") != "contact":
        print(f"\n  ANCHOR FELL BACK TO {anchor.get('anchor')!r}: "
              f"{anchor.get('fallback_reason')}")
        print("  These are path means, not contact deviations. They are NOT "
              "the floors.")

    print(f"\n  {'joint':<10}{'measured':>11}{'current':>11}{'change':>10}")
    for j in MPC_STATE_JOINTS:
        new = abs(result["deviations"][j])
        old = CONTACT_NOISE_FLOOR_DEG.get(j, float("nan"))
        delta = (new - old) / old if old else float("nan")
        print(f"  {j:<10}{new:>11.2f}{old:>11.2f}{delta:>9.0%}")


def emit_config_block(result, adaptive_flag):
    """The replacement block, ready to paste over the existing one."""
    dev = {j: abs(result["deviations"][j]) for j in MPC_STATE_JOINTS}
    prov = result["provenance"]
    largest = max(dev.values()) if dev else float("nan")

    print(f"\n{'=' * 68}\nREPLACEMENT FOR config.CONTACT_NOISE_FLOOR_DEG\n"
          f"{'=' * 68}\n")
    print("# Identity residual per joint at contact: what the reference swing")
    print("# scores against a reference built from ITSELF, which should be zero")
    print("# and is not. Re-measured by measure_noise_floor.py.")
    print("#")
    print(f"# MEASURED WITH KALMAN_ADAPTIVE_ACCEL = {adaptive_flag}. These "
          f"values are not")
    print("# comparable across filter settings — the residual includes "
          "whatever the")
    print("# filter does to the contact instant, so flipping that flag "
          "invalidates them")
    print("# exactly as rebuilding the reference would. Re-run this script "
          "when either")
    print("# the reference or the filter changes.")
    print("#")
    print(f"# Reference {prov['reference_id']}, cut from "
          f"{prov['source_video']} frames {prov['window']}.")
    print("#")
    print("# STILL A LOWER BOUND for other uploads, not a calibrated "
          "precision: one")
    print("# swing, one clip, one player, compared against itself. A different "
          "player")
    print("# brings error sources this never saw.")
    print("CONTACT_NOISE_FLOOR_DEG = {")
    for j in MPC_STATE_JOINTS:
        print(f'    "{j}": {dev[j]:.2f},')
    print("}")
    print()
    print("# Fallback for a joint with no measured floor. Deliberately the "
          "largest")
    print("# measured value rather than the mean: an unmeasured joint should "
          "be treated")
    print("# as noisy until shown otherwise, so the report stays silent rather "
          "than")
    print("# inventing a fault.")
    print(f"CONTACT_NOISE_FLOOR_DEFAULT_DEG = {largest:.2f}")


def main():
    ap = argparse.ArgumentParser(
        description="Re-measure the contact noise floors from the identity "
                    "swing."
    )
    ap.add_argument("--video", default=None,
                    help="Clip the reference was cut from. Defaults to the "
                         "reference's own recorded source video.")
    ap.add_argument("--compare", action="store_true",
                    help="Also measure with the filter setting flipped, to "
                         "show how much of the floor is the filter.")
    ap.add_argument("--json", default=None,
                    help="Write the measured values to this path as well.")
    args = ap.parse_args()

    if not Path(REFERENCE_FOREHAND_PATH).exists():
        raise SystemExit(f"No reference at {REFERENCE_FOREHAND_PATH}.")

    prov = reference_provenance()
    video = args.video or prov["source_video"]
    if not video:
        raise SystemExit(
            "The reference does not record which video it was cut from, so "
            "the identity swing cannot be located. Pass --video explicitly."
        )
    if not Path(video).exists():
        raise SystemExit(f"Video not found: {video}")

    print(f"KALMAN_ADAPTIVE_ACCEL is currently {KALMAN_ADAPTIVE_ACCEL}")
    print(f"measuring {video} ...")

    result = measure(video)
    report(result, f"{video}   adaptive={KALMAN_ADAPTIVE_ACCEL}")

    if args.compare:
        other = not KALMAN_ADAPTIVE_ACCEL
        print(f"\nre-measuring with adaptive={other} ...")
        alt = measure(video, adaptive=other)
        report(alt, f"{video}   adaptive={other}   (comparison only)")
        print("\n  The gap between the two is the part of the floor that is "
              "the filter")
        print("  rather than resampling or DTW. A large gap is the reason "
              "these cannot")
        print("  be carried across a filter change.")

    emit_config_block(result, KALMAN_ADAPTIVE_ACCEL)

    if args.json:
        Path(args.json).write_text(json.dumps({
            "adaptive": KALMAN_ADAPTIVE_ACCEL,
            "video": video,
            "provenance": result["provenance"],
            "swing_index": result["swing_index"],
            "exact_match": result["exact_match"],
            "floors": {j: abs(v) for j, v in result["deviations"].items()},
        }, indent=2, default=str))
        print(f"\nwrote {args.json}")

    print("\nAfter pasting: re-run the notebook. Every worst_vs_floor in "
          "part C is")
    print("currently comparing new deviations against old floors.")


if __name__ == "__main__":
    main()