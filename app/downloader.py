from __future__ import annotations

from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from .config import settings

ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}


def is_youtube_url(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return u.scheme in ("http", "https") and (u.hostname or "").lower() in ALLOWED_HOSTS


def download(url: str, out_dir: Path, progress: Callable[[float, str], None] | None = None):
    """Download the video with yt-dlp. Returns (meta, path)."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)

    def hook(d: dict) -> None:
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progress(min(d.get("downloaded_bytes", 0) / total, 1.0), "Downloading video…")

    opts = {
        "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "progress_hooks": [hook],
    }
    if settings.ytdlp_cookies:
        opts["cookiefile"] = settings.ytdlp_cookies
    if settings.ytdlp_proxy:
        opts["proxy"] = settings.ytdlp_proxy

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info.get("is_live"):
            raise ValueError("Live streams are not supported.")
        duration = info.get("duration") or 0
        if duration > settings.max_source_minutes * 60:
            raise ValueError(
                f"Video is {duration // 60} min long; the limit is {settings.max_source_minutes} min "
                "(change MAX_SOURCE_MINUTES in .env)."
            )
        ydl.download([url])

    path = out_dir / "source.mp4"
    if not path.exists():
        candidates = sorted(out_dir.glob("source.*"))
        if not candidates:
            raise RuntimeError("yt-dlp finished but no video file was found.")
        path = candidates[0]

    meta = {
        "id": info.get("id", ""),
        "title": info.get("title", ""),
        "description": (info.get("description") or "")[:2000],
        "channel": info.get("channel") or info.get("uploader") or "",
        "tags": (info.get("tags") or [])[:15],
        "duration": duration,
        "view_count": info.get("view_count"),
        "url": info.get("webpage_url", url),
    }
    return meta, path
