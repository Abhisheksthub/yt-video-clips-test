"""Tiny JSON-file job store. One folder per job under data/jobs/<id>/."""
from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from pathlib import Path

from .config import settings

_lock = threading.RLock()
_jobs: dict[str, dict] = {}
ID_RE = re.compile(r"^[0-9a-f]{12}$")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def job_dir(job_id: str) -> Path:
    if not ID_RE.match(job_id):
        raise ValueError("bad job id")
    d = settings.jobs_dir / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write(job: dict) -> None:
    path = job_dir(job["id"]) / "job.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def create_job(url: str, options: dict, source: str = "youtube", filename: str = "") -> dict:
    job_id = new_id()
    now = time.time()
    job = {
        "id": job_id,
        "url": url,
        "source": source,  # youtube | upload
        "filename": filename,
        "options": options,
        "status": "queued",  # queued | running | review | error
        "stage": "upload" if source == "upload" else "download",
        "progress": 0,
        "message": "Queued",
        "meta": {},
        "trends": [],
        "news": [],
        "clips": [],
        "log": [],
        "error": "",
        "created": now,
        "updated": now,
    }
    with _lock:
        _jobs[job_id] = job
        _write(job)
    return copy.deepcopy(job)


def get_job(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return copy.deepcopy(job) if job else None


def list_all_jobs() -> list[dict]:
    with _lock:
        return [copy.deepcopy(j) for j in sorted(_jobs.values(), key=lambda j: j["created"], reverse=True)]


def list_jobs() -> list[dict]:
    items = list_all_jobs()
    return [
        {
            "id": j["id"],
            "url": j["url"],
            "source": j.get("source", "youtube"),
            "filename": j.get("filename", ""),
            "title": j.get("meta", {}).get("title", "") or j.get("filename", ""),
            "status": j["status"],
            "clips": len(j["clips"]),
            "created": j["created"],
        }
        for j in items[:30]
    ]


def update(job_id: str, **fields) -> None:
    with _lock:
        job = _jobs[job_id]
        job.update(fields)
        job["updated"] = time.time()
        _write(job)


def log(job_id: str, msg: str) -> None:
    with _lock:
        job = _jobs[job_id]
        job["log"].append({"t": time.time(), "msg": msg})
        job["log"] = job["log"][-300:]
        job["updated"] = time.time()
        _write(job)


def set_clips(job_id: str, clips: list[dict]) -> None:
    update(job_id, clips=clips)


def update_clip(job_id: str, clip_id: str, **fields) -> None:
    with _lock:
        job = _jobs[job_id]
        for clip in job["clips"]:
            if clip["id"] == clip_id:
                clip.update(fields)
                break
        else:
            raise KeyError(clip_id)
        job["updated"] = time.time()
        _write(job)


def busy(job: dict) -> bool:
    if job.get("status") in ("queued", "running"):
        return True
    for clip in job.get("clips") or []:
        if clip.get("status") == "rendering":
            return True
        if (clip.get("publish") or {}).get("status") == "publishing":
            return True
    return False


def drop_clip(job_id: str, clip_id: str) -> None:
    with _lock:
        job = _jobs[job_id]
        before = len(job["clips"])
        job["clips"] = [c for c in job["clips"] if c["id"] != clip_id]
        if len(job["clips"]) == before:
            raise KeyError(clip_id)
        job["updated"] = time.time()
        _write(job)


def drop_job(job_id: str) -> None:
    with _lock:
        _jobs.pop(job_id, None)


def load_all() -> None:
    """Load existing jobs from disk at startup; anything mid-run is marked interrupted."""
    with _lock:
        for path in settings.jobs_dir.glob("*/job.json"):
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if job.get("status") in ("queued", "running"):
                job["status"] = "error"
                job["error"] = "Interrupted by a server restart. Submit the video again."
            for clip in job.get("clips", []):
                if clip.get("status") == "rendering":
                    clip["status"] = "error"
                    clip["error"] = "Interrupted by a server restart."
                if (clip.get("publish") or {}).get("status") == "publishing":
                    clip["publish"] = {"status": "error", "error": "Interrupted by a server restart."}
            _jobs[job["id"]] = job
