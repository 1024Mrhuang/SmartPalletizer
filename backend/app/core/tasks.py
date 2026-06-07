from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from threading import Lock
from typing import Any
from uuid import uuid4


@dataclass
class TaskState:
    task_id: str
    kind: str
    status: str = "PENDING"
    progress: int = 0
    message: str = "Queued"
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)


class TaskRegistry:
    def __init__(self) -> None:
        self._tasks: dict[str, TaskState] = {}
        self._lock = Lock()

    def create(self, kind: str) -> TaskState:
        task = TaskState(task_id=str(uuid4()), kind=kind)
        with self._lock:
            self._tasks[task.task_id] = task
        return task

    def update(self, task_id: str, **changes: Any) -> TaskState | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            for key, value in changes.items():
                setattr(task, key, value)
            task.updated_at = datetime.utcnow()
            return task

    def get(self, task_id: str) -> TaskState | None:
        return self._tasks.get(task_id)

    def latest(self, kind: str) -> TaskState | None:
        candidates = [task for task in self._tasks.values() if task.kind == kind]
        candidates.sort(key=lambda item: item.created_at, reverse=True)
        return candidates[0] if candidates else None


task_registry = TaskRegistry()
