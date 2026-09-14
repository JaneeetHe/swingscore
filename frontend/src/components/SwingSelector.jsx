/*
 * One tab per detected stroke.
 *
 * is_reference_swing is flagged on the tab rather than buried in the swing's
 * caveats. When the upload happens to be the clip the reference was cut from,
 * that swing is being compared against itself and its 100 is an identity, not
 * a result — a reader who sees the number before the warning has already drawn
 * the wrong conclusion.
 */
export default function SwingSelector({ swings, active, onSelect }) {
  if (swings.length <= 1) return null;

  return (
    <div className="swings" role="tablist" aria-label="Detected strokes">
      {swings.map((swing) => {
        const score = swing.score ?? {};
        const on = swing.swing_index === active;
        return (
          <button
            key={swing.swing_index}
            role="tab"
            aria-selected={on}
            className={`swingtab${on ? " swingtab--on" : ""}`}
            onClick={() => onSelect(swing.swing_index)}
          >
            <span className="swingtab__name">
              Stroke {swing.swing_index + 1}
            </span>
            <div className="swingtab__score">
              {score.total ?? "—"}
              <span
                className="swingtab__level"
                style={{ marginLeft: 6, fontWeight: 400 }}
              >
                {score.level ?? ""}
              </span>
            </div>
            {score.is_reference_swing && (
              <span className="swingtab__flag">compared against itself</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
