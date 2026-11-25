from __future__ import annotations

import copy
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


VALID_STATUSES = {"pending", "x_posted", "discord_posted", "complete"}


class StateManager:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write({"jobs": {}})

    def _read(self) -> dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (FileNotFoundError, json.JSONDecodeError):
            data = {"jobs": {}}
        data.setdefault("jobs", {})
        return data

    def _write(self, data: dict[str, Any]) -> None:
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        with temp_path.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, self.path)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._read()["jobs"].get(job_id)
            return copy.deepcopy(job) if job else None

    def is_complete(self, job_id: str) -> bool:
        job = self.get(job_id)
        return bool(job and job.get("status") == "complete")

    def ensure_job(self, job_id: str, *, prompt_id: str, content_hash: str) -> dict[str, Any]:
        with self._lock:
            state = self._read()
            jobs = state["jobs"]
            if job_id not in jobs:
                jobs[job_id] = {
                    "prompt_id": prompt_id,
                    "content_hash": content_hash,
                    "status": "pending",
                    "x_post_ids": [],
                    "discord_message_ids": [],
                    "last_error": None,
                    "updated_at": self._now(),
                }
                self._write(state)
            return copy.deepcopy(jobs[job_id])

    def update(self, job_id: str, **changes: Any) -> dict[str, Any]:
        if "status" in changes and changes["status"] not in VALID_STATUSES:
            raise ValueError(f"Invalid job status: {changes['status']}")

        with self._lock:
            state = self._read()
            jobs = state["jobs"]
            if job_id not in jobs:
                raise KeyError(f"Unknown job: {job_id}")
            jobs[job_id].update(changes)
            jobs[job_id]["updated_at"] = self._now()
            self._write(state)
            return copy.deepcopy(jobs[job_id])

    def all_jobs(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read()["jobs"])

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
