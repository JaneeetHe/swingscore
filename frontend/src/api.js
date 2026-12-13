/*
 * HTTP client for the SwingScore backend.
 *
 * Field names here follow models.Task.to_result_dict / Swing.to_dict, NOT
 * schemas.py and NOT README section 5. Those two describe an earlier shape
 * (status_estimation, mpc_targets, priority) that the API no longer returns.
 * If the backend contract moves, this file and src/mocks/sampleResult.js are
 * the two places that have to move with it.
 */

const BASE = import.meta.env.VITE_API_BASE ?? "";

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function detail(response, fallback) {
  try {
    const body = await response.json();
    return body?.detail ?? fallback;
  } catch {
    return fallback;
  }
}

/**
 * POST /api/upload -> { task_id }. 201 on success, 403 for a wrong invite code.
 * researchConsent is sent as "true"/"false"; the backend's Form(bool) reads both.
 */
export async function uploadVideo(file, { inviteCode = "", researchConsent = false } = {}) {
  const form = new FormData();
  form.append("file", file);
  form.append("invite_code", inviteCode);
  form.append("research_consent", researchConsent ? "true" : "false");

  const response = await fetch(`${BASE}/api/upload`, {
    method: "POST",
    body: form,
  });

  if (!response.ok) {
    throw new ApiError(
      await detail(response, `Upload failed (${response.status}).`),
      response.status
    );
  }
  return response.json();
}

/**
 * GET /api/task/{id}
 * -> { task_id, status, stage, progress, error_message }
 * status is one of pending | processing | completed | failed.
 */
export async function getTask(taskId) {
  const response = await fetch(`${BASE}/api/task/${taskId}`);
  if (!response.ok) {
    // Only a 404 means the task does not exist. A 502/503 is the platform
    // saying the server is restarting, and the caller should keep waiting.
    const fallback =
      response.status === 404
        ? `No task ${taskId}.`
        : `The server is not responding (${response.status}).`;
    throw new ApiError(await detail(response, fallback), response.status);
  }
  return response.json();
}

/**
 * GET /api/result/{id}
 *
 * 409 means the analysis is still running — a normal state, not an error, so
 * it is returned as null rather than thrown. 422 means the pipeline failed and
 * carries the reason in `detail`.
 */
export async function getResult(taskId) {
  const response = await fetch(`${BASE}/api/result/${taskId}`);
  if (response.status === 409) return null;
  if (!response.ok) {
    throw new ApiError(
      await detail(response, `Could not load result ${taskId}.`),
      response.status
    );
  }
  return response.json();
}

export { ApiError };
