# backend/test_db.py
"""Database layer validation script.

Runs the full task lifecycle against a throwaway SQLite file and prints the
API payloads, so the schema can be verified before main.py exists.

    python test_db.py
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

# Point the engine at a temporary database so the dev DB is never touched.
_tmp_db = Path(tempfile.gettempdir()) / "swingscore_test.db"
_tmp_db.unlink(missing_ok=True)
os.environ["SWINGSCORE_DATABASE_URL"] = f"sqlite:///{_tmp_db}"

from database import SessionLocal, engine, init_db  # noqa: E402
from models import Swing, Task, TaskStage, TaskStatus  # noqa: E402


def main() -> None:
    ok = True

    # --- 1. schema creation ---
    init_db()
    from sqlalchemy import inspect

    tables = set(inspect(engine).get_table_names())
    assert {"tasks", "swings"} <= tables, tables
    print(f"[1/5] tables created: {sorted(tables)}")

    db = SessionLocal()

    # --- 2. create a task (simulates POST /api/upload) ---
    task = Task(original_filename="forehand_test.mp4", video_path="uploads/abc.mp4")
    db.add(task)
    db.commit()
    task_id = task.id
    print(f"[2/5] task created: {task_id}  status={task.status.value}")
    assert task.status is TaskStatus.PENDING and task.progress == 0

    # --- 3. walk the pipeline stages (simulates the worker) ---
    for stage in (
        TaskStage.PERCEIVING,
        TaskStage.FILTERING,
        TaskStage.SEGMENTING,
        TaskStage.ALIGNING,
        TaskStage.CONTROLLING,
        TaskStage.RENDERING,
    ):
        task.set_stage(stage)
        db.commit()
        assert task.status is TaskStatus.PROCESSING
    task.fps, task.frame_count, task.detection_rate = 30.0, 144, 1.0
    db.commit()
    print(f"[3/5] stage walk ok -> {task.stage.value} {task.progress}%")

    # --- 4. attach swing results ---
    for i in range(2):
        swing = Swing(
            task_id=task.id,
            swing_index=i,
            start_frame=10 + i * 90,
            end_frame=90 + i * 90,
            peak_frame=40 + i * 90,
            state_estimation={
                "raw_trajectories": {"right_elbow": [[0.51, 0.42], [0.53, 0.41]]},
                "filtered_trajectories": {"right_elbow": [[0.512, 0.419], [0.524, 0.412]]},
                "kalman_rmse": 0.012 + i * 0.001,
            },
            error_analysis={
                "dtw_distance": 142.3 + i * 8.1,
                "deviation_curve": [-3.1, -8.4, -27.3],
                "max_deviation": {"joint": "right_elbow", "phase": "contact", "value": -27.3},
            },
            control_output={
                "mpc_targets": {
                    "contact_elbow": {"target": 145, "current": 118, "delta": 27},
                    "contact_knee": {"target": 135, "current": 162, "delta": -27},
                },
                "priority": ["contact_elbow", "contact_knee"],
                "predicted_improvement": {},
            },
            score={"total": 68 - i, "level": "intermediate", "breakdown": {"elbow": 60}},
        )
        swing.sync_denormalised_fields()
        db.add(swing)

    task.swing_count = 2
    task.consistency_score = 87.4
    task.overlay_video_url = f"/outputs/{task.id}_overlay.mp4"
    task.set_stage(TaskStage.DONE)
    db.commit()
    print(f"[4/5] {task.swing_count} swings stored, status={task.status.value}")
    assert task.status is TaskStatus.COMPLETED and task.progress == 100

    # --- 5. read back in a fresh session ---
    db.close()
    db = SessionLocal()
    loaded = db.get(Task, task_id)
    assert loaded is not None and len(loaded.swings) == 2
    assert loaded.swings[0].dtw_distance == 142.3          # denormalised mirror
    assert loaded.swings[0].error_analysis["max_deviation"]["joint"] == "right_elbow"

    print("[5/5] reloaded from a new session\n")
    print("--- GET /api/task/{id} ---")
    print(json.dumps(loaded.to_status_dict(), indent=2))
    print("\n--- GET /api/result/{id} (truncated) ---")
    result = loaded.to_result_dict()
    preview = {**result, "swings": [
        {k: (v if k != "state_estimation" else "<...trajectories...>")
         for k, v in s.items()} for s in result["swings"][:1]
    ]}
    print(json.dumps(preview, indent=2))

    # --- cascade delete ---
    db.delete(loaded)
    db.commit()
    assert db.query(Swing).count() == 0
    print("\n[ok] cascade delete removed orphan swings")

    db.close()
    print("[ok] all database checks passed" if ok else "[fail]")


if __name__ == "__main__":
    main()