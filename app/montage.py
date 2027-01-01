"""Transition-reel projects: clips, song, reference, beat plan, and timeline edits."""
from __future__ import annotations

import copy
import json
import re
import shutil
import threading
import time
from pathlib import Path

from . import jobs, montage_analyze, montage_skill, render
from .config import BASE_DIR, settings

_lock = threading.RLock()
ID_RE = re.compile(r"^[0-9a-f]{12}$")
LENGTHS = (0, 10, 15, 30, 60)
ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}
STYLE_DIR = BASE_DIR / "styles"


def montage_dir() -> Path:
    d = settings.data_dir / "montage"
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_dir(project_id: str) -> Path:
    if not ID_RE.match(project_id):
        raise ValueError("bad project id")
    d = montage_dir() / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(project_id: str) -> Path:
    return project_dir(project_id) / "project.json"


def _write(project: dict) -> None:
    path = _path(project["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(project, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _read(project_id: str) -> dict | None:
    path = montage_dir() / project_id / "project.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def get(project_id: str) -> dict | None:
    with _lock:
        project = _read(project_id)
        return copy.deepcopy(project) if project else None


def list_projects() -> list[dict]:
    items = []
    for path in montage_dir().glob("*/project.json"):
        try:
            project = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items.append({
            "id": project["id"],
            "title": project.get("title") or "Transition reel",
            "status": project.get("status") or "draft",
            "clips": len(project.get("clips") or []),
            "updated": project.get("updated") or 0,
        })
    items.sort(key=lambda p: p.get("updated") or 0, reverse=True)
    return items


def load_styles() -> list[dict]:
    styles = []
    if not STYLE_DIR.is_dir():
        return styles
    for path in sorted(STYLE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("id"):
            styles.append(data)
    return styles


def style_by_id(style_id: str) -> dict:
    styles = load_styles()
    for item in styles:
        if item.get("id") == style_id:
            return item
    return styles[0] if styles else {
        "id": "cinematic", "label": "Cinematic",
        "pacing": {"beats_per_cut": 2, "min_shot": 0.5, "max_shot": 2.0, "drop_beats": 1},
        "transitions": ["crossfade", "flash"],
        "grade": {"contrast": 1.1, "saturation": 1.0, "warmth": 0.0, "brightness": 0.0, "vignette": 0.2, "grain": 0.0, "bw": False},
        "text": {"enabled": True, "intro": True, "outro": True},
        "sfx": "whoosh", "speed_ramp": True, "light_leak": False,
    }


def create(title: str = "") -> dict:
    now = time.time()
    project = {
        "id": jobs.new_id(),
        "title": (title or "Transition reel")[:120],
        "status": "draft",
        "message": "",
        "error": "",
        "vibe": "clean-luxury",
        "length": 15,
        "aspect": "9:16",
        "clips": [],
        "song": {"file": "", "name": "", "source": ""},
        "reference": {"file": "", "url": "", "use_audio": False},
        "reference_style": {},
        "beats": {},
        "skill": {},
        "shot_list": [],
        "arrange_notes": [],
        "placements": [],
        "timeline": [],
        "renders": {},
        "previous_render": "",
        "job_id": "",
        "clip_id": "",
        "saved_id": "",
        "engine": "",
        "smooth_slowmo": True,
        "beat_swap": False,
        "skill_saved": False,
        "wizard": "reference",
        "progress": {"stage": "", "percent": 0, "message": "", "started": 0, "elapsed": 0, "eta": 0, "error": "", "log": []},
        "cancel": False,
        "analysis_notice": "",
        "plan_note": "",
        "created": now,
        "updated": now,
    }
    with _lock:
        _write(project)
    return copy.deepcopy(project)


def set_progress(project_id: str, stage: str, percent: float, message: str, status: str | None = None) -> dict:
    project = get(project_id) or {}
    prev = project.get("progress") or {}
    started = float(prev.get("started") or time.time())
    percent = max(float(prev.get("percent") or 0), min(100.0, float(percent)))
    if percent >= 100 and status in ("ready", "analyzed", None):
        percent = 100.0
    elapsed = max(0.0, time.time() - started)
    eta = 0.0
    if 1 < percent < 100:
        eta = elapsed * (100.0 - percent) / percent
    log = list(prev.get("log") or [])
    if not log or log[-1].get("stage") != stage or log[-1].get("percent") != round(percent, 1):
        log.append({"stage": stage, "percent": round(percent, 1), "t": time.time()})
    progress = {
        "stage": stage,
        "percent": round(percent, 1),
        "message": message,
        "started": started,
        "elapsed": round(elapsed, 1),
        "eta": round(eta, 1),
        "error": "",
        "log": log[-40:],
    }
    fields = {"progress": progress, "message": message}
    if status:
        fields["status"] = status
    return update(project_id, **fields)


def fail_progress(project_id: str, message: str) -> dict:
    project = get(project_id) or {}
    progress = dict(project.get("progress") or {})
    progress["error"] = message
    progress["message"] = message
    return update(project_id, status="error", error=message, message=message, progress=progress)


def update(project_id: str, **fields) -> dict:
    with _lock:
        project = _read(project_id)
        if not project:
            raise KeyError(project_id)
        project.update(fields)
        project["updated"] = time.time()
        _write(project)
        return copy.deepcopy(project)


def delete_project(project_id: str) -> None:
    folder = montage_dir() / project_id
    if folder.is_dir() and ID_RE.match(project_id):
        shutil.rmtree(folder, ignore_errors=True)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
STILL_SECONDS = 4.0


def still_to_video(src: Path, dest: Path, seconds: float = STILL_SECONDS) -> None:
    """Turn a photo into a short clip with a slow push-in."""
    frames = max(1, int(round(seconds * 30)))
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        f"zoompan=z='min(zoom+0.0012,1.08)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30"
    )
    montage_analyze._run([
        "ffmpeg", "-y", "-loop", "1", "-i", str(src), "-vf", vf, "-t", f"{seconds:.2f}",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest),
    ])


def add_clip(project_id: str, src: Path, name: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    clip_id = jobs.new_id()
    folder = project_dir(project_id) / "clips"
    folder.mkdir(parents=True, exist_ok=True)
    kind = "image" if src.suffix.lower() in IMAGE_EXTS else "video"
    if kind == "image":
        original = folder / f"{clip_id}{src.suffix.lower()}"
        shutil.copy2(src, original)
        dest = folder / f"{clip_id}.mp4"
        still_to_video(original, dest)
    else:
        dest = folder / f"{clip_id}{src.suffix.lower()}"
        shutil.copy2(src, dest)
    scored = montage_analyze.score_clip(dest)
    thumb = dest.with_suffix(".jpg")
    montage_analyze._run(["ffmpeg", "-y", "-ss", "0.2", "-i", str(dest), "-frames:v", "1", "-update", "1", "-q:v", "4", str(thumb)])
    clip = {
        "id": clip_id,
        "name": name[:80],
        "file": str(dest),
        "thumb": str(thumb) if thumb.is_file() else "",
        "duration": scored["duration"],
        "trim_in": 0.0,
        "trim_out": scored["duration"],
        "favorite": scored["in"],
        "features": montage_skill.clip_features(dest),
        "score": scored["score"],
        "best_in": scored["in"],
        "kind": kind,
    }
    with _lock:
        current = _read(project_id)
        if not current:
            raise KeyError(project_id)
        clips = list(current.get("clips") or [])
        clips.append(clip)
        current["clips"] = clips
        current["status"] = "draft"
        current["message"] = "Clip added"
        current["updated"] = time.time()
        _write(current)
        return copy.deepcopy(current)


def remove_clip(project_id: str, clip_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    clips = [c for c in project.get("clips") or [] if c.get("id") != clip_id]
    if len(clips) == len(project.get("clips") or []):
        raise KeyError(clip_id)
    return update(project_id, clips=clips, message="Clip removed")


def save_clips(project_id: str, clips: list[dict]) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    by_id = {c["id"]: c for c in project.get("clips") or []}
    ordered = []
    for item in clips:
        prev = by_id.get(str(item.get("id") or ""))
        if not prev:
            continue
        duration = float(prev.get("duration") or 1)
        trim_in = max(0.0, min(duration - 0.2, float(item.get("trim_in") or 0)))
        trim_out = max(trim_in + 0.2, min(duration, float(item.get("trim_out") or duration)))
        favorite = item.get("favorite")
        prev = dict(prev)
        prev["trim_in"] = round(trim_in, 3)
        prev["trim_out"] = round(trim_out, 3)
        prev["favorite"] = None if favorite in (None, "") else round(float(favorite), 3)
        ordered.append(prev)
    return update(project_id, clips=ordered)


def set_song(project_id: str, path: Path, name: str, source: str) -> dict:
    dest = project_dir(project_id) / f"song{path.suffix.lower()}"
    shutil.copy2(path, dest)
    return update(project_id, song={"file": str(dest), "name": name[:80], "source": source})


def set_reference(project_id: str, path: Path, url: str = "") -> dict:
    dest = project_dir(project_id) / f"reference{path.suffix.lower() or '.mp4'}"
    shutil.copy2(path, dest)
    project = get(project_id) or {}
    ref = dict(project.get("reference") or {})
    ref.update({"file": str(dest), "url": url})
    return update(project_id, reference=ref)


def _nearest_beat(t: float, beats: list[float]) -> float:
    if not beats:
        return t
    return min(beats, key=lambda b: abs(b - t))


def plan_timeline(project_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    clips = project.get("clips") or []
    skill = project.get("skill") or {}
    if skill.get("slots"):
        return _plan_from_skill(project_id, project, skill, clips)
    if len(clips) < 1:
        raise RuntimeError("Upload at least one clip.")
    song = Path((project.get("song") or {}).get("file") or "")
    if not song.is_file():
        raise RuntimeError("Add a song or pick a bundled track.")
    work = project_dir(project_id) / "work"
    work.mkdir(parents=True, exist_ok=True)
    beats = montage_analyze.detect_beats(song, work)
    style = style_by_id(project.get("vibe") or "clean-luxury")
    ref = project.get("reference_style") or {}
    song_dur = montage_analyze.probe_duration(song)
    length = int(project.get("length") or 0)
    if length <= 0:
        length = int(round(min(song_dur, float(ref.get("duration") or song_dur) or song_dur)))
        length = max(8, min(60, length))
    target = min(float(length), song_dur)
    beat_times = [b for b in beats.get("beats") or [] if 0 <= b <= target + 0.05]
    if len(beat_times) < 2:
        beat_times = [i * 0.5 for i in range(int(target / 0.5) + 1)]
    pacing = style.get("pacing") or {}
    min_shot = float(pacing.get("min_shot") or 0.45)
    max_shot = float(pacing.get("max_shot") or 1.8)
    step = max(1, int(pacing.get("beats_per_cut") or 2))
    drops = set(beats.get("drops") or [])
    cuts = [beat_times[0]]
    if ref.get("shots"):
        cursor = 0.0
        for shot in ref["shots"]:
            cursor += max(min_shot, min(max_shot, float(shot)))
            if cursor >= target - 0.2:
                break
            cuts.append(_nearest_beat(cursor, beat_times))
    else:
        i = 0
        while i < len(beat_times) - 1:
            here = beat_times[i]
            jump = 1 if any(abs(here - d) < 0.12 for d in drops) else step
            i = min(len(beat_times) - 1, i + jump)
            if beat_times[i] - cuts[-1] >= min_shot:
                cuts.append(beat_times[i])
            if beat_times[i] >= target - 0.05:
                break
    if cuts[-1] < target - 0.15:
        cuts.append(round(target, 3))
    # Snap and drop cuts that are too close.
    cleaned = [cuts[0]]
    for cut in cuts[1:]:
        if cut - cleaned[-1] >= min_shot * 0.8:
            cleaned.append(cut)
    if cleaned[-1] < target:
        cleaned.append(round(target, 3))
    transitions = list(style.get("transitions") or ["crossfade"])
    ref_trans = list(ref.get("transitions") or [])
    timeline = []
    for i in range(len(cleaned) - 1):
        start, end = cleaned[i], cleaned[i + 1]
        clip = clips[i % len(clips)]
        span = max(0.25, end - start)
        usable_in = float(clip.get("trim_in") or 0)
        usable_out = float(clip.get("trim_out") or clip.get("duration") or span)
        fav = clip.get("favorite")
        inn = float(fav) if fav is not None else float(clip.get("best_in") or usable_in)
        inn = max(usable_in, min(inn, max(usable_in, usable_out - span)))
        on_drop = any(abs(start - d) < 0.12 for d in drops)
        if ref_trans:
            transition = ref_trans[i % len(ref_trans)]
            if transition == "hard":
                transition = transitions[i % len(transitions)]
        else:
            transition = "flash" if on_drop else "crossfade"
        timeline.append({
            "id": jobs.new_id(),
            "clip_id": clip["id"],
            "start": round(start, 3),
            "end": round(end, 3),
            "in": round(inn, 3),
            "transition": transition,
            "speed": 1.15 if on_drop and style.get("speed_ramp") else 1.0,
            "text": "",
        })
    text_cfg = style.get("text") or {}
    if text_cfg.get("enabled") and timeline:
        if text_cfg.get("intro"):
            timeline[0]["text"] = project.get("title") or "Transition reel"
        if text_cfg.get("outro") and len(timeline) > 1:
            timeline[-1]["text"] = "Follow for more"
    return update(project_id, beats=beats, timeline=timeline, length=int(round(target)),
                  status="planned", message=f"{len(timeline)} cuts on the beat", error="")


def analyze(project_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    ref_path = Path((project.get("reference") or {}).get("file") or "")
    if not ref_path.is_file():
        raise RuntimeError("Upload a reference reel or paste a URL first.")
    set_progress(project_id, "detecting cuts", 15, "Detecting cuts", "analyzing")
    style = montage_analyze.analyze_reference(ref_path, project_dir(project_id) / "work")
    set_progress(project_id, "beats and drops", 40, "Reading beats and drops", "analyzing")
    set_progress(project_id, "reading shots", 65, "Reading shots", "analyzing")
    # Reference audio is the default song. The user still needs the rights to reuse it.
    if style.get("audio") and not (project.get("song") or {}).get("file"):
        set_song(project_id, Path(style["audio"]), "Reference audio", "reference")
    skill = montage_skill.skill_from_reference(style, project.get("title") or "Reference skill", ref_path)
    song = Path(((get(project_id) or {}).get("song") or {}).get("file") or "")
    beats = style.get("beats") or {}
    if song.is_file() and (get(project_id) or {}).get("song", {}).get("source") != "reference":
        beats = montage_analyze.detect_beats(song, project_dir(project_id) / "work")
        skill["slots"] = montage_skill.refit_slots(skill, beats.get("beats") or [], beats.get("drops") or [])
    notice = ""
    if not settings.gemini_api_key:
        notice = "Analysis ran without a Gemini key, so shot notes are basic. Add GEMINI_API_KEY for cut verification and shot descriptions."
    elif style.get("cut_source") == "gemini":
        notice = "Gemini verified the reference cuts and shot descriptions."
    else:
        notice = "Gemini was not confident about the cuts, so the local detector kept its boundaries."
    update(project_id, reference_style=style, beats=beats, skill=skill, skill_saved=False,
           shot_list=montage_skill.shot_list(skill), length=skill["length"],
           analysis_notice=notice, error="")
    return set_progress(project_id, "building skill", 100, style.get("summary") or "Reference analyzed", "analyzed")


def arrange_clips(project_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    skill = project.get("skill") or {}
    clips = project.get("clips") or []
    if not skill.get("slots"):
        raise RuntimeError("Analyze a reference before arranging clips.")
    if not clips:
        raise RuntimeError("Upload at least one clip.")
    update(project_id, progress={"stage": "", "percent": 0, "message": "", "started": time.time(), "elapsed": 0, "eta": 0, "error": "", "log": []})
    set_progress(project_id, "checking clips", 30, "Checking clips against the skill", "arranging")
    result = montage_skill.arrange(skill, clips)
    update(project_id, arrange_notes=result["reasons"], placements=result["placements"])
    set_progress(project_id, "building edit", 70, "Building the beat-synced edit", "arranging")
    planned = plan_timeline(project_id)
    note = planned.get("message") or "Edit planned"
    if len(clips) == 1 and len(skill.get("slots") or []) == 1:
        note = "One clip fills the one-shot skill. Grade, speed, text, and music follow the reference."
    update(project_id, plan_note=note)
    return set_progress(project_id, "building edit", 70, note, "planned")


def _plan_from_skill(project_id: str, project: dict, skill: dict, clips: list[dict]) -> dict:
    song_info = project.get("song") or {}
    song = Path(song_info.get("file") or "")
    if song.is_file() and song_info.get("source") != "reference":
        beats = montage_analyze.detect_beats(song, project_dir(project_id) / "work")
        skill = dict(skill)
        skill["slots"] = montage_skill.refit_slots(skill, beats.get("beats") or [], beats.get("drops") or [])
        project = update(project_id, skill=skill, beats=beats)
    placements = {p["n"]: p for p in project.get("placements") or []}
    by_id = {c["id"]: c for c in clips}
    timeline = []
    for slot in skill.get("slots") or []:
        place = placements.get(slot["n"]) or {}
        clip = by_id.get(place.get("clip_id") or "")
        if not clip and clips:
            clip = clips[(int(slot["n"]) - 1) % len(clips)]
        if not clip:
            raise RuntimeError("Upload clips for each skill slot.")
        start = float(slot.get("start") or 0)
        duration = float(slot.get("duration") or 0.4)
        timeline.append({
            "id": jobs.new_id(),
            "clip_id": clip["id"],
            "start": round(start, 3),
            "end": round(start + duration, 3),
            "in": round(float(place.get("in") or clip.get("best_in") or 0), 3),
            "transition": slot.get("transition_out") or "hard",
            "speed": float(slot.get("speed") or slot.get("speed_ramp") or 1),
            "ramp_in": float(slot.get("ramp_in") or slot.get("speed") or 1),
            "ramp_out": float(slot.get("ramp_out") or slot.get("speed") or 1),
            "reverse": bool(slot.get("reverse")),
            "freeze": bool(slot.get("freeze")),
            "text": "",
            "slot": slot["n"],
            "locked": bool(slot.get("locked_clip")),
        })
    if timeline:
        timeline[-1]["end"] = round(float(skill.get("length") or timeline[-1]["end"]), 3)
    return update(project_id, timeline=timeline, beats=project.get("beats") or skill.get("music") or {},
                  length=skill.get("length"), status="planned",
                  message=f"{len(timeline)} skill slots, {float(skill.get('length') or 0):.1f}s", error="")


def lock_slot(project_id: str, slot_n: int, clip_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    skill = dict(project.get("skill") or {})
    slots = []
    for slot in skill.get("slots") or []:
        slot = dict(slot)
        if int(slot.get("n") or 0) == int(slot_n):
            slot["locked_clip"] = clip_id
        slots.append(slot)
    skill["slots"] = slots
    update(project_id, skill=skill)
    return arrange_clips(project_id)


def edit_slot(project_id: str, slot_id: str, changes: dict) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    timeline = list(project.get("timeline") or [])
    clips = {c["id"]: c for c in project.get("clips") or []}
    for i, slot in enumerate(timeline):
        if slot.get("id") != slot_id:
            continue
        slot = dict(slot)
        if changes.get("clip_id") in clips:
            slot["clip_id"] = changes["clip_id"]
            slot["locked"] = True
            skill = dict(project.get("skill") or {})
            slots = []
            for item in skill.get("slots") or []:
                item = dict(item)
                if item.get("n") == slot.get("slot"):
                    item["locked_clip"] = changes["clip_id"]
                slots.append(item)
            if slots:
                skill["slots"] = slots
                project["skill"] = skill
        if "transition" in changes:
            slot["transition"] = str(changes.get("transition") or "crossfade")[:20]
        if "speed" in changes:
            from . import montage_speed
            slot["speed"] = montage_speed.clamp_speed(changes.get("speed"), 1.0)
            if "freeze" not in changes:
                slot["freeze"] = False
        if "ramp_in" in changes:
            from . import montage_speed
            slot["ramp_in"] = montage_speed.clamp_speed(changes.get("ramp_in"), slot.get("speed") or 1)
        if "ramp_out" in changes:
            from . import montage_speed
            slot["ramp_out"] = montage_speed.clamp_speed(changes.get("ramp_out"), slot.get("speed") or 1)
        if "reverse" in changes:
            slot["reverse"] = bool(changes.get("reverse"))
        if "freeze" in changes:
            slot["freeze"] = bool(changes.get("freeze"))
        skill = dict(project.get("skill") or {})
        if skill.get("slots"):
            slots = []
            for item in skill.get("slots") or []:
                item = dict(item)
                if item.get("n") == slot.get("slot"):
                    for key in ("speed", "ramp_in", "ramp_out", "reverse", "freeze"):
                        if key in slot:
                            item[key] = slot[key]
                slots.append(item)
            skill["slots"] = slots
            project["skill"] = skill
        if "in" in changes:
            clip = clips.get(slot["clip_id"]) or {}
            span = float(slot["end"]) - float(slot["start"])
            inn = float(changes.get("in") or 0)
            lo = float(clip.get("trim_in") or 0)
            hi = max(lo, float(clip.get("trim_out") or clip.get("duration") or span) - span)
            slot["in"] = round(max(lo, min(hi, inn)), 3)
        if "shift" in changes and i + 1 < len(timeline):
            delta = float(changes.get("shift") or 0)
            new_end = round(float(slot["end"]) + delta, 3)
            if new_end - float(slot["start"]) >= 0.25 and float(timeline[i + 1]["end"]) - new_end >= 0.25:
                slot["end"] = new_end
                timeline[i + 1] = dict(timeline[i + 1])
                timeline[i + 1]["start"] = new_end
        timeline[i] = slot
        break
    fields = {"timeline": timeline, "message": "Manual placement saved"}
    if project.get("skill"):
        fields["skill"] = project["skill"]
    return update(project_id, **fields)


def edit_skill_slots(project_id: str, action: str, index: int, at: float | None = None, duration: float | None = None) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    skill = dict(project.get("skill") or {})
    slots = [dict(s) for s in skill.get("slots") or []]
    if not slots or index < 0 or index >= len(slots):
        raise RuntimeError("That slot is not in the skill.")
    if action == "merge" and index + 1 < len(slots):
        slots[index]["duration"] = round(float(slots[index]["duration"]) + float(slots[index + 1]["duration"]), 3)
        slots.pop(index + 1)
    elif action == "split":
        cut = float(at if at is not None else float(slots[index]["duration"]) / 2)
        cut = max(0.25, min(float(slots[index]["duration"]) - 0.25, cut))
        second = dict(slots[index])
        second["start"] = round(float(slots[index]["start"]) + cut, 3)
        second["duration"] = round(float(slots[index]["duration"]) - cut, 3)
        slots[index]["duration"] = round(cut, 3)
        slots.insert(index + 1, second)
    elif action == "delete" and len(slots) > 1:
        slots.pop(index)
    elif action == "duration" and duration:
        slots[index]["duration"] = round(max(0.25, float(duration)), 3)
    else:
        raise RuntimeError("Unknown slot edit.")
    cursor = 0.0
    for i, slot in enumerate(slots):
        slot["n"] = i + 1
        slot["start"] = round(cursor, 3)
        cursor += float(slot["duration"])
    skill["slots"] = slots
    skill["length"] = round(cursor, 3)
    return update(project_id, skill=skill, shot_list=montage_skill.shot_list(skill), length=skill["length"],
                  skill_saved=False, message="Skill slots updated")


def bundled_song(name: str) -> Path | None:
    return render.music_file(name)
