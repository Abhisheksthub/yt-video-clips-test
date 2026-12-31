"""UGC ad projects: brief, script, scenes, assets, and voiceover."""
from __future__ import annotations

import copy
import json
import re
import shutil
import threading
import time
from pathlib import Path

from . import jobs, llm
from .config import settings

_lock = threading.RLock()
ID_RE = re.compile(r"^[0-9a-f]{12}$")
LENGTHS = (15, 30, 45, 60)
TONES = ("friendly", "urgent", "calm", "funny", "premium")
LANGUAGES = ("en", "hinglish")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".webm"}
BEATS = ("hook", "problem", "agitation", "solution", "proof", "cta")


def ugc_dir() -> Path:
    d = settings.data_dir / "ugc"
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_dir(project_id: str) -> Path:
    if not ID_RE.match(project_id):
        raise ValueError("bad project id")
    d = ugc_dir() / project_id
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
    path = ugc_dir() / project_id / "project.json"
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
    for path in ugc_dir().glob("*/project.json"):
        try:
            project = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items.append({
            "id": project["id"],
            "title": project.get("title") or "Untitled ad",
            "status": project.get("status") or "draft",
            "updated": project.get("updated") or 0,
            "scenes": len(project.get("scenes") or []),
            "job_id": project.get("job_id") or "",
            "clip_id": project.get("clip_id") or "",
            "saved_id": project.get("saved_id") or "",
        })
    items.sort(key=lambda p: p.get("updated") or 0, reverse=True)
    return items


def create(brief: dict | None = None) -> dict:
    now = time.time()
    project = {
        "id": jobs.new_id(),
        "title": "",
        "status": "draft",
        "message": "",
        "error": "",
        "brief": normalize_brief(brief or {}),
        "script": {"source": "", "hook": "", "cta": "", "caption": "", "hashtags": []},
        "scenes": [],
        "voice": {"mode": "ai", "voice": "local-en", "speed": 1.0, "file": ""},
        "music": "auto",
        "logo": "",
        "cta_card": True,
        "aspects": ["9:16"],
        "renders": {},
        "job_id": "",
        "clip_id": "",
        "saved_id": "",
        "created": now,
        "updated": now,
    }
    project["title"] = project["brief"].get("product") or "Untitled ad"
    with _lock:
        _write(project)
    return copy.deepcopy(project)


def update(project_id: str, **fields) -> dict:
    with _lock:
        project = _read(project_id)
        if not project:
            raise KeyError(project_id)
        project.update(fields)
        project["updated"] = time.time()
        _write(project)
        return copy.deepcopy(project)


def normalize_brief(raw: dict) -> dict:
    length = int(raw.get("length") or 30)
    if length not in LENGTHS:
        length = 30
    language = str(raw.get("language") or "en").strip().lower()
    if language not in LANGUAGES:
        language = "en"
    tone = str(raw.get("tone") or "friendly").strip().lower()
    if tone not in TONES:
        tone = "friendly"
    return {
        "product": str(raw.get("product") or "").strip()[:120],
        "audience": str(raw.get("audience") or "").strip()[:200],
        "pain": str(raw.get("pain") or "").strip()[:240],
        "offer": str(raw.get("offer") or "").strip()[:200],
        "tone": tone,
        "language": language,
        "length": length,
        "custom_script": str(raw.get("custom_script") or "").strip()[:4000],
    }


def _scene(beat: str, line: str, on_screen: str, visual: str) -> dict:
    return {
        "id": jobs.new_id(),
        "beat": beat,
        "line": line.strip(),
        "on_screen": on_screen.strip()[:80],
        "visual": visual.strip()[:400],
        "asset": "",
        "asset_kind": "",
        "audio": "",
        "duration": 0,
    }


def template_script(brief: dict) -> dict:
    """Deterministic UGC script used when no LLM key is configured."""
    brief = normalize_brief(brief)
    product = brief["product"] or "this"
    audience = brief["audience"] or "people like me"
    pain = brief["pain"] or "the same problem every day"
    offer = brief["offer"] or f"Try {product} today"
    hinglish = brief["language"] == "hinglish"
    if brief["custom_script"]:
        lines = [ln.strip() for ln in re.split(r"[\n.!?]+", brief["custom_script"]) if ln.strip()]
        if not lines:
            lines = [brief["custom_script"]]
        scenes = []
        for i, line in enumerate(lines[:8]):
            beat = BEATS[min(i, len(BEATS) - 1)]
            scenes.append(_scene(beat, line, line[:48], f"UGC shot for: {line}"))
        return {
            "source": "custom",
            "hook": scenes[0]["line"],
            "cta": offer,
            "caption": f"{scenes[0]['line']} {offer}",
            "hashtags": ["#ugc", "#ad"],
            "scenes": scenes,
        }
    if hinglish:
        rows = [
            ("hook", f"Ruko. Agar {pain} se pareshan ho, yeh suno.", "Yeh suno"),
            ("problem", f"{audience} ke liye {pain} roz ka scene hai.", "Roz ka problem"),
            ("agitation", "Maine bhi ignore kiya, aur time aur paisa dono gaya.", "Ignore mat karo"),
            ("solution", f"Phir maine {product} try kiya. Simple, seedha, kaam ka.", product),
            ("proof", f"Ab {pain} pehle jaisa nahi lagta. Farq dikhta hai.", "Farq dikhta hai"),
            ("cta", f"{offer}. Link bio mein hai.", offer[:40]),
        ]
    else:
        rows = [
            ("hook", f"Stop scrolling if {pain} sounds familiar.", "Stop scrolling"),
            ("problem", f"If you are {audience}, {pain} keeps coming back.", "This keeps happening"),
            ("agitation", "I ignored it too, and it cost me time and money.", "I ignored it"),
            ("solution", f"Then I tried {product}. It is simple, and it actually helps.", product),
            ("proof", f"{pain} is not running my day anymore.", "The difference"),
            ("cta", f"{offer}.", offer[:40]),
        ]
    # Longer ads repeat the proof beat with a second line rather than inventing new claims.
    if brief["length"] >= 45:
        extra = ("proof", "Main sach bol rahi hoon, result dikh raha hai." if hinglish
                 else "I am not exaggerating. The difference is obvious.", "See the difference")
        rows.insert(5, extra)
    if brief["length"] >= 60:
        extra = ("solution", f"{product} ko daily use karna easy hai." if hinglish
                 else f"Using {product} every day is easy.", "Easy to use")
        rows.insert(4, extra)
    scenes = []
    for beat, line, on_screen in rows:
        visual = (
            f"Vertical UGC photo, natural light, a person reacting to '{pain}', "
            f"holding their head and thinking about what they lost, product {product} nearby"
            if beat in ("hook", "problem", "agitation")
            else f"Vertical UGC photo of {product}, clean background, {brief['tone']} mood"
        )
        scenes.append(_scene(beat, line, on_screen, visual))
    hook = scenes[0]["line"]
    return {
        "source": "template",
        "hook": hook,
        "cta": offer,
        "caption": f"{hook} {offer}",
        "hashtags": ["#ugc", "#ad", "#" + re.sub(r"[^\w]", "", product)[:20] or "reel"],
        "scenes": scenes,
    }


def _llm_script(brief: dict) -> dict | None:
    if settings.llm_provider == "none":
        return None
    brief = normalize_brief(brief)
    system = (
        "You write short UGC ads. Return JSON only with keys hook, cta, caption, hashtags, scenes. "
        "scenes is a list of objects with beat, line, on_screen, visual. "
        "beat is one of hook, problem, agitation, solution, proof, cta. "
        "Each line is one spoken sentence. visual is an image prompt. "
        "Do not invent medical claims, prices, or statistics."
    )
    user = json.dumps(brief, ensure_ascii=False)
    try:
        data = llm.complete_json(system, user)
    except Exception:
        return None
    scenes_in = data.get("scenes") if isinstance(data, dict) else None
    if not isinstance(scenes_in, list) or not scenes_in:
        return None
    scenes = []
    for item in scenes_in[:10]:
        if not isinstance(item, dict) or not str(item.get("line") or "").strip():
            continue
        beat = str(item.get("beat") or "solution")
        if beat not in BEATS:
            beat = "solution"
        scenes.append(_scene(beat, str(item["line"]), str(item.get("on_screen") or item["line"])[:80],
                             str(item.get("visual") or item["line"])))
    if not scenes:
        return None
    tags = data.get("hashtags") if isinstance(data.get("hashtags"), list) else ["#ugc", "#ad"]
    return {
        "source": settings.llm_provider,
        "hook": str(data.get("hook") or scenes[0]["line"])[:160],
        "cta": str(data.get("cta") or brief.get("offer") or "")[:160],
        "caption": str(data.get("caption") or scenes[0]["line"])[:2200],
        "hashtags": [str(t) for t in tags][: settings.max_hashtags],
        "scenes": scenes,
    }


def generate_script(project_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    script = None if project["brief"].get("custom_script") else _llm_script(project["brief"])
    if script is None:
        script = template_script(project["brief"])
    return update(project_id, script={k: script[k] for k in ("source", "hook", "cta", "caption", "hashtags")},
                  scenes=script["scenes"], title=project["brief"].get("product") or script["hook"][:80],
                  status="scripted", message="Script ready")


def save_scenes(project_id: str, scenes: list[dict]) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    cleaned = []
    for item in scenes[:12]:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or "").strip()
        if not line:
            continue
        sid = str(item.get("id") or "")
        if not ID_RE.match(sid):
            sid = jobs.new_id()
        beat = str(item.get("beat") or "solution")
        cleaned.append({
            "id": sid,
            "beat": beat if beat in BEATS else "solution",
            "line": line[:400],
            "on_screen": str(item.get("on_screen") or line)[:80],
            "visual": str(item.get("visual") or line)[:400],
            "asset": str(item.get("asset") or ""),
            "asset_kind": str(item.get("asset_kind") or ""),
            "audio": str(item.get("audio") or ""),
            "duration": float(item.get("duration") or 0),
        })
    if not cleaned:
        raise ValueError("Add at least one scene with a spoken line.")
    return update(project_id, scenes=cleaned, status="scripted")


def regenerate_scene(project_id: str, scene_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    scenes = project.get("scenes") or []
    idx = next((i for i, s in enumerate(scenes) if s["id"] == scene_id), None)
    if idx is None:
        raise KeyError(scene_id)
    brief = project["brief"]
    fallback = template_script(brief)["scenes"]
    replacement = fallback[min(idx, len(fallback) - 1)]
    if settings.llm_provider != "none" and not brief.get("custom_script"):
        try:
            data = llm.complete_json(
                "Rewrite one UGC ad scene. Return JSON with line, on_screen, visual. One spoken sentence. No invented claims.",
                json.dumps({"brief": brief, "scene": scenes[idx]}, ensure_ascii=False),
            )
            if isinstance(data, dict) and str(data.get("line") or "").strip():
                replacement = dict(scenes[idx])
                replacement["line"] = str(data["line"]).strip()[:400]
                replacement["on_screen"] = str(data.get("on_screen") or data["line"])[:80]
                replacement["visual"] = str(data.get("visual") or data["line"])[:400]
        except Exception:
            pass
    replacement["id"] = scene_id
    replacement["asset"] = scenes[idx].get("asset") or ""
    replacement["asset_kind"] = scenes[idx].get("asset_kind") or ""
    scenes[idx] = replacement
    return update(project_id, scenes=scenes)


def delete_project(project_id: str) -> None:
    folder = ugc_dir() / project_id
    if not folder.exists():
        raise KeyError(project_id)
    shutil.rmtree(folder)
