"""Background jobs for slow operations (clone+index, LLM calls).

The web UI polls GET /api/jobs/{id} for status, a progress log and the result.
Jobs live in memory only; their results are persisted by the Store.
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

MAX_LOG = 500


class Job:
    def __init__(self, kind: str, title: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.title = title
        self.status = "queued"      # queued | running | done | error | cancelled
        self.cancelled = False
        self.log: list[str] = []
        self.result = None
        self.error: str | None = None
        self.error_info: dict | None = None   # UserError fields for the UI's error card (D-024)
        self.created = time.time()
        self._lock = threading.Lock()

    def emit(self, line: str) -> None:
        if self.cancelled:                 # cooperative cancel (D-030): work stops at its next emit
            raise JobCancelled()
        self._append(line)

    def _append(self, line: str) -> None:
        with self._lock:
            self.log.append(line)
            del self.log[:-MAX_LOG]

    def to_dict(self) -> dict:
        with self._lock:
            return {"id": self.id, "kind": self.kind, "title": self.title, "status": self.status,
                    "log": list(self.log), "result": self.result, "error": self.error,
                    "error_info": self.error_info,
                    "created": self.created}


class JobCancelled(Exception):
    """Raised inside a job's work when the user cancelled it."""


class JobManager:
    def __init__(self, workers: int = 4):
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.jobs: dict[str, Job] = {}

    def submit(self, kind: str, title: str, fn: Callable[[Callable[[str], None]], object]) -> Job:
        """fn receives an `emit(line)` callback and returns a JSON-serialisable result."""
        job = Job(kind, title)
        self.jobs[job.id] = job

        def run():
            job.status = "running"
            try:
                job.result = fn(job.emit)
                job.status = "done"
            except JobCancelled:
                job.error = "Cancelled"
                job.status = "cancelled"
                return
            except Exception as e:
                job.error = str(e) or type(e).__name__
                job._append("ERROR: " + job.error)
                if hasattr(e, "to_info"):
                    job.error_info = e.to_info()      # expected failure: no traceback noise
                else:
                    job._append(traceback.format_exc(limit=3))
                job.status = "error"

        self.pool.submit(run)
        return job

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status not in ("queued", "running"):
            return False
        job.cancelled = True
        return True

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)
