"""
State estimation module: raw per-frame joint measurements -> smoothed
trajectories.

Runs one independent constant-velocity Kalman filter per (joint, axis) pair —
18 filters total: the six TRACKED_JOINTS in config.py, each with an x, y and z
filter. README section 3.1 originally specified 12 (6 joints x, y); DEVLOG
Day 7 revised this to 18 when angle computation (and therefore the state being
filtered) moved from the 2D projection to pose_world_landmarks.

STATE MODEL
-----------
Per axis: state = [position, velocity]^T, constant-velocity transition.
Noise is declared in physical units in config.py and built from dt at
runtime (see KALMAN_ACCEL_STD_M_S2 / KALMAN_MEASUREMENT_STD_M there):

    F = [[1, dt], [0, 1]]
    G = [[dt**2 / 2], [dt]]
    Q = G @ G.T * KALMAN_ACCEL_STD_M_S2**2
    R = [[KALMAN_MEASUREMENT_STD_M[axis]**2]]

dt is taken as 1/fps, constant across the clip, per config.py's documented
convention — not re-derived per frame from timestamp_ms, which would differ
from 1/fps only by integer-rounding noise.

TRUST CRITERION — which frames get an update step
---------------------------------------------------
A frame is a genuine observation for a joint only if it is detected, NOT
flagged interpolated by analyzer.interpolate_missing, and that joint's own
visibility is >= VISIBILITY_GATE. Every other frame (undetected, low
visibility, or a linearly-interpolated fill) gets predict-only: the filter
propagates its current position/velocity estimate forward with no correction.

This deliberately does NOT reuse analyzer.py's linear interpolation, unlike
the Day 9 fix to compute_wrist_speed (which does trust interpolated frames).
The two consumers have different needs: the wrist-speed signal just needs a
plausible position to difference, and a straight line between two real
observations is adequate for a gap of at most MAX_INTERPOLATION_GAP_SECONDS.
The Kalman filter can do better — a constant-velocity predict step
extrapolates using the joint's own estimated velocity, which is a strictly
better model of motion through a short gap than connecting two endpoints with
a straight line, and producing exactly that estimate is what a Kalman filter
is for. Treating an interpolated frame as a real observation here would let a
synthetic, already-approximated coordinate re-enter the filter as if it were
sensor data — a milder version of the same mistake design gap 2 (DEVLOG
Day 8-9) closed for the speed signal.

A joint with no observation yet (leading frames before its first trusted
detection) has no state to predict from and is reported as None.
"""

from typing import Dict, List, Optional, Tuple

import numpy as np

from config import (
    KALMAN_ACCEL_STD_FAST_M_S2,
    KALMAN_ACCEL_STD_M_S2,
    KALMAN_ACCEL_STD_QUIET_M_S2,
    KALMAN_ADAPTIVE_ACCEL,
    KALMAN_ADAPTIVE_FLOOR_PERCENTILE,
    KALMAN_ADAPTIVE_REFERENCE_PERCENTILE,
    KALMAN_INITIAL_COVARIANCE,
    KALMAN_MEASUREMENT_STD_M,
    LANDMARK_INDICES,
    TRACKED_JOINTS,
    VISIBILITY_GATE,
)

AXES = ("x", "y", "z")


class _AxisFilter:
    """Constant-velocity Kalman filter for one (joint, axis) pair."""

    def __init__(self, measurement_std_m: float, accel_std_m_s2: float):
        self._R = np.array([[measurement_std_m ** 2]])
        self._accel_std = accel_std_m_s2
        self._H = np.array([[1.0, 0.0]])
        self.x: Optional[np.ndarray] = None  # [[pos], [vel]]
        self.P: Optional[np.ndarray] = None

    @property
    def initialised(self) -> bool:
        return self.x is not None

    def initialise(self, position: float) -> None:
        """First observation: seed position, assume zero initial velocity."""
        self.x = np.array([[position], [0.0]])
        self.P = np.diag(KALMAN_INITIAL_COVARIANCE).astype(float)

    def predict(self, dt: float, accel_std_m_s2: Optional[float] = None) -> None:
        """
        Propagate one step. accel_std_m_s2 overrides the constructor value for
        THIS step only, which is what makes a per-frame process-noise schedule
        possible; omitting it reproduces the fixed-Q behaviour exactly.
        """
        if not self.initialised:
            return
        accel = self._accel_std if accel_std_m_s2 is None else accel_std_m_s2
        F = np.array([[1.0, dt], [0.0, 1.0]])
        G = np.array([[dt ** 2 / 2], [dt]])
        Q = (G @ G.T) * accel ** 2
        self.x = F @ self.x
        self.P = F @ self.P @ F.T + Q

    def update(self, measurement: float) -> None:
        if not self.initialised:
            # First-ever trusted observation for this axis: seed directly
            # rather than running a Kalman update against an undefined prior.
            self.initialise(measurement)
            return
        z = np.array([[measurement]])
        y = z - self._H @ self.x
        S = self._H @ self.P @ self._H.T + self._R
        K = self.P @ self._H.T @ np.linalg.inv(S)
        self.x = self.x + K @ y
        self.P = (np.eye(2) - K @ self._H) @ self.P

    @property
    def position(self) -> Optional[float]:
        return float(self.x[0, 0]) if self.initialised else None


def _accel_schedule(
    frames: List[dict], fps: float, joint: str, reference_speed: float
) -> Optional[np.ndarray]:
    """
    Per-frame process-noise std for one joint, in m/s^2, or None if unusable.

    WHY A SCHEDULE AT ALL
    ---------------------
    A single KALMAN_ACCEL_STD_M_S2 has to serve two regimes that this footage
    contains in roughly a 3:1 ratio. About 75% of a clip is the player standing
    between strokes, where the constant-velocity model is nearly exact and a
    small process noise is right. The contact instant is the opposite: wrist
    acceleration is at its maximum and the model is violated hardest, so the
    same small value makes the filter distrust exactly the measurements that
    carry the stroke.

    Measured, not assumed. The accel_std sweep in kalman_diagnostics.ipynb
    (part D) found no interior optimum on either clip — quiet-frame angle
    jitter and contact disturbance simply trade against each other along the
    whole range, with no elbow anywhere. That is the signature of one constant
    being asked to do two jobs, and it is why the fix here is a schedule rather
    than a better number.

    NORMALISATION, AND WHY IT IS GLOBAL
    -----------------------------------
    Speed comes from analyzer.compute_wrist_speed, called per joint. Reusing it
    rather than differencing coordinates here is deliberate: it already applies
    the visibility gate that Day 8's design gap 2 closed, and the
    SEGMENT_SMOOTH_SECONDS moving average. An unsmoothed speed signal would let
    per-frame noise drive Q, which is the same noise-differentiation problem in
    a new place.

    Every joint is divided by ONE reference speed, taken from the wrist, rather
    than by its own. Normalising each joint against itself would hand the full
    accel range to the hip the moment it exceeded its own quiet baseline, even
    though the hip barely moves in absolute terms — and process noise should
    track absolute acceleration, not how unusual a joint's motion is for that
    joint. With a shared reference a slow joint stays near the floor for the
    whole clip, which is the intended behaviour.

    The reference is a high PERCENTILE, not the maximum. A single dropout frame
    can produce a speed spike several times the real peak — IMG_7701 showed
    13.03 against genuine peaks around 5 — and dividing by that would flatten
    the schedule for the entire clip.

    THE JOINT'S OWN QUIET BASELINE IS SUBTRACTED FIRST, and this is not a
    refinement — without it the scheme does not work at all. A perfectly
    stationary joint still shows a nonzero measured speed, because landmark
    noise differenced frame to frame is motion as far as the arithmetic is
    concerned. Dividing that raw speed by a shared reference handed the hip a
    mean accel of 152 against the wrist's 159 on synthetic frames, i.e. every
    joint sat near the ceiling for the whole clip and the schedule did nothing
    a larger constant would not have done. Subtracting a low percentile of the
    joint's OWN speed calibrates out its noise-only floor, so a joint that
    never really moves stays near KALMAN_ACCEL_STD_QUIET_M_S2.

    Note what is per-joint and what is shared: the floor is per-joint because
    noise level is a property of that landmark, while the ceiling stays global
    for the reason above. A joint is measured against its own noise and against
    everyone's motion.

    PROXY, NOT DERIVATION. Process noise should scale with unmodelled
    ACCELERATION; this scales with SPEED. They coincide well enough during a
    stroke, where a joint is fast and turning at the same time, but the mapping
    is a linear interpolation chosen for being monotone and bounded, not
    something derived from the dynamics. Treat the shape as tunable and the
    endpoints as the part with evidence behind them.
    """
    try:
        import analyzer  # local: analyzer does not import this module
    except ImportError:
        return None

    speed = analyzer.compute_wrist_speed(frames, fps, joint=joint)
    if speed.size != len(frames) or reference_speed <= 0:
        return None

    finite = speed[np.isfinite(speed)]
    if finite.size == 0:
        return None
    quiet = float(np.percentile(finite, KALMAN_ADAPTIVE_FLOOR_PERCENTILE))

    span = reference_speed - quiet
    if span <= 0:
        # This joint's own baseline is at or above the clip's reference speed,
        # so there is no headroom to scale within. Fixed Q is the honest
        # answer; a fabricated schedule here would be noise shaped like signal.
        return None

    normalised = np.clip((speed - quiet) / span, 0.0, 1.0)
    return (
        KALMAN_ACCEL_STD_QUIET_M_S2
        + (KALMAN_ACCEL_STD_FAST_M_S2 - KALMAN_ACCEL_STD_QUIET_M_S2) * normalised
    )


def _reference_speed(frames: List[dict], fps: float) -> float:
    """
    The one speed every joint's schedule is normalised against.

    Wrist, because it is the fastest joint in a forehand and therefore sets the
    scale the others should be judged on. Percentile rather than max for the
    dropout reason in _accel_schedule.
    """
    try:
        import analyzer
    except ImportError:
        return 0.0
    speed = analyzer.compute_wrist_speed(frames, fps, joint="right_wrist")
    finite = speed[np.isfinite(speed)]
    if finite.size == 0:
        return 0.0
    return float(np.percentile(finite, KALMAN_ADAPTIVE_REFERENCE_PERCENTILE))


def _is_observation(frame: dict, landmark_idx: int) -> bool:
    """
    True if `frame` is a genuine, trustworthy measurement for this landmark.

    See the module docstring: interpolated fills are deliberately excluded
    here, unlike in analyzer.compute_wrist_speed.
    """
    if not frame["detected"] or frame["interpolated"]:
        return False
    if frame["world"] is None or frame["visibility"] is None:
        return False
    return float(frame["visibility"][landmark_idx]) >= VISIBILITY_GATE


def filter_trajectories(
    frames: List[dict], fps: float, adaptive: Optional[bool] = None
) -> Tuple[List[dict], Dict[str, float]]:
    """
    Run the 18-filter Kalman bank over a perception frame list.

    Args:
        frames: output of analyzer.interpolate_missing — each frame carries
            "world" (33, 3) and "visibility" (33,) or None.
        fps: clip frame rate. dt = 1/fps for every predict step.
        adaptive: whether to use the speed-scaled process noise described in
            _accel_schedule. None (default) reads KALMAN_ADAPTIVE_ACCEL from
            config; pass True or False to force one, which is what lets a
            caller A/B the two on identical frames without editing config.
            When False the behaviour is bit-for-bit the fixed-Q original.

    Returns:
        filtered_frames: a NEW list (input not mutated); each frame dict gains
            "world_filtered": {joint_name: np.ndarray([x, y, z])} for every
            joint in TRACKED_JOINTS, or {joint_name: None} for a joint that
            has not yet received its first trusted observation (only possible
            on leading frames).
        rmse: {joint_name: float} — distance in metres between the raw and
            filtered position, over frames that were genuine observations for
            that joint.

            NAME IS WRONG AND KEPT ONLY FOR COMPATIBILITY. This measures how
            far the filter MOVED each joint, not how much error it removed: it
            rises monotonically with smoothing, so "RMSE went down" and "the
            estimate improved" are close to opposite claims. README section 7
            calls the milestone "RMSE reduction", which under this definition
            rewards doing less. Read it as adjustment magnitude.
    """
    if adaptive is None:
        adaptive = KALMAN_ADAPTIVE_ACCEL

    dt = 1.0 / fps if fps else 1.0
    n = len(frames)
    out = [dict(f) for f in frames]
    for f in out:
        f["world_filtered"] = {}

    sq_error_sum = {j: 0.0 for j in TRACKED_JOINTS}
    sq_error_count = {j: 0 for j in TRACKED_JOINTS}

    reference = _reference_speed(frames, fps) if adaptive else 0.0

    for joint in TRACKED_JOINTS:
        idx = LANDMARK_INDICES[joint]
        axis_filters = {
            axis: _AxisFilter(KALMAN_MEASUREMENT_STD_M[axis], KALMAN_ACCEL_STD_M_S2)
            for axis in AXES
        }

        # None here means fixed Q: _AxisFilter.predict falls back to the value
        # it was constructed with, so a failed schedule degrades to the old
        # behaviour rather than to something silently half-adaptive.
        schedule = (
            _accel_schedule(frames, fps, joint, reference) if adaptive else None
        )

        for i in range(n):
            frame = frames[i]
            is_obs = _is_observation(frame, idx)
            accel_i = None if schedule is None else float(schedule[i])

            for a, axis in enumerate(AXES):
                kf = axis_filters[axis]
                if kf.initialised:
                    kf.predict(dt, accel_i)
                if is_obs:
                    kf.update(float(frame["world"][idx][a]))

            if all(axis_filters[axis].initialised for axis in AXES):
                filtered_pos = np.array(
                    [axis_filters[axis].position for axis in AXES]
                )
                out[i]["world_filtered"][joint] = filtered_pos

                if is_obs:
                    raw_pos = frame["world"][idx]
                    sq_error_sum[joint] += float(
                        np.sum((filtered_pos - raw_pos) ** 2)
                    )
                    sq_error_count[joint] += 1
            else:
                out[i]["world_filtered"][joint] = None

    rmse = {
        joint: (
            float(np.sqrt(sq_error_sum[joint] / sq_error_count[joint]))
            if sq_error_count[joint]
            else float("nan")
        )
        for joint in TRACKED_JOINTS
    }

    return out, rmse

def swing_rmse(filtered_frames: List[dict], start: int, end: int) -> Dict[str, float]:
    """
    Per-joint RMSE (metres) between raw and filtered position, restricted to
    frames[start:end+1] and to frames that were genuine observations for that
    joint — the same _is_observation criterion filter_trajectories itself
    uses. filter_trajectories reports RMSE for the whole clip; this re-scores
    a slice of its already-computed output for a single swing, since
    models.Swing.state_estimation is defined per swing, not per clip.

    filtered_frames must already carry "world_filtered" — i.e. be the output
    of filter_trajectories. This function does not run the filter itself.
    """
    sq_error_sum = {j: 0.0 for j in TRACKED_JOINTS}
    sq_error_count = {j: 0 for j in TRACKED_JOINTS}

    for frame in filtered_frames[start:end + 1]:
        for joint in TRACKED_JOINTS:
            idx = LANDMARK_INDICES[joint]
            if not _is_observation(frame, idx):
                continue
            filtered_pos = (frame.get("world_filtered") or {}).get(joint)
            if filtered_pos is None:
                continue
            raw_pos = frame["world"][idx]
            sq_error_sum[joint] += float(
                np.sum((np.asarray(filtered_pos) - raw_pos) ** 2)
            )
            sq_error_count[joint] += 1

    return {
        joint: (
            float(np.sqrt(sq_error_sum[joint] / sq_error_count[joint]))
            if sq_error_count[joint]
            else float("nan")
        )
        for joint in TRACKED_JOINTS
    }

# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    import analyzer

    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    args = ap.parse_args()

    frames, meta = analyzer.extract_landmarks(args.video)
    frames = analyzer.interpolate_missing(frames, meta["fps"])

    filtered, rmse = filter_trajectories(frames, meta["fps"])

    print(f"Frames    : {meta['frame_count']}")
    print(f"FPS       : {meta['fps']:.2f}")
    print()
    print(f"{'joint':16s} {'rmse_m':>8s}")
    for joint in TRACKED_JOINTS:
        print(f"{joint:16s} {rmse[joint]:8.4f}")