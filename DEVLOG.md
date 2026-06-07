# SwingScore Development Log

## Day 1 — Environment Setup
**Status:** Complete

### What was done
- Created project folder and virtual environment (Python 3.11.4)
- Installed all core dependencies: mediapipe, opencv-python, numpy, scipy, dtaidistance
- Resolved pip path issue on Windows (used `.\venv\Scripts\pip3.11.exe`)
- Verified MediaPipe with new Tasks API (replaced deprecated `mp.solutions`)
- Ran pose detection on test video: 100% detection rate, 144/144 frames
- Generated `output.mp4` with skeleton overlay to visually confirm joint tracking

### Files created
- `test_env.py` — environment and MediaPipe validation script
- `pose_landmarker.task` — MediaPipe model file (gitignored)
- `output.mp4` — skeleton overlay test output (gitignored)
- `.gitignore`

### Notes
- MediaPipe 0.10.35 uses new Tasks API — `mp.solutions.pose` is deprecated
- Must use `.\venv\Scripts\pip3.11.exe` instead of `pip` on this machine
- Always activate venv before running: `venv\Scripts\activate`

---

## Day 2 — Project Structure
**Status:** Complete

### What was done
- Created full directory structure: `backend/`, `frontend/`, `notebooks/`, `uploads/`, `backend/reference/`
- Created all empty backend files

### Files created
- `backend/main.py`
- `backend/analyzer.py`
- `backend/kalman_filter.py`
- `backend/trajectory_aligner.py`
- `backend/mpc_controller.py`
- `backend/scorer.py`
- `backend/feedback.py`
- `backend/models.py`
- `backend/requirements.txt`

---

## Day 3 — Database Models
**Status:** In progress