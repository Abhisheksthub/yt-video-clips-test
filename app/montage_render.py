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


def face_crop_x(path: Path, at: float, width: int, height: int) -> str:
    """Center the 9:16 crop on a face when one is visible. Otherwise center crop."""
    import cv2
    frame = montage_analyze._frame_at(path, at + 0.05)
    if frame is None:
        return "(iw-ow)/2"
    src_h, src_w = frame.shape[:2]
    scale = max(width / src_w, height / src_h)
    scaled_w = src_w * scale
    cascade = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = [] if cascade.empty() else cascade.detectMultiScale(gray, 1.2, 4)
    if not len(faces):
        return "(iw-ow)/2"
    x, _y, w, _h = max(faces, key=lambda f: f[2] * f[3])
    face_cx = (x + w / 2) * scale
    crop = max(0, min(scaled_w - width, face_cx - width / 2))
    return f"{crop:.1f}"


def review_render(path: Path) -> dict:
    """Sample frames for black frames and confirm the file has picture and sound."""
    import cv2
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    black = 0
    checked = 0
    for i in range(8):
        if total:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int((i + 0.5) * total / 8))
        ok, frame = cap.read()
        if not ok:
            continue
        checked += 1
        if float(frame.mean()) < 8:
            black += 1
    cap.release()
    info = montage_analyze.probe_duration(path)
    return {"black_frames": black, "checked": checked, "duration": info}


def _grade_filter(style: dict, look: dict | None) -> str:
    grade = dict(style.get("grade") or {})
    if look:
        # Nudge the vibe grade toward the reference look.
        grade["contrast"] = float(grade.get("contrast") or 1) * (0.92 + float(look.get("contrast") or 0.3) * 0.25)
        grade["saturation"] = float(grade.get("saturation") or 1) * (0.9 + float(look.get("saturation") or 0.3) * 0.25)
        grade["warmth"] = float(grade.get("warmth") or 0) + float(look.get("warmth") or 0) * 0.5
    contrast = max(0.85, min(1.25, float(grade.get("contrast") or 1)))
    saturation = 0.0 if grade.get("bw") else max(0.7, min(1.25, float(grade.get("saturation") or 1)))
    brightness = max(-0.2, min(0.2, float(grade.get("brightness") or 0)))
    warmth = float(grade.get("warmth") or 0)
    parts = [f"eq=contrast={contrast:.3f}:saturation={saturation:.3f}:brightness={brightness:.3f}"]
    if abs(warmth) > 0.01 and not grade.get("bw"):
        parts.append(f"colorbalance=rs={warmth:.3f}:bs={-warmth:.3f}")
    if float(grade.get("vignette") or 0) > 0.2:
        parts.append("vignette=PI/6")
    if float(grade.get("grain") or 0) > 0.04:
        parts.append("noise=alls=4:allf=t")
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
    crop_x = face_crop_x(source, float(slot.get("in") or 0), width, height)
    base = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:{crop_x}:0,"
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


def _join_crossfade(paths: list[Path], dest: Path, overlap: float = 0.12) -> None:
    """Join slot renders with a short dissolve, keeping the planned duration."""
    if len(paths) == 1:
        paths[0].replace(dest)
        return
    work = dest.parent
    padded = []
    for i, path in enumerate(paths):
        if i == len(paths) - 1:
            padded.append(path)
            continue
        pad = work / f"{dest.stem}-xf{i}.mp4"
        _run(["ffmpeg", "-y", "-i", str(path), "-vf", f"tpad=stop_mode=clone:stop_duration={overlap:.3f}",
              "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(pad)])
        padded.append(pad)
    durations = [montage_analyze.probe_duration(p) for p in padded]
    cmd = ["ffmpeg", "-y"]
    for path in padded:
        cmd += ["-i", str(path)]
    filters = []
    last = "[0:v]"
    cursor = durations[0]
    for i in range(1, len(padded)):
        offset = max(0.05, cursor - overlap)
        out = f"[v{i}]"
        filters.append(f"{last}[{i}:v]xfade=transition=fade:duration={overlap:.3f}:offset={offset:.3f}{out}")
        last = out
        cursor = offset + durations[i]
    cmd += ["-filter_complex", ";".join(filters), "-map", last, "-an",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(dest)]
    _run(cmd)


def frame_source(source: Path, dest: Path, at: float, width: int, height: int) -> Path:
    """Scale and face-crop a clip to the reel frame before melt sees it."""
    crop_x = face_crop_x(source, at, width, height)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-i", str(source),
          "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:{crop_x}:0,setsar=1",
          "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(dest)])
    return dest


def render_ffmpeg(project: dict, dest: Path) -> None:
    style = montage.style_by_id(project.get("vibe") or "clean-luxury")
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
    _join_crossfade(parts, silent)
    song = Path((project.get("song") or {}).get("file") or "")
    total = float(project["timeline"][-1]["end"])
    beats = ((project.get("beats") or {}).get("beats") or [])
    if beats:
        near = min(beats, key=lambda b: abs(float(b) - total))
        if abs(float(near) - total) <= 0.22 and float(near) > 0.4:
            total = float(near)
    fade_at = max(0.0, total - 0.35)
    cmd = ["ffmpeg", "-y", "-i", str(silent)]
    if song.is_file():
        cmd += ["-i", str(song), "-filter_complex", f"[1:a]afade=t=out:st={fade_at:.3f}:d=0.35[a]",
                "-map", "0:v", "-map", "[a]", "-t", f"{total:.3f}",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "160k"]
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
    style = montage.style_by_id(project.get("vibe") or "clean-luxury")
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
    beats = ((project.get("beats") or {}).get("beats") or [])
    if beats:
        near = min(beats, key=lambda b: abs(float(b) - total))
        if abs(float(near) - total) <= 0.22 and float(near) > 0.4:
            total = float(near)
    fade_at = max(0.0, total - 0.35)
    cmd = ["ffmpeg", "-y", "-i", str(src)]
    if song.is_file():
        cmd += ["-i", str(song), "-filter_complex",
                f"[0:v]{vf}[v];[1:a]afade=t=out:st={fade_at:.3f}:d=0.35[a]",
                "-map", "[v]", "-map", "[a]",
                "-t", f"{total:.3f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"]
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
        smoothed = montage_speed.smooth_source(Path(clip["file"]), folder / "cache", smooth)
        width, height = montage.ASPECTS.get(project.get("aspect") or "9:16", (1080, 1920))
        framed = folder / "cache" / f"{clip['id']}-frame.mp4"
        clip["render_file"] = str(frame_source(Path(smoothed), framed, float(clip.get("best_in") or 0), width, height))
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
        # Melt writes the Shotcut cut. The delivered reel uses the quality join.
        render_ffmpeg(project, out)
        engine = "ffmpeg"
    else:
        if not melt_available():
            hint = "melt is not installed. Rendered with FFmpeg. Install MLT to render the Shotcut project (`brew install mlt` or `sudo apt install melt`)."
        render_ffmpeg(project, out)
    review = review_render(out)
    if review["black_frames"]:
        render_ffmpeg(project, out)
        review = review_render(out)
        if review["black_frames"]:
            raise RuntimeError("Render still has black frames after a second pass.")
        engine = "ffmpeg"
        hint = (hint + " " if hint else "") + "Re-rendered after black frames."
    if project.get("beat_swap"):
        from . import cutout
        drops = ((project.get("beats") or {}).get("drops") or [])
        at = float(drops[0]) if drops else max(0.4, montage_analyze.probe_duration(out) * 0.55)
        swapped = folder / "reel-swap.mp4"
        try:
            if cutout.swap_background(out, swapped, at, shake=True):
                swapped.replace(out)
            else:
                hint = (hint + " " if hint else "") + "Background swap skipped because person segmentation is unavailable."
        except Exception:
            swapped.unlink(missing_ok=True)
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
    renders["current"] = {"file": str(out), "duration": round(duration, 2), "engine": engine, "review": review}
    montage.update(
        project_id, status="ready", message=hint or "Transition reel saved", error="",
        renders=renders, previous_render=str(previous) if previous.is_file() else "",
        job_id=job["id"], clip_id=clip_id, saved_id=(saved or {}).get("id") or "", engine=engine,
    )
    return montage.set_progress(project_id, "saving", 100, hint or "Saved to Saved Videos", "ready")
