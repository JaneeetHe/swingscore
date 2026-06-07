# SwingScore — Visual-Based Human Motion State Estimation & Closed-Loop Control System

**Version:** v1.0
**Project Type:** Personal technical project for Robotics / Control / Autonomous Driving job applications and PhD admissions
**Estimated Duration:** 6–8 weeks
**Core Technologies:** State Estimation (Kalman Filter) · Trajectory Alignment (DTW) · Closed-Loop Control (MPC) · Visual Perception (MediaPipe)

---

## 1. Project Overview

### What It Is

A complete **perception → estimation → planning → control** pipeline, using the tennis forehand stroke as the research vehicle.

The user uploads a swing video. The system processes it as follows:

```
Video input (perception)
    ↓
Joint extraction + Kalman filtering (state estimation)
    ↓
DTW trajectory alignment + error modeling (deviation analysis)
    ↓
MPC correction target generation (control planning)
    ↓
Three-layer structured feedback output
```

The architecture maps directly to the **perception → localization → planning → control** pipeline in autonomous driving — a fully functional end-to-end control system prototype running on real data.

### Why Tennis

- The forehand stroke has a well-defined kinematic structure (backswing → contact → follow-through), making it suitable for reference trajectory modeling
- Joint trajectory noise is significant, making it an ideal scenario to validate Kalman filter performance
- Repeated strokes naturally provide consistency evaluation data
- Personal interest in tennis provides long-term motivation to iterate

### Mapping to Autonomous Driving

| SwingScore Module | Autonomous Driving Equivalent |
|---|---|
| MediaPipe joint extraction | Perception (LiDAR/Camera object detection) |
| Kalman filter trajectory smoothing | State estimation (sensor fusion & noise suppression) |
| DTW trajectory alignment | Localization (aligning current state to reference map) |
| Error curve computation | Lateral/longitudinal tracking error modeling |
| MPC correction target generation | Trajectory planning & lateral control |

---

## 2. Technical Design

### 2.1 State Estimation: Kalman Filter

Raw joint coordinates from MediaPipe exhibit frame-to-frame jitter. Using them directly for angle computation introduces significant noise. This project runs an independent Kalman filter on the (x, y) coordinates of each joint.

**State model:**

```
State vector: [x, ẋ]ᵀ (position + velocity)
State transition: x_{k+1} = x_k + ẋ_k · Δt
Observation model: z_k = x_k + ν, ν ~ N(0, R)
```

**Implementation:**

```python
# backend/kalman_filter.py
import numpy as np

class JointKalmanFilter:
    """Kalman filter for 2D coordinates of a single joint"""

    def __init__(self, process_noise=1e-3, measurement_noise=1e-1):
        self.dt = 1.0

        # State transition matrix
        self.F = np.array([[1, self.dt],
                           [0, 1]])
        # Observation matrix
        self.H = np.array([[1, 0]])
        # Process noise covariance
        self.Q = np.eye(2) * process_noise
        # Measurement noise covariance
        self.R = np.array([[measurement_noise]])
        # Initial state and covariance
        self.x = np.zeros((2, 1))
        self.P = np.eye(2)

    def update(self, measurement):
        # Predict
        x_pred = self.F @ self.x
        P_pred = self.F @ self.P @ self.F.T + self.Q
        # Update
        z = np.array([[measurement]])
        K = P_pred @ self.H.T @ np.linalg.inv(self.H @ P_pred @ self.H.T + self.R)
        self.x = x_pred + K @ (z - self.H @ x_pred)
        self.P = (np.eye(2) - K @ self.H) @ P_pred
        return self.x[0, 0]
```

**Validation:** Compare joint trajectories before and after filtering, quantify noise suppression (RMSE comparison).

---

### 2.2 Trajectory Alignment: DTW

Different players and different swings have different timing rhythms — direct frame-by-frame comparison is not valid. **Dynamic Time Warping (DTW)** aligns the user trajectory to the reference trajectory and computes deviations along the optimal alignment path.

**Reference trajectory source:** Joint sequences extracted from standard instructional videos, or manually annotated ideal motion data.

```python
# backend/trajectory_aligner.py
from dtaidistance import dtw_ndim
import numpy as np

def align_trajectories(user_traj, reference_traj):
    """
    user_traj: (T1, D) user joint angle time series
    reference_traj: (T2, D) reference joint angle time series
    Returns: deviation array, alignment path, DTW distance
    """
    distance, paths = dtw_ndim.warping_paths(
        user_traj.astype(np.double),
        reference_traj.astype(np.double)
    )
    best_path = dtw_ndim.best_path(paths)

    deviations = []
    for i, j in best_path:
        deviations.append(user_traj[i] - reference_traj[j])

    return np.array(deviations), best_path, distance
```

---

### 2.3 Closed-Loop Control: MPC

Using the deviation computed by DTW, **Model Predictive Control (MPC)** computes the optimal correction target sequence over a prediction horizon.

**Problem formulation:**

```
Minimize: Σ [||e_k||²_Q + ||Δu_k||²_R]
Subject to: e_{k+1} = A·e_k + B·u_k
            |u_k| ≤ u_max
            |Δu_k| ≤ Δu_max

Where:
  e_k  = current joint angle deviation vector
  u_k  = correction control input (target angle adjustment)
  Q, R = state cost and control cost weight matrices
```

```python
# backend/mpc_controller.py
import numpy as np
from scipy.optimize import minimize

class SwingMPC:
    """
    MPC controller for generating swing correction target sequences.
    Architecture mirrors an autonomous driving lateral controller.
    """

    def __init__(self, horizon=10, dt=1/30):
        self.N  = horizon
        self.dt = dt
        self.Q  = np.diag([2.0, 1.5, 1.0])
        self.R  = np.eye(3) * 0.1

    def solve(self, current_error, A, B):
        """
        current_error: joint angle deviation at current frame
        A, B: linearized system matrices
        Returns: first action of optimal control sequence (receding horizon)
        """
        n, m = A.shape[0], B.shape[1]

        def cost(u_flat):
            u_seq = u_flat.reshape(self.N, m)
            e = current_error.copy()
            total = 0
            for k in range(self.N):
                total += e @ self.Q @ e + u_seq[k] @ self.R @ u_seq[k]
                e = A @ e + B @ u_seq[k]
            return total

        u0 = np.zeros(self.N * m)
        result = minimize(cost, u0, method='SLSQP',
                          bounds=[(-15, 15)] * (self.N * m))

        optimal_u = result.x.reshape(self.N, m)
        return optimal_u[0]
```

---

### 2.4 Three-Layer Structured Feedback

**Layer 1 — State layer** (what happened in the current swing)
- Joint trajectory comparison: raw vs filtered (Kalman filter effect)
- Per-frame joint angle curves
- Low-confidence frame markers

**Layer 2 — Error layer** (where the deviations are)
- DTW alignment visualization: user trajectory vs reference
- Per-joint deviation curves over time
- Maximum deviation positions highlighted with phase annotations

**Layer 3 — Control layer** (what to do next)
- MPC correction targets (specific angle values)
- Correction priority ranking (largest deviation first)
- Predicted trajectory: expected improvement curve if targets are followed

**Sample output:**

```
[Trajectory Alignment]
Reference  ─────────── (gray)
Your swing ~~~~~~~~~~~  (blue)
Max deviation ███████  (red, contact phase)

[Error Report]
Max deviation: contact phase, right elbow, -27° (insufficient extension)
DTW distance: 142.3 (reference: < 80 = excellent)

[MPC Correction Targets]
• Backswing elbow: target 95°, current 82°,  correction +13°
• Contact elbow:   target 145°, current 118°, correction +27°
• Contact knee:    target 135°, current 162°, correction -27°
Priority: contact elbow (largest deviation)
```

---

## 3. System Architecture

### Tech Stack

| Layer | Technology | Notes |
|-------|------------|-------|
| Frontend | React + Vite | Trajectory visualization + interactive report |
| Backend | Python + FastAPI | Async task processing |
| Perception | MediaPipe Pose | Joint extraction |
| Video processing | OpenCV | Frame extraction |
| State estimation | Custom Kalman filter | Trajectory noise suppression |
| Trajectory alignment | dtaidistance (DTW) | User vs reference alignment |
| Control | Custom MPC (scipy solver) | Correction target generation |
| Visualization | Plotly / Recharts | Trajectory charts, error curves, radar charts |
| Database | SQLite (dev) / PostgreSQL (prod) | Task state and result storage |
| Deployment | Vercel (frontend) + Railway (backend) | Free tier, one-click deploy |

### Architecture Diagram

```
User browser (React)
    ↕ HTTP / REST API
Backend service (FastAPI)
    ├── /api/upload       video upload
    ├── /api/task/{id}    progress query
    └── /api/result/{id}  result retrieval
         ↓
    Perception module
    ├── OpenCV (frame extraction)
    └── MediaPipe (joint extraction)
         ↓
    State estimation module
    └── Kalman filter (independent per joint)
         ↓
    Analysis module
    ├── Swing phase detection (backswing / contact / follow-through)
    ├── Joint angle computation
    └── DTW trajectory alignment + error modeling
         ↓
    Control module
    └── MPC correction target generation (receding horizon optimization)
         ↓
    SQLite database
    └── Task state + complete analysis results
```

### Directory Structure

```
swingscore_v1/
├── backend/
│   ├── main.py
│   ├── analyzer.py
│   ├── kalman_filter.py
│   ├── trajectory_aligner.py
│   ├── mpc_controller.py
│   ├── scorer.py
│   ├── feedback.py
│   ├── models.py
│   ├── reference/
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── pages/
│   │   │   ├── Upload.jsx
│   │   │   ├── Progress.jsx
│   │   │   └── Report.jsx
│   │   ├── components/
│   │   │   ├── TrajectoryChart.jsx
│   │   │   ├── ErrorCurve.jsx
│   │   │   └── CorrectionPanel.jsx
│   │   └── App.jsx
│   └── package.json
├── notebooks/
│   ├── kalman_validation.ipynb
│   ├── dtw_alignment.ipynb
│   └── mpc_simulation.ipynb
├── DEVLOG.md
└── README.md
```

---

## 4. API Design

| Method | Path | Function | Response |
|--------|------|----------|----------|
| POST | `/api/upload` | Upload video | `{task_id}` |
| GET | `/api/task/{task_id}` | Query progress | `{status, progress, stage}` |
| GET | `/api/result/{task_id}` | Get full results | See structure below |

**Result data structure:**

```json
{
  "task_id": "uuid",
  "status_estimation": {
    "raw_trajectories": {},
    "filtered_trajectories": {},
    "kalman_rmse": 0.012
  },
  "error_analysis": {
    "dtw_distance": 142.3,
    "deviation_curve": [],
    "max_deviation": {
      "joint": "right_elbow",
      "phase": "contact",
      "value": -27.3
    }
  },
  "control_output": {
    "mpc_targets": {
      "backswing_elbow": {"target": 95,  "current": 82,  "delta": 13},
      "contact_elbow":   {"target": 145, "current": 118, "delta": 27},
      "contact_knee":    {"target": 135, "current": 162, "delta": -27}
    },
    "priority": ["contact_elbow", "contact_knee", "backswing_elbow"],
    "predicted_improvement": {}
  },
  "score": {
    "total": 68,
    "level": "intermediate",
    "breakdown": {}
  }
}
```

---

## 5. Development Phases

```
Phase 0 (Day 1)      → Environment setup
Phase 1 (Days 2–5)   → Backend foundation (FastAPI + database)
Phase 2 (Days 6–10)  → Perception module (MediaPipe + OpenCV)
Phase 3 (Days 11–18) → Core algorithms (Kalman + DTW + MPC) ★
Phase 4 (Days 19–25) → Frontend (three-layer feedback visualization)
Phase 5 (Days 26–30) → Integration testing
Phase 6 (Days 31–42) → Deployment + Notebook polish
```

---

## 6. Milestones

| Phase | Day | Completion Criteria |
|-------|-----|---------------------|
| Environment setup | 1 | Three ✓ checks pass |
| Backend foundation | 5 | curl upload returns task_id |
| Perception module | 10 | Video outputs per-frame joint data with confidence scores |
| Kalman filter | 13 | Notebook shows before/after trajectory comparison, RMSE reduction |
| DTW alignment | 16 | Notebook shows alignment path visualization |
| MPC controller | 18 | Notebook shows simulation convergence curve |
| Frontend | 25 | Three-layer report renders correctly in browser |
| Integration test | 30 | End-to-end in browser, 5 videos pass |
| Deployment | 35 | Accessible via public URL |
| Notebook polish | 42 | Three Notebooks presentable as standalone technical documents |

---

## 7. Dependencies

**Python (backend/requirements.txt):**

```
fastapi==0.104.0
uvicorn==0.24.0
python-multipart==0.0.6
mediapipe==0.10.35
opencv-python==4.13.0.92
numpy==2.4.6
scipy==1.11.0
dtaidistance==2.4.0
sqlalchemy==2.0.23
```

**Frontend (frontend/package.json):**

```json
{
  "dependencies": {
    "react": "^18.2.0",
    "react-dom": "^18.2.0",
    "react-router-dom": "^6.18.0",
    "axios": "^1.5.0",
    "recharts": "^2.9.0",
    "plotly.js": "^2.27.0",
    "react-plotly.js": "^2.6.0"
  }
}
```

---

## 8. Resume Description

> **SwingScore — Motion State Estimation & Closed-Loop Control System** | Python · MediaPipe · Kalman Filter · DTW · MPC
>
> Designed and implemented a computer vision-based human motion state estimation and closed-loop control system. Applied Kalman filtering to suppress noise in MediaPipe joint trajectories (RMSE reduced by X%), used DTW for temporal alignment between user and reference trajectories, and used MPC to generate optimal correction target sequences over a prediction horizon. System architecture directly mirrors the perception → estimation → planning → control pipeline in autonomous driving.

---

## 9. Known Limitations & Future Work

### Current limitations
- System matrices A/B for MPC are manually linearized, not identified from data
- Reference trajectories are manually annotated with limited samples
- Only supports right-handed players; left-handed requires mirroring
- Requires reasonable video quality; low-light environments reduce detection rate

### v2 directions
- System identification from real data to replace manual linearization
- Reinforcement learning to replace MPC (RL-based motion control research direction)
- Extend to backhand and serve motions
- Historical comparison and progress curves across multiple sessions

---

## 10. References

- MediaPipe Pose: https://developers.google.com/mediapipe/solutions/vision/pose_landmarker
- dtaidistance (DTW library): https://dtaidistance.readthedocs.io
- FastAPI documentation: https://fastapi.tiangolo.com
- Kalman Filter Tutorial (Roger Labbe): https://github.com/rlabbe/Kalman-and-Bayesian-Filters-in-Python
- Model Predictive Control (Camacho & Bordons)

---

*SwingScore uses tennis forehand analysis as its application domain. The core objective is to implement a complete perception → state estimation → error modeling → control planning technical loop on real data, with direct architectural correspondence to autonomous driving.*