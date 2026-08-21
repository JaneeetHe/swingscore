"""
Validate align_trajectories against the REAL reference, and put a scale on
dtw_distance.

Two separate jobs.

CORRECTNESS. trajectory_aligner.self_check() exercises the alignment maths on
synthetic curves. That proves the code, not the pipeline: it never touches
reference/forehand.json, never uses the joint set angles.py actually produces,
and never runs at the length the built reference actually has. Feeding the
reference back in as the user is the one test that separates "the reference is
imperfect" from "the aligner is wrong" - and until it passes, every diagnosis
downstream is ambiguous.

SCALE. A dtw_distance of 536.6 means nothing on its own. Is that a small error
or a catastrophic one? The only way to know is to measure distances for faults
of known size against this exact reference. A uniform +20 deg elbow offset is a
large, obvious technique flaw; the distance it produces is a yardstick the
observed numbers can be read against.

Cases
-----
    identity      reference vs itself            distance must be ~0
    time-warp     same curve, different tempo     DTW should absorb it
    +5 deg elbow  small uniform fault             scale point
    +20 deg elbow large uniform fault             scale point
    all joints    +10 deg everywhere              scale point

Usage
-----
    python reference_self_test.py
    python reference_self_test.py --baseline 536.6 514.3 503.7
"""

from __future__ import annotations

import argparse

import numpy as np

import trajectory_aligner as ta

IDENTITY_TOLERANCE = 1e-6


def warp(series, factor: float = 1.4):
    """
    Resample every joint onto a nonlinearly-retimed axis of the same length.

    A pure length change is not a real test - DTW handles unequal lengths
    trivially. This keeps the length fixed and moves the INTERNAL timing, so
    the curve reaches contact earlier and lingers through follow-through. That
    is the tempo difference README 3.3 says DTW exists to absorb, and if the
    distance does not stay near zero, the warping is not doing its job.
    """
    out = {}
    for joint, values in series.items():
        n = len(values)
        src = np.linspace(0.0, 1.0, n)
        dst = np.linspace(0.0, 1.0, n) ** factor
        out[joint] = [float(v) for v in np.interp(dst, src, np.asarray(values))]
    return out


def offset(series, delta: float, joints=None):
    """Add a constant to some or all joints - a fault of exactly known size."""
    targets = set(joints) if joints else set(series)
    return {
        j: [v + delta if j in targets else v for v in vals]
        for j, vals in series.items()
    }


def run_case(name, user, reference, expectation=""):
    result = ta.align_trajectories(user, reference)
    md = result["max_deviation"]
    print(f"  {name:<26}{result['distance']:>12.3f}   "
          f"max_dev {md['value']:>7.2f} on {str(md['joint']):<9}"
          f"  {expectation}")
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", type=float, nargs="*", default=[],
                    help="Observed dtw_distance values to interpret against "
                         "the scale points below.")
    args = ap.parse_args()

    doc = ta.load_reference_document()
    reference = doc["joints"]
    ref_id = doc.get("reference_id", "unversioned")
    n = len(next(iter(reference.values())))

    print("=" * 78)
    print(f"reference_id  {ref_id}")
    print(f"joints        {sorted(reference)}")
    print(f"samples       {n}")
    print("=" * 78)

    print("\nCORRECTNESS")
    identity = run_case("identity", reference, reference, "expect ~0")
    warped = run_case("time-warp (tempo)", warp(reference), reference,
                      "expect small")

    print("\nSCALE (known faults against this reference)")
    scale = {}
    for delta, joints, label in (
        (5.0, ["elbow"], "+5 deg elbow"),
        (20.0, ["elbow"], "+20 deg elbow"),
        (10.0, None, "+10 deg all joints"),
    ):
        r = run_case(label, offset(reference, delta, joints), reference)
        scale[label] = r["distance"]

    print("\n" + "=" * 78)
    ok = True

    if identity["distance"] > IDENTITY_TOLERANCE:
        ok = False
        print(f"FAIL identity distance {identity['distance']:.6g} exceeds "
              f"{IDENTITY_TOLERANCE:g}. The aligner does not reproduce a "
              f"perfect match on real data; fix this before reading any other "
              f"number in this project.")
    else:
        print(f"PASS identity distance {identity['distance']:.3g} - the "
              f"aligner is sound on the real reference, so any deviation seen "
              f"in production is about the data, not the code.")

    if warped["distance"] > scale["+5 deg elbow"]:
        ok = False
        print(f"FAIL a pure tempo change ({warped['distance']:.1f}) costs more "
              f"than a real 5 deg elbow fault ({scale['+5 deg elbow']:.1f}). "
              f"DTW is supposed to absorb timing, so timing is currently "
              f"being scored as technique.")
    else:
        print(f"PASS tempo change {warped['distance']:.1f} stays below the "
              f"+5 deg elbow fault {scale['+5 deg elbow']:.1f}.")

    if args.baseline:
        print("\nOBSERVED DISTANCES IN CONTEXT")
        big = scale["+20 deg elbow"]
        for i, value in enumerate(args.baseline):
            ratio = value / big if big else float("nan")
            print(f"  swing {i}: {value:>8.1f}   "
                  f"{ratio:>5.2f}x a uniform +20 deg elbow fault")
        print("\n  A ratio near or above 1.0 does NOT yet mean the swing is "
              "that bad.\n  The reference covers frames 65-172 of one clip and "
              "the takeback/follow-through\n  split is 62/38 against the "
              "user's 38/62, so part of every observed distance\n  is the "
              "endpoint artefact that contact-anchored alignment is meant to "
              "remove.\n  Re-run this after that change: the drop is the size "
              "of the artefact.")

    print("=" * 78)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()