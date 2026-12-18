"""
Control module: DTW deviation -> constrained-optimal correction targets.

Implements SwingMPC per README section 3.4: a receding-horizon MPC solved
with scipy SLSQP over a linearised error-decay model. Only the FIRST step of
the optimal sequence is ever published as the recommendation (receding
horizon), re-solved from scratch at the next call.

STATE VECTOR
------------
Built from config.MPC_STATE_JOINTS, in that order, never a hardcoded
[elbow, knee, trunk] list. Day 8 (DEVLOG) replaced README's original
positional MPC_Q_WEIGHTS list with a dict keyed by joint name specifically
because a silent reordering elsewhere (e.g. in angles.py) would otherwise
swap weights with no error. Building Q, and every vector passed to solve(),
from MPC_STATE_JOINTS at call time preserves that guarantee here.

LINEARISATION AND UNITS  (DEVLOG design gap 10 — closed here)
-------------------------------------------------------------
A = I, B = -I.  The error dynamics model assumes a deviation decays linearly
under correction, and `u` is therefore a correction in DEGREES: applying u
changes the deviation by exactly u.

This is a CHANGE from the previous B = -I * dt, and the reason is the report
contract. Under B = -I * dt the model was e_{k+1} = e_k - dt * u, which makes
`u` a RATE (deg per frame), while pipeline.py published it straight into
`recommended_correction` and README section 5 specifies a plain angle
(`{"target": 145, "current": 118, "delta": 27}`). The two disagreed by a
factor of fps, and the published number moved with the camera frame rate for
an unchanged physical situation:

    OLD (B = -I*dt), same 3 deg deviation, elbow:
        fps  30   u = 10.95 deg     u*dt = 0.365 deg
        fps  60   u =  7.68 deg     u*dt = 0.128 deg
        fps 120   u =  4.31 deg     u*dt = 0.036 deg

Removing dt from B also makes the horizon explicitly dimensionless, which is
what config.py's own note about MPC_HORIZON already assumed: in v1 the output
is a post-hoc training recommendation, not a per-frame command, so a horizon
step is a step of the correction plan and not a video frame. Carrying dt in B
contradicted that note.

Two consequences worth knowing before quoting any number:

  * The saturation threshold moves from 5.86 deg to ~27.7 deg of deviation
    (DEVLOG design gap 9). Below it the recommendation carries a meaningful
    magnitude; above it the first action pins at MPC_MAX_CORRECTION_DEG and
    only its SIGN is informative. `solve_plan()` reports this per joint as
    `saturated` rather than leaving the caller to infer it from the value.
  * Cost weights still ORDER the joints correctly (elbow > knee > trunk at
    equal error), but the magnitudes are much closer together than under the
    old model, because control is cheap relative to state cost once dt is
    gone. Q is a priority signal here, not a strong magnitude scaler.

Set dt_in_dynamics=True to reproduce the old behaviour exactly, for
comparison against results recorded before this change.

RATE CONSTRAINT
----------------
README's formal problem statement includes |du_k| <= MPC_MAX_RATE_DEG, but
its own sample code in section 3.4 never implements it. It is a genuine SLSQP
inequality constraint here, written as the two one-sided linear conditions

    MPC_MAX_RATE_DEG - du >= 0     and     MPC_MAX_RATE_DEG + du >= 0

rather than as MPC_MAX_RATE_DEG - |du| >= 0. Both describe the same feasible
set, but |du| is non-differentiable at du = 0 and the solver is started from
u0 = zeros, which is exactly that kink — SLSQP estimates gradients by finite
differences, so the constraint Jacobian is evaluated at the one point where
it does not exist. The linear form has a constant Jacobian everywhere.

Under the old B = -I * dt this constraint never bound (max |du| reached only
2.9 of an allowed 5.0), so it was inert. Under B = -I it is active, and it is
what shapes the ramp for large deviations.

SCOPE
------
SwingMPC plus a standalone rollout (see rollout_demo() and the CLI at the
bottom). swing_analysis.plan_corrections consumes solve_plan().
"""

from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy.optimize import minimize

from config import (
    MPC_HORIZON,
    MPC_MAX_CORRECTION_DEG,
    MPC_MAX_RATE_DEG,
    MPC_Q_WEIGHTS,
    MPC_R_WEIGHT,
    MPC_STATE_JOINTS,
)


# Tolerance for calling a control action "at the bound". Absolute, in degrees:
# SLSQP lands on an active bound to solver precision, not exactly.
_BOUND_TOLERANCE_DEG = 1e-4


class SwingMPC:
    """
    MPC controller for generating swing correction target sequences.

    Architecture mirrors an autonomous driving lateral controller (README
    section 1): joint angle deviation is the tracking error, and the
    correction target is the control input.
    """

    def __init__(
        self,
        horizon: int = MPC_HORIZON,
        dt: float = 1.0 / 30,
        joints: Tuple[str, ...] = MPC_STATE_JOINTS,
        dt_in_dynamics: bool = False,
    ):
        """
        dt: retained for the dt_in_dynamics=True comparison path and for
            callers that still pass the clip fps. It does NOT affect the
            default dynamics — see the module docstring on units.
        dt_in_dynamics: reproduce the pre-design-gap-10 model (B = -I * dt,
            output is a rate). Off by default.
        """
        self.N = horizon
        self.dt = dt
        self.joints = tuple(joints)
        self.n = len(self.joints)
        self.dt_in_dynamics = dt_in_dynamics

        # Diagonal, built from the config dict in `joints` order — never a
        # bare positional list. See module docstring.
        self.Q = np.diag([MPC_Q_WEIGHTS[j] for j in self.joints])
        self.R = np.eye(self.n) * MPC_R_WEIGHT

    # ----------------------------------------------------------------------
    # Core solve
    # ----------------------------------------------------------------------

    def _default_B(self, step_dt: float) -> np.ndarray:
        scale = step_dt if self.dt_in_dynamics else 1.0
        return -np.eye(self.n) * scale

    def solve_sequence(
        self,
        current_error,
        A: Optional[np.ndarray] = None,
        B: Optional[np.ndarray] = None,
        dt: Optional[float] = None,
    ) -> Tuple[np.ndarray, object]:
        """
        Solve the constrained finite-horizon optimisation and return the WHOLE
        optimal sequence, shape (N, n), together with the raw scipy result.

        Only the first row is ever published as a recommendation; the rest is
        what makes `predicted_improvement` computable, so it is returned
        rather than discarded inside solve().

        current_error: (n,) deviation vector, one entry per joint in
            self.joints, in DEGREES, ordered to match self.joints.
        A, B: linearised system matrices. Default A = I, B = -I — passing
            them explicitly is what a future data-driven A/B (README
            section 10, v2 system identification) would use.
        dt: only meaningful when dt_in_dynamics=True.
        """
        current_error = np.asarray(current_error, dtype=float).reshape(self.n)
        if not np.all(np.isfinite(current_error)):
            raise ValueError(
                f"current_error contains non-finite values: {current_error}. "
                "A NaN here would be carried silently through the solver into "
                "a published correction."
            )

        step_dt = dt if dt is not None else self.dt
        if A is None:
            A = np.eye(self.n)
        if B is None:
            B = self._default_B(step_dt)

        def cost(u_flat):
            u_seq = u_flat.reshape(self.N, self.n)
            e = current_error.copy()
            total = 0.0
            for k in range(self.N):
                total += e @ self.Q @ e + u_seq[k] @ self.R @ u_seq[k]
                e = A @ e + B @ u_seq[k]
            return total

        u0 = np.zeros(self.N * self.n)
        bounds = [(-MPC_MAX_CORRECTION_DEG, MPC_MAX_CORRECTION_DEG)] * (
            self.N * self.n
        )

        constraints = []
        if MPC_MAX_RATE_DEG is not None and self.N > 1:
            def rate_upper(u_flat):
                d = np.diff(u_flat.reshape(self.N, self.n), axis=0)
                return (MPC_MAX_RATE_DEG - d).ravel()

            def rate_lower(u_flat):
                d = np.diff(u_flat.reshape(self.N, self.n), axis=0)
                return (MPC_MAX_RATE_DEG + d).ravel()

            constraints.append({"type": "ineq", "fun": rate_upper})
            constraints.append({"type": "ineq", "fun": rate_lower})

        result = minimize(
            cost, u0, method="SLSQP", bounds=bounds, constraints=constraints
        )
        return result.x.reshape(self.N, self.n), result

    def solve(
        self,
        current_error,
        A: Optional[np.ndarray] = None,
        B: Optional[np.ndarray] = None,
        dt: Optional[float] = None,
    ) -> np.ndarray:
        """First step of the optimal sequence (receding horizon)."""
        sequence, _ = self.solve_sequence(current_error, A=A, B=B, dt=dt)
        return sequence[0]

    def solve_dict(
        self, current_error: Dict[str, float], dt: Optional[float] = None
    ) -> Dict[str, float]:
        """Convenience wrapper: dict in, dict out, ordered by self.joints."""
        vec = np.array([current_error[j] for j in self.joints])
        correction = self.solve(vec, dt=dt)
        return {j: float(correction[i]) for i, j in enumerate(self.joints)}

    # ----------------------------------------------------------------------
    # Reporting
    # ----------------------------------------------------------------------

    def solve_plan(
        self, current_error: Dict[str, float], dt: Optional[float] = None
    ) -> Dict:
        """
        Everything the report layer needs from one solve.

        Returns a dict with:
          correction         {joint: first-step correction, degrees}
          saturated          {joint: bool} — True means the action is pinned
                             at MPC_MAX_CORRECTION_DEG and only its SIGN is
                             informative (DEVLOG design gap 9)
          sequence           list of {joint: u} over the whole horizon
          predicted_error    list of {joint: e} over horizon+1 steps, the
                             model's own rollout under the returned plan
          residual           {joint: deviation remaining at the horizon end}
          solver_ok          bool, from scipy's own convergence flag
          solver_message     scipy's message, kept when solver_ok is False
          model              "angle" (B = -I) or "rate" (B = -I*dt)

        `solver_ok` is reported rather than raising, and rather than silently
        falling back to u = 0. A zero fallback would publish "no correction
        needed", which is a wrong-but-plausible number and precisely the
        failure mode this project has had to close repeatedly (a missing
        value that looks like a legitimate one). Surfacing the flag lets the
        caller decide, and makes a non-converged solve visible in the stored
        result instead of indistinguishable from a good one.
        """
        missing = [j for j in self.joints if j not in current_error]
        if missing:
            raise KeyError(
                f"current_error is missing joints {missing}; "
                f"expected all of {list(self.joints)}"
            )

        e0 = np.array([float(current_error[j]) for j in self.joints])
        sequence, result = self.solve_sequence(e0, dt=dt)

        step_dt = dt if dt is not None else self.dt
        B = self._default_B(step_dt)

        errors = [e0.copy()]
        e = e0.copy()
        for k in range(self.N):
            e = e + B @ sequence[k]
            errors.append(e.copy())

        def as_dict(vec):
            return {j: float(vec[i]) for i, j in enumerate(self.joints)}

        limit = MPC_MAX_CORRECTION_DEG - _BOUND_TOLERANCE_DEG
        return {
            "correction": as_dict(sequence[0]),
            "saturated": {
                j: bool(abs(sequence[0][i]) >= limit)
                for i, j in enumerate(self.joints)
            },
            "sequence": [as_dict(row) for row in sequence],
            "predicted_error": [as_dict(vec) for vec in errors],
            "residual": as_dict(errors[-1]),
            "solver_ok": bool(result.success),
            "solver_message": None if result.success else str(result.message),
            "model": "rate" if self.dt_in_dynamics else "angle",
        }


# --------------------------------------------------------------------------
# Standalone validation
#
# README section 7's Day 18 milestone is "notebook shows simulation
# convergence curve". Note the wording is aspirational: under the OLD
# B = -I*dt model the large-error trace was a saturation ramp, not a
# convergence curve, because every joint sat pinned at the bound (DEVLOG
# Day 11). Under B = -I the horizon removes the deviation completely, so the
# rollout below distinguishes the two cases explicitly rather than declaring
# success whenever the norm merely decreased.
# --------------------------------------------------------------------------


# Roughly the scale of a real contact-phase deviation, measured on IMG_7718
# swing 1 against the self-reference. Only used to give the CLI something to
# run; a joint in MPC_STATE_JOINTS but absent here falls back to
# _DEMO_FALLBACK_DEG rather than raising, so adding a joint to the state vector
# never breaks the demo.
_DEMO_ERROR_DEG = {
    "elbow": 13.0,
    "shoulder": 15.0,
    "knee": -3.5,
    "trunk": 3.5,
}
_DEMO_FALLBACK_DEG = 5.0


def default_demo_error(joints: Tuple[str, ...] = MPC_STATE_JOINTS) -> Dict[str, float]:
    """A plausible starting deviation for whatever the state vector currently is."""
    return {j: _DEMO_ERROR_DEG.get(j, _DEMO_FALLBACK_DEG) for j in joints}


def rollout_demo(
    initial_error: Optional[Dict[str, float]] = None,
    steps: int = 20,
    dt: float = 1.0 / 60,
    dt_in_dynamics: bool = False,
) -> List[Dict]:
    """
    Simulate receding-horizon correction: at each step solve, apply only the
    first action under the same model the solver used, and record the result.

    Returns a list of per-step dicts: step, error, norm, action, saturated.
    """
    mpc = SwingMPC(dt=dt, dt_in_dynamics=dt_in_dynamics)
    if initial_error is None:
        initial_error = default_demo_error(mpc.joints)

    # Built from mpc.joints, never from a hardcoded joint list: a literal
    # {"elbow", "knee", "trunk"} here is exactly the desynchronisation that
    # keying MPC_Q_WEIGHTS by name was meant to rule out, and it raised a bare
    # KeyError deep in a list comprehension the first time a joint was added.
    missing = [j for j in mpc.joints if j not in initial_error]
    if missing:
        raise KeyError(
            f"initial_error is missing {missing}; MPC_STATE_JOINTS is "
            f"{list(mpc.joints)}"
        )

    B = mpc._default_B(dt)
    e = np.array([initial_error[j] for j in mpc.joints])

    history = []
    for step in range(steps):
        plan = mpc.solve_plan(
            {j: float(e[i]) for i, j in enumerate(mpc.joints)}, dt=dt
        )
        u = np.array([plan["correction"][j] for j in mpc.joints])
        history.append({
            "step": step,
            "error": {j: float(e[i]) for i, j in enumerate(mpc.joints)},
            "norm": float(np.linalg.norm(e)),
            "action": dict(plan["correction"]),
            "saturated": dict(plan["saturated"]),
            "solver_ok": plan["solver_ok"],
        })
        e = e + B @ u

    history.append({
        "step": steps,
        "error": {j: float(e[i]) for i, j in enumerate(mpc.joints)},
        "norm": float(np.linalg.norm(e)),
        "action": None,
        "saturated": None,
        "solver_ok": True,
    })
    return history


def saturation_threshold(
    joint: str = "elbow",
    dt: float = 1.0 / 60,
    dt_in_dynamics: bool = False,
    lo: float = 0.05,
    hi: float = 90.0,
    iterations: int = 20,
) -> float:
    """
    Bisect the deviation at which this joint's first action pins at the bound.

    Above the returned value the published magnitude carries no information
    (DEVLOG design gap 9), so the report should present direction only. Kept
    in code rather than in a notebook because it depends on MPC_Q_WEIGHTS,
    MPC_R_WEIGHT, MPC_HORIZON and the bounds — it must be recomputed whenever
    any of those change, and a number living only in a notebook will not be.
    """
    mpc = SwingMPC(dt=dt, dt_in_dynamics=dt_in_dynamics)
    if joint not in mpc.joints:
        raise KeyError(f"{joint!r} not in MPC_STATE_JOINTS {list(mpc.joints)}")

    def pinned(magnitude: float) -> bool:
        error = {j: 0.0 for j in mpc.joints}
        error[joint] = magnitude
        return mpc.solve_plan(error, dt=dt)["saturated"][joint]

    if not pinned(hi):
        return float("inf")  # never saturates in the searched range
    for _ in range(iterations):
        mid = (lo + hi) / 2.0
        if pinned(mid):
            hi = mid
        else:
            lo = mid
    return hi


# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="SwingMPC standalone check")
    # One repeatable --error rather than a flag per joint: a flag per joint has
    # to be edited every time MPC_STATE_JOINTS changes, and forgetting to is
    # what broke this CLI when shoulder was added.
    ap.add_argument(
        "--error",
        action="append",
        metavar="JOINT=DEG",
        help="starting deviation for one joint, e.g. --error elbow=13 "
             "(repeatable; unspecified joints use the built-in demo values)",
    )
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument(
        "--rate-model",
        action="store_true",
        help="reproduce the pre-design-gap-10 B = -I*dt model for comparison",
    )
    args = ap.parse_args()

    dt = 1.0 / args.fps
    initial = default_demo_error(MPC_STATE_JOINTS)
    for item in args.error or []:
        if "=" not in item:
            ap.error(f"--error expects JOINT=DEG, got {item!r}")
        joint, _, value = item.partition("=")
        joint = joint.strip()
        if joint not in initial:
            ap.error(f"{joint!r} is not in MPC_STATE_JOINTS {list(MPC_STATE_JOINTS)}")
        initial[joint] = float(value)

    mpc = SwingMPC(dt=dt, dt_in_dynamics=args.rate_model)
    print(f"model        : {'rate (B=-I*dt)' if args.rate_model else 'angle (B=-I)'}")
    print(f"state joints : {mpc.joints}")
    print(f"Q weights    : {MPC_Q_WEIGHTS}")
    print(f"bounds       : |u| <= {MPC_MAX_CORRECTION_DEG} deg, "
          f"|du| <= {MPC_MAX_RATE_DEG} deg/step")
    print(f"horizon      : {mpc.N} steps"
          + (f"   dt: {dt:.5f} s" if args.rate_model else "   (dimensionless)"))

    print("\nsaturation thresholds (magnitude meaningless above these):")
    for joint in mpc.joints:
        threshold = saturation_threshold(
            joint, dt=dt, dt_in_dynamics=args.rate_model
        )
        print(f"  {joint:<8} {threshold:7.2f} deg")

    history = rollout_demo(
        initial, steps=args.steps, dt=dt, dt_in_dynamics=args.rate_model
    )

    header = f"{'step':>4s} {'norm':>8s}  " + "  ".join(
        f"{j:>7s}" for j in mpc.joints
    )
    print("\n" + header)
    for h in history:
        row = "  ".join(f"{h['error'][j]:7.2f}" for j in mpc.joints)
        pin = ""
        if h["saturated"] and any(h["saturated"].values()):
            pin = "  <- " + ",".join(
                j for j in mpc.joints if h["saturated"][j]
            ) + " at bound"
        print(f"{h['step']:4d} {h['norm']:8.3f}  {row}{pin}")

    start, final = history[0]["norm"], history[-1]["norm"]
    print(f"\nStarting norm: {start:.3f}")
    print(f"Final norm   : {final:.3f}   ({(1 - final / start) * 100:.1f}% removed)")

    # A decreasing norm is NOT sufficient to call this convergence: a fully
    # saturated controller also decreases the norm, by a fixed amount every
    # step, in a straight line. Day 11 mislabelled exactly that as a
    # convergence curve for two sessions. Distinguish the two.
    ever_pinned = any(
        h["saturated"] and any(h["saturated"].values()) for h in history[:-1]
    )
    if not all(h["solver_ok"] for h in history):
        print("SOLVER DID NOT CONVERGE on at least one step — result untrusted.")
    elif final < start * 0.02:
        print("Converged — the horizon removed the deviation.")
    elif ever_pinned:
        print("SATURATED — the norm fell, but actions were pinned at the bound, "
              "so this is a saturation ramp and not a convergence curve.")
    elif final < start:
        print("Converging — error norm decreased, no action at the bound.")
    else:
        print("NOT converging — check MPC_Q_WEIGHTS / MPC_R_WEIGHT tuning.")