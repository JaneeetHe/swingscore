import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceDot,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { deg, jointColour, num, signedDeg } from "../lib/format.js";

/*
 * Layer 2 — error.
 *
 * The x axis is a step along the DTW path, not a frame. A warped step can
 * repeat a frame from either series, so the axis is labelled for what it is;
 * calling it time would be wrong in exactly the cases DTW exists to handle.
 *
 * The shaded band is the contact window the controller anchored on. It is
 * drawn because a window that has landed in the wrong phase is invisible in
 * every other view — the recommendations underneath still read as confident.
 */
export default function ErrorLayer({ error, control }) {
  const curve = error?.deviation_curve ?? {};
  const joints = Object.keys(curve);
  const length = joints.length ? curve[joints[0]].length : 0;

  const data = Array.from({ length }, (_, step) => {
    const row = { step };
    joints.forEach((joint) => {
      row[joint] = curve[joint][step];
    });
    return row;
  });

  const anchor = control?.anchor ?? {};
  const window = anchor.anchor === "contact" ? anchor.path_steps : null;
  const floor = error?.noise_floor_deg ?? null;
  const peak = error?.max_deviation ?? null;

  return (
    <>
      {(error?.lines ?? []).map((line, index) => (
        <p className="prose" key={index}>
          {line}
        </p>
      ))}

      {length > 0 ? (
        <figure className="figure" style={{ margin: "26px 0 0" }}>
          <div className="figure__bar">
            <div className="swatches">
              {joints.map((joint) => (
                <span
                  key={joint}
                  className="swatch"
                  style={{ color: jointColour(joint) }}
                >
                  <i /> {joint}
                </span>
              ))}
            </div>
            {window && (
              <span
                className="swatch"
                style={{ color: "var(--ink-soft)", fontSize: "0.875rem" }}
              >
                shaded: contact window
              </span>
            )}
          </div>

          <ResponsiveContainer width="100%" height={280}>
            <LineChart
              data={data}
              margin={{ top: 6, right: 12, bottom: 4, left: -8 }}
            >
              <CartesianGrid stroke="var(--rule)" vertical={false} />
              <XAxis
                dataKey="step"
                tick={{ fontSize: 12, fill: "var(--ink-faint)" }}
                stroke="var(--rule-strong)"
                label={{
                  value: "step along the alignment path",
                  position: "insideBottom",
                  offset: -2,
                  fontSize: 12,
                  fill: "var(--ink-faint)",
                }}
              />
              <YAxis
                tick={{ fontSize: 12, fill: "var(--ink-faint)" }}
                stroke="var(--rule-strong)"
                width={52}
                unit="°"
              />
              <Tooltip
                formatter={(value, name) => [signedDeg(value), name]}
                labelFormatter={(step) => `path step ${step}`}
                contentStyle={{
                  border: "1px solid var(--rule-strong)",
                  borderRadius: 0,
                  background: "var(--panel)",
                  fontSize: 13,
                }}
              />

              {window && (
                <ReferenceArea
                  x1={window[0]}
                  x2={window[1]}
                  fill="var(--ink)"
                  fillOpacity={0.07}
                  stroke="var(--rule-strong)"
                />
              )}

              {floor !== null && (
                <>
                  <ReferenceLine
                    y={floor}
                    stroke="var(--rule-strong)"
                    strokeDasharray="3 3"
                  />
                  <ReferenceLine
                    y={-floor}
                    stroke="var(--rule-strong)"
                    strokeDasharray="3 3"
                  />
                </>
              )}

              <ReferenceLine y={0} stroke="var(--ink)" strokeWidth={1} />

              {joints.map((joint) => (
                <Line
                  key={joint}
                  type="monotone"
                  dataKey={joint}
                  stroke={jointColour(joint)}
                  strokeWidth={1.6}
                  dot={false}
                  isAnimationActive={false}
                />
              ))}

              {peak?.joint != null && peak?.path_index != null && (
                <ReferenceDot
                  x={peak.path_index}
                  y={peak.value}
                  r={4}
                  fill="var(--panel)"
                  stroke={jointColour(peak.joint)}
                  strokeWidth={2}
                />
              )}
            </LineChart>
          </ResponsiveContainer>

          <figcaption className="figure__caption">
            Zero is the reference stroke. Above the line the angle is wider than
            the reference, below it narrower. The circled point is the largest
            single difference in the swing
            {peak?.joint
              ? ` — ${peak.joint}, ${signedDeg(peak.value)}.`
              : "."}{" "}
            {floor !== null &&
              `The dashed lines sit at ±${num(floor, 2)}°, the noise-equivalent for a whole swing — a scale for reading the curve, not a per-step threshold.`}
          </figcaption>
        </figure>
      ) : (
        <p className="empty" style={{ marginTop: 26 }}>
          No deviation curve was stored for this swing.
        </p>
      )}

      <table className="table">
        <tbody>
          <tr>
            <td>Distance from the reference stroke</td>
            <td className="num">{num(error?.dtw_distance, 2)}</td>
            <td>
              <span className="note">
                about {deg(error?.degree_equivalent, 2)} of joint angle
              </span>
            </td>
          </tr>
          <tr>
            <td>Difference at the contact phase</td>
            <td className="num">{deg(error?.contact_deviation_deg, 2)}</td>
            <td>
              <span className="note">
                summed across the joints clear of their own noise
              </span>
            </td>
          </tr>
          <tr>
            <td>Reference this was measured against</td>
            <td className="num mono" colSpan={2}>
              {error?.reference_id ?? "—"}
            </td>
          </tr>
        </tbody>
      </table>
    </>
  );
}
