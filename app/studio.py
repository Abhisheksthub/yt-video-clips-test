"""Edit Studio plans: presets, automatic edit, persistence, and asset helpers."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

from . import llm
from .config import BASE_DIR, settings

SFX_DIR = BASE_DIR / "assets" / "sfx"
BROLL_EXTS = {".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp"}
LOGO_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SFX_NAMES = ("whoosh", "pop", "swoosh", "riser", "impact", "ding", "typing", "shutter")

MOOD_TRACKS = {
    "suspense": "suspense-tension.mp3",
    "emotional": "cinematic-ambient.mp3",
    "motivational": "upbeat-energy.mp3",
    "chill": "chill-lofi.mp3",
    "upbeat": "upbeat-energy.mp3",
    "dramatic": "dramatic-bed.mp3",
}

PACING_GAP = {"fast": 0.28, "normal": 0.45, "relaxed": 0.75}

EMPHASIS = re.compile(
    r"\b(secret|mistake|never|always|stop|truth|free|million|billion|money|best|worst|"
    r"first|last|now|today|warning|proof|\d+)\b",
    re.I,
)
EMOJI = {
    "money": "💰", "secret": "🤫", "mistake": "⚠️", "fire": "🔥", "love": "❤️",
    "time": "⏱️", "idea": "💡", "stop": "✋", "best": "⭐", "free": "🎁",
}

PRESETS = {
    "viral": {
        "label": "Viral / Hormozi",
        "pacing": "fast", "zoom_mode": "punch", "ken_burns": False, "emphasis_zoom": True,
        "shake": False, "hook_zoom": True, "transition": "flash", "caption_style": "hormozi",
        "emojis": True, "mood": "upbeat", "sfx": True, "grade": "vibrant", "grain": False,
        "vignette": False, "cta": True, "progress_bar": True,
    },
    "podcast": {
        "label": "Podcast",
        "pacing": "relaxed", "zoom_mode": "punch", "ken_burns": False, "emphasis_zoom": False,
        "shake": False, "hook_zoom": False, "transition": "cut", "caption_style": "minimal",
        "emojis": False, "mood": "chill", "sfx": False, "grade": "warm", "grain": False,
        "vignette": False, "cta": True, "progress_bar": True,
    },
    "suspense": {
        "label": "Storytelling / Suspense",
        "pacing": "normal", "zoom_mode": "kenburns", "ken_burns": True, "emphasis_zoom": True,
        "shake": True, "hook_zoom": True, "transition": "crossfade", "caption_style": "karaoke_box",
        "emojis": False, "mood": "suspense", "sfx": True, "grade": "cinematic", "grain": True,
        "vignette": True, "cta": True, "progress_bar": False,
    },
    "cinematic": {
        "label": "Cinematic",
        "pacing": "relaxed", "zoom_mode": "kenburns", "ken_burns": True, "emphasis_zoom": False,
        "shake": False, "hook_zoom": True, "transition": "crossfade", "caption_style": "minimal",
        "emojis": False, "mood": "dramatic", "sfx": False, "grade": "cinematic", "grain": True,
        "vignette": True, "cta": False, "progress_bar": False,
    },
    "minimal": {
        "label": "Minimal",
        "pacing": "normal", "zoom_mode": "off", "ken_burns": False, "emphasis_zoom": False,
        "shake": False, "hook_zoom": False, "transition": "cut", "caption_style": "minimal",
        "emojis": False, "mood": "", "sfx": False, "grade": "none", "grain": False,
        "vignette": False, "cta": False, "progress_bar": True,
    },
}


def default_plan(hook: str = "") -> dict:
    base = deepcopy(PRESETS["viral"])
    base.pop("label", None)
    base.update({
        "preset": "viral",
        "hook_text": hook,
        "hook_style": "card",
        "caption_color": "#FFD600",
        "caption_size": 80,
        "caption_margin_v": 430,
        "music_volume": 0.22,
        "cta_text": "Follow for more",
        "logo": "",
        "broll": [],
        "events": [],
        "source": "default",
        "motion_style": "spring",
        "motion_blur": True,
        "caption_preset": "hormozi",
        "kinetic_captions": True,
        "highlight_box": False,
        "sound_intensity": "subtle",
        "taste_preset": "",
        "cutout": False,
        "cutout_background": "grid",
        "behind_text": "",
        "broll_picker": True,
        "export_format": "zip",
    })
    return base


def apply_preset(plan: dict, preset: str) -> dict:
    out = deepcopy(plan or default_plan())
    spec = PRESETS.get(preset) or PRESETS["viral"]
    for key, value in spec.items():
        if key != "label":
            out[key] = value
    out["preset"] = preset if preset in PRESETS else "viral"
    return out


def list_sfx() -> list[str]:
    from . import sound
    sound.synthesize_pack()
    return sound.list_sfx()


def sfx_path(name: str) -> Path | None:
    from . import sound
    return sound.sfx_file(name)


def plan_path(job_dir: Path, clip_id: str) -> Path:
    return job_dir / "clips" / f"{clip_id}.plan.json"


def load_plan(job_dir: Path, clip_id: str, hook: str = "") -> dict:
    path = plan_path(job_dir, clip_id)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                merged = default_plan(hook)
                merged.update(data)
                return merged
        except (OSError, ValueError):
            pass
    return default_plan(hook)


def save_plan(job_dir: Path, clip_id: str, plan: dict) -> dict:
    clean = default_plan(plan.get("hook_text") or "")
    clean.update(plan or {})
    clean["broll"] = [b for b in (clean.get("broll") or []) if isinstance(b, dict)][:8]
    clean["events"] = [e for e in (clean.get("events") or []) if isinstance(e, dict)][:40]
    path = plan_path(job_dir, clip_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    return clean


def _clip_words(segments: list[dict], start: float, end: float) -> list[dict]:
    words = []
    for seg in segments:
        for w in seg.get("words") or []:
            if w.get("start", 0) >= start - 0.05 and w.get("end", 0) <= end + 0.3:
                words.append(w)
    return words


def fallback_plan(segments: list[dict], start: float, end: float, hook: str, preset: str = "viral") -> dict:
    """Deterministic offline edit plan from the clip transcript."""
    plan = apply_preset(default_plan(hook), preset)
    words = _clip_words(segments, start, end)
    events = []
    broll = []
    last_broll = -10.0
    for w in words:
        token = re.sub(r"[^\w']", "", w.get("word") or "")
        rel = max(0.0, float(w.get("start", start)) - start)
        if EMPHASIS.search(token):
            events.append({"t": round(rel, 2), "type": "emphasis", "word": token, "sfx": "pop"})
            if plan.get("emphasis_zoom"):
                events.append({"t": round(rel, 2), "type": "zoom", "mode": "emphasis", "word": token})
        if plan.get("emojis"):
            emoji = EMOJI.get(token.lower())
            if emoji:
                events.append({"t": round(rel, 2), "type": "emoji", "word": token, "emoji": emoji})
        if len(token) >= 5 and token.isalpha() and rel - last_broll >= 6 and len(broll) < 3:
            broll.append({
                "at": round(rel, 2), "duration": 1.6, "keyword": token.lower(),
                "mode": "full", "file": "", "source": "keyword",
            })
            last_broll = rel
    if plan.get("sfx"):
        events.append({"t": 0.0, "type": "sfx", "sfx": "whoosh"})
        if plan.get("hook_zoom"):
            events.append({"t": 0.0, "type": "zoom", "mode": "hook"})
    plan["events"] = events[:40]
    plan["broll"] = broll
    plan["source"] = "fallback"
    plan["hook_text"] = hook
    return plan


AUTO_SYSTEM = """You are a short-form video editor. Given a clip transcript with timestamps,
return an edit plan as JSON:
{"preset":"viral","events":[{"t":1.2,"type":"emphasis","word":"secret","sfx":"pop"}],
 "broll":[{"at":4.0,"duration":1.5,"keyword":"city street","mode":"full"}],
 "mood":"upbeat","caption_style":"hormozi","notes":"..."}
t is seconds from the start of the clip. Prefer a few strong moments over constant effects.
Use only these event types: emphasis, zoom, sfx, emoji. SFX names: whoosh, pop, swoosh, riser, impact, ding, typing, shutter.
"""


def auto_plan(segments: list[dict], start: float, end: float, hook: str, preset: str = "viral",
              log=lambda m: None) -> dict:
    plan = fallback_plan(segments, start, end, hook, preset)
    provider = settings.llm_provider
    if provider == "none":
        log("No LLM key set — using the offline Automatic Edit planner.")
        return plan
    lines = []
    for seg in segments:
        if seg.get("end", 0) < start or seg.get("start", 0) > end:
            continue
        lines.append(f"[{max(0.0, seg['start'] - start):.1f}] {seg.get('text', '').strip()}")
    try:
        raw = llm.complete_json(AUTO_SYSTEM, "HOOK: %s\nPRESET: %s\nTRANSCRIPT:\n%s" % (hook, preset, "\n".join(lines)), provider)
        if isinstance(raw, dict):
            if isinstance(raw.get("events"), list) and raw["events"]:
                plan["events"] = [e for e in raw["events"] if isinstance(e, dict)][:40]
            if isinstance(raw.get("broll"), list):
                plan["broll"] = [b for b in raw["broll"] if isinstance(b, dict)][:6]
            if raw.get("mood") in MOOD_TRACKS:
                plan["mood"] = raw["mood"]
            if raw.get("caption_style") in ("hormozi", "mrbeast", "minimal", "karaoke_box", "explainer", "luxe"):
                plan["caption_style"] = raw["caption_style"]
            if raw.get("caption_preset") in ("explainer", "hormozi", "luxe"):
                plan["caption_preset"] = raw["caption_preset"]
            plan["source"] = provider
            log(f"Automatic Edit plan from {provider}.")
            return plan
    except Exception as exc:
        log(f"Automatic Edit LLM failed ({exc}); using the offline planner.")
    return plan


def edit_options_from_plan(plan: dict, base: dict | None = None) -> dict:
    opts = dict(base or {})
    pacing = plan.get("pacing") or "normal"
    opts["tighten"] = True
    opts["silence_gap"] = PACING_GAP.get(pacing, 0.45)
    opts["zoom"] = plan.get("zoom_mode") not in ("off", "", None)
    opts["progress_bar"] = bool(plan.get("progress_bar", True))
    opts["captions"] = True
    opts["caption_color"] = plan.get("caption_color") or "#FFD600"
    opts["caption_size"] = int(plan.get("caption_size") or 80)
    opts["caption_margin_v"] = int(plan.get("caption_margin_v") or 430)
    opts["hook_overlay"] = True
    mood = plan.get("mood") or ""
    opts["music"] = MOOD_TRACKS.get(mood, opts.get("music") or "")
    opts["music_volume"] = float(plan.get("music_volume") or 0.22)
    opts["caption_style"] = plan.get("caption_style") or "hormozi"
    opts["caption_preset"] = plan.get("caption_preset") or "hormozi"
    return opts
