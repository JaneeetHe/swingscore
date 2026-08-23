"""Inspect the control fields run_check.py does not print.

Shows the contact anchor, where each joint's deviation extremum landed, and
whether that deviation clears the joint's measured noise floor.

The floor is per joint and varies about tenfold, so raw magnitudes rank the
joints in almost the opposite order to their signal-to-noise. It was measured
on the one clip the reference was cut from, which makes it a LOWER BOUND for
anyone else: another player brings error sources that measurement never saw.

Whether any swing here is the reference's own source is decided from the data,
not assumed. An earlier version of this script asserted "swing 0 built the
reference" unconditionally, which is true only when the developer's own clip is
the upload and misleading for every other one.
"""
import json
import sys

try:
    from config import (
        CONTACT_NOISE_FLOOR_DEFAULT_DEG,
        CONTACT_NOISE_FLOOR_DEG,
        CONTACT_NOISE_RATIO,
        CONTACT_SIGNIFICANCE_RATIO,
    )
except ImportError:  # run from outside backend/
    CONTACT_NOISE_FLOOR_DEG, CONTACT_NOISE_FLOOR_DEFAULT_DEG = {}, 6.67
    CONTACT_NOISE_RATIO, CONTACT_SIGNIFICANCE_RATIO = 1.1, 1.5

try:
    import scorer
except ImportError:
    scorer = None


def floor_for(joint, target):
    """Prefer the value the pipeline stamped in; fall back to config."""
    if target.get("noise_floor") is not None:
        return float(target["noise_floor"])
    if isinstance(CONTACT_NOISE_FLOOR_DEG, dict):
        return float(CONTACT_NOISE_FLOOR_DEG.get(
            joint, CONTACT_NOISE_FLOOR_DEFAULT_DEG))
    return float(CONTACT_NOISE_FLOOR_DEG)


def baseline_index(result):
    """Index of the swing the reference was cut from, or None.

    Decided from the reference's provenance against the uploaded filename, the
    same two-part check scorer uses — never from the position in the list.
    Returns None when the check is unavailable, which is the honest answer for
    a result produced before those fields existed.
    """
    if scorer is None:
        return None
    source = (result.get("video_meta") or {}).get("original_filename")
    for swing in result["swings"]:
        frames = swing.get("frame_range") or [None, None]
        if scorer.is_reference_swing(
            swing.get("error_analysis"), source, frames[0], frames[1]
        ):
            return swing["swing_index"]
    return None


result = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "result.json",
                        encoding="utf-8"))
baseline = baseline_index(result)

for swing in result["swings"]:
    control = swing.get("control_output") or {}
    anchor = control.get("anchor") or {}
    index = swing["swing_index"]

    tag = "   [REFERENCE SOURCE]" if index == baseline else ""
    print(f"\nswing {index}   anchor={anchor.get('anchor')}   "
          f"model={control.get('model')}   "
          f"solver_ok={control.get('solver_ok')}{tag}")

    window = anchor.get("user_frame_offsets")
    if anchor.get("anchor") != "contact":
        print(f"  FELL BACK: {anchor.get('fallback_reason')}")
    elif not window:
        # Defensive: this is a debug script, and dying on a missing key hides
        # every swing after it. Say what is absent and carry on.
        print("  contact anchor recorded, but no user_frame_offsets to check "
              "it against")
    else:
        true_contact = swing["peak_frame"] - swing["frame_range"][0]
        centre = (window[0] + window[1]) / 2
        print(f"  reference contact {anchor['reference_contact_index']} "
              f"+/-{anchor['window_half_samples']} samples -> "
              f"path steps {anchor['path_steps']}")
        print(f"  user frames {window}  centre {centre:.1f}  "
              f"true relative contact {true_contact}  "
              f"(off by {abs(centre - true_contact):.1f})")

    peaks = anchor.get("peak_by_joint") or {}
    print(f"  {'joint':<10}{'dev':>8}{'corr':>8}{'floor':>8}{'ratio':>8}"
          f"   verdict")
    for joint, target in (control.get("mpc_targets") or {}).items():
        deviation = target["current_deviation"]
        floor = floor_for(joint, target)
        ratio = abs(deviation) / floor if floor else float("inf")

        if target.get("saturated"):
            verdict = "SATURATED - direction only"
        elif ratio <= CONTACT_NOISE_RATIO:
            verdict = "below floor - not reportable"
        elif ratio < CONTACT_SIGNIFICANCE_RATIO:
            verdict = f"marginal - within {CONTACT_SIGNIFICANCE_RATIO}x of noise"
        else:
            verdict = "clear of noise"

        peak = peaks.get(joint) or {}
        where = ""
        if peak:
            where = f"  [ref {peak['reference_sample']}, raw {peak['raw']:.1f}]"
        print(f"  {joint:<10}{deviation:>8.2f}"
              f"{target['recommended_correction']:>8.2f}"
              f"{floor:>8.2f}{ratio:>8.2f}   {verdict}{where}")

    norms = (control.get("predicted_improvement") or {}).get("norm") or []
    if norms:
        head = " -> ".join(f"{v:.2f}" for v in norms[:4])
        print(f"  predicted |e|  {head} -> ... -> {norms[-1]:.3f}")

print("\n" + "=" * 72)
if baseline is not None:
    print(f"Swing {baseline} is the stroke the reference was cut from, so its row IS")
    print("the floor and every ratio there is 1.00 by construction. Read the")
    print("other swings against it.")
else:
    print("No swing here is the reference's own source, so every ratio is a real")
    print("comparison. The floors were measured on a different clip, so they are")
    print("a lower bound: a ratio near 1 means the difference is unresolvable,")
    print("not that it is absent.")
print("=" * 72)