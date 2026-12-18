# SwingScore — Visual Motion State Estimation and Closed-Loop Correction

**Status:** closed beta, deployed on Railway (Dec 2026). Invite code required.
**Type:** personal technical project
**Core techniques:** pose perception (MediaPipe) · state estimation (Kalman
filter) · trajectory alignment (DTW) · constrained control (MPC)

The development log, [DEVLOG.md](DEVLOG.md), is the record of what was decided
and why. [CODEMAP.md](CODEMAP.md) walks the code file by file.

---

## 1. Overview

### What it is

A complete **perception → estimation → alignment → control** pipeline, using
the tennis forehand as its subject. A user uploads a video with a few
forehands in it and gets back, for each stroke, a three-layer report and an
annotated video clip:

```
Video upload
    ↓  qualification       is this clip measurable at all?
    ↓  perception          MediaPipe pose, 3D world landmarks per frame
    ↓  landmark gate       are the joints visible enough, long enough?
    ↓  segmentation        wrist-speed peaks → one window per stroke
    ↓  state estimation    Kalman filter per joint and axis
    ↓  alignment           DTW against a reference stroke; contact anchor
    ↓  control             MPC correction targets at contact
    ↓  scoring, feedback   significance per joint; three report layers
    ↓  rendering           one overlay clip per stroke
```

The architecture maps onto the perception → localization → planning → control
loop of an autonomous vehicle:

| SwingScore | Autonomous-driving equivalent |
|---|---|
| MediaPipe joint extraction | Perception (camera / LiDAR detection) |
| Kalman filtering of joint trajectories | State estimation, sensor fusion |
| Swing segmentation | Tracking across frames |
| DTW against a reference stroke | Localization against a reference map |
| Deviation curves at contact | Lateral / longitudinal tracking error |
| MPC correction targets | Trajectory planning and lateral control |

### Why tennis

- A forehand has a well-defined structure (takeback → contact → follow-through),
  so a reference trajectory is meaningful.
- Joint trajectories from a single phone camera are noisy, which makes state
  estimation necessary rather than decorative.
- One take naturally contains several repetitions, so consistency can be
  measured without any external reference.

### What the numbers mean — and do not

**The reference is one recorded stroke**, the developer's own forehand
(IMG_7718, swing 0), never validated as correct technique. So:

- The **video score** measures how alike a player's strokes are to one another
  (pairwise DTW). It does not depend on the reference at all.
- **Per-stroke scores and corrections** measure difference from the reference
  stroke at contact. A correction means "this would make the stroke more like
  the reference", not "this is the correct technique".

Every report says this beside the numbers. Turning this into an objective
level score needs labelled data from many players, or ball-outcome data
(speed, depth, consistency); see §11.

---

## 2. What a user experiences

1. **Invite.** A URL and an invite code. No account, no app; any phone browser.
2. **Upload.** The page shows the filming protocol: phone sideways, 1080p at
   60 fps, about 45° in front of the hitting side, whole body in frame, two
   seconds still before the first and after the last swing, original file
   only. An unchecked box asks for research consent; the report is the same
   either way.
3. **Progress.** Stages advance live. If another analysis is running, the task
   waits ("one video is analysed at a time"). An unusable clip is rejected in
   seconds with the reason and how to re-film it. If the server restarts
   mid-analysis, the page keeps polling and then says the analysis did not
   finish.
4. **Report.** A consistency score for the take, then per stroke:
   - Layer 1 — what the filter did to the measurements;
   - Layer 2 — where the stroke departs from the reference, as curves;
   - Layer 3 — corrections at contact, ranked, with a confidence word.

   A stroke whose contact could not be located gets no score and no advice,
   and says so. The page asks the user to bookmark it: there are no accounts,
   so the link is the only way back.
5. **Overlay.** A short clip per stroke: skeleton, joint angles, and joints
   coloured by the same significance ladder as Layer 3 — a joint drawn red is
   one the report lists.
6. **Afterwards.** Without consent the original video is deleted when the
   analysis ends. With consent, the video and a landmark archive (no images)
   are kept for up to 12 months to improve the analysis.

---

## 3. Technical design

### 3.1 Qualification (`qualification.py`)

Two checks, at two points, sharing one implementation with the command-line
scripts `check_clip.py` and `check_gate.py`:

- **Container check, before MediaPipe.** Frame rate ≥ 24 fps, duration ≥ 2 s,
  landscape, and duplicated frames ≤ 5% (mean absolute difference of
  consecutive frames at 0.3x scale below 0.6). Duplicates catch slow-motion
  exports, screen recordings and messaging-app copies, which report a
  plausible fps while carrying far fewer unique moments — fatal to anything
  time-derived. Streams the video, so memory does not grow with clip length.
- **Landmark gate, after extraction.** For elbow, knee and shoulder: at least
  85% usable frames and no unusable run longer than 0.10 s. The run length is
  the criterion that matters: occlusion clusters at contact, where the wrist
  is fastest. Saturated angles (≤ 5% of frames) and anatomically impossible
  ones (≤ 2%) are limited separately, because both count as usable and would
  otherwise reach DTW unchecked.

A failing clip ends the task as `failed` with plain-language reasons.

### 3.2 Perception (`analyzer.py`, `angles.py`)

- MediaPipe Pose Landmarker (Tasks API, VIDEO running mode), on frames
  downscaled to a 1920 px long edge with INTER_AREA.
- **Angles come from `pose_world_landmarks`** (metric, hip-centred 3D), not
  the 2D projection. When a limb rotates through the camera axis its 2D
  projection collapses (forearm to 3% of its median length) while MediaPipe
  still reports high confidence. Confidence and correctness are independent.
- Gaps up to 0.10 s are interpolated and flagged; longer gaps are not invented.
- Four angles: elbow, shoulder and knee as 3D three-point angles; **trunk as
  the angle between the shoulder line and the hip line** (four points), since
  rotation is invisible from one side of the body.

### 3.3 Segmentation

Wrist speed from 3D world positions (hip-centred, so footwork does not
register), trusted frames only, smoothed over 0.17 s. Peaks above
mean + 1.5σ and at least 1.0 s apart are strokes; each window is 1.00 s before
and 1.65 s after the peak. Every duration is declared in seconds and converted
per clip, so 30 and 60 fps footage behave the same.

### 3.4 State estimation: Kalman filter (`kalman_filter.py`)

A constant-velocity filter per joint and axis — 8 joints × 3 axes = 24
filters — with state `[position, velocity]` and `F = [[1, dt], [0, 1]]`.

- Measurement noise in metres: 0.03 on x and y, 0.06 on z (MediaPipe's
  weakest axis; derived from bone-length variation).
- Process noise from an acceleration standard deviation, built from the
  clip's own `dt`, so it is frame-rate independent.
- **Speed-adaptive process noise**, 20 → 200 m/s²: with one constant, the
  filter distrusted measurements exactly where the constant-velocity model
  breaks — contact — and pushed the elbow angle the same way at every
  contact. Adaptive noise cut contact disturbance from 2.71° to 1.19°.
- Only genuine, non-interpolated, visible observations drive an update;
  everything else is predict-only.

Validation is honest about its limits: there is no ground truth, so an
"RMSE reduction" cannot be computed. See `notebooks/kalman_filter_report.ipynb`.

### 3.5 Alignment: DTW (`trajectory_aligner.py`)

- Multi-dimensional DTW (`dtaidistance.dtw_ndim`) over the four joint angles,
  so all joints share one warping path.
- **Consistency is pairwise**: DTW between every pair of the user's strokes.
  It needs no reference.
- **Contact anchor.** The reference's contact sample is located on the
  warping path, and the deviation at contact is the signed extremum of a
  3-step moving average over ±2.5% of the reference's samples. A mean over the
  whole path would cancel phase-dependent faults (−10° early, +16° at contact).
- **Anchor check.** If the anchored window lands more than 0.15 s from the
  stroke's own wrist-speed peak — a stroke cut off by the clip edge shifts the
  whole path — the stroke gets no score and no corrections.

DTW found contact to within 4 frames on five strokes of two clips while
seeing only four angle curves.

### 3.6 Control: MPC (`mpc_controller.py`)

```
minimise   Σ_k  e_kᵀ Q e_k + u_kᵀ R u_k
subject to e_{k+1} = e_k − u_k          (A = I, B = −I)
           |u_k| ≤ 15°,  |u_k − u_{k−1}| ≤ 5°
```

- State: elbow, shoulder, knee and trunk deviation at contact.
  Q = 2.0 / 1.75 / 1.5 / 1.0, R = 0.1, horizon N = 10, solved with SLSQP.
- `B = −I` makes `u` a correction **in degrees**, independent of frame rate.
  (`B = −I·dt` made it a rate, and the same swing produced different advice at
  30 and 120 fps.)
- Receding horizon: the first step of the optimal sequence is the
  recommendation; the rest is the predicted improvement curve.
- A correction pinned at the bound is reported as a direction only.

The human is the actuator and cannot follow per-frame commands, so in v1 the
MPC output is a training recommendation. §11 describes the two ways it could
become closed-loop for real.

### 3.7 Scoring and feedback (`scorer.py`, `feedback.py`)

Each joint's contact deviation is compared with **its own noise floor** —
the identity residual of the reference's own stroke, 0.7° to 1.8° — because
floors differ by joint and a single threshold would be wrong in both
directions at once. Verdicts:

| verdict | meaning | reported |
|---|---|---|
| noise | below 1.1× its floor | no — cannot be resolved |
| sub_threshold | resolvable but below the joint's reporting threshold (5° arms, 8° legs and trunk) | no — and the report says it was withheld, not that it was correct |
| marginal | 1.1–1.5× its floor | yes, hedged |
| clear | ≥ 1.5× its floor | yes |
| saturated | correction at the MPC bound | yes, direction only |

Corrections are filtered by significance first, then sorted by size. All
wording says "unlike the reference", never "wrong".

Scores: DTW distance converts linearly to degrees (12.77 per degree,
measured by injecting known faults). The video score maps the mean pairwise
distance to 0–100; a stroke's score maps its significant contact deviation.

### 3.8 Overlay (`overlay.py`)

One clip per stroke, not the whole take (most frames belong to no stroke).
Colour comes from `scorer.classify_joint`, the same ladder as the report, so
video and report cannot disagree. DTW indices are mapped back to frames
through `kept_frame_offsets`. Clips are re-encoded with ffmpeg to H.264 /
yuv420p so they play in a phone browser.

---

## 4. Reference and calibration

The reference (`backend/reference/forehand.json`) is 200 samples of the four
joint angles, resampled separately before and after contact so that contact
falls exactly on sample 75. Its `reference_id` hashes the joint series, so
every result records exactly which reference produced it.

**Calibrated constants** (in `config.py`, Dec 13, 2026, inside the deployment
image):

| constant | value | how to re-derive |
|---|---|---|
| `CONTACT_NOISE_FLOOR_DEG` | elbow 1.52, shoulder 1.52, knee 1.79, trunk 0.69 | `measure_noise_floor.py` |
| `DTW_DISTANCE_PER_DEGREE` | 12.77 | `calibrate_dtw_scale.py` |
| `DTW_NOISE_FLOOR` | 22.11 (1.73° equivalent) | `calibrate_dtw_scale.py` |

**Build and calibrate inside the deployment image, never on a workstation.**
The same pinned packages on Windows and Linux produce different landmarks: a
Windows-built reference measured itself at 49.6 on Linux instead of 22, and
inflated the contact floors 2–3.5×. To rebuild after changing the reference,
the filter or the image:

```powershell
docker build -t swingscore .
docker run --rm -v "${PWD}:/work" -v "${PWD}\backend:/app/backend" swingscore sh -c "python build_reference.py --video /work/IMG_7718.mov --contact 154 --start 94 --end 253 --samples 200 --label img7718-s0-linux --force && python measure_noise_floor.py --video /work/IMG_7718.mov && python calibrate_dtw_scale.py --video /work/IMG_7718.mov"
```

Paste the printed blocks into `config.py`, rebuild the image and re-run the
regression (`run_check.py` against the container).

---

## 5. Architecture

| Layer | Technology |
|---|---|
| Frontend | React 18 + Vite, Recharts |
| Backend | Python 3.11, FastAPI, background tasks in-process |
| Perception | MediaPipe 1.0.0 (Tasks API), OpenCV 5 (contrib) |
| Estimation, alignment, control | NumPy, SciPy (SLSQP), dtaidistance |
| Storage | SQLite (WAL) via SQLAlchemy, schema by Alembic; files on disk |
| Video | ffmpeg for browser-safe overlays |
| Deployment | One Docker image on Railway, volume at `/data` |

The built frontend is served by FastAPI from the same origin as the API: no
CORS, and overlay videos load same-origin. One uvicorn process: the analysis
lock and the startup recovery of interrupted tasks both assume it.

### Directory structure

```
swingscore_v1/
├── Dockerfile, .dockerignore
├── backend/
│   ├── main.py                 FastAPI app: API, invite check, serves the frontend
│   ├── pipeline.py             stage ordering, lock, consent archive, cleanup
│   ├── swing_analysis.py       contact location, anchor check, MPC corrections
│   ├── qualification.py        container check and landmark gate
│   ├── analyzer.py             MediaPipe extraction, interpolation, segmentation
│   ├── angles.py               3D joint angles and their validity status
│   ├── kalman_filter.py        24 adaptive Kalman filters
│   ├── trajectory_aligner.py   DTW, pairwise distances, reference loading
│   ├── mpc_controller.py       constrained MPC
│   ├── scorer.py, feedback.py  significance, scores, report wording
│   ├── tests/                  pytest: analysis layer, golden IMG_7718 result
│   ├── overlay.py              per-stroke overlay rendering
│   ├── models.py, database.py  SQLAlchemy models, engine, migrate-on-startup
│   ├── alembic.ini, migrations/ schema migrations (0001 = baseline)
│   ├── config.py               every path and constant
│   ├── paths.py                cross-platform filename helper
│   ├── reference/forehand.json the active reference
│   ├── pose_landmarker.task    the MediaPipe model all calibration used
│   ├── build_reference.py, measure_noise_floor.py, calibrate_dtw_scale.py
│   ├── run_check.py            upload a clip to a running server, print the result
│   ├── check_clip.py, check_gate.py   qualification from the command line
│   └── diagnose.py, bone_cv.py, probe_*.py, check_*.py, plot_angles.py ...
│                               diagnostics used during development
├── frontend/                   Upload, Progress and Report pages
├── notebooks/                  kalman_filter_report, threshold_calibration
├── DEVLOG.md, CODEMAP.md
```

---

## 6. API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/upload` | multipart: `file`, `invite_code`, `research_consent` → `201 {task_id}`; `403` for a wrong code, `413` over 100 MB |
| GET | `/api/task/{id}` | `{task_id, status, stage, progress, error_message}`; status is `pending`, `processing`, `completed` or `failed` |
| GET | `/api/result/{id}` | full result when completed; `409` while running, `422` if failed |
| GET | `/outputs/{file}` | overlay clips |
| GET | `/health` | liveness |
| GET | anything else | the frontend (`index.html` for client routes) |

The result shape is `models.Task.to_result_dict` — `summary`, `consistency`,
`video_meta` (including `research_consent`) and `swings[]`, each with `score`,
`feedback.{state,error,control}`, `frame_range`, `peak_frame` and its overlay
URL. `frontend/README.md` lists every field the report binds to.

---

## 7. Running it

### Locally, for development

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd frontend; npm install; npm run build; cd ..
cd backend
..\venv\Scripts\python.exe -m uvicorn main:app --port 8000     # no --reload
```

Open `http://localhost:8000`. For live frontend editing, `npm run dev` serves
on port 5173 and proxies the API. Numbers from a Windows run will differ from
production (§4); use the container for anything that is measured.

### Tests

```powershell
.\venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
cd backend
..\venv\Scripts\python.exe -m pytest
```

They cover the pure analysis layer (`swing_analysis`, `scorer`, `feedback`)
and need no video, MediaPipe or database, so they pass the same on Windows
and Linux. `test_golden.py` re-runs that layer on the inputs stored in
`tests/fixtures/img7718_linux_result.json` (IMG_7718, produced in the
image) and requires the stored anchors, corrections, scores and report text
back. A change that is meant to move those regenerates the fixture in the
image: run the regression below and copy its `result.json` over the fixture.
What MediaPipe produces is platform-dependent and is checked only by that
image regression.

### In the deployment image

```powershell
docker build -t swingscore .
docker run --rm -p 8000:8000 -v "${PWD}\docker_data:/data" swingscore
```

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `SWINGSCORE_DATA_DIR` | unset locally; `/data` in the image | where uploads, outputs, landmarks and SQLite live |
| `SWINGSCORE_INVITE_CODE` | unset = no check | closed-beta invite code |
| `SWINGSCORE_DATABASE_URL` | SQLite under the data dir | override the database |
| `PORT` | 8000 | set by the platform |

### Deployment (Railway)

Deploy from the GitHub repository (Dockerfile builder), attach a volume at
`/data`, set `SWINGSCORE_INVITE_CODE`, generate a domain. A 4K analysis peaks
at about 1.5 GiB, more than the trial plan's 1 GB, so the service runs on
Hobby. Every push to `main` redeploys; tasks interrupted by a redeploy are
marked failed at startup.

### Changing the database schema

Alembic owns the schema (`backend/migrations/`). On every start the app runs
any migration the database has not had, so a deploy applies them by itself.
A database built before Alembic (the production one, and any local one) is
adopted at revision `0001` on its first start, without touching its tables,
but only if its schema matches `0001` exactly; otherwise the app refuses to
start and changes nothing. The log line is
`[db] adopted existing database at revision 0001`.

To change the schema:

1. Edit `models.py`.
2. From `backend/`, against a local database that is already at the latest
   revision (starting the app once does that):
   ```powershell
   ..\venv\Scripts\python.exe -m alembic revision --autogenerate -m "add xyz"
   ```
3. Read the generated file in `backend/migrations/versions/` before keeping
   it. Autogenerate sees a renamed column as a drop plus an add (which loses
   the data), and cannot know how to fill a new non-null column on existing
   rows; fix both by hand.
4. `..\venv\Scripts\python.exe -m alembic check` must report no new
   operations.
5. Run it on a copy of real data before deploying, e.g. a copy of
   `docker_data\swingscore.db`:
   ```powershell
   $env:SWINGSCORE_DATABASE_URL = "sqlite:///C:/path/to/copy.db"
   ..\venv\Scripts\python.exe -c "import database; database.init_db()"
   ```
6. Keep a copy of the production database before deploying a migration.

On SQLite most column changes rebuild the table. Migrations run with foreign
keys switched off for that reason: rebuilding `tasks` with them on would
cascade-delete every swing.

---

## 8. Data and privacy

- Without consent: the original upload is deleted when the analysis ends,
  whether it succeeded, was rejected or crashed. The report and overlay clips
  remain.
- With consent: the original and `landmarks/{task_id}.json.gz` are kept —
  3D landmarks and visibilities, no images — with the code commit, MediaPipe
  version, reference id and consent wording version. Intended retention is
  12 months; automatic cleanup is not built yet.
- Deletion requests go to the person who sent the invite, by report URL.
- Uploads require an invite code. There is no age confirmation yet; the beta
  is limited to invited adults.
- `landmarks/`, `uploads/`, `outputs/` and databases are git-ignored.

---

## 9. Development phases

| Phase | Planned | Done | Notes |
|---|---|---|---|
| 0 Environment | Day 1 | ✅ | |
| 1 Backend foundation | Days 2–5 | ✅ | |
| 2 Perception | Days 6–10 | ✅ | 3D angles; footage qualification |
| 3 Kalman, DTW, MPC, scoring | Days 11–18 | ✅ | contact anchor; per-joint floors |
| 4 Frontend and overlay | Days 19–25 | ✅ Sep 14 | |
| 5 Integration testing | Days 26–30 | partly | two clips, one player — not the five videos planned |
| 6 Deployment | Days 31–35 | ✅ Dec 13 | closed beta on Railway |
| Notebook polish | Day 42 | partly | two notebooks remain |

---

## 10. Known limitations

- **One reference stroke, one player.** Every threshold traces back to the
  developer's own footage; floors are lower bounds for anyone else.
- **Right-handed forehands only.** Left-handed strokes need mirrored
  coordinates.
- **Filming protocol matters.** Segmentation and the gate are validated on
  few clips; clips cut tight at either end lose strokes.
- **No accounts or history.** Each upload is an independent report.
- **One analysis at a time**, and a 4K clip needs about 1.5 GiB of memory.
- **MPC dynamics are hand-linearised** (A = I, B = −I), not identified from
  data; its predicted improvement is a property of the model, not a forecast
  of the athlete.
- **Platform-specific calibration**: results are reproducible in the
  deployment image, not across operating systems.

---

## 11. Future work

**Measurement**
- A reference made of several professional strokes, as a corridor rather than
  a single curve; needs pose-matched trimming (DEVLOG blocker 2).
- Width-aware outlier rejection for single-frame landmark dropout.
- Re-measure every floor on beta users; test-retest reliability.

**An objective level score and player matching**
- A technique score is an estimate of level at best. Level is better measured
  from outcomes: labelled data from players of known NTRP/UTR, or ball speed,
  depth and consistency.
- For matching players, a results-based rating (Elo / Glicko) with the video
  score only as a cold-start prior.

**Control**
- *Session-level MPC*: one time step per training session; the state is the
  session-averaged deviation, the control input is which joint to emphasise
  next session, constrained to one or two joints for cognitive load.
- *Physical actuation*: vibrotactile bands or a light exoskeleton driven by
  the MPC direction, where the correction bounds map to actuator and comfort
  limits.
- System identification of A and B from repeated swings; RL as a successor
  once the state, action and reward structure is validated with MPC.

**Product**
- Accounts and history; longitudinal progress; backhand and serve.

---

## 12. Resume description

> **SwingScore — motion state estimation and closed-loop correction system**
> | Python · MediaPipe · Kalman filter · DTW · MPC · FastAPI · React · Docker
>
> Built and deployed an end-to-end perception → estimation → alignment →
> control pipeline for tennis forehands from phone video. Computed joint
> angles from MediaPipe 3D world landmarks to avoid 2D projection collapse;
> filtered 24 joint-axis trajectories with speed-adaptive Kalman filters
> (contact-phase disturbance 2.71° → 1.19°); aligned strokes to a reference
> with multi-dimensional DTW, which located contact within 4 frames without
> being told where it was; generated bounded correction targets with an MPC
> whose output is in degrees and frame-rate independent. Calibrated per-joint
> noise floors to report only resolvable differences, qualified uploads
> automatically, and deployed the system as a Dockerised closed beta.

---

## 13. References

- MediaPipe Pose Landmarker: https://developers.google.com/mediapipe/solutions/vision/pose_landmarker
- dtaidistance: https://dtaidistance.readthedocs.io
- FastAPI: https://fastapi.tiangolo.com
- R. Labbe, *Kalman and Bayesian Filters in Python*: https://github.com/rlabbe/Kalman-and-Bayesian-Filters-in-Python
- E. F. Camacho and C. Bordons, *Model Predictive Control*
