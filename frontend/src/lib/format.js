/* Formatting and the few constants shared across pages. */

/** A number, or an em dash where the backend legitimately returned null. */
export function num(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return Number(value).toFixed(digits);
}

export function int(value) {
  if (value === null || value === undefined) return "—";
  return String(Math.round(value));
}

export function deg(value, digits = 1) {
  if (value === null || value === undefined) return "—";
  return `${Number(value).toFixed(digits)}°`;
}

/** Signed, for a deviation where the direction is half the information. */
export function signedDeg(value, digits = 1) {
  if (value === null || value === undefined) return "—";
  const n = Number(value);
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}°`;
}

export function percent(value, digits = 1) {
  if (value === null || value === undefined) return "—";
  return `${(Number(value) * 100).toFixed(digits)}%`;
}

export function mm(metres, digits = 1) {
  if (metres === null || metres === undefined) return "—";
  return `${(Number(metres) * 1000).toFixed(digits)} mm`;
}

export function bytes(n) {
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

/*
 * Pipeline stages, in execution order, with the progress anchor each one sets.
 * Mirrors models.STAGE_PROGRESS. The README names only four stages; the
 * pipeline actually runs six, and segmenting is not an implementation detail
 * to a viewer watching a progress bar — it is the step that decides how many
 * swings the report will have.
 */
export const STAGES = [
  {
    key: "perceiving",
    at: 5,
    name: "Reading the video",
    what: "MediaPipe locates the joints in every frame",
  },
  {
    key: "segmenting",
    at: 35,
    name: "Finding the strokes",
    what: "Wrist speed peaks mark where each swing sits",
  },
  {
    key: "filtering",
    at: 45,
    name: "Smoothing the trajectories",
    what: "A Kalman filter separates movement from measurement jitter",
  },
  {
    key: "aligning",
    at: 65,
    name: "Matching against the reference",
    what: "DTW lines your timing up with the reference stroke",
  },
  {
    key: "controlling",
    at: 85,
    name: "Planning the corrections",
    what: "An MPC solver sizes the change at the contact phase",
  },
  {
    key: "rendering",
    at: 92,
    name: "Drawing the overlay",
    what: "Not implemented yet — this step is skipped",
  },
];

export const JOINT_COLOUR = {
  elbow: "var(--joint-elbow)",
  shoulder: "var(--joint-shoulder)",
  knee: "var(--joint-knee)",
  trunk: "var(--joint-trunk)",
};

export function jointColour(joint) {
  return JOINT_COLOUR[joint] ?? "var(--ink-soft)";
}

/**
 * Wording for scorer.classify_joint's three reportable verdicts.
 *
 * `sub_threshold` is deliberately absent: feedback.build_control_layer never
 * puts it on a target, so a renderer that handles it would be handling a case
 * that cannot arrive. If one ever does, the chip falls back to the raw string
 * rather than silently reading as "clear".
 */
export const CONFIDENCE_WORDS = {
  clear: "above this joint's noise",
  marginal: "close to the noise",
  saturated: "direction only",
};
