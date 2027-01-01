"""B-roll lookup: optional Pexels search, otherwise user uploads only."""
from __future__ import annotations

from pathlib import Path

import httpx

from .config import settings


def rank_queries(line: str, uploads: list[str] | None = None) -> list[str]:
    """Build visual search queries from a transcript line. Gemini rewrites them when a key is set."""
    from . import llm
    from .config import settings

    text = (line or "").strip()
    words = [w.strip(".,!?").lower() for w in text.split() if len(w.strip(".,!?")) > 3]
    queries = []
    for upload in uploads or []:
        stem = Path(upload).stem.replace("-", " ").replace("_", " ")
        if any(token in stem.lower() for token in words[:4]):
            queries.append(stem)
    if words:
        queries.append(" ".join(words[:4]))
    if settings.llm_provider != "none" and text:
        try:
            raw = llm.complete_json(
                "Return JSON {queries:[string]} with 2 short visual search queries for B-roll that matches the line. Prefer concrete objects and places.",
                text,
                settings.llm_provider,
            )
            if isinstance(raw, dict):
                queries = [str(q) for q in (raw.get("queries") or []) if str(q).strip()] + queries
        except Exception:
            pass
    seen = []
    for query in queries:
        if query and query not in seen:
            seen.append(query)
    return seen[:4]


def search_pexels(keyword: str, per_page: int = 1) -> dict | None:
    """Return {url, kind} for a Pexels video or photo, or None if unavailable."""
    key = settings.pexels_api_key
    query = (keyword or "").strip()
    if not key or not query:
        return None
    headers = {"Authorization": key}
    try:
        r = httpx.get(
            "https://api.pexels.com/videos/search",
            params={"query": query, "per_page": per_page, "orientation": "portrait"},
            headers=headers, timeout=20,
        )
        if r.status_code == 200:
            videos = (r.json() or {}).get("videos") or []
            if videos:
                files = sorted(videos[0].get("video_files") or [], key=lambda f: f.get("width") or 0)
                pick = next((f for f in files if (f.get("width") or 0) >= 720), files[-1] if files else None)
                if pick and pick.get("link"):
                    return {"url": pick["link"], "kind": "video"}
        r = httpx.get(
            "https://api.pexels.com/v1/search",
            params={"query": query, "per_page": per_page, "orientation": "portrait"},
            headers=headers, timeout=20,
        )
        if r.status_code == 200:
            photos = (r.json() or {}).get("photos") or []
            src = ((photos[0].get("src") or {}) if photos else {})
            url = src.get("large") or src.get("medium")
            if url:
                return {"url": url, "kind": "image"}
    except Exception:
        return None
    return None


def download_asset(url: str, dest: Path) -> Path | None:
    try:
        with httpx.stream("GET", url, timeout=40, follow_redirects=True) as r:
            r.raise_for_status()
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as out:
                for chunk in r.iter_bytes(1024 * 256):
                    out.write(chunk)
        return dest if dest.exists() and dest.stat().st_size > 0 else None
    except Exception:
        dest.unlink(missing_ok=True)
        return None
