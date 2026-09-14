# SwingScore frontend

Three pages: upload, progress, report.

## Running it

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173
```

The backend must be on `http://127.0.0.1:8000`:

```bash
cd backend
uvicorn main:app --port 8000       # NOT --reload, see main.py's docstring
```

Vite proxies `/api`, `/outputs` and `/health` through to it, so the overlay
video will load from the same origin as the page once that stage exists.

Open `http://localhost:5173/report/sample` to see the report page with no
backend running at all.

## The field contract

Every field this reads comes from `models.Task.to_result_dict` and
`models.Swing.to_dict`, not from `backend/schemas.py` and not from README
section 5. Those two describe an earlier shape — `status_estimation`,
`mpc_targets`, `priority` — that the API stopped returning. Either update them
or delete them; two contracts for one payload will drift again.

What the report actually binds to:

```
summary.score.{total,level,degree_equivalent,noise_floor_deg}
summary.lines[]
consistency.pairwise.{n,mean,cv}
video_meta.{original_filename,fps,frame_count,detection_rate,interpolated_frames}
swings[].{swing_index,frame_range,peak_frame}
swings[].score.{total,level,is_reference_swing,caveats[],breakdown.*}
swings[].feedback.state.{lines[],displacement_by_joint,raw_trajectories,filtered_trajectories,note}
swings[].feedback.error.{lines[],dtw_distance,degree_equivalent,noise_floor_deg,
                         reference_id,max_deviation,deviation_curve,contact_deviation_deg}
swings[].feedback.control.{lines[],targets[],suppressed_unresolvable[],
                           suppressed_withheld[],anchor,model_note}
overlay_video_url
```

`targets[].confidence` is handled for exactly the three values it can take —
`clear`, `marginal`, `saturated`. `sub_threshold` never reaches a target, so an
unknown value falls through to the raw string rather than silently rendering as
`clear`.

## Two things this does on purpose

**It does not use `control_output.priority`.** That list sorts by raw magnitude
across joints whose noise floors differ about tenfold, so it ranks joints close
to the reverse of their reliability. `feedback.build_control_layer` already
sorts the targets correctly; the frontend renders them in the order it got
them.

**It de-duplicates the withheld-joints caveat** (DEVLOG design gap 22). The same
sentence is emitted by both `scorer.score_swing` and
`feedback.build_control_layer`, so the caveat block drops any caveat whose tail
matches a control line. This is a workaround, and it should be deleted from
`Report.jsx` once the `scorer` copy is removed.

## The sample data

`src/mocks/sampleResult.js` is a stand-in. Scores, distances and noise floors
are the real recorded values for IMG_7718; every trajectory and deviation curve
in it is generated. Replace it with a real dump as soon as one exists:

```bash
curl -s localhost:8000/api/result/<task_id> > src/mocks/sample.json
```

and change the import in `Report.jsx`. A synthetic sample that stays synthetic
is a sample that quietly stops matching the API.

## Not yet built

- **Overlay playback** works, but `overlay_video_url` is always `null` until the
  rendering stage exists. Layer 4 says so rather than showing an empty player.
- **Contact-anchor drift** is computed and displayed in Layer 3 — the gap
  between the contact window and the swing's fastest frame — but it is only
  shown, never acted on. That mirrors the backend: `check_control.py` prints the
  same number and nothing reads it (DEVLOG gap 14).
- **`/api/upload` has no clip qualification** (DEVLOG gap 18), so a clip of
  someone walking still produces a full report. The frontend cannot detect this
  and does not pretend to.
