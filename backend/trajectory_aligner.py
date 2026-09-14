"""
Trajectory alignment module: DTW between a user's swing and the reference
technique.

README section 3.3: different players and different swings have different
timing rhythms, so direct frame-by-frame comparison is not valid. Dynamic
Time Warping finds the best monotonic alignment between the two joint-angle
time series and computes deviations along that alignment path, using
dtaidistance's dtw_ndim so every tracked joint warps together under ONE
shared alignment path — a swing does not warp its elbow and its knee on
independent timelines.

BUG FOUND while validating this against dtaidistance==2.4.0 (the version
requirements.txt pins): README's sample code calls
`dtw_ndim.best_path(paths)`. That function does not exist on dtw_ndim in
this version — `best_path` lives on `dtaidistance.dtw`, not `dtw_ndim`.
Calling the README version raises AttributeError immediately. Confirmed by
installing 2.4.0 and inspecting both modules directly, not by inference.

THE REFERENCE IS A FIXED, BUILT-IN ASSET
-----------------------------------------
backend/reference/forehand.json is loaded from one path, config's
REFERENCE_FOREHAND_PATH, and is the same file for every upload. It belongs to
the system, not to any user: whoever uploads a video, every swing in it is
compared against this one stored trajectory.

The reference currently shipped was extracted from IMG_7718 swing 0. That is a
provenance fact, not a design property — nothing about the comparison depends
on the reference having come from the uploader, and it does not for anyone
except the developer testing with that same clip. When IMG_7718 IS the upload,
its first swing is the identity case and scores at the floor by construction;
scorer.py detects that from the reference's own provenance and suppresses its
recommendations.

What the reference does NOT claim is correctness. It is one recorded forehand,
selected because it was the cleanest of three takes on the only qualifying clip
available, never validated as good technique. A deviation against it means
"unlike this recorded stroke", not "wrong". Sourcing a professional reference
remains DEVLOG blocker 2, and needs pose-matched trimming before it can be used
(Day 11) because instructional footage is cut to the stroke while a user's
segment carries neutral padding at both ends.

JOINT ORDERING
--------------
Both series are dicts keyed by joint name (whatever angles.compute_series
returns — "elbow", "knee", "shoulder", "trunk", ...). The dimensions handed
to dtw_ndim are built from an EXPLICIT joint order — the sorted intersection
of the two series by default — never raw dict iteration order. Same
reasoning Day 8 applied to MPC_Q_WEIGHTS: an implicit order is a
silent-swap bug waiting for the day a joint is added or two callers
populate their dicts in different orders.

Both former TODOs are resolved. The reference is populated and wired into
pipeline._stage_aligning; "current_error" is the deviation over a
contact-anchored window, chosen from measured deviation curves rather than
argued for (DEVLOG Day 12).

ONE CONTRACT DECLARED IN THE FILE AND NOT ENFORCED HERE
--------------------------------------------------------
A built reference carries `advisory_phases`, and the shipped one lists
"takeback": its window starts mid-stroke, so the reference's own takeback is
truncated and deviations there are not trustworthy. Nothing reads that field.
DTW aligns the whole series, and the contact window (contact_index +/- 5, so
samples 70-80 against a takeback of [0, 75]) straddles the boundary.

In practice this is harmless — samples 70-74 are the instant before contact,
not the truncated opening — but it holds by accident rather than by
construction. Either advisory_phases should be honoured or the field should be
dropped. Recorded rather than silently relied on.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from dtaidistance import dtw, dtw_ndim
import json
import sys
from pathlib import Path

import analyzer
import angles
from config import REFERENCE_FOREHAND_PATH


PLACEHOLDER_WARNING = (
    "backend/reference/forehand.json is SYNTHETIC PLACEHOLDER data, not a "
    "verified reference of correct forehand technique (DEVLOG blocker 2 is "
    "still open). Any DTW distance or MPC correction computed against it is "
    "meaningless as coaching output — it exists only to exercise the "
    "aligning/controlling pipeline end to end before real reference footage "
    "is sourced. Replace this file once a qualifying clip is found; no code "
    "change is needed elsewhere."
)


def load_reference_document(path: Optional[Path] = None) -> Dict[str, Any]:
    """
    Load the WHOLE reference document, not just its joint series.

    load_reference() returns only data["joints"], which was correct when that
    was all the file held. A reference built by build_reference.py also carries
    reference_id, contact_index and phase_bounds, and all three were being
    discarded at this boundary — including the two the contact-anchored,
    phase-split aligner needs. Nothing failed loudly, because dropping keys
    from a dict is not an error; the information simply never arrived.

    Raises FileNotFoundError with a clear message if the file is missing. If
    the loaded file is flagged "synthetic_placeholder": true, a warning prints
    to stderr on every load so a placeholder can never quietly be mistaken for
    real data.
    """
    path = path or REFERENCE_FOREHAND_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"No reference trajectory at {path}. DEVLOG blocker 2: a "
            "qualifying instructional video must be sourced and verified "
            "before DTW can run for real. Call generate_placeholder_reference() "
            "for a clearly-labelled synthetic stand-in to exercise the "
            "pipeline in the meantime."
        )
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    if data.get("synthetic_placeholder"):
        print(f"WARNING: {PLACEHOLDER_WARNING}", file=sys.stderr)

    return data


def _basename(path_like: Any) -> str:
    """
    Filename from a path recorded on any platform.

    provenance["source_video"] is written by whichever machine built the
    reference, so it can carry Windows separators while the reader runs on
    POSIX or the reverse. pathlib only splits the separator of the platform it
    is running on, so both are split by hand.
    """
    if not path_like:
        return ""
    text = str(path_like)
    for separator in ("\\", "/"):
        text = text.rsplit(separator, 1)[-1]
    return text


def reference_identity(document: Dict[str, Any]) -> Dict[str, Any]:
    """
    The facts needed to recognise the swing this reference was cut from.

    Returns {"source_video": str, "window_frames": [start, end] or None}.

    Matching on the frame window ALONE is not safe: a segment is a fixed window
    either side of a detected peak, so its start frame is essentially arbitrary
    and another person's upload can land on [94, 253] by coincidence. The
    consequence of a false match is silent — that swing would be treated as the
    identity case and every recommendation for it suppressed — so the source
    video has to agree too.
    """
    provenance = document.get("provenance") or {}
    window = provenance.get("window_frames")
    return {
        "source_video": _basename(provenance.get("source_video")),
        "window_frames": list(window) if window else None,
    }


def load_reference(path: Optional[Path] = None) -> Dict[str, List[float]]:
    """
    Just the joint-angle series DTW aligns against.

    Behaviour is unchanged for every existing caller. Anything that needs the
    reference's identity or phase structure should call
    load_reference_document() instead.
    """
    return load_reference_document(path)["joints"]


def generate_placeholder_reference(path: Optional[Path] = None) -> None:
    """
    Write a clearly-labelled SYNTHETIC reference file so the full
    aligning/controlling pipeline can be exercised end to end before a real
    reference video exists. Built from the same synthetic-swing generator as
    self_check() — NOT real biomechanics data. Do not use its numbers to
    judge anyone's technique.
    """
    path = path or REFERENCE_FOREHAND_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    swing = _synthetic_swing(n_frames=120)
    payload = {
        "synthetic_placeholder": True,
        "warning": PLACEHOLDER_WARNING,
        "joints": {
            "elbow": swing["elbow"],
            "knee": swing["knee"],
            # _synthetic_swing only models elbow/knee. shoulder/trunk get a
            # flat, plausible constant so they flow through the pipeline
            # without being mistaken for a real curve.
            "shoulder": [45.0] * len(swing["elbow"]),
            "trunk": [30.0] * len(swing["elbow"]),
        },
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    print(f"Wrote SYNTHETIC placeholder reference to {path}")
    print(PLACEHOLDER_WARNING)


def _keep_mask(series: Dict[str, List["angles.AngleSample"]]) -> List[int]:
    """
    Indices where EVERY joint has a usable sample.

    Split out of _dense so that the keep decision has exactly one
    implementation. A caller that needs to map a dense index back to a frame
    can now ask for the mask that produced it instead of recomputing the
    predicate — two predicates for one question is how design gap 7 happened.
    """
    if not series:
        return []
    n = len(next(iter(series.values())))
    return [
        i for i in range(n)
        if all(samples[i].usable for samples in series.values())
    ]


def _dense(series: Dict[str, List["angles.AngleSample"]]) -> Dict[str, List[float]]:
    """
    Drop frames where ANY joint is unusable, keeping only frames where every
    joint has a usable value.

    DTW's (T, D) array needs every joint's list to be the SAME LENGTH, so
    joints cannot be filtered independently of each other — dropping a
    low-visibility elbow frame but keeping that same frame for knee would
    silently misalign every later index between the two series. DTW does not
    require even time sampling — it aligns whatever ordered sequence it is
    given — so dropping frames entirely (rather than interpolating through
    them) is safe and avoids inventing coordinates for something that feeds
    a score. angles.py deliberately leaves this decision to the downstream
    consumer; this is that decision, made and documented.

    THE COST, STATED: the returned index is a position in the dense series,
    NOT a frame offset, and the difference is not recoverable from the return
    value. Every index downstream inherits that — the DTW path's user side,
    deviation_curve, anchor.user_frame_offsets, anchor.peak_by_joint. Anything
    that has to land on a video frame must use
    filtered_angle_series_with_offsets instead. This is DEVLOG design gap 8's
    kept_frame_indices, and it stayed invisible because the clip every
    threshold was measured on drops no frames at all.
    """
    keep = _keep_mask(series)
    return {
        joint: [samples[i].value for i in keep]
        for joint, samples in series.items()
    }


def raw_angle_series(
    frames: List[dict], start: int, end: int, side: str = "right"
) -> Dict[str, List[float]]:
    """Dense per-joint angle series from RAW (unfiltered) world landmarks,
    over frames[start:end+1]. Feeds Layer 1's raw-trajectory display."""
    window = analyzer.to_angle_frames(frames[start:end + 1])
    series = angles.compute_series(window, side=side)
    return _dense(series)


def filtered_angle_series_with_offsets(
    frames: List[dict], start: int, end: int, side: str = "right"
) -> Tuple[Dict[str, List[float]], List[int]]:
    """
    filtered_angle_series, plus the window-relative frame offset that each
    dense sample came from.

    Returned together rather than as two calls because both must come from the
    SAME compute_series pass. Recomputing the mask separately would mean a
    second traversal of the same frames, and any divergence between the two
    would put the annotations on the wrong frames without failing anything.

    The offsets are relative to `start`, not absolute frame numbers: the
    consumers that need them (overlay rendering) already work in window
    coordinates, and an absolute number would have to be un-offset again at
    every use.
    """
    window = []
    for f in frames[start:end + 1]:
        wf = f.get("world_filtered") or {}
        pts = {j: v for j, v in wf.items() if v is not None}
        window.append({"world": pts})
    series = angles.compute_series(window, side=side)
    keep = _keep_mask(series)
    dense = {
        joint: [samples[i].value for i in keep]
        for joint, samples in series.items()
    }
    return dense, keep


def filtered_angle_series(
    frames: List[dict], start: int, end: int, side: str = "right"
) -> Dict[str, List[float]]:
    """
    Dense per-joint angle series from Kalman-FILTERED world landmarks, over
    frames[start:end+1]. This is what DTW aligns against the reference, and
    what Layer 1's filtered-trajectory display uses.

    No visibility key is set on the window dicts, so angles.compute_angle
    receives visibility=None and skips its gate — trustworthiness was
    already decided by kalman_filter's own predict/update logic; re-applying
    the raw MediaPipe visibility score to an already-filtered position would
    gate on the wrong thing. A joint whose filter has not yet initialised
    (world_filtered[joint] is None, only possible on leading frames) is
    simply omitted from that frame's points dict, which
    angles.compute_angle already treats as MISSING.

    Kept as the two-line wrapper it now is so that existing callers do not
    have to care about the offsets they never asked for.
    """
    return filtered_angle_series_with_offsets(frames, start, end, side)[0]


def _stack(series: Dict[str, Sequence[float]], joints: Sequence[str]) -> np.ndarray:
    """(T, D) array in the given joint order. Raises on a missing joint —
    silently dropping a dimension would misalign D between calls."""
    missing = [j for j in joints if j not in series]
    if missing:
        raise KeyError(f"joints missing from series: {missing}")
    return np.array([series[j] for j in joints], dtype=np.double).T


def align_trajectories(
    user_series: Dict[str, Sequence[float]],
    reference_series: Dict[str, Sequence[float]],
    joints: Optional[Sequence[str]] = None,
) -> dict:
    """
    Align a user's per-frame joint angle series to a reference series via
    multi-dimensional DTW.

    Args:
        user_series, reference_series: {joint_name: [angle_deg, ...]}. Both
            must be dense — no gaps, no NaN — angles.py's own gating is
            responsible for that upstream.
        joints: explicit dimension order. Defaults to the sorted
            intersection of keys present in BOTH series, so a joint present
            in only one (e.g. computed with a different ANGLE_DEFINITIONS
            set) is excluded rather than raising — but the excluded set is
            reported in the return value so it is never silently lost.

    Returns a dict:
        distance: float, whole-trajectory multi-dimensional DTW distance.
        path: list of (i, j) index pairs, the best alignment path.
        deviation_curve: {joint_name: [user[i] - reference[j] for (i, j) in
            path]} — one entry per step along the path, NOT per input frame;
            a warped step can repeat a frame from either series.
        max_deviation: {"joint": name, "path_index": int, "value": float} —
            the single largest-magnitude deviation across all joints and
            path steps. No phase label yet (design gap 1 is unresolved).
        joints_used: the explicit joint order actually aligned.
        joints_excluded: joints present in only one of the two series.
    """
    if joints is None:
        joints = sorted(set(user_series) & set(reference_series))
    excluded = sorted((set(user_series) | set(reference_series)) - set(joints))

    if not joints:
        raise ValueError("No joints in common between user and reference series")

    user_arr = _stack(user_series, joints)
    ref_arr = _stack(reference_series, joints)

    distance, paths = dtw_ndim.warping_paths(user_arr, ref_arr)
    best_path = dtw.best_path(paths)  # NOT dtw_ndim.best_path — see module docstring

    deviation_curve = {j: [] for j in joints}
    for i, j_idx in best_path:
        for d, joint in enumerate(joints):
            deviation_curve[joint].append(float(user_arr[i, d] - ref_arr[j_idx, d]))

    max_deviation = {"joint": None, "path_index": None, "value": 0.0}
    for joint in joints:
        for step, value in enumerate(deviation_curve[joint]):
            if abs(value) > abs(max_deviation["value"]):
                max_deviation = {"joint": joint, "path_index": step, "value": value}

    return {
        "distance": float(distance),
        "path": [(int(i), int(j)) for i, j in best_path],
        "deviation_curve": deviation_curve,
        "max_deviation": max_deviation,
        "joints_used": list(joints),
        "joints_excluded": excluded,
    }


def pairwise_distances(
    series_list: Sequence[Dict[str, Sequence[float]]],
    joints: Optional[Sequence[str]] = None,
    max_swings: int = 12,
) -> List[List[Optional[float]]]:
    """
    DTW distance between every pair of swings in one video.

    WHY THIS EXISTS SEPARATELY FROM THE REFERENCE DISTANCE
    ------------------------------------------------------
    README section 2 calls the consistency score a measure of "stroke
    repeatability", but computing it as the mean distance TO THE REFERENCE does
    not measure that. That mean is dominated by how far the player is from the
    reference: two swings identical to each other but both far from it score
    badly, and two that differ wildly but average out score well. It also
    breaks outright when the reference was built from one of these very swings,
    which scores ~0 against itself and drags the mean down for a reason that
    has nothing to do with repeatability.

    Distance between the swings themselves has none of those problems. It is
    independent of whether the reference is correct, present, or derived from
    this same video - which currently makes it the only number in the pipeline
    that does not inherit the reference's limitations.

    Returns a symmetric matrix with a zero diagonal. Entries are None where a
    pair could not be aligned (no joints in common), so a failure is visible
    rather than being mistaken for a distance of zero.

    O(n^2) DTW solves. Capped at max_swings because a long rally video would
    otherwise turn a seconds-long stage into a minutes-long one; beyond the cap
    the matrix is returned empty rather than silently truncated to a subset,
    since a partial matrix would be read as if it covered everything.
    """
    n = len(series_list)
    if n < 2 or n > max_swings:
        return []

    matrix: List[List[Optional[float]]] = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            try:
                d = align_trajectories(series_list[i], series_list[j], joints)["distance"]
            except ValueError:
                d = None
            matrix[i][j] = matrix[j][i] = d
    return matrix


# --------------------------------------------------------------------------
# Standalone validation: synthetic sequences
#
# No qualifying reference clip exists yet (blocker 2), so this validates the
# alignment math itself against synthetic angle curves shaped like a real
# swing (backswing -> contact -> follow-through), the same standalone-first
# strategy used for kalman_filter.py and mpc_controller.py.
# --------------------------------------------------------------------------


def _synthetic_swing(
    n_frames: int = 90,
    elbow_range: Tuple[float, float] = (95.0, 145.0),
    knee_range: Tuple[float, float] = (150.0, 135.0),
    contact_frame: Optional[int] = None,
) -> Dict[str, List[float]]:
    """
    A plausible elbow/knee angle curve: opens from backswing to contact,
    closes slightly through follow-through. Not real biomechanics data —
    only shaped well enough to give DTW something non-trivial to align.
    """
    if contact_frame is None:
        contact_frame = n_frames // 2
    t = np.arange(n_frames)

    elbow = np.piecewise(
        t.astype(float),
        [t <= contact_frame, t > contact_frame],
        [
            lambda x: elbow_range[0]
            + (elbow_range[1] - elbow_range[0]) * (x / contact_frame),
            lambda x: elbow_range[1]
            - 0.2 * (elbow_range[1] - elbow_range[0])
            * ((x - contact_frame) / (n_frames - contact_frame)),
        ],
    )
    knee = knee_range[0] + (knee_range[1] - knee_range[0]) * (t / n_frames)

    return {"elbow": elbow.tolist(), "knee": knee.tolist()}


def _time_warp(
    series: Dict[str, List[float]],
    stretch: float,
    offset: Dict[str, float],
    noise_std: float,
    seed: int,
) -> Dict[str, List[float]]:
    """Resample a series onto a stretched timeline, add a per-joint constant
    offset (simulates a technique flaw) and measurement noise."""
    rng = np.random.default_rng(seed)
    out = {}
    for joint, values in series.items():
        values = np.array(values, dtype=float)
        n_new = max(2, int(round(len(values) * stretch)))
        src_idx = np.linspace(0, len(values) - 1, n_new)
        warped = np.interp(src_idx, np.arange(len(values)), values)
        warped = warped + offset.get(joint, 0.0)
        warped = warped + rng.normal(0.0, noise_std, size=warped.shape)
        out[joint] = warped.tolist()
    return out


def self_check() -> None:
    """
    Two checks, printed rather than asserted so the CLI stays informative
    even if a check fails:

    1. A near-identical, merely time-stretched and lightly noisy copy of the
       reference should align with SMALL deviations (noise-scale, a few
       degrees) once DTW removes the timing difference.
    2. The same copy with a deliberate +20 deg elbow offset (a simulated
       technique flaw) should be caught: max_deviation should land on
       "elbow" and be close to 20.
    """
    reference = _synthetic_swing()

    close = _time_warp(reference, stretch=1.15, offset={}, noise_std=1.0, seed=0)
    result_close = align_trajectories(close, reference)
    print("Case 1 — near-identical, time-warped + noise only")
    print(f"  distance          : {result_close['distance']:.2f}")
    print(f"  max |deviation|   : {abs(result_close['max_deviation']['value']):.2f} deg "
          f"({result_close['max_deviation']['joint']})")

    flawed = _time_warp(reference, stretch=1.15, offset={"elbow": 20.0},
                         noise_std=1.0, seed=0)
    result_flawed = align_trajectories(flawed, reference)
    print("\nCase 2 — same, plus a +20 deg elbow offset (simulated flaw)")
    print(f"  distance          : {result_flawed['distance']:.2f}")
    print(f"  max |deviation|   : {abs(result_flawed['max_deviation']['value']):.2f} deg "
          f"({result_flawed['max_deviation']['joint']})")

    ok = (
        abs(result_close["max_deviation"]["value"]) < 6.0
        and result_flawed["max_deviation"]["joint"] == "elbow"
        and abs(result_flawed["max_deviation"]["value"]) > 12.0
        and result_flawed["distance"] > result_close["distance"]
    )
    print("\nPASS" if ok else "\nFAIL — alignment did not behave as expected")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--write-placeholder", action="store_true",
                     help="Write a SYNTHETIC placeholder forehand.json and exit.")
    args = ap.parse_args()

    if args.write_placeholder:
        generate_placeholder_reference()
    else:
        self_check()