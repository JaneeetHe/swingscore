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
2. **The speed signal does not gate on visibility.** `compute_wrist_speed`
   checks only `detected`, which is always True. On IMG_7704 this is moot (zero
   gated frames), but on any clip with occlusion the inferred coordinates enter
   the differencing. This caused the 13.03 phantom peak on IMG_7701 and will
   recur on court footage, where occlusion is structural.
3. **`PHASE3_GATE` / `gate_for_phase3` in `angles.py` are superseded** by the
   config constants and are no longer called. Either delete them or make them
   read from config — two sources of truth for the same thresholds will drift.
4. **`trunk` is defined as (right_shoulder, right_hip, right_knee)**, which is
   near-collinear standing upright. Open since Day 7; blocks interpretation of
   MPC state vector output.
5. **`config.DATABASE_URL` and `database.py` disagree about the database
   path.** `database.py` carries its own connection string pointing at
   `backend/` and never reads the config constant. Day 7 and Day 8 each
   reasoned about which file was live and each got it wrong, in opposite
   directions. `database.py` should read `config.DATABASE_URL`.
6. **`create_all` does not migrate.** Adding `Task.perception_meta` required
   deleting the database. Fine now, impossible after deployment — Alembic or a
   hand-written migration step is needed before Phase 6.

### Blockers

1. **Still no real tennis footage.** Framing, sharpness, occlusion and clip
   qualification are all solved — on an indoor proxy. The shooting protocol
   above is now specific enough to execute.
2. **`backend/reference/forehand.json` is still empty.** Unchanged since Day 6.
   Both candidate source clips failed the duplicate-frame check. Angles are
   time-independent, so a time-stretched clip is not automatically disqualified
   as a reference source — but neither candidate has been verified to
   demonstrate correct technique, which is the harder requirement. **DTW cannot
   run without this**, so it blocks Phase 3 as hard as blocker 1.
3. **Segmentation parameters are still untuned.** They produce correct results
   on IMG_7704, but that is a proxy clip; the values remain the Day 6
   placeholders converted to seconds.

### Day 9 — Next Session

- [ ] Add visibility gating to `compute_wrist_speed` (design gap 2) — needed
      before any court footage, where occlusion is structural
- [ ] Decide on the phase-aware gate (design gap 1)
- [ ] Remove or redirect `PHASE3_GATE` / `gate_for_phase3` in `angles.py`
- [ ] Settle the `trunk` definition question
- [ ] Point `database.py` at `config.DATABASE_URL` (design gap 5)
- [ ] Add Alembic before the Phase 6 deploy (design gap 6)
- [ ] Shoot real tennis footage per the protocol above
- [ ] Source the reference video for `forehand.json`
- [ ] Start `kalman_filter.py` — 18 filters (6 joints × x,y,z), per-axis R from
      `KALMAN_MEASUREMENT_STD_M`, Q from `KALMAN_ACCEL_STD_M_S2` and dt. Does
      NOT depend on the reference trajectory, so it can proceed while blocker 2
      is open.

### README corrections outstanding *(live list — supersedes earlier copies)*

- §3.1 filter count 12 → 18
- §3.2 code sample still shows the hand-written peak loop and frame-count
  parameters
- §4 directory listing omits `config.py`, `database.py`, `schemas.py`,
  `pipeline.py`, `angles.py`, `diagnose.py`, `check_gate.py`, `check_clip.py`,
  `overlay_debug.py`, `bone_cv.py`
- §5 result JSON says `status_estimation`; `schemas.py` uses
  `state_estimation`. README must match or the frontend will bind to the wrong
  field.
- §8 dependency list is missing `pydantic`