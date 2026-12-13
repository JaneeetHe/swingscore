"""
Build backend/reference/forehand.json from a qualified clip.

Replaces the synthetic placeholder that has stood in since Day 10. Every DTW
distance, deviation curve and MPC correction produced before this ran was a
wiring smoke test, not a measurement.

WHY THE WINDOW AND CONTACT ARE ARGUMENTS, NOT DETECTED
------------------------------------------------------
detect_swings is deliberately NOT called. On a de-duplicated clip the surviving
frames are unevenly spaced in real time, so frame-to-frame displacement is
decoupled from true speed: on Roger_dedup.mp4 the wrist-speed peak lands 42
frames past the visually confirmed contact, and the actual contact frame reads
0.88 against a spurious 4.4 in deep follow-through. Sourcing a reference is an
n=1 offline task, so a human index beats a detector that is known to be wrong
on this input.

WHY THE TWO PHASES ARE RESAMPLED SEPARATELY
-------------------------------------------
Contact is the one instant whose position carries meaning, and it is where
README 3.3's primary constraint and the largest MPC state weight both live.
Resampling takeback and follow-through separately puts contact exactly on a
sample boundary, so contact_index is exact rather than interpolated. That is
what a contact-anchored, phase-split DTW needs: with a shared endpoint on both
sides, the alignment's endpoint constraint stops manufacturing deviation at the
clip edges.

SCHEMA IS ADDITIVE
------------------
"joints" keeps the exact shape load_reference() already reads, so nothing
downstream changes. Everything else is new and is ignored by current code until
the phase-split aligner is built.

Usage
-----
    python build_reference.py --video ..\\Roger_dedup.mp4 \\
        --contact 132 --start 65 --end 172 --samples 200 \\
        --source-note "Federer practice, screen recording, dedup threshold 0.30"
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import shutil
import sys
from pathlib import Path

import numpy as np

from angles import compute_series, summarise
from analyzer import extract_landmarks, interpolate_missing, to_angle_frames
from config import VISIBILITY_GATE
from qualification import check_container

REFERENCE_PATH = Path("reference") / "forehand.json"
JOINT_ORDER = ("elbow", "knee", "shoulder", "trunk")


def usable_values(samples) -> np.ndarray:
    """Angle values with unusable frames as NaN."""
    return np.array(
        [s.value if s.usable else np.nan for s in samples], dtype=np.float64
    )


def resample(values: np.ndarray, n_out: int) -> list[float]:
    """
    Linear resample onto n_out evenly spaced points.

    Angles are time-independent geometry, so this is safe on a clip whose real
    time sampling is uneven. It also fixes the magnitude of dtw_distance: with
    a constant reference length, swapping in a different reference clip later
    does not silently rescale every historical score.
    """
    if len(values) == 1:
        return [float(values[0])] * n_out
    src = np.linspace(0.0, 1.0, len(values))
    dst = np.linspace(0.0, 1.0, n_out)
    return [float(v) for v in np.interp(dst, src, values)]


def make_reference_id(label, start, end, contact, samples, joints, built_on):
    """
    A stable, human-readable identity for one built reference.

    Two halves, and both are needed.

    The readable half encodes the choices a person made - source, window,
    contact, sample count - so an id in a result row can be understood without
    opening the file.

    The hash half is taken over the joint series themselves, and catches what
    the readable half cannot: the same CLI arguments produce different numbers
    whenever anything upstream changes. A new angles.py trunk definition, a
    different MediaPipe version, a re-cut source file - all leave the readable
    half identical while the reference is in fact a different one. Hashing the
    output rather than the inputs is what makes the id honest.
    """
    payload = json.dumps(joints, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
    return (f"{label}_{built_on}_f{start}-{end}_c{contact}"
            f"_n{samples}_{digest}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--contact", type=int, required=True,
                    help="Contact frame index, confirmed by eye in "
                         "overlay_debug.py. Not detected - see module docstring.")
    ap.add_argument("--start", type=int, required=True)
    ap.add_argument("--end", type=int, required=True)
    ap.add_argument("--samples", type=int, default=200)
    ap.add_argument("--side", default="right", choices=["right", "left"])
    ap.add_argument("--visibility-floor", type=float, default=VISIBILITY_GATE)
    ap.add_argument("--source-note", default="",
                    help="Free text for provenance: origin, processing, camera.")
    ap.add_argument("--label", default="",
                    help="Short slug for the readable half of reference_id. "
                         "Defaults to the source video's filename stem.")
    ap.add_argument("--out", default=str(REFERENCE_PATH))
    ap.add_argument("--force", action="store_true",
                    help="Overwrite an existing reference. A .bak copy is kept.")
    args = ap.parse_args()

    if not (args.start < args.contact < args.end):
        sys.exit(f"need start < contact < end, got "
                 f"{args.start} < {args.contact} < {args.end}")

    out_path = Path(args.out)
    if out_path.exists() and not args.force:
        sys.exit(f"{out_path} exists. Re-run with --force (a .bak is kept).")

    # The clip check runs here so known_limitations states its real verdict.
    # The earlier fixed text said every reference clip had FAILED it, which
    # was true of the Roger screen recording and false of IMG_7718, and read
    # literally it invalidated the contact index (DEVLOG design gap 16).
    clip = check_container(args.video)
    if clip.passed:
        clip_limitation = (
            f"Clip passed the container check: duplicate ratio "
            f"{clip.duplicate_ratio:.3f}, effective {clip.effective_fps:.1f} "
            f"fps, so time-derived quantities from it are valid."
        )
    else:
        clip_limitation = (
            "Clip failed the container check (" + "; ".join(clip.failures) +
            "). Angles are time-independent and unaffected, but no "
            "time-derived quantity from this clip is valid."
        )

    frames, meta = extract_landmarks(args.video)
    fps = meta["fps"]
    frames = interpolate_missing(frames, fps)
    series = compute_series(
        to_angle_frames(frames),
        side=args.side,
        visibility_floor=args.visibility_floor,
    )

    n_frames = len(frames)
    if args.end >= n_frames:
        sys.exit(f"--end {args.end} is past the last frame ({n_frames - 1})")

    missing = [j for j in JOINT_ORDER if j not in series]
    if missing:
        sys.exit(f"angles.py did not report: {', '.join(missing)}")

    # Never invent data. If any frame in the window is unusable for any joint,
    # stop rather than interpolate across it - a reference is written once and
    # then compared against forever, so a fabricated value here is permanent.
    window = slice(args.start, args.end + 1)
    curves = {j: usable_values(series[j])[window] for j in JOINT_ORDER}
    for joint, vals in curves.items():
        bad = np.where(np.isnan(vals))[0]
        if bad.size:
            sys.exit(
                f"{joint}: {bad.size} unusable frame(s) inside the window, "
                f"first at frame {args.start + int(bad[0])}. Move the window or "
                f"fix the footage. Do NOT interpolate across it here."
            )

    # Split at contact and resample each phase, so contact lands exactly on a
    # sample boundary rather than between two.
    rel_contact = args.contact - args.start
    n_take_src = rel_contact + 1
    n_foll_src = len(curves["elbow"]) - rel_contact
    n_take = max(2, round(args.samples * n_take_src / (n_take_src + n_foll_src)))
    n_foll = args.samples - n_take + 1
    if n_foll < 2:
        sys.exit("--samples too small to split into two phases")

    joints_out: dict[str, list[float]] = {}
    for joint, vals in curves.items():
        take = resample(vals[:rel_contact + 1], n_take)
        foll = resample(vals[rel_contact:], n_foll)
        joints_out[joint] = take + foll[1:]     # drop the duplicated contact
        assert len(joints_out[joint]) == args.samples

    contact_index = n_take - 1
    report = summarise({j: series[j][window] for j in JOINT_ORDER})

    built_at = datetime.datetime.now(datetime.timezone.utc)
    label = args.label or Path(args.video).stem.replace("_", "-")
    reference_id = make_reference_id(
        label, args.start, args.end, args.contact, args.samples,
        joints_out, built_at.strftime("%Y%m%d"),
    )

    doc = {
        # Kept so load_reference() behaves whether it uses .get() or [].
        "synthetic_placeholder": False,
        "warning": "",

        # Stamped into every error_analysis so a dtw_distance can always be
        # traced to the reference that produced it. Without it, rebuilding the
        # reference silently orphans every result computed against the old one,
        # and the numbers stay comparable-looking while no longer being
        # comparable.
        "reference_id": reference_id,

        "joints": joints_out,

        # Additive. Ignored by current code; required by the phase-split,
        # contact-anchored aligner.
        "n_samples": args.samples,
        "contact_index": contact_index,
        "phase_bounds": {
            "takeback": [0, contact_index],
            "follow_through": [contact_index, args.samples - 1],
        },
        "advisory_phases": ["takeback"],

        "provenance": {
            "built_at": built_at.isoformat(),
            "source_video": str(args.video),
            "source_note": args.source_note,
            "source_fps_nominal": fps,
            "source_frame_count": n_frames,
            "source_resolution": f"{meta['source_width']}x{meta['source_height']}",
            "working_resolution": f"{meta['width']}x{meta['height']}",
            "detection_rate": meta["detection_rate"],
            "side": args.side,
            "visibility_floor": args.visibility_floor,
            "window_frames": [args.start, args.end],
            "contact_frame_source": args.contact,
            "contact_method": "manual, confirmed in overlay_debug.py",
            "resample": "per-phase linear, contact on a sample boundary",
            "window_quality": {
                j: {k: report[j][k] for k in
                    ("usable_rate", "min", "median", "max")}
                for j in JOINT_ORDER
            },
            "known_limitations": [
                "Single repetition; representativeness unverified.",
                # Stated as it is, not as intended: nothing reads
                # advisory_phases yet (DEVLOG design gap 15).
                "advisory_phases lists takeback, but no code reads it: DTW "
                "aligns the whole series and the contact window is placed "
                "by contact_index alone.",
                clip_limitation,
                "README 3.3 'trunk rotation > 45 deg at backswing end' cannot "
                "be validated: this reference peaks below that.",
            ],
        },
    }

    if out_path.exists():
        backup = out_path.with_suffix(".json.bak")
        shutil.copy2(out_path, backup)
        print(f"backed up existing reference to {backup}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    print(f"wrote {out_path}")
    print(f"  reference_id   {reference_id}")
    print(f"  samples        {args.samples} "
          f"(takeback {n_take}, follow-through {n_foll})")
    print(f"  contact_index  {contact_index} "
          f"(source frame {args.contact})")
    print(f"  window         frames {args.start}-{args.end} "
          f"({args.end - args.start + 1} frames)")
    print("\n  joint      min   median      max")
    for j in JOINT_ORDER:
        arr = np.array(joints_out[j])
        print(f"  {j:<10}{arr.min():6.1f}{np.median(arr):9.1f}{arr.max():9.1f}")
    print("\n  synthetic_placeholder is now False. Confirm load_reference() "
          "no longer prints its warning.")


if __name__ == "__main__":
    main()