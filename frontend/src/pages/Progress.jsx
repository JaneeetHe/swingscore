import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { getTask } from "../api.js";
import { STAGES } from "../lib/format.js";

const POLL_MS = 1200;
// While the server is unreachable (restarting, redeploying), poll more slowly.
const RETRY_MS = 4000;

export default function Progress() {
  const { taskId } = useParams();
  const navigate = useNavigate();
  const [task, setTask] = useState(null);
  const [error, setError] = useState(null);
  const [reconnecting, setReconnecting] = useState(false);

  useEffect(() => {
    let live = true;
    let timer;

    async function poll() {
      try {
        const next = await getTask(taskId);
        if (!live) return;
        setReconnecting(false);
        setTask(next);

        if (next.status === "completed") {
          navigate(`/report/${taskId}`, { replace: true });
          return;
        }
        if (next.status === "failed") return; // stop polling, show the reason
        timer = setTimeout(poll, POLL_MS);
      } catch (failure) {
        if (!live) return;
        // Only "this task does not exist" ends the page. Anything else (a
        // 502 while the server restarts, a dropped connection) is waited out:
        // the first Railway upload showed "No task" for a task that was
        // still there, because one failed poll was treated as final.
        if (failure.status === 404) {
          setError(failure.message);
          return;
        }
        setReconnecting(true);
        timer = setTimeout(poll, RETRY_MS);
      }
    }

    poll();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [taskId, navigate]);

  if (error) {
    return (
      <>
        <h1>That task could not be read</h1>
        <div className="failure" style={{ marginTop: 20 }}>
          <p>{error}</p>
          <p>
            <Link to="/">Upload a video</Link>
          </p>
        </div>
      </>
    );
  }

  if (task?.status === "failed") {
    return (
      <>
        <h1>Analysis stopped</h1>
        <div className="failure" style={{ marginTop: 20 }}>
          {/* No "it stopped during <stage>" line: Task.fail() sets stage to
              "failed", so it always read "stopped during failed". A rejected
              clip's message explains itself; any other failure carries its
              stage inside error_message as "[stage] ...". */}
          <p className="note">
            {task.error_message ||
              "The pipeline reported no reason, which itself is worth a look at the server log."}
          </p>
          <p>
            <Link to="/">Try a different clip</Link>
          </p>
        </div>
      </>
    );
  }

  const progress = task?.progress ?? 0;
  const current = task?.stage ?? "queued";
  const currentAt = STAGES.find((s) => s.key === current)?.at ?? 0;

  return (
    <>
      <h1>Analysing</h1>
      <p className="prose prose--quiet" style={{ marginTop: 14 }}>
        Six steps, run in order. Each one feeds the next, so the report only
        exists once all of them are through.
      </p>
      {reconnecting && (
        <p className="note" style={{ marginTop: 10 }}>
          Lost contact with the server — retrying. If it restarted, this page
          will show what happened as soon as it is back.
        </p>
      )}
      {current === "queued" && (
        <p className="note" style={{ marginTop: 10 }}>
          Waiting for another analysis to finish — one video is analysed at a
          time. This page will start moving on its own.
        </p>
      )}

      <div className="meter" aria-hidden="true">
        <div className="meter__fill" style={{ width: `${progress}%` }} />
      </div>

      <ol
        className="stages"
        aria-live="polite"
        aria-label={`Progress: ${progress} percent`}
      >
        {STAGES.map((stage, index) => {
          const active = stage.key === current;
          const done = !active && stage.at < currentAt;
          return (
            <li
              key={stage.key}
              className={`stage${active ? " stage--active" : ""}${
                done ? " stage--done" : ""
              }`}
            >
              <span className="stage__index">{index + 1}</span>
              <span className="stage__name">
                {stage.name}
                <span className="stage__what">{stage.what}</span>
              </span>
              <span className="stage__mark">
                {done ? "done" : active ? `${progress}%` : ""}
              </span>
            </li>
          );
        })}
      </ol>
    </>
  );
}
