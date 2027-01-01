"""Reel skills: reference recipe, shot list, clip matching, and the saved library."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import cv2
import numpy as np

from . import jobs, montage_analyze
from .config import settings

ID_RE = re.compile(r"^[0-9a-f]{12}$")


def skills_dir() -> Path:
    d = settings.data_dir / "reel-skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_skills() -> list[dict]:
    items = []
    for path in skills_dir().glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items.append({"id": data.get("id"), "name": data.get("name"), "length": data.get("length"),
                      "slots": len(data.get("slots") or []), "updated": data.get("updated") or 0})
    items.sort(key=lambda s: s.get("updated") or 0, reverse=True)
    return items


def get_skill(skill_id: str) -> dict | None:
    if not ID_RE.match(skill_id or ""):
        return None
    path = skills_dir() / f"{skill_id}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_skill(skill: dict) -> dict:
    skill = dict(skill)
    if not ID_RE.match(str(skill.get("id") or "")):
        skill["id"] = jobs.new_id()
    skill["updated"] = time.time()
    skill["name"] = str(skill.get("name") or "Reel skill")[:80]
    path = skills_dir() / f"{skill['id']}.json"
    path.write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
    return skill


def delete_skill(skill_id: str) -> None:
    path = skills_dir() / f"{skill_id}.json"
    if ID_RE.match(skill_id) and path.is_file():
        path.unlink()


def skill_from_reference(analysis: dict, name: str = "", reference: Path | None = None) -> dict:
    notes = analysis.get("shot_notes") or []
    beats = analysis.get("beats") or {}
    slots = []
    for i, note in enumerate(notes):
        align = note.get("align") or "free"
        transition = note.get("transition_out") or "hard"
        if align == "drop" and transition == "hard":
            transition = "flash"
        slots.append({
            "n": i + 1,
            "start": note.get("start") or 0,
            "duration": note.get("duration") or 1,
            "shot": note.get("shot") or "wide",
            "subject": note.get("subject") or "scene",
            "description": note.get("description") or "",
            "motion": note.get("motion") or "still",
            "framing": note.get("framing") or "",
            "camera_move": note.get("camera_move") or note.get("motion") or "",
            "confidence": note.get("confidence"),
            "brightness": note.get("brightness"),
            "color": note.get("color"),
            "transition_in": "hard" if i == 0 else (notes[i - 1].get("transition_out") or "hard"),
            "transition_out": transition,
            "speed_ramp": 1.15 if align == "drop" else 1.0,
            "effect": "flash" if align == "drop" else "",
            "align": align,
            "hist": [],
            "speed": float(note.get("speed") or 1),
            "ramp_in": float(note.get("ramp_in") or note.get("speed") or 1),
            "ramp_out": float(note.get("ramp_out") or note.get("speed") or 1),
            "reverse": bool(note.get("reverse")),
            "freeze": bool(note.get("freeze")),
        })
        if reference and reference.is_file():
            feat = clip_features_at(reference, float(note.get("start") or 0), float(note.get("duration") or 1))
            slots[-1]["hist"] = feat.get("hist") or []
            slots[-1]["brightness"] = feat.get("brightness", slots[-1]["brightness"])
            slots[-1]["color"] = feat.get("color") or slots[-1]["color"]
    length = float(analysis.get("duration") or sum(s["duration"] for s in slots) or 0)
    beat_times = [b for b in (beats.get("beats") or []) if 0 <= b < length]
    if len(beat_times) >= 2 and len(slots) >= 2:
        snapped = [0.0]
        for slot in slots[1:]:
            target = float(slot["start"])
            beat = min(beat_times, key=lambda b: abs(b - target))
            if beat - snapped[-1] >= 0.25:
                snapped.append(beat)
            else:
                snapped.append(target)
        snapped.append(length)
        for i, slot in enumerate(slots):
            slot["start"] = round(snapped[i], 3)
            slot["duration"] = round(max(0.25, snapped[i + 1] - snapped[i]), 3)
            if any(abs(slot["start"] - d) <= 0.12 for d in (beats.get("drops") or [])):
                slot["align"] = "drop"
                slot["transition_out"] = "flash" if slot.get("transition_out") == "hard" else slot["transition_out"]
            elif min(abs(slot["start"] - b) for b in beat_times) <= 0.09 or slot["start"] == 0:
                slot["align"] = "beat"
        # A drop gets a fast-to-slow ramp unless the reference already froze the shot.
        for slot in slots:
            if slot.get("align") == "drop" and not slot.get("freeze"):
                slot["ramp_in"] = 1.8
                slot["ramp_out"] = 0.45
                slot["speed"] = 0.5
                slot["speed_ramp"] = 0.5
    return {
        "id": jobs.new_id(),
        "name": name or "Reference skill",
        "length": round(length, 3),
        "source": "reference",
        "music": {
            "bpm": beats.get("bpm") or 0,
            "beats": beats.get("beats") or [],
            "drops": beats.get("drops") or [],
            "buildups": beats.get("drops") or [],
        },
        "grade": analysis.get("look") or {},
        "text_style": {"moments": analysis.get("text_moments") or [], "style": "reference"},
        "slots": slots,
        "summary": analysis.get("summary") or "",
    }


def shot_list(skill: dict) -> list[str]:
    lines = []
    for slot in skill.get("slots") or []:
        align = slot.get("align") or "free"
        when = "on the drop" if align == "drop" else ("on the beat" if align == "beat" else "free cut")
        lines.append(
            f"Slot {slot.get('n')}: {float(slot.get('duration') or 0):.1f}s {slot.get('shot')} of {slot.get('subject')}, {when}"
        )
    return lines


def clip_features_at(path: Path, start: float, duration: float) -> dict:
    note = montage_analyze.describe_shot(path, start, duration)
    frame = montage_analyze._frame_at(path, start + max(0.05, duration / 2))
    hist = []
    if frame is not None:
        hsv = cv2.cvtColor(cv2.resize(frame, (80, 140)), cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [12, 8], [0, 180, 0, 256]).flatten()
        hist = (hist / (float(hist.sum()) + 1e-6)).tolist()
    note["hist"] = hist
    return note


def clip_features(path: Path) -> dict:
    note = clip_features_at(path, 0.0, min(1.2, montage_analyze.probe_duration(path)))
    note["duration"] = montage_analyze.probe_duration(path)
    return note


def _hist_score(a: list, b: list) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    va, vb = np.array(a, dtype=np.float32), np.array(b, dtype=np.float32)
    return float(np.minimum(va, vb).sum())


def slot_score(slot: dict, feat: dict) -> float:
    score = 0.0
    if slot.get("shot") and slot.get("shot") == feat.get("shot"):
        score += 0.35
    if slot.get("subject") and slot.get("subject") == feat.get("subject"):
        score += 0.2
    if slot.get("motion") and slot.get("motion") == feat.get("motion"):
        score += 0.1
    if slot.get("brightness") is not None and feat.get("brightness") is not None:
        score += max(0.0, 0.2 - abs(float(slot["brightness"]) - float(feat["brightness"])))
    score += 0.25 * _hist_score(slot.get("hist") or [], feat.get("hist") or [])
    # Color hex distance when both exist.
    if slot.get("color") and feat.get("color"):
        score += 0.15 * (1.0 - _hex_dist(slot["color"], feat["color"]))
    return score


def _hex_dist(a: str, b: str) -> float:
    try:
        aa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
        bb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    except (ValueError, IndexError):
        return 1.0
    return sum(abs(x - y) for x, y in zip(aa, bb)) / (255 * 3)


def arrange(skill: dict, clips: list[dict]) -> dict:
    """Match clips to slots. Locked slots keep the user's clip. Returns placements and reasons."""
    slots = list(skill.get("slots") or [])
    feats = []
    for clip in clips:
        feat = dict(clip.get("features") or {})
        if not feat:
            feat = clip_features(Path(clip["file"]))
        feats.append(feat)
    locked = {int(s["n"]): s.get("locked_clip") for s in slots if s.get("locked_clip")}
    assignment = {}
    reasons = []
    if not clips:
        return {"placements": [], "reasons": ["Upload at least one clip."]}
    # Fewer clips than slots is allowed: reuse a clip at a different moment.
    open_slots = [s for s in slots if s["n"] not in locked]
    candidates = []
    for slot in open_slots:
        for i, clip in enumerate(clips):
            candidates.append((slot_score(slot, feats[i]), slot["n"], clip["id"], i))
    candidates.sort(reverse=True)
    taken_slots = set()
    used_once = set()
    for score, n, clip_id, _i in candidates:
        if n in taken_slots:
            continue
        if clip_id in used_once and len(used_once) < len(clips):
            continue
        assignment[n] = clip_id
        taken_slots.add(n)
        used_once.add(clip_id)
    for slot in slots:
        assignment.setdefault(slot["n"], clips[(int(slot["n"]) - 1) % len(clips)]["id"])
    for n, clip_id in locked.items():
        assignment[n] = clip_id
    if len(clips) < len(slots):
        reasons.append(f"{len(clips)} clip(s) for {len(slots)} slots: reusing clips at different moments.")
    elif len(clips) > len(slots):
        reasons.append(f"{len(clips)} clips for {len(slots)} slots: keeping the best matches.")
    # Explain moves against upload order.
    by_id = {c["id"]: c for c in clips}
    for slot in slots:
        n = slot["n"]
        chosen = assignment.get(n)
        natural = clips[n - 1]["id"] if n - 1 < len(clips) else None
        if chosen and natural and chosen != natural and n not in locked:
            clip = by_id[chosen]
            reasons.append(
                f"Moved clip {clips.index(clip) + 1} to slot {n}: better {slot.get('shot')} match"
            )
        elif chosen and natural and chosen == natural:
            reasons.append(f"Slot {n} keeps clip {n}: {slot.get('description') or 'fits the slot'}")
    placements = []
    for slot in slots:
        clip_id = assignment.get(slot["n"])
        clip = by_id.get(clip_id) if clip_id else None
        inn = 0.0
        if clip:
            scored = montage_analyze.score_clip(Path(clip["file"]), clip.get("favorite"))
            span = float(slot.get("duration") or 1)
            reuse = sum(1 for prev in placements if prev.get("clip_id") == clip["id"])
            base = float(scored.get("in") or 0) + reuse * span
            inn = max(0.0, min(base, max(0.0, float(clip.get("duration") or span) - span)))
        placements.append({
            "n": slot["n"],
            "clip_id": clip_id or "",
            "in": round(inn, 3),
            "score": round(slot_score(slot, (clip or {}).get("features") or {}), 3) if clip else 0,
        })
    return {"placements": placements, "reasons": reasons}


def refit_slots(skill: dict, beats: list[float], drops: list[float]) -> list[dict]:
    """Keep slot order and count, snap starts to the new song, preserve total length."""
    slots = [dict(s) for s in skill.get("slots") or []]
    if not slots:
        return slots
    length = float(skill.get("length") or slots[-1]["start"] + slots[-1]["duration"])
    if not beats:
        return slots
    cursor = 0.0
    for i, slot in enumerate(slots):
        start = min(beats, key=lambda b: abs(b - cursor)) if i else 0.0
        if start < cursor:
            start = cursor
        slot["start"] = round(start, 3)
        if any(abs(start - d) <= 0.12 for d in drops):
            slot["align"] = "drop"
        elif min(abs(start - b) for b in beats) <= 0.09:
            slot["align"] = "beat"
        cursor = start + float(slot.get("duration") or 0.4)
    # Keep the reference length by stretching the last slot if the snap shortened the cut.
    end = slots[-1]["start"] + float(slots[-1]["duration"])
    if end < length:
        slots[-1]["duration"] = round(float(slots[-1]["duration"]) + (length - end), 3)
    return slots
