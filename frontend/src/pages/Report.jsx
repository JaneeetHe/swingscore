import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { getResult } from "../api.js";
import { deg, int, num, percent } from "../lib/format.js";
import ControlLayer from "../components/ControlLayer.jsx";
import ErrorLayer from "../components/ErrorLayer.jsx";
import StateLayer from "../components/StateLayer.jsx";
import SwingSelector from "../components/SwingSelector.jsx";
import sampleResult from "../mocks/sampleResult.js";

/*
 * DEVLOG design gap 22: the same withheld-joints sentence is emitted twice,
 * once by scorer.score_swing into score.caveats and once by
 * feedback.build_control_layer into control.lines. Until one of them is
 * removed the report would print it in both places, so the caveat block drops
 * any caveat whose tail matches a control line. The comparison is on the tail
 * rather than the whole string because the two wordings differ in their
 * opening clause.
 */
function dedupe(caveats, controlLines) {
  const tails = controlLines.map((line) =>
    line.toLowerCase().replace(/\s+/g, " ").slice(-48)
  );
  return caveats.filter((caveat) => {
    const tail = caveat.toLowerCase().replace(/\s+/g, " ").slice(-48);
    return !tails.includes(tail);
  });
}

function Layer({ index, title, sub, children }) {
  return (
    <section className="layer">
      <header className="layer__head">
        <span className="layer__num">{index}</span>
        <h2>
          {title}
          <span className="layer__sub">{sub}</span>
        </h2>
      </header>
      <div className="layer__body">{children}</div>
    </section>
  );
}

export default function Report() {
  const { taskId } = useParams();
  const isSample = taskId === "sample";

  const [result, setResult] = useState(isSample ? sampleResult : null);
  const [error, setError] = useState(null);
  const [pending, setPending] = useState(false);
  const [active, setActive] = useState(0);

  useEffect(() => {
    if (isSample) return;
    let live = true;
    getResult(taskId)
      .then((payload) => {
        if (!live) return;
        if (payload === null) setPending(true);
        else setResult(payload);
      })
      .catch((failure) => live && setError(failure.message));
    return () => {
      live = false;
    };
  }, [taskId, isSample]);

  const swing = useMemo(() => {
    if (!result) return null;
    return (
      result.swings.find((s) => s.swing_index === active) ?? result.swings[0]
    );
  }, [result, active]);

  if (error) {
    return (
      <>
        <h1>This report could not be loaded</h1>
        <div className="failure" style={{ marginTop: 20 }}>
          <p>{error}</p>
          <p>
            <Link to="/">Upload a video</Link>
          </p>
        </div>
      </>
    );
  }

  if (pending) {
    return (
      <>
        <h1>Still running</h1>
        <p className="prose prose--quiet" style={{ marginTop: 14 }}>
          The analysis for this task has not finished.
        </p>
        <p style={{ marginTop: 18 }}>
          <Link to={`/progress/${taskId}`}>Watch it run</Link>
        </p>
      </>
    );
  }

  if (!result) {
    return <p className="prose prose--quiet">Loading the report…</p>;
  }

  const meta = result.video_meta ?? {};
  const summary = result.summary ?? {};
  const videoScore = summary.score ?? {};
  const pairwise = result.consistency?.pairwise ?? {};

  const feedback = swing?.feedback ?? {};
  const score = swing?.score ?? {};
  const controlLines = feedback.control?.lines ?? [];
  const caveats = dedupe(score.caveats ?? [], controlLines);

  return (
    <>
      {isSample && (
        <p className="banner">
          Sample report. The numbers are the ones recorded in DEVLOG for
          IMG_7718; the trajectories and deviation curves behind the charts are
          synthetic stand-ins. Replace this file with a real
          <span className="mono"> /api/result</span> response before showing it
          to anyone.
        </p>
      )}

      <section className="headline">
        <div>
          <h1 style={{ marginBottom: 16 }}>
            {result.swing_count === 1
              ? "One stroke found"
              : `${result.swing_count} strokes found`}
          </h1>
          {(summary.lines ?? []).map((line, index) => (
            <p
              className={index === 0 ? "prose prose--lead" : "prose"}
              key={index}
            >
              {line}
            </p>
          ))}
          {(summary.lines ?? []).length === 0 && (
            <p className="prose prose--lead">
              {videoScore.note ??
                "There were not enough strokes in this clip to say anything about repeatability."}
            </p>
          )}
        </div>

        <div className="readout">
          <div className="readout__value">
            {videoScore.total ?? "—"}
            <span className="readout__of"> / 100</span>
          </div>
          <p className="readout__basis">
            how alike your strokes are, not how correct they are
          </p>
        </div>
      </section>

      {!isSample && (
        <p className="note" style={{ marginTop: 16 }}>
          Bookmark this page. Its address is the only way back to this report,
          and it is what to send if you want your video or data deleted.
        </p>
      )}

      <div className="filestrip">
        <span>
          <b>{meta.original_filename ?? "video"}</b>
        </span>
        <span>{int(meta.frame_count)} frames</span>
        <span>{num(meta.fps, 1)} fps</span>
        <span>joints found in {percent(meta.detection_rate, 0)} of frames</span>
        {pairwise.n > 1 && (
          <span>
            stroke-to-stroke spread {num(pairwise.cv * 100, 1)}% across{" "}
            {pairwise.n} comparisons
          </span>
        )}
      </div>

      <SwingSelector
        swings={result.swings}
        active={swing?.swing_index ?? 0}
        onSelect={setActive}
      />

      {swing && (
        <>
          <p className="note" style={{ marginTop: 10 }}>
            Stroke {swing.swing_index + 1} covers frames{" "}
            {swing.frame_range?.[0]}–{swing.frame_range?.[1]} of the clip,
            fastest at frame {swing.peak_frame ?? "—"}. Scored{" "}
            {score.total ?? "—"} out of 100 —{" "}
            {deg(score.breakdown?.contact_deviation_deg, 1)} of difference at
            contact.
          </p>

          {caveats.length > 0 && (
            <div className="caveats">
              <p className="caveats__what">Read the numbers with this in mind</p>
              {caveats.map((caveat, index) => (
                <p className="note" key={index}>
                  {caveat}
                </p>
              ))}
            </div>
          )}

          {Object.keys(feedback).length === 0 ? (
            <p className="empty" style={{ marginTop: 32 }}>
              This stroke was detected but not analysed — the run stopped after
              the perception stage.
            </p>
          ) : (
            <>
              <Layer
                index="1"
                title="What the measurements did"
                sub="state estimation"
              >
                <StateLayer state={feedback.state} />
              </Layer>

              <Layer
                index="2"
                title="Where this stroke differs"
                sub="alignment against the reference"
              >
                <ErrorLayer error={feedback.error} control={feedback.control} />
              </Layer>

              <Layer
                index="3"
                title="What to change"
                sub="correction targets at contact"
              >
                <ControlLayer
                  control={feedback.control}
                  peakFrame={swing.peak_frame}
                  startFrame={swing.frame_range?.[0]}
                  extraLines={controlLines}
                />
              </Layer>
            </>
          )}
        </>
      )}

      <section className="layer" style={{ borderBottom: "none" }}>
        <header className="layer__head">
          <span className="layer__num">4</span>
          <h2>
            The stroke, marked up
            <span className="layer__sub">overlay</span>
          </h2>
        </header>
        <div className="layer__body">
          {swing?.overlay_video_url ? (
            <>
              {/*
                The key matters. Without it React reuses the same <video>
                element when the stroke changes, and the browser keeps playing
                the old source while the rest of the report has moved on.
              */}
              <video
                key={swing.overlay_video_url}
                src={swing.overlay_video_url}
                controls
                style={{
                  width: "100%",
                  maxWidth: 720,
                  background: "var(--ink)",
                }}
              />
              <p className="note" style={{ marginTop: 12 }}>
                Colour is difference from the reference, on the same thresholds
                as Layer 3 — a joint drawn red is a joint listed there, and a
                joint drawn green is one the report is silent about. The bar
                underneath is this stroke on a timeline: the shaded block is the
                contact window the corrections were measured in, the white tick
                is the stroke's fastest frame. They should sit close together.
              </p>
            </>
          ) : (
            <p className="empty">
              No overlay was rendered for this stroke.
            </p>
          )}
        </div>
      </section>

      <p style={{ marginTop: 32 }}>
        <Link to="/">Analyse another clip</Link>
      </p>
    </>
  );
}