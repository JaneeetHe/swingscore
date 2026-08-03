"""
FastAPI application and API endpoints.

Run from inside the backend/ directory:
    uvicorn main:app --reload
"""

import shutil
import uuid
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from config import ALLOWED_VIDEO_EXTENSIONS, OUTPUT_DIR, UPLOAD_DIR
from database import get_db, init_db
from models import Task, TaskStatus
from pipeline import run_pipeline
from schemas import TaskStatusResponse, UploadResponse

app = FastAPI(title="SwingScore API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],  # Vite dev server
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serves the annotated overlay videos referenced by overlay_video_url.
app.mount("/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")


@app.on_event("startup")
def on_startup():
    init_db()


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.post("/api/upload", response_model=UploadResponse)
def upload_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Accept a swing video, create a task row, and queue the analysis."""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{suffix}'. "
            f"Allowed: {sorted(ALLOWED_VIDEO_EXTENSIONS)}",
        )

    task_id = str(uuid.uuid4())
    saved_path = UPLOAD_DIR / f"{task_id}{suffix}"

    with saved_path.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    task = Task(
        task_id=task_id,
        original_filename=file.filename,
        video_path=str(saved_path),
        status=TaskStatus.PENDING,
        progress=0,
    )
    db.add(task)
    db.commit()

    background_tasks.add_task(run_pipeline, task_id)

    return UploadResponse(task_id=task_id)


@app.get("/api/task/{task_id}", response_model=TaskStatusResponse)
def get_task_status(task_id: str, db: Session = Depends(get_db)):
    """Poll for pipeline progress. Drives the frontend progress page."""
    task = db.query(Task).filter(Task.task_id == task_id).first()
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")

    return TaskStatusResponse(
        task_id=task.task_id,
        status=task.status,
        progress=task.progress,
        stage=task.stage,
        error_message=task.error_message,
    )


@app.get("/api/result/{task_id}")
def get_result(task_id: str, db: Session = Depends(get_db)):
    """Return the full three-layer analysis result."""
    task = db.query(Task).filter(Task.task_id == task_id).first()
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")

    if task.status == TaskStatus.FAILED:
        raise HTTPException(status_code=500, detail=task.error_message)

    if task.status != TaskStatus.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail=f"Task is not finished (status={task.status}, "
            f"progress={task.progress})",
        )

    return task.get_result()