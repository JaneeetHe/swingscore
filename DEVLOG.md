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

## Day 7 — Angle Outlier Resolved, 3D Angles, Footage Qualification
**Status:** Complete — the Day 6 OPEN ISSUE is closed. Phase 2 is not.

### Summary

The Day 6 angle outliers were not a single bug. Diagnosis across three clips
showed two independent causes, and eliminated the one the Day 6 notes treated
as most likely.

`analyzer.py` and `diagnose.py` were missing from the working tree at the start
of this session (`analyzer.py` was later recovered from git). Rather than debug
code that was not on disk, the diagnostic was rebuilt as a standalone script
that depends only on mediapipe / opencv / numpy and imports no project module.
Its verdict is therefore independent of the code under suspicion.

### Files created

- `backend/diagnose.py` — standalone angle diagnostic. Tests four hypotheses in
  five reported sections. Replaces the lost Day 6 `diagnose.py`; the section
  numbering convention is kept.
- `backend/angles.py` — angle computation from 3D world landmarks, with
  visibility gating, explicit degenerate handling, a per-frame status enum, and
  a quality report.
- `backend/check_gate.py` — runs the Phase 3 admission gate against a real clip.
  Answers "is this footage good enough for DTW", which `diagnose.py` does not.

### Hypotheses tested

| | Hypothesis | Verdict |
|---|---|---|
| H1 | Dirty frames — low-confidence guessed landmarks | **Confirmed**, all clips |
| H2 | Out-of-frame landmarks | Confirmed on portrait only; fixed by landscape |
| H3 | 2D projection collapse | **Confirmed**, all clips |
| H4 | Real bug in landmark selection or dot product | **Eliminated** |

H4 was the hypothesis Day 6 expected to be decisive ("if visibility stays above
0.9 but the outliers persist, a real bug"). It is wrong, and the reason it is
wrong is the substantive finding of this session.

### H3: the 2D angle is not an anatomical angle

MediaPipe's normalised `(x, y)` is a camera projection. When a limb rotates
through the camera axis its projected length collapses and the
shoulder-elbow-wrist triple appears collinear, or folds back on itself, while
the real arm is bent. This produces both Day 6 symptoms — a maximum pinned at
180 and an anatomically impossible minimum — on frames where every landmark is
high confidence.

Decisive frame (web clip, frame 77): all three landmark visibilities are
1.000 / 0.997 / 0.993, and the 2D and 3D elbow angles differ by **114.1°**.
Confidence and correctness are independent. No visibility filter can fix this.

The clean discriminator is limb length. A rigid bone cannot change length, so
the coefficient of variation of a bone's measured length is pure measurement
artefact:

| clip | forearm CV_2D | CV_3D | 2D min/median |
|---|---|---|---|
| portrait self-shot | 0.438 | 0.166 | **0.032** |
| landscape self-shot | 0.364 | 0.208 | **0.111** |
| web slow-motion | 0.442 | 0.192 | **0.172** |

The forearm's 2D projection shrinks to as little as 3% of its own median
length. Thigh and shank stay near CV 0.03–0.11 in both 2D and 3D — legs do not
sweep through the camera axis during a forehand, arms do.

**Decision: joint angles are computed from `pose_world_landmarks` (metric 3D,
hip-centred origin), not from the normalised 2D projection.**

Two consequences that are not obvious:

- The aspect-correction convention (`x * width / height`) is still required for
  overlay rendering and for the wrist-speed signal, but the `analyzer.py`
  docstring claim that it makes "three-point angle computation geometrically
  correct" is false. It corrects non-square pixel scaling; it does nothing about
  depth collapse.
- 3D is not free. On limbs that do not collapse, 3D is *noisier* than 2D
  (upper_arm 0.109 → 0.127; thigh 0.031 → 0.060), because MediaPipe's z estimate
  is its weakest axis. This is a good trade — z noise is a wobble, forearm
  collapse is a catastrophe — but it has a Phase 3 implication recorded below.

### H4 eliminated

Across 420 frames × 3 joints on the landscape clip, computed in 3D:
`saturated = 0`, `out_of_range = 0`, `degenerate = 0`. Elbow 3D minimum is
59.8° (anatomically plausible) against a 2D minimum of 3.10° on the portrait
clip. Nothing lands on exactly 180.0.

The exact-180.0 values reported on Day 6 came from the lost `analyzer.py` and
disappeared with it. Not worth reconstructing.

One Day 6 outlier does have a separate, mundane explanation. `ANGLE_DEFINITIONS`
defines `trunk` as `(right_shoulder, right_hip, right_knee)`. Standing upright,
those three points are near-collinear by construction, so that series
approaching 180° is the definition working as written, not an error. Whether
that definition measures what README §3.3 asks for is a separate question, left
for Day 8.

### Footage qualification

Three clips were run. None is usable as the subject of analysis.

| | portrait self-shot | landscape self-shot | web slow-motion |
|---|---|---|---|
| resolution | 1080×1920 | 1920×1080 | 576×652 |
| fps | 29.41 | 29.00 | 29.43 |
| detection rate | 100% | 100% | 100% |
| wrist visibility p05 | 0.295 | 0.269 | 0.357 |
| wrist visibility **p25** | 0.621 | **0.577** | **0.952** |
| wrist out-of-frame | 5.0% | 0% | 0% |

**Landscape fixed framing, not confidence.** Out-of-frame went to zero and
wrist visibility did not improve — it fell slightly. The working hypothesis that
low wrist confidence was caused by the joint leaving the frame is disproved.
The remaining explanation is motion blur: the wrist is the fastest-moving point
on the body, and at ~29 fps with a phone's default shutter it smears at contact.

The web slow-motion clip supports this. Same nominal frame rate, but each frame
was captured with a short shutter, and wrist p25 jumps from 0.577 to 0.952.
Sharpness, not frame rate, is the causal variable; frame rate is only the
practical lever for shortening the shutter. Shooting in brighter light is a
second lever.

Note: that clip reports 29.43 fps, so it is a *time-stretched* export rather
than a true high-rate capture. Its geometry is trustworthy (angles are
time-independent) but every time-derived quantity in it — wrist speed, peak
spacing, segment windows — is scaled by an unknown factor and must not be used
to tune segmentation.

### Phase 3 admission gate

`check_gate.py` on the landscape clip:

```
joint       usable    sat    oor  lowvis     min  median     max
elbow        0.795  0.000  0.000   0.205    59.8   121.3   176.8
knee         1.000  0.000  0.000   0.000   136.3   152.7   170.1
shoulder     1.000  0.000  0.000   0.000    21.5    41.4   100.9

FAIL - elbow: usable_rate 0.80 too low
```

The failure localises to a single landmark. The knee chain
(hip-knee-ankle) and the shoulder chain (elbow-shoulder-hip) contain no wrist
and are 100% clean; the elbow chain contains the wrist and loses 86 frames.

The headline 0.795 against a 0.85 threshold understates the problem. The
important number is:

```
longest contiguous gated run:  elbow  23 frames (0.79s) starting at frame 73
```

Motion blur peaks when the wrist is fastest, which is contact. The 86 gated
frames are therefore not scattered — they cluster on the contact phase. A
23-frame hole almost certainly swallows a whole contact. DTW would align a
swing with no contact in it, and contact is where README §3.3's primary
constraint (elbow 130–150°) and the largest MPC state weight (Q = 2.0, elbow)
both live. The one joint that fails is the one the analysis is about.

Lowering the threshold to admit this clip would be the wrong fix, and lowering
`--visibility-floor` would be worse: it does not recover information, it lets
guessed coordinates into the series. That is the Day 6 failure mode again.

`PHASE3_GATE` remains provisional. Its three thresholds were chosen before any
real footage existed and are still not validated.

### Repository hygiene

- Deleted: root `swingscore.db` (stale duplicate — the live database had its
  WAL sidecars under `backend/`), `IMG_6028.mov` and `outputs/output.mp4`
  (unrelated to development), `backend/test_db.py` (undocumented, superseded).
- Moved `pose_landmarker.task` from the project root into `backend/`.
- `.gitignore` extended with `*.mov` / `*.mp4` / `*.avi`, `*.db-shm` /
  `*.db-wal`, and `outputs/`. The WAL sidecars had already been committed, so
  `git rm --cached` was needed — `.gitignore` alone does not untrack. The
  sidecars must never be deleted by hand; doing so corrupts the database.

Gotcha worth remembering: the first attempt ran these commands from inside
`backend/`, which created a second `.gitignore` there instead of appending to
the root one, left the video untracked, and failed the `outputs/` untrack.
Repository-level commands belong at the repository root.

### KNOWN REGRESSION — must fix before anything runs

Moving `pose_landmarker.task` broke `config.py`:

```python
POSE_MODEL_PATH = BASE_DIR / "pose_landmarker.task"   # now wrong
```

`extract_landmarks()` will raise `FileNotFoundError` on the next run. Change to
`BACKEND_DIR`. `diagnose.py` and `check_gate.py` are unaffected — they take the
model path as a CLI argument defaulting to the current directory.

Related: `DATABASE_URL` also resolves to `BASE_DIR`, so the root
`swingscore.db` that was deleted was the live database, and the surviving
`backend/swingscore.db*` files are orphans that config never reads. Tables are
recreated at lifespan startup, so no action is needed beyond deleting the
orphans.

### Phase 3 implications

- **Kalman filtering moves to 3D.** README §3.1 specifies 12 filters (6 joints
  × x, y). With world landmarks it is 18 (6 × x, y, z). The three axes must not
  share noise parameters: measurement noise R on z should be set higher than on
  x and y, because MediaPipe's depth estimate is measurably noisier (see the
  CV_2D vs CV_3D comparison above).
- The wrist-speed signal used by segmentation is still computed in the
  collapsed 2D projection, which understates true speed exactly when the wrist
  moves toward the camera. Whether this matters for peak detection is untested
  and needs real footage.

### Blockers (updated)

1. **Still no usable footage of the subject.** Framing is solved; sharpness is
   not. Next attempt: outdoors or otherwise well lit, 60 fps, landscape,
   side-on, whole body in frame for the entire stroke, 5–8 continuous
   forehands. Verify with `check_gate.py` before shooting a full take — the
   number to watch is the longest contiguous gated run, not the overall usable
   rate. Target under 5 frames, which short-gap interpolation can bridge.
   If iPhone slow-motion is used, confirm whether the export preserves the
   capture frame rate or has been time-stretched:
   `python -c "import cv2; c=cv2.VideoCapture('clip.mov'); print(c.get(cv2.CAP_PROP_FPS), c.get(cv2.CAP_PROP_FRAME_COUNT))"`
   and check the implied duration against the real one.
2. **`backend/reference/forehand.json` is still empty.** Unchanged from Day 6.
   The web slow-motion clip is a candidate source — its landmark quality is the
   best of the three (wrist p25 0.952) — but it is only suitable if the player
   in it is demonstrating correct technique, which has not been verified.
3. **Segmentation parameters remain untuned**, and cannot be tuned until (1) is
   resolved. `SEGMENT_PRE_FRAMES` / `SEGMENT_POST_FRAMES` /
   `SEGMENT_SMOOTH_WINDOW` are expressed in frames, so any value found at
   29 fps will be wrong at 60 fps.

### Milestone status

Phase 2 (Day 10, "video outputs per-frame joint data + auto swing
segmentation") is **not met**. Per-frame joint data is produced and the angle
half is now correct and verified. Segmentation runs but is unvalidated on
tennis footage, and no clip has passed the admission gate.

### Day 8 — Next Session

- [ ] Fix `POSE_MODEL_PATH` in `config.py`; delete the orphaned
      `backend/swingscore.db*` files
- [ ] Re-shoot: outdoors, 60 fps, landscape; qualify with `check_gate.py`
- [ ] Review `analyzer.py` against this session's findings — collect
      `pose_world_landmarks` in `extract_landmarks()`, route angle computation
      through `angles.py`, decide the `trunk` definition question
- [ ] Source the reference video for `forehand.json`
- [ ] README corrections outstanding: §4 directory listing omits `config.py`,
      `database.py`, `schemas.py`, `pipeline.py` (and now `angles.py`,
      `diagnose.py`, `check_gate.py`); §5 `status_estimation` → `state_estimation`;
      §8 missing `pydantic`; §3.1 filter count 12 → 18