"""
Database models.

v1 stores the entire analysis result as a JSON blob in Task.result_json rather
than normalising swings / deviation curves into relational tables. Those results
are written once and read whole; splitting them across tables would add joins
without buying anything.
"""

import json
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String, Text

from database import Base


class TaskStatus:
    """Allowed values for Task.status."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class Task(Base):
    __tablename__ = "tasks"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(String(36), unique=True, index=True, nullable=False)

    # Input
    original_filename = Column(String(255), nullable=False)
    video_path = Column(String(512), nullable=False)

    # Progress
    status = Column(String(20), default=TaskStatus.PENDING, nullable=False)
    stage = Column(String(20), nullable=True)
    progress = Column(Integer, default=0, nullable=False)

    # Output
    result_json = Column(Text, nullable=True)
    overlay_video_path = Column(String(512), nullable=True)
    error_message = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc), nullable=False
    )
    completed_at = Column(DateTime, nullable=True)

    def get_result(self):
        """Deserialise result_json, or None if the task has no result yet."""
        if not self.result_json:
            return None
        return json.loads(self.result_json)

    def set_result(self, data):
        """Serialise an analysis result dict into result_json."""
        self.result_json = json.dumps(data, ensure_ascii=False)

    def __repr__(self):
        return f"<Task {self.task_id} status={self.status} progress={self.progress}>"