from __future__ import annotations

import re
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
SUPPORTED_BROWSERS = {
    "brave", "chrome", "chromium", "edge", "firefox", "opera", "safari", "vivaldi", "whale",
}
# Default clients first, then alternatives that often survive YouTube 403 / PO-token blocks.
PLAYER_CLIENT_FALLBACKS: list[list[str] | None] = [
    None,
    ["default", "-web_embedded"],
    ["web_safari"],
    ["android_vr"],
    ["ios"],
    ["tv"],
]
ANSI_RE = re.compile(r"(?:\x1B\[|\x9B|\033\[)[0-9;]*[A-Za-z]|\[[0-9;]*m")
FORBIDDEN_HELP = (
    "YouTube returned HTTP 403 Forbidden while downloading this video. "
    "ReelForge already retried alternative YouTube clients. "
    "If it still fails: set YTDLP_COOKIES_FROM_BROWSER=chrome (or safari, firefox, brave) in .env "
    "and restart, or export cookies and set YTDLP_COOKIES_FILE. "
    "You can also use the Upload Raw Video tab with a file you already have. "
    "Keep yt-dlp updated (`pip install -U \"yt-dlp[default]\"`) and install Deno so YouTube's "
    "JavaScript challenges can be solved."
)


def is_youtube_url(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return u.scheme in ("http", "https") and (u.hostname or "").lower() in ALLOWED_HOSTS


def strip_ansi(text: str) -> str:
    """Remove terminal colour codes so UI error banners stay readable."""
    return ANSI_RE.sub("", str(text or "")).strip()


def is_forbidden_error(exc: BaseException | str) -> bool:
    text = strip_ansi(str(exc)).lower()
    return "403" in text or "forbidden" in text


def cookies_from_browser_tuple(spec: str) -> tuple | None:
    """Parse YTDLP_COOKIES_FROM_BROWSER (e.g. chrome, safari, firefox:default)."""
    spec = (spec or "").strip()
    if not spec:
        return None
    browser, _, profile = spec.partition(":")
    browser = browser.split("+", 1)[0].strip().lower()
    profile = profile.strip() or None
    if browser not in SUPPORTED_BROWSERS:
        supported = ", ".join(sorted(SUPPORTED_BROWSERS))
        raise ValueError(
            f"Unsupported YTDLP_COOKIES_FROM_BROWSER={spec!r}. Use one of: {supported}."
        )
    return (browser, profile, None, None)


def _clean_partial_downloads(out_dir: Path) -> None:
    for path in out_dir.glob("source.*"):
        if path.suffix.lower() in {".part", ".ytdl", ".temp"} or path.name.endswith(".part"):
            path.unlink(missing_ok=True)


def _find_source(out_dir: Path) -> Path:
    path = out_dir / "source.mp4"
    if path.exists():
        return path
    candidates = sorted(
        p for p in out_dir.glob("source.*")
        if p.suffix.lower() not in {".part", ".ytdl", ".temp", ".json"}
    )
    if not candidates:
        raise RuntimeError("yt-dlp finished but no video file was found.")
    return candidates[0]


def build_ydl_opts(out_dir: Path, progress: Callable[[float, str], None] | None = None,
                   player_clients: list[str] | None = None) -> dict:
    def hook(d: dict) -> None:
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progress(min(d.get("downloaded_bytes", 0) / total, 1.0), "Downloading video…")

    opts: dict = {
        "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "retries": 5,
        "fragment_retries": 5,
        "extractor_retries": 3,
        "progress_hooks": [hook],
        # Allow yt-dlp to fetch the EJS challenge solver when the pip package is missing it.
        "remote_components": ["ejs:github", "ejs:npm"],
        # Deno is yt-dlp's default; also enable Node when that is the runtime on PATH.
        "js_runtimes": {"deno": {}, "node": {}},
    }
    if player_clients:
        opts["extractor_args"] = {"youtube": {"player_client": list(player_clients)}}
    if settings.ytdlp_cookies:
        opts["cookiefile"] = settings.ytdlp_cookies
    browser = cookies_from_browser_tuple(settings.ytdlp_cookies_from_browser)
    if browser:
        opts["cookiesfrombrowser"] = browser
    if settings.ytdlp_proxy:
        opts["proxy"] = settings.ytdlp_proxy
    return opts


def _meta_from_info(info: dict, url: str) -> dict:
    duration = info.get("duration") or 0
    return {
        "id": info.get("id", ""),
        "title": info.get("title", ""),
        "description": (info.get("description") or "")[:2000],
        "channel": info.get("channel") or info.get("uploader") or "",
        "tags": (info.get("tags") or [])[:15],
        "duration": duration,
        "view_count": info.get("view_count"),
        "url": info.get("webpage_url", url),
    }


def _download_once(url: str, out_dir: Path, progress, player_clients, ydl_cls) -> tuple[dict, Path]:
    opts = build_ydl_opts(out_dir, progress, player_clients)
    with ydl_cls(opts) as ydl:
        # One extract+download pass so format URLs cannot go stale between two lookups.
        info = ydl.extract_info(url, download=True)
    if not info:
        raise RuntimeError("yt-dlp returned no video information.")
    if info.get("is_live"):
        raise ValueError("Live streams are not supported.")
    duration = info.get("duration") or 0
    if duration > settings.max_source_minutes * 60:
        raise ValueError(
            f"Video is {duration // 60} min long; the limit is {settings.max_source_minutes} min "
            "(change MAX_SOURCE_MINUTES in .env)."
        )
    return _meta_from_info(info, url), _find_source(out_dir)


def download(url: str, out_dir: Path, progress: Callable[[float, str], None] | None = None,
             ydl_cls=None):
    """Download the video with yt-dlp. Returns (meta, path)."""
    if ydl_cls is None:
        import yt_dlp
        ydl_cls = yt_dlp.YoutubeDL

    out_dir.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    saw_forbidden = False

    for index, clients in enumerate(PLAYER_CLIENT_FALLBACKS):
        _clean_partial_downloads(out_dir)
        label = "default clients" if not clients else ",".join(clients)
        if progress and index:
            progress(0.02, f"YouTube blocked the previous client, retrying with {label}…")
        try:
            return _download_once(url, out_dir, progress, clients, ydl_cls)
        except ValueError:
            raise
        except Exception as exc:
            last_error = exc
            message = strip_ansi(str(exc))
            if is_forbidden_error(message):
                saw_forbidden = True
                continue
            raise RuntimeError(message) from exc

    detail = strip_ansi(str(last_error or "unknown error"))
    if saw_forbidden:
        raise RuntimeError(f"{FORBIDDEN_HELP} Last error: {detail}") from last_error
    raise RuntimeError(detail) from last_error
