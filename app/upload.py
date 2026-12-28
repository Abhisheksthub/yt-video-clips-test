"""Raw video uploads: validate the file and stream it to disk in chunks."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import HTTPException, UploadFile

ALLOWED_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
CHUNK = 1024 * 1024  # 1 MiB — never hold the whole video in memory
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def extension_of(filename: str) -> str:
    name = Path(filename or "").name
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        allowed = ", ".join(sorted(ALLOWED_EXTS))
        raise HTTPException(400, f"Unsupported video type. Upload one of: {allowed}.")
    return ext


def safe_stem(filename: str) -> str:
    stem = Path(filename or "video").stem
    cleaned = _SAFE_NAME.sub("-", stem).strip("-._") or "video"
    return cleaned[:80]


async def stream_to_disk(upload: UploadFile, dest: Path, max_bytes: int) -> int:
    """Write the upload to dest in 1 MiB chunks. Returns bytes written."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    written = 0
    try:
        with tmp.open("wb") as out:
            while True:
                chunk = await upload.read(CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(
                        413,
                        f"This video is larger than the {max_bytes // (1024 * 1024)} MB upload limit.",
                    )
                out.write(chunk)
        if written == 0:
            raise HTTPException(400, "The uploaded file is empty.")
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    return written


def find_source(job_dir: Path) -> Path | None:
    """Return the uploaded or downloaded source video in a job folder, if present."""
    for ext in (".mp4", ".mov", ".mkv", ".webm", ".m4v"):
        path = job_dir / f"source{ext}"
        if path.exists():
            return path
    matches = sorted(p for p in job_dir.glob("source.*") if p.suffix.lower() in ALLOWED_EXTS)
    return matches[0] if matches else None
