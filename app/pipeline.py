"""Orchestrates: download -> transcribe -> trend research -> clip selection -> render -> (publish)."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from . import clipper, downloader, editor, instagram, jobs, render, transcribe, trends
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
        jobs.log(job_id, f"ERROR: {exc}")
        jobs.update(job_id, status="error", error=str(exc)[:800], message="Failed")


def _run(job_id: str, source_path: str | None) -> None:
    job = jobs.get_job(job_id)
    opts = job["options"]
    wd = jobs.job_dir(job_id)
    jobs.update(job_id, status="running")

    # 1. download -------------------------------------------------------
    _stage(job_id, "download", 2, "Downloading video…")
    if source_path:
        src = Path(source_path)
        meta = {"title": src.stem, "description": "", "channel": "", "tags": [],
                "duration": render.probe(src)["duration"]}
    else:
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

    # 4. pick clips -----------------------------------------------------
    _stage(job_id, "select", 56, "Finding the most viral moments and writing hooks…")
    picked = clipper.select_clips(transcript, meta, trend_list, news, opts, lambda m: jobs.log(job_id, m))
    if not picked:
        raise RuntimeError("Could not find any suitable clips in this video.")
    clips = []
    for c in picked:
        c.update({"id": jobs.new_id(), "status": "queued", "error": "", "video": False, "publish": {}})
        clips.append(c)
    jobs.set_clips(job_id, clips)
    jobs.log(job_id, f"Selected {len(clips)} clips")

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


def render_one(job_id: str, clip_id: str) -> None:
    job = jobs.get_job(job_id)
    clip = next(c for c in job["clips"] if c["id"] == clip_id)
    wd = jobs.job_dir(job_id)
    jobs.update_clip(job_id, clip_id, status="rendering", error="")
    try:
        transcript = json.loads((wd / "transcript.json").read_text(encoding="utf-8"))
        words = render.clip_words(transcript["segments"], clip["start"], clip["end"])
        src = Path(job["meta"]["source_file"])
        edit = editor.options_from_job(job["options"])
        music = render.resolve_music(edit.music, clip_id)
        res = render.render_clip(src, wd / "clips" / f"{clip_id}.mp4", clip["start"], clip["end"],
                                 words, clip["hook"], job["options"].get("reframe", "smart"), edit, music)
        jobs.update_clip(job_id, clip_id, status="ready", video=True, duration=res["duration"],
                         edit={"shots": res["shots"], "cut_seconds": res["cuts"], "music": music.name if music else ""})
    except Exception as exc:
        logger.exception("Render failed for %s/%s", job_id, clip_id)
        jobs.update_clip(job_id, clip_id, status="error", error=str(exc)[-500:])


def start_publish(job_id: str, clip_id: str) -> None:
    jobs.update_clip(job_id, clip_id, publish={"status": "publishing", "error": ""})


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
        jobs.log(job_id, f"Published clip {clip_id} to Instagram: {res['permalink'] or res['media_id']}")
    except Exception as exc:
        jobs.update_clip(job_id, clip_id, publish={"status": "error", "error": str(exc)[:500]})
        jobs.log(job_id, f"Instagram publish failed: {exc}")
