"""
Control module: DTW deviation -> constrained-optimal correction targets.

Implements SwingMPC per README section 3.4: a receding-horizon MPC solved
with scipy SLSQP over a linearized error-decay model. Only the FIRST step of
the optimal sequence is ever used (receding horizon), re-solved from scratch
at the next call — this is what makes it robust to model errors that would
otherwise compound.

STATE VECTOR
------------
Built from config.MPC_STATE_JOINTS, in that order, never a hardcoded
[elbow, knee, trunk] list. Day 8 (DEVLOG) replaced README's original
positional MPC_Q_WEIGHTS list with a dict keyed by joint name specifically
because a silent reordering elsewhere (e.g. in angles.py) would otherwise
swap weights with no error. Building Q, and every vector passed to solve(),
from MPC_STATE_JOINTS at call time preserves that guarantee here.

LINEARIZATION
--------------
A = I, B = -I * dt: the error dynamics model assumes a deviation decays
linearly under correction. README section 3.4 records this as a known,
deliberate simplification for v1 — the practical ceiling is that a human
athlete is the actuator and cannot respond to per-frame correction signals,
so the MPC output is a training recommendation rather than a real-time
command.

RATE CONSTRAINT
----------------
README's formal problem statement includes |du_k| <= MPC_MAX_RATE_DEG, but
its own sample code in section 3.4 never implements it — only the magnitude
bound |u_k| <= MPC_MAX_CORRECTION_DEG is enforced there. It is implemented
here as a genuine SLSQP inequality constraint, since config.py already
declares MPC_MAX_RATE_DEG and leaving it unenforced would be a silent gap
between the documented formulation and the code, the same category of
mistake this project has repeatedly had to close elsewhere.

SCOPE OF THIS FILE
-------------------
This implements SwingMPC and validates it standalone against synthetic error
vectors (see convergence_demo() and the CLI at the bottom) — the same
strategy used for kalman_filter.py before its consumer stage existed.

pipeline._stage_controlling(error_analyses) is deliberately NOT wired up in
this change. Its real input shape depends on how trajectory_aligner.py will
report DTW deviations (whole-swing? per-phase? a single "current" error at
contact, per README's "current_error: joint angle deviation at CURRENT
FRAME"?), which is still open — DEVLOG design gap 1 (the gate has no notion
of phase) and design gap 4 (the `trunk` angle definition is unresolved) both
bear on what "current_error" should mean here. What is solid regardless of
how that resolves: the solver's math, its config wiring, and its
convergence behaviour, which is what this file implements and validates.
"""

from typing import Dict, Optional, Tuple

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
    ):
        self.N = horizon
        self.dt = dt
        self.joints = joints
        self.n = len(joints)

        # Diagonal, built from the config dict in `joints` order — never a
        # bare positional list. See module docstring.
        self.Q = np.diag([MPC_Q_WEIGHTS[j] for j in joints])
        self.R = np.eye(self.n) * MPC_R_WEIGHT

    def solve(
        self,
        current_error,
        A: Optional[np.ndarray] = None,
        B: Optional[np.ndarray] = None,
        dt: Optional[float] = None,
    ) -> np.ndarray:
        """
        Solve the constrained finite-horizon optimisation and return only the
        first step of the optimal sequence (receding horizon).

        current_error: (n,) deviation vector, one entry per joint in
            self.joints, in DEGREES, ordered to match self.joints.
        A, B: linearised system matrices. Default A=I, B=-I*dt if not
            supplied — passing them explicitly is what a future data-driven
            A/B (README section 10, v2 system identification) would use.
        dt: overrides self.dt for this call only (does not mutate self.dt),
            so a caller can pass the real clip fps at solve time.
        """
        current_error = np.asarray(current_error, dtype=float).reshape(self.n)
        step_dt = dt if dt is not None else self.dt
        if A is None:
            A = np.eye(self.n)
        if B is None:
            B = -np.eye(self.n) * step_dt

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
        if MPC_MAX_RATE_DEG is not None:
            def rate_constraints(u_flat):
                u_seq = u_flat.reshape(self.N, self.n)
                diffs = np.diff(u_seq, axis=0)  # (N-1, n)
                return MPC_MAX_RATE_DEG - np.abs(diffs).flatten()  # SLSQP: g(x) >= 0

            constraints.append({"type": "ineq", "fun": rate_constraints})

        result = minimize(
            cost, u0, method="SLSQP", bounds=bounds, constraints=constraints
        )
        # result.success is not checked, matching README's original design.
        # In practice this converges reliably on the convex-ish quadratic
        # cost with linear constraints (see convergence_demo). A more
        # defensive version would fall back to u=0 on failure rather than
        # trust a non-converged result.x — future hardening, not done here.
        optimal_u = result.x.reshape(self.N, self.n)
        return optimal_u[0]

    def solve_dict(
        self, current_error: Dict[str, float], dt: Optional[float] = None
    ) -> Dict[str, float]:
        """Convenience wrapper: dict in, dict out, ordered by self.joints."""
        vec = np.array([current_error[j] for j in self.joints])
        correction = self.solve(vec, dt=dt)
        return {j: float(correction[i]) for i, j in enumerate(self.joints)}


# --------------------------------------------------------------------------
# Standalone validation: closed-loop convergence
#
# README section 7's Day 18 milestone is "notebook shows simulation
# convergence curve" — repeatedly solving and applying the correction under
# the SAME A=I, B=-I*dt model should drive a synthetic error toward zero.
# This is the MPC equivalent of the Kalman RMSE check: it validates the
# solver's math and config wiring without needing real DTW output, which
# does not exist yet (blocker 2).
# --------------------------------------------------------------------------


def convergence_demo(
    initial_error: Optional[Dict[str, float]] = None,
    steps: int = 20,
    dt: float = 1.0 / 30,
) -> list:
    """
    Simulate closed-loop correction: at each step, solve for the first
    action, apply it under the same A=I, B=-I*dt model used internally, and
    record the resulting error.

    Returns a list of per-step dicts: step, error (per joint), norm, action.
    """
    mpc = SwingMPC(dt=dt)
    if initial_error is None:
        # Roughly the scale of a real deviation — README section 5's worked
        # example uses a 27 deg contact-elbow delta.
        initial_error = {"elbow": 27.0, "knee": -27.0, "trunk": 13.0}

    A = np.eye(mpc.n)
    B = -np.eye(mpc.n) * dt

    e = np.array([initial_error[j] for j in mpc.joints])
    history = []
    for step in range(steps):
        u = mpc.solve(e, dt=dt)
        history.append({
            "step": step,
            "error": {j: float(e[i]) for i, j in enumerate(mpc.joints)},
            "norm": float(np.linalg.norm(e)),
            "action": {j: float(u[i]) for i, j in enumerate(mpc.joints)},
        })
        e = A @ e + B @ u

    history.append({
        "step": steps,
        "error": {j: float(e[i]) for i, j in enumerate(mpc.joints)},
        "norm": float(np.linalg.norm(e)),
        "action": None,
    })
    return history


# --------------------------------------------------------------------------
# CLI smoke test
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--elbow", type=float, default=27.0)
    ap.add_argument("--knee", type=float, default=-27.0)
    ap.add_argument("--trunk", type=float, default=13.0)
    ap.add_argument("--steps", type=int, default=20)
    args = ap.parse_args()

    history = convergence_demo(
        {"elbow": args.elbow, "knee": args.knee, "trunk": args.trunk},
        steps=args.steps,
    )

    print(f"{'step':>4s} {'norm':>8s}  elbow    knee    trunk")
    for h in history:
        e = h["error"]
        print(f"{h['step']:4d} {h['norm']:8.3f}  "
              f"{e['elbow']:6.2f}  {e['knee']:6.2f}  {e['trunk']:6.2f}")

    print(f"\nStarting norm: {history[0]['norm']:.3f}")
    print(f"Final norm   : {history[-1]['norm']:.3f}")
    if history[-1]["norm"] < history[0]["norm"]:
        print("Converging — error norm decreased.")
    else:
        print("NOT converging — check MPC_Q_WEIGHTS / MPC_R_WEIGHT tuning.")