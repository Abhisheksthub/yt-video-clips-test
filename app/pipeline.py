"""Orchestrates: download/upload -> transcribe -> trend research -> clip selection -> render -> (publish)."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from . import broll, clipper, downloader, editor, instagram, jobs, library, render, studio, style, transcribe, trends, upload
from .config import settings

logger = logging.getLogger("reelforge")


def _stage(job_id: str, stage: str, pct: int, msg: str) -> None:
    jobs.update(job_id, stage=stage, progress=pct, message=msg)
    jobs.log(job_id, msg)


def _ticker(job_id: str, lo: int, hi: int):
    state = {"last": -1}

    def tick(frac: float, msg: str = "") -> None:
        pct = int(lo + (hi - lo) * max(0.0, min(frac, 1.0)))
        if pct != state["last"]:
            state["last"] = pct
            jobs.update(job_id, progress=pct, **({"message": msg} if msg else {}))

    return tick


def run_job(job_id: str, source_path: str | None = None) -> None:
    try:
        _run(job_id, source_path)
    except Exception as exc:
        logger.exception("Job %s failed", job_id)
        err = downloader.strip_ansi(str(exc))
        jobs.log(job_id, f"ERROR: {err}")
        jobs.update(job_id, status="error", error=err[:800], message="Failed")


def _trim_window(opts: dict, duration: float) -> tuple[float, float]:
    start = max(0.0, float(opts.get("trim_start") or 0))
    raw_end = opts.get("trim_end")
    end = float(raw_end) if raw_end not in (None, "", 0, 0.0) else duration
    end = min(max(end, 0.0), duration)
    start = min(start, duration)
    if end - start < 3:
        raise RuntimeError("The trimmed video is shorter than 3 seconds. Widen the trim range.")
    return round(start, 3), round(end, 3)


def _clip_edit_options(opts: dict) -> dict:
    keys = (
        "tighten", "zoom", "progress_bar", "music", "silence_gap", "reframe",
        "captions", "caption_color", "caption_size", "caption_margin_v",
        "hook_overlay", "music_volume",
    )
    return {k: opts[k] for k in keys if k in opts}


def _run(job_id: str, source_path: str | None) -> None:
    job = jobs.get_job(job_id)
    opts = style.apply_style_overrides(job["options"], job["options"].get("style_prompt", ""))
    if opts != job["options"]:
        jobs.update(job_id, options=opts)
        jobs.log(job_id, "Applied clear requests from the edit / style instructions.")
    wd = jobs.job_dir(job_id)
    jobs.update(job_id, status="running")

    # 1. download or use the uploaded file --------------------------------
    uploaded = job.get("source") == "upload" or bool(source_path)
    if uploaded:
        _stage(job_id, "upload", 2, "Preparing uploaded video…")
        src = Path(source_path) if source_path else upload.find_source(wd)
        if not src or not src.exists():
            raise RuntimeError("Uploaded video file is missing.")
        info = render.probe(src)
        if info["duration"] > settings.max_source_minutes * 60:
            raise RuntimeError(
                f"Video is {int(info['duration'] // 60)} min long; the limit is {settings.max_source_minutes} min "
                "(change MAX_SOURCE_MINUTES in .env)."
            )
        title = job.get("filename") or src.stem
        meta = {"title": Path(title).stem, "description": "", "channel": "", "tags": [],
                "duration": info["duration"]}
        jobs.update(job_id, progress=18)
    else:
        _stage(job_id, "download", 2, "Downloading video…")
        meta, src = downloader.download(job["url"], wd, _ticker(job_id, 2, 20))
    meta["source_file"] = str(src)
    jobs.update(job_id, meta=meta)

    # 2. transcribe -----------------------------------------------------
    _stage(job_id, "transcribe", 20, f"Transcribing speech ({settings.transcribe_provider})…")
    transcript = transcribe.transcribe(src, wd, opts.get("language", ""), _ticker(job_id, 20, 50))
    (wd / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")
    jobs.log(job_id, f"Transcript: {len(transcript['segments'])} segments, language={transcript['language']}")

    # 3. trend research -------------------------------------------------
    _stage(job_id, "research", 50, "Researching what's trending…")
    trend_list = trends.get_trends(settings.trends_geo)
    keywords = trends.topic_keywords(meta, opts.get("niche", ""))
    news = trends.topic_news(keywords, settings.trends_geo)
    jobs.update(job_id, trends=trend_list[:15], news=news)
    jobs.log(job_id, f"Trends: {len(trend_list)} trending searches, {len(news)} related headlines")

    # 4. pick clips or package the full video ---------------------------
    edit_mode = opts.get("edit_mode") or "highlights"
    if edit_mode == "full":
        _stage(job_id, "select", 56, "Writing the hook, caption and hashtags for the full Reel…")
        start, end = _trim_window(opts, float(meta["duration"]))
        copy = clipper.write_full_copy(transcript, meta, trend_list, news, opts, lambda m: jobs.log(job_id, m))
        picked = [{
            "start": start,
            "end": end,
            "duration": round(end - start, 2),
            "score": copy.get("score", 70),
            "hook": copy.get("hook", ""),
            "title": copy.get("title", meta.get("title", "")),
            "caption": copy.get("caption", ""),
            "hashtags": copy.get("hashtags", []),
            "reason": copy.get("reason", "Full-video Reel edit."),
            "trend_angle": copy.get("trend_angle", ""),
            "source": copy.get("source", "full"),
        }]
    else:
        _stage(job_id, "select", 56, "Finding the most viral moments and writing hooks…")
        picked = clipper.select_clips(transcript, meta, trend_list, news, opts, lambda m: jobs.log(job_id, m))
        if not picked:
            raise RuntimeError("Could not find any suitable clips in this video.")

    clips = []
    edit_opts = _clip_edit_options(opts)
    for c in picked:
        c.update({
            "id": jobs.new_id(), "status": "queued", "error": "", "video": False, "publish": {},
            "edit_options": dict(edit_opts),
        })
        clips.append(c)
    jobs.set_clips(job_id, clips)
    jobs.log(job_id, f"Selected {len(clips)} clip(s)")

    # 5. render ---------------------------------------------------------
    for i, clip in enumerate(clips):
        _stage(job_id, "render", 64 + int(34 * i / len(clips)), f"Rendering clip {i + 1}/{len(clips)}…")
        render_one(job_id, clip["id"])

    jobs.update(job_id, status="review", stage="ready", progress=100, message="Clips are ready to review")
    jobs.log(job_id, "All clips rendered")

    # 6. optional auto-publish of the top clip --------------------------
    if opts.get("auto_publish"):
        if not settings.instagram_configured:
            jobs.log(job_id, "Auto-publish skipped: Instagram is not configured.")
            return
        ready = [c for c in jobs.get_job(job_id)["clips"] if c["status"] == "ready"]
        if ready:
            best = max(ready, key=lambda c: c["score"])
            start_publish(job_id, best["id"])
            publish_clip(job_id, best["id"])


def _resolve_broll(job_id: str, clip_id: str, plan: dict) -> dict:
    """Fill missing B-roll files from Pexels when a key is set. Skip quietly otherwise."""
    wd = jobs.job_dir(job_id)
    folder = wd / "broll"
    folder.mkdir(parents=True, exist_ok=True)
    resolved = []
    for i, item in enumerate(plan.get("broll") or []):
        entry = dict(item)
        path = Path(entry.get("file") or "")
        if path.is_file():
            resolved.append(entry)
            continue
        keyword = entry.get("keyword") or ""
        queries = broll.rank_queries(keyword) if plan.get("broll_picker", True) and keyword else ([keyword] if keyword else [])
        hit = None
        for query in queries:
            hit = broll.search_pexels(query)
            if hit:
                entry["query"] = query
                break
        if not hit:
            jobs.log(job_id, f"B-roll skipped for '{keyword or 'clip'}' (no upload and no Pexels result).")
            continue
        ext = ".mp4" if hit["kind"] == "video" else ".jpg"
        dest = folder / f"{clip_id}_{i}{ext}"
        saved = broll.download_asset(hit["url"], dest)
        if saved:
            entry["file"] = str(saved)
            entry["source"] = "pexels"
            resolved.append(entry)
    plan = dict(plan)
    plan["broll"] = resolved
    return plan


def render_one(job_id: str, clip_id: str, plan: dict | None = None, use_studio: bool = False) -> None:
    job = jobs.get_job(job_id)
    clip = next(c for c in job["clips"] if c["id"] == clip_id)
    wd = jobs.job_dir(job_id)
    jobs.update_clip(job_id, clip_id, status="rendering", error="", progress=15, stage="rendering")
    try:
        transcript = json.loads((wd / "transcript.json").read_text(encoding="utf-8"))
        words = render.clip_words(transcript["segments"], clip["start"], clip["end"])
        src = Path(job["meta"]["source_file"])
        opts = {**job["options"], **(clip.get("edit_options") or {})}
        studio_plan = plan
        if studio_plan is None and use_studio:
            studio_plan = studio.load_plan(wd, clip_id, clip.get("hook") or "")
        if studio_plan:
            studio_plan = _resolve_broll(job_id, clip_id, studio_plan)
            opts = studio.edit_options_from_plan(studio_plan, opts)
        edit = editor.options_from_job(opts)
        music = render.resolve_music(edit.music, clip_id)
        hook = (studio_plan or {}).get("hook_text") or clip.get("hook") or ""
        out = wd / "clips" / f"{clip_id}.mp4"
        if out.exists():
            prev = wd / "clips" / f"{clip_id}.prev.mp4"
            out.replace(prev)
        res = render.render_clip(src, out, clip["start"], clip["end"],
                                 words, hook, opts.get("reframe", "smart"), edit, music, studio_plan)
        jobs.update_clip(job_id, clip_id, status="ready", video=True, duration=res["duration"], progress=100, stage="ready",
                         studio=bool(studio_plan),
                         edit={"shots": res["shots"], "cut_seconds": res["cuts"], "music": music.name if music else ""})
        job = jobs.get_job(job_id)
        clip = next(c for c in job["clips"] if c["id"] == clip_id)
        library.upsert_from_clip(job, clip, studio=bool(studio_plan))
    except Exception as exc:
        logger.exception("Render failed for %s/%s", job_id, clip_id)
        jobs.update_clip(job_id, clip_id, status="error", error=str(exc)[-500:])


def start_publish(job_id: str, clip_id: str) -> None:
    jobs.update_clip(job_id, clip_id, publish={"status": "publishing", "error": ""})
    saved = library.find_by_clip(job_id, clip_id)
    if saved:
        library.record_post(saved["id"], "instagram", "publishing")


def start_saved_publish(saved_id: str) -> None:
    library.record_post(saved_id, "instagram", "publishing")


def publish_saved(saved_id: str, thumb_offset_ms: int | None = 1500) -> None:
    item = library.get(saved_id)
    if not item:
        return
    path = library.video_path(saved_id)
    caption = instagram.build_caption(item.get("caption") or "", item.get("hashtags") or [])
    public_url = f"{settings.public_base_url}/media/saved/{saved_id}.mp4" if settings.public_base_url else None
    job_id, clip_id = item.get("job_id") or "", item.get("clip_id") or ""
    try:
        def _log(msg: str) -> None:
            if job_id and jobs.get_job(job_id):
                jobs.log(job_id, f"[instagram] {msg}")

        res = instagram.publish_reel(path, caption, public_url, thumb_offset_ms=thumb_offset_ms, log=_log)
        library.record_post(saved_id, "instagram", "published",
                            media_id=res["media_id"], permalink=res["permalink"] or "")
        try:
            from . import campaigns
            campaigns.mark_posted_for_saved(saved_id)
        except Exception:
            pass
        if job_id and clip_id and jobs.get_job(job_id):
            jobs.update_clip(job_id, clip_id, publish={
                "status": "published", "media_id": res["media_id"],
                "permalink": res["permalink"], "at": time.time(), "error": "",
            })
            jobs.log(job_id, f"Published saved video {saved_id} to Instagram: {res['permalink'] or res['media_id']}")
    except Exception as exc:
        library.record_post(saved_id, "instagram", "error", error=str(exc)[:500])
        if job_id and clip_id and jobs.get_job(job_id):
            jobs.update_clip(job_id, clip_id, publish={"status": "error", "error": str(exc)[:500]})
            jobs.log(job_id, f"Instagram publish failed: {exc}")


def publish_clip(job_id: str, clip_id: str) -> None:
    job = jobs.get_job(job_id)
    clip = next(c for c in job["clips"] if c["id"] == clip_id)
    path = jobs.job_dir(job_id) / "clips" / f"{clip_id}.mp4"
    caption = instagram.build_caption(clip["caption"], clip["hashtags"])
    public_url = f"{settings.public_base_url}/media/{job_id}/{clip_id}.mp4" if settings.public_base_url else None
    try:
        res = instagram.publish_reel(path, caption, public_url,
                                     log=lambda m: jobs.log(job_id, f"[instagram] {m}"))
        jobs.update_clip(job_id, clip_id, publish={
            "status": "published", "media_id": res["media_id"],
            "permalink": res["permalink"], "at": time.time(), "error": "",
        })
        saved = library.find_by_clip(job_id, clip_id)
        if saved:
            library.record_post(saved["id"], "instagram", "published",
                                media_id=res["media_id"], permalink=res["permalink"] or "")
        jobs.log(job_id, f"Published clip {clip_id} to Instagram: {res['permalink'] or res['media_id']}")
    except Exception as exc:
        jobs.update_clip(job_id, clip_id, publish={"status": "error", "error": str(exc)[:500]})
        saved = library.find_by_clip(job_id, clip_id)
        if saved:
            library.record_post(saved["id"], "instagram", "error", error=str(exc)[:500])
        jobs.log(job_id, f"Instagram publish failed: {exc}")
