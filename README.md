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
Swing segmentation (detect individual strokes)
    ↓
DTW trajectory alignment + error modeling (deviation analysis)
    ↓
MPC correction target generation (control planning)
    ↓
Three-layer structured feedback output + video overlay
```

The architecture maps directly to the **perception → localization → planning → control** pipeline in autonomous driving — a fully functional end-to-end control system prototype running on real data.

### Why Tennis

- The forehand stroke has a well-defined kinematic structure (backswing → contact → follow-through), making it suitable for reference trajectory modeling
- Joint trajectory noise is significant, making it an ideal scenario to validate Kalman filter performance
- Repeated strokes in a single video naturally provide consistency evaluation data
- Personal interest in tennis provides long-term motivation to iterate

### Mapping to Autonomous Driving

| SwingScore Module | Autonomous Driving Equivalent |
|---|---|
| MediaPipe joint extraction | Perception (LiDAR/Camera object detection) |
| Kalman filter trajectory smoothing | State estimation (sensor fusion & noise suppression) |
| Swing segmentation | Object tracking across frames |
| DTW trajectory alignment | Localization (aligning current state to reference map) |
| Error curve computation | Lateral/longitudinal tracking error modeling |
| MPC correction target generation | Trajectory planning & lateral control |

---

## 2. User Experience

### Full Flow

**Step 1 — Upload**
User uploads a video (single swing or multiple swings in one take). No technical knowledge required.

**Step 2 — Processing (progress page)**
Real-time progress across four stages:
- `perceiving` → MediaPipe extracting joints frame by frame
- `filtering` → Kalman filter smoothing trajectories
- `aligning` → DTW aligning user trajectory to reference
- `controlling` → MPC computing correction targets

**Step 3 — Report (three-layer feedback)**

- Layer 1 (state): raw vs filtered joint trajectory, low-confidence frame markers
- Layer 2 (error): DTW deviation curve per joint, phase-annotated, peak deviation highlighted
- Layer 3 (control): MPC correction targets sorted by priority, specific angle values

**Step 4 — Annotated video**
User downloads the original video with overlaid skeleton, joint angles, phase labels, and color-coded deviation (green = good, yellow = minor deviation, red = needs correction).

### Multi-Swing Support

A single uploaded video may contain multiple strokes. The system automatically segments them:

1. Compute per-frame wrist velocity from filtered joint coordinates
2. Detect velocity peaks (each peak = one swing)
3. Extract a time window around each peak (−30 frames to +50 frames)
4. Analyze each swing independently

The report supports switching between swings ("Swing 1 / 2 / 3") and includes a **consistency score** — the mean DTW distance across all swings, measuring stroke repeatability.

---

## 3. Technical Design

### 3.1 State Estimation: Kalman Filter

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

**Key parameter:** Q/R ratio controls the trade-off between trusting the model prediction vs the sensor observation. Lower Q/R = stronger smoothing, slower response. Higher Q/R = faster tracking, more noise.

**Validation:** Compare joint trajectories before and after filtering, quantify noise suppression via RMSE.

---

### 3.2 Swing Segmentation

Detects individual strokes within a video by tracking wrist velocity peaks.

```python
# inside backend/analyzer.py
def detect_swings(filtered_frames, fps, pre_frames=30, post_frames=50):
    """
    Detect individual swing segments from wrist velocity peaks.
    Returns list of (start_frame, end_frame) tuples.
    """
    wrist_positions = np.array([
        [f['right_wrist'][0], f['right_wrist'][1]]
        for f in filtered_frames
    ])
    # Frame-to-frame velocity
    velocity = np.linalg.norm(np.diff(wrist_positions, axis=0), axis=1)
    velocity = np.convolve(velocity, np.ones(5)/5, mode='same')  # smooth

    # Peak detection
    threshold = np.mean(velocity) + 1.5 * np.std(velocity)
    peaks = []
    for i in range(1, len(velocity) - 1):
        if velocity[i] > threshold and velocity[i] >= velocity[i-1] and velocity[i] >= velocity[i+1]:
            if not peaks or i - peaks[-1] > fps:  # min 1s between swings
                peaks.append(i)

    segments = []
    for peak in peaks:
        start = max(0, peak - pre_frames)
        end = min(len(filtered_frames) - 1, peak + post_frames)
        segments.append((start, end))

    return segments
```

---

### 3.3 Trajectory Alignment: DTW

Different players and different swings have different timing rhythms — direct frame-by-frame comparison is not valid. **Dynamic Time Warping (DTW)** aligns the user trajectory to the reference trajectory and computes deviations along the optimal alignment path.

**Reference trajectory:** Joint angle sequences extracted from expert instructional video, stored as JSON in `backend/reference/forehand.json`. Defined by biomechanical constraints (elbow 130–150° at contact, trunk rotation > 45° at backswing end, knee 120–140° throughout).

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

**Note on "correct" reference:** The reference is not "copy Federer exactly." It encodes biomechanical efficiency constraints — joint angle ranges validated in sports science literature. Deviations within acceptable ranges are not flagged.

---

### 3.4 Closed-Loop Control: MPC

Using the deviation computed by DTW, **Model Predictive Control (MPC)** computes the optimal correction target sequence over a prediction horizon.

**Problem formulation:**

```
Minimize: Σ [||e_k||²_Q + ||Δu_k||²_R]
Subject to: e_{k+1} = A·e_k + B·u_k
            |u_k| ≤ 15°   (max correction per step)
            |Δu_k| ≤ 5°   (max correction rate)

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
        self.Q  = np.diag([2.0, 1.5, 1.0])  # elbow, knee, trunk
        self.R  = np.eye(3) * 0.1

    def solve(self, current_error, A, B):
        """
        current_error: joint angle deviation at current frame
        A, B: linearized system matrices (A=I, B=-I*dt for initial version)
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

**Receding horizon:** Only the first step of the optimal sequence is executed. At the next frame, the full optimization is re-solved with updated state — making the controller robust to model errors.

**Role in this version:** In v1, the MPC output is used to generate the priority-sorted correction targets in Layer 3 of the feedback report — specifically, the "current → target angle" values shown per joint per phase. The controller computes a constrained optimal correction sequence from the DTW deviation vector, and the first step of that sequence becomes the recommended adjustment. This is a post-hoc analysis pass over the recorded video, not real-time control: the system matrices A/B are manually linearized (A = I, B = −I·dt), meaning the error dynamics model assumes deviations decay linearly under correction. This is a simplification acknowledged as a known limitation.

The practical ceiling of this approach is that the human athlete is the actuator, and humans cannot respond to per-frame correction signals. The MPC output is therefore interpreted as a training recommendation rather than a closed-loop command. Its architectural value in v1 is that it completes the perception → estimation → planning → control pipeline with a mathematically grounded planning layer, directly mirroring the lateral controller role in autonomous driving.

**Path to real closed-loop control (v2+):** Two directions would make MPC functionally meaningful rather than architecturally illustrative:

*Direction 1 — Physical actuator integration.* If the user wears a lightweight assistive exoskeleton at the elbow or shoulder joint, MPC outputs can drive motor torque commands in real time during the swing, physically guiding the joint toward the reference trajectory. This is an active research area in sports rehabilitation. The control frequency (~30 Hz from video) is feasible for low-bandwidth joint assistance. The constraint structure of the MPC formulation (bounded correction magnitude, bounded rate of change) maps directly to actuator torque limits and human comfort constraints. A lower-cost variant replaces the exoskeleton with vibrotactile feedback bands: MPC computes the correction direction, and the band pulses to indicate "raise elbow" or "rotate trunk." Round-trip latency under 50 ms is achievable and within human proprioceptive response range.

*Direction 2 — Session-level planning.* Rather than controlling within a single swing at frame timescale, MPC can operate at training-session timescale — one time step per session instead of per frame. The state vector becomes the session-averaged deviation across joints; the control input becomes the emphasis allocation for the next session (which joint to prioritize). The constraint that only one or two joints should be addressed per session models the cognitive load limit of human learners. This requires no hardware: only historical session data stored across training days. MPC at this timescale is fully executable by a human athlete and produces a structured multi-session correction plan rather than a single-frame signal.

---

### 3.5 Video Overlay

The original video is annotated and returned to the user with:

- Skeleton overlay (joint dots + bone connections)
- Joint angle values displayed next to each joint
- Phase label in top-left corner (backswing / contact / follow-through)
- Color-coded deviation: green (within range), yellow (minor), red (needs correction)
- Per-swing DTW distance displayed in corner

---

### 3.6 Three-Layer Structured Feedback

**Layer 1 — State layer**
- Raw vs filtered joint trajectory comparison (Kalman filter effect)
- Per-frame joint angle curves
- Low-confidence frame markers (MediaPipe visibility < 0.5)

**Layer 2 — Error layer**
- DTW alignment visualization: user vs reference, phase-segmented
- Per-joint deviation curves over time, peak highlighted
- Consistency score across multiple swings

**Layer 3 — Control layer**
- MPC correction targets sorted by priority
- Specific current → target angle for each joint
- Predicted improvement curve if targets are followed

---

## 4. System Architecture

### Tech Stack

| Layer | Technology | Notes |
|-------|------------|-------|
| Frontend | React + Vite | Trajectory visualization + interactive report |
| Backend | Python + FastAPI | Async task processing |
| Perception | MediaPipe Pose (Tasks API) | Joint extraction, 0.10.35+ |
| Video processing | OpenCV | Frame extraction + overlay rendering |
| State estimation | Custom Kalman filter | Trajectory noise suppression |
| Swing segmentation | Wrist velocity peak detection | Multi-swing support |
| Trajectory alignment | dtaidistance (DTW) | User vs reference alignment |
| Control | Custom MPC (scipy SLSQP) | Correction target generation |
| Visualization | Plotly / Recharts | Trajectory charts, error curves, radar charts |
| Database | SQLite (dev) / PostgreSQL (prod) | Task state and result storage |
| Deployment | Vercel (frontend) + Railway (backend) | Free tier, one-click deploy |

### Architecture Diagram

```
User browser (React)
    ↕ HTTP / REST API
Backend service (FastAPI)
    ├── /api/upload          video upload
    ├── /api/task/{id}       progress query
    └── /api/result/{id}     result retrieval
         ↓
    Perception module
    ├── OpenCV (frame extraction)
    └── MediaPipe Tasks API (joint extraction)
         ↓
    State estimation module
    └── Kalman filter (12 independent filters: 6 joints × x,y)
         ↓
    Segmentation module
    └── Wrist velocity peak detection → swing segments
         ↓
    Analysis module (per swing)
    ├── Joint angle computation (3-point dot product)
    ├── Swing phase detection (backswing / contact / follow-through)
    └── DTW trajectory alignment + error modeling
         ↓
    Control module
    └── MPC correction target generation (receding horizon)
         ↓
    Output module
    ├── Video overlay renderer (OpenCV)
    └── Structured JSON result
         ↓
    SQLite database
    └── Task state + complete analysis results
```

### Directory Structure

```
swingscore_v1/
├── backend/
│   ├── main.py                  # FastAPI app, API endpoints
│   ├── analyzer.py              # Perception + segmentation
│   ├── kalman_filter.py         # State estimation
│   ├── trajectory_aligner.py   # DTW alignment
│   ├── mpc_controller.py       # MPC correction targets
│   ├── scorer.py               # Composite score computation
│   ├── feedback.py             # Three-layer feedback builder
│   ├── models.py               # Database models (SQLAlchemy)
│   ├── reference/
│   │   └── forehand.json       # Reference trajectory data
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
│   │   │   ├── CorrectionPanel.jsx
│   │   │   └── SwingSelector.jsx   # switch between swings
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

## 5. API Design

| Method | Path | Function | Response |
|--------|------|----------|----------|
| POST | `/api/upload` | Upload video | `{task_id}` |
| GET | `/api/task/{task_id}` | Query progress | `{status, progress, stage}` |
| GET | `/api/result/{task_id}` | Get full results | See structure below |

**Result data structure:**

```json
{
  "task_id": "uuid",
  "swing_count": 3,
  "consistency_score": 87.4,
  "swings": [
    {
      "swing_index": 0,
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
          "contact_elbow":   {"target": 145, "current": 118, "delta": 27},
          "contact_knee":    {"target": 135, "current": 162, "delta": -27},
          "backswing_elbow": {"target": 95,  "current": 82,  "delta": 13}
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
  ],
  "overlay_video_url": "/outputs/uuid_overlay.mp4"
}
```

---

## 6. Development Phases

```
Phase 0 (Day 1)      → Environment setup
Phase 1 (Days 2–5)   → Backend foundation (FastAPI + database)
Phase 2 (Days 6–10)  → Perception module (MediaPipe + OpenCV + segmentation)
Phase 3 (Days 11–18) → Core algorithms (Kalman + DTW + MPC) ★
Phase 4 (Days 19–25) → Frontend (three-layer feedback + swing selector)
Phase 5 (Days 26–30) → Integration testing
Phase 6 (Days 31–42) → Deployment + Notebook polish
```

---

## 7. Milestones

| Phase | Day | Completion Criteria |
|-------|-----|---------------------|
| Environment setup | 1 | Three ✓ checks pass, MediaPipe video test 100% detection |
| Backend foundation | 5 | curl upload returns task_id |
| Perception module | 10 | Video outputs per-frame joint data + auto swing segmentation |
| Kalman filter | 13 | Notebook shows before/after trajectory comparison, RMSE reduction |
| DTW alignment | 16 | Notebook shows alignment path visualization |
| MPC controller | 18 | Notebook shows simulation convergence curve |
| Frontend | 25 | Three-layer report + swing selector renders in browser |
| Integration test | 30 | End-to-end in browser, 5 videos pass, overlay video downloads |
| Deployment | 35 | Accessible via public URL |
| Notebook polish | 42 | Three Notebooks presentable as standalone technical documents |

---

## 8. Dependencies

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

## 9. Resume Description

> **SwingScore — Motion State Estimation & Closed-Loop Control System** | Python · MediaPipe · Kalman Filter · DTW · MPC
>
> Designed and implemented a computer vision-based human motion state estimation and closed-loop control system. Applied Kalman filtering to suppress noise in MediaPipe joint trajectories (RMSE reduced by X%), used wrist velocity peak detection to automatically segment individual strokes from multi-swing videos, used DTW for temporal alignment between user and reference trajectories, and used MPC to generate optimal correction target sequences over a prediction horizon. System architecture directly mirrors the perception → estimation → planning → control pipeline in autonomous driving.

---

## 10. Known Limitations & Future Work

### Current limitations
- System matrices A/B for MPC are manually linearized, not identified from data
- Reference trajectory is extracted from a single expert video; limited sample diversity
- Only supports right-handed players; left-handed requires mirroring
- Swing segmentation relies on wrist velocity threshold; may miss slow or abbreviated strokes
- Requires reasonable video quality; low-light environments reduce MediaPipe detection rate

### v2 directions

**Control architecture**
- System identification from real data to replace manual A/B linearization — fit error dynamics from repeated swing pairs to get a data-driven transition model
- Session-level MPC: change the time step from video frames to training sessions, enabling multi-session correction planning with cognitive load constraints (see Section 3.4)
- Vibrotactile feedback integration: drive wrist or elbow band actuators from MPC correction direction output, achieving sub-50ms closed-loop latency without exoskeleton hardware
- Reinforcement learning to replace MPC as the planning layer — RL-based motion correction is an active research direction and a natural successor once the state/action/reward structure is validated with MPC

**Perception and modeling**
- Extend to backhand and serve motions
- Reference trajectory as a biomechanical range (confidence interval) rather than a single curve, reducing false positives on stylistically valid deviations
- Reference trajectory diversity: aggregate from multiple expert sources rather than a single instructional video
- Left-handed player support via coordinate mirroring

**User-facing**
- Historical comparison and longitudinal progress curves across sessions
- Session-level consistency tracking: DTW distance trend over weeks of training

---

## 11. References

- MediaPipe Pose Tasks API: https://developers.google.com/mediapipe/solutions/vision/pose_landmarker
- dtaidistance (DTW library): https://dtaidistance.readthedocs.io
- FastAPI documentation: https://fastapi.tiangolo.com
- Kalman Filter Tutorial (Roger Labbe): https://github.com/rlabbe/Kalman-and-Bayesian-Filters-in-Python
- Model Predictive Control (Camacho & Bordons)

---

*SwingScore uses tennis forehand analysis as its application domain. The core objective is to implement a complete perception → state estimation → error modeling → control planning technical loop on real data, with direct architectural correspondence to autonomous driving.*