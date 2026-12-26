from __future__ import annotations

import base64
import re
import secrets
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import downloader, instagram, jobs, pipeline, render, trends
from .config import BASE_DIR, settings

app = FastAPI(title="ReelForge", docs_url=None, redoc_url=None)
_job_pool = ThreadPoolExecutor(max_workers=1)  # one heavy job at a time
_pub_pool = ThreadPoolExecutor(max_workers=2)
ID_RE = re.compile(r"^[0-9a-f]{12}$")


@app.on_event("startup")
def _startup() -> None:
    jobs.load_all()


# ------------------------------------------------------------------ auth
@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Access control.

    * ORIGIN_SECRET set (Cloudflare gateway mode): every request must carry the matching
      X-Origin-Secret header, which only the Worker knows. Nothing else is reachable.
    * Otherwise, if APP_PASSWORD is set, everything except /media/* (which Instagram may
      fetch in public-URL mode) needs HTTP Basic auth.
    """
    if settings.origin_secret:
        sent = request.headers.get("x-origin-secret", "")
        if not secrets.compare_digest(sent.encode(), settings.origin_secret.encode()):
            return Response("Forbidden", status_code=403)
        return await call_next(request)
    if settings.app_password and not request.url.path.startswith("/media/"):
        header = request.headers.get("authorization", "")
        ok = False
        if header.lower().startswith("basic "):
            try:
                _, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(pw, settings.app_password)
            except Exception:
                ok = False
        if not ok:
            return Response("Authentication required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="ReelForge"'})
    return await call_next(request)


# ---------------------------------------------------------------- models
class JobRequest(BaseModel):
    url: str
    niche: str = Field("", max_length=300)
    num_clips: int = Field(3, ge=1, le=8)
    min_len: int = Field(20, ge=8, le=90)
    max_len: int = Field(60, ge=15, le=180)
    reframe: Literal["smart", "fill", "blur"] = "smart"
    language: str = Field("", max_length=8)
    auto_publish: bool = False
    rights_confirmed: bool = False
    tighten: bool = True
    zoom: bool = True
    progress_bar: bool = True
    music: str = Field("", max_length=120)


class ClipEdit(BaseModel):
    caption: str | None = Field(None, max_length=2200)
    hashtags: list[str] | None = None
    hook: str | None = Field(None, max_length=120)


# ---------------------------------------------------------------- routes
@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
def health():
    try:
        import yt_dlp
        ytdlp = yt_dlp.version.__version__
    except Exception:
        ytdlp = ""
    return {
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "yt_dlp": ytdlp,
        "llm_provider": settings.llm_provider,
        "transcribe_provider": settings.transcribe_provider,
        "instagram": settings.instagram_configured,
        "publish_mode": "public_url" if settings.public_base_url else "resumable_upload",
        "trends_geo": settings.trends_geo,
        "password_protected": bool(settings.app_password or settings.origin_secret),
        "max_hashtags": settings.max_hashtags,
        "music_tracks": render.list_music(),
    }


@app.get("/api/trends")
def get_trends():
    return {"geo": settings.trends_geo, "trends": trends.get_trends(settings.trends_geo)}


@app.post("/api/instagram/test")
def test_instagram():
    try:
        return instagram.check_connection()
    except instagram.IGError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/jobs")
def create_job(req: JobRequest):
    if not req.rights_confirmed:
        raise HTTPException(400, "Please confirm you own this video or have permission to reuse it.")
    url = req.url.strip()
    if not downloader.is_youtube_url(url):
        raise HTTPException(400, "Please paste a valid YouTube link (youtube.com or youtu.be).")
    if req.min_len >= req.max_len:
        raise HTTPException(400, "Minimum clip length must be smaller than maximum.")
    opts = req.model_dump(exclude={"url", "rights_confirmed"})
    job = jobs.create_job(url, opts)
    _job_pool.submit(pipeline.run_job, job["id"])
    return {"id": job["id"]}


@app.get("/api/jobs")
def list_jobs():
    return jobs.list_jobs()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs.get_job(job_id) if ID_RE.match(job_id) else None
    if not job:
        raise HTTPException(404, "Job not found")
    job["log"] = job["log"][-40:]
    return job


def _clip_or_404(job_id: str, clip_id: str):
    job = jobs.get_job(job_id) if ID_RE.match(job_id) and ID_RE.match(clip_id) else None
    if not job:
        raise HTTPException(404, "Job not found")
    clip = next((c for c in job["clips"] if c["id"] == clip_id), None)
    if not clip:
        raise HTTPException(404, "Clip not found")
    return job, clip


@app.patch("/api/jobs/{job_id}/clips/{clip_id}")
def edit_clip(job_id: str, clip_id: str, edit: ClipEdit):
    _clip_or_404(job_id, clip_id)
    fields = {}
    if edit.caption is not None:
        fields["caption"] = edit.caption
    if edit.hashtags is not None:
        tags = []
        for t in edit.hashtags:
            t = re.sub(r"[^\w]", "", t, flags=re.UNICODE)
            if t and ("#" + t) not in tags:
                tags.append("#" + t)
        fields["hashtags"] = tags[: settings.max_hashtags]
    if fields:
        jobs.update_clip(job_id, clip_id, **fields)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/clips/{clip_id}/rerender")
def rerender_clip(job_id: str, clip_id: str, edit: ClipEdit):
    _, clip = _clip_or_404(job_id, clip_id)
    if clip["status"] == "rendering":
        raise HTTPException(409, "Already rendering")
    if (clip.get("publish") or {}).get("status") in ("publishing", "published"):
        raise HTTPException(409, "This clip was already sent to Instagram")
    if edit.hook is not None:
        jobs.update_clip(job_id, clip_id, hook=edit.hook.strip())
    jobs.update_clip(job_id, clip_id, status="rendering")
    _job_pool.submit(pipeline.render_one, job_id, clip_id)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/clips/{clip_id}/publish")
def publish(job_id: str, clip_id: str):
    _, clip = _clip_or_404(job_id, clip_id)
    if not settings.instagram_configured:
        raise HTTPException(400, "Instagram isn't connected yet. Add IG_USER_ID and IG_ACCESS_TOKEN to .env.")
    if clip["status"] != "ready":
        raise HTTPException(409, "Clip isn't ready yet")
    if (clip.get("publish") or {}).get("status") in ("publishing", "published"):
        raise HTTPException(409, "Already published or publishing")
    pipeline.start_publish(job_id, clip_id)
    _pub_pool.submit(pipeline.publish_clip, job_id, clip_id)
    return {"ok": True}


@app.get("/media/{job_id}/{clip_id}.{ext}")
def media(job_id: str, clip_id: str, ext: str):
    """Only rendered clips and thumbnails are public - never the source video or transcript."""
    if not (ID_RE.match(job_id) and ID_RE.match(clip_id)) or ext not in ("mp4", "jpg"):
        raise HTTPException(404)
    path = Path(settings.jobs_dir) / job_id / "clips" / f"{clip_id}.{ext}"
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4" if ext == "mp4" else "image/jpeg")
