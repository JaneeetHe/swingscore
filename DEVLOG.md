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

## Day 3–5 — Backend Foundation
**Status:** Complete — milestone passed

### What was done
- Identified four gaps in the Day 2 structure and filled them: no DB session
  module, no response schemas, no pipeline orchestrator, no central config
- Implemented the `Task` model and the three API endpoints
- Verified the full request path through Swagger UI at `/docs`

### Files created
- `backend/config.py` — all filesystem paths (absolute, via `pathlib`) and all
  tunable algorithm constants. Single source of truth for parameter changes.
- `backend/database.py` — engine, `SessionLocal`, `Base`, `get_db()`. Holds no
  table definitions, which avoids a circular import with `main.py`.
- `backend/models.py` — `Task` table. Stores the whole analysis result as a JSON
  blob in `result_json` rather than normalising swings into relational tables:
  results are written once and read whole, so joins would buy nothing.
- `backend/schemas.py` — Pydantic request/response models mirroring README §5.
  Deliberately separate from the ORM so internal fields (`video_path`, row ids)
  never reach the client.
- `backend/pipeline.py` — the only module that knows stage ordering. Updates
  `stage`/`progress` in the DB between stages. Algorithm modules stay pure and
  never touch the database.
- `backend/main.py` — three endpoints, CORS for the Vite dev server, `/outputs`
  static mount for overlay videos.

### Milestone verification (Day 5 criterion)
`POST /api/upload` with `test.mp4` returned a `task_id`; polling
`GET /api/task/{id}` returned:

```json
{ "status": "failed", "progress": 5, "stage": "perceiving",
  "error_message": "NotImplementedError: analyzer.extract_landmarks" }
```

The `failed` status is the expected result at this point — all four pipeline
stages were still stubs. What it confirms is that the file was saved to
`uploads/`, the task row was written, the background task fired, progress
reached 5, and the exception was captured rather than leaving the task stuck in
`processing` forever.

### Gotchas
- **venv is not relocatable.** The project folder had been renamed at some
  point; every `.exe` launcher in `venv/Scripts/` hardcodes an absolute path to
  `python.exe` and broke with `Unable to create process`. Workaround is
  `python.exe -m pip` (bypasses the launcher); the clean fix is rebuilding the
  venv, which is what was done.
- **PowerShell activation** needs the `.\` prefix and the `.ps1` extension:
  `.\venv\Scripts\Activate.ps1`. If script execution is blocked:
  `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
- **Do not hand-write `requirements.txt`.** The pinned versions in README §8
  were guesses. Let pip resolve the dependency tree (mediapipe constrains numpy
  tightly), then write the real state back with `pip freeze`.
- Running from inside `backend/` with flat imports (`uvicorn main:app --reload`)
  avoids Windows package-path headaches. No `__init__.py` needed.

### README corrections needed
- §5 result JSON says `status_estimation`; should be `state_estimation`
  (`schemas.py` uses the corrected spelling — README must be updated to match
  or the frontend will bind to the wrong field)
- §8 dependency list is missing `pydantic`

---

## Day 4 — FastAPI Skeleton
**Status:** Complete

### What was done
- Built the FastAPI app with lifespan startup (creates uploads/, outputs/, tables)
- Implemented all three API endpoints plus /health
- Streamed uploads to disk in 1 MB chunks with a 200 MB cap; partial files are
  removed on failure so a rejected upload leaves nothing behind
- Stored uploads under uploads/{task_id}{ext} rather than the client-supplied
  filename, which is untrusted input
- CORS configured for the Vite dev server on port 5173
- Mounted /outputs as static files for overlay video download
- Verified via /docs: upload returns 201 + task_id, progress query returns
  pending/queued/0%, premature result returns 409, unknown task returns 404

### Files created
- `backend/main.py` — FastAPI app and API endpoints

### Bugs hit and fixed
- `RuntimeError: Form data requires "python-multipart"` — the package is not a
  transitive dependency of fastapi and must be installed explicitly; symptom is
  that the server starts fine and only the upload endpoint returns 500
- `TypeError: 'task_id' is an invalid keyword argument for Task` — the Task
  primary key column is `id`, not `task_id`. The API field name `task_id` is
  produced by `to_status_dict()` / `to_result_dict()`, so the DB keeps the
  conventional `id` while the wire format stays as designed

### Notes
- Must launch from inside backend/: `uvicorn main:app --reload --port 8000`
  (imports are `from database import ...`, not package-relative yet)
- A 500 response body only says "Internal Server Error"; the real traceback is
  printed in the uvicorn console, not returned to the client
- /api/result returns 409 while the task is unfinished, 404 only when the task
  does not exist; the frontend needs this distinction to decide between
  "keep polling" and "show error"
- Tasks stay in PENDING after upload — the analysis pipeline is wired in at the
  TODO in upload_video() once Phase 2 lands
- fastapi 0.104.0 pins an older starlette that breaks with httpx >= 0.28;
  pinned httpx==0.27.2 in requirements.txt for Phase 5 integration tests

---

## Day 5 — Phase 1 Milestone
**Status:** Complete

Milestone criteria met ahead of schedule: `curl upload returns task_id`.
Backend foundation (FastAPI + database) is done. Next: Phase 2 perception module.

---

## Day 6 — Perception Module
**Status:** Code complete, not yet validated on real footage

### What was done
- Implemented `backend/analyzer.py`: MediaPipe extraction, gap interpolation,
  swing segmentation, and joint angle computation
- Wired the perceiving stage into `pipeline.py` (no longer raises
  `NotImplementedError`)
- Wrote `backend/diagnose.py`, a read-only inspection pass for landmark quality
  and segmentation decisions
- Ran the module end to end on a placeholder video

### Design decisions
- **Aspect-corrected coordinates.** MediaPipe normalises x and y independently
  to [0,1], which distorts angles on non-square video. Stored coordinates are
  `x_normalised * (width / height)` with y unchanged. This keeps the data
  resolution-independent — so Kalman noise parameters do not need retuning per
  video — while making three-point angle computation geometrically correct.
  Multiply by `height` to recover pixel coordinates for overlay rendering.
- **VIDEO running mode, not IMAGE.** `detect_for_video(image, timestamp_ms)`
  carries tracking state between frames and is visibly steadier on fast motion
  than treating each frame independently. This directly affects the input
  quality the Kalman filter receives.
- **Short gaps interpolated, long gaps left alone.** MediaPipe occasionally
  drops frames during fast motion, and holes break the velocity signal used for
  segmentation. Gaps of ≤5 frames are linearly interpolated and flagged
  (`interpolated: true`, `visibility: 0.0`) so Layer 1 can distinguish them from
  real observations. Longer gaps are genuine tracking losses and are not
  invented.
- **Adaptive segmentation threshold.** `mean + 1.5 * std` of the wrist speed
  signal rather than an absolute value, so the same code works across shooting
  distances and resolutions. Replaced the hand-written peak loop from README
  §3.2 with `scipy.signal.find_peaks` (`height` + `distance` parameters).

### Verification
Pure-logic functions were tested against synthetic data: three injected velocity
peaks segmented correctly, short gaps bridged, long gaps left undetected, angle
computation exact at 90° and 180°, degenerate input returns NaN, all-undetected
input returns an empty list.

Run on the placeholder video (721 frames, 29.63 fps, 1080x1920 portrait):
100% detection rate, 3 segments produced.

### OPEN ISSUE — angle outliers
All three angle series reported `max = 180.0` exactly, and `right_elbow`
reported `min = 4.0°`. An elbow angle of 4° is anatomically impossible (maximum
human flexion is roughly 30–40°), and an exact 180.0 means the two bone vectors
were antiparallel — the cosine was clipped to −1, i.e. the landmarks were
collinear or degenerate.

The likely cause is that MediaPipe never returns "not detected" when a person is
partially out of frame or occluded — it returns low-confidence guessed
coordinates instead. A 100% detection rate therefore does not mean 100% usable
frames.

**This is unresolved and must be settled before Phase 3**, because these frames
would silently corrupt DTW alignment and MPC output. Next session: run
`diagnose.py` and read sections [1] and [2] only.

- If visibility `p05` is low → dirty frames, code is fine, add a visibility
  filter before angle computation
- If visibility stays above 0.9 throughout but the outliers persist → a real bug
  in landmark selection or angle computation, must be fixed immediately

### Note on the test video
The video used was **not tennis footage** — it was an arbitrary human-motion
clip. The "3 swings detected", the truncated third segment, and the 16-second
gap between segments are therefore all meaningless: peak detection finds local
maxima in wrist speed regardless of what the motion is. No segmentation
parameter should be tuned until real footage exists.

The angle outlier issue is *not* affected by this — it is a property of the
coordinate/angle code, not of the video content.

---

## Blockers

1. **No real tennis footage yet.** Needed to tune `SEGMENT_PEAK_STD_FACTOR` and
   the `pre_frames`/`post_frames` window. Requirements: side-on camera (front-on
   loses the depth information the elbow and knee angles depend on), full body
   in frame for the entire stroke, 5–8 continuous forehands unedited, good
   light.
2. **`backend/reference/forehand.json` is still empty**, and both DTW (Day 14–16)
   and MPC (Day 17–18) depend on it. This is data, not code: it requires an
   expert instructional video run through `analyzer.py` to extract angle
   sequences, then calibration against the biomechanical constraints in README
   §3.3 (elbow 130–150° at contact, trunk rotation > 45° at backswing end, knee
   120–140° throughout). **Start this before Day 10 or Phase 3 will stall.**

Neither blocker affects `kalman_filter.py` (Day 11–13) — noise suppression is
validated by RMSE comparison before and after filtering, which works on any
joint trajectory. Development can continue in parallel.

---

## Day 7 — Next Session

- [ ] Run `diagnose.py`, sections [1] and [2] — resolve the angle outlier issue
- [ ] Implement `kalman_filter.py` (12 filters: 6 joints × x,y)
- [ ] Record real forehand footage
- [ ] Begin sourcing the reference trajectory