"""Inspect the control fields run_check.py does not print.

Shows the contact anchor, where each joint's deviation extremum landed, and
the model's own rollout. Read every deviation against the noise floor printed
at the end: the active reference is built from swing 0 of this clip, so swing
0's contact deviation is an identity residual, not a fault.
"""
import json
import sys

result = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "result.json",
                        encoding="utf-8"))

floor = {}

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
        print(f"  aggregation: {anchor.get('aggregation')}")

    peaks = anchor.get("peak_by_joint") or {}
    for joint, target in (control.get("mpc_targets") or {}).items():
        peak = peaks.get(joint) or {}
        flag = "  <- SATURATED, direction only" if target["saturated"] else ""
        where = ""
        if peak:
            where = (f"   peak at ref sample {peak['reference_sample']}"
                     f", user frame {peak['user_frame_offset']}"
                     f", raw {peak['raw']:.1f}")
        print(f"  {joint:<9} deviation {target['current_deviation']:7.2f}"
              f"   correction {target['recommended_correction']:7.2f}"
              f"{flag}{where}")
        if index == 0:
            floor[joint] = abs(target["current_deviation"])

    norms = (control.get("predicted_improvement") or {}).get("norm") or []
    if norms:
        head = " -> ".join(f"{v:.2f}" for v in norms[:4])
        print(f"  predicted |e|  {head} -> ... -> {norms[-1]:.3f}")

if floor:
    print("\n" + "=" * 68)
    print("NOISE FLOOR (swing 0 against a reference built from swing 0)")
    print("  " + "   ".join(f"{j} {v:.1f}" for j, v in floor.items()))
    print("  A deviation below its joint's floor is resampling residual, not a")
    print("  fault. Only values well clear of it should reach the report.")
    print("=" * 68)