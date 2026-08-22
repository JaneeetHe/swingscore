"""Compare candidate contact-window aggregations against the measured curve.

Reads result.json. Prints, per swing, the deviation curve inside the contact
window and what each aggregation would report, so the choice is made from the
shape rather than from an argument about robustness.
"""
import json
import sys

import numpy as np

REFERENCE = "reference/forehand.json"
JOINTS = ("elbow", "knee", "shoulder", "trunk")


def smooth(values, width=3):
    if len(values) < width:
        return np.asarray(values, dtype=float)
    kernel = np.ones(width) / width
    return np.convolve(values, kernel, mode="same")


def signed_extremum(values):
    values = np.asarray(values, dtype=float)
    return float(values[int(np.argmax(np.abs(values)))])


doc = json.load(open(REFERENCE, encoding="utf-8"))
print(f"reference_id       {doc.get('reference_id')}")
print(f"synthetic_placeholder {doc.get('synthetic_placeholder')}")
print(f"contact_index      {doc.get('contact_index')} of {doc.get('n_samples')}")
print(f"phase_bounds       {doc.get('phase_bounds')}")
print(f"advisory_phases    {doc.get('advisory_phases')}")

result = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "result.json",
                        encoding="utf-8"))

for swing in result["swings"]:
    error = swing["error_analysis"]
    path = error["alignment_path"]
    curve = error["deviation_curve"]
    contact = error["reference_contact_index"]
    reference_steps = [int(p[1]) for p in path]

    print("\n" + "=" * 74)
    print(f"swing {swing['swing_index']}   segment {swing['frame_range']}   "
          f"peak {swing.get('peak_frame')}   "
          f"true relative contact "
          f"{swing['peak_frame'] - swing['frame_range'][0]}")

    for half in (2, 5, 10, 20):
        steps = [k for k, j in enumerate(reference_steps)
                 if abs(j - contact) <= half]
        if not steps:
            continue
        print(f"\n  window +/-{half:<3} samples -> {len(steps):3d} path steps "
              f"{[steps[0], steps[-1]]}")
        header = (f"    {'joint':<9}{'median':>9}{'mean':>9}"
                  f"{'extremum':>10}{'smoothed':>10}")
        print(header)
        for joint in JOINTS:
            if joint not in curve:
                continue
            window = [float(curve[joint][k]) for k in steps]
            print(f"    {joint:<9}{np.median(window):>9.2f}"
                  f"{np.mean(window):>9.2f}"
                  f"{signed_extremum(window):>10.2f}"
                  f"{signed_extremum(smooth(window)):>10.2f}")

    # The raw shape, so a spike is visible rather than inferred.
    steps = [k for k, j in enumerate(reference_steps) if abs(j - contact) <= 12]
    print("\n  raw per-step deviation across the +/-12 window:")
    for joint in JOINTS:
        if joint not in curve:
            continue
        window = [float(curve[joint][k]) for k in steps]
        print(f"    {joint:<9}" + " ".join(f"{v:6.1f}" for v in window))