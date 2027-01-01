"""Assemble a UGC ad: scene timing, Ken Burns, captions, music, SFX, and aspect variants."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import jobs, library, render, studio, transcribe, ugc, ugc_media
from .config import settings

TONE_MUSIC = {
    "premium": "cinematic-ambient.mp3",
    "calm": "chill-lofi.mp3",
    "urgent": "upbeat-energy.mp3",
    "funny": "upbeat-energy.mp3",
    "friendly": "upbeat-energy.mp3",
}

ASPECTS = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {proc.stderr[-500:]}")


def _words_for_line(line: str, start: float, duration: float) -> list[dict]:
    toks = [t for t in line.split() if t]
    if not toks:
        return []
    step = duration / len(toks)
    return [{"word": t, "start": start + i * step, "end": start + (i + 1) * step} for i, t in enumerate(toks)]


def _align_uploaded(audio: Path, scenes: list[dict], work: Path) -> list[dict]:
    """Split one uploaded voiceover across scenes using Whisper word timestamps when possible."""
    try:
        transcript = transcribe.transcribe(audio, work, "", lambda *_: None)
        words = []
        for seg in transcript.get("segments") or []:
            words.extend(seg.get("words") or [])
    except Exception:
        words = []
    total = ugc_media.audio_duration(audio)
    if not words:
        weights = [max(1, len(s.get("line") or "")) for s in scenes]
        scale = total / sum(weights)
        cursor = 0.0
        timed = []
        for scene, weight in zip(scenes, weights):
            dur = max(0.8, weight * scale)
            timed.append({**scene, "start": cursor, "duration": dur, "words": _words_for_line(scene["line"], cursor, dur)})
            cursor += dur
        return timed
    # Walk scene lines against the transcript in order.
    cursor_i = 0
    timed = []
    for scene in scenes:
        need = max(1, len((scene.get("line") or "").split()))
        chunk = words[cursor_i:cursor_i + need] or words[-1:]
        cursor_i += need
        start = float(chunk[0]["start"])
        end = float(chunk[-1]["end"])
        dur = max(0.8, end - start)
        timed.append({**scene, "start": start, "duration": dur,
                      "words": [{"word": w["word"], "start": float(w["start"]), "end": float(w["end"])} for w in chunk]})
    return timed


def _scene_visual(scene: dict, dest: Path, duration: float, width: int, height: int) -> None:
    asset = Path(scene.get("asset") or "")
    frames = max(1, int(round(duration * 30)))
    if asset.suffix.lower() in ugc.VIDEO_EXTS and asset.is_file():
        _run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(asset), "-t", f"{duration:.3f}",
              "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps=30,setsar=1",
              "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)])
        return
    image = asset if asset.suffix.lower() in ugc.IMAGE_EXTS and asset.is_file() else dest.with_suffix(".jpg")
    if not image.is_file():
        ugc_media.text_card(scene.get("on_screen") or scene.get("line") or "Scene", image, width, height,
                            (scene.get("tone") or "friendly"))
    # Ken Burns push-in, including fallback cards.
    vf = (
        f"scale={width * 2}:{height * 2},zoompan=z='min(zoom+0.0015,1.16)':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps=30,setsar=1"
    )
    fade_out = max(0.0, duration - 0.18)
    vf += f",fade=t=in:st=0:d=0.12,fade=t=out:st={fade_out:.3f}:d=0.18"
    _run(["ffmpeg", "-y", "-loop", "1", "-i", str(image), "-vf", vf, "-t", f"{duration:.3f}",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)])


def _concat_audio(paths: list[Path], dest: Path) -> None:
    listing = dest.with_suffix(".txt")
    listing.write_text("".join(f"file '{p.resolve()}'\n" for p in paths), encoding="utf-8")
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c:a", "pcm_s16le", str(dest)])


def assemble(project_id: str, aspects: list[str] | None = None) -> dict:
    project = ugc.get(project_id)
    if not project:
        raise KeyError(project_id)
    scenes = project.get("scenes") or []
    if not scenes:
        raise RuntimeError("Generate a script before rendering.")
    aspects = [a for a in (aspects or project.get("aspects") or ["9:16"]) if a in ASPECTS] or ["9:16"]
    folder = ugc.project_dir(project_id)
    work = folder / "render"
    work.mkdir(parents=True, exist_ok=True)
    ugc.update(project_id, status="rendering", message="Preparing voiceover…", error="",
               progress={"stage": "voiceover", "percent": 10, "message": "Preparing voiceover"})
    tone = (project.get("brief") or {}).get("tone") or "friendly"
    for scene in scenes:
        scene["tone"] = tone
        asset = Path(scene.get("asset") or "")
        if asset.is_file():
            continue
        dest = folder / "assets" / f"{scene['id']}.jpg"
        made = ugc_media.generate_scene_image(scene.get("visual") or scene.get("line") or "", dest,
                                              scene.get("on_screen") or scene.get("line") or "")
        scene["asset"] = made["path"]
        scene["asset_kind"] = "image"
        scene["image_source"] = made["source"]
    ugc.update(project_id, scenes=scenes)

    voice = project.get("voice") or {}
    uploaded = Path(voice.get("file") or "")
    timed = []
    audio_parts = []
    if voice.get("mode") == "upload" and uploaded.is_file():
        timed = _align_uploaded(uploaded, scenes, work)
        voice_track = work / "voice.wav"
        _run(["ffmpeg", "-y", "-i", str(uploaded), "-ac", "1", "-ar", "44100", str(voice_track)])
    else:
        cursor = 0.0
        for i, scene in enumerate(scenes):
            wav = work / f"line{i}.wav"
            spoken = ugc_media.speak(scene["line"], wav, voice.get("voice") or "local-en", float(voice.get("speed") or 1))
            dur = max(1.0, spoken["duration"] + 0.15)
            timed.append({**scene, "start": cursor, "duration": dur,
                          "words": _words_for_line(scene["line"], cursor, spoken["duration"]), "audio": str(wav)})
            audio_parts.append(wav)
            cursor += dur
        voice_track = work / "voice.wav"
        _concat_audio(audio_parts, voice_track)

    ugc.update(project_id, scenes=[{k: s.get(k) for k in
                                    ("id", "beat", "line", "on_screen", "visual", "asset", "asset_kind", "audio", "duration")}
                                   | {"duration": s["duration"]} for s in timed],
               message="Rendering scenes…", progress={"stage": "scenes", "percent": 45, "message": "Rendering scenes"})

    renders = {}
    primary = None
    for aspect in aspects:
        width, height = ASPECTS[aspect]
        clips = []
        for i, scene in enumerate(timed):
            clip = work / f"{aspect.replace(':', '')}_{i}.mp4"
            _scene_visual(scene, clip, scene["duration"], width, height)
            clips.append(clip)
        silent = work / f"{aspect.replace(':', '')}_silent.mp4"
        listing = work / f"{aspect.replace(':', '')}.txt"
        listing.write_text("".join(f"file '{p.resolve()}'\n" for p in clips), encoding="utf-8")
        _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(silent)])

        words = []
        for scene in timed:
            words.extend(scene.get("words") or [])
        total = sum(s["duration"] for s in timed)
        hook = (project.get("script") or {}).get("hook") or timed[0]["line"]
        cta = (project.get("script") or {}).get("cta") or ""
        ass = work / f"{aspect.replace(':', '')}.ass"
        # Captions are authored for 1080x1920; scale the canvas by rewriting PlayRes.
        ass_text = render.build_ass(words, hook, 0.0, total, captions=True, caption_style="hormozi",
                                    hook_overlay=True, cta_text=cta if project.get("cta_card") else "")
        ass_text = ass_text.replace("PlayResX: 1080", f"PlayResX: {width}").replace("PlayResY: 1920", f"PlayResY: {height}")
        ass.write_text(ass_text, encoding="utf-8")

        choice = project.get("music")
        if choice is None or choice == "auto":
            tone = (project.get("brief") or {}).get("tone") or "friendly"
            named = render.music_file(TONE_MUSIC.get(tone, "upbeat-energy.mp3"))
            music = named or render.resolve_music("auto", project_id)
        else:
            music = render.resolve_music(choice, project_id)
        out = folder / f"ad-{aspect.replace(':', 'x')}.mp4"
        cmd = ["ffmpeg", "-y", "-i", str(silent), "-i", str(voice_track)]
        filters = [f"[0:v]ass={ass.name}[v]"]
        if music:
            cmd += ["-stream_loop", "-1", "-i", str(music)]
            filters.append("[1:a]aformat=sample_rates=44100:channel_layouts=mono,volume=1,asplit=2[voice][voicesc]")
            filters.append("[2:a]aformat=sample_rates=44100:channel_layouts=mono,volume=0.34[music]")
            filters.append("[music][voicesc]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=250[ducked]")
            filters.append("[voice][ducked]amix=inputs=2:duration=first:dropout_transition=0[aout]")
        else:
            filters.append("[1:a]aformat=sample_rates=44100:channel_layouts=mono[aout]")
        # Scene-change whoosh, kept quiet under the voice.
        sfx = studio.sfx_path("whoosh")
        if sfx and len(timed) > 1:
            cmd += ["-i", str(sfx)]
            idx = 3 if music else 2
            cuts = len(timed) - 1
            splits = "".join(f"[sx{i}]" for i in range(cuts))
            filters.append(f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=mono,asplit={cuts}{splits}")
            labels = []
            cursor = 0.0
            for i in range(cuts):
                cursor += timed[i]["duration"]
                delay_ms = int(cursor * 1000)
                filters.append(f"[sx{i}]adelay={delay_ms}|{delay_ms},volume=0.28[wh{i}]")
                labels.append(f"[wh{i}]")
            filters.append(f"[aout]{''.join(labels)}amix=inputs={cuts + 1}:duration=first:dropout_transition=0[amix]")
            audio_map = "[amix]"
        else:
            audio_map = "[aout]"
        logo = Path(project.get("logo") or "")
        if logo.is_file():
            cmd += ["-i", str(logo)]
            logo_idx = cmd.count("-i") - 1
            filters.append(f"[{logo_idx}:v]scale=160:-1[logo]")
            filters.append("[v][logo]overlay=36:36[vout]")
            video_map = "[vout]"
        else:
            video_map = "[v]"
        cmd += ["-filter_complex", ";".join(filters), "-map", video_map, "-map", audio_map,
                "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
        _run(cmd, cwd=work)
        thumb = out.with_suffix(".jpg")
        subprocess.run(["ffmpeg", "-y", "-ss", "0.8", "-i", str(out), "-frames:v", "1", "-q:v", "3", str(thumb)],
                       capture_output=True)
        renders[aspect] = {"file": str(out), "duration": round(total, 2),
                           "music": music.name if music else "", "sfx": bool(sfx and len(timed) > 1)}
        if aspect == "9:16" or primary is None:
            primary = out

    # Make the 9:16 (or first) render editable in Edit Studio and save it to the library.
    job = jobs.create_job(f"ugc:{project_id}", {"edit_mode": "full"}, source="ugc",
                          filename=(project.get("title") or "UGC ad"))
    clip_id = jobs.new_id()
    job_clips = jobs.job_dir(job["id"]) / "clips"
    job_clips.mkdir(parents=True, exist_ok=True)
    dest = job_clips / f"{clip_id}.mp4"
    dest.write_bytes(primary.read_bytes())
    thumb_src = primary.with_suffix(".jpg")
    if thumb_src.is_file():
        (job_clips / f"{clip_id}.jpg").write_bytes(thumb_src.read_bytes())
    source_copy = jobs.job_dir(job["id"]) / "source.mp4"
    source_copy.write_bytes(primary.read_bytes())
    transcript = {"language": project["brief"].get("language") or "en", "segments": [
        {"start": s["start"], "end": s["start"] + s["duration"], "text": s["line"], "words": s.get("words") or []}
        for s in timed
    ]}
    (jobs.job_dir(job["id"]) / "transcript.json").write_text(__import__("json").dumps(transcript), encoding="utf-8")
    jobs.update(job["id"], status="review", stage="ready", progress=100, message="UGC ad ready",
                meta={"title": project.get("title") or "UGC ad", "source_file": str(source_copy),
                      "duration": renders[aspects[0]]["duration"]})
    jobs.set_clips(job["id"], [{
        "id": clip_id, "start": 0, "end": renders[aspects[0]]["duration"], "score": 90,
        "reason": "UGC ad", "hook": (project.get("script") or {}).get("hook") or project.get("title") or "UGC ad",
        "caption": (project.get("script") or {}).get("caption") or "",
        "hashtags": (project.get("script") or {}).get("hashtags") or ["#ugc"],
        "status": "ready", "video": True, "duration": renders[aspects[0]]["duration"],
        "publish": {}, "trend_angle": "",
    }])
    saved = library.upsert_from_clip(jobs.get_job(job["id"]), jobs.get_job(job["id"])["clips"][0])
    return ugc.update(project_id, status="ready", message="Ad saved to Saved Videos", renders=renders,
                      job_id=job["id"], clip_id=clip_id, saved_id=(saved or {}).get("id") or "",
                      aspects=aspects, progress={"stage": "saving", "percent": 100, "message": "Ad saved"})
