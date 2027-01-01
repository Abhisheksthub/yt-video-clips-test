"""Render a transition reel with melt when available, otherwise FFmpeg."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from . import jobs, library, montage, montage_analyze, montage_mlt
from .config import settings

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def melt_available() -> bool:
    return bool(shutil.which("melt"))


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {proc.stderr[-500:]}")


def _grade_filter(style: dict, look: dict | None) -> str:
    grade = dict(style.get("grade") or {})
    if look:
        # Nudge the vibe grade toward the reference look.
        grade["contrast"] = float(grade.get("contrast") or 1) * (0.85 + float(look.get("contrast") or 0.4))
        grade["saturation"] = float(grade.get("saturation") or 1) * (0.7 + float(look.get("saturation") or 0.4))
        grade["warmth"] = float(grade.get("warmth") or 0) + float(look.get("warmth") or 0) * 0.5
    contrast = max(0.6, min(1.6, float(grade.get("contrast") or 1)))
    saturation = 0.0 if grade.get("bw") else max(0.0, min(1.8, float(grade.get("saturation") or 1)))
    brightness = max(-0.2, min(0.2, float(grade.get("brightness") or 0)))
    warmth = float(grade.get("warmth") or 0)
    parts = [f"eq=contrast={contrast:.3f}:saturation={saturation:.3f}:brightness={brightness:.3f}"]
    if abs(warmth) > 0.01 and not grade.get("bw"):
        parts.append(f"colorbalance=rs={warmth:.3f}:bs={-warmth:.3f}")
    if float(grade.get("vignette") or 0) > 0.05:
        parts.append("vignette=PI/5")
    if float(grade.get("grain") or 0) > 0.02:
        parts.append("noise=alls=8:allf=t")
    return ",".join(parts)


def _render_slot(slot: dict, clip: dict, dest: Path, width: int, height: int, grade: str) -> None:
    from . import montage_speed
    span = max(0.25, float(slot["end"]) - float(slot["start"]))
    source = Path(slot.get("render_file") or clip["file"])
    segments = montage_speed.ramp_segments(
        span, float(slot.get("speed") or 1), slot.get("ramp_in"), slot.get("ramp_out"),
        bool(slot.get("reverse")), bool(slot.get("freeze")),
    )
    work = dest.parent
    pieces = []
    cursor = float(slot.get("in") or 0)
    base = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
        f"fps=30,setsar=1,{grade}"
    )
    text = (slot.get("text") or "").replace("\\", "").replace(":", "\\:").replace("'", "")
    for i, segment in enumerate(segments):
        piece = work / f"{dest.stem}-p{i}.mp4"
        seg_dur = max(0.05, float(segment["duration"]))
        if segment.get("freeze"):
            frame = work / f"{dest.stem}-freeze.jpg"
            _run(["ffmpeg", "-y", "-ss", f"{cursor:.3f}", "-i", str(source), "-frames:v", "1", "-update", "1", str(frame)])
            vf = base
            _run(["ffmpeg", "-y", "-loop", "1", "-i", str(frame), "-t", f"{seg_dur:.3f}", "-vf", vf,
                  "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(piece)])
        else:
            speed = float(segment["speed"])
            src_span = seg_dur * abs(speed)
            vf = base
            if segment.get("reverse") or speed < 0:
                vf += ",reverse"
            if abs(speed) != 1:
                vf += f",setpts=PTS/{abs(speed):.3f}"
            if text and i == 0:
                vf += (
                    f",drawtext=fontfile={FONT}:text='{text[:40]}':fontcolor=white:fontsize=64:"
                    f"x=(w-text_w)/2:y=h*0.18:borderw=3:bordercolor=black@0.5"
                )
            _run([
                "ffmpeg", "-y", "-ss", f"{cursor:.3f}", "-t", f"{src_span:.3f}",
                "-i", str(source), "-vf", vf + ",fps=30,tpad=stop_mode=clone:stop_duration=0.25", "-an", "-t", f"{seg_dur:.3f}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(piece),
            ])
            cursor += src_span
        pieces.append(piece)
    if len(pieces) == 1:
        pieces[0].replace(dest)
    else:
        _concat(pieces, dest)


def _concat(paths: list[Path], dest: Path) -> None:
    listing = dest.with_suffix(".txt")
    listing.write_text("".join(f"file '{p.resolve()}'\n" for p in paths), encoding="utf-8")
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(dest)])


def render_ffmpeg(project: dict, dest: Path) -> None:
    style = montage.style_by_id(project.get("vibe") or "cinematic")
    look = (project.get("reference_style") or {}).get("look")
    grade = _grade_filter(style, look)
    width, height = montage.ASPECTS.get(project.get("aspect") or "9:16", (1080, 1920))
    clips = {c["id"]: c for c in project.get("clips") or []}
    work = dest.parent / "ffmpeg"
    work.mkdir(parents=True, exist_ok=True)
    parts = []
    for i, slot in enumerate(project.get("timeline") or []):
        clip = clips.get(slot.get("clip_id") or "")
        if not clip:
            continue
        part = work / f"slot{i}.mp4"
        _render_slot(slot, clip, part, width, height, grade)
        parts.append(part)
    if not parts:
        raise RuntimeError("Timeline is empty.")
    silent = work / "silent.mp4"
    _concat(parts, silent)
    song = Path((project.get("song") or {}).get("file") or "")
    total = float(project["timeline"][-1]["end"])
    cmd = ["ffmpeg", "-y", "-i", str(silent)]
    if song.is_file():
        cmd += ["-i", str(song), "-map", "0:v", "-map", "1:a", "-t", f"{total:.3f}",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest"]
    else:
        cmd += ["-t", f"{total:.3f}", "-c", "copy"]
    cmd += ["-movflags", "+faststart", str(dest)]
    _run(cmd)


def render_melt(project: dict, mlt_path: Path, dest: Path) -> None:
    # melt writes the consumer file. Keep the command explicit and local.
    _run([
        "melt", str(mlt_path),
        "-consumer", f"avformat:{dest}",
        "vcodec=libx264", "acodec=aac", "ab=160k", "pix_fmt=yuv420p",
        "progressive=1", "real_time=-1",
    ])
    if not dest.is_file() or montage_analyze.probe_duration(dest) < 0.4:
        raise RuntimeError("melt did not write a video")


def finish_look(project: dict, src: Path, dest: Path) -> None:
    """Apply the vibe grade, optional title, and the song to a cut picture."""
    style = montage.style_by_id(project.get("vibe") or "cinematic")
    look = (project.get("reference_style") or {}).get("look")
    grade = _grade_filter(style, look)
    title = ""
    timeline = project.get("timeline") or []
    if timeline and timeline[0].get("text"):
        title = str(timeline[0]["text"]).replace("\\", "").replace(":", "\\:").replace("'", "")[:40]
    vf = grade
    if title:
        vf += (
            f",drawtext=fontfile={FONT}:text='{title}':fontcolor=white:fontsize=64:"
            f"x=(w-text_w)/2:y=h*0.16:borderw=3:bordercolor=black@0.5"
        )
    song = Path((project.get("song") or {}).get("file") or "")
    total = float(timeline[-1]["end"]) if timeline else montage_analyze.probe_duration(src)
    cmd = ["ffmpeg", "-y", "-i", str(src)]
    if song.is_file():
        cmd += ["-i", str(song), "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]", "-map", "1:a",
                "-t", f"{total:.3f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest"]
    else:
        cmd += ["-vf", vf, "-t", f"{total:.3f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an"]
    cmd += ["-movflags", "+faststart", str(dest)]
    _run(cmd)


def assemble(project_id: str, force_ffmpeg: bool = False) -> dict:
    project = montage.get(project_id)
    if not project:
        raise KeyError(project_id)
    if not project.get("timeline"):
        montage.plan_timeline(project_id)
        project = montage.get(project_id)
    montage.update(project_id, progress={"stage": "", "percent": 0, "message": "", "started": __import__("time").time(), "elapsed": 0, "eta": 0, "error": "", "log": []})
    montage.set_progress(project_id, "preparing clips", 10, "Preparing clips", "rendering")
    folder = montage.project_dir(project_id)
    from . import montage_speed
    smooth = bool(project.get("smooth_slowmo", True))
    clips = project.get("clips") or []
    prepared = []
    for i, clip in enumerate(clips):
        if (montage.get(project_id) or {}).get("cancel"):
            raise RuntimeError("Cancelled")
        montage.set_progress(project_id, "slow motion", 15 + int(25 * (i + 1) / max(1, len(clips))),
                             f"Slow motion {i + 1}/{len(clips)}", "rendering")
        clip = dict(clip)
        clip["render_file"] = str(montage_speed.smooth_source(Path(clip["file"]), folder / "cache", smooth))
        prepared.append(clip)
    by_id = {c["id"]: c for c in prepared}
    timeline = []
    for slot in project.get("timeline") or []:
        slot = dict(slot)
        clip = by_id.get(slot.get("clip_id") or "")
        if clip:
            slot["render_file"] = clip["render_file"]
        timeline.append(slot)
    project = dict(project)
    project["clips"] = prepared
    project["timeline"] = timeline
    montage.update(project_id, clips=prepared, timeline=timeline)
    mlt_path = folder / "project.mlt"
    kdenlive_path = folder / "project.kdenlive"
    montage_mlt.build_mlt(project, mlt_path)
    montage_mlt.build_kdenlive(project, mlt_path, kdenlive_path)
    out = folder / "reel.mp4"
    previous = folder / "reel-previous.mp4"
    if out.is_file():
        shutil.copy2(out, previous)
    engine = "ffmpeg"
    hint = ""
    montage.set_progress(project_id, "rendering", 70, "Rendering", "rendering")
    if melt_available() and not force_ffmpeg:
        raw = folder / "reel-melt.mp4"
        try:
            render_melt(project, mlt_path, raw)
            finish_look(project, raw, out)
            engine = "melt"
        except Exception as exc:
            hint = f"melt failed ({exc}). Rendered with the FFmpeg fallback."
            render_ffmpeg(project, out)
    else:
        if not melt_available():
            hint = "melt is not installed. Rendered with FFmpeg. Install MLT to render the Shotcut project (`brew install mlt` or `sudo apt install melt`)."
        render_ffmpeg(project, out)
    thumb = out.with_suffix(".jpg")
    subprocess.run(["ffmpeg", "-y", "-ss", "0.4", "-i", str(out), "-frames:v", "1", "-update", "1", "-q:v", "3", str(thumb)],
                   capture_output=True)
    duration = montage_analyze.probe_duration(out)
    job = jobs.create_job(f"montage:{project_id}", {"edit_mode": "full"}, source="montage",
                          filename=project.get("title") or "Transition reel")
    clip_id = jobs.new_id()
    clip_dir = jobs.job_dir(job["id"]) / "clips"
    clip_dir.mkdir(parents=True, exist_ok=True)
    (clip_dir / f"{clip_id}.mp4").write_bytes(out.read_bytes())
    if thumb.is_file():
        (clip_dir / f"{clip_id}.jpg").write_bytes(thumb.read_bytes())
    source_copy = jobs.job_dir(job["id"]) / "source.mp4"
    source_copy.write_bytes(out.read_bytes())
    jobs.update(job["id"], status="review", stage="ready", progress=100, message="Transition reel ready",
                meta={"title": project.get("title") or "Transition reel", "source_file": str(source_copy), "duration": duration})
    jobs.set_clips(job["id"], [{
        "id": clip_id, "start": 0, "end": duration, "score": 90, "reason": "Transition reel",
        "hook": project.get("title") or "Transition reel", "caption": project.get("title") or "",
        "hashtags": ["#reel", "#montage"], "status": "ready", "video": True, "duration": duration,
        "publish": {}, "trend_angle": "",
    }])
    saved = library.upsert_from_clip(jobs.get_job(job["id"]), jobs.get_job(job["id"])["clips"][0])
    renders = dict(project.get("renders") or {})
    renders["current"] = {"file": str(out), "duration": round(duration, 2), "engine": engine}
    montage.update(
        project_id, status="ready", message=hint or "Transition reel saved", error="",
        renders=renders, previous_render=str(previous) if previous.is_file() else "",
        job_id=job["id"], clip_id=clip_id, saved_id=(saved or {}).get("id") or "", engine=engine,
    )
    return montage.set_progress(project_id, "saving", 100, hint or "Saved to Saved Videos", "ready")
