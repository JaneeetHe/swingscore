# SwingScore Development Log

## Day 1 — Environment Setup
**Status:** Complete

### What was done
- Created project folder and virtual environment (Python 3.11.4)
- Installed core dependencies: mediapipe, opencv-python, numpy, scipy, dtaidistance
- Verified MediaPipe with the Tasks API
- Ran pose detection on a test video: 100% detection rate, 144/144 frames
- Generated `output.mp4` with skeleton overlay to visually confirm joint tracking

### Files created
- `test_env.py` — environment and MediaPipe validation script
- `pose_landmarker.task` — MediaPipe model file (gitignored)
- `.gitignore`

### Notes
- MediaPipe 0.10.35 uses the Tasks API — `mp.solutions.pose` is deprecated
- Must use `.\venv\Scripts\pip3.11.exe` instead of `pip` on this machine
- Always activate venv before running: `venv\Scripts\activate`

---

## Day 2 — Project Structure
**Status:** Complete

Created the full directory structure (`backend/`, `frontend/`, `notebooks/`,
`uploads/`, `backend/reference/`) and all empty backend files: `main.py`,
`analyzer.py`, `kalman_filter.py`, `trajectory_aligner.py`, `mpc_controller.py`,
`scorer.py`, `feedback.py`, `models.py`, `requirements.txt`.

---

## Day 3–5 — Backend Foundation (Phase 1)
**Status:** Complete — milestone passed ahead of schedule

### What was done
- Identified four gaps in the Day 2 structure and filled them: no DB session
  module, no response schemas, no pipeline orchestrator, no central config
- Implemented the `Task` model, the three API endpoints, and `/health`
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
- `backend/main.py` — three endpoints plus `/health`, lifespan startup (creates
  `uploads/`, `outputs/`, tables), CORS for the Vite dev server on 5173,
  `/outputs` static mount for overlay videos.

### Upload handling
- Streamed to disk in 1 MB chunks with a 200 MB cap; partial files are removed
  on failure so a rejected upload leaves nothing behind
- Stored under `uploads/{task_id}{ext}` rather than the client-supplied
  filename, which is untrusted input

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

### Bugs hit and fixed
- `RuntimeError: Form data requires "python-multipart"` — the package is not a
  transitive dependency of fastapi and must be installed explicitly; symptom is
  that the server starts fine and only the upload endpoint returns 500
- `TypeError: 'task_id' is an invalid keyword argument for Task` — the Task
  primary key column is `id`, not `task_id`. The API field name `task_id` is
  produced by `to_status_dict()` / `to_result_dict()`, so the DB keeps the
  conventional `id` while the wire format stays as designed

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
- Launch from inside `backend/` with flat imports:
  `uvicorn main:app --reload --port 8000`. No `__init__.py` needed.
- A 500 response body only says "Internal Server Error"; the real traceback is
  printed in the uvicorn console, not returned to the client.
- `/api/result` returns 409 while the task is unfinished, 404 only when the task
  does not exist; the frontend needs this distinction to decide between "keep
  polling" and "show error".
- fastapi 0.104.0 pins an older starlette that breaks with httpx >= 0.28;
  pinned httpx==0.27.2 for Phase 5 integration tests.

---

## Day 6 — Perception Module
**Status:** Code complete, not validated on real footage

### What was done
- Implemented `backend/analyzer.py`: MediaPipe extraction, gap interpolation,
  swing segmentation, and joint angle computation
- Wired the perceiving stage into `pipeline.py` (no longer raises
  `NotImplementedError`)
- Wrote `backend/diagnose.py`, a read-only inspection pass for landmark quality
  and segmentation decisions

### Design decisions
- **Aspect-corrected coordinates.** MediaPipe normalises x and y independently
  to [0,1], which distorts angles on non-square video. Stored coordinates are
  `x_normalised * (width / height)` with y unchanged, which keeps the data
  resolution-independent so Kalman noise parameters do not need retuning per
  video. Multiply by `height` to recover pixel coordinates for overlay
  rendering. *(The original note also claimed this makes three-point angle
  computation geometrically correct. **Retracted on Day 7** — see H3.)*
- **VIDEO running mode, not IMAGE.** `detect_for_video(image, timestamp_ms)`
  carries tracking state between frames and is visibly steadier on fast motion
  than treating each frame independently. This directly affects the input
  quality the Kalman filter receives.
- **Short gaps interpolated, long gaps left alone.** MediaPipe occasionally
  drops frames during fast motion, and holes break the velocity signal used for
  segmentation. Short gaps are linearly interpolated and flagged
  (`interpolated: true`, `visibility: 0.0`) so Layer 1 can distinguish them from
  real observations. Longer gaps are genuine tracking losses and are not
  invented.
- **Adaptive segmentation threshold.** `mean + 1.5 * std` of the wrist speed
  signal rather than an absolute value, so the same code works across shooting
  distances and resolutions. Replaced the hand-written peak loop from README
  §3.2 with `scipy.signal.find_peaks`.

### Verification
Pure-logic functions tested against synthetic data: three injected velocity
peaks segmented correctly, short gaps bridged, long gaps left undetected, angle
computation exact at 90° and 180°, degenerate input returns NaN, all-undetected
input returns an empty list.

Run on a placeholder video (721 frames, 29.63 fps, 1080x1920 portrait): 100%
detection rate, 3 segments produced.

### OPEN ISSUE — angle outliers *(closed Day 7)*
All three angle series reported `max = 180.0` exactly, and `right_elbow`
reported `min = 4.0°`. An elbow angle of 4° is anatomically impossible (maximum
human flexion is roughly 30–40°), and an exact 180.0 means the two bone vectors
were antiparallel — the landmarks were collinear or degenerate.

Working hypothesis at the time: MediaPipe never returns "not detected" when a
person is partially out of frame or occluded — it returns low-confidence guessed
coordinates instead, so a 100% detection rate does not mean 100% usable frames.
The stated decision rule was that if visibility stayed above 0.9 while the
outliers persisted, there must be a real bug in landmark selection or angle
computation. **That rule turned out to be wrong** — see Day 7, H4.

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
  five reported sections.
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

H4 was the hypothesis Day 6 expected to be decisive. It is wrong, and the reason
it is wrong is the substantive finding of this session.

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
  overlay rendering and for the wrist-speed signal, but the Day 6 claim that it
  makes "three-point angle computation geometrically correct" is **false**. It
  corrects non-square pixel scaling; it does nothing about depth collapse.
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
that definition measures what README §3.3 asks for is a separate question, still
open.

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

*(Day 8 note: this motion-blur conclusion holds for outdoor tennis footage but
**does not generalise** — indoors the dominant cause is self-occlusion. See
Day 8.)*

That clip reports 29.43 fps, so it is a *time-stretched* export rather than a
true high-rate capture. Its geometry is trustworthy (angles are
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

The failure localises to a single landmark. The knee chain (hip-knee-ankle) and
the shoulder chain (elbow-shoulder-hip) contain no wrist and are 100% clean; the
elbow chain contains the wrist and loses 86 frames.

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

### Repository hygiene

- Deleted: root `swingscore.db` (mistakenly believed to be a stale duplicate —
  it was in fact the live database, see below), `IMG_6028.mov` and
  `outputs/output.mp4`, `backend/test_db.py` (undocumented, superseded).
- Moved `pose_landmarker.task` from the project root into `backend/`.
- `.gitignore` extended with `*.mov` / `*.mp4` / `*.avi`, `*.db-shm` /
  `*.db-wal`, and `outputs/`. The WAL sidecars had already been committed, so
  `git rm --cached` was needed — `.gitignore` alone does not untrack. The
  sidecars must never be deleted by hand; doing so corrupts the database.

Gotcha worth remembering: the first attempt ran these commands from inside
`backend/`, which created a second `.gitignore` there instead of appending to
the root one, left the video untracked, and failed the `outputs/` untrack.
Repository-level commands belong at the repository root.

### KNOWN REGRESSION *(fixed Day 8)*

Moving `pose_landmarker.task` left `config.py` pointing at `BASE_DIR`, which
would raise `FileNotFoundError` on the next `extract_landmarks()` call.
`diagnose.py` and `check_gate.py` were unaffected — they take the model path as
a CLI argument.

Related: `DATABASE_URL` also resolves to `BASE_DIR`, so the root `swingscore.db`
deleted above was the live database, and the surviving `backend/swingscore.db*`
files are orphans that config never reads. Tables are recreated at lifespan
startup, so no action beyond deleting the orphans.

### Phase 3 implications

- **Kalman filtering moves to 3D.** README §3.1 specifies 12 filters (6 joints
  × x, y). With world landmarks it is 18 (6 × x, y, z). The three axes must not
  share noise parameters: measurement noise R on z should be higher than on x
  and y, because MediaPipe's depth estimate is measurably noisier (see the
  CV_2D vs CV_3D comparison above).
- The wrist-speed signal used by segmentation is still computed in the
  collapsed 2D projection, which understates true speed exactly when the wrist
  moves toward the camera. Whether this matters for peak detection is untested.

### Milestone status

Phase 2 (Day 10) is **not met**. Per-frame joint data is produced and the angle
half is now correct and verified. Segmentation runs but is unvalidated on
tennis footage, and no clip has passed the admission gate.

---

## Day 8 — Clip Qualification, Occlusion Root Cause, First Passing Footage
**Status:** Complete — Phase 2 milestone met on a proxy clip. Blockers 1 and 2
remain open.

### Summary

Three things happened, in this order, and the order matters.

First, the parameter system was rebuilt so that no constant silently changes
meaning when the frame rate does. Second, three clips were disqualified by a
check that did not exist yesterday, which is why the fourth clip's numbers can
be trusted. Third, the Day 7 explanation for low wrist confidence turned out to
be wrong on indoor footage, and the correct explanation changes what the
admission gate should be asking.

The Day 7 `POSE_MODEL_PATH` regression is fixed and the orphaned
`backend/swingscore.db*` files are deleted.

### Files created

- `backend/check_clip.py` — container and pixel qualification. Runs before any
  pose model is loaded. Duplicate-frame detection, fps, orientation, duration.
- `backend/overlay_debug.py` — debug overlay video. Joints coloured by
  visibility, plus a whole-clip visibility strip with a playhead.
- `backend/bone_cv.py` — bone-length coefficient of variation, 2D and 3D.

### Files rewritten

`backend/config.py`, `backend/analyzer.py`, `backend/check_gate.py`

---

### The seconds convention

Every duration constant is now declared in SECONDS and converted to frames at
runtime via `frames_from_seconds(seconds, fps)`. Footage moved from ~29 fps to
~58–60 fps this session, which would have quietly halved the meaning of every
frame-count parameter.

The concrete bug this prevented: `interpolate_missing` had a hardcoded 5-frame
gap budget, chosen at 29 fps where it spans 0.17 s. At 60 fps the same 5 frames
span 0.083 s — NARROWER than the admission gate's 0.10 s allowance. The gate
would have declared a gap repairable that interpolation could not bridge.

`odd_frames_from_seconds` was added for smoothing windows. An even-length
moving average shifts the velocity signal by half a frame, which biases every
detected peak in the same direction — a systematic error, and therefore harder
to notice than a random one.

The MPC horizon is deliberately left in steps, not seconds, with the reasoning
recorded in config: in v1 the output is a post-hoc recommendation, so horizon
length affects how much deviation is absorbed into the first step rather than
any physical timing. If session-level MPC is built, one step becomes one
training session and the constant keeps its meaning.

### Kalman noise moved to physical units

The README values (Q=1e-3, R=1e-1) were never checked against data. Read as a
variance in metres, R=1e-1 implies a measurement standard deviation of 0.32 m —
32 cm of jitter on a joint. That is not a description of MediaPipe; it is a
placeholder that survived because nothing had exercised it.

Replaced with `KALMAN_MEASUREMENT_STD_M` (per axis, in metres) and
`KALMAN_ACCEL_STD_M_S2`. Declaring an acceleration standard deviation makes Q
frame-rate independent, since Q is built from dt at runtime:

```
G = [[dt**2 / 2], [dt]]
Q = G @ G.T * KALMAN_ACCEL_STD_M_S2**2
R = [[KALMAN_MEASUREMENT_STD_M[axis]**2]]
```

A raw Q number is not fps-independent: at 60 fps the true per-frame
displacement halves, so an unchanged Q assumes relatively more process noise
and smooths less.

z is set to twice xy, so R_z is 4x R_xy, per the Day 7 bone-length CV
derivation. **A second, independent confirmation arrived today** — see the
camera-angle section.

### Other config changes

- `MIN_LANDMARK_VISIBILITY` split into `VISIBILITY_GATE` (0.5, decides whether
  an angle is computed) and `VISIBILITY_REPORT_FLAG` (0.7, Layer 1 cosmetic
  marker). These were conflated; loosening the report flag would have loosened
  the gate.
- `MPC_Q_WEIGHTS` from a positional list to a dict keyed by joint name, plus an
  explicit `MPC_STATE_JOINTS` tuple. The old `[2.0, 1.5, 1.0]` had its meaning
  only in a comment, so a reordering in `angles.py` would have swapped the
  weights with no error.
- Directory creation moved from import time into `ensure_directories()`, called
  from the `main.py` lifespan hook. config is now a pure constants module that
  standalone scripts can import without side effects or an opencv dependency.
- `ANALYSIS_LONG_EDGE_PX = 1920`. Every frame is downscaled before it reaches
  MediaPipe. Long edge rather than a fixed 1920x1080, because a hardcoded WxH
  would distort non-16:9 input and distortion propagates into angles.

---

### Clip qualification: duplicate frames

New check. A clip that has been time-stretched, speed-ramped, or frame-rate
converted reports a plausible container fps while carrying far fewer unique
moments. The container metadata is fully self-consistent in these cases, so
`ffprobe` alone cannot catch it.

| clip | container fps | duplicate ratio | effective fps | verdict |
|---|---|---|---|---|
| youtubetestvideo1.mp4 | 30.10 | 0.552 | 13.6 | FAIL |
| IMG_7684.mov | 29.43 | 0.635 | 10.8 | FAIL |
| IMG_7701.mov | 59.28 | 0.000 | 59.3 | PASS |
| IMG_7704.mov | 57.50 | 0.000 | 57.5 | PASS |

`IMG_7684.mov` is the Day 7 "web slow-motion" clip under a different filename —
576x652 at 29.43 fps matches exactly. Worth knowing, because it means no new
footage was acquired between Day 7 and today's shoot.

Consequences of admitting such a clip: the wrist-speed signal alternates
between spikes and zeros so peak detection is meaningless; the Kalman velocity
state is dragged toward zero on every duplicated frame; and any frame-derived
segmentation parameter tuned on it is wrong. The duplication run lengths on
youtubetestvideo1 varied (1, 2, 3), so the time sampling is not merely halved
but UNEVEN.

**Limitation recorded in config:** this ratio cannot distinguish a genuine
high-speed capture exported with time stretching from a normal clip slowed by
frame duplication. The former keeps its short shutter and stays sharp. A clip
that fails here still deserves a human look before being discarded as a
REFERENCE source, since angles are time-independent. It is disqualifying either
way for anything time-derived.

`youtubetestvideo1.mp4` was also inspected frame by frame: it is an
instructional clip in which the coach talks and shadow-swings for ~70 frames
while holding a ball, then plays one drop-feed forehand. One real stroke, ~14
unique frames. Not viable as a reference source.

### Debugging detour worth not repeating

`cv2.VideoCapture.isOpened()` returns False for every failure mode and reports
nothing about which one. A missing file and an undecodable codec are
indistinguishable. Time was lost pursuing an HEVC hypothesis when the actual
cause was that the file did not exist yet — an 87 MB import was still in
progress, and iPhone transfers write a temporary name and rename on completion,
so the target genuinely does not exist mid-copy.

`open_video()` now separates: file missing (with the absolute path printed),
file empty, and undecodable-with-an-HEVC-hint. `pipeline.py` should surface
these as distinct `error_message` values — a user whose upload fails deserves to
know which of the three it was.

Related: Windows Explorer was hiding file extensions, so the filename on screen
could not be trusted. PowerShell also uses a backtick, not a backslash, for line
continuation; a pasted multi-line `ffprobe` command failed in a way that looked
like several unrelated errors.

---

### Low wrist confidence indoors is not motion blur

Day 7 concluded that low wrist visibility was caused by motion blur, on the
grounds that a short-shutter clip scored much better. That conclusion does not
transfer to indoor footage.

`IMG_7701.mov` (4K, 59.28 fps, indoor): elbow usable 0.874, but 41 consecutive
gated frames starting at frame 480. Exporting frames from inside the hole showed
them to be **sharp** — pan edges, face, and fabric texture all crisp, no smear
anywhere.

The cause is **self-occlusion**. The wrist passes in front of the torso rather
than the background, and MediaPipe cannot resolve the boundary. It does not
report a miss: detection rate stayed at 100% and zero frames needed
interpolation. It returns inferred coordinates carrying a low visibility score.
This is the Day 6 lesson in a new form — 100% detection does not mean 100%
usable frames.

**This occlusion is structural, not a shooting defect.** A right-handed forehand
crosses the body and finishes near the opposite ear, so in any single-camera
setup the wrist passes behind the torso at some point. Camera placement changes
WHICH phase is occluded, not whether occlusion happens.

On IMG_7701 the hole began 13 frames (0.22 s) AFTER the speed peak — that is
the follow-through, not contact. Contact itself was clean, which is the opposite
of the Day 7 failure where the hole swallowed contact. The current gate cannot
tell these apart, because it has no notion of phase. Recorded as design gap 1.

---

### Camera angle experiment

`IMG_7704.mov` was shot from an oblique (~45°) position instead of side-on.

| | IMG_7701 (side-on) | IMG_7704 (oblique) |
|---|---|---|
| elbow usable_rate | 0.874 | **1.000** |
| longest gated run | 41 frames (0.69 s) | **0 frames** |
| knee / shoulder | 1.000 | 1.000 |
| saturated / out_of_range | 0.000 | 0.000 |

Occlusion eliminated. But visibility is now saturated at 1.000, so it can no
longer discriminate between camera setups — hence `bone_cv.py`.

| bone | 7701 CV_3D | 7704 CV_3D | change |
|---|---|---|---|
| forearm | 0.176 | 0.117 | −34% |
| upper_arm | 0.110 | 0.066 | −40% |
| thigh (control) | 0.091 | 0.033 | **−64%** |
| shank (control) | 0.068 | 0.028 | **−59%** |

**The comparison is confounded.** Legs do not sweep through the camera axis
during a forehand, so their CV reflects only global measurement quality —
distance, framing, lighting, subject size in frame. The legs improved far more
than the arms, which means the second shoot's overall setup was substantially
better and the two variables (angle, setup) were changed together.

Normalising by the control removes the global improvement:

| ratio | 7701 | 7704 |
|---|---|---|
| forearm / thigh | 1.93 | **3.55** |
| forearm / shank | 2.59 | **4.18** |
| upper_arm / thigh | 1.21 | **2.00** |
| upper_arm / shank | 1.62 | **2.36** |

All four roughly doubled. The oblique angle pushes more of the swing onto z,
where MediaPipe is weakest, and visibility is blind to it.

**Decision: use IMG_7704.** What enters the Kalman filter is the absolute value
(0.117), not the ratio, and the data is genuinely cleaner. But the conclusion is
"7704's setup at 45° beat 7701's setup at 90°", NOT "45° beats 90°". Answering
the camera-angle question properly requires holding distance, height, and
lighting fixed and changing only the angle.

Two side findings:

- `upper_arm` 2D min/median rose from 0.330 to 0.755 — the upper arm's 2D
  projection barely collapses at the new angle. That part IS attributable to the
  angle.
- `forearm` 2D min/median is still 0.135, so the forearm still points at the
  camera at some instant and its projection shrinks to 13.5% of its median.
  **No camera angle escapes forearm collapse**, which re-confirms the Day 7
  decision to compute angles in 3D.

The doubled arm/leg ratio is a second, independent line of evidence for the 2x
factor in `KALMAN_MEASUREMENT_STD_M["z"]`, which until now rested only on the
Day 7 2D-vs-3D comparison.

---

### Peak anomaly: root cause was dirty data, not parameters

IMG_7701 reported three speed peaks, two of them 1.03 s apart against a
`SEGMENT_MIN_GAP_SECONDS` of 1.00 — a near miss that looked exactly like a
parameter that needed raising. Peak speeds were 5.32 / 13.03 / 5.19: one peak
2.5x the others, from the same person swinging three times.

On IMG_7704, with zero gated frames:

| | 7701 (dirty) | 7704 (clean) |
|---|---|---|
| peak speeds | 5.32 / **13.03** / 5.19 | 5.66 / 4.45 / 4.34 |
| peak spacing | **1.03 s** / 4.00 s | 4.68 s / 3.83 s |

The anomalous peak and the near-duplicate spacing both vanished. Peak speeds now
span 27%, a plausible spread for three repetitions.

**No segmentation parameter was changed.** Raising `SEGMENT_MIN_GAP_SECONDS`
would have suppressed the symptom and left the cause — inferred coordinates
entering the speed signal — to resurface differently on the next clip.

General lesson: tuning algorithm parameters before validating data quality means
tuning against noise.

`describe_peaks()` was added to `analyzer.py` for exactly this reason. Segment
bounds alone cannot reveal a double-count, because a fixed ±1 s window makes two
nearby peaks overlap into what looks like one long stretch; peak positions,
spacing and speed have to be reported directly.

---

### Architecture change: the gate now runs the production path

`check_gate.py` previously called `diagnose.collect`, which reads frames at
native resolution. The analysis pass downscales to 1920 long edge first, and
landmark stability is resolution-dependent — so the gate was qualifying a
pipeline that is not the one being run.

It now goes through `analyzer.extract_landmarks` plus `interpolate_missing`,
which also means it measures the holes that actually survive interpolation
rather than the raw ones.

`diagnose.py` keeps its independence: it deliberately imports no project module,
which is what makes its verdict trustworthy when the project code is under
suspicion. `check_gate.py` has the opposite job.

**Gate criteria.** Longest contiguous gated run is now a pass/fail criterion
rather than a printed statistic, at `GATE_MAX_CONTIGUOUS_GAP_SECONDS = 0.10`
(3 frames at 29 fps, 6 at 60 fps). On Day 7 the elbow scored 0.795 usable — read
as "nearly good enough" — while the 86 gated frames clustered into a single
23-frame run through contact. The rate criterion alone cannot see this.

`match_joint()` resolves gate joint names ("elbow") against whatever
`angles.py` reports ("right_elbow") by suffix, so a genuine mismatch surfaces as
a missing joint rather than a silent pass.

### analyzer.py substantive changes

Beyond the constant renames:

- **`pose_world_landmarks` are now collected.** The full (33, 3) array and (33,)
  visibility array are stored per frame.
- **Angle computation deleted from this module.** `ANGLE_DEFINITIONS` and a 2D
  `compute_angle` existed here AND in `angles.py`. That duplication is what let
  the 2D version survive after the 3D decision was made. `to_angle_frames()` now
  adapts and delegates. The adapter must emit landmarks keyed BY NAME —
  `angles.py` evaluates `name not in points`, so passing the raw array raises
  numpy's ambiguous-truth-value error.
- **Working-resolution resize**, applied before `aspect` is computed — the
  coordinate convention must be built from the dimensions MediaPipe actually
  saw. `INTER_AREA`, not the default `INTER_LINEAR`: bilinear 2x downscaling
  aliases, and the worst aliasing lands on small fast-moving objects, which is
  exactly the wrist.
- **Speed signal moved to world 3D**, closing the Day 7 open question. Side
  benefit: world landmarks are hip-centred, so whole-body translation drops out
  and footwork does not register as a swing. `SEGMENT_SPEED_SOURCE` allows
  switching back for comparison.

---

### Milestone status

**Phase 2 (Day 10) is MET** — on a proxy clip.

`IMG_7704.mov`: 635 frames, 100% detection, 0 gated frames, 0 interpolated, all
three joint chains `{'ok': 635}`, no saturation, no out-of-range values. Elbow
74.8–173.4 (median 127.6), knee 136.6–166.5, shoulder 21.0–100.6 — all
anatomically plausible. Three swings detected, matching three swings actually
performed.

**Caveat that must not be lost:** IMG_7704 is an INDOOR PROXY — a frying pan
swung on the spot, not tennis. It validates the pipeline, the parameter system,
and the camera-placement approach. It does not close blocker 1. A real forehand
has ground reaction, hip rotation, weight transfer and full extension; the joint
angle curves have a different shape, so segmentation windows tuned here will
need re-tuning on court.

### End-to-end verification — Phase 2 fully delivered

The Day 4 TODO in `upload_video()` was still a comment. The analysis pipeline
had never been enqueued, which is why tasks sat at `queued / 0` forever and why
no signature drift had ever surfaced: the code path had not run since Day 5.

Four bugs found, all predating today's analyzer rewrite:

1. **`db.query(Task).filter(Task.task_id == task_id)`** in `pipeline.py`. The PK
   column is `id`; `task_id` is the wire-format name produced by
   `to_status_dict()`. Day 4 recorded this exact confusion once already. It
   appeared TWICE, including inside the `except` block — so any failure raised a
   second exception that swallowed the first and left the task in PROCESSING,
   which is precisely what that handler exists to prevent.
2. **`task.set_result()` does not exist.** `models.py` has `to_result_dict()`
   for reading but no matching setter, and there is no `result_json` column at
   all: video-level values live in typed columns on `Task`, per-swing values in
   `Swing` rows. The call had simply never been reached before.
3. **`interpolate_missing(frames)`** missing the `fps` argument added when the
   gap budget moved to seconds.
4. **Two disagreeing progress tables.** `models.STAGE_PROGRESS` put FILTERING at
   40; `pipeline.py` entered it at 45. The meaning of the progress bar depended
   on which file you read. `models.STAGE_PROGRESS` is now the single source and
   `pipeline.py` calls `task.set_stage()` rather than assigning status/stage by
   hand.

`main.py` also redeclared `UPLOAD_DIR`, `OUTPUT_DIR`, `ALLOWED_EXTENSIONS` and
`MAX_UPLOAD_BYTES` locally, so config was only nominally the single source of
truth — raising the cap in config would not have changed the endpoint that
enforces it. Now imported from config.

### CORRECTION to Day 7 — the database location

Day 7 recorded that `DATABASE_URL` resolves to `BASE_DIR`, that the root
`swingscore.db` was therefore the live database, and that the
`backend/swingscore.db*` files were orphans config never reads. **All three
statements are wrong.**

`database.py` does not use `config.DATABASE_URL`. It carries its own connection
string pointing at `backend/`. The files under `backend/` were the live database
the whole time; the root file that Day 7 deleted was the stale one, and the
"orphans" deleted on Day 8 were the real thing.

The root problem is that two modules hold different beliefs about where the
database lives, and nothing forced them to agree. Recorded as design gap 5.

### Schema change

Added `Task.perception_meta` (JSON): source and working resolution, rotation
metadata, interpolated frame count. A blob rather than a column each, because
these are diagnostic values read as a group and never filtered on — and because
rotation in particular is worth having on record when an analysis later turns
out to have been computed on an upside-down video.

`init_db()` uses `create_all`, which creates tables but does not alter them, so
the database had to be deleted and rebuilt. Acceptable now; it will not be once
anything is deployed. **Alembic, or at minimum a hand-written migration step, is
required before the Railway deploy in Phase 6.**

Also fixed: `set_stage(TaskStage.DONE)` wrote a naive `datetime.now()` into a
`DateTime(timezone=True)` column. Now UTC-aware. The difference is invisible on
SQLite, which does not store timezones, but would silently shift `completed_at`
by the local UTC offset on PostgreSQL.

### Verification

```
POST /api/upload?perception_only=true  ->  task_id
GET  /api/task/{id}     -> completed / done / 100
GET  /api/result/{id}
```

```
swing_count      3
video_meta       fps 57.50, frame_count 635, detection_rate 1.0,
                 3840x2160 -> 1920x1080, rotation 180, interpolated 0
swings           [17,170]  peak 75
                 [286,439] peak 344
                 [506,634] peak 564
```

Identical to the command-line `analyzer.py` run, frame for frame. The API path
and the CLI path agree — the same input produces the same output, which had
never been checked because the API path had never executed.

Without `perception_only`, the run correctly ends as
`failed / filtering / [filtering] NotImplementedError:
kalman_filter.filter_trajectories`. That is also a pass: failing at the one
unimplemented stage proves every stage before it ran, the same logic as the
Day 5 milestone.

`peak_frame` is now persisted per swing. Segments are a fixed window either side
of a peak, so the peak is the only frame in the window whose position carries
meaning — it is contact. Storing it means Phase 3 does not re-derive it and the
report can label the contact frame without recomputing the speed signal.

### New shooting protocol

- **Leave 2 seconds of idle at both ends of the take.** Swing 3 in IMG_7704 was
  truncated: peak at frame 564, `post` window needs 95 frames, video ends at
  634 — the follow-through is 0.43 s short. DTW handles unequal lengths, but
  this is missing data, not a length difference, and it would make the third
  swing look systematically deviant in the consistency score. Swing 1 came
  within 17 frames of the same problem at the head.
- Camera oblique (~45°) rather than side-on, positioned so that occlusion falls
  on the follow-through rather than contact.
- Camera at chest-to-shoulder height, angled slightly down.
- Shoot 1080p60, not 4K60. The analysis downscales to 1080p anyway, and 4K60
  runs ~6.7 MB/s — a 60-second take would be ~400 MB and exceed
  `MAX_UPLOAD_BYTES`.
- fps dropped to 57.5 indoors — the phone trades frame rate for exposure in low
  light. Outdoors should return to 60. Because all timing constants are in
  seconds, no parameter needs changing.
- Qualify with `check_clip.py`, then `check_gate.py`, before shooting a full
  take.

### Repository hygiene

- Deleted generated artefacts: `hole_*.jpg`, `orient_check.jpg`,
  `overlay_debug.mp4`, `speed.csv`; `.gitignore` extended with those patterns.
- Deleted the orphaned `backend/swingscore.db*` files.
- Kept `IMG_7701.mov` as the side-on baseline for camera comparisons. Without a
  baseline the numbers from a new setup cannot be interpreted.

---

### Design gaps recorded, not yet fixed

1. **The gate has no notion of phase.** Occlusion during follow-through and
   occlusion during contact are treated identically, but contact carries the
   primary biomechanical constraint (elbow 130–150°) and the largest MPC state
   weight. A phase-aware gate would use the detected speed peak as a contact
   anchor and apply a strict limit inside a contact window with a looser
   advisory limit elsewhere. Sketched constants:
   `GATE_CONTACT_WINDOW_SECONDS = 0.25`,
   `GATE_MAX_CONTIGUOUS_GAP_OUTSIDE_SECONDS = 0.50`.
2. ~~**The speed signal does not gate on visibility.**~~ **Closed Day 9** — see
   the Day 9 entry. `compute_wrist_speed` checked only `detected`, which is
   always True. On IMG_7704 this was moot (zero gated frames), but on any clip
   with occlusion the inferred coordinates entered the differencing. This
   caused the 13.03 phantom peak on IMG_7701 and would have recurred on court
   footage, where occlusion is structural.
3. **`PHASE3_GATE` / `gate_for_phase3` in `angles.py` are superseded** by the
   config constants and are no longer called. Either delete them or make them
   read from config — two sources of truth for the same thresholds will drift.
4. ~~**`trunk` is defined as (right_shoulder, right_hip, right_knee)**, which is
   near-collinear standing upright. Open since Day 7; blocks interpretation of
   MPC state vector output.~~ **Closed Day 10** — see the Day 10 entry.
   Redefined as the angle between the shoulder line and the hip line (four
   points: both shoulders, both hips), which required expanding the Kalman
   filter bank to track `left_shoulder` / `left_hip` in addition to the right
   side.
5. **`config.DATABASE_URL` and `database.py` disagree about the database
   path.** `database.py` carries its own connection string pointing at
   `backend/` and never reads the config constant. Day 7 and Day 8 each
   reasoned about which file was live and each got it wrong, in opposite
   directions. `database.py` should read `config.DATABASE_URL`.
6. **`create_all` does not migrate.** Adding `Task.perception_meta` required
   deleting the database. Fine now, impossible after deployment — Alembic or a
   hand-written migration step is needed before Phase 6.

### Blockers

1. **Still no real tennis footage.** *(Resolved Day 9 — see below.)* Framing,
   sharpness, occlusion and clip qualification are all solved — on an indoor
   proxy. The shooting protocol above is now specific enough to execute.
2. **`backend/reference/forehand.json` is still empty.** Unchanged since Day 6.
   Both candidate source clips failed the duplicate-frame check. Angles are
   time-independent, so a time-stretched clip is not automatically disqualified
   as a reference source — but neither candidate has been verified to
   demonstrate correct technique, which is the harder requirement. **DTW cannot
   run without this**, so it blocks Phase 3 as hard as blocker 1.
   **Day 10 update:** a clearly-flagged synthetic placeholder
   (`synthetic_placeholder: true`, with a loud warning printed on every load)
   was generated so the rest of the pipeline could be built and exercised
   end-to-end without waiting on this. That is a testing convenience, not a
   resolution — every DTW distance, deviation curve, and MPC correction
   produced so far is numerically meaningless until a real, verified reference
   swing replaces it.
3. **Segmentation parameters are still untuned.** They produce correct results
   on IMG_7704, but that is a proxy clip; the values remain the Day 6
   placeholders converted to seconds.

### Day 9 — Next Session

- [x] Add visibility gating to `compute_wrist_speed` (design gap 2) — needed
      before any court footage, where occlusion is structural. **Done Day 9,
      regression-clean on IMG_7718 (which has no low-visibility frames to
      exercise it); not yet verified against footage with real occlusion.**
- [ ] Decide on the phase-aware gate (design gap 1)
- [ ] Remove or redirect `PHASE3_GATE` / `gate_for_phase3` in `angles.py`
- [x] Settle the `trunk` definition question — **Done Day 10**, see the Day 10
      entry and the closed design gap 4 above.
- [ ] Point `database.py` at `config.DATABASE_URL` (design gap 5)
- [ ] Add Alembic before the Phase 6 deploy (design gap 6)
- [x] Shoot real tennis footage per the protocol above — **`IMG_7718.mov`,
      Day 9.**
- [ ] Source the reference video for `forehand.json` — still open; a
      synthetic placeholder was added Day 10 to unblock everything downstream,
      see blocker 2 above and the Day 10 entry.
- [x] Start `kalman_filter.py` — **Done Day 10**, expanded to 24 filters (8
      joints × x,y,z, not the 18 planned here) once the trunk redefinition
      required tracking `left_shoulder` / `left_hip` too. Per-axis R from
      `KALMAN_MEASUREMENT_STD_M`, Q from `KALMAN_ACCEL_STD_M_S2` and dt, as
      planned.

### README corrections outstanding *(live list — supersedes earlier copies)*

- §3.1 filter count 12 → 24 (18 was itself already stale — see the Day 10
  entry for why the joint count grew again after the trunk redefinition)
- §3.2 code sample still shows the hand-written peak loop and frame-count
  parameters
- §3.3 / appendix DTW sample code calls `dtw_ndim.best_path(paths)`, which
  does not exist in `dtaidistance==2.4.0` — confirmed by installing the pinned
  version and inspecting `dir(dtw_ndim)` vs `dir(dtw)`. The correct call is
  `dtw.best_path(paths)`. See the Day 10 entry.
- §3.4 MPC sample code declares a rate constraint (`MPC_MAX_RATE_DEG`) in its
  docstring/comments but never actually implements it in the
  `scipy.optimize.minimize` call. See the Day 10 entry.
- §4 directory listing omits `config.py`, `database.py`, `schemas.py`,
  `pipeline.py`, `angles.py`, `diagnose.py`, `check_gate.py`, `check_clip.py`,
  `overlay_debug.py`, `bone_cv.py`, `kalman_filter.py`, `mpc_controller.py`,
  `trajectory_aligner.py`
- §5 result JSON says `status_estimation`; `schemas.py` uses
  `state_estimation`. README must match or the frontend will bind to the wrong
  field.
- §8 dependency list is missing `pydantic`

---

## Day 9 — Design Gap 2 Closed, First Real Tennis Footage Passes Phase 2
**Status:** Complete — Phase 2 (Day 10) milestone now met on real tennis
footage, not just a proxy clip. Blocker 1 from Day 8 is resolved.

### Summary

Two things happened this session: `compute_wrist_speed` was fixed to gate on
landmark visibility (design gap 2, open since Day 8), and the first real
tennis clip — `IMG_7718.mov` — was qualified and run through the full
perception pipeline.

### Design gap 2 closed: visibility gating in `compute_wrist_speed`

Before this fix, the wrist-speed signal only checked
`frames[i]["detected"]`, which self-occlusion frames satisfy — MediaPipe
returns a confident detection carrying an inferred, low-visibility coordinate
rather than reporting a miss (the same "100% detection does not mean 100%
usable frames" lesson from Day 6 and Day 8). Untrusted coordinates entering
the differencing is what produced the 13.03 phantom speed peak on
`IMG_7701.mov` (2.5x the two genuine peaks, from the same swing repeated).

Fix: a position is now trusted only if it is a genuine observation with wrist
visibility >= `VISIBILITY_GATE`, or a short interpolated fill
(`interpolated=True`, already bounded by `MAX_INTERPOLATION_GAP_SECONDS` and
deliberately left untouched — that gap-filling behaviour was validated on
Day 8 and is a separate concern from design gap 2). Untrusted frames become
NaN; `np.diff` propagates NaN into the diff on both sides of an untrusted
frame, so each excluded frame widens the resulting zero-notch by one frame in
each direction. Accepted cost — a short flat notch in the speed signal is a
much smaller failure mode than a fabricated peak.

`detect_swings` and `describe_peaks` both call `compute_wrist_speed`
internally and inherit the fix with no changes of their own.

### Regression check

`IMG_7718.mov` has zero low-visibility frames (see below), so it cannot
exercise the new gating branch — but it is a clean zero-regression check: the
fix must not change anything on a clip where the gate never fires.

| | before fix | after fix |
|---|---|---|
| check_gate.py | elbow/knee/shoulder usable 1.000, 0 gated frames, PASS | identical |
| swing_count | 3 | 3 |
| swing 0 | frames [94, 253], peak 154 | identical |
| swing 1 | frames [339, 498], peak 399 | identical |
| swing 2 | frames [568, 726], peak 628 | identical |

Output is identical, as expected. **This does not verify the gating logic
actually removes a phantom peak** — only that it does not disturb footage
without occlusion. That verification is still open: a future clip with
genuine self-occlusion (structural on a forehand, per Day 8) is needed to
confirm the fix does what it is meant to, rather than being merely inert.

### First real tennis clip: IMG_7718.mov

`check_clip.py`: 3840x2160, 59.98 fps container, 727 frames, duplicate ratio
0.000, effective fps 60.0 — a genuine high-rate capture, not time-stretched.
PASS.

`check_gate.py`: elbow/knee/shoulder all 1.000 usable, 0 saturated, 0
out-of-range, 0 low-vis, longest gated run 0 frames for all three joints.
PASS — the cleanest result of any clip tested to date, real or proxy.

Full perception pipeline via `POST /api/upload?perception_only=true`:
`detection_rate` 1.0, `interpolated_frames` 0, 3 swings detected — matching 3
swings actually performed. Neither end of the take was truncated: swing 0
starts exactly at `peak - pre_frames` (no clipping at the head), and swing 2
ends at frame 726 against an ideal end of 727 (the video has 727 frames,
indices 0–726) — a 1-frame difference, not the multi-frame truncation seen on
Day 8's `IMG_7704` swing 3. The "leave 2 seconds of idle at both ends"
protocol from Day 8 worked.

### Milestone status

**Phase 2 (Day 10) is MET — closed.** The README §7 criterion ("video outputs
per-frame joint data + auto swing segmentation") is now demonstrated on real
tennis footage, which Day 8 explicitly could not claim. Blocker 1 ("still no
real tennis footage") from Day 8 is resolved by `IMG_7718.mov`.

Two things this closure does **not** cover, and should not be read as
covering:

- Segmentation parameters have now been validated on exactly two clips (one
  indoor proxy, one real swing), both the same person and setup. Robustness
  across distance, camera angle, and swing speed is still unverified.
- The visibility-gating fix (design gap 2) is code-complete and
  regression-clean, but its actual effect is unverified — no clip tested so
  far has exercised the gated branch. This is not a blocker for Phase 2
  closure (Phase 2's own milestone does not require it), but it should not be
  treated as "verified" until a clip with real occlusion runs through it.

### Carried forward, unaffected by this closure

Blocker 2 (`backend/reference/forehand.json` still empty) remains open and
blocks Phase 3 DTW work, not Phase 2. Design gaps 1, 3, 4, 5, 6 (phase-aware
gate, dead `PHASE3_GATE` code, `trunk` definition, `database.py` /
`config.DATABASE_URL` mismatch, missing Alembic) are all still open; none of
them block Phase 2's closure.

### Next

- Start `kalman_filter.py` (Phase 3) — does not depend on the reference
  trajectory, so it can proceed while blocker 2 is open
- Source the reference video for `forehand.json` — still the harder of the
  two Phase 3 blockers
- When occluded court footage is eventually shot, use it to actually exercise
  (not just regression-check) the design gap 2 fix

---

## Day 10 — Phase 3 Core: Kalman, MPC, DTW, Trunk Rotation, Full Pipeline Wiring
**Status:** Complete — Phase 3's four remaining stages (filtering, aligning,
controlling, plus their assembly into `run_pipeline`) are code-complete and,
for the first time, verified end-to-end on real tennis footage. Blocker 2
(no real reference video) is still open; a clearly-flagged synthetic
placeholder stands in for it.

### Summary

Four algorithm modules were built and independently validated before being
wired into the pipeline: `kalman_filter.py`, `mpc_controller.py`,
`trajectory_aligner.py`, and a trunk-rotation rewrite inside `angles.py`.
Each was checked against synthetic data or a CLI smoke test on its own,
deliberately before touching `pipeline.py`, because the pipeline was already
known to be blocked on the filtering stage and there was no way to exercise a
newly-wired stage without also exercising every stage before it.

Wiring `_stage_aligning` and `_stage_controlling` into `run_pipeline`,
against real `models.py` JSON-column expectations, surfaced three real bugs —
none of them in the algorithm modules themselves, all of them in the
integration path around them. The first full end-to-end run (all four stages,
real footage, on `IMG_7718.mov`) did not succeed until all three were found.

### Kalman filter bank

`backend/kalman_filter.py`. Constant-velocity model per (joint, axis), Q and R
built from `KALMAN_ACCEL_STD_M_S2` / `KALMAN_MEASUREMENT_STD_M` and the clip's
own dt at runtime — the Day 8 fps-independence decision applied for real
here. Trust criterion: a frame only drives an update step if it is a genuine,
non-interpolated observation with visibility >= `VISIBILITY_GATE`; every other
frame (interpolated fill, low-visibility, undetected) is predict-only. This is
deliberately a different rule from the Day 9 fix to `compute_wrist_speed`,
which trusts short interpolated fills — the wrist-speed signal is a
difference over a short window where a linear fill is a reasonable stand-in,
but a Kalman update is supposed to be correcting the model against a real
measurement, and an interpolated value is not one.

Validated against `IMG_7718.mov` via the module's own CLI:

```
right_shoulder  0.0083
right_elbow     0.0147
right_wrist     0.0275
right_hip       0.0015
right_knee      0.0058
right_ankle     0.0080
```

RMSE (metres) rises hip -> shoulder -> knee -> ankle -> elbow -> wrist, which
is the expected ordering — distal joints move faster and get noisier
measurements. Nothing here required any change once trunk rotation (below)
expanded the tracked set; the two new joints came out equally sane:

```
left_shoulder   0.0082
left_hip        0.0015
```

Both mirror their right-side counterparts almost exactly, which is the
expected result for a person swinging with roughly bilateral posture through
a stance — a useful sanity check that the new filters are not measuring
something different from the old ones.

### Trunk rotation redefined — design gap 4 closed

Design gap 4 (open since Day 7) was that `trunk` was defined as
`(right_shoulder, right_hip, right_knee)`, a three-point angle that is
near-collinear standing upright and therefore did not measure rotation at
all. Fixing it required first reading `angles.py` rather than trusting the
DEVLOG's own prior description of it — the "trunk" key did not exist in
`build_chains()` at all by this point; it had apparently been retired at some
earlier session and never replaced, contradicting what Day 6/7 implied about
it. Always read the file, not the log.

New definition: the angle between the shoulder line (`left_shoulder` ->
`right_shoulder`) and the hip line (`left_hip` -> `right_hip`), which is what
"trunk rotation" actually means biomechanically — how far the shoulders have
turned relative to the hips, not a bent-forward/backward angle at one hip.
This needs four points instead of three, and two of them (`left_shoulder`,
`left_hip`) were not previously tracked at all — only the right side was.

Consequences:
- `config.TRACKED_JOINTS` / `LANDMARK_INDICES` grew from 6 joints (18
  filters, per Day 8) to 8 joints (24 filters).
- `angles.py` gained `compute_trunk_rotation()` and an `ANATOMICAL_RANGE`
  entry `"trunk": (0.0, 120.0)`.
- `compute_series()` now computes `out["trunk"]` per frame alongside the
  existing chains.

Verified on synthetic geometry before touching real data: a square arrangement
of the four points (shoulders and hips parallel) returns 0.0°; rotating the
shoulder pair 45° and 90° relative to the hip pair returns 45.0° and 90.0°
exactly. `MPC_STATE_JOINTS` already included `"trunk"` (config predates this
fix), so `mpc_controller.py` needed no changes at all — it had been carrying
a joint name that `angles.py` could not actually produce for two sessions.

### MPC controller

`backend/mpc_controller.py`. `SwingMPC`, receding-horizon, SLSQP-solved,
linearised `A = I`, `B = -I * dt`. Bounds at `MPC_MAX_CORRECTION_DEG`; a rate
constraint at `MPC_MAX_RATE_DEG` between consecutive horizon steps, which
README §3.4 declares in its docstring but never actually implements in the
`scipy.optimize.minimize` call — a real gap in the README's own sample code,
now added to the outstanding-corrections list above.

Validated via `convergence_demo()`: correction norm 40.336 -> 24.335 over 20
steps; elbow and knee pin at the ±15° bound (large error relative to the small
per-step control authority under `dt`-scaled dynamics), trunk decays out of
the bound as its error shrinks. Matched an independent sandbox re-derivation
exactly before being trusted.

### DTW trajectory aligner

`backend/trajectory_aligner.py`, using `dtaidistance==2.4.0` as pinned in
README §8. `align_trajectories()` computes `dtw_ndim.warping_paths()` then the
best path through them — and here is the second real bug in README's own
sample code: it calls `dtw_ndim.best_path(paths)`, but `dtw_ndim` has no
`best_path` function in this version. Confirmed by installing the pinned
version in a sandbox and inspecting `dir(dtw_ndim)` against `dir(dtw)`
directly rather than guessing from a stack trace. The correct call is
`dtw.best_path(paths)` — `best_path` lives on the single-dimension module and
works fine against the multi-dimensional cost matrix `warping_paths()`
returns.

A second bug was caught during design, not from a runtime error:
`_dense()`, which drops frames unusable for any tracked joint before handing
the series to DTW, must not filter each joint independently. Doing so
produces per-joint lists of different lengths whenever different joints lose
different frames, which breaks the `(T, D)` array DTW needs. Fixed by
computing one shared `keep` index list — a frame survives only if every
joint is usable at that index — applied uniformly across all joints. This is
the same "never invent data" principle Day 6-9 applied to interpolation,
extended to alignment: rather than filling in a plausible value for the
missing joint, the whole frame is dropped from every joint's series so no
comparison is ever made against fabricated data.

Validated via `self_check()` against two synthetic cases: a near-identical
swing (max deviation 2.29°, correctly small) and a deliberately flawed case
with the elbow offset +20° throughout (max deviation 21.35°, correctly large
and correctly localised to the elbow joint). Both PASS.

### Synthetic placeholder reference

Blocker 2 (no verified real reference swing) is still open — see the updated
blocker entry in the Day 8 section. To avoid blocking the rest of Phase 3 on
it, `generate_placeholder_reference()` writes `backend/reference/forehand.json`
with `"synthetic_placeholder": true` and a fixed warning string, and
`load_reference()` prints that warning to stderr on every single load, not
just the first. The goal is that this can never be quietly mistaken for real
data three weeks from now — every number it produces is meaningless until a
real clip replaces it, and the loud warning is meant to make that
impossible to forget mid-debugging, which is exactly what happened during
this session's own diagnosis (see below).

### Pipeline wiring

`_stage_aligning` and `_stage_controlling` implemented in `pipeline.py`,
computing both `state_estimation` (raw vs. filtered trajectories,
`kalman_rmse` as a scalar mean plus a per-joint breakdown) and
`error_analysis` (`dtw_distance`, `deviation_curve`, `max_deviation`,
`alignment_path`, `joints_used`, `joints_excluded`) from the same per-swing
angle-series pass, to avoid computing angles twice. Key names were checked
against `models.py`'s `sync_denormalised_fields()`, which reads
`state_estimation.get("kalman_rmse")` (must be a plain float, not the
per-joint dict) and `error_analysis.get("dtw_distance")` (exact key) —
getting either wrong would not raise an error, it would just leave the
denormalised columns silently null.

`current_error` for `_stage_controlling` is the **mean** deviation per joint
across the full aligned path, not the deviation at a single contact frame.
README §3.4 literally says "current_error: joint angle deviation at CURRENT
FRAME", implying a single instant — but design gap 1 (no phase segmentation)
is still open, so there is no principled way yet to pick which path step is
"contact". Documented in the code as a v1 simplification to revisit once
phase segmentation exists.

### Three integration bugs found getting the first end-to-end run to complete

None of these are in the four algorithm modules above — all three are in how
`pipeline.py` drives them. Finding them took three separate rounds of
diagnosis, and the first two rounds pursued the wrong hypothesis, which is
worth recording so it is not repeated.

**Symptom:** after wiring, a real upload of `IMG_7718.mov` (not
`perception_only`) advanced cleanly through perceiving, filtering and
aligning, then sat at `"status": "processing", "stage": "controlling",
"progress": 85` indefinitely — no error, no CPU usage, no console output
beyond normal request logs.

**Wrong initial hypothesis:** a BLAS/threading deadlock in
`scipy.optimize.minimize` (SLSQP) running inside a FastAPI/Starlette
background-task worker thread on Windows. This looked plausible — 0% CPU
with no error is a classic native-deadlock signature — and both `main.py`
(single-threaded BLAS env vars, set as the literal first lines of the file,
before any other import) and a wall-clock timeout wrapper around the solve
call were added on this basis. Two `py-spy dump` captures, taken while the
task was reportedly still stuck, both showed every thread genuinely idle —
which in hindsight was the correct signal that no deadlock existed, but was
initially read as inconclusive because the symptom so strongly resembled a
hang that "the process finished and nothing is wrong with the threads" did
not seem like a candidate explanation yet.

**Bug 1 (real, worth keeping the fix even though it was not the root cause):**
the timeout wrapper used `with concurrent.futures.ThreadPoolExecutor(...) as
ex:`. Exiting a `with` block on a `ThreadPoolExecutor` always calls
`shutdown(wait=True)`, which blocks until every submitted thread finishes —
including one that is genuinely hung, which would silently defeat the
timeout entirely regardless of the `future.result(timeout=...)` call inside
it. Fixed by managing the executor manually and calling
`shutdown(wait=False)` after a timeout, so a truly hung thread leaks (harmless
— it dies with the process) instead of blocking the caller:

```python
def _solve_with_timeout(mpc, current_error, timeout_seconds=10.0):
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = ex.submit(mpc.solve_dict, current_error)
    try:
        result = future.result(timeout=timeout_seconds)
    except concurrent.futures.TimeoutError:
        ex.shutdown(wait=False)
        raise TimeoutError(f"MPC solve exceeded {timeout_seconds}s ...")
    else:
        ex.shutdown(wait=False)
        return result
```

**Bug 2 (the actual root cause of the "hang"):** `run_pipeline`'s success
path never called `_enter(db, task, TaskStage.DONE)` after the final assemble
loop. Compare the early-exit branch for `perception_only`, which does call
it — the full-run branch simply fell through the bottom of the `try` block
into `finally: db.close()` with no explicit commit and no stage advance.
The MPC solve itself was fast the entire time (matching the independent CLI
verification of `mpc_controller.py`); the task genuinely finished within a
second or two of entering `"controlling"`. Nothing was ever hung. The
database row simply never received the update that would have said so, so it
sat at its last successfully-entered stage forever, and every symptom —
0% CPU, no error, idle threads on every `py-spy` capture — followed from
that. Fixed with one added line after the assemble loop:

```python
        _enter(db, task, TaskStage.DONE)

    except Exception as exc:
```

**Bug 3 (found once Bug 2 got the task to actually complete):** the first
`"completed"` result had all three of `state_estimation`, `error_analysis`
and `control_output` sitting at `{}` for all three swings — the assemble
loop had run, but as a no-op. Cause: `_write_perception` reads `task.swings`
once early on (`for existing in list(task.swings): db.delete(existing)`),
which triggers SQLAlchemy's first, and therefore cached, load of that
relationship for the rest of the session — then adds the new `Swing` rows via
`db.add(swing)` with a plain `task_id=task.id` foreign key, not through the
ORM relationship (`task.swings.append(...)`). Setting a foreign key column
directly does not update an already-loaded parent-side collection cache.
`task.swings`, read again later in `run_pipeline`'s assemble loop, still
returned the stale (empty, pre-insert) collection, so `zip(task.swings,
state_estimations, error_analyses, control_outputs)` iterated zero times —
no exception, since zipping against an empty sequence is valid, just silently
wrong. Fixed by re-querying fresh instead of trusting the cached relationship:

```python
        swings = (
            db.query(Swing)
            .filter(Swing.task_id == task.id)
            .order_by(Swing.swing_index)
            .all()
        )
        for swing, state, error, control in zip(
            swings, state_estimations, error_analyses, control_outputs
        ):
            ...
```

**Lesson, stated generally so it applies next time:** "stuck at a stage with
0% CPU and no error" has (at least) two very different causes that produce
an identical symptom — a genuine deadlock, and a background job that finished
correctly but never told the database. The second is far more common than
the first and far cheaper to check first: it costs one read of the function's
success path, versus BLAS environment variables, a timeout wrapper, and two
administrator-elevated `py-spy` captures. Both fixes (Bug 1's timeout
wrapper, the single-threaded BLAS env vars in `main.py`) are being kept
regardless — they are correct defensive measures even though they were not
what was actually wrong this time — but the next unexplained hang should
check for a missing terminal state-transition before reaching for a
threading diagnosis.

### Verification — first full end-to-end completed run

`IMG_7718.mov`, full pipeline (not `perception_only`):

```
POST /api/upload            -> task_id
GET  /api/task/{id}  (poll) -> processing/perceiving -> ... -> completed/done/100
GET  /api/result/{id}
```

All three swings returned non-empty `state_estimation`, `error_analysis` and
`control_output`. Structure checked field by field:
`raw_trajectories` / `filtered_trajectories` present per joint with
frame-length series of plausible angle values (right elbow roughly 90-160°
across swing 0, consistent with a forehand's backswing-to-follow-through
range); `kalman_rmse` a scalar, `kalman_rmse_by_joint` a per-joint dict;
`dtw_distance`, `max_deviation` (`{"joint": "shoulder", "path_index": 89,
"value": 51.8}` on swing 0), `alignment_path`, `joints_used` =
`["elbow", "knee", "shoulder", "trunk"]`, `joints_excluded` = `[]` — trunk
rotation participated in DTW alignment correctly on its first real-data run;
`control_output.mpc_targets` present for all three MPC state joints with
`current_deviation` and `recommended_correction`, corrections clustered near
the ±15° bound.

**The correction values being pinned near the bound is expected, not a new
bug.** The synthetic placeholder reference holds constant angles (elbow 45°,
knee 45°, shoulder 45°, trunk 30° throughout) that do not resemble a real
forehand's angle curve, so DTW reports large deviations against it and the
MPC controller saturates its per-step correction — exactly the large-error
saturation behaviour independently verified in `mpc_controller.py`'s own
`convergence_demo()`. **None of the numbers in this result are meaningful.**
What is verified is that data flows correctly through all four stages, with
the right shapes and the right keys, on real footage, for the first time.

### Milestone status

Phase 3's core pipeline — filtering, aligning, controlling, and their
assembly into a single completed task — is code-complete and, for the first
time, demonstrated end-to-end on real tennis footage rather than only on
synthetic per-module tests. This is not the same as Phase 3 being *finished*:
blocker 2 (a real, verified reference swing) is still open, `scorer.py` /
`feedback.py` are untouched (`score` stays `{}`), and design gaps 1, 3, 5, 6
are all still open and unaffected by this session's work. Design gap 4
(trunk definition) is closed — see above and the updated Day 8 entry.

### Carried forward, unaffected by this session

Design gaps 1 (phase-aware gate), 3 (dead `PHASE3_GATE` code), 5
(`database.py` / `config.DATABASE_URL` mismatch), 6 (missing Alembic) are all
still open. Blocker 3 from Day 8 (segmentation parameters validated on only
two clips) is also unaffected.

### Next

- Source and verify a real reference video demonstrating correct forehand
  technique for `forehand.json` — the single remaining item that makes every
  number downstream of `_stage_aligning` and `_stage_controlling` meaningful
  instead of a wiring smoke test. This is fundamentally a data-acquisition
  task, not a coding one.
- `scorer.py` / `feedback.py` — `Swing.score` has stayed `{}` through every
  session so far; still out of scope until the reference video makes a score
  meaningful.
- Design gaps 1, 3, 5, 6 remain open; none block further Phase 3 work, all
  are cheap to fix whenever there is a natural gap in the schedule.


## Day 11 — Real Reference, Traceability, Pairwise Consistency, Phase 3 Notebooks
**Status:** Complete — README §7's three Phase 3 milestones (Day 13 / 16 / 18)
are met. The synthetic placeholder is gone. For the first time every number the
pipeline produces is interpretable, and the two that are not trustworthy are
labelled as such rather than being quietly reported alongside the rest.

### Summary

Five things happened, and the order matters because each one made the next one
readable.

First, traceability: a `reference_id` now travels with every result, so a
`dtw_distance` can be tied to the reference that produced it. Second, the
aligner was validated against the real reference for the first time, which also
put a scale on what a distance means. Third, two references were built from real
footage — one professional, one self — and the professional one turned out to
need machinery the self one does not. Fourth, the consistency score was
reimplemented pairwise, because the reference-based version measured the
reference's provenance rather than the player. Fifth, the three milestone
notebooks were written, and two of them found things that no amount of passing
code had surfaced.

Two of this session's findings are negative results and are recorded as such:
bone-length CV does not validate the Kalman filter, and the MPC output's
magnitude is not meaningful over most of its operating range.

---

### Files created

- `backend/build_reference.py` — build `reference/forehand.json` from a
  qualified clip: window, contact, per-phase resample, provenance, and a
  `reference_id`.
- `backend/dedup_frames.py` — remove duplicate frames from a screen-recorded or
  frame-duplicated clip. Writes a `.dedup.json` sidecar with the kept frame
  indices.
- `backend/diff_hist.py` — frame-to-frame difference distribution, used to pick
  a dedup threshold from the data instead of guessing one.
- `backend/plot_angles.py` — the four angle series plus the wrist-speed signal
  for one clip, with automatic verdicts on where contact is and whether the
  takeback is truncated.
- `backend/reference_self_test.py` — feeds the reference back in as the user and
  measures distances for faults of known size. Exit code 0/1, so it can become a
  Phase 5 integration test.
- `backend/run_check.py` — upload, poll, fetch, and print the consistency
  report in one command.
- `make_notebooks.py`, `make_mpc_notebook.py` — generators for the three
  milestone notebooks.
- `notebooks/kalman_validation.ipynb`, `notebooks/dtw_alignment.ipynb`,
  `notebooks/mpc_simulation.ipynb`

### Files modified

`backend/trajectory_aligner.py`, `backend/pipeline.py`, `backend/models.py`

---

### `reference_id`: results that remember what they were computed against

A bare `dtw_distance` of 536.6 says nothing about which reference produced it,
and the reference was always going to change — the window, the sample count, and
eventually the source clip. After any of those changes, old and new results look
identical and are no longer comparable.

The id has two halves and both are needed:

```
Roger-dedup_20260821_f65-172_c132_n200_bdedb62b
└─ label ─┘ └─date─┘ └window┘└contact┘└─n─┘└─hash─┘
```

The readable half encodes the choices a person made. The hash half is taken over
the joint series themselves, and catches what the readable half cannot: the same
CLI arguments produce different numbers whenever anything upstream changes — a
new `angles.py` trunk definition, a different MediaPipe version, a re-cut source.
Hashing the OUTPUT rather than the inputs is what makes the id honest. Verified:
identical inputs give an identical id, and a 1e-7 change to one joint value
changes it.

`pipeline.py` stamps it into every `error_analysis`. Confirmed by re-running
IMG_7718: all three distances came back bit-identical (536.6 / 514.3 / 503.7),
which is the point — adding a key must not perturb a computation.

**Bug found while wiring this.** `load_reference()` ended in
`return data["joints"]`. That was right when joints were all the file held, but
a built reference also carries `reference_id`, `contact_index` and
`phase_bounds`, and all three were being discarded at that boundary — including
the two the phase-split aligner was about to need. Nothing failed: dropping keys
from a dict is not an error, the information simply never arrived. Split into
`load_reference_document()` (whole doc) and a thin `load_reference()` wrapper
that preserves the old behaviour for existing callers.

This is the same shape as design gap 5: two modules holding different beliefs
about the same thing, with nothing forcing them to agree. `build_reference.py`
wrote fields assuming someone would read them; the loader read one key.

---

### Sourcing a professional reference

Three screen recordings of Federer practice footage were qualified. All failed
`check_clip.py` (duplicate ratio 0.27–0.34, uneven run lengths 1/2/3/5) because
screen-capturing at 30 fps a video playing at ~21 fps necessarily repeats
frames. Angles are time-independent, so per Day 8's recorded limitation a
duplicate-frame failure does not disqualify a REFERENCE source; it disqualifies
anything time-derived.

`dedup_frames.py` was written to strip the repeats. **The first threshold was
wrong and `check_clip.py` could not detect it.** dedup reported dropping 0.391
against check_clip's 0.344 on the same clip — the two modules disagreed about
what counts as a duplicate, because dedup used `INTER_AREA` (matching
`analyzer.py`'s downscale) while the measurement that set the threshold had used
`INTER_LINEAR`. Median frame difference moved from 1.141 to 0.617, so a
threshold of 0.5 went from 44% of the median to 81% and started eating real
frames. A `check_clip` ratio of 0.000 does not prove the threshold was right:
cutting harder only makes that number look better. **It is blind to
over-removal.** `diff_hist.py` was added so the threshold is read off the
distribution. Settled at 0.30, keeping 187 of 274.

Recorded as **design gap 7: `dedup_frames.py` and `check_clip.py` use different
duplicate criteria.** dedup should reuse check_clip's own predicate.

`check_gate.py` on the deduplicated clip: elbow / knee / shoulder / trunk all
`usable 1.000`, zero gated frames, zero interpolated. The cleanest gate result
of any clip to date, and the first where trunk participated. `bone_cv.py` put
forearm CV_3D at 0.151 — second best in project history behind IMG_7704's 0.117,
and this time the leg controls barely moved (thigh 0.036 vs 0.033), so unlike
Day 8's comparison the arm numbers are attributable rather than confounded.

---

### The wrist-speed signal is invalid on a deduplicated clip

`plot_angles.py` reported the speed peak at frame 174 of 187. Frame-by-frame
inspection of the source (dedup indices mapped back through the kept-index list)
showed frame 174 to be deep follow-through — racket behind the head. **Contact
was at frame 132**, confirmed visually in `overlay_debug.py`, where the overlay
reads `wrist speed 0.88` — one of the lowest readings in the clip, at the moment
the wrist is fastest.

The peak was off by 42 frames, and the direction was inverted: the true contact
read 0.88 while a spurious peak read 4.4.

Two causes, both traceable to deduplication:

1. **Uneven time sampling.** Surviving frames are separated by 1, 2 or 3 source
   frames, so frame-to-frame displacement is decoupled from true speed.
   `compute_wrist_speed` divides by a nominal `dt` and cannot know this.
2. **Unstable landmarks at high visibility.** Frames 174–186 show the elbow
   swinging 35° in two frames — anatomically impossible. Visibility stayed
   1.000 throughout, so the Day 9 visibility gate never fired.

The second is the substantive one. Recorded as **design gap 8: phantom speed
peaks arise from high-visibility unstable coordinates and from uneven time
sampling, neither of which visibility gating can see.** Day 9's fix addressed
only the low-visibility cause and remains, as that entry itself noted, unverified
against real occlusion. A bone-length jump criterion — a rigid segment cannot
change length — would catch what visibility cannot, the same discriminator
`bone_cv.py` already uses.

The available repair is cheap and not yet done: `dedup_frames.py` already writes
`kept_frame_indices`, so the true elapsed time per frame pair is known. Using
`np.diff(kept)/source_fps` instead of a nominal `dt` would make the speed signal
correct on deduplicated clips.

Consequence for this session: `build_reference.py` takes the window and contact
as ARGUMENTS and never calls `detect_swings`. Sourcing a reference is an n=1
offline task, and a human index beats a detector known to be wrong on this input.

---

### Reading the angle curves changed the diagnosis twice

`plot_angles.py` on `Roger_dedup.mp4` showed trunk flat at 8–11° for frames
0–75, rising to a 29.3° peak at frame 121, then falling. Shoulder bottomed at
16.3° at the same frame.

Shoulder and hip lines near-parallel through the opening 75 frames means the
torso has not begun to turn — **that is not takeback, it is a neutral stance.**
The real takeback is 75→121 and it was fully captured. The earlier conclusion
that the reference was "missing its takeback" was wrong: the window simply
included dead time before the stroke.

Window settled at `[65, 172]`, contact 132. Trunk median rose from 12.9 (whole
clip) to 16.4 (window) while the peak stayed at 29.1 — the neutral stance was
removed and the coil was kept, which is exactly what the trim was supposed to do.

The tail was cut at 172 because 174 onward is the unstable-landmark region. This
costs some follow-through: elbow's minimum of 114.0 sits at the window's end, so
the true minimum is outside it. Recorded so it is not later mistaken for a bug.

**README §3.3 cannot be validated against this reference.** Its three
biomechanical constraints, checked against the trimmed window:

| constraint | measured | |
|---|---|---|
| elbow 130–150° at contact | 114.0–160.7, median 152.7 | consistent |
| trunk rotation > 45° at backswing end | **max 29.1°** | fails by half |
| knee 120–140° throughout | 114.1–154.5 | mostly outside |

Three candidate explanations, not separated: MediaPipe systematically
underestimates axial rotation (it lives mostly on z, its weakest axis, per Day 7
and Day 8); the four-point trunk definition mixes rotation with lateral tilt and
forward bend, which `angles.py`'s own docstring admits; or §3.3's numbers are
placeholders like §8's pinned versions turned out to be. Untouched.

---

### The professional reference needs subsequence alignment

Against `Roger-dedup_20260821_f65-172_c132_n200_bdedb62b`, IMG_7718's three
swings scored 536.6 / 514.3 / 503.7, with `max_deviation` at shoulder ≈ −50° and
path indices 195 / 215 / 214 — the tail, in all three.

The first diagnosis was that the phase ratio was to blame: the reference is
62/38 takeback/follow-through, the user segments are 38/62. **Controlled
experiments on synthetic curves disproved this:**

| case | distance |
|---|---|
| ratio differs, endpoints identical | 4.4 |
| ratio differs AND the user runs past the reference's end | 291.6 |

DTW absorbs a ratio difference almost for free — that is what it is for. And
contact-anchored phase splitting does not help the second case at all: whole
291.630, split-and-recombined 291.630, identical to three decimals.

The real cause is **endpoint mismatch**. The reference stops at deep
follow-through (shoulder ≈ 78°); the user's segment continues to recovery
(shoulder ≈ 27°). DTW's endpoint constraint forces those two poses together, and
the user's entire recovery is crushed into the reference's last sample. That is
precisely the `[103,162] … [122,162]` structure the alignment paths showed, and
precisely where `max_deviation` landed.

Stated structurally: the reference covers the stroke; the user's segment covers
padding + stroke + padding. **This is subsequence alignment, not whole-sequence
alignment.**

Three candidate fixes were tested:

- **psi endpoint relaxation.** `dtaidistance==2.4.0` accepts `psi` despite an
  opaque `(*args, **kwargs)` signature, and accepts a 4-tuple for asymmetric
  relaxation. Slot order was determined empirically rather than from docs:
  `(s1_begin, s1_end, s2_begin, s2_end)`. It works, but distance falls
  monotonically with psi and never plateaus (603.6 → 475 → 385 → 310 → 252 for
  psi 0/30/60/90/120), so there is no principled stopping point and **a large
  enough psi can always clip away the worst part of a swing.** Rejected as a
  scoring mechanism.
- **Contact-anchored phase split.** Does not address this problem, as above.
  Still worth building later for a different reason: it would give
  `_stage_controlling` a real contact frame instead of the full-path mean that
  README §3.4 explicitly does not ask for.
- **Pose-matched trimming.** The reference's first and last samples each define
  a pose in 4-D joint-angle space; find the nearest-matching user frame on the
  correct side of contact. No magic constant, and it is robust to the
  reference's unknown slow-motion factor because poses are time-independent —
  the property Day 7 bought by moving to world landmarks. Distance 603.6 → 330.2
  on the synthetic test. Head matched within 1 frame; the tail overshot by 17 of
  99 padding frames, because the recovery ramp passes near the reference's final
  pose on its way to neutral. A window of poses plus a direction check would be
  more robust than the single-point match tested.

**Chosen but NOT yet implemented.** Two consequences to record before it is:
the trimmed window must be persisted and drawn in the overlay, because a
mis-trim is only detectable by eye; and it makes the reference's boundaries the
definition of "a stroke", so changing the reference window moves every user's
trimmed window and invalidates historical comparison — which is what
`reference_id` exists for.

---

### Switching to a self-reference, and what it proved

Rather than block on subsequence alignment, a second reference was built from
IMG_7718 swing 0 (`[94, 253]`, contact 154) —
`img7718-s0_20260821_f94-253_c154_n200_0fa37a95`. Swing 1 was rejected for a
single-frame 31° elbow jump (140.89 → 109.92 → 122.53, visibility 1.000
throughout — design gap 8 again); swing 2 for ending one frame from the clip end.

Because a self-reference is cut by the same `detect_swings` code with the same
`pre`/`post` parameters, both series start and end in a neutral stance. The
endpoint mismatch does not arise, and no subsequence machinery is needed. Its
contact index is also trustworthy: duplicate ratio 0.000 means the speed peak is
valid on this clip, unlike Roger.

| | Roger reference | self-reference |
|---|---|---|
| swing 0 | 536.6 | **29.4** |
| swing 1 | 514.3 | 101.5 |
| swing 2 | 503.7 | 94.8 |
| max_deviation | shoulder ≈ −50°, path tail | shoulder 7.9 / 17.0, elbow 13.4, path middle |

**Roughly 90% of those earlier distances was endpoint artefact, not technique
deviation.** That is now measured rather than argued.

Swing 0 at 29.4 is an end-to-end identity test — the reference was extracted
from it, so this is the residual of the full chain: extract → Kalman → angles →
`_dense` → align. It is not zero because the reference is resampled to 200 points
while the segment is 160 frames. **It is the noise floor: a distance below ~30 is
indistinguishable from a perfect match**, and every other number should be read
against it.

Both references are kept: `reference/forehand_roger.json` (correctness, blocked
on subsequence alignment) and `reference/forehand_self.json` (currently active).
Switching is a file copy; `load_reference_document` already takes a path.

---

### Consistency, reimplemented pairwise

The self-reference exposed that `consistency_score` was measuring the wrong
thing. Against Roger it was 518.2 with cv 3.2%; against the self-reference the
three distances were 29.4 / 101.5 / 94.8 and cv jumped to **52.9%**.

Neither number described the player. The 3.2% was three swings sharing a common
~500 artefact that diluted their real differences. The 52.9% described the fact
that the reference came from swing 0.

README §2 defines the score as "the mean DTW distance across all swings,
measuring stroke repeatability". **Those two halves cannot both be implemented.**
The mean-to-reference is dominated by how far the player is from the reference;
it scores two mutually-identical swings badly if both differ from it, and it
collapses entirely when the reference is one of the swings being scored.

`pairwise_distances()` computes DTW between every pair of swings instead.
Independent of whether the reference is correct, present, or drawn from this
video. Results:

```
        0      1      2
  0     .   91.17  85.21
  1  91.17     .   87.59
  2  85.21  87.59     .

pairwise    n=3  mean 87.99  cv 0.0341
to_ref      n=3  mean 75.24  cv 0.5294
```

**3.4% is the project's first genuinely unbiased number.** Both are reported —
pairwise as repeatability, to_reference as accuracy — with the caveat attached
that a self-derived reference makes one swing's accuracy meaningless by
construction.

Internal cross-check: swing 1 and 2's to_ref (101.5 / 94.8) exceed their pairwise
distances to swing 0 (91.17 / 85.21) by a consistent ~11%, which is the
160-frame-vs-200-sample path-length difference. Three independent computations
agreeing.

Stored row-wise inside each swing's existing `error_analysis` JSON column, so no
column was added and no migration was needed — design gap 6 did not bite. `O(n²)`
solves, capped at 12 swings, returning an empty matrix rather than a silently
truncated one beyond the cap, and `None` rather than 0.0 where a pair cannot be
aligned.

---

### Notebooks: Phase 3 milestones met, and two negative results

README §7's Phase 3 acceptance criteria are notebooks, not passing code. All
three now exist and run against live data.

#### Kalman (Day 13 milestone) — the validation is negative

There is no ground truth, so "RMSE reduced by X%" as README §9 words it cannot
be computed. The reported `kalman_rmse` is the mean displacement between raw and
filtered — how far the filter MOVED the data, not how much error it REMOVED. A
filter that flattened everything to a line would score large and be worse.

Displacement ordering is correct and reassuring: hip 1.5 < knee 5.8 < ankle 8.0
< shoulder 8.2/8.3 < elbow 14.7 < wrist 27.5 mm. Left and right sides match to
0.1 mm, which is a good sign that independent filters on a roughly symmetric
posture agree.

The falsifiable test used a physical invariant instead: **a bone cannot change
length**, so all measured variation in it is error with a known correct answer of
zero. Result:

| bone | CV raw | CV filtered | change |
|---|---|---|---|
| forearm | 0.0915 | 0.0930 | +1.6% |
| upper_arm | 0.0629 | 0.0665 | **+5.7%** |
| thigh | 0.0296 | 0.0302 | +2.0% |
| shank | 0.0512 | 0.0515 | +0.6% |

**All four got slightly worse. By this criterion the filter does not remove
measurement noise.**

The cause is structural: 24 independent 1-D filters, one per (joint, axis), with
no inter-joint coupling and no skeleton model. Two endpoints smoothed
independently, with slightly different gains and phase lags, make the distance
between them marginally less consistent. Preserving a rigid-body constraint would
require coupled filters, which this design does not have.

What this does and does not show. It does not show the filter is useless: it
shows that on this criterion, with these parameters, on this clip, there is no
improvement. Bone length measures the DIFFERENTIAL component of the noise;
common-mode jitter cancels out of a length and was never visible there, and
common-mode is much of what the filter removes. The pipeline consumes ANGLES,
not lengths, and the task-level evidence is positive (self-alignment residual
29.4, pairwise cv 3.4%) — but that evidence does not isolate the filter's
contribution, because no run has been done with filtering disabled.

Two follow-ups worth doing: compare the distribution of |second difference| of
the angle series before and after, which measures high-frequency noise in the
quantity actually consumed; and sweep `KALMAN_MEASUREMENT_STD_M`, which Day 8
derived from physical units but never calibrated against data.

#### DTW (Day 16 milestone) — strong positive

The alignment path crosses the reference's contact sample (75) at user frame
≈ 64. Swing 1's segment is `[339, 498]` with peak 399, so its true contact is at
relative frame 60. **DTW matched the two contacts to within 4 frames while having
no knowledge of where contact is** — it sees only four angle curves, and the
instant emerges from their shape. That is stronger evidence of semantic
correctness than the identity test, which is a trivial case.

Peak deviations cluster: elbow +15.9 at step 86, shoulder +17.0 at step 85,
trunk +4.3 at step 90 — all three upper-body joints within five steps of each
other, at roughly the path position where the reference's contact sits.
Deviation has phase structure, and `max_deviation` currently reports a single
global extremum that discards it. Direct support for design gap 1.

Elbow's deviation is bipolar (−10° early, +16° at contact), so it is a
phase-dependent pattern rather than a constant offset — the two swings differ in
timing structure, not just magnitude.

Known-fault calibration against the self-reference: identity ~0, +5° elbow ~63,
+20° elbow ~253, +10° all joints ~272. Observed 29 / 101 / 95 sits between the
5° and 20° faults, roughly a uniform 8° elbow error — though it is not uniform,
it is a 16–17° spike at contact plus small deviations elsewhere. **The scale is
reference-specific and must be recomputed when the reference changes.**

#### MPC (Day 18 milestone) — the "convergence curve" is a saturation curve

The rollout from a large error (‖e₀‖ = 38.1) is a straight line: every joint
pinned at ±15°, 21% of the error removed in 20 steps, and extrapolating to zero
would take ~95 steps. Nothing is converging; a fixed quantity is subtracted each
step. A small-error rollout (‖e₀‖ = 4.2) is visibly convex and removes 52% —
that is what the controller looks like when it is actually controlling.

**The analytic prediction in the first draft of this notebook was wrong.** It
gave the saturation threshold as the error the horizon can absorb:

```
N * u_max * dt = 10 * 15 * (1/60) = 2.50 deg
```

The measured knee is at **5.86°**, a factor of 2.3 out. The prediction assumed
the solver drives error to zero as fast as the bounds allow. It does not — it
minimises a weighted sum of state and control cost, so saturation begins where
the unconstrained optimum first exceeds the bound: `u_max / K`, with K = 2.56
fitted from the linear region. Both numbers are real and mean different things:

| | value | meaning |
|---|---|---|
| `N·u_max·dt` | 2.50° | above this the horizon cannot remove the error even at full effort |
| `u_max/K` | 5.86° | above this the first action pins and the magnitude carries no information |

Between them the controller reports a meaningful magnitude for a plan it cannot
execute within its own horizon.

**Why this hid for two sessions.** Every deviation produced while the reference
was a placeholder, and later while it was Roger without subsequence alignment,
was far above 5.86°. All three joints pinned in every run and the cause was read
as "the reference is wrong" — which it also was. Only after the self-reference
brought deviations below a degree did the controller enter its linear region.
Two true explanations, the smaller invisible behind the larger. Generalised: a
symptom fully accounted for by one known fault is not evidence that a second
fault is absent.

Recorded as **design gap 9: the MPC magnitude is meaningless above ~5.86° of
deviation.**

#### A second, independent MPC finding: the output's units

`B = -I·dt` makes `e_{k+1} = e_k - dt·u`, so **`u` is a rate, not an angle**. The
pipeline publishes it straight out of the solver in degrees, and README §5's
result structure is a plain angle target (`{"target": 145, "current": 118,
"delta": 27}`).

Measured across frame rates for an unchanged 3° deviation:

```
fps  30    u = 10.95 deg    u*dt = 0.365 deg
fps  60    u =  7.68 deg    u*dt = 0.128 deg
fps 120    u =  4.31 deg    u*dt = 0.036 deg
```

Both columns move, in opposite directions. The published number varies 2.5x
across the range; the change the model actually makes varies 10x. The effective
gain itself depends on dt (K = 3.65 / 2.56 / 1.44), because a smaller `B` means a
unit of control does less while `R` still penalises it, so the cost-optimal `u`
shrinks. **The same swing analysed at a different camera frame rate produces a
different recommendation.**

Recorded as **design gap 10: the MPC output's units do not match the report
contract, and its magnitude depends on frame rate.**

Day 8 solved this exact class of problem for the Kalman filter — declare an
acceleration standard deviation, build Q from dt at runtime, and the result is
frame-rate independent. MPC never received the same treatment. And Day 8's own
note says the horizon is deliberately dimensionless because v1's output is a
post-hoc recommendation — which contradicts `B` carrying `dt`. The clean
resolution is `B = -I`, making `u` an angle correction directly, matching the
report contract and removing fps from the result. Not done: it changes every MPC
number and deserves its own scheduled decision with the current baseline recorded
first.

Cost weights behave correctly: at equal 3° errors, u = −7.68 / −5.98 / −4.14 for
elbow / knee / trunk, matching the Q ordering 2.0 / 1.5 / 1.0. Note the response
is sub-linear in Q (ratios 1.86 / 1.44 / 1.00 against 2.0 / 1.5 / 1.0), so
doubling a weight does not double its correction.

---

### Two process mistakes worth recording

**A `str_replace` clobbered a function definition and syntax checking missed
it.** Inserting `_consistency_score` used `def _solve_with_timeout(...)` as the
anchor and replaced that line instead of inserting before it. The orphaned body
still parsed — an indented block is syntactically legal — so `ast.parse` passed
and the failure only appeared at runtime as
`NameError: name '_solve_with_timeout' is not defined`, at the controlling
stage. **Checking that a file parses is not the same as checking that its symbols
survive.** Subsequent edits verify the module-level function list.

The error path behaved well: `failed / failed / 100` with
`ERR: [controlling] NameError: ...`, naming both the stage and the exception.
That is Day 10's `except`-block fix working.

**Two data shapes for the same concept.** The Kalman notebook assumed
`f["world"]` and `f["world_filtered"]` were symmetric. They are not:

```
f["world"]           (33, 3) numpy array, indexed by MediaPipe landmark index
f["world_filtered"]  dict keyed by joint name
```

`to_angle_frames()` is the adapter for the first, and Day 8 recorded why it
exists — `angles.py` indexes by name and the raw array triggered numpy's
ambiguous-truth-value error. Same trap, same numpy error family, one session
later. Two semantically parallel fields on the same record use different indexing
schemes with nothing signalling it.

---

### Milestone status

**README §7 Phase 3 milestones are MET:**

| Day | criterion | status |
|---|---|---|
| 13 | Kalman notebook, before/after + RMSE | met — includes a negative result |
| 16 | DTW notebook, alignment path visualisation | met |
| 18 | MPC notebook, simulation convergence curve | met — includes two limitations |

**Blocker 2 is downgraded, not closed.** The synthetic placeholder is gone and
both references are built from real footage. But the active reference is a
self-baseline that makes no claim about correct technique, and the correctness
reference cannot be used until pose-matched trimming exists. Suggested README §10
wording:

> v1 ships two references. `forehand_self.json` (IMG_7718 swing 0) is a
> self-baseline: it validates the pipeline end to end and measures
> repeatability, and makes no claim about correct technique.
> `forehand_roger.json` is derived from professional footage and is the
> correctness reference, but the user's segment carries neutral padding the
> reference does not, so it needs subsequence alignment before its deviations
> mean anything.

Not met and unchanged: `scorer.py` / `feedback.py` untouched, `Swing.score` still
`{}`. Design gaps 1, 3, 5, 6 open and unaffected.

---

### Design gaps

1. **The gate has no notion of phase.** Open since Day 8. The DTW notebook now
   adds evidence: peak deviations for all three upper-body joints cluster within
   five path steps of contact, and `max_deviation` reports a single global
   extremum that discards that structure.
2. ~~speed signal does not gate on visibility~~ **Closed Day 9**, but see gap 8:
   the fix addressed only one of the causes.
3. **`PHASE3_GATE` / `gate_for_phase3` in `angles.py` are superseded** and still
   uncalled. Unchanged.
4. ~~trunk definition~~ **Closed Day 10.**
5. **`config.DATABASE_URL` and `database.py` disagree.** Unchanged. The
   `load_reference()` bug this session is the same shape.
6. **`create_all` does not migrate.** Unchanged. Both this session's schema
   additions went into existing JSON columns specifically to avoid it. Alembic
   is still required before the Phase 6 deploy.
7. **`dedup_frames.py` and `check_clip.py` use different duplicate criteria.**
   dedup should reuse check_clip's predicate.
8. **Phantom speed peaks from high-visibility unstable coordinates and from
   uneven time sampling.** Neither is visible to visibility gating. A
   bone-length jump criterion would catch the first; using
   `kept_frame_indices` for true elapsed time would fix the second.
9. **MPC magnitude is meaningless above ~5.86° of deviation.** Measured, not
   assumed.
10. **MPC output units do not match the report contract, and the magnitude
    depends on frame rate.** `u` is a rate; the report publishes an angle.

### Blockers

1. ~~No real tennis footage~~ **Resolved Day 9.**
2. **Reference is a self-baseline.** Downgraded from "no real reference". A
   professional reference exists and is qualified, but needs pose-matched
   trimming before its numbers mean anything.
3. **Segmentation parameters validated on few clips.** Unchanged.

### Next

- Pose-matched trimming, so `forehand_roger.json` becomes usable. Validate the
  trim points on IMG_7718's three segments in a standalone probe before touching
  `pipeline.py` — the same module-first order used on Day 10.
- Persist the trimmed window and draw it in the overlay. A mis-trim is only
  detectable by eye.
- Design gap 10 needs a decision before any MPC number is quoted anywhere.
  Record the current baseline first.
- `scorer.py` / `feedback.py`. `pairwise` cv is the first input that is both real
  and unbiased, so a score is finally defensible.
- Second-difference test for the Kalman filter, and a `KALMAN_MEASUREMENT_STD_M`
  sweep. The current validation is negative and unresolved.

### Reference and baseline record

```
active      img7718-s0_20260821_f94-253_c154_n200_0fa37a95
            IMG_7718.mov swing 0, frames [94,253], contact 154, 200 samples

archived    Roger-dedup_20260821_f65-172_c132_n200_bdedb62b
            Roger_dedup.mp4 frames [65,172], contact 132, 200 samples
            (Federer practice, screen recording 113737, dedup threshold 0.30)

IMG_7718 against the active reference:
  to_reference   29.41 / 101.50 / 94.80      mean 75.24   cv 0.5294
  pairwise       91.17 / 85.21 / 87.59       mean 87.99   cv 0.0341
  noise floor    ~29 (self-alignment residual)
  scale          +5 deg elbow ~63,  +20 deg elbow ~253,  +10 deg all ~272

IMG_7718 against the archived reference (endpoint artefact, ~90% of the value):
  to_reference   536.56 / 514.29 / 503.67
```