"""
Regenerate notebooks/mpc_simulation.ipynb.

Supersedes the version whose section 2 predicted the saturation threshold as
N*u_max*dt. That prediction was wrong by a factor of 2.5 against the measured
curve, for a reason worth keeping in the notebook rather than quietly fixing:
the solver minimises a weighted cost, it does not drive the error to zero as
fast as the bounds allow, so the threshold is set by the effective gain rather
than by how much error the horizon can physically absorb.

    python make_mpc_notebook.py
"""

from pathlib import Path

import nbformat as nbf

OUT = Path("notebooks")

PREAMBLE = '''\
import sys, pathlib
BACKEND = pathlib.Path.cwd().parent / "backend"
if not BACKEND.exists():                  # already running from backend/
    BACKEND = pathlib.Path.cwd()
sys.path.insert(0, str(BACKEND))

import numpy as np
import matplotlib.pyplot as plt

print("backend:", BACKEND)
'''

cells = [
    nbf.v4.new_markdown_cell("""\
# Control Planning: MPC Correction Targets

**Milestone:** README §7, Day 18 — *simulation convergence curve.*

The controller takes the joint-angle deviation DTW produced and solves a
constrained finite-horizon optimisation for the correction sequence that removes
it at least cost. Only the first step is used — receding horizon — which is the
same structure a lateral controller uses in an autonomous driving stack, and the
architectural point of the whole project.

$$\\min_u \\sum_{k=0}^{N-1} \\left( e_k^T Q e_k + u_k^T R u_k \\right)
\\quad \\text{s.t.} \\quad e_{k+1} = A e_k + B u_k, \\;
|u_k| \\le u_{max}, \\; |\\Delta u_k| \\le \\dot{u}_{max}$$

The rate constraint is implemented here. README §3.4's sample code declares it
in a comment and never passes it to the solver.

> **Read the two limitation sections before quoting any number from this
> notebook.** Sections 2 and 3 find that the controller spends most of its
> operating range saturated, and that the units of its output do not match the
> units the report publishes. Both are real, and neither is visible from the
> convergence plot alone."""),

    nbf.v4.new_code_cell(PREAMBLE),

    nbf.v4.new_code_cell('''\
import mpc_controller
from config import (MPC_Q_WEIGHTS, MPC_STATE_JOINTS,
                    MPC_MAX_CORRECTION_DEG, MPC_MAX_RATE_DEG)

FPS = 60.0
mpc = mpc_controller.SwingMPC(dt=1.0/FPS)
print("state joints :", MPC_STATE_JOINTS)
print("Q weights    :", MPC_Q_WEIGHTS)
print("bounds       :", f"|u| <= {MPC_MAX_CORRECTION_DEG} deg, "
                        f"|du| <= {MPC_MAX_RATE_DEG} deg/step")
print("horizon      :", mpc.N, "steps   dt:", f"{mpc.dt:.5f} s")
'''),

    nbf.v4.new_markdown_cell("""\
## 1. Closed-loop rollout

Apply the first optimal action, propagate the error model, re-solve.

**What to look for is the SHAPE, not the endpoint.** A controller working in its
linear region produces exponential decay: as the error shrinks the correction
shrinks with it and the curve flattens. A straight line means a constant amount
is being removed every step, which happens only when the control is pinned at
its bound and is not responding to the error at all."""),

    nbf.v4.new_code_cell('''\
def rollout(e0, steps=20):
    e = dict(e0)
    norms = [float(np.linalg.norm(list(e.values())))]
    hist = []
    for _ in range(steps):
        u = mpc.solve_dict(e)
        hist.append(dict(u))
        e = {j: e[j] - u[j] * mpc.dt for j in e}          # A = I, B = -I*dt
        norms.append(float(np.linalg.norm(list(e.values()))))
    return norms, hist

large = {"elbow": -27.0, "knee": 24.0, "trunk": 12.0}     # typical of a bad swing
small = {"elbow": -3.0,  "knee": 2.5,  "trunk": 1.5}      # typical of a good one

fig, ax = plt.subplots(1, 3, figsize=(16, 4))

for label, e0, style in (("large error", large, "o-"), ("small error", small, "s--")):
    norms, hist = rollout(e0)
    ax[0].plot(np.array(norms) / norms[0], style, ms=4,
               label=f"{label}  ||e0||={norms[0]:.1f}")
ax[0].set_xlabel("receding-horizon step"); ax[0].set_ylabel("||e|| / ||e0||")
ax[0].set_title("normalised error - straight = saturated, curved = controlling")
ax[0].legend(); ax[0].grid(alpha=.3)

for idx, (label, e0) in enumerate((("large", large), ("small", small))):
    _, hist = rollout(e0)
    a = ax[idx + 1]
    for j in MPC_STATE_JOINTS:
        a.plot([h[j] for h in hist], "o-", ms=3, label=j)
    a.axhline( MPC_MAX_CORRECTION_DEG, color="r", ls="--", lw=1)
    a.axhline(-MPC_MAX_CORRECTION_DEG, color="r", ls="--", lw=1, label="bound")
    a.set_xlabel("step"); a.set_ylabel("u (deg)")
    a.set_title(f"first action per step - {label} error")
    a.legend(fontsize=8); a.grid(alpha=.3)
plt.tight_layout()

norms, _ = rollout(large)
print(f"large: {norms[0]:.2f} -> {norms[-1]:.2f} "
      f"({(1-norms[-1]/norms[0])*100:.0f}% removed in 20 steps)")
norms, _ = rollout(small)
print(f"small: {norms[0]:.2f} -> {norms[-1]:.2f} "
      f"({(1-norms[-1]/norms[0])*100:.0f}% removed in 20 steps)")
'''),

    nbf.v4.new_markdown_cell("""\
### Reading the rollout

The large-error trace is a straight line with every joint pinned at ±15°. The
label "convergence curve" does not fit it: nothing is converging, a fixed
quantity is being subtracted each step. Extrapolating the slope, reaching zero
would take roughly a hundred steps.

The one joint that does behave like a controlled state is trunk, which starts
smallest and drops out of the bound partway through — after which its correction
starts tracking its error. That transition is the controller entering its linear
region, and section 2 locates it."""),

    nbf.v4.new_markdown_cell("""\
## 2. Where the controller saturates

### A prediction, and why it was wrong

An earlier version of this notebook predicted the saturation threshold as the
error the horizon can physically absorb:

$$\\Delta e_{max} = N \\cdot u_{max} \\cdot dt = 10 \\times 15 \\times \\tfrac{1}{60} = 2.5°$$

The measured curve below puts the knee at roughly **6.2°**, a factor of 2.5 out.
The prediction assumed the solver drives the error to zero as fast as the bounds
permit. It does not — it minimises a weighted sum of state cost and control
cost, so the unconstrained optimum is set by the ratio of $Q$ to $R$, and
saturation begins where that optimum first exceeds the bound:

$$e_{sat} = \\frac{u_{max}}{K}, \\qquad K = \\text{slope of the linear region}$$

Both numbers are real and they mean different things:

| | value | meaning |
|---|---|---|
| $N u_{max} dt$ | 2.5° | above this the horizon cannot remove the error even at full effort |
| $u_{max}/K$ | ~6.2° | above this the first action pins at the bound and the magnitude carries no information |

Between them is an awkward band: the controller is still linear and still
reporting a meaningful magnitude, but the plan it produces cannot be executed
within its own horizon."""),

    nbf.v4.new_code_cell('''\
mags = np.linspace(0.05, 30, 60)
first = np.array([
    mpc.solve_dict({"elbow": float(m), "knee": 0.0, "trunk": 0.0})["elbow"]
    for m in mags
])

# Effective gain from the unsaturated part of the sweep.
linear = first < MPC_MAX_CORRECTION_DEG * 0.9
K = float(np.polyfit(mags[linear], first[linear], 1)[0])
e_sat = MPC_MAX_CORRECTION_DEG / K
budget = mpc.N * MPC_MAX_CORRECTION_DEG * mpc.dt

fig, ax = plt.subplots(figsize=(10, 5))
ax.plot(mags, first, "o-", ms=3, label="solver output")
ax.plot(mags, np.minimum(K * mags, MPC_MAX_CORRECTION_DEG), "--", lw=1,
        color="grey", label=f"K*e clipped, K={K:.2f}")
ax.axhline(MPC_MAX_CORRECTION_DEG, color="r", ls="--", lw=1, label="bound")
ax.axvline(e_sat, color="purple", ls="-.", lw=1.5,
           label=f"u_max/K = {e_sat:.2f} deg  (measured knee)")
ax.axvline(budget, color="g", ls=":", lw=1.5,
           label=f"N*u_max*dt = {budget:.2f} deg  (horizon budget)")
ax.set_xlabel("elbow deviation (deg)")
ax.set_ylabel("recommended correction (deg)")
ax.set_title("linear only below u_max/K - the horizon budget is a different limit")
ax.legend(); ax.grid(alpha=.3)
plt.tight_layout()

print(f"effective gain K      {K:.3f}  (correction per degree of error)")
print(f"saturation threshold  {e_sat:.2f} deg")
print(f"horizon budget        {budget:.2f} deg")
print(f"ratio                 {e_sat/budget:.2f}x")
'''),

    nbf.v4.new_markdown_cell("""\
### Why this stayed hidden for two sessions

Every deviation the pipeline produced while the reference was a synthetic
placeholder, and later while it was professional footage aligned without
subsequence matching, was far above 6.2°. All three joints pinned at ±15° in
every run, and the cause was read as *the reference is wrong* — which it also
was. Only once the deviations dropped below a degree did the controller enter
its linear region and the pinning stop.

Two true explanations, and the smaller one was invisible behind the larger. The
lesson generalises: a symptom that is fully accounted for by one known fault is
not evidence that no second fault exists."""),

    nbf.v4.new_code_cell('''\
for label, e in (("observed, self-reference (small)",
                  {"elbow": -0.47, "knee": -0.62, "trunk": -0.25}),
                 ("observed, Roger reference (large)",
                  {"elbow": -9.4, "knee": 18.8, "trunk": -3.1})):
    u = mpc.solve_dict(e)
    print(label)
    for j in MPC_STATE_JOINTS:
        pinned = abs(u[j]) >= MPC_MAX_CORRECTION_DEG - 1e-6
        print(f"   {j:<8} e={e[j]:>7.2f}  ->  u={u[j]:>7.2f}"
              f"{'   <- at bound' if pinned else ''}")
    print()
'''),

    nbf.v4.new_markdown_cell("""\
## 3. The output's units do not match the report's

`B = -I·dt`, so the error model is

$$e_{k+1} = e_k - dt \\cdot u_k$$

which makes **`u` a rate, not an angle**. A step of `u = 15` changes the joint
angle by `u·dt = 15/60 = 0.25°`.

But the pipeline publishes `recommended_correction` straight out of the solver,
in degrees, and README §5's result structure is a plain angle target:
`{"target": 145, "current": 118, "delta": 27}`. So a report saying "correct the
elbow by 15°" describes a change of 0.25° in the model that produced it — a
factor of 60 apart, and the factor moves with the frame rate.

The gain says the same thing from the other side. $K \\approx 2.4$ means a 1°
deviation yields a 2.4° recommendation. Read as a target-angle adjustment that
overshoots; read as a rate the dimensions do not match. Neither reading is
self-consistent.

Recorded as **design gap 10: the MPC output's units do not match the report
contract.** It is separate from the saturation issue and needs its own decision
— either the solver's output is scaled to an angle before publication, or `B`
stops carrying `dt` and the horizon becomes explicitly dimensionless, as
`config`'s own note about v1 being a post-hoc recommendation already implies."""),

    nbf.v4.new_code_cell('''\
for fps in (30.0, 60.0, 120.0):
    m = mpc_controller.SwingMPC(dt=1.0/fps)
    u = m.solve_dict({"elbow": 3.0, "knee": 0.0, "trunk": 0.0})["elbow"]
    print(f"fps {fps:5.0f}   u = {u:6.2f} deg   "
          f"actual angle change u*dt = {u/fps:6.3f} deg")
print("\\nSame deviation, same physical situation, different published number.")
print("Whatever the report means by 'correction', it should not depend on the")
print("frame rate of the camera.")
'''),

    nbf.v4.new_markdown_cell("""\
## 4. Cost weights set the priority

`Q` decides which joint is corrected first when the budget cannot serve all of
them. Elbow carries the largest weight because contact is where README §3.3's
primary biomechanical constraint lives.

Errors are kept small here on purpose — at large errors every joint pins at the
bound and the ordering disappears, which is section 2's point restated."""),

    nbf.v4.new_code_cell('''\
e = {j: -3.0 for j in MPC_STATE_JOINTS}      # equal error, unequal weights
u = mpc.solve_dict(e)
order = sorted(MPC_STATE_JOINTS, key=lambda j: abs(u[j]), reverse=True)
for j in order:
    print(f"  {j:<8} Q={MPC_Q_WEIGHTS[j]:<5} e={e[j]:>6.1f}  u={u[j]:>7.2f}")
print("\\npriority:", " > ".join(order))

weights = [MPC_Q_WEIGHTS[j] for j in order]
print("matches Q ordering:", weights == sorted(weights, reverse=True))
'''),

    nbf.v4.new_markdown_cell("""\
## Conclusions

- The controller respects both bounds and ranks joints by cost weight when it
  cannot correct everything at once.
- It is linear below about 6.2° of deviation. Above that it reports a direction,
  not a magnitude.
- The measured threshold is 2.5x the analytic prediction, because saturation is
  set by the $Q$/$R$ gain rather than by the horizon's error budget. The two
  limits are different quantities and the plot shows both.

### Honest limits

- **`u` is a rate; the report publishes it as an angle** (design gap 10). The
  number changes with frame rate for an unchanged physical situation.
- **Above ~6.2° the magnitude is meaningless** (design gap 9). Every deviation
  the project produced before the self-reference was above it.
- `A` and `B` are assumed, not identified from data. The error model asserts
  deviations decay linearly under correction; nothing has tested that.
- The human is the actuator, and humans cannot act on a per-frame signal. The v1
  output is a training recommendation. The two routes to a real controller — a
  physical actuator, or a session-timescale reformulation — are in README §3.4.
- `predicted_improvement` is still empty, so the report cannot show what
  following a recommendation would do."""),
]

nb = nbf.v4.new_notebook()
nb.cells = cells
nb.metadata = {
    "kernelspec": {"display_name": "Python 3", "language": "python",
                   "name": "python3"},
    "language_info": {"name": "python"},
}
OUT.mkdir(exist_ok=True)
nbf.write(nb, OUT / "mpc_simulation.ipynb")
print(f"wrote {OUT / 'mpc_simulation.ipynb'}  ({len(cells)} cells)")