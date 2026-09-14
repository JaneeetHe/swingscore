import { useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { deg, jointColour, mm } from "../lib/format.js";

/*
 * Layer 1 — state estimation.
 *
 * Raw and filtered are drawn on the same axes rather than side by side,
 * because the only interesting quantity is the gap between them, and two
 * panels make the reader hold that difference in their head.
 *
 * The filtered series is the heavier line: it is the one every later stage
 * actually consumes. Raw is the thin one, and it is drawn second so it sits on
 * top — otherwise the smoothing looks more complete than it is.
 */
export default function StateLayer({ state }) {
  const raw = state?.raw_trajectories ?? {};
  const filtered = state?.filtered_trajectories ?? {};
  const joints = Object.keys(filtered).length
    ? Object.keys(filtered)
    : Object.keys(raw);
  const [joint, setJoint] = useState(joints[0]);

  const active = joints.includes(joint) ? joint : joints[0];
  const rawSeries = raw[active] ?? [];
  const filteredSeries = filtered[active] ?? [];
  const length = Math.max(rawSeries.length, filteredSeries.length);

  const data = Array.from({ length }, (_, i) => ({
    i,
    raw: rawSeries[i] ?? null,
    filtered: filteredSeries[i] ?? null,
  }));

  const byJoint = Object.entries(state?.displacement_by_joint ?? {}).sort(
    (a, b) => (a[1] ?? 0) - (b[1] ?? 0)
  );

  return (
    <>
      {(state?.lines ?? []).map((line, index) => (
        <p className="prose" key={index}>
          {line}
        </p>
      ))}

      {length > 0 ? (
        <figure className="figure" style={{ margin: "26px 0 0" }}>
          <div className="figure__bar">
            <div className="picker" role="group" aria-label="Joint">
              {joints.map((name) => (
                <button
                  key={name}
                  type="button"
                  aria-pressed={name === active}
                  onClick={() => setJoint(name)}
                >
                  {name}
                </button>
              ))}
            </div>
            <div className="swatches">
              <span className="swatch" style={{ color: "var(--ink-faint)" }}>
                <i /> measured
              </span>
              <span className="swatch" style={{ color: jointColour(active) }}>
                <i style={{ height: 4 }} /> filtered
              </span>
            </div>
          </div>

          <ResponsiveContainer width="100%" height={260}>
            <LineChart
              data={data}
              margin={{ top: 6, right: 12, bottom: 4, left: -8 }}
            >
              <CartesianGrid stroke="var(--rule)" vertical={false} />
              <XAxis
                dataKey="i"
                tick={{ fontSize: 12, fill: "var(--ink-faint)" }}
                stroke="var(--rule-strong)"
                label={{
                  value: "frame in this swing",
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
                domain={["dataMin - 4", "dataMax + 4"]}
              />
              <Tooltip
                formatter={(value, name) => [deg(value), name]}
                labelFormatter={(i) => `frame ${i}`}
                contentStyle={{
                  border: "1px solid var(--rule-strong)",
                  borderRadius: 0,
                  background: "var(--panel)",
                  fontSize: 13,
                }}
              />
              <Line
                type="monotone"
                dataKey="filtered"
                name="filtered"
                stroke={jointColour(active)}
                strokeWidth={2}
                dot={false}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="raw"
                name="measured"
                stroke="var(--ink-faint)"
                strokeWidth={1}
                dot={false}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>

          <figcaption className="figure__caption">
            {active} angle through the stroke. Where the two lines separate, the
            filter decided the measurement was moving faster than a joint can.
          </figcaption>
        </figure>
      ) : (
        <p className="empty" style={{ marginTop: 26 }}>
          No trajectories were stored for this swing.
        </p>
      )}

      {byJoint.length > 0 && (
        <table className="table">
          <caption className="figure__caption" style={{ textAlign: "left" }}>
            How far filtering moved each joint, in millimetres of landmark
            position.
          </caption>
          <thead>
            <tr>
              <th>Joint</th>
              <th className="num">Displacement</th>
            </tr>
          </thead>
          <tbody>
            {byJoint.map(([name, value]) => (
              <tr key={name}>
                <td>{name}</td>
                <td className="num">{mm(value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {state?.note && (
        <p className="note" style={{ marginTop: 18 }}>
          {state.note}
        </p>
      )}
    </>
  );
}
