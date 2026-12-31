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
        "custom_script": str(raw.get("custom_script") or "").strip()[:12000],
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


LABEL_RE = re.compile(
    r"^\s*(?:"
    r"scene\s*\d+\s*[-:.)]\s*"
    r"|(?:(hook|problem|agitation|solution|proof|cta)\b\s*(?:\([^)]*\)|\[[^\]]*\])?\s*[:\-–]\s*)"
    r"|(?:\[[^\]]*\d[^\]]*\]\s*[:\-–]?\s*)"
    r"|(?:\(\s*\d+\s*(?:to|-|–)\s*\d+[^)]*\)\s*[:\-–]?\s*)"
    r")",
    re.I,
)
BEAT_IN_LABEL = re.compile(r"\b(hook|problem|agitation|solution|proof|cta)\b", re.I)
TIMING_RE = re.compile(r"[\(\[]\s*\d+\s*(?:to|-|–)\s*\d+\s*(?:s|sec|secs|seconds?)?\s*[\)\]]", re.I)
DIRECTION_RE = re.compile(
    r"(use a stock photo|generate (?:it|this) with gemini|screenshot of|upload (?:a|an|the)|"
    r"b-?roll|visual\s*:|on[- ]screen\s*:|show (?:a|an|the)|blur(?:red)?\b|stock footage|"
    r"camera\b|cut to\b|text overlay|stock photo)",
    re.I,
)
VISUAL_NOUN = re.compile(r"\b(photo|screenshot|image|desk|b-roll|footage|product shot|close-up)\b", re.I)


def strip_markdown(text: str) -> str:
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"^\s*>\s?", "", text)
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", text)
    return text.strip()


def _is_direction(text: str) -> bool:
    raw = text.strip()
    if not raw:
        return False
    if raw.startswith("(") and raw.endswith(")"):
        return True
    if raw.startswith("[") and raw.endswith("]"):
        return True
    if re.match(r"^(visual|shot|b-?roll|image|direction)\s*:", raw, re.I):
        return True
    if DIRECTION_RE.search(raw):
        return True
    if re.match(r"^(a|an|the)\s+", raw, re.I) and VISUAL_NOUN.search(raw) and not re.search(r"\b(i|i'm|we|you)\b", raw, re.I):
        return True
    return False


def _split_inline_direction(text: str) -> tuple[str, str]:
    visual = ""
    def keep(match: re.Match) -> str:
        nonlocal visual
        inner = match.group(1).strip()
        if _is_direction(inner) or DIRECTION_RE.search(inner) or re.search(r"\b(photo|screenshot|founder|desk|image)\b", inner, re.I):
            visual = (visual + " " + inner).strip()
            return ""
        return match.group(0)
    spoken = re.sub(r"[\(\[]([^\)\]]+)[\)\]]", keep, text)
    spoken = TIMING_RE.sub("", spoken)
    return re.sub(r"\s+", " ", spoken).strip(" :-"), visual


def estimate_seconds(scenes: list[dict]) -> float:
    total = 0.0
    for scene in scenes:
        words = len((scene.get("line") or "").split())
        total += max(1.2, words / 2.4)
    return round(total, 1)


def _quoted_script(text: str) -> str:
    quoted = [ln for ln in text.splitlines() if ln.strip().startswith(">")]
    if len([ln for ln in quoted if strip_markdown(ln)]) >= 2:
        return "\n".join(quoted)
    match = re.search(r"(?im)^\s*(?:#+\s*)?script\s*:\s*$", text)
    if match:
        return text[match.end():]
    inline = re.search(r"(?im)^\s*script\s*:\s*(.+)$", text)
    if inline and len(inline.group(1).split()) >= 4:
        return text[inline.start(1):]
    return ""


def _directions_outside_script(text: str) -> list[str]:
    found = []
    for raw in text.splitlines():
        if raw.strip().startswith(">"):
            continue
        line = strip_markdown(raw)
        if line and _is_direction(line):
            found.append(re.sub(r"^(visual|shot|direction)\s*:\s*", "", line, flags=re.I))
    return found


def parse_custom_script(text: str, brief: dict | None = None) -> dict:
    """Separate spoken lines from markdown, timings, and visual directions."""
    brief = brief or {}
    quoted_only = bool(_quoted_script(text))
    scenes = []
    current = None

    def start_scene(beat: str = "") -> dict:
        item = {"beat": beat if beat in BEATS else BEATS[min(len(scenes), len(BEATS) - 1)], "spoken": [], "visual": []}
        scenes.append(item)
        return item

    for raw in text.splitlines():
        quoted = raw.strip().startswith(">")
        line = strip_markdown(raw)
        if not line or re.match(r"(?i)^script\s*:?\s*$", line):
            continue
        label = LABEL_RE.match(line)
        if label:
            beat_match = BEAT_IN_LABEL.search(label.group(0))
            current = start_scene((beat_match.group(1) if beat_match else "").lower())
            line = line[label.end():].strip()
            if not line:
                continue
        if current is None:
            current = start_scene()
        if _is_direction(line):
            current["visual"].append(re.sub(r"^(visual|shot|direction)\s*:\s*", "", line, flags=re.I))
            continue
        if quoted_only and not quoted:
            continue
        spoken, visual = _split_inline_direction(line)
        if visual:
            current["visual"].append(visual)
        if spoken and not _is_direction(spoken):
            if current["spoken"]:
                current = start_scene()
            current["spoken"].append(spoken)

    built = []
    for item in scenes:
        spoken = " ".join(item["spoken"]).strip()
        if not spoken:
            continue
        visual = " ".join(item["visual"]).strip()
        words = [w for w in re.findall(r"[A-Za-z0-9']+", spoken)]
        headline = " ".join(words[:4]) or spoken[:48]
        built.append(_scene(item["beat"], spoken, headline[:48], (visual or f"UGC shot for: {spoken}")[:400]))
    if not built:
        built.append(_scene("hook", strip_markdown(text)[:180] or "Here is the offer.", "Watch this", "UGC product shot"))
    unsure = any(DIRECTION_RE.search(scene["line"] or "") for scene in built)
    if unsure and settings.llm_provider != "none":
        refined = _llm_separate(text, brief)
        if refined:
            built = refined
    return {"source": "custom", "scenes": built[:12], "estimate": estimate_seconds(built[:12])}


def _llm_separate(text: str, brief: dict) -> list[dict] | None:
    try:
        data = llm.complete_json(
            "Separate a pasted ad brief into scenes. Return JSON {scenes:[{beat,line,visual}]}. "
            "line is ONLY the spoken voiceover. visual is the shot direction. Never put timings, markdown, or stage directions in line.",
            text[:6000],
        )
    except Exception:
        return None
    rows = data.get("scenes") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return None
    scenes = []
    for item in rows[:12]:
        if not isinstance(item, dict):
            continue
        line = strip_markdown(str(item.get("line") or ""))
        if not line or _is_direction(line):
            continue
        beat = str(item.get("beat") or "solution")
        scenes.append(_scene(beat if beat in BEATS else "solution", line, " ".join(line.split()[:4]),
                             str(item.get("visual") or line)[:400]))
    return scenes or None


def tighten_scenes(project_id: str) -> dict:
    project = get(project_id)
    if not project:
        raise KeyError(project_id)
    target = int((project.get("brief") or {}).get("length") or 30)
    scenes = project.get("scenes") or []
    if not scenes:
        return project
    budget = max(4, int(target * 2.2 / max(1, len(scenes))))
    tightened = []
    for scene in scenes:
        words = (scene.get("line") or "").split()
        line = " ".join(words[:budget])
        scene = dict(scene)
        scene["line"] = line
        scene["on_screen"] = " ".join(line.split()[:4])
        tightened.append(scene)
    estimate = estimate_seconds(tightened)
    return update(project_id, scenes=tightened, estimate=estimate, target=target,
                  message="Script tightened to fit the target length.")


def template_script(brief: dict) -> dict:
    """Deterministic UGC script used when no LLM key is configured."""
    brief = normalize_brief(brief)
    product = brief["product"] or "this"
    audience = brief["audience"] or "people like me"
    pain = brief["pain"] or "the same problem every day"
    offer = brief["offer"] or f"Try {product} today"
    hinglish = brief["language"] == "hinglish"
    if brief["custom_script"]:
        parsed = parse_custom_script(brief["custom_script"], brief)
        scenes = parsed["scenes"]
        return {
            "source": parsed["source"],
            "hook": scenes[0]["line"],
            "cta": offer,
            "caption": f"{scenes[0]['line']} {offer}",
            "hashtags": ["#ugc", "#ad"],
            "scenes": scenes,
            "estimate": parsed["estimate"],
            "target": brief["length"],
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
    estimate = script.get("estimate") or estimate_seconds(script["scenes"])
    target = int(project["brief"].get("length") or 30)
    warning = ""
    if estimate > target * 1.25:
        warning = f"Spoken script is about {estimate:.0f}s, longer than the {target}s target."
    return update(project_id, script={k: script[k] for k in ("source", "hook", "cta", "caption", "hashtags")},
                  scenes=script["scenes"], title=project["brief"].get("product") or script["hook"][:80],
                  status="scripted", message=warning or "Script ready", estimate=estimate, target=target)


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
