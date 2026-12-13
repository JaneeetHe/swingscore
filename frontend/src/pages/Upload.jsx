import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { uploadVideo } from "../api.js";
import { bytes } from "../lib/format.js";

// Mirrors config.ALLOWED_VIDEO_EXTENSIONS and config.MAX_UPLOAD_BYTES. The
// backend enforces both; these exist only so a 200 MB upload is refused before
// it is sent rather than after.
const EXTENSIONS = [".mp4", ".mov", ".avi", ".mkv"];
const MAX_BYTES = 100 * 1024 * 1024;

function reject(file) {
  const dot = file.name.lastIndexOf(".");
  const extension = dot === -1 ? "" : file.name.slice(dot).toLowerCase();
  if (!EXTENSIONS.includes(extension)) {
    return `${extension || "That file"} is not a video format this reads. Use ${EXTENSIONS.join(", ")}.`;
  }
  if (file.size > MAX_BYTES) {
    return `That file is ${bytes(file.size)}. The limit is 100 MB — trim the clip or film at 1080p instead of 4K.`;
  }
  return null;
}

export default function Upload() {
  const [file, setFile] = useState(null);
  const [error, setError] = useState(null);
  const [sending, setSending] = useState(false);
  const [over, setOver] = useState(false);
  const [inviteCode, setInviteCode] = useState("");
  // Unchecked by default, and never pre-ticked: consent has to be given.
  const [consent, setConsent] = useState(false);
  const input = useRef(null);
  const navigate = useNavigate();

  function accept(candidate) {
    if (!candidate) return;
    const problem = reject(candidate);
    setError(problem);
    setFile(problem ? null : candidate);
  }

  async function send() {
    if (!file) return;
    setSending(true);
    setError(null);
    try {
      const { task_id } = await uploadVideo(file, {
        inviteCode,
        researchConsent: consent,
      });
      navigate(`/progress/${task_id}`);
    } catch (failure) {
      setError(failure.message);
      setSending(false);
    }
  }

  return (
    <div className="upload">
      <section>
        <h1>Upload a swing</h1>
        <p className="prose prose--quiet" style={{ marginTop: 14 }}>
          One take with a few forehands in it — each stroke is found and
          analysed separately. How to film it:
        </p>
        <ul className="prose prose--quiet" style={{ marginTop: 8, paddingLeft: 20 }}>
          <li>Phone held sideways, 1080p at 60 fps. Not 4K: it is slower to
            analyse and soon passes the 100 MB limit.</li>
          <li>About 45° in front of your hitting side, far enough back that
            your whole body stays in frame for every swing.</li>
          <li>Stand still for about 2 seconds before the first swing and after
            the last.</li>
          <li>Good light. Upload the original file — not a slow-motion export,
            a screen recording, or a copy sent through a messaging app.</li>
        </ul>

        <div
          className={`dropzone${over ? " dropzone--over" : ""}`}
          onDragOver={(event) => {
            event.preventDefault();
            setOver(true);
          }}
          onDragLeave={() => setOver(false)}
          onDrop={(event) => {
            event.preventDefault();
            setOver(false);
            accept(event.dataTransfer.files?.[0]);
          }}
        >
          <input
            ref={input}
            type="file"
            accept={EXTENSIONS.join(",")}
            hidden
            onChange={(event) => accept(event.target.files?.[0])}
          />

          {file ? (
            <p className="dropzone__file">
              {file.name} · {bytes(file.size)}
            </p>
          ) : (
            <p className="prose">Drop a video here, or choose one.</p>
          )}

          <label style={{ display: "block", marginTop: 4 }}>
            <span className="note">Invite code</span>
            <input
              type="text"
              value={inviteCode}
              onChange={(event) => setInviteCode(event.target.value)}
              disabled={sending}
              autoComplete="off"
              placeholder="From your invite message"
              style={{ display: "block", marginTop: 6, padding: "6px 10px", font: "inherit" }}
            />
          </label>

          {/* If this wording changes, bump config.CONSENT_TEXT_VERSION: the
              version is stored with every answer. */}
          <label style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
            <input
              type="checkbox"
              checked={consent}
              onChange={(event) => setConsent(event.target.checked)}
              disabled={sending}
              style={{ marginTop: 4 }}
            />
            <span className="note">
              Let SwingScore keep this video and the body positions measured
              from it for up to 12 months, to improve the analysis. Optional:
              you get the same report either way.
            </span>
          </label>

          <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn--quiet"
              onClick={() => input.current?.click()}
              disabled={sending}
            >
              Choose file
            </button>
            <button
              type="button"
              className="btn"
              onClick={send}
              disabled={!file || sending}
            >
              {sending ? "Uploading…" : "Analyse this swing"}
            </button>
          </div>

          {error && (
            <p className="note" style={{ color: "var(--clear)" }}>
              {error}
            </p>
          )}
        </div>

        <p className="note" style={{ marginTop: 20 }}>
          Analysis runs at roughly real time — a ten-second clip takes about a
          minute. Keep the tab open; the page polls for progress.
        </p>

        <p style={{ marginTop: 24 }}>
          <button
            type="button"
            className="btn--link"
            onClick={() => navigate("/report/sample")}
          >
            Open a sample report instead
          </button>
        </p>
      </section>

      <aside className="sidebar">
        <div>
          <h3>What comes back</h3>
          <p className="note">
            Three layers, in the order the pipeline computes them: what the
            filter did to the measurements, where the stroke departs from the
            reference, and what the controller would change at contact.
          </p>
        </div>
        <div>
          <h3>What the score is not</h3>
          <p className="note">
            The reference is one recorded stroke, not a definition of correct
            technique. Every number is a distance from that stroke. The report
            repeats this next to each number, because it changes what they mean.
          </p>
        </div>
        <div>
          <h3>Your video</h3>
          <p className="note">
            Without the box ticked, the video is deleted as soon as the
            analysis finishes; only the report and its short overlay clips
            remain. With it ticked, the video and the measured body positions
            (no images) are kept for up to 12 months and used only to improve
            SwingScore. To have anything deleted, send the address of your
            report page to the person who invited you.
          </p>
        </div>
        <div>
          <h3>Right-handed only</h3>
          <p className="note">
            A left-handed stroke needs the coordinates mirrored, which v1 does
            not do.
          </p>
        </div>
      </aside>
    </div>
  );
}
