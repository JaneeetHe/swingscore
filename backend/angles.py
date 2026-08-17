"""
Joint angle computation for SwingScore.

Replaces the three-point dot product described in README section 4, which
produced the Day 6 outliers (max == 180.0 exactly on every joint,
right_elbow min == 4.0 degrees).

Three changes relative to that version:

1. Angles are computed from METRIC 3D world landmarks, not the normalised 2D
   projection. MediaPipe's (x, y) is a camera projection: when a limb rotates
   through the camera axis its projected length collapses and the
   shoulder-elbow-wrist triple can appear collinear, or fold back on itself,
   while the real arm is bent at 130 degrees. That produces exactly the
   observed signature and cannot be filtered away. pose_world_landmarks are
   in metres with the origin at the hip centre and are not subject to it.

   Note: this makes the aspect-correction convention (x * width / height)
   irrelevant for ANGLES. It is still required for overlay rendering and for
   the wrist-speed signal used by segmentation, so keep it there.

2. Frames whose landmarks are low-confidence are not scored. MediaPipe never
   reports "not detected" - it emits guessed coordinates - so a 100% detection
   rate does not mean 100% usable frames. Gated frames return NaN.

3. Degenerate geometry returns NaN rather than a plausible number, and the
   caller is told which frames were dropped and why. A silently-invented 180.0
   corrupts DTW alignment and then MPC output with no visible symptom.

Anatomical range checks are advisory: they flag a frame as suspect but do not
clamp the value, because clamping would hide the very outliers this module
exists to surface.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np

EPS = 1e-8

# Cosine within this of +-1 means arccos saturated. The resulting 0.0 or 180.0
# is an artefact of clipping, not a measurement.
SATURATION_EPS = 1e-6

# Below this, a landmark is a guess rather than an observation.
DEFAULT_VISIBILITY_FLOOR = 0.5

# Advisory anatomical limits, degrees. Values outside are kept but flagged.
ANATOMICAL_RANGE = {
    "elbow": (25.0, 180.0),
    "knee": (30.0, 180.0),
    "shoulder": (0.0, 180.0),
    "trunk": (0.0, 120.0),
}


class AngleStatus(str, Enum):
    OK = "ok"
    LOW_VISIBILITY = "low_visibility"      # gated, landmark was a guess
    DEGENERATE = "degenerate"              # zero-length bone vector
    SATURATED = "saturated"                # cosine clipped at +-1
    OUT_OF_RANGE = "out_of_range"          # anatomically implausible
    MISSING = "missing"                    # no detection this frame


@dataclass(frozen=True)
class AngleSample:
    """One joint, one frame."""
    value: float               # degrees, or NaN when not scored
    status: AngleStatus
    min_visibility: float      # weakest of the three landmarks
    cosine: float              # raw, unclipped - diagnostic

    @property
    def usable(self) -> bool:
        """
        SATURATED and OUT_OF_RANGE count as usable on purpose. A fully extended
        knee really is 180 degrees, and dropping every straight-leg frame would
        gut the knee series. What matters is the RATE: see summarise(). A few
        per cent of saturated frames is a straight limb; forty per cent is the
        projection-collapse signature and the clip should be rejected.
        """
        return self.status in (
            AngleStatus.OK,
            AngleStatus.SATURATED,
            AngleStatus.OUT_OF_RANGE,
        )


def _angle_from_points(
    a: np.ndarray, b: np.ndarray, c: np.ndarray
) -> tuple[float, float, bool]:
    """
    Interior angle at b in degrees, the raw cosine, and whether arccos saturated.

    Works in any dimension, so the same function serves 3D world landmarks and
    the 2D fallback.
    """
    v1 = np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)
    v2 = np.asarray(c, dtype=np.float64) - np.asarray(b, dtype=np.float64)
    n1 = float(np.linalg.norm(v1))
    n2 = float(np.linalg.norm(v2))
    if n1 < EPS or n2 < EPS:
        return float("nan"), float("nan"), False
    cos_raw = float(np.dot(v1, v2) / (n1 * n2))
    saturated = abs(cos_raw) >= 1.0 - SATURATION_EPS
    angle = float(np.degrees(np.arccos(np.clip(cos_raw, -1.0, 1.0))))
    return angle, cos_raw, saturated


def compute_angle(
    points: dict[str, np.ndarray] | None,
    visibility: dict[str, float] | None,
    chain: tuple[str, str, str],
    joint_kind: str,
    visibility_floor: float = DEFAULT_VISIBILITY_FLOOR,
) -> AngleSample:
    """
    Score one joint on one frame.

    points     : landmark name -> coordinate array. Pass 3D world landmarks.
    visibility : landmark name -> visibility in [0, 1]. Pass None to skip the gate.
    chain      : (proximal, vertex, distal), e.g. (shoulder, elbow, wrist).
    joint_kind : key into ANATOMICAL_RANGE - "elbow", "knee" or "shoulder".
    """
    if not points or any(name not in points for name in chain):
        return AngleSample(float("nan"), AngleStatus.MISSING, float("nan"), float("nan"))

    if visibility is not None:
        vis = min(float(visibility.get(name, 0.0)) for name in chain)
    else:
        vis = float("nan")

    if visibility is not None and vis < visibility_floor:
        return AngleSample(float("nan"), AngleStatus.LOW_VISIBILITY, vis, float("nan"))

    a, b, c = (points[name] for name in chain)
    angle, cosine, saturated = _angle_from_points(a, b, c)

    if np.isnan(angle):
        return AngleSample(float("nan"), AngleStatus.DEGENERATE, vis, cosine)
    if saturated:
        return AngleSample(angle, AngleStatus.SATURATED, vis, cosine)

    lo, hi = ANATOMICAL_RANGE.get(joint_kind, (-np.inf, np.inf))
    if not (lo <= angle <= hi):
        return AngleSample(angle, AngleStatus.OUT_OF_RANGE, vis, cosine)

    return AngleSample(angle, AngleStatus.OK, vis, cosine)

def compute_trunk_rotation(
    points: dict[str, np.ndarray] | None,
    visibility: dict[str, float] | None,
    visibility_floor: float = DEFAULT_VISIBILITY_FLOOR,
) -> AngleSample:
    """
    Angle between the shoulder line (left_shoulder -> right_shoulder) and the
    hip line (left_hip -> right_hip), in degrees.

    This is NOT a three-point interior angle like compute_angle — it needs
    FOUR points, two on each side of the body, because axial trunk rotation
    (shoulders twisting relative to hips) cannot be measured from one side
    alone. The three-point (shoulder, hip, knee) definition this project used
    before was retired: standing upright those three points are near-collinear
    by construction, so it measured torso LEAN, not ROTATION, and could never
    answer README section 3.3's "trunk rotation > 45 deg at backswing end".

    Zero degrees means the shoulder line and hip line point the same
    direction (shoulders square to hips, no rotation); larger values mean
    more twist. Verified against synthetic geometry: a shoulder line rotated
    45/90 degrees from a fixed, square hip line returns 45.0/90.0 exactly.
    This does not separate rotation about the vertical axis from lateral tilt
    or forward bend — a full decomposition would need a fixed reference
    plane, which is future work — but it is a real four-point measurement,
    not a degenerate three-point angle that measures nothing.
    """
    required = ("left_shoulder", "right_shoulder", "left_hip", "right_hip")
    if not points or any(name not in points for name in required):
        return AngleSample(float("nan"), AngleStatus.MISSING, float("nan"), float("nan"))

    if visibility is not None:
        vis = min(float(visibility.get(name, 0.0)) for name in required)
    else:
        vis = float("nan")

    if visibility is not None and vis < visibility_floor:
        return AngleSample(float("nan"), AngleStatus.LOW_VISIBILITY, vis, float("nan"))

    shoulder_vec = np.asarray(points["right_shoulder"], dtype=np.float64) - \
        np.asarray(points["left_shoulder"], dtype=np.float64)
    hip_vec = np.asarray(points["right_hip"], dtype=np.float64) - \
        np.asarray(points["left_hip"], dtype=np.float64)

    n1 = float(np.linalg.norm(shoulder_vec))
    n2 = float(np.linalg.norm(hip_vec))
    if n1 < EPS or n2 < EPS:
        return AngleSample(float("nan"), AngleStatus.DEGENERATE, vis, float("nan"))

    cos_raw = float(np.dot(shoulder_vec, hip_vec) / (n1 * n2))
    saturated = abs(cos_raw) >= 1.0 - SATURATION_EPS
    angle = float(np.degrees(np.arccos(np.clip(cos_raw, -1.0, 1.0))))

    if saturated:
        return AngleSample(angle, AngleStatus.SATURATED, vis, cos_raw)

    lo, hi = ANATOMICAL_RANGE.get("trunk", (-np.inf, np.inf))
    if not (lo <= angle <= hi):
        return AngleSample(angle, AngleStatus.OUT_OF_RANGE, vis, cos_raw)

    return AngleSample(angle, AngleStatus.OK, vis, cos_raw)

def build_chains(side: str = "right") -> dict[str, tuple[str, str, str]]:
    """The three joints the reference trajectory is defined over (README 3.3)."""
    return {
        "elbow": (f"{side}_shoulder", f"{side}_elbow", f"{side}_wrist"),
        "knee": (f"{side}_hip", f"{side}_knee", f"{side}_ankle"),
        "shoulder": (f"{side}_elbow", f"{side}_shoulder", f"{side}_hip"),
    }


def compute_series(
    frames: list[dict],
    side: str = "right",
    points_key: str = "world",
    visibility_key: str = "visibility",
    visibility_floor: float = DEFAULT_VISIBILITY_FLOOR,
) -> dict[str, list[AngleSample]]:
    chains = build_chains(side)
    out: dict[str, list[AngleSample]] = {name: [] for name in chains}
    out["trunk"] = []
    kind_of = {"elbow": "elbow", "knee": "knee", "shoulder": "shoulder"}

    for frame in frames:
        pts = (frame or {}).get(points_key)
        vis = (frame or {}).get(visibility_key)
        for name, chain in chains.items():
            out[name].append(
                compute_angle(pts, vis, chain, kind_of[name], visibility_floor)
            )
        out["trunk"].append(
            compute_trunk_rotation(pts, vis, visibility_floor)
        )
    return out


def summarise(series: dict[str, list[AngleSample]]) -> dict[str, dict]:
    """
    Per-joint quality report. Feeds Layer 1 of the feedback report and is the
    gate for promoting a clip to Phase 3: if usable_rate is low, the clip is
    not fit for DTW.
    """
    report: dict[str, dict] = {}
    for name, samples in series.items():
        total = len(samples)
        values = np.array(
            [s.value if s.usable else np.nan for s in samples], dtype=np.float64
        )
        finite = values[~np.isnan(values)]
        counts = {st.value: 0 for st in AngleStatus}
        for s in samples:
            counts[s.status.value] += 1
        denom = total or 1
        report[name] = {
            "frames": total,
            "usable": int(finite.size),
            "usable_rate": float(finite.size / denom),
            # The two rates that decide whether the clip is fit for DTW.
            # High saturation means collinear geometry, i.e. the angle is an
            # artefact. High out-of-range means anatomically impossible values
            # reached the series.
            "saturated_rate": counts[AngleStatus.SATURATED.value] / denom,
            "out_of_range_rate": counts[AngleStatus.OUT_OF_RANGE.value] / denom,
            "low_visibility_rate": counts[AngleStatus.LOW_VISIBILITY.value] / denom,
            "min": float(np.min(finite)) if finite.size else None,
            "median": float(np.median(finite)) if finite.size else None,
            "max": float(np.max(finite)) if finite.size else None,
            "status_counts": counts,
        }
    return report


# Thresholds for promoting a clip to Phase 3. Provisional: they encode a guess
# about what real footage looks like and must be re-checked against the first
# genuine forehand clip before being trusted.
PHASE3_GATE = {
    "min_usable_rate": 0.85,
    "max_saturated_rate": 0.05,
    "max_out_of_range_rate": 0.02,
}


def gate_for_phase3(report: dict[str, dict]) -> tuple[bool, list[str]]:
    """Return (passed, reasons). A clip that fails should not feed DTW."""
    reasons: list[str] = []
    for name, r in report.items():
        if r["usable_rate"] < PHASE3_GATE["min_usable_rate"]:
            reasons.append(f"{name}: usable_rate {r['usable_rate']:.2f} too low")
        if r["saturated_rate"] > PHASE3_GATE["max_saturated_rate"]:
            reasons.append(
                f"{name}: saturated_rate {r['saturated_rate']:.2f} - collinear geometry"
            )
        if r["out_of_range_rate"] > PHASE3_GATE["max_out_of_range_rate"]:
            reasons.append(
                f"{name}: out_of_range_rate {r['out_of_range_rate']:.2f} - "
                "anatomically impossible values"
            )
    return (not reasons), reasons