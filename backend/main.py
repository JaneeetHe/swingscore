# backend/main.py
"""SwingScore FastAPI application.

Endpoints
---------
POST /api/upload            accept a video, create a task, return task_id
GET  /api/task/{task_id}    poll processing progress
GET  /api/result/{task_id}  retrieve the full analysis result
GET  /health                liveness probe

Run from the backend/ directory:

    uvicorn main:app --reload --port 8000
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from database import get_db, init_db
from models import Task, TaskStatus

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIR = PROJECT_ROOT / "uploads"
OUTPUT_DIR = PROJECT_ROOT / "outputs"

ALLOWED_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}
MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB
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
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    yield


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

# Overlay videos are served straight off disk; the result payload points here.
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
                        detail=f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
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
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Accept a swing video and register an analysis task."""
    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported format '{extension}'. "
                   f"Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}.",
        )

    task_id = str(uuid.uuid4())
    destination = UPLOAD_DIR / f"{task_id}{extension}"
    size = _save_upload(file, destination)

    task = Task(
        id=task_id,
        original_filename=file.filename,
        video_path=str(destination),
        file_size_bytes=size,
    )
    db.add(task)
    db.commit()

    # TODO (Phase 2): enqueue the analysis pipeline here, e.g.
    #   background_tasks.add_task(run_analysis, task_id)
    # Until the perception module exists the task stays in PENDING.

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