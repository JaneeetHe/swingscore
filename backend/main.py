# backend/main.py
"""SwingScore FastAPI application.

Endpoints
---------
POST /api/upload            accept a video, create a task, start analysis
GET  /api/task/{task_id}    poll processing progress
GET  /api/result/{task_id}  retrieve the full analysis result
GET  /health                liveness probe

Run from the backend/ directory:

    uvicorn main:app --port 8000

Do NOT use --reload while a real analysis is running. The reloader watches
backend/ and restarts the process on any file change; BackgroundTasks run
in-process, so a restart silently kills a job mid-flight and the task row is
left at whatever progress it had reached.
"""


from __future__ import annotations

import os
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

# --- 原本 main.py 已有的 import 从这里开始，顺序不变 ---
import hmac
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

import config
from config import (
    ALLOWED_VIDEO_EXTENSIONS,
    MAX_UPLOAD_BYTES,
    OUTPUT_DIR,
    STAGE_PERCEIVING,
    UPLOAD_DIR,
)
from database import SessionLocal, get_db, init_db
from models import Task, TaskStatus
from pipeline import run_pipeline

# --------------------------------------------------------------------------
# Configuration
#
# Paths, extensions and the size cap all come from config.py rather than being
# redeclared here. They used to be duplicated, which meant config was only
# nominally the single source of truth — raising MAX_UPLOAD_BYTES in config
# would have had no effect on the endpoint that enforces it.
# --------------------------------------------------------------------------

CHUNK_SIZE = 1024 * 1024  # 1 MB

CORS_ORIGINS = [
    "http://localhost:5173",  # Vite dev server
    "http://127.0.0.1:5173",
]


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # config no longer creates directories at import time, so that standalone
    # diagnostic scripts can read constants from it without side effects.
    # The application must therefore ask for them explicitly.
    config.ensure_directories()
    init_db()
    recovered = _fail_interrupted_tasks()
    if recovered:
        print(f"[startup] marked {recovered} interrupted task(s) as failed")
    yield


INTERRUPTED_MESSAGE = (
    "The server restarted while this video was being analysed, so the "
    "analysis did not finish. Please upload the video again."
)


def _fail_interrupted_tasks() -> int:
    """Fail every task a previous process left unfinished.

    Analyses run in this process (BackgroundTasks), so when the process dies
    (a redeploy, or the platform killing it for memory, as happened on the
    first Railway upload) the task row stays at "processing" forever and its
    page shows a frozen progress bar. At startup no analysis can be running
    yet, so anything still pending or processing is an orphan. This is only
    true while there is ONE process: a second worker starting up would fail
    the first worker's live tasks, which is one more reason the Dockerfile
    runs a single uvicorn process.

    Originals of non-consented uploads are deleted here too, because the
    pipeline's own cleanup never ran for them.
    """
    db = SessionLocal()
    try:
        stale = (
            db.query(Task)
            .filter(Task.status.in_([TaskStatus.PENDING, TaskStatus.PROCESSING]))
            .all()
        )
        for task in stale:
            task.fail(INTERRUPTED_MESSAGE)
            if task.video_path and not task.research_consent:
                try:
                    Path(task.video_path).unlink(missing_ok=True)
                except OSError:
                    pass
        db.commit()
        return len(stale)
    finally:
        db.close()


app = FastAPI(
    title="SwingScore API",
    description="Visual-based human motion state estimation and closed-loop control",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# StaticFiles validates the directory at mount time, which happens at import,
# before lifespan runs — so this one mkdir cannot wait for ensure_directories().
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/outputs", StaticFiles(directory=OUTPUT_DIR), name="outputs")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _save_upload(file: UploadFile, destination: Path) -> int:
    """Stream an upload to disk, aborting if it exceeds the size cap.

    Read in chunks rather than file.read(): a swing video can be hundreds of
    megabytes and must never be held in memory in full.
    """
    written = 0
    try:
        with destination.open("wb") as out:
            while chunk := file.file.read(CHUNK_SIZE):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File exceeds the "
                               f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
                    )
                out.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)  # never leave a partial file behind
        raise
    return written


def _get_task_or_404(task_id: str, db: Session) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found.",
        )
    return task


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/upload", status_code=status.HTTP_201_CREATED)
def upload_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    invite_code: str = Form(""),
    # Unchecked unless the uploader ticks the box. A form field rather than a
    # query parameter so it travels with the file in one request.
    research_consent: bool = Form(False),
    perception_only: bool = Query(
        False,
        description="Stop after the perception stage and mark the task "
                    "completed. Filtering, alignment and control are not "
                    "implemented yet, so a full run necessarily fails at the "
                    "filtering stage; this returns the perception results "
                    "instead of discarding minutes of MediaPipe work.",
    ),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Accept a swing video, register an analysis task, and start it."""
    # Closed beta: checked before anything is written to disk. compare_digest
    # so the response time does not leak how much of a guess was right.
    if config.INVITE_CODE and not hmac.compare_digest(
        invite_code.strip().encode(), config.INVITE_CODE.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="That invite code is not valid.",
        )

    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported format '{extension}'. "
                   f"Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTENSIONS))}.",
        )

    task_id = str(uuid.uuid4())
    destination = UPLOAD_DIR / f"{task_id}{extension}"
    size = _save_upload(file, destination)

    task = Task(
        id=task_id,
        original_filename=file.filename,
        video_path=str(destination),
        file_size_bytes=size,
        research_consent=bool(research_consent),
        consent_text_version=config.CONSENT_TEXT_VERSION,
        consent_recorded_at=datetime.now(timezone.utc),
    )
    db.add(task)
    db.commit()

    # Runs after the response is sent, in this same process. run_pipeline is a
    # sync function, so FastAPI executes it on the threadpool rather than
    # blocking the event loop.
    background_tasks.add_task(
        run_pipeline,
        task_id,
        STAGE_PERCEIVING if perception_only else None,
    )

    return {"task_id": task_id}


@app.get("/api/task/{task_id}")
def get_task_status(task_id: str, db: Session = Depends(get_db)) -> dict:
    """Poll processing progress."""
    return _get_task_or_404(task_id, db).to_status_dict()


@app.get("/api/result/{task_id}")
def get_task_result(task_id: str, db: Session = Depends(get_db)) -> dict:
    """Retrieve the full three-layer analysis result."""
    task = _get_task_or_404(task_id, db)

    if task.status is TaskStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=task.error_message or "Analysis failed.",
        )
    if task.status is not TaskStatus.COMPLETED:
        # 409 rather than 404: the task exists, it is simply not ready yet.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Task is still {task.status.value} ({task.progress}%). "
                   f"Poll /api/task/{task_id} until status is 'completed'.",
        )

    return task.to_result_dict()


# --------------------------------------------------------------------------
# Frontend
#
# Registered LAST, so every /api, /outputs and /health route above wins. The
# catch-all returns index.html for any other path, because /report/<id> and
# /progress/<id> are client-side routes: without this, reloading a report page
# or opening a shared report link would 404. Real files in dist (the favicon,
# anything Vite copied from public/) are served as themselves.
# --------------------------------------------------------------------------

FRONTEND_DIST = config.FRONTEND_DIST_DIR

if (FRONTEND_DIST / "index.html").is_file():
    if (FRONTEND_DIST / "assets").is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=FRONTEND_DIST / "assets"),
            name="assets",
        )

    _DIST_ROOT = FRONTEND_DIST.resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend(full_path: str) -> FileResponse:
        # An unknown API path must stay a JSON 404, not turn into a web page
        # that a client would try to parse.
        if full_path.startswith(("api/", "outputs/")):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        if full_path:
            candidate = (_DIST_ROOT / full_path).resolve()
            # resolve() then a parent check, so "../" cannot reach outside dist.
            if candidate.is_file() and _DIST_ROOT in candidate.parents:
                return FileResponse(candidate)
        return FileResponse(_DIST_ROOT / "index.html")
else:
    print(f"[frontend] {FRONTEND_DIST / 'index.html'} not found: serving the "
          f"API only. Run `npm run build` in frontend/ to serve the site "
          f"from this process, or use `npm run dev` on port 5173.")