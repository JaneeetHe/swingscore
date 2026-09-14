import { CONFIDENCE_WORDS, deg, int, num, signedDeg } from "../lib/format.js";

/*
 * Layer 3 — control.
 *
 * Targets arrive already filtered and already sorted by
 * feedback.build_control_layer. control_output.priority is NOT used: it sorts
 * by raw magnitude across joints whose noise floors differ about tenfold, so
 * it ranks joints close to the reverse of their reliability. Sorting here
 * would reintroduce exactly that.
 *
 * The two suppressed lists are kept apart on screen for the same reason they
 * are kept apart in the payload. "Too small to measure" and "measured fine,
 * held back by a threshold" look identical to a reader and mean opposite
 * things about the joint.
 */

function Target({ target }) {
  const words = CONFIDENCE_WORDS[target.confidence] ?? target.confidence;
  return (
    <li className={`target target--${target.confidence}`}>
      <span className="target__rank">{target.rank}</span>
      <div>
        <p className="target__text">{target.text}</p>
        <div className="target__facts">
          <span>measured {signedDeg(target.deviation_deg)} from reference</span>
          <span>
            {target.ratio_to_floor != null
              ? `${num(target.ratio_to_floor, 1)}× this joint's noise floor of ${deg(
                  target.noise_floor_deg,
                  2
                )}`
              : `noise floor ${deg(target.noise_floor_deg, 2)}`}
          </span>
        </div>
      </div>
      <span className={`chip chip--${target.confidence}`}>{words}</span>
    </li>
  );
}

/** Contact window placement, and how far it sits from the detected swing peak. */
function Anchor({ anchor, peakFrame, startFrame }) {
  if (!anchor || Object.keys(anchor).length === 0) return null;

  if (anchor.anchor !== "contact") {
    return (
      <div className="anchor">
        <h3>The contact phase could not be located</h3>
        <p className="note" style={{ marginTop: 8 }}>
          The corrections above were taken from the whole swing instead, so they
          describe an average rather than the moment of contact.{" "}
          {anchor.fallback_reason && <>Reason: {anchor.fallback_reason}.</>}
        </p>
      </div>
    );
  }

  const offsets = anchor.user_frame_offsets ?? [];
  const windowMid =
    offsets.length === 2 ? (offsets[0] + offsets[1]) / 2 : null;
  const peakOffset =
    peakFrame != null && startFrame != null ? peakFrame - startFrame : null;
  const drift =
    windowMid != null && peakOffset != null
      ? Math.abs(windowMid - peakOffset)
      : null;

  return (
    <div className="anchor">
      <h3>Where these corrections were measured</h3>
      <dl className="anchor__grid">
        <div>
          <dt>Anchored on</dt>
          <dd>the reference's contact sample</dd>
        </div>
        <div>
          <dt>Window width</dt>
          <dd>±{int(anchor.window_half_samples)} samples</dd>
        </div>
        <div>
          <dt>Frames in this swing</dt>
          <dd>
            {offsets.length === 2 ? `${offsets[0]}–${offsets[1]}` : "—"}
          </dd>
        </div>
        <div>
          <dt>Fastest frame of the swing</dt>
          <dd>{peakOffset != null ? peakOffset : "—"}</dd>
        </div>
      </dl>

      {drift != null && (
        <p className="note drift">
          The window sits {num(drift, 1)} frames from the fastest frame of the
          swing. Contact happens at or near that frame, so a large gap means the
          corrections describe a different part of the stroke than they claim.
          Nothing in the pipeline currently checks this number.
        </p>
      )}
    </div>
  );
}

export default function ControlLayer({
  control,
  peakFrame,
  startFrame,
  extraLines = [],
}) {
  const targets = control?.targets ?? [];
  const unresolvable = control?.suppressed_unresolvable ?? [];
  const withheld = control?.suppressed_withheld ?? [];

  return (
    <>
      {targets.length > 0 ? (
        <ul className="targets">
          {targets.map((target) => (
            <Target key={target.joint} target={target} />
          ))}
        </ul>
      ) : (
        <p className="empty">
          {extraLines[0] ??
            "Nothing at contact differed from the reference by more than the measurement can resolve."}
        </p>
      )}

      {(unresolvable.length > 0 || withheld.length > 0) && (
        <div className="withheld">
          {unresolvable.length > 0 && (
            <div className="withheld__row">
              <p className="note">
                <span className="withheld__joints">
                  {unresolvable.join(", ")}
                </span>{" "}
                — not shown, because the difference was smaller than what the
                measurement can resolve for that joint.
              </p>
            </div>
          )}
          {withheld.length > 0 && (
            <div className="withheld__row">
              <p className="note">
                <span className="withheld__joints">{withheld.join(", ")}</span>{" "}
                — measured clearly enough, but below the reporting threshold set
                for that joint. That is not a finding that they were correct.
              </p>
            </div>
          )}
        </div>
      )}

      <Anchor
        anchor={control?.anchor}
        peakFrame={peakFrame}
        startFrame={startFrame}
      />

      {control?.model_note && (
        <p className="note" style={{ marginTop: 20 }}>
          {control.model_note}
        </p>
      )}
    </>
  );
}
