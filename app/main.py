from __future__ import annotations

import base64
import json
import re
import secrets
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from . import campaigns, downloader, export_project, ig_oauth, instagram, jobs, library, montage, montage_analyze, montage_render, montage_skill, pipeline, publishers, render, storage, studio, style, trends, ugc, ugc_media, ugc_render, upload
from .config import BASE_DIR, settings

app = FastAPI(title="ReelForge", docs_url=None, redoc_url=None)
_job_pool = ThreadPoolExecutor(max_workers=1)  # one heavy job at a time
_pub_pool = ThreadPoolExecutor(max_workers=2)
ID_RE = re.compile(r"^[0-9a-f]{12}$")
HEX_COLOR = re.compile(r"^#?[0-9A-Fa-f]{6}$")


@app.on_event("startup")
def _startup() -> None:
    jobs.load_all()
    library.import_existing()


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
class EditControls(BaseModel):
    reframe: Literal["smart", "fill", "blur"] = "smart"
    tighten: bool = True
    zoom: bool = True
    progress_bar: bool = True
    music: str = Field("", max_length=120)
    silence_gap: float = Field(0.45, ge=0.15, le=2.0)
    captions: bool = True
    caption_color: str = Field("#FFD600", max_length=7)
    caption_size: int = Field(80, ge=40, le=140)
    caption_margin_v: int = Field(430, ge=120, le=900)
    hook_overlay: bool = True
    music_volume: float = Field(0.28, ge=0.0, le=1.0)
    style_prompt: str = Field("", max_length=1000)


class JobRequest(EditControls):
    url: str
    niche: str = Field("", max_length=300)
    num_clips: int = Field(3, ge=1, le=8)
    min_len: int = Field(20, ge=8, le=90)
    max_len: int = Field(60, ge=15, le=180)
    language: str = Field("", max_length=8)
    auto_publish: bool = False
    rights_confirmed: bool = False
    edit_mode: Literal["highlights", "full"] = "highlights"


class SavedEdit(BaseModel):
    caption: str | None = Field(None, max_length=2200)
    hashtags: list[str] | None = None
    title: str | None = Field(None, max_length=160)


class ClipEdit(BaseModel):
    caption: str | None = Field(None, max_length=2200)
    hashtags: list[str] | None = None
    hook: str | None = Field(None, max_length=120)
    reframe: Literal["smart", "fill", "blur"] | None = None
    tighten: bool | None = None
    zoom: bool | None = None
    progress_bar: bool | None = None
    music: str | None = Field(None, max_length=120)
    silence_gap: float | None = Field(None, ge=0.15, le=2.0)
    captions: bool | None = None
    caption_color: str | None = Field(None, max_length=7)
    caption_size: int | None = Field(None, ge=40, le=140)
    caption_margin_v: int | None = Field(None, ge=120, le=900)
    hook_overlay: bool | None = None
    music_volume: float | None = Field(None, ge=0.0, le=1.0)


def _norm_color(value: str) -> str:
    value = (value or "").strip()
    if not HEX_COLOR.match(value):
        return "#FFD600"
    return value if value.startswith("#") else f"#{value}"


def _options_from_request(req: JobRequest) -> dict:
    opts = req.model_dump(exclude={"url", "rights_confirmed"})
    opts["caption_color"] = _norm_color(opts.get("caption_color", "#FFD600"))
    return style.apply_style_overrides(opts, opts.get("style_prompt", ""))


def _form_bool(value: str | bool | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _form_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _form_int(value, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _parse_hashtags(raw: str) -> list[str]:
    tags = []
    for t in (raw or "").replace(",", " ").split():
        t = re.sub(r"[^\w]", "", t, flags=re.UNICODE)
        if t and ("#" + t) not in tags:
            tags.append("#" + t)
    return tags[: settings.max_hashtags]


# ---------------------------------------------------------------- routes
@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/edit/{job_id}/{clip_id}")
def edit_page(job_id: str, clip_id: str):
    _clip_or_404(job_id, clip_id)
    return FileResponse(BASE_DIR / "static" / "edit.html")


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
        "max_upload_mb": settings.max_upload_mb,
        "gateway_upload_mb": settings.gateway_upload_mb,
        "upload_extensions": sorted(upload.ALLOWED_EXTS),
        "sfx": studio.list_sfx(),
        "pexels": bool(settings.pexels_api_key),
        "edit_presets": {k: v["label"] for k, v in studio.PRESETS.items()},
        "publishers": publishers.list_platforms(),
        "ugc_voices": ugc_media.voice_options(),
        "ugc_voice_engine": ugc_media.active_engine(),
        "melt": montage_render.melt_available(),
        "montage_styles": [{"id": s["id"], "label": s.get("label") or s["id"]} for s in montage.load_styles()],
        "ugc_voice_engine_label": ugc_media.engine_label(),
        "gemini_media": bool(settings.gemini_api_key),
    }


@app.get("/api/trends")
def get_trends():
    return {"geo": settings.trends_geo, "trends": trends.get_trends(settings.trends_geo)}


def _safe_music_name(filename: str) -> str:
    name = Path(filename or "").name
    ext = Path(name).suffix.lower()
    if ext not in render.MUSIC_EXTS:
        allowed = ", ".join(sorted(render.MUSIC_EXTS))
        raise HTTPException(400, f"Unsupported music type. Upload one of: {allowed}.")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name).stem).strip("-._") or "track"
    return f"{stem[:80]}{ext}"


def _unique_music_path(filename: str) -> Path:
    folder = Path(settings.music_dir)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / filename
    if not dest.exists():
        return dest
    stem, ext = dest.stem, dest.suffix
    for i in range(2, 1000):
        candidate = folder / f"{stem}-{i}{ext}"
        if not candidate.exists():
            return candidate
    raise HTTPException(400, "Could not find a free filename for that track.")


@app.get("/api/music")
def list_music_tracks():
    return {"tracks": render.list_music()}


@app.get("/api/music/{name}")
def preview_music(name: str):
    path = render.music_file(name)
    if not path:
        raise HTTPException(404, "Track not found")
    return FileResponse(path, media_type=render.MUSIC_TYPES.get(path.suffix.lower(), "application/octet-stream"))


@app.post("/api/music/upload")
async def upload_music(file: UploadFile = File(...)):
    filename = _safe_music_name(file.filename or "track.mp3")
    dest = _unique_music_path(filename)
    max_bytes = 25 * 1024 * 1024
    written = 0
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with tmp.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(413, "Music files must be 25 MB or smaller.")
                out.write(chunk)
        if written == 0:
            raise HTTPException(400, "The uploaded music file is empty.")
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    return {"name": dest.name, "tracks": render.list_music()}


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
    opts = _options_from_request(req)
    opts["edit_mode"] = "highlights"  # YouTube jobs keep the existing highlight-clip flow
    job = jobs.create_job(url, opts, source="youtube")
    _job_pool.submit(pipeline.run_job, job["id"])
    return {"id": job["id"]}


@app.post("/api/jobs/upload")
async def upload_job(
    request: Request,
    file: UploadFile = File(...),
    niche: str = Form(""),
    num_clips: int = Form(3),
    min_len: int = Form(20),
    max_len: int = Form(60),
    reframe: str = Form("smart"),
    language: str = Form(""),
    auto_publish: str = Form("false"),
    rights_confirmed: str = Form("false"),
    tighten: str = Form("true"),
    zoom: str = Form("true"),
    progress_bar: str = Form("true"),
    music: str = Form(""),
    silence_gap: str = Form("0.45"),
    captions: str = Form("true"),
    caption_color: str = Form("#FFD600"),
    caption_size: str = Form("80"),
    caption_margin_v: str = Form("430"),
    hook_overlay: str = Form("true"),
    music_volume: str = Form("0.28"),
    style_prompt: str = Form(""),
    edit_mode: str = Form("highlights"),
    trim_start: str = Form("0"),
    trim_end: str = Form("0"),
    hook: str = Form(""),
    caption: str = Form(""),
    hashtags: str = Form(""),
):
    """Stream a raw video into a new job folder and start the existing pipeline."""
    if not _form_bool(rights_confirmed, False):
        raise HTTPException(400, "Please confirm you own this video or have permission to reuse it.")
    if edit_mode not in ("highlights", "full"):
        raise HTTPException(400, "edit_mode must be 'highlights' or 'full'.")
    if reframe not in ("smart", "fill", "blur"):
        raise HTTPException(400, "reframe must be smart, fill or blur.")
    num_clips = max(1, min(8, _form_int(num_clips, 3)))
    min_len = max(8, min(90, _form_int(min_len, 20)))
    max_len = max(15, min(180, _form_int(max_len, 60)))
    if edit_mode == "highlights" and min_len >= max_len:
        raise HTTPException(400, "Minimum clip length must be smaller than maximum.")

    filename = Path(file.filename or "video.mp4").name
    ext = upload.extension_of(filename)
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            # Multipart overhead is small; reject obviously oversized bodies before reading.
            if int(content_length) > settings.max_upload_bytes + 2 * 1024 * 1024:
                raise HTTPException(
                    413,
                    f"This video is larger than the {settings.max_upload_mb} MB upload limit.",
                )
        except ValueError:
            pass

    opts = {
        "niche": (niche or "")[:300],
        "num_clips": num_clips,
        "min_len": min_len,
        "max_len": max_len,
        "reframe": reframe,
        "language": (language or "")[:8],
        "auto_publish": _form_bool(auto_publish, False),
        "tighten": _form_bool(tighten, True),
        "zoom": _form_bool(zoom, True),
        "progress_bar": _form_bool(progress_bar, True),
        "music": (music or "")[:120],
        "silence_gap": max(0.15, min(2.0, _form_float(silence_gap, 0.45))),
        "captions": _form_bool(captions, True),
        "caption_color": _norm_color(caption_color),
        "caption_size": max(40, min(140, _form_int(caption_size, 80))),
        "caption_margin_v": max(120, min(900, _form_int(caption_margin_v, 430))),
        "hook_overlay": _form_bool(hook_overlay, True),
        "music_volume": max(0.0, min(1.0, _form_float(music_volume, 0.28))),
        "style_prompt": (style_prompt or "")[:1000],
        "edit_mode": edit_mode,
        "trim_start": max(0.0, _form_float(trim_start, 0.0)),
        "trim_end": max(0.0, _form_float(trim_end, 0.0)),
        "hook": (hook or "")[:120],
        "caption": (caption or "")[:2200],
        "hashtags": _parse_hashtags(hashtags),
    }
    opts = style.apply_style_overrides(opts, opts["style_prompt"])

    job = jobs.create_job("", opts, source="upload", filename=filename)
    dest = jobs.job_dir(job["id"]) / f"source{ext}"
    try:
        jobs.update(job["id"], status="running", stage="upload", progress=1, message="Receiving video…")
        written = await upload.stream_to_disk(file, dest, settings.max_upload_bytes)
        jobs.log(job["id"], f"Saved upload {filename} ({written / (1024 * 1024):.1f} MB)")
        info = render.probe(dest)
        if info["duration"] > settings.max_source_minutes * 60:
            raise HTTPException(
                400,
                f"Video is {int(info['duration'] // 60)} min long; the limit is {settings.max_source_minutes} min.",
            )
    except HTTPException as exc:
        jobs.update(job["id"], status="error", error=str(exc.detail), message="Upload failed")
        dest.unlink(missing_ok=True)
        raise
    except Exception as exc:
        jobs.update(job["id"], status="error", error=str(exc)[:800], message="Upload failed")
        dest.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read that video file: {exc}") from exc

    jobs.update(job["id"], status="queued", stage="upload", progress=2, message="Queued")
    _job_pool.submit(pipeline.run_job, job["id"], str(dest))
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


def _saved_or_404(saved_id: str) -> dict:
    if not ID_RE.match(saved_id):
        raise HTTPException(404, "Saved video not found")
    item = library.get(saved_id)
    if not item:
        raise HTTPException(404, "Saved video not found")
    return item


def _apply_clip_text(job_id: str, clip_id: str, edit: ClipEdit) -> None:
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
        saved = library.find_by_clip(job_id, clip_id)
        if saved:
            library.update_text(saved["id"], caption=fields.get("caption"), hashtags=fields.get("hashtags"))


def _merge_edit_options(clip: dict, edit: ClipEdit) -> dict:
    current = dict(clip.get("edit_options") or {})
    mapping = {
        "reframe": edit.reframe,
        "tighten": edit.tighten,
        "zoom": edit.zoom,
        "progress_bar": edit.progress_bar,
        "music": edit.music,
        "silence_gap": edit.silence_gap,
        "captions": edit.captions,
        "caption_color": _norm_color(edit.caption_color) if edit.caption_color is not None else None,
        "caption_size": edit.caption_size,
        "caption_margin_v": edit.caption_margin_v,
        "hook_overlay": edit.hook_overlay,
        "music_volume": edit.music_volume,
    }
    for key, value in mapping.items():
        if value is not None:
            current[key] = value
    return current


@app.patch("/api/jobs/{job_id}/clips/{clip_id}")
def edit_clip(job_id: str, clip_id: str, edit: ClipEdit):
    _clip_or_404(job_id, clip_id)
    _apply_clip_text(job_id, clip_id, edit)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/clips/{clip_id}/rerender")
def rerender_clip(job_id: str, clip_id: str, edit: ClipEdit):
    _, clip = _clip_or_404(job_id, clip_id)
    if clip["status"] == "rendering":
        raise HTTPException(409, "Already rendering")
    if (clip.get("publish") or {}).get("status") in ("publishing", "published"):
        raise HTTPException(409, "This clip was already sent to Instagram")
    _apply_clip_text(job_id, clip_id, edit)
    if edit.hook is not None:
        jobs.update_clip(job_id, clip_id, hook=edit.hook.strip())
    jobs.update_clip(job_id, clip_id, edit_options=_merge_edit_options(clip, edit), status="rendering")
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


@app.get("/api/jobs/{job_id}/clips/{clip_id}/plan")
def get_plan(job_id: str, clip_id: str):
    job, clip = _clip_or_404(job_id, clip_id)
    plan = studio.load_plan(jobs.job_dir(job_id), clip_id, clip.get("hook") or "")
    prev = jobs.job_dir(job_id) / "clips" / f"{clip_id}.prev.mp4"
    return {"plan": plan, "presets": {k: v["label"] for k, v in studio.PRESETS.items()},
            "clip": clip, "job_id": job_id, "has_previous": prev.exists(),
            "music_tracks": render.list_music(), "sfx": studio.list_sfx()}


@app.put("/api/jobs/{job_id}/clips/{clip_id}/plan")
async def put_plan(job_id: str, clip_id: str, request: Request):
    _clip_or_404(job_id, clip_id)
    body = await request.json()
    plan = body.get("plan") if isinstance(body, dict) and "plan" in body else body
    if not isinstance(plan, dict):
        raise HTTPException(400, "Plan must be a JSON object")
    saved = studio.save_plan(jobs.job_dir(job_id), clip_id, plan)
    jobs.update_clip(job_id, clip_id, studio=True)
    return {"plan": saved}


@app.post("/api/jobs/{job_id}/clips/{clip_id}/auto-edit")
def auto_edit(job_id: str, clip_id: str, preset: str = "viral"):
    job, clip = _clip_or_404(job_id, clip_id)
    wd = jobs.job_dir(job_id)
    transcript = json.loads((wd / "transcript.json").read_text(encoding="utf-8"))
    plan = studio.auto_plan(transcript["segments"], clip["start"], clip["end"], clip.get("hook") or "",
                            preset, lambda m: jobs.log(job_id, m))
    saved = studio.save_plan(wd, clip_id, plan)
    jobs.update_clip(job_id, clip_id, studio=True)
    return {"plan": saved}


@app.post("/api/jobs/{job_id}/clips/{clip_id}/studio-render")
def studio_render(job_id: str, clip_id: str):
    _, clip = _clip_or_404(job_id, clip_id)
    if clip["status"] == "rendering":
        raise HTTPException(409, "Already rendering")
    if (clip.get("publish") or {}).get("status") in ("publishing", "published"):
        raise HTTPException(409, "This clip was already sent to Instagram")
    jobs.update_clip(job_id, clip_id, status="rendering")
    _job_pool.submit(pipeline.render_one, job_id, clip_id, None, True)
    return {"ok": True}


@app.get("/api/jobs/{job_id}/clips/{clip_id}/previous.mp4")
def previous_video(job_id: str, clip_id: str):
    _clip_or_404(job_id, clip_id)
    path = jobs.job_dir(job_id) / "clips" / f"{clip_id}.prev.mp4"
    if not path.exists():
        raise HTTPException(404, "No previous render")
    return FileResponse(path, media_type="video/mp4")


async def _save_clip_asset(job_id: str, clip_id: str, file: UploadFile, allowed: set[str], prefix: str) -> str:
    name = Path(file.filename or "asset").name
    ext = Path(name).suffix.lower()
    if ext not in allowed:
        raise HTTPException(400, "Unsupported file type")
    folder = jobs.job_dir(job_id) / prefix
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{clip_id}{ext}"
    written = 0
    with dest.open("wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > 40 * 1024 * 1024:
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "File is too large")
            out.write(chunk)
    await file.close()
    if written == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "Empty file")
    return str(dest)


@app.post("/api/jobs/{job_id}/clips/{clip_id}/broll")
async def upload_broll(job_id: str, clip_id: str, file: UploadFile = File(...), at: float = Form(0),
                       duration: float = Form(1.5), mode: str = Form("full"), keyword: str = Form("")):
    _clip_or_404(job_id, clip_id)
    path = await _save_clip_asset(job_id, clip_id, file, studio.BROLL_EXTS, "broll")
    plan = studio.load_plan(jobs.job_dir(job_id), clip_id)
    items = list(plan.get("broll") or [])
    items.append({"at": at, "duration": duration, "mode": mode if mode in ("full", "pip") else "full",
                  "keyword": keyword, "file": path, "source": "upload"})
    plan["broll"] = items
    studio.save_plan(jobs.job_dir(job_id), clip_id, plan)
    return {"plan": plan, "file": path}


@app.post("/api/jobs/{job_id}/clips/{clip_id}/logo")
async def upload_logo(job_id: str, clip_id: str, file: UploadFile = File(...)):
    _clip_or_404(job_id, clip_id)
    path = await _save_clip_asset(job_id, clip_id, file, studio.LOGO_EXTS, "brand")
    plan = studio.load_plan(jobs.job_dir(job_id), clip_id)
    plan["logo"] = path
    studio.save_plan(jobs.job_dir(job_id), clip_id, plan)
    return {"plan": plan, "file": path}


@app.get("/api/sfx")
def list_sfx():
    return {"sfx": studio.list_sfx()}


@app.get("/api/sfx/{name}")
def preview_sfx(name: str):
    path = studio.sfx_path(name)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="audio/wav")


@app.get("/api/editables")
def list_editables():
    return {"clips": library.list_editables()}


@app.get("/api/publishers")
def list_publishers():
    return {"platforms": publishers.list_platforms()}


@app.get("/api/saved")
def list_saved(source: str = "", q: str = ""):
    return {"videos": library.list_videos(source=source, query=q), "platforms": publishers.list_platforms()}


@app.get("/api/saved/{saved_id}")
def get_saved(saved_id: str):
    return _saved_or_404(saved_id)


@app.get("/api/saved/{saved_id}/project")
def download_saved_project(saved_id: str, format: str = "zip"):
    item = _saved_or_404(saved_id)
    video = library.video_path(saved_id)
    if not video.is_file():
        raise HTTPException(404, "Saved video file is missing")
    folder = library.saved_dir() / f"{saved_id}-project"
    folder.mkdir(parents=True, exist_ok=True)
    duration = float(item.get("duration") or 1)
    title = item.get("title") or "ReelForge"
    export_project.write_fcpxml(video, folder / "project.fcpxml", duration, title)
    export_project.write_otio(video, folder / "project.otio", duration, title)
    if format == "fcpxml":
        return FileResponse(folder / "project.fcpxml", filename=f"reel-{saved_id}.fcpxml")
    if format == "otio":
        return FileResponse(folder / "project.otio", filename=f"reel-{saved_id}.otio")
    zipped = export_project.write_zip(video, folder / "project.zip", {
        "project.fcpxml": folder / "project.fcpxml",
        "project.otio": folder / "project.otio",
    })
    return FileResponse(zipped, filename=f"reel-{saved_id}-project.zip", media_type="application/zip")


@app.patch("/api/saved/{saved_id}")
def edit_saved(saved_id: str, edit: SavedEdit):
    _saved_or_404(saved_id)
    tags = None
    if edit.hashtags is not None:
        tags = []
        for t in edit.hashtags:
            t = re.sub(r"[^\w]", "", t, flags=re.UNICODE)
            if t and ("#" + t) not in tags:
                tags.append("#" + t)
        tags = tags[: settings.max_hashtags]
    return library.update_text(saved_id, caption=edit.caption, hashtags=tags, title=edit.title)


@app.delete("/api/saved/{saved_id}")
def delete_saved(saved_id: str):
    _saved_or_404(saved_id)
    freed = library.delete(saved_id)
    return {"ok": True, "freed_bytes": freed, "freed": storage.human(freed), "storage": storage.usage()}


@app.post("/api/saved/bulk-delete")
async def bulk_delete_saved(request: Request):
    body = await request.json()
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, "Select at least one saved video.")
    freed = 0
    for saved_id in ids:
        if ID_RE.match(str(saved_id)) and library.get(str(saved_id)):
            freed += library.delete(str(saved_id))
    return {"ok": True, "freed_bytes": freed, "freed": storage.human(freed), "storage": storage.usage()}


@app.get("/api/storage")
def storage_usage():
    return storage.usage()


def _clip_files(job_id: str, clip_id: str) -> int:
    folder = settings.jobs_dir / job_id / "clips"
    freed = 0
    for name in (f"{clip_id}.mp4", f"{clip_id}.prev.mp4", f"{clip_id}.jpg", f"{clip_id}.plan.json", f"{clip_id}.ass"):
        freed += storage.remove_file(folder / name)
    return freed


@app.delete("/api/jobs/{job_id}/clips/{clip_id}")
def delete_clip(job_id: str, clip_id: str, delete_saved: bool = True):
    job, clip = _clip_or_404(job_id, clip_id)
    if jobs.busy(job) or clip.get("status") == "rendering":
        raise HTTPException(409, "This job is still processing. Wait for it to finish before deleting.")
    freed = _clip_files(job_id, clip_id)
    jobs.drop_clip(job_id, clip_id)
    saved = library.find_by_clip(job_id, clip_id)
    if delete_saved and saved:
        freed += library.delete(saved["id"])
    return {"ok": True, "freed_bytes": freed, "freed": storage.human(freed), "storage": storage.usage()}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str, delete_saved: bool = True):
    job = jobs.get_job(job_id) if ID_RE.match(job_id) else None
    if not job:
        raise HTTPException(404, "Job not found")
    if jobs.busy(job):
        raise HTTPException(409, "This job is still processing. Wait for it to finish before deleting.")
    freed = 0
    if delete_saved:
        freed += library.delete_for_job(job_id)
    jobs.drop_job(job_id)
    freed += storage.remove_tree(settings.jobs_dir / job_id)
    return {"ok": True, "freed_bytes": freed, "freed": storage.human(freed), "storage": storage.usage()}


@app.get("/api/instagram/status")
def instagram_status():
    ig_oauth.refresh_if_needed()
    status = ig_oauth.public_status()
    status["ready"] = settings.instagram_configured
    return status


@app.get("/api/instagram/connect")
def instagram_connect():
    if not ig_oauth.app_configured():
        status = ig_oauth.public_status()
        return {"ok": False, "setup_steps": status["setup_steps"], "redirect_uri": status["redirect_uri"]}
    return {"ok": True, "url": ig_oauth.authorize_url()}


@app.get("/api/instagram/callback")
def instagram_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return Response(f"Instagram login was cancelled: {error}", status_code=400)
    try:
        ig_oauth.finish(code, state)
    except Exception as exc:
        return Response(str(exc), status_code=400)
    return Response("<!doctype html><meta charset=utf-8><title>Instagram connected</title>"
                    "<body style='font-family:sans-serif;background:#0a0a0f;color:#f3f3f8;padding:40px'>"
                    "<h1>Instagram connected</h1><p><a href='/#/post' style='color:#ffb347'>Back to Post Content</a></p>",
                    media_type="text/html")


@app.post("/api/instagram/disconnect")
def instagram_disconnect():
    ig_oauth.disconnect()
    return ig_oauth.public_status()


@app.post("/api/saved/{saved_id}/publish")
def publish_saved(saved_id: str, platform: str = "instagram", thumb_offset_ms: int = 1500):
    item = _saved_or_404(saved_id)
    spec = publishers.get_platform(platform)
    if not spec:
        raise HTTPException(400, "Unknown platform")
    if not spec["enabled"]:
        raise HTTPException(400, f"{spec['label']} posting is coming soon.")
    if platform != "instagram":
        raise HTTPException(400, "Only Instagram posting is available.")
    if not settings.instagram_configured:
        raise HTTPException(400, "Connect Instagram first, or add a manual token in Advanced.")
    last = library.latest_post(item, "instagram")
    if last.get("status") in ("publishing", "published"):
        raise HTTPException(409, "Already published or publishing")
    if not library.video_path(saved_id).is_file():
        raise HTTPException(404, "Saved video file is missing")
    pipeline.start_saved_publish(saved_id)
    _pub_pool.submit(pipeline.publish_saved, saved_id, thumb_offset_ms)
    return {"ok": True}


@app.get("/media/saved/{saved_id}.{ext}")
def saved_media(saved_id: str, ext: str):
    """Library copies of finished renders. Source videos stay private."""
    if not ID_RE.match(saved_id) or ext not in ("mp4", "jpg"):
        raise HTTPException(404)
    path = library.video_path(saved_id) if ext == "mp4" else library.thumb_path(saved_id)
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4" if ext == "mp4" else "image/jpeg")


def _ugc_or_404(project_id: str) -> dict:
    if not ID_RE.match(project_id):
        raise HTTPException(404, "UGC project not found")
    project = ugc.get(project_id)
    if not project:
        raise HTTPException(404, "UGC project not found")
    return project


async def _save_ugc_upload(project_id: str, file: UploadFile, allowed: set[str], dest_name: str, limit_mb: int = 80) -> Path:
    name = Path(file.filename or "upload").name
    ext = Path(name).suffix.lower()
    if ext not in allowed:
        raise HTTPException(400, "Unsupported file type")
    dest = ugc.project_dir(project_id) / dest_name
    dest = dest.with_suffix(ext)
    written = 0
    with dest.open("wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > limit_mb * 1024 * 1024:
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "File is too large")
            out.write(chunk)
    await file.close()
    if written == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "Empty file")
    return dest


@app.get("/api/ugc")
def list_ugc():
    return {"projects": ugc.list_projects(), "voices": ugc_media.voice_options()}


@app.post("/api/ugc")
async def create_ugc(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Brief must be a JSON object")
    return ugc.create(body)


@app.get("/api/ugc/{project_id}")
def get_ugc(project_id: str):
    return _ugc_or_404(project_id)


@app.patch("/api/ugc/{project_id}")
async def patch_ugc(project_id: str, request: Request):
    project = _ugc_or_404(project_id)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Update must be a JSON object")
    fields = {}
    if "brief" in body:
        fields["brief"] = ugc.normalize_brief(body.get("brief") or {})
        fields["title"] = fields["brief"].get("product") or project.get("title") or "Untitled ad"
    if "voice" in body and isinstance(body["voice"], dict):
        voice = dict(project.get("voice") or {})
        voice.update({k: body["voice"][k] for k in ("mode", "voice", "speed") if k in body["voice"]})
        fields["voice"] = voice
    if "music" in body:
        fields["music"] = str(body.get("music") or "")
    if "cta_card" in body:
        fields["cta_card"] = bool(body.get("cta_card"))
    if "aspects" in body and isinstance(body["aspects"], list):
        fields["aspects"] = [a for a in body["aspects"] if a in ugc_render.ASPECTS] or ["9:16"]
    if "scenes" in body:
        try:
            return ugc.save_scenes(project_id, body.get("scenes") or [])
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    return ugc.update(project_id, **fields) if fields else project


@app.delete("/api/ugc/{project_id}")
def delete_ugc(project_id: str):
    _ugc_or_404(project_id)
    ugc.delete_project(project_id)
    return {"ok": True}


@app.post("/api/ugc/{project_id}/script")
def ugc_script(project_id: str):
    _ugc_or_404(project_id)
    return ugc.generate_script(project_id)


@app.post("/api/ugc/{project_id}/tighten")
def ugc_tighten(project_id: str):
    _ugc_or_404(project_id)
    return ugc.tighten_scenes(project_id)


@app.post("/api/ugc/{project_id}/images")
def ugc_missing_images(project_id: str):
    project = _ugc_or_404(project_id)
    scenes = project.get("scenes") or []
    for scene in scenes:
        if scene.get("asset") and Path(scene["asset"]).is_file():
            continue
        dest = ugc.project_dir(project_id) / "assets" / f"{scene['id']}.jpg"
        made = ugc_media.generate_scene_image(scene.get("visual") or scene.get("line") or "", dest,
                                              scene.get("on_screen") or scene.get("line") or "")
        scene["asset"] = made["path"]
        scene["asset_kind"] = "image"
        scene["image_source"] = made["source"]
    return ugc.update(project_id, scenes=scenes, message="Missing scene visuals are ready.")


@app.post("/api/ugc/{project_id}/scenes/{scene_id}/regenerate")
def ugc_regen_scene(project_id: str, scene_id: str):
    _ugc_or_404(project_id)
    try:
        return ugc.regenerate_scene(project_id, scene_id)
    except KeyError:
        raise HTTPException(404, "Scene not found")


@app.post("/api/ugc/{project_id}/scenes/{scene_id}/asset")
async def ugc_scene_asset(project_id: str, scene_id: str, file: UploadFile = File(...)):
    project = _ugc_or_404(project_id)
    scene = next((s for s in project.get("scenes") or [] if s["id"] == scene_id), None)
    if not scene:
        raise HTTPException(404, "Scene not found")
    dest = await _save_ugc_upload(project_id, file, ugc.IMAGE_EXTS | ugc.VIDEO_EXTS, f"assets/{scene_id}")
    kind = "video" if dest.suffix.lower() in ugc.VIDEO_EXTS else "image"
    scenes = project["scenes"]
    for item in scenes:
        if item["id"] == scene_id:
            item["asset"] = str(dest)
            item["asset_kind"] = kind
    return ugc.update(project_id, scenes=scenes)


@app.post("/api/ugc/{project_id}/scenes/{scene_id}/image")
def ugc_scene_image(project_id: str, scene_id: str):
    project = _ugc_or_404(project_id)
    scene = next((s for s in project.get("scenes") or [] if s["id"] == scene_id), None)
    if not scene:
        raise HTTPException(404, "Scene not found")
    dest = ugc.project_dir(project_id) / "assets" / f"{scene_id}.jpg"
    made = ugc_media.generate_scene_image(scene.get("visual") or scene.get("line") or "", dest,
                                          scene.get("on_screen") or scene.get("line") or "")
    for item in project["scenes"]:
        if item["id"] == scene_id:
            item["asset"] = made["path"]
            item["asset_kind"] = "image"
            item["image_source"] = made["source"]
    return ugc.update(project_id, scenes=project["scenes"])


@app.get("/api/ugc/{project_id}/scenes/{scene_id}/asset")
def ugc_scene_asset_file(project_id: str, scene_id: str):
    project = _ugc_or_404(project_id)
    scene = next((s for s in project.get("scenes") or [] if s["id"] == scene_id), None)
    path = Path((scene or {}).get("asset") or "")
    if not scene or not path.is_file():
        raise HTTPException(404, "No visual for this scene")
    media = "video/mp4" if path.suffix.lower() in ugc.VIDEO_EXTS else "image/jpeg"
    if path.suffix.lower() == ".png":
        media = "image/png"
    elif path.suffix.lower() == ".webp":
        media = "image/webp"
    return FileResponse(path, media_type=media)


@app.post("/api/ugc/{project_id}/voice")
async def ugc_voice_upload(project_id: str, file: UploadFile = File(...)):
    project = _ugc_or_404(project_id)
    dest = await _save_ugc_upload(project_id, file, ugc.AUDIO_EXTS, "voiceover", limit_mb=40)
    voice = dict(project.get("voice") or {})
    voice["mode"] = "upload"
    voice["file"] = str(dest)
    return ugc.update(project_id, voice=voice)


@app.post("/api/ugc/{project_id}/logo")
async def ugc_logo(project_id: str, file: UploadFile = File(...)):
    _ugc_or_404(project_id)
    dest = await _save_ugc_upload(project_id, file, ugc.IMAGE_EXTS, "logo", limit_mb=8)
    return ugc.update(project_id, logo=str(dest))


@app.post("/api/ugc/{project_id}/render")
def ugc_render_start(project_id: str):
    project = _ugc_or_404(project_id)
    if project.get("status") == "rendering":
        raise HTTPException(409, "Already rendering")
    if not project.get("scenes"):
        raise HTTPException(400, "Generate a script first")
    ugc.update(project_id, status="rendering", message="Queued", error="")

    def _run():
        try:
            ugc_render.assemble(project_id)
        except Exception as exc:
            ugc.update(project_id, status="error", error=str(exc)[-500:], message="Render failed")

    _job_pool.submit(_run)
    return {"ok": True}


@app.get("/api/ugc/{project_id}/ad.{ext}")
def ugc_ad_file(project_id: str, ext: str, aspect: str = "9:16"):
    project = _ugc_or_404(project_id)
    if ext not in ("mp4", "jpg") or aspect not in ugc_render.ASPECTS:
        raise HTTPException(404)
    path = ugc.project_dir(project_id) / f"ad-{aspect.replace(':', 'x')}.{ext}"
    if not path.is_file():
        raise HTTPException(404, "Ad is not rendered yet")
    return FileResponse(path, media_type="video/mp4" if ext == "mp4" else "image/jpeg")


def _montage_or_404(project_id: str) -> dict:
    if not ID_RE.match(project_id):
        raise HTTPException(404, "Transition reel not found")
    project = montage.get(project_id)
    if not project:
        raise HTTPException(404, "Transition reel not found")
    return project


@app.get("/api/montage")
def list_montage():
    return {"projects": montage.list_projects(), "styles": montage.load_styles(), "melt": montage_render.melt_available()}


@app.post("/api/montage")
async def create_montage(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        body = {}
    return montage.create(str(body.get("title") or ""))


@app.get("/api/montage/{project_id}")
def get_montage(project_id: str):
    return _montage_or_404(project_id)


@app.patch("/api/montage/{project_id}")
async def patch_montage(project_id: str, request: Request):
    project = _montage_or_404(project_id)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Update must be a JSON object")
    fields = {}
    if "title" in body:
        fields["title"] = str(body.get("title") or "Transition reel")[:120]
    if "vibe" in body:
        fields["vibe"] = str(body.get("vibe") or "clean-luxury")[:40]
    if "length" in body:
        length = int(body.get("length") or 0)
        fields["length"] = length if length in montage.LENGTHS else 15
    if "aspect" in body and body.get("aspect") in montage.ASPECTS:
        fields["aspect"] = body["aspect"]
    if "wizard" in body:
        fields["wizard"] = str(body.get("wizard") or "reference")[:20]
    if "smooth_slowmo" in body:
        fields["smooth_slowmo"] = bool(body.get("smooth_slowmo"))
    if "beat_swap" in body:
        fields["beat_swap"] = bool(body.get("beat_swap"))
    if "clips" in body and isinstance(body["clips"], list):
        return montage.save_clips(project_id, body["clips"])
    if "reference" in body and isinstance(body["reference"], dict):
        ref = dict(project.get("reference") or {})
        if "use_audio" in body["reference"]:
            ref["use_audio"] = bool(body["reference"]["use_audio"])
        fields["reference"] = ref
    if "song_track" in body:
        track = montage.bundled_song(str(body.get("song_track") or ""))
        if not track:
            raise HTTPException(400, "Unknown music track")
        return montage.set_song(project_id, track, track.name, "bundled")
    return montage.update(project_id, **fields) if fields else project


@app.delete("/api/montage/{project_id}")
def delete_montage(project_id: str):
    _montage_or_404(project_id)
    montage.delete_project(project_id)
    return {"ok": True}


@app.delete("/api/montage/{project_id}/clips/{clip_id}")
def montage_clip_delete(project_id: str, clip_id: str):
    _montage_or_404(project_id)
    try:
        return montage.remove_clip(project_id, clip_id)
    except KeyError:
        raise HTTPException(404, "Clip not found")


@app.post("/api/montage/{project_id}/clips")
async def montage_clip_upload(project_id: str, file: UploadFile = File(...)):
    _montage_or_404(project_id)
    name = Path(file.filename or "clip").name
    ext = Path(name).suffix.lower()
    if ext not in upload.ALLOWED_EXTS | montage.IMAGE_EXTS:
        raise HTTPException(400, "Upload a video or a jpg, png, or webp photo.")
    dest = montage.project_dir(project_id) / "upload" / f"{jobs.new_id()}{ext}"
    await upload.stream_to_disk(file, dest, settings.max_upload_mb * 1024 * 1024)
    try:
        return montage.add_clip(project_id, dest, name)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/montage/{project_id}/song")
async def montage_song_upload(project_id: str, file: UploadFile = File(...)):
    _montage_or_404(project_id)
    name = Path(file.filename or "song.mp3").name
    ext = Path(name).suffix.lower()
    if ext not in render.MUSIC_EXTS:
        raise HTTPException(400, "Upload an mp3, wav, m4a, aac, or ogg song.")
    dest = montage.project_dir(project_id) / f"upload-song{ext}"
    await upload.stream_to_disk(file, dest, 40 * 1024 * 1024)
    return montage.set_song(project_id, dest, name, "upload")


@app.post("/api/montage/{project_id}/reference")
async def montage_reference_upload(project_id: str, file: UploadFile = File(...)):
    _montage_or_404(project_id)
    ext = upload.extension_of(file.filename or "")
    dest = montage.project_dir(project_id) / "upload" / f"reference{ext}"
    await upload.stream_to_disk(file, dest, settings.max_upload_mb * 1024 * 1024)
    return montage.set_reference(project_id, dest)


@app.post("/api/montage/{project_id}/reference-url")
async def montage_reference_url(project_id: str, request: Request):
    _montage_or_404(project_id)
    body = await request.json()
    url = str((body or {}).get("url") or "").strip()
    host = ""
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        host = ""
    allowed = downloader.ALLOWED_HOSTS | {"instagram.com", "www.instagram.com", "m.instagram.com"}
    if not url.startswith("http") or host not in allowed:
        raise HTTPException(400, "Use a YouTube or Instagram URL for the reference reel.")
    folder = montage.project_dir(project_id) / "reference-dl"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        _meta, path = downloader.download(url, folder, None)
    except Exception as exc:
        raise HTTPException(400, f"Could not fetch that reference: {exc}")
    return montage.set_reference(project_id, Path(path), url)


@app.get("/api/reel-skills")
def list_reel_skills():
    return {"skills": montage_skill.list_skills()}


@app.post("/api/reel-skills")
async def save_reel_skill(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Skill must be a JSON object")
    skill = body.get("skill") if isinstance(body.get("skill"), dict) else body
    if body.get("project_id"):
        project = _montage_or_404(str(body["project_id"]))
        skill = dict(project.get("skill") or {})
        skill["name"] = str(body.get("name") or skill.get("name") or "Reel skill")
    if not skill.get("slots"):
        raise HTTPException(400, "Analyze a reference before saving a skill")
    saved = montage_skill.save_skill(skill)
    if body.get("project_id"):
        montage.update(str(body["project_id"]), skill=saved, skill_saved=True, wizard="clips", message="Skill saved")
    return saved


@app.get("/api/reel-skills/{skill_id}")
def get_reel_skill(skill_id: str):
    skill = montage_skill.get_skill(skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    return skill


@app.patch("/api/reel-skills/{skill_id}")
async def patch_reel_skill(skill_id: str, request: Request):
    skill = montage_skill.get_skill(skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Skill update must be a JSON object")
    if "name" in body:
        skill["name"] = str(body.get("name") or skill["name"])[:80]
    if "slots" in body and isinstance(body["slots"], list):
        skill["slots"] = body["slots"]
    return montage_skill.save_skill(skill)


@app.delete("/api/reel-skills/{skill_id}")
def delete_reel_skill(skill_id: str):
    if not montage_skill.get_skill(skill_id):
        raise HTTPException(404, "Skill not found")
    montage_skill.delete_skill(skill_id)
    return {"ok": True}


@app.post("/api/montage/{project_id}/skill/{skill_id}")
def apply_reel_skill(project_id: str, skill_id: str):
    _montage_or_404(project_id)
    skill = montage_skill.get_skill(skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    return montage.update(project_id, skill=skill, shot_list=montage_skill.shot_list(skill),
                          length=skill.get("length"), status="analyzed", skill_saved=True, wizard="clips",
                          message="Skill loaded")


@app.post("/api/montage/{project_id}/arrange")
def montage_arrange(project_id: str):
    _montage_or_404(project_id)
    try:
        return montage.arrange_clips(project_id)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/montage/{project_id}/analyze")
def montage_analyze_route(project_id: str):
    _montage_or_404(project_id)
    try:
        montage.update(project_id, cancel=False, progress={"stage": "starting", "percent": 1, "message": "Starting analysis", "started": __import__("time").time(), "elapsed": 0, "eta": 0, "error": "", "log": []})
        return montage.analyze(project_id)
    except Exception as exc:
        montage.fail_progress(project_id, str(exc))
        raise HTTPException(400, str(exc))


@app.post("/api/montage/{project_id}/slots")
async def montage_slot_edit(project_id: str, request: Request):
    _montage_or_404(project_id)
    body = await request.json()
    try:
        return montage.edit_skill_slots(project_id, str(body.get("action") or ""), int(body.get("index") or 0),
                                        body.get("at"), body.get("duration"))
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/montage/{project_id}/generate")
def montage_generate(project_id: str):
    project = _montage_or_404(project_id)
    if project.get("status") in ("rendering", "generating"):
        raise HTTPException(409, "Already working")
    montage.update(project_id, status="generating", cancel=False, error="",
                   progress={"stage": "starting", "percent": 1, "message": "Starting", "started": __import__("time").time(), "elapsed": 0, "eta": 0, "error": "", "log": []})

    def _run():
        try:
            current = montage.get(project_id) or {}
            if (current.get("skill") or {}).get("slots"):
                if not current.get("skill_saved"):
                    raise RuntimeError("Save the skill before generating.")
                montage.arrange_clips(project_id)
            else:
                montage.plan_timeline(project_id)
            if (montage.get(project_id) or {}).get("cancel"):
                montage.update(project_id, status="cancelled", message="Cancelled")
                return
            montage.set_progress(project_id, "rendering", 75, "Rendering", "rendering")
            montage_render.assemble(project_id)
            montage.set_progress(project_id, "saving", 100, "Saved to Saved Videos", "ready")
        except Exception as exc:
            montage.fail_progress(project_id, str(exc)[-500:])

    _job_pool.submit(_run)
    return {"ok": True}


@app.post("/api/montage/{project_id}/cancel")
def montage_cancel(project_id: str):
    _montage_or_404(project_id)
    return montage.update(project_id, cancel=True, message="Cancelling…")


@app.post("/api/montage/{project_id}/plan")
def montage_plan(project_id: str):
    _montage_or_404(project_id)
    try:
        project = montage.get(project_id) or {}
        has_reference = Path((project.get("reference") or {}).get("file") or "").is_file()
        if has_reference and not (project.get("skill") or {}).get("slots"):
            montage.analyze(project_id)
        return montage.plan_timeline(project_id)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.patch("/api/montage/{project_id}/timeline/{slot_id}")
async def montage_slot(project_id: str, slot_id: str, request: Request):
    _montage_or_404(project_id)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Slot update must be a JSON object")
    return montage.edit_slot(project_id, slot_id, body)


@app.post("/api/montage/{project_id}/render")
def montage_render_start(project_id: str):
    project = _montage_or_404(project_id)
    if project.get("status") == "rendering":
        raise HTTPException(409, "Already rendering")
    montage.update(project_id, status="rendering", message="Rendering transition reel", error="")

    def _run():
        try:
            montage_render.assemble(project_id)
        except Exception as exc:
            montage.update(project_id, status="error", error=str(exc)[-500:], message="Render failed")

    _job_pool.submit(_run)
    return {"ok": True}


@app.get("/api/montage/{project_id}/reel.mp4")
def montage_reel(project_id: str, previous: int = 0):
    project = _montage_or_404(project_id)
    path = montage.project_dir(project_id) / ("reel-previous.mp4" if previous else "reel.mp4")
    if not path.is_file():
        raise HTTPException(404, "Reel is not rendered yet")
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/montage/{project_id}/project.{ext}")
def montage_project_file(project_id: str, ext: str):
    _montage_or_404(project_id)
    if ext not in ("mlt", "kdenlive"):
        raise HTTPException(404)
    path = montage.project_dir(project_id) / f"project.{ext}"
    if not path.is_file():
        project = montage.get(project_id)
        from . import montage_mlt
        mlt = montage.project_dir(project_id) / "project.mlt"
        montage_mlt.build_mlt(project, mlt)
        montage_mlt.build_kdenlive(project, mlt, montage.project_dir(project_id) / "project.kdenlive")
    if not path.is_file():
        raise HTTPException(404, "Project file is not ready")
    return FileResponse(path, media_type="application/xml", filename=f"transition-reel.{ext}")


@app.get("/api/montage/{project_id}/clips/{clip_id}/thumb")
def montage_thumb(project_id: str, clip_id: str):
    project = _montage_or_404(project_id)
    clip = next((c for c in project.get("clips") or [] if c["id"] == clip_id), None)
    path = Path((clip or {}).get("thumb") or "")
    if not clip or not path.is_file():
        raise HTTPException(404, "No thumbnail")
    return FileResponse(path, media_type="image/jpeg")


def _campaign_or_404(campaign_id: str) -> dict:
    if not ID_RE.match(campaign_id):
        raise HTTPException(404, "Campaign not found")
    item = campaigns.get(campaign_id)
    if not item:
        raise HTTPException(404, "Campaign not found")
    return item


@app.get("/api/campaigns")
def list_campaigns(archived: bool = False):
    return {"campaigns": campaigns.list_campaigns(include_archived=archived)}


@app.post("/api/campaigns")
async def create_campaign(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Campaign must be a JSON object")
    if not str(body.get("name") or "").strip():
        raise HTTPException(400, "Give the campaign a name.")
    return campaigns.create(body)


@app.get("/api/campaigns/{campaign_id}")
def get_campaign(campaign_id: str):
    return _campaign_or_404(campaign_id)


@app.patch("/api/campaigns/{campaign_id}")
async def patch_campaign(campaign_id: str, request: Request):
    _campaign_or_404(campaign_id)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Update must be a JSON object")
    if "archived" in body and len(body) == 1:
        return campaigns.update(campaign_id, archived=bool(body["archived"]))
    return campaigns.save_brief(campaign_id, body)


@app.delete("/api/campaigns/{campaign_id}")
def delete_campaign(campaign_id: str):
    _campaign_or_404(campaign_id)
    campaigns.delete(campaign_id)
    return {"ok": True}


@app.post("/api/campaigns/{campaign_id}/generate")
def generate_campaign(campaign_id: str):
    _campaign_or_404(campaign_id)
    return campaigns.generate(campaign_id)


@app.patch("/api/campaigns/{campaign_id}/posts/{post_id}")
async def patch_campaign_post(campaign_id: str, post_id: str, request: Request):
    _campaign_or_404(campaign_id)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Update must be a JSON object")
    try:
        return campaigns.update_post(campaign_id, post_id, body)
    except KeyError:
        raise HTTPException(404, "Post not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/campaigns/{campaign_id}/posts/{post_id}/regenerate")
def regenerate_campaign_post(campaign_id: str, post_id: str):
    _campaign_or_404(campaign_id)
    try:
        return campaigns.regenerate_post(campaign_id, post_id)
    except KeyError:
        raise HTTPException(404, "Post not found")


@app.post("/api/campaigns/{campaign_id}/posts/{post_id}/duplicate")
def duplicate_campaign_post(campaign_id: str, post_id: str):
    _campaign_or_404(campaign_id)
    try:
        return campaigns.duplicate_post(campaign_id, post_id)
    except KeyError:
        raise HTTPException(404, "Post not found")


@app.delete("/api/campaigns/{campaign_id}/posts/{post_id}")
def delete_campaign_post(campaign_id: str, post_id: str):
    _campaign_or_404(campaign_id)
    try:
        return campaigns.delete_post(campaign_id, post_id)
    except KeyError:
        raise HTTPException(404, "Post not found")


@app.post("/api/campaigns/{campaign_id}/posts/{post_id}/attach")
async def attach_campaign_post(campaign_id: str, post_id: str, request: Request):
    _campaign_or_404(campaign_id)
    body = await request.json()
    saved_id = str((body or {}).get("saved_id") or "")
    try:
        return campaigns.attach_saved(campaign_id, post_id, saved_id)
    except KeyError:
        raise HTTPException(404, "Post or saved video not found")


@app.post("/api/campaigns/{campaign_id}/posts/{post_id}/ugc")
def campaign_post_ugc(campaign_id: str, post_id: str):
    _campaign_or_404(campaign_id)
    try:
        return campaigns.handoff_ugc(campaign_id, post_id)
    except KeyError:
        raise HTTPException(404, "Post not found")


@app.get("/api/campaigns/{campaign_id}/export.csv")
def export_campaign_csv(campaign_id: str):
    _campaign_or_404(campaign_id)
    body = campaigns.export_csv(campaign_id)
    return Response(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="campaign-{campaign_id}.csv"'})


@app.get("/api/campaigns/{campaign_id}/export.md")
def export_campaign_md(campaign_id: str):
    _campaign_or_404(campaign_id)
    body = campaigns.export_markdown(campaign_id)
    return Response(body, media_type="text/markdown", headers={"Content-Disposition": f'attachment; filename="campaign-{campaign_id}.md"'})


@app.get("/media/{job_id}/{clip_id}.{ext}")
def media(job_id: str, clip_id: str, ext: str):
    """Only rendered clips and thumbnails are public - never the source video or transcript."""
    if not (ID_RE.match(job_id) and ID_RE.match(clip_id)) or ext not in ("mp4", "jpg"):
        raise HTTPException(404)
    path = Path(settings.jobs_dir) / job_id / "clips" / f"{clip_id}.{ext}"
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4" if ext == "mp4" else "image/jpeg")
