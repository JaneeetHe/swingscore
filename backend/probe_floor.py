"""Test whether the contact noise floor is path-discretisation error scaled by
angular rate, rather than the resampling residual config.py currently claims.

Both mechanisms predict floor ~ angular rate at contact, so the observation
that the floor is per-joint does not discriminate between them. This does: if
the floor is a fixed path misalignment of a few samples multiplied by each
joint's own rate of change, then floor / rate is the SAME number for every
joint. If the ratios scatter, the mechanism is something else.

Reads only the reference file — no pipeline, no video, no server.
"""
import json

import numpy as np

REFERENCE = "reference/forehand.json"

# Measured on swing 0 (the identity swing) via the pipeline's own contact
# window. Kept literal rather than imported so this probe stays independent of
# whatever config currently believes.
FLOOR_DEG = {"elbow": 6.67, "shoulder": 6.40, "knee": 1.49, "trunk": 0.60}

doc = json.load(open(REFERENCE, encoding="utf-8"))
contact = doc["contact_index"]
half = 5  # matches CONTACT_WINDOW_FRACTION * n_samples

print(f"reference_id  {doc.get('reference_id')}")
print(f"contact       sample {contact} of {doc.get('n_samples')}")
print(f"window        +/-{half} samples\n")

print(f"{'joint':<10}{'deg/sample':>12}{'floor':>9}{'floor/rate':>12}"
      f"{'full range':>12}")
ratios = {}
for joint, series in doc["joints"].items():
    values = np.asarray(series, dtype=float)
    window = values[max(0, contact - half):contact + half + 1]
    rate = float(np.mean(np.abs(np.diff(window))))
    floor = FLOOR_DEG.get(joint)
    ratio = floor / rate if (floor is not None and rate) else None
    if ratio is not None:
        ratios[joint] = ratio
    span = float(values.max() - values.min())
    print(f"{joint:<10}{rate:>12.3f}"
          f"{'-' if floor is None else f'{floor:9.2f}'}"
          f"{'-' if ratio is None else f'{ratio:12.2f}'}"
          f"{span:>12.1f}")

if len(ratios) >= 2:
    values = np.array(list(ratios.values()))
    cv = float(values.std(ddof=1) / values.mean())
    print(f"\nfloor/rate    mean {values.mean():.2f}   "
          f"spread {values.min():.2f}-{values.max():.2f}   cv {cv:.3f}")
    print()
    if cv < 0.30:
        print("SUPPORTED: one shared constant explains all four floors, so the")
        print("  floor is a fixed path misalignment scaled by each joint's own")
        print(f"  rate of change — about {values.mean():.1f} samples' worth.")
    else:
        print("NOT SUPPORTED: floor/rate is not a shared constant, so angular")
        print("  rate alone does not explain the floor. Something joint-specific")
        print("  is contributing and config.py's mechanism note stays open.")