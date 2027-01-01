"""Saved-videos library. Finished renders are copied into data/saved/ and indexed in index.json."""
from __future__ import annotations

import copy
import json
import re
import shutil
import threading
import time
from pathlib import Path

from .config import settings
from . import jobs, storage

_lock = threading.RLock()
ID_RE = re.compile(r"^[0-9a-f]{12}$")
SOURCE_TYPES = ("youtube", "raw_full", "raw_highlights", "edit_studio", "ugc", "transition_reel")


def saved_dir() -> Path:
    d = settings.data_dir / "saved"
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_path() -> Path:
    return saved_dir() / "index.json"


def video_path(saved_id: str) -> Path:
    if not ID_RE.match(saved_id):
        raise ValueError("bad saved id")
    return saved_dir() / f"{saved_id}.mp4"


def thumb_path(saved_id: str) -> Path:
    if not ID_RE.match(saved_id):
        raise ValueError("bad saved id")
    return saved_dir() / f"{saved_id}.jpg"


def _read() -> list[dict]:
    path = index_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("videos") or []
    return data if isinstance(data, list) else []


def _write(items: list[dict]) -> None:
    path = index_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def source_type_for(job: dict, studio: bool = False) -> str:
    if job.get("source") == "ugc":
        return "ugc"
    if job.get("source") == "montage":
        return "transition_reel"
    if studio:
        return "edit_studio"
    if job.get("source") == "upload":
        mode = (job.get("options") or {}).get("edit_mode") or "highlights"
        return "raw_full" if mode == "full" else "raw_highlights"
    return "youtube"


def _public(item: dict) -> dict:
    out = copy.deepcopy(item)
    out["video_url"] = f"/media/saved/{item['id']}.mp4"
    out["thumb_url"] = f"/media/saved/{item['id']}.jpg" if item.get("thumbnail") else ""
    return out


def get(saved_id: str) -> dict | None:
    with _lock:
        for item in _read():
            if item.get("id") == saved_id:
                return _public(item)
    return None


def find_by_clip(job_id: str, clip_id: str) -> dict | None:
    with _lock:
        for item in _read():
            if item.get("job_id") == job_id and item.get("clip_id") == clip_id:
                return _public(item)
    return None


def list_videos(source: str = "", query: str = "") -> list[dict]:
    source = (source or "").strip()
    query = (query or "").strip().lower()
    with _lock:
        items = sorted(_read(), key=lambda v: v.get("created") or 0, reverse=True)
    out = []
    for item in items:
        if source and item.get("source_type") != source:
            continue
        if query:
            blob = " ".join([
                str(item.get("title") or ""),
                str(item.get("caption") or ""),
                " ".join(item.get("hashtags") or []),
                str(item.get("source_type") or ""),
            ]).lower()
            if query not in blob:
                continue
        out.append(_public(item))
    return out


def _copy_media(src_mp4: Path, src_jpg: Path, saved_id: str) -> bool:
    dest = video_path(saved_id)
    shutil.copy2(src_mp4, dest)
    thumb = thumb_path(saved_id)
    if src_jpg.is_file():
        shutil.copy2(src_jpg, thumb)
        return True
    thumb.unlink(missing_ok=True)
    return False


def upsert_from_clip(job: dict, clip: dict, studio: bool = False) -> dict | None:
    """Copy a finished clip into the library. Re-renders update the same saved item."""
    if clip.get("status") != "ready":
        return None
    job_id, clip_id = job["id"], clip["id"]
    src = jobs.job_dir(job_id) / "clips" / f"{clip_id}.mp4"
    if not src.is_file():
        return None
    jpg = src.with_suffix(".jpg")
    title = (clip.get("hook") or job.get("meta", {}).get("title") or job.get("filename")
             or job.get("url") or "Saved reel")
    now = time.time()
    with _lock:
        items = _read()
        existing = next((v for v in items if v.get("job_id") == job_id and v.get("clip_id") == clip_id), None)
        saved_id = existing["id"] if existing else jobs.new_id()
        has_thumb = _copy_media(src, jpg, saved_id)
        record = {
            "id": saved_id,
            "title": title[:160],
            "source_type": source_type_for(job, studio=studio or bool(clip.get("studio"))),
            "job_id": job_id,
            "clip_id": clip_id,
            "created": existing["created"] if existing else now,
            "updated": now,
            "duration": float(clip.get("duration") or 0),
            "thumbnail": has_thumb,
            "file": str(video_path(saved_id)),
            "caption": clip.get("caption") or "",
            "hashtags": list(clip.get("hashtags") or []),
            "posts": list((existing or {}).get("posts") or []),
        }
        if existing:
            items = [record if v.get("id") == saved_id else v for v in items]
        else:
            items.append(record)
        _write(items)
        public = _public(record)
    try:
        from . import campaigns
        campaigns.sync_saved(job_id, clip_id, public)
    except Exception:
        pass
    return public


def update_text(saved_id: str, caption: str | None = None, hashtags: list[str] | None = None,
                title: str | None = None) -> dict:
    with _lock:
        items = _read()
        for item in items:
            if item.get("id") != saved_id:
                continue
            if caption is not None:
                item["caption"] = caption
            if hashtags is not None:
                item["hashtags"] = hashtags
            if title is not None:
                item["title"] = title[:160]
            item["updated"] = time.time()
            _write(items)
            return _public(item)
    raise KeyError(saved_id)


def record_post(saved_id: str, platform: str, status: str, **fields) -> dict:
    with _lock:
        items = _read()
        for item in items:
            if item.get("id") != saved_id:
                continue
            posts = [p for p in (item.get("posts") or []) if not (
                p.get("platform") == platform and p.get("status") in ("publishing", "published")
            )]
            entry = {"platform": platform, "status": status, "at": time.time(), "error": "", "permalink": "", "media_id": ""}
            entry.update(fields)
            posts.append(entry)
            item["posts"] = posts
            item["updated"] = time.time()
            _write(items)
            return _public(item)
    raise KeyError(saved_id)


def latest_post(item: dict, platform: str = "instagram") -> dict:
    posts = [p for p in (item.get("posts") or []) if p.get("platform") == platform]
    return posts[-1] if posts else {}


def delete(saved_id: str) -> int:
    with _lock:
        items = _read()
        kept = [v for v in items if v.get("id") != saved_id]
        if len(kept) == len(items):
            raise KeyError(saved_id)
        _write(kept)
    freed = storage.remove_file(video_path(saved_id)) + storage.remove_file(thumb_path(saved_id))
    try:
        from . import campaigns
        campaigns.unlink_saved(saved_id)
    except Exception:
        pass
    return freed


def delete_for_job(job_id: str) -> int:
    freed = 0
    for item in list_videos():
        if item.get("job_id") == job_id:
            freed += delete(item["id"])
    return freed


def import_existing() -> int:
    """Import finished job clips that are not already in the library."""
    added = 0
    for path in settings.jobs_dir.glob("*/job.json"):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for clip in job.get("clips") or []:
            if clip.get("status") != "ready":
                continue
            before = find_by_clip(job.get("id", ""), clip.get("id", ""))
            saved = upsert_from_clip(job, clip, studio=bool(clip.get("studio")))
            if saved and not before:
                added += 1
    return added


def list_editables() -> list[dict]:
    """Ready clips from every job, for the Edit Studio picker."""
    out = []
    for job in jobs.list_all_jobs():
        for clip in job.get("clips") or []:
            if clip.get("status") != "ready":
                continue
            saved = find_by_clip(job["id"], clip["id"])
            out.append({
                "job_id": job["id"],
                "clip_id": clip["id"],
                "title": clip.get("hook") or job.get("meta", {}).get("title") or job.get("filename") or job.get("url") or "Clip",
                "source": job.get("source", "youtube"),
                "source_type": source_type_for(job, studio=bool(clip.get("studio"))),
                "duration": clip.get("duration") or 0,
                "created": job.get("created") or 0,
                "saved_id": (saved or {}).get("id", ""),
                "thumb_url": f"/media/{job['id']}/{clip['id']}.jpg",
                "video_url": f"/media/{job['id']}/{clip['id']}.mp4",
            })
    out.sort(key=lambda c: c.get("created") or 0, reverse=True)
    return out
