"""Inspect the control fields run_check.py does not print.

Shows the contact anchor, where each joint's deviation extremum landed, and
whether that deviation clears the joint's measured noise floor.

The floor matters more than it looks. The active reference is built from
swing 0 of this clip, so swing 0's contact deviation is an identity residual
rather than a fault — and it is NOT uniform across joints, because the
residual scales with how fast each angle is moving at contact. Elbow and
shoulder carry a floor an order of magnitude above trunk's, so raw magnitudes
rank the joints in almost the opposite order to their signal-to-noise.
"""
import json
import sys

try:
    from config import CONTACT_NOISE_FLOOR_DEFAULT_DEG, CONTACT_NOISE_FLOOR_DEG
except ImportError:  # run from outside backend/
    CONTACT_NOISE_FLOOR_DEG, CONTACT_NOISE_FLOOR_DEFAULT_DEG = {}, 6.67


def floor_for(joint, target):
    """Prefer the value the pipeline stamped in; fall back to config."""
    if target.get("noise_floor") is not None:
        return float(target["noise_floor"])
    if isinstance(CONTACT_NOISE_FLOOR_DEG, dict):
        return float(CONTACT_NOISE_FLOOR_DEG.get(
            joint, CONTACT_NOISE_FLOOR_DEFAULT_DEG))
    return float(CONTACT_NOISE_FLOOR_DEG)


result = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "result.json",
                        encoding="utf-8"))

for swing in result["swings"]:
    control = swing.get("control_output") or {}
    anchor = control.get("anchor") or {}
    index = swing["swing_index"]

    print(f"\nswing {index}   anchor={anchor.get('anchor')}   "
          f"model={control.get('model')}   solver_ok={control.get('solver_ok')}")

    if anchor.get("anchor") != "contact":
        print(f"  FELL BACK: {anchor.get('fallback_reason')}")
    else:
        true_contact = swing["peak_frame"] - swing["frame_range"][0]
        window = anchor["user_frame_offsets"]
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
        elif ratio <= 1.0:
            verdict = "below floor - not reportable"
        elif ratio < 1.5:
            verdict = "marginal - within 1.5x of noise"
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
print("Swing 0 built the reference, so its row IS the floor and every ratio")
print("there is 1.00 by construction. Read the other swings against it.")
print("=" * 72)