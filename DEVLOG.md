# SwingScore Development Log

## Where this is

**Deployed as a closed beta (Dec 13, 2026).** One Docker service on Railway
(Hobby plan) serves the API and the built React frontend from one origin, with
SQLite and all runtime files on a volume at `/data`. Uploads need an invite
code. Phases 0-4 and 6 are done; Phase 5's integration testing was done as a
smoke test on two clips, not the five videos README §7 asked for.

What a beta user gets: upload a forehand clip, have it rejected with a reason
if it cannot be measured, otherwise a three-layer report per swing, a
per-swing overlay video, and a video-level consistency score. Research consent
is an unchecked box; without it the original video is deleted when the
analysis ends.

**Complete does not mean correct.** Two things bound every number:

- **The reference is one recorded stroke** (blocker 2): IMG_7718 swing 0, the
  developer's own forehand, never validated as good technique. Scores measure
  similarity to that stroke and repeatability, not correctness. Reports say so.
- **Every threshold traces back to one player** on two clips, one of them an
  indoor frying-pan proxy. Beta uploads are the first chance to change that.

### The runtime image is the measurement environment

Day 16 found that a reference built on Windows and used on Linux inflates the
contact noise floors 2-3.5x and doubles the identity distance. The reference
and every calibrated constant were therefore rebuilt **inside the deployment
image**. Numbers from a Windows checkout no longer match production and are
not the record: calibration and regression runs happen in the container
(`docker run ... swingscore`). See Day 16 and the reference record below.

### Current configuration

```
Reference (active)          img7718-s0-linux_20261213_f94-253_c154_n200_956ced5f
                            built in the deployment image (Linux, Python 3.11,
                            mediapipe 1.0.0, opencv-contrib 5.0.0.93)
KALMAN_ADAPTIVE_ACCEL       True     process noise 20 -> 200 m/s^2, speed-scaled
CONTACT_NOISE_FLOOR_DEG     elbow 1.52  shoulder 1.52  knee 1.79  trunk 0.69
CONTACT_NOISE_FLOOR_DEFAULT 1.79
CONTACT_REPORT_MIN_DEG      elbow 5.0   shoulder 5.0   knee 8.0   trunk 8.0
CONTACT_NOISE_RATIO         1.1        below this, indistinguishable from noise
CONTACT_SIGNIFICANCE_RATIO  1.5        at or above this, published as a fault
CONTACT_ANCHOR_MAX_DRIFT    0.15 s     beyond it a swing gets no score or advice
DTW_DISTANCE_PER_DEGREE     12.77
DTW_NOISE_FLOOR             22.11      (1.73 deg equivalent)
MAX_UPLOAD_BYTES            100 MB
```

The floors, the filter flag, the reference and the runtime image were measured
**together** and are not comparable across a change to any of them.
`measure_noise_floor.py` re-derives the floors; `calibrate_dtw_scale.py`
re-derives the two DTW constants. Both print pasteable config blocks.

**Reading this log:** each entry records what was decided and what the evidence
was, not what was typed. The live lists below supersede any copy inside a day
entry.

---

# Live lists

## Design gaps

| # | Gap | Status |
|---|---|---|
| 1 | **Gate has no notion of phase.** Occlusion during follow-through and during contact are treated identically | **Half closed Day 12** — the CONTROL stage is anchored at contact; the GATE is still phase-blind. Since Day 16 the gate also rejects uploads, so a clip hidden only in follow-through is now refused outright. Sketched: `GATE_CONTACT_WINDOW_SECONDS = 0.25`, `GATE_MAX_CONTIGUOUS_GAP_OUTSIDE_SECONDS = 0.50` |
| 2 | Speed signal did not gate on visibility | Closed Day 9 |
| 3 | `PHASE3_GATE` / `gate_for_phase3` in `angles.py` superseded by config constants and no longer called | **Closed Day 17** — deleted, and its two geometry criteria moved into `qualification.check_landmarks` (`GATE_MAX_SATURATED_RATE` 0.05, `GATE_MAX_OUT_OF_RANGE_RATE` 0.02), where they actually run |
| 4 | `trunk` defined as three near-collinear points | Closed Day 10 |
| 5 | `config.DATABASE_URL` and `database.py` disagree about the database path | **Closed Day 16** — `config.DATABASE_URL` deleted; `database.py` builds its default from `config.SQLITE_PATH` |
| 6 | `create_all` does not migrate | **Closed Day 17** — Alembic owns the schema; `database.init_db()` migrates on startup and adopts the pre-Alembic production database at baseline `0001` only if its schema SQL matches exactly |
| 7 | `dedup_frames.py` and `check_clip.py` use different duplicate criteria | Open — the check now lives in `qualification.check_container`; dedup should reuse its predicate |
| 8 | Phantom speed peaks from high-visibility unstable coordinates and from uneven time sampling | Open — a bone-length jump criterion catches the first; `kept_frame_indices` fixes the second |
| 9 | MPC magnitude meaningless above the saturation threshold | Open but far less binding: 27.7 deg since Day 12, and no observed deviation has reached it, so the saturated path has zero real-data coverage |
| 10 | MPC output units did not match the report contract | Closed Day 12 — `B = -I` |
| 11 | Contact noise floor cannot be predicted; must be re-measured per reference | Closed Day 14 — `measure_noise_floor.py` |
| 12 | DTW aligned on four joints while MPC consumed three | Closed Day 12 |
| 13 | `GATE_REQUIRED_JOINTS` omits `trunk`, which enters both DTW and the MPC state vector | Open |
| 14 | **The contact anchor's landing point is never checked** | **Closed Day 16** — `pipeline._check_anchor`; a swing whose anchor drifts more than 0.15 s gets no score, no corrections and a neutral overlay |
| 15 | `advisory_phases` declares a contract nothing reads | Open. Day 16 corrected the reference's own description of it; the field is still unread |
| 16 | A `known_limitations` entry in the reference file is factually false | **Closed Day 16** — `build_reference.py` now writes the clip check's real verdict |
| 17 | A joint missing from the reference enters MPC as ZERO deviation | **Closed Day 18** — still solved at zero so the other joints get a plan, but listed in `anchor.excluded_joints`, marked `excluded` on its target, classified `unmeasured` / `joint_not_aligned`, and named as "Not assessed" in the report |
| 18 | **`check_clip.py` and `check_gate.py` are imported by nothing** | **Closed Day 16** — `qualification.py` holds both verdicts; the pipeline rejects unusable uploads with a reason; the scripts only print |
| 19 | `swing_count > 12` reports the wrong reason | **Closed Day 17** — `config.PAIRWISE_MAX_SWINGS` is read by both `pairwise_distances` and `score_video`, which now names the cap as the reason |
| 20 | knee's contact excursions are single-frame dropout, invisible to the visibility gate | Open. Needs width-aware outlier rejection upstream of the filter |
| 21 | `trunk`'s noise floor is below its own measured noise excursion | Open. The 8 deg reporting threshold is a stop-loss, not a fix. Re-check against the Day 16 floors |
| 22 | The policy-suppression caveat is emitted twice | **Closed Day 17** — removed from `scorer.score_swing`; `feedback.build_control_layer` owns it. The frontend's `dedupe` workaround is gone |
| 23 | `CONTACT_SIGNIFICANCE_RATIO` was calibrated against floors two generations old | Open. Either re-derive or record deliberately that 1.5 stands |
| 24 | **The platform is part of the measurement.** Windows and Linux builds of the same pins produce different landmarks | **Closed by procedure, Day 16** — reference and calibration are produced in the deployment image. Reopens whenever the image changes |
| 25 | **A 4K upload peaks at about 1.5 GiB** (measured with `docker stats`, Day 16), more than Railway's trial allows | Mitigated — Hobby plan. Not reduced: rendering decodes the clip a second time at full resolution |
| 26 | The container check decodes the whole clip once more before MediaPipe (about 2 min for a 4K clip on 2 cores) | Open. Could be folded into the extraction loop; the resize method must stay INTER_LINEAR at 0.3x or the threshold must be re-derived |
| 27 | The analysis lock is per process and not FIFO | Open, acceptable for the beta. A second worker would break both the lock and startup recovery, which assumes nothing else is running |
| 28 | `SCORE_ZERO_AT_DEG = 15` saturates: IMG_7704's two measurable swings both score 0 | Open (noted Day 13). Presentation constant; revisit with beta data |

## Blockers

2. **Reference is a self-baseline.** A professional reference exists and is
   qualified but needs pose-matched trimming before its deviations mean
   anything. Everything downstream measures repeatability, not correctness.
3. **Segmentation parameters validated on few clips.** Head or tail truncation
   has bitten twice on IMG_7704. Day 16 added that the same clip segments
   differently on Linux and on Windows (IMG_7704: Windows `[17,170]`, Linux
   `[66,219]` for the first stroke), so segmentation is more fragile than two
   clips made it look. The anchor drift check now catches the worst outcome
   but not the cause. `SEGMENT_MIN_GAP_SECONDS = 1.00` is still smaller than
   `PRE + POST = 2.65 s`.
4. **Real and measurement differences between clips cannot be separated.**
   Needs a controlled shoot: same person, same setup, two motions.

## Next

1. **Invite beta users** — one or two first, from their own phones, then 5-10.
   Watch Railway logs, memory and spend during the first real uploads.
2. ~~Alembic before the next schema change (gap 6)~~ — done Day 17. The first
   deploy after it should log `[db] adopted existing database at revision
   0001`; check for that line.
3. **First use of beta data** — check data quality before tuning anything;
   re-measure the floors on people other than the reference player; ask 3-5
   users to film twice for a test-retest check. Run all of it in the image.
4. ~~Remove the duplicated caveat (gap 22) and fix the >12-swing reason
   (gap 19)~~ — done Day 17.
5. **Width-aware outlier rejection** (gap 20); re-derive or ratify
   `CONTACT_SIGNIFICANCE_RATIO` (gap 23).
6. **Name.** SwingVision launched a feature called "Swing Score" on
   Nov 18, 2026. Check before any wider release.
7. **A second subject.** Every threshold traces back to one player. This is
   the limit on everything above.

**Deferred** — pose-matched trimming (blocker 2); an RTS backward smoother;
`plot_angles.py` on IMG_7704 swing 1 against the reference; truncated-segment
detection at the clip edges (the drift check covers its worst symptom);
automatic retention cleanup (12 months consented, files of non-consented
tasks); a questionnaire for self-reported level; `export_dataset.py`.

## README

Rewritten on Day 16 to describe the system as built. The Day 14 list of
corrections is resolved by that rewrite. `backend/schemas.py` was deleted on
Day 17; the API shape is `models.Task.to_result_dict`. CODEMAP.md was
brought up to date the same day. Many code comments still cite README
section numbers from before the Day 16 rewrite ("README section 3.4" and
the like); those numbers no longer point at the right sections.

## Reference and baseline record

```
active      img7718-s0-linux_20261213_f94-253_c154_n200_956ced5f
            IMG_7718.mov swing 0, frames [94,253], contact 154, 200 samples
            built inside the deployment image, Dec 13, 2026
archived    img7718-s0_20260821_f94-253_c154_n200_0fa37a95
            the same window, built on Windows (was forehand.json.bak,
            removed from the tree Day 17; in git history)
archived    Roger-dedup_20260821_f65-172_c132_n200_bdedb62b
            Roger_dedup.mp4 frames [65,172], contact 132
            (Federer practice, screen recording, dedup threshold 0.30)

Whole-swing scale (calibrate_dtw_scale.py)
  image, Linux reference      identity 22.11 (1.73 deg)   per degree 12.77
                              +5 deg elbow 61.42   +20 deg elbow 256.00
  Windows, Windows reference  identity 22.30              per degree 12.66
                              +5 deg elbow 62.83   +20 deg elbow 253.31
  config before Day 16        DTW_NOISE_FLOOR 29.41 — Day 11's value, stale
                              since Day 14's filter change

Contact-window noise floor, per joint (identity swing at contact)
  Windows, adaptive off       elbow 6.67  shoulder 6.40  knee 1.49  trunk 0.60
  Windows, adaptive on        elbow 1.75  shoulder 1.88  knee 1.58  trunk 0.71
  Windows ref, Linux run      elbow 2.30  shoulder 5.42  knee 4.04  trunk 2.55
  Linux ref, image  (LIVE)    elbow 1.52  shoulder 1.52  knee 1.79  trunk 0.69

MPC saturation thresholds at current weights/bounds
  angle model (B = -I)     elbow 27.69  shoulder 27.72  knee 27.76  trunk 27.88

IMG_7718 as an upload, in the image, Linux reference (the current regression)
  segments       [94,253] [338,497] [567,726]
  to_reference   22.11 / 91.42 / 107.53       swing 0 is the BASELINE
  pairwise       85.31 / 99.63 / 90.30   mean 91.74   cv 0.0792
  anchor drift   0.000 / 0.042 / 0.050 s
                 (corrected Day 17: 0.008 / 0.042 / 0.058 was copied from
                 the Dec 13 22:39 run, which still used the Windows
                 reference — swing 0 to_ref 49.6. Both later image runs,
                 and the Day 17 re-run, give 0.000 / 0.042 / 0.050.)

IMG_7718 as an upload, Windows (historical; no longer the record)
  to_reference   22.30 / 98.84 / 93.89
  pairwise       93.02 / 89.06 / 94.90   mean 92.33   cv 0.0323
  video 61/100; swings 100 [BASELINE] / 36 / 74

IMG_7704 as an upload, Windows (historical)
  to_reference   299.18 / 243.94 / 281.63
  pairwise       mean 167.39  cv 0.3223
  anchor drift   0.791 / 0.043 / 0.035 s -> swing 0 withheld since Day 16
```

## Recurring lessons

- **The environment is part of the measurement** (Day 16). The same pinned
  packages on Windows and Linux produced a reference that measured itself at
  22.3 on one and 49.6 on the other. A calibration is only valid in the
  environment that produced it, so it is produced where it will run.
- **A constant measured once goes stale without saying so.** `DTW_NOISE_FLOOR`
  kept Day 11's 29.41 after Day 14 moved the true value to 22.3;
  `CONTACT_NOISE_FLOOR_DEFAULT_DEG` kept Day 12's 6.67 after the four joints
  were re-measured. Every measured constant now has a script that re-derives it.
- **A number printed is not a number checked.** `check_control.py` printed the
  contact-anchor drift for three months before anything acted on it (Day 16).
- **A correct value computed and not connected to where it matters is a bug.**
  `main.py` redeclaring config constants (Day 8); `is_reference_swing` used
  only for a caveat (Day 12); `check_gate.py` importable by nobody (Day 14,
  closed Day 16).
- **Two modules holding different beliefs with nothing forcing agreement.**
  Database path (gap 5, closed Day 16 — its comment told the reader to delete
  the live database); `check_clip.py` keeping its own copy of thresholds
  (removed Day 16); the README describing a result shape the API stopped
  returning.
- **Generated provenance must come from the verdict, not from fixed text.**
  `known_limitations` claimed IMG_7718 had failed a check it passed (Day 13,
  fixed Day 16).
- **A temporary failure is not a permanent one.** The progress page read one
  502 during a restart as "no such task" (Day 16).
- **Always read the file, not the log.** Day 10, Day 13, Day 14.
- **A metric can point the wrong way.** `filter_trajectories`' `rmse` rises
  with smoothing (Day 14).
- **Validate the instrument before tuning against it.** Days 8 and 14.
- **Two silences are not the same silence** (Day 14).
- **100% detection does not mean 100% usable frames.**
- **Confidence and correctness are independent.** Day 7, frame 77.
- **A symptom fully accounted for by one known fault is not evidence that a
  second fault is absent.**
- **Dropping a key from a dict is not an error.** Days 11 and 12.
- **Never invent data.** Days 6, 10 and 12.
- **Checking that a file parses is not checking that its symbols survive.**
- **A file's encoding is part of its contract.** `requirements.txt` written by
  a PowerShell redirect was UTF-16 and unreadable by pip on Linux (Day 16).
- **Repository-level commands belong at the repository root.** Days 7, 12, 14.

---

# Day log

## Day 1 — Environment Setup

**Status:** Complete

- Project folder, venv (Python 3.11.4), core dependencies installed.

- MediaPipe verified via the **Tasks API** (`mp.solutions.pose` is deprecated

  in 0.10.35). Pose detection on a test video: 144/144 frames.

- Created `test_env.py`, `.gitignore`; `pose_landmarker.task` gitignored.

**Gotchas**

- Use `.\venv\Scripts\pip3.11.exe`, not bare `pip`, on this machine.

- Always activate the venv first: `venv\Scripts\activate`.

---

## Day 2 — Project Structure

**Status:** Complete

Full directory tree (`backend/`, `frontend/`, `notebooks/`, `uploads/`,

`backend/reference/`) plus empty backend modules.

---

## Day 3–5 — Backend Foundation (Phase 1)

**Status:** Complete — milestone passed ahead of schedule

### Files created

- `config.py` — all filesystem paths (absolute, via `pathlib`) and all tunable

  algorithm constants. Single source of truth.

- `database.py` — engine, `SessionLocal`, `Base`, `get_db()`. No table

  definitions, which avoids a circular import with `main.py`.

- `models.py` — `Task` table.

- `schemas.py` — Pydantic request/response models mirroring README §5.

  Deliberately separate from the ORM so internal fields (`video_path`, row ids)

  never reach the client.

- `pipeline.py` — the only module that knows stage ordering. Algorithm modules

  stay pure and never touch the database.

- `main.py` — three endpoints plus `/health`, lifespan startup, CORS for Vite

  on 5173, `/outputs` static mount.

### Upload handling

Streamed to disk in 1 MB chunks with a 200 MB cap; partial files removed on

failure. Stored as `uploads/{task_id}{ext}`, never the client-supplied

filename, which is untrusted input.

### Milestone verification (Day 5)

`POST /api/upload` returned a `task_id`; polling returned

`failed / perceiving / 5` with `NotImplementedError:

analyzer.extract_landmarks`.

**`failed` was the expected pass.** All four stages were still stubs. What it

proved: the file was saved, the task row written, the background task fired,

progress advanced, and the exception was captured rather than leaving the task

stuck in `processing` forever.

### Bugs

- `RuntimeError: Form data requires "python-multipart"` — not a transitive

  dependency of fastapi. Symptom: server starts fine, only upload 500s.

- `TypeError: 'task_id' is an invalid keyword argument for Task` — the PK

  column is `id`; `task_id` is the wire-format name from `to_status_dict()`.

  **This exact confusion reappeared on Day 8.**

### Gotchas

- **venv is not relocatable.** Every `.exe` launcher in `venv/Scripts/`

  hardcodes an absolute path to `python.exe`. Renaming the project folder

  breaks it with `Unable to create process`. Clean fix: rebuild the venv.

- PowerShell activation needs `.\venv\Scripts\Activate.ps1`. If blocked:

  `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.

- **Do not hand-write `requirements.txt`.** The pinned versions in README §8

  were guesses. Let pip resolve (mediapipe constrains numpy tightly), then

  `pip freeze`.

- Launch from inside `backend/` with flat imports:

  `uvicorn main:app --reload --port 8000`. No `__init__.py`.

- A 500 body only says "Internal Server Error"; the traceback is in the uvicorn

  console.

- `/api/result` returns 409 while unfinished, 404 only when the task does not

  exist. The frontend needs this to decide "keep polling" vs "show error".

- fastapi 0.104.0 pins an older starlette that breaks with httpx >= 0.28;

  pinned httpx==0.27.2.

---

## Day 6 — Perception Module

**Status:** Code complete, not validated on real footage

Implemented `analyzer.py` (MediaPipe extraction, gap interpolation,

segmentation, angle computation) and `diagnose.py` (read-only inspection).

### Design decisions

- **Aspect-corrected coordinates.** MediaPipe normalises x and y independently

  to [0,1], distorting non-square video. Stored coordinates are

  `x_normalised * (width/height)`, y unchanged — resolution-independent, so

  Kalman noise parameters need no per-video retuning. *(The original note also

  claimed this made three-point angle computation geometrically correct.

  **Retracted Day 7** — it corrects pixel scaling, not depth collapse.)*

- **VIDEO running mode, not IMAGE.** `detect_for_video(image, timestamp_ms)`

  carries tracking state between frames and is visibly steadier on fast motion.

- **Short gaps interpolated, long gaps left alone.** Short gaps are linearly

  interpolated and flagged (`interpolated: true`, `visibility: 0.0`) so Layer 1

  can distinguish them from real observations. Longer gaps are genuine tracking

  losses and are not invented.

- **Adaptive segmentation threshold** (`mean + 1.5*std` of wrist speed) rather

  than an absolute value. Replaced README §3.2's hand-written peak loop with

  `scipy.signal.find_peaks`.

### The lesson this day produced

Angle series reported `max = 180.0` exactly and `right_elbow min = 4.0°` —

anatomically impossible. Working hypothesis at the time:

> MediaPipe never returns "not detected" when a person is partially out of

> frame or occluded — it returns low-confidence guessed coordinates instead,

> so **a 100% detection rate does not mean 100% usable frames.**

That hypothesis was right and recurs throughout this log. The stated decision

rule — "if visibility stays above 0.9 while outliers persist, there must be a

bug in landmark selection" — was **wrong**, and Day 7 explains why.

The test video was **not tennis footage**, so its "3 swings detected" and

segment spacing were meaningless. The angle problem was unaffected: it is a

property of the coordinate code, not the video content.

---

## Day 7 — Angle Outliers Resolved, 3D Angles, Footage Qualification

**Status:** Complete — Day 6's open issue closed. Phase 2 is not.

`analyzer.py` and `diagnose.py` were missing from the working tree at session

start. Rather than debug code not on disk, the diagnostic was rebuilt as a

standalone script importing no project module — which is what makes its verdict

trustworthy when the project code is under suspicion.

### Hypotheses

| | Hypothesis | Verdict |

|---|---|---|

| H1 | Dirty frames — low-confidence guessed landmarks | **Confirmed**, all clips |

| H2 | Out-of-frame landmarks | Confirmed on portrait only; fixed by landscape |

| H3 | 2D projection collapse | **Confirmed**, all clips |

| H4 | Real bug in landmark selection or dot product | **Eliminated** |

H4 was what Day 6 expected to be decisive. It is wrong, and why is the finding.

### H3: a 2D angle is not an anatomical angle

MediaPipe's normalised `(x, y)` is a camera projection. When a limb rotates

through the camera axis its projected length collapses and the

shoulder-elbow-wrist triple appears collinear while the real arm is bent. This

produces both Day 6 symptoms on frames where **every landmark is high

confidence**.

Decisive frame (web clip, frame 77): visibilities 1.000 / 0.997 / 0.993, and

the 2D and 3D elbow angles differ by **114.1°**. Confidence and correctness are

independent. No visibility filter can fix this.

The clean discriminator is limb length — a rigid bone cannot change length, so

its measured coefficient of variation is pure artefact:

| clip | forearm CV_2D | CV_3D | 2D min/median |

|---|---|---|---|

| portrait self-shot | 0.438 | 0.166 | **0.032** |

| landscape self-shot | 0.364 | 0.208 | **0.111** |

| web slow-motion | 0.442 | 0.192 | **0.172** |

The forearm's 2D projection shrinks to 3% of its own median. Legs stay near

0.03–0.11 in both — they do not sweep through the camera axis during a

forehand; arms do.

**Decision: joint angles are computed from `pose_world_landmarks` (metric 3D,

hip-centred), not from the normalised 2D projection.**

**3D is not free.** On limbs that do not collapse it is *noisier* (upper_arm

0.109 → 0.127; thigh 0.031 → 0.060), because z is MediaPipe's weakest axis.

Good trade — z noise is a wobble, forearm collapse is a catastrophe — but it

has a Phase 3 consequence: **R on z must be higher than on x and y.**

### H4 eliminated

420 frames x 3 joints in 3D: `saturated = 0`, `out_of_range = 0`,

`degenerate = 0`. Elbow 3D minimum 59.8° against a 2D minimum of 3.10°.

One Day 6 outlier had a mundane cause: `ANGLE_DEFINITIONS` defined `trunk` as

`(right_shoulder, right_hip, right_knee)`, near-collinear standing upright. The

definition working as written, not an error — but almost certainly not what

README §3.3 means. *(Design gap 4, closed Day 10.)*

### Footage qualification — none usable

| | portrait | landscape | web slow-mo |

|---|---|---|---|

| resolution | 1080x1920 | 1920x1080 | 576x652 |

| detection rate | 100% | 100% | 100% |

| wrist visibility p25 | 0.621 | **0.577** | **0.952** |

| wrist out-of-frame | 5.0% | 0% | 0% |

**Landscape fixed framing, not confidence.** Out-of-frame went to zero and

visibility fell slightly, disproving the hypothesis that low wrist confidence

came from the joint leaving the frame. Remaining explanation: motion blur — the

wrist is the fastest point on the body and smears at contact. The

short-shutter web clip supports it (p25 jumps to 0.952). **Sharpness, not

frame rate, is the causal variable.**

*(Day 8 correction: this holds outdoors but **does not generalise** — indoors

the dominant cause is self-occlusion.)*

The web clip reports 29.43 fps, so it is a **time-stretched export**. Its

geometry is trustworthy (angles are time-independent) but every time-derived

quantity is scaled by an unknown factor.

### Phase 3 admission gate

```

joint       usable    sat    oor  lowvis     min  median     max

elbow        0.795  0.000  0.000   0.205    59.8   121.3   176.8

knee         1.000  0.000  0.000   0.000   136.3   152.7   170.1

shoulder     1.000  0.000  0.000   0.000    21.5    41.4   100.9

FAIL - elbow: usable_rate 0.80 too low

```

The failure localises to one landmark: the knee and shoulder chains contain no

wrist and are 100% clean.

**The headline rate understates the problem.** The real number is

`longest contiguous gated run: elbow 23 frames (0.79 s)`. Motion blur peaks

when the wrist is fastest, which is contact — so the 86 gated frames are not

scattered, they cluster on contact. DTW would align a swing with no contact in

it, and contact is where README §3.3's primary constraint and the largest MPC

state weight both live. **The one joint that fails is the one the analysis is

about.**

Lowering the threshold would be the wrong fix; lowering `--visibility-floor`

would be worse — it does not recover information, it admits guessed

coordinates.

### Repository hygiene

`.gitignore` extended with video and DB-sidecar patterns. The WAL sidecars had

already been committed, so `git rm --cached` was needed — **`.gitignore` alone

does not untrack.** Never delete `*.db-shm` / `*.db-wal` by hand; it corrupts

the database.

**Gotcha:** the first attempt ran these from inside `backend/`, creating a

second `.gitignore` there. **Repository-level commands belong at the repository

root.** *(This bit again on Day 12.)*

---

## Day 8 — Clip Qualification, Occlusion Root Cause, First Passing Footage

**Status:** Complete — Phase 2 milestone met on a proxy clip

Three things happened, and the order matters: the parameter system was rebuilt

so no constant silently changes meaning with frame rate; three clips were

disqualified by a check that did not exist the day before, which is why the

fourth clip's numbers can be trusted; and Day 7's explanation for low wrist

confidence turned out to be wrong indoors.

### The seconds convention

Every duration constant is declared in SECONDS and converted at runtime via

`frames_from_seconds(seconds, fps)`. Footage moved from ~29 fps to ~58–60 fps

this session, which would have quietly halved every frame-count parameter.

**The concrete bug this prevented:** `interpolate_missing` had a hardcoded

5-frame gap budget, chosen at 29 fps where it spans 0.17 s. At 60 fps the same

5 frames span 0.083 s — narrower than the gate's 0.10 s allowance. The gate

would have declared a gap repairable that interpolation could not bridge.

`odd_frames_from_seconds` was added for smoothing windows: an even-length

moving average shifts the signal by half a frame, biasing every detected peak

in the same direction — a systematic error, and therefore harder to notice than

a random one.

### Kalman noise in physical units

README's values (Q=1e-3, R=1e-1) were never checked against data. Read as a

variance in metres, R=1e-1 implies a measurement standard deviation of 0.32 m —

32 cm of jitter on a joint. Not a description of MediaPipe; a placeholder that

survived because nothing had exercised it.

Replaced with `KALMAN_MEASUREMENT_STD_M` (per axis, metres) and

`KALMAN_ACCEL_STD_M_S2`. Declaring an acceleration std makes Q frame-rate

independent, since Q is built from dt at runtime:

```

G = [[dt**2 / 2], [dt]]

Q = G @ G.T * KALMAN_ACCEL_STD_M_S2**2

R = [[KALMAN_MEASUREMENT_STD_M[axis]**2]]

```

A raw Q number is not fps-independent: at 60 fps the true per-frame

displacement halves, so an unchanged Q assumes relatively more process noise

and smooths less. **This same treatment was never applied to the MPC — see

design gap 10, closed Day 12.**

z is set to twice xy (so R_z is 4x R_xy) per the Day 7 bone-CV derivation, with

a second independent confirmation below.

### Other config changes

- `MIN_LANDMARK_VISIBILITY` split into `VISIBILITY_GATE` (0.5, decides whether

  an angle is computed) and `VISIBILITY_REPORT_FLAG` (0.7, cosmetic). These

  were conflated; loosening the report flag would have loosened the gate.

- `MPC_Q_WEIGHTS` from a positional list to a **dict keyed by joint name**,

  plus an explicit `MPC_STATE_JOINTS`. The old `[2.0, 1.5, 1.0]` had its

  meaning only in a comment, so a reordering in `angles.py` would have swapped

  the weights with no error.

- Directory creation moved into `ensure_directories()`, called from the

  lifespan hook. config is now a pure constants module standalone scripts can

  import without side effects.

- `ANALYSIS_LONG_EDGE_PX = 1920`. Long edge rather than a fixed WxH, because

  hardcoded dimensions distort non-16:9 input and distortion propagates into

  angles.

### Clip qualification: duplicate frames

A clip that has been time-stretched or frame-rate converted reports a plausible

container fps while carrying far fewer unique moments, and the metadata is

self-consistent, so `ffprobe` alone cannot catch it.

| clip | container fps | duplicate ratio | effective fps | verdict |

|---|---|---|---|---|

| youtubetestvideo1.mp4 | 30.10 | 0.552 | 13.6 | FAIL |

| IMG_7684.mov | 29.43 | 0.635 | 10.8 | FAIL |

| IMG_7701.mov | 59.28 | 0.000 | 59.3 | PASS |

| IMG_7704.mov | 57.50 | 0.000 | 57.5 | PASS |

Consequences of admitting one: the wrist-speed signal alternates between spikes

and zeros so peak detection is meaningless; the Kalman velocity state is

dragged toward zero on every duplicated frame; and any frame-derived parameter

tuned on it is wrong. Run lengths varied (1, 2, 3), so the sampling is not

merely halved but **uneven**.

**Limitation:** this ratio cannot distinguish a genuine high-speed capture

exported with time stretching from a normal clip slowed by duplication. A clip

that fails still deserves a human look as a REFERENCE source, since angles are

time-independent. It is disqualifying for anything time-derived either way.

`youtubetestvideo1.mp4` inspected frame by frame: a coach talking and

shadow-swinging for ~70 frames, then one drop-feed forehand. ~14 unique frames.

Not viable as a reference.

### Debugging detour worth not repeating

`cv2.VideoCapture.isOpened()` returns False for every failure mode. A missing

file and an undecodable codec are indistinguishable. Time was lost pursuing an

HEVC hypothesis when the file **did not exist yet** — an 87 MB import was still

in progress, and iPhone transfers write a temporary name and rename on

completion.

`open_video()` now separates: file missing (absolute path printed), file empty,

and undecodable-with-an-HEVC-hint.

Related: Windows Explorer was hiding file extensions. PowerShell uses a

backtick, not a backslash, for line continuation.

### Low wrist confidence indoors is not motion blur

`IMG_7701.mov` (4K, 59.28 fps, indoor): elbow usable 0.874, but 41 consecutive

gated frames from frame 480. Exported frames from inside the hole are **sharp**

— no smear anywhere.

The cause is **self-occlusion**. The wrist passes in front of the torso rather

than the background. MediaPipe does not report a miss — detection stayed at

100%, zero frames needed interpolation. It returns inferred coordinates with a

low visibility score. Day 6's lesson in a new form.

**This occlusion is structural, not a shooting defect.** A right-handed forehand

crosses the body and finishes near the opposite ear, so in any single-camera

setup the wrist passes behind the torso at some point. Camera placement changes

WHICH phase is occluded, not whether occlusion happens.

On IMG_7701 the hole began 13 frames (0.22 s) **after** the speed peak — the

follow-through, not contact. The opposite of Day 7's failure. **The gate cannot

tell these apart, because it has no notion of phase.** *(Design gap 1.)*

### Camera angle experiment

`IMG_7704.mov` shot from ~45° instead of side-on: elbow usable 1.000, longest

gated run 0 frames. Occlusion eliminated. But visibility is now saturated at

1.000 and can no longer discriminate between setups — hence `bone_cv.py`.

| bone | 7701 CV_3D | 7704 CV_3D | change |

|---|---|---|---|

| forearm | 0.176 | 0.117 | −34% |

| upper_arm | 0.110 | 0.066 | −40% |

| thigh (control) | 0.091 | 0.033 | **−64%** |

| shank (control) | 0.068 | 0.028 | **−59%** |

**The comparison is confounded.** Legs do not sweep through the camera axis, so

their CV reflects only global quality — distance, framing, lighting. The legs

improved far more than the arms, meaning the second shoot's setup was

substantially better and two variables changed together.

Normalising by the control removes the global improvement:

| ratio | 7701 | 7704 |

|---|---|---|

| forearm / thigh | 1.93 | **3.55** |

| upper_arm / thigh | 1.21 | **2.00** |

All four roughly doubled: the oblique angle pushes more of the swing onto z,

where MediaPipe is weakest, and visibility is blind to it.

**Decision: use IMG_7704** — what enters the Kalman filter is the absolute

value (0.117), and the data is genuinely cleaner. But the conclusion is

"7704's setup at 45° beat 7701's setup at 90°", NOT "45° beats 90°".

Two side findings: `upper_arm` 2D min/median rose 0.330 → 0.755, attributable

to the angle; `forearm` 2D min/median is still 0.135, so **no camera angle

escapes forearm collapse**, re-confirming the Day 7 decision to work in 3D. The

doubled arm/leg ratio is a second, independent line of evidence for the 2x

factor in `KALMAN_MEASUREMENT_STD_M["z"]`.

### Peak anomaly: root cause was dirty data, not parameters

IMG_7701 reported peaks 1.03 s apart against a `SEGMENT_MIN_GAP_SECONDS` of

1.00 — a near miss that looked exactly like a parameter needing raising. Peak

speeds were 5.32 / 13.03 / 5.19: one peak 2.5x the others, same person, same

swing repeated.

On IMG_7704 (zero gated frames): 5.66 / 4.45 / 4.34, spacing 4.68 / 3.83 s. The

anomalous peak and the near-duplicate spacing both vanished.

**No segmentation parameter was changed.** Raising the gap would have

suppressed the symptom and left the cause — inferred coordinates entering the

speed signal — to resurface on the next clip.

> **General lesson: tuning algorithm parameters before validating data quality

> means tuning against noise.**

`describe_peaks()` was added because segment bounds alone cannot reveal a

double-count: a fixed ±1 s window makes two nearby peaks overlap into what

looks like one long stretch.

### The gate now runs the production path

`check_gate.py` previously called `diagnose.collect`, which reads frames at

native resolution, while the analysis pass downscales first — so the gate was

qualifying a pipeline that is not the one being run. It now goes through

`analyzer.extract_landmarks` plus `interpolate_missing`, which also means it

measures the holes that survive interpolation rather than the raw ones.

`diagnose.py` keeps its independence deliberately; `check_gate.py` has the

opposite job.

**Gate criteria.** Longest contiguous gated run is now pass/fail at

`GATE_MAX_CONTIGUOUS_GAP_SECONDS = 0.10`. On Day 7 the elbow scored 0.795 —

read as "nearly good enough" — while the gated frames clustered into a single

23-frame run through contact. The rate criterion alone cannot see this.

### analyzer.py substantive changes

- **`pose_world_landmarks` collected** — full (33,3) array plus visibilities.

- **Angle computation deleted from this module.** It existed here AND in

  `angles.py`; that duplication is what let the 2D version survive after the 3D

  decision. The adapter must emit landmarks keyed BY NAME — `angles.py`

  evaluates `name not in points`, so a raw array raises numpy's

  ambiguous-truth-value error.

- **Working-resolution resize** applied before `aspect` is computed, using

  `INTER_AREA`: bilinear 2x downscaling aliases, and the worst aliasing lands

  on small fast-moving objects — exactly the wrist.

- **Speed signal moved to world 3D.** Side benefit: world landmarks are

  hip-centred, so whole-body translation drops out and footwork does not

  register as a swing.

### Phase 2 milestone — met on a proxy clip

`IMG_7704.mov`: 635 frames, 100% detection, 0 gated, 0 interpolated, all joint

chains `{'ok': 635}`. Elbow 74.8–173.4, knee 136.6–166.5, shoulder 21.0–100.6 —

all plausible. Three swings detected, three performed.

**Caveat that must not be lost:** IMG_7704 is an INDOOR PROXY — a frying pan

swung on the spot. It validates the pipeline, the parameter system and the

camera approach. A real forehand has ground reaction, hip rotation, weight

transfer and full extension, so segmentation windows tuned here need re-tuning

on court.

### End-to-end verification — four pre-existing bugs

The Day 4 TODO in `upload_video()` was still a comment: the analysis pipeline

had never been enqueued, which is why tasks sat at `queued / 0` forever and why

no signature drift had surfaced — the code path had not run since Day 5.

1. **`Task.task_id` instead of `Task.id`** in `pipeline.py`. Day 4 recorded

   this exact confusion once already. It appeared TWICE, including inside the

   `except` block — so any failure raised a second exception that swallowed the

   first and left the task in PROCESSING, which is precisely what that handler

   exists to prevent.

2. **`task.set_result()` does not exist**, and there is no `result_json` column

   at all: video-level values live in typed columns, per-swing values in

   `Swing` rows.

3. **`interpolate_missing(frames)`** missing the `fps` argument.

4. **Two disagreeing progress tables.** `models.STAGE_PROGRESS` put FILTERING

   at 40; `pipeline.py` entered it at 45. The progress bar's meaning depended on

   which file you read. `models.STAGE_PROGRESS` is now the single source.

`main.py` also redeclared `UPLOAD_DIR`, `OUTPUT_DIR`, `ALLOWED_EXTENSIONS` and

`MAX_UPLOAD_BYTES` locally, so config was only nominally the single source of

truth — raising the cap in config would not have changed the endpoint enforcing

it. **This same shape recurred on Day 12.**

### CORRECTION to Day 7 — the database location

Day 7 recorded that `DATABASE_URL` resolves to `BASE_DIR`, that the root

`swingscore.db` was the live database, and that `backend/swingscore.db*` were

orphans. **All three are wrong.** `database.py` does not use

`config.DATABASE_URL`; it carries its own connection string pointing at

`backend/`.

The root problem is that two modules hold different beliefs about where the

database lives and nothing forces them to agree. *(Design gap 5.)*

### Schema change

Added `Task.perception_meta` (JSON). A blob rather than a column each, because

these are diagnostic values read as a group and never filtered on — and because

rotation in particular is worth having on record when an analysis later turns

out to have been computed on an upside-down video.

`init_db()` uses `create_all`, which creates but does not alter, so the

database had to be deleted and rebuilt. *(Design gap 6.)*

Also fixed: `set_stage(TaskStage.DONE)` wrote a naive `datetime.now()` into a

`DateTime(timezone=True)` column. Invisible on SQLite, would silently shift

`completed_at` by the UTC offset on PostgreSQL.

### Verification

API path and CLI path agree frame for frame — which had never been checked

because the API path had never executed. Without `perception_only` the run

correctly ends as `failed / filtering / NotImplementedError`, which is also a

pass: failing at the one unimplemented stage proves every stage before it ran.

`peak_frame` is now persisted per swing. Segments are a fixed window either side

of a peak, so the peak is the only frame whose position carries meaning — it is

contact.

### New shooting protocol

- **Leave 2 seconds of idle at both ends.** IMG_7704's swing 3 was truncated by

  0.43 s. DTW handles unequal lengths, but this is missing data, not a length

  difference, and would make that swing look systematically deviant.

- Camera oblique (~45°), positioned so occlusion falls on follow-through rather

  than contact; chest-to-shoulder height, angled slightly down.

- **Shoot 1080p60, not 4K60.** The analysis downscales anyway, and 4K60 runs

  ~6.7 MB/s — a 60 s take would exceed `MAX_UPLOAD_BYTES`.

- Qualify with `check_clip.py`, then `check_gate.py`, before a full take.

---

## Day 9 — Design Gap 2 Closed, First Real Tennis Footage

**Status:** Complete — Phase 2 met on real footage. Blocker 1 resolved.

### Visibility gating in `compute_wrist_speed`

Before this fix the speed signal only checked `frames[i]["detected"]`, which

self-occlusion frames satisfy. Untrusted coordinates entering the differencing

is what produced the 13.03 phantom peak on IMG_7701.

A position is now trusted only if it is a genuine observation with wrist

visibility >= `VISIBILITY_GATE`, or a short interpolated fill (already bounded

by `MAX_INTERPOLATION_GAP_SECONDS`). Untrusted frames become NaN; `np.diff`

propagates NaN both ways, so each excluded frame widens the notch by one frame

each side. **Accepted cost — a short flat notch is a much smaller failure mode

than a fabricated peak.**

`detect_swings` and `describe_peaks` inherit the fix with no changes.

### Regression check

`IMG_7718.mov` has zero low-visibility frames, so it cannot exercise the new

branch — but it is a clean zero-regression check. Output identical before and

after: swing_count 3, segments `[94,253]` / `[339,498]` / `[568,726]`.

**This does not verify the gating logic actually removes a phantom peak** — only

that it does not disturb footage without occlusion. Still open.

### First real tennis clip: IMG_7718.mov

`check_clip.py`: 3840x2160, 59.98 fps, 727 frames, duplicate ratio 0.000,

effective fps 60.0. PASS.

`check_gate.py`: elbow/knee/shoulder all 1.000 usable, 0 gated, 0 low-vis.

PASS — the cleanest result of any clip tested, real or proxy.

Full perception pipeline: detection_rate 1.0, 0 interpolated, 3 swings matching

3 performed. Neither end truncated — the Day 8 "2 seconds of idle" protocol

worked.

### Milestone

**Phase 2 (Day 10) MET — closed** on real tennis footage. Two things this does

not cover: segmentation parameters are validated on exactly two clips, same

person and setup; and the gating fix remains unverified in effect.

---

## Day 10 — Phase 3 Core: Kalman, MPC, DTW, Trunk Rotation, Pipeline Wiring

**Status:** Complete — all four stages verified end to end on real footage

Four modules were built and independently validated **before** being wired into

the pipeline, deliberately, because the pipeline was already blocked at the

filtering stage and there was no way to exercise a newly-wired stage without

also exercising every stage before it.

### Kalman filter bank

Constant-velocity model per (joint, axis); Q and R built from config and the

clip's own dt at runtime. **Trust criterion:** a frame drives an update only if

it is a genuine, non-interpolated observation with visibility >=

`VISIBILITY_GATE`; everything else is predict-only.

This is deliberately a **different rule from Day 9's** `compute_wrist_speed`,

which trusts short interpolated fills. The speed signal is a difference over a

short window where a linear fill is a reasonable stand-in; a Kalman update is

supposed to correct the model against a real measurement, and an interpolated

value is not one.

RMSE (metres) on IMG_7718: hip 0.0015 < knee 0.0058 < ankle 0.0080 < shoulder

0.0083 < elbow 0.0147 < wrist 0.0275 — the expected ordering, distal joints

noisier. Left-side counterparts mirror the right almost exactly (left_shoulder

0.0082, left_hip 0.0015), a useful sanity check.

### Trunk rotation redefined — design gap 4 closed

Fixing it required first **reading `angles.py` rather than trusting this log's

own description of it** — the "trunk" key did not exist in `build_chains()` at

all by that point, having been retired at some earlier session and never

replaced. **Always read the file, not the log.**

New definition: the angle between the shoulder line and the hip line (four

points), which is what trunk rotation means biomechanically. Consequences:

`TRACKED_JOINTS` grew from 6 joints (18 filters) to 8 (24 filters);

`angles.py` gained `compute_trunk_rotation()` and `ANATOMICAL_RANGE["trunk"] =

(0, 120)`.

Verified on synthetic geometry first: parallel returns 0.0°, rotating 45° and

90° returns exactly those. `MPC_STATE_JOINTS` already included `"trunk"`, so

`mpc_controller.py` needed no change — **it had been carrying a joint name

`angles.py` could not produce for two sessions.**

### MPC controller

`SwingMPC`, receding-horizon, SLSQP, linearised `A = I`, `B = -I*dt`. Bounds at

`MPC_MAX_CORRECTION_DEG`; a rate constraint at `MPC_MAX_RATE_DEG`, which README

§3.4 declares in its docstring but never implements. *(Both the units and the

rate constraint were revisited on Day 12.)*

### DTW trajectory aligner

Two bugs in README's own sample code / in design:

- `dtw_ndim.best_path(paths)` **does not exist** in `dtaidistance==2.4.0`.

  Confirmed by installing the pinned version and inspecting `dir(dtw_ndim)` vs

  `dir(dtw)` rather than guessing from a stack trace. Correct call is

  `dtw.best_path(paths)`.

- `_dense()` must not filter each joint independently — that produces per-joint

  lists of different lengths whenever different joints lose different frames,

  breaking the `(T, D)` array. Fixed with one shared `keep` index: a frame

  survives only if every joint is usable. **Same "never invent data" principle

  as interpolation, extended to alignment.**

Validated on two synthetic cases: near-identical swing (max deviation 2.29°)

and elbow offset +20° throughout (21.35°, correctly localised).

### Three integration bugs

All three in how `pipeline.py` drives the modules, none in the modules.

**Symptom:** a real upload advanced cleanly to `controlling / 85` and sat there

indefinitely — no error, no CPU, no output.

**Wrong hypothesis:** a BLAS/threading deadlock in SLSQP inside a background

worker thread. Plausible — 0% CPU with no error is a classic native-deadlock

signature — and single-threaded BLAS env vars plus a timeout wrapper were added

on that basis. Two `py-spy dump` captures showed every thread genuinely idle,

which in hindsight was the correct signal that no deadlock existed.

1. **Timeout wrapper used `with ThreadPoolExecutor(...)`.** Exiting the `with`

   block calls `shutdown(wait=True)`, which blocks until every submitted thread

   finishes — including a hung one, silently defeating the timeout. Fixed by

   managing the executor manually and calling `shutdown(wait=False)`.

2. **The actual root cause:** `run_pipeline`'s success path never called

   `_enter(db, task, TaskStage.DONE)`. The MPC solve was fast the whole time;

   the task finished within seconds. **Nothing was ever hung — the database row

   simply never received the update saying so.**

3. **Stale relationship cache.** `_write_perception` reads `task.swings` early,

   triggering SQLAlchemy's cached load, then adds new rows via `db.add(swing)`

   with a plain FK rather than through the relationship. Setting a FK column

   directly does not update an already-loaded parent-side collection. The

   assemble loop's `zip(task.swings, ...)` iterated zero times — no exception,

   since zipping an empty sequence is valid, **just silently wrong.** Fixed by

   re-querying instead of trusting the cache.

> **Lesson: "stuck at a stage with 0% CPU and no error" has two very different

> causes with an identical symptom — a genuine deadlock, and a job that

> finished correctly but never told the database. The second is far more common

> and costs one read of the success path to check, versus BLAS env vars, a

> timeout wrapper and two elevated py-spy captures.**

Both fixes were kept anyway — they are correct defensive measures.

### Verification

All three swings returned non-empty state/error/control. `joints_used =

["elbow","knee","shoulder","trunk"]`, `joints_excluded = []` — trunk rotation

participated in DTW correctly on its first real-data run.

Corrections clustered near the ±15° bound. **Expected, not a new bug:** the

synthetic placeholder reference held constant angles, so DTW reported large

deviations and the controller saturated. **None of the numbers were meaningful.**

What was verified is that data flows correctly through all four stages with the

right shapes and keys.

`current_error` was the **mean** deviation across the full aligned path, not the

deviation at contact. README §3.4 says "at CURRENT FRAME", but design gap 1 was

open so there was no principled way to pick contact. *(Changed Day 12.)*

---

## Day 11 — Real Reference, Traceability, Pairwise Consistency, Notebooks

**Status:** Complete — README §7's Phase 3 milestones met; placeholder gone

### `reference_id`

A bare `dtw_distance` says nothing about which reference produced it.

```

Roger-dedup_20260821_f65-172_c132_n200_bdedb62b

└─ label ─┘ └─date─┘ └window┘└contact┘└─n─┘└─hash─┘

```

The hash is taken over the **joint series themselves**, which catches what the

readable half cannot: identical CLI arguments produce different numbers whenever

anything upstream changes. **Hashing the output rather than the inputs is what

makes the id honest.** Verified deterministic and sensitive to a 1e-7 change.

Re-running IMG_7718 returned all three distances bit-identical — adding a key

must not perturb a computation.

**Bug found while wiring this.** `load_reference()` ended in

`return data["joints"]`, correct when joints were all the file held. A built

reference also carries `reference_id`, `contact_index` and `phase_bounds`, and

all three were discarded at that boundary. **Nothing failed: dropping keys from

a dict is not an error, the information simply never arrived.** Split into

`load_reference_document()` plus a thin wrapper. Same shape as design gap 5.

### Sourcing a professional reference

Three Federer screen recordings, all failing `check_clip.py` (duplicate ratio

0.27–0.34) because screen-capturing at 30 fps a video playing at ~21 fps

necessarily repeats frames. Per Day 8's limitation this disqualifies anything

time-derived but not a reference source.

**The first dedup threshold was wrong and `check_clip.py` could not detect it.**

`dedup_frames.py` dropped 0.391 against check_clip's 0.344 on the same clip:

dedup used `INTER_AREA` while the measurement that set the threshold used

`INTER_LINEAR`, moving the median frame difference from 1.141 to 0.617.

> **A `check_clip` ratio of 0.000 does not prove the threshold was right —

> cutting harder only makes that number look better. It is blind to

> over-removal.**

`diff_hist.py` was added so the threshold is read off the distribution. Settled

at 0.30, keeping 187 of 274. Gate on the deduplicated clip: all four joints

1.000 usable, and unlike Day 8's comparison the leg controls barely moved

(thigh 0.036 vs 0.033), so the arm numbers are attributable rather than

confounded.

### The wrist-speed signal is invalid on a deduplicated clip

`plot_angles.py` put the speed peak at frame 174 of 187. Frame-by-frame

inspection showed 174 to be deep follow-through. **Contact was at 132**, where

the overlay reads wrist speed 0.88 — one of the lowest readings in the clip, at

the moment the wrist is fastest. Off by 42 frames, and inverted.

Two causes:

1. **Uneven time sampling.** Surviving frames are 1, 2 or 3 source frames

   apart, so displacement is decoupled from speed.

2. **Unstable landmarks at high visibility.** Frames 174–186 show the elbow

   swinging 35° in two frames — anatomically impossible — with visibility 1.000

   throughout, so Day 9's gate never fires.

*(Design gap 8. A bone-length jump criterion would catch the first cause;

`kept_frame_indices` fixes the second.)*

Consequence: `build_reference.py` takes window and contact as ARGUMENTS and

never calls `detect_swings`. Sourcing a reference is an n=1 offline task, and a

human index beats a detector known to be wrong on this input.

### Reading the angle curves changed the diagnosis

Trunk was flat at 8–11° for frames 0–75, rose to 29.3° at 121, then fell. Near-

parallel shoulder and hip lines through the opening 75 frames means the torso

has not begun to turn — **that is not takeback, it is a neutral stance.** The

real takeback is 75→121 and was fully captured. The earlier conclusion that the

reference was "missing its takeback" was wrong.

Window settled at `[65, 172]`, contact 132. The tail was cut at 172 because 174

onward is the unstable-landmark region, which costs some follow-through — elbow's

minimum sits at the window edge, so the true minimum is outside it.

**README §3.3 cannot be validated against this reference:**

| constraint | measured | |

|---|---|---|

| elbow 130–150° at contact | 114.0–160.7, median 152.7 | consistent |

| trunk rotation > 45° at backswing end | **max 29.1°** | fails by half |

| knee 120–140° throughout | 114.1–154.5 | mostly outside |

Three candidates, not separated: MediaPipe underestimates axial rotation (it

lives on z); the four-point trunk definition mixes rotation with tilt; or

§3.3's numbers are placeholders like §8's pinned versions turned out to be.

### The professional reference needs subsequence alignment

Against the Roger reference, IMG_7718 scored 536.6 / 514.3 / 503.7 with

`max_deviation` at shoulder ≈ −50° in the tail, all three.

The first diagnosis blamed the phase ratio. **Controlled experiments on

synthetic curves disproved it:**

| case | distance |

|---|---|

| ratio differs, endpoints identical | 4.4 |

| ratio differs AND user runs past the reference's end | 291.6 |

DTW absorbs a ratio difference almost for free — that is what it is for. And

contact-anchored splitting does not help the second case (whole 291.630, split

and recombined 291.630, identical).

The cause is **endpoint mismatch**. The reference stops at deep follow-through;

the user's segment continues to recovery. The endpoint constraint forces those

poses together and crushes the entire recovery into the reference's last sample.

**Structurally: the reference covers the stroke, the user's segment covers

padding + stroke + padding. This is subsequence alignment.**

Three fixes tested:

- **psi endpoint relaxation.** Works, but distance falls monotonically and never

  plateaus (603.6 → 475 → 385 → 310 → 252 for psi 0/30/60/90/120), so there is

  no principled stopping point and **a large enough psi can always clip away the

  worst part of a swing.** Rejected as scoring.

- **Contact-anchored phase split.** Does not address this.

- **Pose-matched trimming.** The reference's first and last samples each define

  a pose in 4-D joint-angle space; find the nearest-matching user frame on the

  correct side of contact. No magic constant, robust to the reference's unknown

  slow-motion factor because poses are time-independent. 603.6 → 330.2 on the

  synthetic test; head matched within 1 frame, tail overshot by 17 of 99 padding

  frames. **Chosen but NOT implemented.**

Two consequences to record first: the trimmed window must be persisted and drawn

in the overlay, because a mis-trim is only detectable by eye; and it makes the

reference's boundaries the definition of "a stroke", so changing the reference

window moves every user's window — which is what `reference_id` exists for.

### Switching to a self-reference

A second reference was built from IMG_7718 swing 0 (`[94, 253]`, contact 154).

Swing 1 was rejected for a single-frame 31° elbow jump at visibility 1.000

(design gap 8 again); swing 2 for ending one frame from the clip end.

A self-reference is cut by the same `detect_swings` with the same parameters, so

both series start and end in a neutral stance: **the endpoint mismatch does not

arise and no subsequence machinery is needed.**

| | Roger reference | self-reference |

|---|---|---|

| swing 0 | 536.6 | **29.4** |

| swing 1 | 514.3 | 101.5 |

| swing 2 | 503.7 | 94.8 |

**Roughly 90% of the earlier distances was endpoint artefact, not technique

deviation.** Now measured rather than argued.

Swing 0 at 29.4 is an end-to-end identity test — the reference was extracted

from it, so this is the residual of extract → Kalman → angles → `_dense` →

align. Not zero because the reference is resampled to 200 points while the

segment is 160 frames. **It is the noise floor: below ~30 is indistinguishable

from a perfect match.**

Both references kept; switching is a file copy.

### Consistency, reimplemented pairwise

Against Roger the consistency score was 518.2 with cv 3.2%; against the

self-reference, cv jumped to **52.9%**. Neither described the player: the 3.2%

was three swings sharing a common ~500 artefact that diluted their real

differences, and the 52.9% described the fact that the reference came from

swing 0.

README §2 defines the score as "the mean DTW distance across all swings,

measuring stroke repeatability". **Those two halves cannot both be

implemented.** Mean-to-reference is dominated by distance from the reference;

it scores two mutually-identical swings badly if both differ from it, and

collapses entirely when the reference is one of the swings being scored.

`pairwise_distances()` computes DTW between every pair instead.

```

        0      1      2

  0     .   91.17  85.21

  1  91.17     .   87.59

  2  85.21  87.59     .

pairwise    n=3  mean 87.99  cv 0.0341

to_ref      n=3  mean 75.24  cv 0.5294

```

**3.4% is the project's first genuinely unbiased number.**

Cross-check: swing 1 and 2's to_ref exceed their pairwise distances to swing 0

by a consistent ~11%, which is the 160-frame-vs-200-sample path-length

difference. Three independent computations agreeing.

Stored row-wise inside the existing `error_analysis` JSON column, so no column

and no migration — design gap 6 did not bite.

### Notebooks

#### Kalman (Day 13) — the validation is negative

There is no ground truth, so "RMSE reduced by X%" as README §9 words it cannot

be computed. `kalman_rmse` is the mean displacement between raw and filtered —

**how far the filter MOVED the data, not how much error it REMOVED.** A filter

flattening everything to a line would score large and be worse.

The falsifiable test used a physical invariant: a bone cannot change length, so

all measured variation is error with a known answer of zero.

| bone | CV raw | CV filtered | change |

|---|---|---|---|

| forearm | 0.0915 | 0.0930 | +1.6% |

| upper_arm | 0.0629 | 0.0665 | **+5.7%** |

| thigh | 0.0296 | 0.0302 | +2.0% |

| shank | 0.0512 | 0.0515 | +0.6% |

**All four got slightly worse. By this criterion the filter does not remove

measurement noise.** The cause is structural: 24 independent 1-D filters with no

inter-joint coupling and no skeleton model, so two endpoints smoothed

independently — with slightly different gains and phase lags — make the distance

between them less consistent.

What this does not show: that the filter is useless. Bone length measures the

DIFFERENTIAL noise component; common-mode jitter cancels out of a length and

was never visible there, and common-mode is much of what the filter removes.

Task-level evidence is positive (self-alignment residual 29.4, pairwise cv

3.4%) — but no run has been done with filtering disabled, so that evidence does

not isolate the filter's contribution.

#### DTW (Day 16) — strong positive

The alignment path crosses the reference's contact sample at user frame ≈ 64,

against a true contact at relative frame 60. **DTW matched the two contacts to

within 4 frames while having no knowledge of where contact is** — it sees only

four angle curves. Stronger evidence of semantic correctness than the identity

test, which is trivial. *(Day 12 reproduced this on all three swings.)*

Peak deviations cluster: elbow +15.9 at step 86, shoulder +17.0 at step 85,

trunk +4.3 at step 90 — all three upper-body joints within five steps.

**Deviation has phase structure and `max_deviation` reports a single global

extremum that discards it.** Direct support for design gap 1. Elbow's deviation

is **bipolar** (−10° early, +16° at contact), so it is a phase-dependent pattern

rather than a constant offset. *(This is what made Day 12's contact anchor

necessary.)*

Known-fault calibration: identity 0.00, +5° elbow 62.83, +20° elbow 253.31,

+10° all joints 271.46. **The scale is reference-specific and must be

recomputed when the reference changes.** *(Day 12 turned this into the

distance-to-degrees conversion used for scoring.)*

#### MPC (Day 18) — the "convergence curve" is a saturation curve

The rollout from ‖e₀‖ = 38.1 is a straight line with every joint pinned at ±15°:

21% of the error removed in 20 steps. Nothing converges; a fixed quantity is

subtracted each step. A small-error rollout (‖e₀‖ = 4.2) is visibly convex and

removes 52% — that is the controller actually controlling.

**The analytic prediction in the first draft was wrong.** It gave the threshold

as `N·u_max·dt = 2.50°`. The measured knee is at **5.86°**, a factor of 2.3 out.

The solver minimises a weighted sum of state and control cost, so saturation

begins where the unconstrained optimum first exceeds the bound: `u_max/K` with

K = 2.56.

**Why this hid for two sessions.** Every deviation produced while the reference

was a placeholder, and later while it was Roger without subsequence alignment,

was far above 5.86°. All joints pinned in every run and the cause was read as

"the reference is wrong" — which it also was.

> **A symptom fully accounted for by one known fault is not evidence that a

> second fault is absent.**

#### A second MPC finding: the output's units

`B = -I·dt` makes `e_{k+1} = e_k - dt·u`, so **`u` is a rate, not an angle**,

while the pipeline publishes it as an angle and README §5 specifies an angle.

```

fps  30    u = 10.95 deg    u*dt = 0.365 deg

fps  60    u =  7.68 deg    u*dt = 0.128 deg

fps 120    u =  4.31 deg    u*dt = 0.036 deg

```

**The same swing at a different camera frame rate produces a different

recommendation.** Day 8 solved this exact class of problem for the Kalman

filter; MPC never received the same treatment. *(Design gap 10, closed

Day 12.)*

### Two data shapes for the same concept

```

f["world"]           (33, 3) numpy array, indexed by MediaPipe landmark index

f["world_filtered"]  dict keyed by joint name

```

Two semantically parallel fields on one record use different indexing schemes

with nothing signalling it. Same numpy ambiguous-truth-value trap as Day 8, one

session later.

Separately: an edit clobbered `def _solve_with_timeout(...)` while inserting a

function above it, and **`ast.parse` still passed because the orphaned body is a

syntactically legal indented block.** It surfaced at runtime as `NameError`.

**Checking that a file parses is not the same as checking that its symbols

survive.** *(Every patch from Day 12 onward verifies symbols, not just parse.)*

---

## Day 12 — Contact Anchoring, MPC Units, Scoring and Feedback

**Status:** Complete — Phase 3 finished. `scorer.py` and `feedback.py` were the

last empty modules; `Swing.score` has a value for the first time.

### Summary

The three Phase 3 notebooks were audited, and one of them contradicts its own

output. Two MPC design gaps were closed, one of which (units) changes every

control number in the project. The control stage stopped averaging contact away.

Scoring and feedback were built on the only two unbiased inputs available. Four

bugs were found in work done earlier in this same session, which is recorded

because three of them are shapes this log has seen before.

### Notebook audit

All three notebooks execute cleanly (sequential execution counts, no error

outputs, figures embedded). Three substantive problems:

- **`kalman_validation.ipynb`'s conclusion contradicts its own table.** The

  table shows all four bone CVs RISING, but the conclusion is written in the

  conditional — "a drop means…, a rise would mean…" — and never says which

  happened, while the first bullet asserts the filter "suppresses jitter". The

  negative result recorded on Day 11 exists only in this log, not in the

  notebook a reader would see.

- **The zoom subplot is broken.** `plt.subplots(2, 1, sharex=True)` forces the

  lower axis to the full 0–727 range, squeezing the 140–220 window into a

  sliver. It is the only visual evidence for the notebook's first conclusion,

  and it shows nothing.

- **`mpc_simulation.ipynb` carries a stale number in five places.** The code

  prints K = 2.561 and a 5.86° threshold; the prose says K ≈ 2.4 and 6.2°,

  left over from an earlier run.

`dtw_alignment.ipynb` is sound but never computes its strongest result — the

contact-matching claim is drawn as a line and not printed as a number.

*(Notebook edits are not yet applied; recorded as an outstanding task.)*

### Design gap 10 closed — MPC output is an angle

`B = -I·dt` became `B = -I`. `u` is now a correction in DEGREES: applying it

changes the deviation by exactly that amount, matching README §5's `delta`

contract, and nothing depends on fps.

Removing dt also makes the horizon explicitly dimensionless, which is what

config's own note about `MPC_HORIZON` already assumed. **Carrying dt in `B`

contradicted that note** — the two had disagreed since Day 8 and nobody had put

them side by side.

| | old (`B = -I·dt`, 60 fps) | new (`B = -I`) |

|---|---|---|

| u for a 3° elbow deviation | 7.68 (rate) | 2.86 (angle) |

| fps dependence | 10.95 / 7.68 / 4.31 at 30/60/120 | none |

| elbow saturation threshold | **5.86°** | **27.69°** |

| horizon covers the error | no | yes, `sum(u) = e` exactly |

The measured contact deviations (12.99 / 14.94 / 11.17) all now sit inside the

usable region, where before every one of them would have pinned.

`SwingMPC(dt_in_dynamics=True)` reproduces the old model exactly, verified

against Day 11's 5.86° figure, so pre-change numbers remain comparable.

Cost weights still ORDER the joints correctly (elbow > shoulder > knee > trunk

at equal error) but the magnitudes are much closer together — at an equal 3°

error the four corrections span 2.86 to 2.75, where the old model spanned 7.68

to 4.14. **Q is a priority signal here, not a strong magnitude scaler**, and any

intuition formed before this change no longer holds.

### Two bugs in the rate constraint

- **Written as `MPC_MAX_RATE_DEG - np.abs(diffs)`.** `|du|` is

  non-differentiable at `du = 0`, and the solver starts from `u0 = zeros` —

  exactly that kink. SLSQP estimates the constraint Jacobian by finite

  differences, so it was evaluated at the one point where it does not exist.

  Rewritten as two one-sided linear conditions with a constant Jacobian.

- **Under the old model the constraint never bound at all.** Max `|du|` reached

  2.9 of an allowed 5.0, so it was inert for two sessions. Under `B = -I` it is

  active and is what shapes the ramp for large deviations.

Also: `result.success` was ignored. It is now reported as `solver_ok` rather

than raising or falling back to `u = 0` — a zero fallback publishes "no

correction needed", **a wrong-but-plausible number, which is precisely the

failure mode this project keeps closing.**

### Design gap 1, control half closed — the contact anchor

`current_error` was the mean deviation over the whole aligned path (Day 10).

The DTW notebook had already shown swing 1's elbow deviation is **bipolar**:

−10° early, +16° at contact. Their mean is near zero, so the controller received

~0.5° of error and published ~1.2° of correction — **not "the swing is good" but

"the two halves cancelled".** Any phase-dependent fault, which is most real

technique faults, is invisible to a path mean.

`_contact_error()` now selects the path steps aligned to the reference's own

`contact_index` and falls back to the path mean **while saying so** in the

returned metadata — two different quantities must not share one field name

silently.

**The anchor lands correctly on all three swings.** True relative contact is 60

for every swing (`peak - start`):

| swing | window (user frames) | centre | error |

|---|---|---|---|

| 0 | [57, 64] | 60.5 | 0.5 |

| 1 | [60, 65] | 62.5 | 2.5 |

| 2 | [61, 65] | 63.0 | 3.0 |

DTW has no knowledge of where contact is; it sees four angle curves. Day 11

measured this on one swing at 4 frames, this reproduces it on three at ≤3.

### Aggregation chosen from measured curves, not argued for

The first implementation took the **median** over a ±10-sample window. That was

wrong, and the reason is worth recording: the median is robust on a PLATEAU and

destroys a PEAK, and the contact deviation is a peak — 5–6 steps wide.

Swing 1's elbow read 2.63 by median against a true peak of 15.93.

`probe_contact.py` swept ±2, 5, 10 and 20 samples across all three swings:

- **The extremum is insensitive to window width** once the window contains the

  peak — swing 1's elbow reads 15.93 at ±5, ±10 and ±20 alike. So for a joint

  with a real fault, the window constant does not control the answer.

- **It matters for joints without one.** Swing 1's knee stays inside ±3°, so the

  extremum picks the largest noise excursion and its SIGN flips between ±5

  (+1.69) and ±10 (−2.30). **±5 is the widest window at which every joint's sign

  is stable.**

Settled on the **signed extremum of a 3-step moving average** over ±2.5% of the

reference's samples. Smoothing doubles as the test that the peak is real: it

retains 82–88% of the raw extremum on all three swings, where a one-step

artefact would drop to about a third.

### Design gap 12 found and closed — DTW used four joints, MPC used three

`shoulder` was the `max_deviation` joint in two of three swings (7.94 and

17.00°) and **was not in `MPC_STATE_JOINTS`**. The joint the analysis reported

as the worst fault was invisible to the controller. Added with Q = 1.75, between

elbow's 2.0 and knee's 1.5.

**No code changed.** `SwingMPC` builds Q from the config dict in

`MPC_STATE_JOINTS` order, which is exactly what Day 8 bought by replacing the

positional list.

### The contact noise floor is per joint, and its mechanism is unknown

The active reference is built from swing 0, so swing 0 aligned against it is an

IDENTITY test and its deviation should be zero. It is not:

```

elbow 6.67    shoulder 6.40    knee 1.49    trunk 0.60

```

**A single scalar floor would be wrong in both directions at once** — it would

admit elbow noise as a fault and reject genuine trunk signal. Read against the

per-joint floors:

| swing | joint | deviation | floor | ratio | |

|---|---|---|---|---|---|

| 1 | shoulder | 14.94 | 6.40 | 2.33 | clear |

| 1 | elbow | 12.99 | 6.67 | 1.95 | clear |

| 1 | trunk | 3.67 | 0.60 | **6.11** | clear |

| 1 | knee | 1.29 | 1.49 | 0.87 | below floor |

| 2 | elbow | 11.17 | 6.67 | 1.67 | clear |

| 2 | shoulder | 8.37 | 6.40 | 1.31 | marginal |

| 2 | knee | −3.56 | 1.49 | 2.39 | clear |

| 2 | trunk | 3.30 | 0.60 | 5.50 | clear |

**Raw magnitude ranks the joints in almost the reverse of their

signal-to-noise.** Trunk reads only 3.7° but is the cleanest signal in the

project; shoulder reads 8.37° on swing 2 and is marginal. *(This is what forced

the two-step priority rule below.)*

**A mechanism hypothesis was tested and falsified.** The floor was first

attributed to resampling residual, then to path-discretisation error scaled by

each joint's angular rate at contact — both predict floor ∝ rate, so the

per-joint pattern does not discriminate between them. `probe_floor.py` tests

whether floor/rate is a shared constant:

```

joint       deg/sample   floor  floor/rate

elbow            3.996    6.67        1.67

knee             0.481    1.49        3.09

shoulder         2.996    6.40        2.14

trunk            0.886    0.60        0.68

floor/rate  mean 1.89   spread 0.68-3.09   cv 0.531

```

**Not supported.** Worse than a scattered constant: trunk's angular rate is

nearly twice knee's while its floor is 40% of knee's, so **the ordering itself

inverts** — angular rate is not the variable.

**Practical consequence: the floor cannot be predicted and must be measured.**

The procedure is to run the identity swing through the pipeline and read its

contact deviations, which is exactly how these four numbers were obtained.

*(Design gap 11.)*

### DTW distance converts linearly to degrees

Day 11's known-fault calibration was never used in code. Fitted through the

origin:

```

+5 deg elbow  -> 62.83     ratio 12.566

+20 deg elbow -> 253.31    ratio 12.665

```

The two ratios agree to 0.8%, so `DTW_DISTANCE_PER_DEGREE = 12.66` and a

distance can be reported honestly as a number of degrees. The +10-on-all-joints

case (271.46) predicts 253.2 if faults combine as an L2 norm — 7% out, enough to

support that reading and not enough to rely on.

This is what lets the score avoid invented units: pairwise mean 87.99 → **6.95°

equivalent**, noise floor 29.41 → **2.32° equivalent**.

**Reference-specific.** Must be re-derived whenever the reference changes.

### `scorer.py`

**The score measures REPEATABILITY, not correctness**, and `basis` says so on

every result. The reference is a self-baseline, so a distance against it

measures similarity to one of this player's own strokes. README §5's example

label "intermediate" implies a comparison against a population that does not

exist at n=1; the levels are now `highly repeatable / repeatable / variable /

inconsistent`.

**Per-swing typicality is structurally non-discriminating at n = 3.** With three

swings there are three pairs, so any two swings' mean-to-others share two thirds

of their data. Measured: 6.97 / 7.06 / 6.82° for three visibly different

strokes. A per-swing score returning the same number for every swing is not a

score, so typicality became the VIDEO-level basis (where pooling is the point)

and the per-swing headline became the contact deviation, which discriminates

(0.00 / 11.06 / 5.64).

The cost is that the per-swing headline depends on the reference and is a

tautology for the swing the reference came from — handled explicitly below.

Constants are split into two kinds in config, because only one kind survives a

change of reference unexamined: **measured** (`DTW_DISTANCE_PER_DEGREE`,

`DTW_NOISE_FLOOR`, `CONTACT_NOISE_FLOOR_DEG`) and **presentation choice**

(`SCORE_ZERO_AT_DEG`, `CONTACT_SIGNIFICANCE_RATIO`), each labelled as such.

### `feedback.py` — the priority rule is two steps

`control_output["priority"]` sorts by raw magnitude across joints whose noise

floors differ about tenfold, so it ranks joints close to the reverse of their

reliability, and lists joints below their own noise. **`feedback.py`

deliberately does not reuse it.**

Filter by significance FIRST, then sort by magnitude. Magnitude is still the

sort key after filtering, because it is what a player can act on: a 15° shoulder

difference deserves more attention than a 3.7° trunk difference even though the

trunk measurement is cleaner.

Three confidence levels reach the report — `clear`, `marginal`, `saturated` —

and the wording differs for each. All phrasing says "unlike your own baseline",

never "wrong": the same numbers under a professional reference would license

"incorrect", and these do not.

### Feedback and summary are derived, not stored

`Swing.feedback` and `Task.summary` were initially written as new columns. That

would have required deleting the database (design gap 6) — and `models.py`

already records the right answer for `consistency_detail()`:

> a pure function of values the swings already own, so a column would be a

> second copy that can fall out of step with the first — and adding one would

> need a migration that create_all cannot perform.

Feedback is exactly that. Moved to `Swing.feedback_detail()` and

`Task.summary_detail()`, computed in `to_dict()` / `to_result_dict()`. **Zero

migration, no database delete.** Only `score` is stored, because `score_total`

and `score_level` are denormalised columns that already exist.

Import direction stays clean: `models → feedback → scorer → config`, no cycle.

### Four bugs in this session's own work

Recorded because three are shapes this log has already seen.

1. **The baseline swing recommended a correction to itself.** Swing 0's knee

   landed at ratio 1.0024 — above the floor only because the floor is stored

   rounded to two decimals — and was classified `marginal`, producing "Possibly

   bend the knee more by about 1 deg" on the reference stroke. The real fault

   was not rounding: **`is_reference_swing` was computed and used only to write

   a caveat, never to suppress output.** A correct value computed and not

   connected to where it matters — the same shape as Day 8's `main.py`

   redeclaring config constants. Fixed by forcing every joint on the baseline

   swing to `noise`, which is true by construction.

2. **`rollout_demo()` hardcoded `{"elbow", "knee", "trunk"}`** and raised

   `KeyError` the moment shoulder joined the state vector — reintroducing

   exactly the desynchronisation Day 8's keyed dict was meant to rule out. The

   CLI had one flag per joint for the same reason; both now build from

   `MPC_STATE_JOINTS`.

3. **`feedback.py`'s CLI read `result["perception_meta"]`**, which

   `to_result_dict` nests inside `video_meta`. Nothing failed; one line silently

   vanished, so the CLI showed less than the frontend would. Day 11's

   `load_reference()` bug in miniature.

4. **`git checkout -- backend/config.py` run from inside `backend/`** failed

   with `pathspec did not match`. Harmless only because it failed — from the

   repository root it would have discarded the session's work. Day 7 recorded

   this exact rule.

### Verification

`IMG_7718.mov`, full pipeline, after all changes:

```

OVERALL   63/100   repeatable

  pairwise mean 87.99 -> 6.95 deg equivalent (floor 2.32 deg)

swing 0   100/100  highly repeatable  [BASELINE]   0 targets

swing 1    26/100  variable                        3 targets

swing 2    62/100  repeatable                      4 targets

```

**Regression clean across three rounds of changes.** `dtw_distance` 29.41 /

101.50 / 94.80, pairwise 91.17 / 85.21 / 87.59, cv 0.0341 — bit-identical to

Day 11 throughout. The alignment layer was never touched, and it shows.

`score_total` went from `[None, None, None]` to `[100, 26, 62]`;

`to_result_dict()` gained `summary` and per-swing `feedback` with all three

layers; a perception-only run returns `{}` for both rather than raising.

### Milestone status

**Phase 3 is complete.** All four pipeline stages plus scoring and feedback run

end to end on real tennis footage. `Swing.score` is populated for the first time

since the project began.

Not covered: overlay rendering (README §3.5) has not been started, the frontend

does not exist, and blocker 2 (the reference is a self-baseline) is unchanged.

---

## Day 13 — The Reference Is Not a Self-Baseline, and a Cross-Clip Test

**Status:** Complete — a misread requirement corrected across code and wording,

plus the first run on footage the pipeline had never seen. That run reproduced

the project's strongest result and exposed a new silent failure.

### The misread requirement

For a full session the reference was described as "one of the user's own

strokes", and that description was written into both code and user-facing text.

**It is not.**

`backend/reference/forehand.json` is loaded from one path and is the same file

for every upload. It belongs to the system. That it was extracted from IMG_7718

swing 0 is a provenance fact, and it coincides with the uploader only when that

same clip is re-run.

The error came from the only qualifying clip being both the reference's source

and the only test input, so a special case looked like the general case. This is

the Day 10 lesson — always read the file, not the log — applied to a

requirement rather than to code. Nothing in the pipeline was wrong; the

description of it was, and the description had been written into three places.

**What the reference does and does not claim, stated once so it is not lost

again:** one recorded forehand, chosen because it was the cleanest of three

takes on the only qualifying footage, never validated as good technique. A

deviation against it means "unlike the reference", not "wrong". That is why

`basis` is `"repeatability"` on every score.

### Three places the assumption had leaked

**1. `is_reference_swing` matched on the frame window alone.** The reference's

window is `[94, 253]`. A segment is a fixed span either side of a detected peak,

so its start frame is essentially arbitrary — another person's upload can land

on `[94, 253]` by coincidence, and that swing would then be treated as the

identity case with **every recommendation for it silently suppressed**.

Fixed by requiring the source video to agree too. Both facts already existed in

provenance (`source_video`, `window_frames`) and were simply not being read —

the same shape as Day 11's `load_reference()` bug, where the information was in

the file and never arrived at the caller.

`trajectory_aligner.reference_identity()` extracts them, `_stage_aligning`

stamps them into `error_analysis`, and `scorer.is_reference_swing()` compares

against `task.original_filename`, which `models.to_result_dict()` now exposes so

the offline CLI can make the same check as the API path. Seven scenarios

verified, including the coincidence case and a Windows-vs-POSIX separator in the

recorded path.

**2. Every user-facing line said "your own baseline".** Rewritten to name the

reference as a stored stroke of unverified correctness. `feedback.py`'s module

docstring now carries the rule explicitly, because the wrong phrasing reads

perfectly naturally and would have survived another review.

**3. The debug scripts asserted it.** `check_control.py` printed "Swing 0 built

the reference" unconditionally, and `run_check.py` printed the

near-zero-to_reference caveat unconditionally. Both now decide from the data via

the same `scorer.is_reference_swing`, and say the opposite when no swing

matches.

### CONTACT_NOISE_RATIO — the noise band gets a margin

The reference swing's own knee measured a ratio of **1.0024** against its floor,

was classified `marginal`, and produced "possibly bend the knee more by about

1 deg" — on the stroke the reference was cut from.

Day 12 fixed the symptom by forcing every joint on the identity swing to

`noise`. Right but incomplete: it only fires when the identity is detected, so a

real user whose deviation sits on its floor gets the same uninformative

sentence. And rounding was never the real problem — a ratio of 1.02 is not

meaningfully different from 1.00 for anyone.

`CONTACT_NOISE_RATIO = 1.1` replaces the hardcoded 1.0 cutoff. Deliberately

narrow: it removes only the band where a deviation and its own floor are

indistinguishable, and the marginal band (1.1 to 1.5) still reports, hedged. On

the measured data it changes exactly one verdict.

### Numbering convention, settled

User-facing text is 1-based ("swing 1" is the first stroke); everything a

machine reads — `swing_index`, JSON keys, the debug scripts — stays 0-based.

`feedback.py` was already correct and the debug scripts are correct for their

audience. Recorded because both appear in one terminal session, where "swing 1"

then means different strokes in each.

### Two errors found in the reference file itself

Neither is code. Both would mislead anyone reading the provenance later, which

is exactly what provenance exists to prevent.

**A `known_limitations` entry is factually false.** It states "Clip failed

check_clip.py duplicate-frame detection." Day 9 recorded IMG_7718 PASSING:

duplicate ratio 0.000, effective fps 60.0 — and the same provenance block

records `source_frame_count: 727` and `source_fps_nominal: 59.975`, consistent

with a genuine high-rate capture. The line is boilerplate carried over from the

Roger build.

It matters because it declares no time-derived quantity from the clip valid,

while `contact_frame_source: 154` came from the wrist-speed peak, which is

time-derived. Read literally, it invalidates the reference's own contact index.

Not fixed by hand: the file is generated, so the fix belongs in

`build_reference.py`, which should write limitations from the actual

`check_clip` result rather than from fixed text.

**`advisory_phases` declares a contract nothing enforces.** The shipped

reference lists `"takeback"`, and its provenance says takeback deviations are

excluded from scoring and MPC state. No code reads the field. DTW aligns the

whole series, and the contact window (`contact_index +/- 5`, samples 70-80

against a takeback of `[0, 75]`) straddles the boundary.

Harmless in practice — samples 70-74 are the instant before contact, not the

truncated opening — but it holds by accident. Either honour the field or drop

it.

---

### Cross-clip test: IMG_7704 as a user upload

First run on footage the pipeline had never seen. IMG_7704 is the Day 8 INDOOR

PROXY — a frying pan swung on the spot, not tennis — which makes it an unusually

good test: the measurement should still behave and the coaching output should be

meaningless.

`check_clip.py` PASS: duplicate ratio 0.000, 635 frames at 57.5 fps, plus two

warnings worth having (fps below the 60 target; container frame count off by 28,

so the index is unreliable and decoded counts should be preferred over seeks).

#### The strongest result reproduced on a completely different motion

| swing | contact window centre | true contact | error |

|---|---|---|---|

| 0 | 104.5 | 58 | **46.5** |

| 1 | 61.5 | 58 | 3.5 |

| 2 | 60.0 | 58 | 2.0 |

Ignoring swing 0 (see below), the anchor lands within 3.5 and 2.0 frames — the

same range as IMG_7718's 0.5 / 2.5 / 3.0.

**A different motion, a different implement, indoors, at a different frame rate,

against a reference built from a tennis forehand — and DTW still places contact

to within a twentieth of a second while seeing only four angle curves.** Day 11

measured this on one swing of one clip; it now holds across two clips and five

swings of visibly different movements. That moves it from "possibly overfit to

this footage" toward a property of the method.

#### NEW SILENT FAILURE — the contact anchor is never checked

Swing 0's segment is `[17, 170]` with its peak at 75. `75 - 17 = 58`, but the

`pre` window needs 60 frames: **the head of the stroke was truncated by the

start of the video.** Day 8 recorded the tail truncation on this clip's third

swing and did not record this one.

With the takeback's opening missing, DTW compresses the reference's early phase

into what remains, the whole path shifts, and the contact anchor lands in the

follow-through — 0.8 s late, roughly a third of a swing.

The give-aways were all in the output and nothing looked at them: path steps

`[112, 122]` against `[92, 102]` and `[89, 99]` for the same reference sample;

`max_deviation` of elbow **-44.15** against about -31 for the other two; and

most telling, an elbow contact deviation of **-11.54 on swing 0 against +22.55

and +22.72 on swings 1 and 2** — same person, same clip, opposite sign, 34

degrees apart. Not a technique difference: different phases being compared.

**The system published four confident recommendations for that swing anyway.**

The check is cheap and the data is already in hand: `peak_frame - start_frame`

is the true contact and `anchor["user_frame_offsets"]` is what DTW chose.

`check_control.py` already prints the difference; nothing acts on it. Design gap

14. The right response is the noise floor's — say "this swing could not be

measured reliably" rather than issue advice anchored to the wrong instant.

#### Pairwise independently flagged the same swing

```

        0        1        2

  0     .   217.95   180.79

  1  217.95     .   108.55

  2  180.79  108.55     .

pairwise  mean 169.10  cv 0.3290      (IMG_7718: 87.99, cv 0.0341)

```

Swings 1 and 2 are 108.55 apart; both are 180-218 from swing 0. **Swing 0 is the

outlier, and pairwise found it without knowing about the reference or the

truncation.** Two independent lines of evidence, one needing no reference at

all, converging on the same stroke.

The cv also rose roughly tenfold on a genuinely inconsistent set, which is the

first evidence that 0.0341 on IMG_7718 was measuring something real rather than

being small by construction.

#### Why the two clips differ, decomposed

They look similar to the eye and score three times apart. The comparison that

matters is against IMG_7718's non-identity swings, not against the 29.41

identity residual:

| | distance | degree equivalent |

|---|---|---|

| IMG_7718 swings 1, 2 | 101.5 / 94.8 | 8.0 / 7.5 |

| IMG_7704 swings | 301 / 247 / 283 | 23.8 / 19.5 / 22.4 |

Roughly 8 degrees against 20. **A 20-degree joint-angle difference is not

visible to the eye**, so there is no contradiction to explain — but the

contributions cannot currently be separated:

- **Different quantity.** The eye tracks the arm's path through space; the

  system measures joint angles, and two arms can trace similar arcs with elbows

  20 degrees apart. The eye also watches the whole motion while the system

  compares a 0.08 s window.

- **Real movement differences.** No ball, so no deceleration at contact — the

  elbow reads more extended (+22 on both clean swings). No weight transfer — the

  trunk deviation carries the highest signal-to-noise in the project, 8-9x its

  floor, consistently across swings. Different implement.

- **Measurement differences.** Different room, camera distance, frame rate. Day

  8 measured that changing the setup alone moves the leg controls, which the

  swing does not touch, by up to 60%.

- **The noise floors do not apply.** They were measured on IMG_7718 and are a

  LOWER BOUND for anyone else.

The last two cannot be separated from the third without a controlled shoot: same

person, same camera setup, both motions. Exactly the confound Day 8 identified

in the camera-angle experiment, in a new place.

One data point argues the difference is phase-localised rather than a constant

offset: IMG_7704's whole-clip elbow median is 127.6 degrees (Day 8) against the

reference window's 125.68 — nearly identical — while the contact-window

deviation is 22 degrees. Testable with `plot_angles.py`, not yet done.

#### Two behaviours still not exercised

**Saturation still never fires.** The largest deviation was 22.72 degrees

against the 27.7 threshold, so every joint stayed in the linear region even on

footage this different. The `B = -I` change worked better than expected, and the

cost is that the saturated path has **zero real-data coverage**.

**The score floor saturates.** `SCORE_ZERO_AT_DEG = 15.0`, so swings at 19.5 and

22.4 degrees both score 0 — the same number for measurably different strokes.

Not wrong (0 means "off the scale") but it reads as broken. That anchor came

from README section 3.3's elbow band width and is marked a presentation choice;

there is now a second clip to reconsider it against.

#### Operational note

`check_gate.py` takes `--video`, not a positional argument. The run was made

without it and **the gate never executed**. Not fatal here — `check_clip`

passed, zero frames were interpolated, all four joints produced values — but the

Phase 3 admission gate was skipped, which is the step meant to run before

trusting any of this.

### Milestone status

No milestone moved. Phase 3 remains complete; overlay rendering, the frontend

and deployment are unchanged. What this session produced is a corrected

description of what the system does, a silent-failure class not known before,

and the first evidence that contact anchoring generalises beyond the clip it was

found on.

---

## Day 14 — Adaptive process noise, re-measured floors, per-joint thresholds

Diagnostics in `notebooks/kalman_filter_report.ipynb`; threshold work in
`notebooks/threshold_calibration.ipynb`.

**The filter was measurably wrong at contact, and it had been all along.**
With one process-noise constant, the filter distrusted measurements exactly
where the constant-velocity model breaks down. Elbow angle was pushed the *same
direction* at all six contacts — `bias_ratio` 1.00, mean +4.13°. A
recommendation whose direction is set by the filter rather than the stroke is
not a recommendation.

**Diagnosis, in order, with two hypotheses eliminated.** A time-shift test
showed lag explained only ~25% of the offset (measured lag 0–1 frames), so the
RTS backward smoother — the leading candidate — was dropped. Peak-shaving was
eliminated too: `span_kept` came out ≥100% on four of six knee cases, so
smoothing was not flattening a real peak.

**Fix: speed-scaled process noise** (`KALMAN_ADAPTIVE_ACCEL`, 20 → 200 m/s²),
driven by `analyzer.compute_wrist_speed` per joint. Each joint's own quiet
baseline is subtracted before normalising against one global reference — without
that subtraction every joint including the hip sat at the ceiling all clip,
because landmark noise differenced frame to frame reads as motion.

Result: contact disturbance 2.71° → 1.19°, quiet-frame jitter unchanged or
slightly better, elbow `bias_ratio` 1.00 → 0.27. `adaptive=False` reproduces the
old filter bit for bit.

**Bone-length CV gets slightly worse, and that is expected.** MediaPipe error is
correlated between the two ends of a limb, so it partly cancels in the
difference that forms a bone vector; filtering each coordinate independently
de-correlates it. The pipeline consumes angles, which depend only on bone-vector
*direction*. Kept as a regression check, not a target.

**Floors re-measured** (gap 11 closed). `measure_noise_floor.py` drives the real
stages and prints a pasteable config block. Run with the flag off it reproduced
the four old constants **exactly**, which is the evidence that the method is
sound and the numbers really moved: elbow 6.67 → 1.75, shoulder 6.40 → 1.88.
About 4.9° of what had been recorded as measurement precision was the filter.

**Reporting thresholds decoupled from the floors** (`CONTACT_REPORT_MIN_DEG`).
A pure ratio test lets a joint's *reporting* sensitivity be set by its
*measurement* precision, which are different questions. trunk is the case that
forced it: floor 0.71 makes a 2.34° deviation read as 3.29x and publish, while
the same 2.34° at the elbow reads as 1.34x and says nothing — the
best-measured joint ends up the most talkative.

Upper-body thresholds are **biomechanical** (5.0°, matching `MPC_Q_WEIGHTS`'
existing elbow-first ordering); knee and trunk at 8.0° are **stop-losses** for
gaps 20 and 21, not a judgement that the legs matter less. The distinction is
recorded in `config.py` because in six months nobody can tell a principle from a
workaround by looking at the numbers.

Chosen at 5.0 over 4.0 and 6.0: at 6.0 IMG_7718 swing 3 goes **silent**, its
largest deviation across all four joints being 5.63°. The current setting sits
0.63° from silencing a swing. Widening further also steadily shifts the output
toward IMG_7704, the clip with the known anchor problem — a cost that does not
show up in the summary counts.

**A silence is not a finding.** `classify_joint` gained a fourth verdict,
`sub_threshold`, kept separate from `noise` because they have different causes:
IMG_7718 swing 2's elbow at 4.88° is 2.79x its floor, entirely resolvable and
withheld only by policy. `suppression_reason` carries the cause so `feedback.py`
can give the true one. trunk currently publishes nothing at all, so the report
now says so, ending with *"That is not a finding that they were correct."*

**Known side effect:** the score moves when a reporting threshold moves, because
`contact_degrees` sums excesses over `clear` joints only. IMG_7718 swing 2 went
29 → 36 with no change to the stroke.

**Also found, not fixed:** gaps 18–23.

---

## Day 15 — Frontend and Per-Swing Overlay (Phase 4)

**Status:** Complete. Written up on Day 16 from the code and the Sep 14
commit, which landed without a log entry.

### Overlay rendering (`overlay.py`, README §3.5)

Two decisions were taken before any of it was written, both from Day 14's Next
list:

- **Colour is deviation from the reference, not an absolute angle band.**
  README §3.5 had green/yellow/red by whether an angle sits inside a
  biomechanical range. The reference itself fails those ranges (trunk by about
  half), so a video coloured that way would mark the reference stroke as
  faulty. Colour comes from `scorer.classify_joint`, the same ladder the report
  uses, with the same floors and reporting thresholds. **A joint drawn red is a
  joint listed in Layer 3; one drawn green is one the report is silent about.
  They cannot disagree, because there is one ladder.**
- **One clip per swing, not the whole take.** About 74% of the test clips'
  frames belong to no swing. Clips are written as
  `{task_id}_swing{n}_overlay.mp4` and the URL is derived from that name at
  read time, so no column and no migration (gap 6).

The index problem: `_dense` drops any frame where a joint is unusable, so an
index into the angle series is not a frame offset. The DTW path, the deviation
curve and the anchor offsets all live in that dense space.
`trajectory_aligner.filtered_angle_series_with_offsets` returns the mapping
(`kept_frame_offsets`) from the same `compute_series` pass. When the mapping is
absent the renderer falls back to identity **and says so on the video**,
because a silent fallback is indistinguishable from correct output on the one
clip where it happens to hold.

The skeleton is drawn from raw 2D landmarks; the angle numbers are the
Kalman-filtered values the report uses. The footer says so on every frame.

Browser playback: overlays are re-encoded with ffmpeg when it is on PATH, and
a clip that could not be made browser-safe is flagged. (Day 16 found that on
Linux this is not optional.)

`TaskStage.RENDERING`, anchored at 92% in `STAGE_PROGRESS` since Day 8 and
unused until now, became the pipeline's fifth stage.

### Frontend (React + Vite)

Three pages — Upload, Progress, Report — and four components: `StateLayer`,
`ErrorLayer`, `ControlLayer`, `SwingSelector`. `/report/sample` renders a
mock result with no backend.

**The field contract is `models.Task.to_result_dict` and `Swing.to_dict`, not
`schemas.py` and not README §5**, both of which describe an earlier shape
(`status_estimation`, `mpc_targets`, `priority`). `frontend/README.md` lists
every field the report binds to.

Two things done on purpose: the report does not use `control_output.priority`
(it sorts by raw magnitude across joints whose floors differ tenfold); and
`targets[].confidence` is handled for exactly its three values, so an unknown
one falls through as the raw string instead of rendering as `clear`.

### Milestone

Phase 4 met: three-layer report and swing selector render in a browser against
real results, with overlay clips per swing.

---

## Day 16 — Deployment: Qualification, Anchor Check, Docker, Railway (Phase 6)

**Status:** Complete — closed beta live on Railway. Work ran Dec 11-13, 2026,
against a plan for Dec 14 - Jan 3 that was cut to a minimal usable system
first.

### Scope decisions

- **One Docker service.** FastAPI serves the API and the built frontend from
  one origin: no CORS, and overlay `<video>` sources load same-origin. The
  Vercel + Railway split in README §4 was dropped.
- **SQLite on a volume**, not PostgreSQL. Acceptable for a beta; it is what
  makes gap 6 urgent now rather than later.
- **The reference stays the developer's own stroke** for v1, presented as "a
  reference stroke" and versioned, so it can be swapped.
- **Lean data consent**: one unchecked box; no questionnaire yet.
- Single branch (`main`). Railway deploys every push to it.

### Making the backend installable on Linux

`backend/requirements.txt` was **UTF-16** (a PowerShell `pip freeze >`
redirect), which pip on Linux cannot read. It also pinned both `opencv-python`
and `opencv-contrib-python`, which both ship `cv2` and overwrite each other.

The plan was "headless OpenCV only, drop matplotlib and sounddevice". **Not
possible:** mediapipe 1.0.0's own metadata requires `opencv-contrib-python`,
`matplotlib` and `sounddevice`, so pip reinstalls them. Kept and pinned;
`opencv-python` removed; the image gets `libgl1` and `libglib2.0-0` for the
non-headless build. All 37 pins resolve to manylinux wheels for CPython 3.11.
Python 3.13 cannot install `pydantic_core 2.14.1` from wheels — the runtime
must be 3.11.

A fresh venv from the new file reproduced the IMG_7718 regression to every
printed digit.

### Gap 5 closed, and `SWINGSCORE_DATA_DIR`

All runtime files — uploads, outputs, a new `landmarks/` directory and the
SQLite file — move under `SWINGSCORE_DATA_DIR` when it is set (`/data` in the
image). Unset, every path is unchanged.

`config.DATABASE_URL` was deleted. Nothing read it; it pointed at the project
root while `database.py` used `backend/`; and **its comment told the reader to
delete `backend/swingscore.db*` as orphans, which was the live database.**

### Model file committed

`pose_landmarker.task` (5,777,746 bytes, sha256 `59929e1d…574a`) is now
tracked through a `.gitignore` exception. Every measured threshold was
calibrated on this exact file; downloading a "latest" model at build time
could change the landmarks under them with no error. Its size and contents
(two tflite files dated Apr 2023) suggest the lite variant; not verified
against Google's copy, which this environment could not reach.

### Gap 18 closed — uploads are qualified

New `qualification.py` is the single home of both verdicts:

- `check_container(path)` runs **before MediaPipe**: fps, duration,
  orientation, duplicated frames. A bad clip fails in seconds.
- `check_landmarks(frames, fps)` runs **after extraction and interpolation,
  before segmentation**, on the frames the pipeline already has, so MediaPipe
  never runs twice.

Both return developer-facing `failures` and plain-language `user_reasons`.
`ClipRejected` carries the latter, and the pipeline's failure handler writes
only those, plus a shooting hint, to `error_message` — no stage name or
exception type for a verdict on the footage. "No swings detected" became a
`ClipRejected` too. `check_clip.py` and `check_gate.py` became thin printers
over the same functions; `check_clip.py`'s hand-copied thresholds are gone.

`check_clip.analyse` held every frame in memory, about 1 GB for a 4K clip once
differenced. `check_container` streams: the previous frame and one float per
frame. Same 0.3x INTER_LINEAR downscale and int16 difference, so verdicts are
identical; verified old against new on five clips.

| clip | duplicate ratio | verdict | user sees |
|---|---|---|---|
| IMG_7684 | 0.635 (Win) / 0.637 (Linux) | reject in seconds | repeated frames; portrait |
| Roger.mp4 | 0.344 | reject | repeated frames |
| IMG_7718 | 0.000 | pass both | — |
| IMG_7701 | 0.000 | pass container, **reject gate** | "Your elbow was hidden for 0.7 s in a row, starting 8.1 s into the video" |

IMG_7701's hole was 38 frames from frame 483 on Linux and 0.7 s on Windows,
against Day 8's 41 frames from 480 — measured now after interpolation, and on
different decoders. Far over the 6-frame limit either way.

Also fixed: the progress page printed "It stopped during **failed**" on every
failure, because `Task.fail()` sets the stage to FAILED.

### Gap 14 closed — the contact anchor is checked

`pipeline._check_anchor` compares the anchor window's centre, mapped from
DTW's dense index to frame offsets through `kept_frame_offsets`, with the
swing's own wrist-speed peak (`peak_frame - start`).
`CONTACT_ANCHOR_MAX_DRIFT_SECONDS = 0.15`: good swings drift 0.008-0.058 s on
both clips, the truncated one 0.79 s.

Beyond the limit the swing is **withheld, not forced to "noise"**:
`scorer.score_swing` marks every joint `unmeasured` with reason
`contact_not_located`, and the **score is None — left to the formula, a swing
with every joint withheld would score 100**. `feedback` says "could not be
measured reliably" instead of "nothing differed". `overlay` draws the swing's
joints neutral, because colouring them from the shifted curve would show red
joints the report says nothing about; the contact window and fastest-frame
marks stay, since their distance apart is the evidence.

Verified on Windows: IMG_7718 unchanged, all three reliable; IMG_7704 swing 0
`reliable=False`, drift 0.79 s, score None.

### Finding: Windows and Linux are different instruments

Running the pipeline in a Linux environment with the same pins, against the
Windows-built reference:

| | Windows ref, Windows run | Windows ref, Linux run | Linux ref, Linux run |
|---|---|---|---|
| floor elbow / shoulder / knee / trunk | 1.75 / 1.88 / 1.58 / 0.71 | 2.30 / 5.42 / 4.04 / 2.55 | 1.52 / 1.52 / 1.79 / 0.69 |
| identity distance | 22.30 | **49.60** | 22.11 |
| per degree | 12.66 | — | 12.77 |

The reference measured against itself doubles across platforms. Segmentation
moved too: IMG_7704's first stroke is `[17,170]` on Windows and `[66,219]` on
Linux, so the drifting swing is swing 0 on one and swing 1 on the other. The
likely causes are the video decoder and MediaPipe's CPU kernels; not isolated.

**The right column is the point:** with a reference built in the same
environment, measurement quality returns to the Windows-native level. So the
fix is not to re-measure floors against the old reference — that would fold
the platform difference into "noise" and push it into every user comparison —
but to build the reference where the pipeline runs. Gap 24.

Two constants turned out stale even on Windows: `DTW_NOISE_FLOOR = 29.41`
(Day 11; the identity distance had been 22.3 since Day 14) and
`CONTACT_NOISE_FLOOR_DEFAULT_DEG = 6.67` (Day 12's elbow floor).

### Guards and consent

- Invite code from `SWINGSCORE_INVITE_CODE`, checked with `compare_digest`
  before anything is written; unset means no check.
- `_ANALYSIS_LOCK`: one analysis per process; others wait at `queued`, and the
  progress page says why.
- `MAX_UPLOAD_BYTES` 200 MB -> 100 MB.
- `Task.research_consent`, `consent_text_version`, `consent_recorded_at`.
  Consented uploads keep the original and get `landmarks/{task_id}.json.gz`:
  3D world landmarks and visibilities after interpolation, no images, with the
  git commit, mediapipe version, reference id and consent wording version —
  217 KB for IMG_7718. Without consent the original is deleted when the
  analysis ends, including rejections and crashes. The local database was
  rebuilt for the new columns (gap 6, a fourth time).
- `landmarks/`, `docker_data/`, `db_backup/` and `backend/result.json` added
  to `.gitignore`. `landmarks/` holds user data and was one `git add .` away
  from the repository.

### Frontend from FastAPI

`main.py` mounts `frontend/dist` after every API route. Client routes
(`/report/<id>`, `/progress/<id>`) fall back to `index.html`, so reloading or
sharing a report works; unknown `/api/` and `/outputs/` paths stay JSON 404;
`resolve()` plus a parent check keeps `../` inside dist. The upload page got a
shooting guide (it had said "filmed side-on", contradicting the 45 deg
protocol), the report a bookmark hint, and the swing tabs lost their level
word, which read as a verdict on consistency.

### The image

`Dockerfile`: Node 22 builds the frontend; `python:3.11-slim-bookworm` runs
it — pinned to bookworm because the unsuffixed tag follows newer Debian, where
`libglib2.0-0` is renamed. One uvicorn process, `PORT` from the platform.

**ffmpeg is mandatory on Linux.** OpenCV's own H.264 writer fails there
(`h264_v4l2m2m` cannot open); overlays play only because `overlay.py`
re-encodes through ffmpeg. Verified output: H.264, yuv420p.

iPhone footage is HEVC; it decodes in the image.

### Reference rebuilt and recalibrated in the image

`build_reference.py` now runs `check_container` and writes its real verdict
into `known_limitations` (gap 16), and states that `advisory_phases` is not
read (gap 15). New `calibrate_dtw_scale.py` re-derives
`DTW_DISTANCE_PER_DEGREE` (known-fault fit through the origin, reproduces
12.66 on the old reference) and `DTW_NOISE_FLOOR` (the identity swing through
the full pipeline). Three commands now rebuild and recalibrate a reference.

Run inside the image with the backend folder mounted over `/app/backend`.
Results matched the earlier Linux dry run to every digit, which confirms that
environment and the image agree. Regression in the rebuilt image: see the
reference record.

### Railway

Hobby plan, volume at `/data`, invite code variable, generated domain. The
first live upload of IMG_7718 **died during rendering**: no traceback, a
restart, and the progress page showing "No task".

- **Memory.** `docker stats` locally: **1.54 GiB** at 906% CPU against the
  trial's 1 GB. Rendering decodes the 4K clip a second time. Moved to Hobby
  rather than lower `ANALYSIS_LONG_EDGE_PX`, which would invalidate every
  calibration. Gap 25.
- **The task survived; the page did not.** The volume was fine:
  `/api/task/<id>` still returned `processing / rendering / 92`. Two bugs:
  nothing ever marks an orphaned task failed, so it would sit at 92% forever;
  and the progress page treated one 502 during the restart as "no such task"
  and stopped polling. Fixed: `main._fail_interrupted_tasks` fails pending and
  processing tasks at startup with "please upload again" (safe only with one
  process); the page stops only on 404 and otherwise retries every 4 s with a
  "lost contact" note.

After both fixes, on the live site: wrong or missing invite code rejected;
IMG_7718 analysed with consent; overlay plays on a phone; IMG_7684 rejected in
seconds; a manual redeploy keeps earlier reports.

### What this does not cover

Five-video integration (README §7) — two clips, one player. No user has
uploaded yet. Memory at 1080p was not measured. The lock is not FIFO.

### Milestone

**Phase 6 deployment met: accessible via public URL, closed beta.**

---

## Day 17 — Cleanup: one source per decision

No measured number moved. Nothing here changes a stored result or a
calibrated constant. Every change but one removes a second copy of
something; the exception is the geometry gate, which can now reject an
upload that would have passed before.

- **Deleted** `backend/schemas.py` (unused, old result shape),
  `angles.PHASE3_GATE` / `gate_for_phase3` (gap 3), and the stale
  artefacts `reference/forehand.json.bak`, `result_7704.json`,
  `result_7718.json`. All remain in git history.
- **Noise floor lookup has one home.** `pipeline._floor_for` duplicated
  `scorer.noise_floor_for` line for line; the pipeline now calls the scorer.
- **Significance is decided only in `scorer.classify_joint`.** The pipeline
  used to also store `mpc_targets[joint].above_noise_floor`, judged at ratio
  1.0 while the scorer uses `CONTACT_NOISE_RATIO` (1.1), and nothing read it.
  Removed. `noise_floor` itself is still stored, deliberately: it is the
  snapshot `classify_joint` re-judges against at read time, so a later
  recalibration does not silently change old reports. Rows written before
  today still carry the old field; it is harmless and unread.
- **`_basename` existed twice** (`scorer`, `trajectory_aligner`). Now
  `paths.basename_any`, in a dependency-free module so `scorer` does not
  import the aligner (and through it opencv).
- **Gap 22** — the withheld-joints sentence is now emitted only by
  `feedback.build_control_layer`; `scorer` no longer adds it to `caveats`, and
  `Report.jsx` no longer needs its tail-matching `dedupe`.
- **Gap 19** — `config.PAIRWISE_MAX_SWINGS = 12`, read by both
  `trajectory_aligner.pairwise_distances` and `scorer.score_video`. Above the
  cap the video note now says the cap was the reason instead of "needs at
  least two swings".
- **Geometry gate.** Deleting `PHASE3_GATE` exposed that production never
  checked saturated or out-of-range rates, and both statuses count as usable,
  so `GATE_MIN_USABLE_RATE` is blind to them. `check_landmarks` now limits
  both per required joint (0.05 / 0.02, provisional). Measured on the
  consented IMG_7718 landmark archive (727 frames): 0.000 and 0.000 on all
  four joints, closest approach to a bound 16 deg (knee 163.7 vs 180), so the
  reference footage still passes. Synthetic checks on that archive: 10%
  straight-arm frames rejected with a plain reason, 5% folded-elbow frames
  rejected, 4% straight-arm frames pass. The range itself is defined once, in
  `angles.ANATOMICAL_RANGE`; config's unused `ANGLE_VALID_RANGE_DEG` and
  `ELBOW_PLAUSIBLE_MIN_DEG` (which said elbow 30 where angles says 25) were
  removed. Still open: gap 13, trunk is not a required joint, so its rates
  are not gated.
- `.gitignore` now covers SQLite's `*.db-shm` / `*.db-wal` sidecars. CODEMAP
  updated (24 filters, SQLite in production, five verdicts, `qualification`,
  `overlay`, `paths`, `calibrate_dtw_scale`).

Checked by running `scorer.score_video` and `scorer.score_swing` +
`feedback.build_control_layer` on synthetic targets: the >12 note is right,
and the withheld sentence appears exactly once. Image regression re-run
(`run_check.py` on IMG_7718 in the container, after all of the above): segments,
to_ref 22.11 / 91.42 / 107.53, pairwise 85.31 / 99.63 / 90.30 (mean 91.74,
cv 0.0792) and anchor drift 0.000 / 0.042 / 0.050 s all identical to the
previous image runs; the clip passes the new geometry gate; the withheld
sentence appears once per swing; `above_noise_floor` is gone from
`mpc_targets`.

### Gap 6 closed — Alembic

`create_all` only creates missing tables; it cannot add a column to one that
exists. Day 16 dodged that by rebuilding the database before any user data
existed. Production now holds user data, so the schema moved to Alembic
(1.20.1, with Mako 1.4.3 and MarkupSafe 3.0.3 pinned).

- `backend/alembic.ini`, `backend/migrations/`. `env.py` takes the engine from
  `database.py`, so the CLI and the app cannot disagree about which database
  they mean (the gap 5 failure in a new place).
- **Baseline `0001`** was autogenerated from the models and then given the
  same constraint order `create_all` emits, so a fresh database and the
  production one have byte-identical schema SQL. `alembic check` reports no
  pending operations.
- **`init_db()` migrates on every start.** A database with our tables and no
  `alembic_version` is adopted: its whitespace-normalised `sqlite_master` SQL
  is compared with what `0001` builds in a scratch in-memory database, and only
  an exact match is stamped. A mismatch raises and the app does not start;
  nothing is written. Stamping a mismatched database would record it as
  current while it is not, and every later migration would start from the
  wrong place without any error. Non-SQLite databases are never adopted
  automatically.
- **Foreign keys are switched off during migrations.** SQLite rebuilds a
  table for most column changes, and `swings.task_id` is ON DELETE CASCADE.
  Demonstrated on a copy of the Day 16 database: a naive rebuild of `tasks`
  with foreign keys on left 0 of 9 swings. `env.py` turns them off before the
  migration transaction (the PRAGMA is ignored inside one), runs
  `foreign_key_check` afterwards, and turns them back on.

Tested on copies, never on the live files:

| case | result |
|---|---|
| empty database | built at `0001`; schema SQL identical to the production-built one; second start is a no-op |
| copy of `docker_data` (built in the image like production: 3 tasks, 9 swings) | adopted at `0001`, rows unchanged, idempotent |
| same copy with one extra column | refused with the differing table named; no `alembic_version` written, rows unchanged |
| same copy plus a temporary `0002` that forces a rebuild of `tasks` | upgraded; 9 of 9 swings kept, no orphans, foreign keys back on afterwards (`0002` deleted after the test) |

The local `backend/swingscore.db` matches `0001` and will be adopted on its
first start. `db_backup/swingscore.db` predates the consent columns and would
be refused; nothing opens it.

---

## Day 18 — Contact analysis gets a declared interface, and tests

### Why

`pipeline._contact_error`, `_check_anchor` and `_stage_controlling` were
private, yet `measure_noise_floor.py` called `_contact_error` by name and
three other modules described its output in comments. scorer, feedback and
overlay each read `anchor.get("reliable") is False` from a bare dict, and the
"each unordered pair once" rule for the pairwise matrix existed three times
(pipeline, and twice in models). Same pattern as the recurring lesson "two
modules holding different beliefs with nothing forcing agreement", one level
up: not a constant, a piece of logic.

### What moved

- **`swing_analysis.py`**, pure: `locate_contact` (was `_contact_error`),
  `check_anchor`, `plan_corrections` (was `_stage_controlling`),
  `smoothed`, `signed_extremum`, `solve_with_timeout`. Docstrings carried
  over. `pipeline.py` keeps stage order, persistence and the lock.
- **`ContactAnchor`** dataclass. `to_dict()` writes exactly the old stored
  shape (keys absent rather than null; `reliable` written only once checked),
  so every stored result reads the same; `from_dict()` reads old rows, and
  an empty anchor is never `unreliable`. Readers ask `.unreliable`.
- **`scorer.unique_pairwise_distances`** replaces the three copies.
- **Gap 17.** See the live list.
- `measure_noise_floor.py` calls `swing_analysis.locate_contact`; comments
  elsewhere renamed.

### Tests (first in the project)

`backend/tests/`, pytest, `requirements-dev.txt`; excluded from the image.
27 tests, under a second, no video or MediaPipe:

- **Golden.** `tests/fixtures/img7718_linux_result.json` is the Day 17 image
  regression's `result.json`. The test re-runs `plan_corrections`,
  `score_swing` and `build_swing_feedback` from its stored inputs and requires
  the stored outputs back, key for key. Ran against the OLD pipeline code
  first (passes), then against the refactor (passes). Anchors and scores are
  exact; MPC floats differ by up to 1e-5 deg between scipy 1.15 and the
  image's 1.17, so floats compare at 1e-4.
- **Mutation check.** Replacing the signed extremum with an absolute one
  fails the golden test at swing 0's elbow (-1.52 vs +1.52). The net catches
  the kind of change it exists for.
- **Synthetic.** Bipolar curve (mean cancels, contact survives), one-step
  spike kept at a third, both fallbacks name their reason, dense-to-frame
  mapping in the drift check, unmeasurable drift suppresses nothing, anchor
  round trip, the verdict ladder, reference swing not relabelling an
  unmeasured joint, gaps 19 and 22.

A change MEANT to move a number regenerates the fixture from an image run;
the fixture diff is then the review.

Noticed, not changed: `check_control.py` prints its own verdict words
("clear of noise", "below floor") from its own ratio test rather than calling
`scorer.classify_joint`. A diagnostic, but it can disagree with the report.
