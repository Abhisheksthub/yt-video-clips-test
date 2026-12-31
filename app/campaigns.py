"""Content campaigns: strategy, posting calendar, post status, and exports."""
from __future__ import annotations

import copy
import csv
import io
import json
import re
import shutil
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import jobs, library, llm, ugc
from .config import settings

_lock = threading.RLock()
ID_RE = re.compile(r"^[0-9a-f]{12}$")
STATUSES = ("idea", "scripted", "filmed", "edited", "scheduled", "posted")
FREQUENCIES = ("daily", "weekly", "weekdays", "per_day")
FORMATS = ("talking-head", "ugc", "clip", "carousel")
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
BATCH = 7


def campaigns_dir() -> Path:
    d = settings.data_dir / "campaigns"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(campaign_id: str) -> Path:
    if not ID_RE.match(campaign_id):
        raise ValueError("bad campaign id")
    folder = campaigns_dir() / campaign_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "campaign.json"


def _read(campaign_id: str) -> dict | None:
    path = campaigns_dir() / campaign_id / "campaign.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(campaign: dict) -> None:
    path = _path(campaign["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(campaign, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def get(campaign_id: str) -> dict | None:
    with _lock:
        item = _read(campaign_id)
        return copy.deepcopy(item) if item else None


def list_campaigns(include_archived: bool = False) -> list[dict]:
    items = []
    for path in campaigns_dir().glob("*/campaign.json"):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if item.get("archived") and not include_archived:
            continue
        posts = item.get("posts") or []
        posted = sum(1 for p in posts if p.get("status") == "posted")
        items.append({
            "id": item["id"],
            "name": item.get("name") or "Untitled campaign",
            "archived": bool(item.get("archived")),
            "start": item.get("start") or "",
            "end": item.get("end") or "",
            "posts": len(posts),
            "posted": posted,
            "updated": item.get("updated") or 0,
        })
    items.sort(key=lambda c: c.get("updated") or 0, reverse=True)
    return items


def _parse_date(value: str, fallback: date) -> date:
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        return fallback


def normalize(raw: dict) -> dict:
    today = date.today()
    duration = int(raw.get("duration") or 30)
    if duration not in (7, 14, 30, 60, 90) and not raw.get("start"):
        duration = 30
    start = _parse_date(raw.get("start") or "", today)
    if raw.get("end"):
        end = _parse_date(raw.get("end"), start + timedelta(days=max(duration, 1) - 1))
    else:
        end = start + timedelta(days=max(duration, 1) - 1)
    if end < start:
        end = start
    frequency = str(raw.get("frequency") or "daily")
    if frequency not in FREQUENCIES:
        frequency = "daily"
    weekdays = []
    for day in raw.get("weekdays") or []:
        name = str(day).strip().lower()[:3]
        if name in WEEKDAY_NAMES and name not in weekdays:
            weekdays.append(name)
    if frequency == "weekdays" and not weekdays:
        weekdays = ["mon", "wed", "fri"]
    language = str(raw.get("language") or "en").lower()
    if language not in ("en", "hinglish"):
        language = "en"
    platforms = [str(p) for p in (raw.get("platforms") or ["instagram"]) if str(p).strip()] or ["instagram"]
    mix = [str(m) for m in (raw.get("content_mix") or ["talking-head", "ugc", "clip"]) if str(m).strip()]
    return {
        "name": str(raw.get("name") or "Untitled campaign").strip()[:120],
        "niche": str(raw.get("niche") or "").strip()[:160],
        "goal": str(raw.get("goal") or "").strip()[:240],
        "audience": str(raw.get("audience") or "").strip()[:200],
        "duration": (end - start).days + 1,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "frequency": frequency,
        "posts_per_week": max(1, min(7, int(raw.get("posts_per_week") or 3))),
        "weekdays": weekdays,
        "posts_per_day": max(1, min(4, int(raw.get("posts_per_day") or 1))),
        "platforms": platforms[:6],
        "content_mix": mix[:6] or ["talking-head"],
        "language": language,
        "tone": str(raw.get("tone") or "friendly").strip()[:40],
        "notes": str(raw.get("notes") or "").strip()[:2000],
    }


def schedule_dates(spec: dict) -> list[str]:
    """Return one ISO date per planned post."""
    start = _parse_date(spec["start"], date.today())
    end = _parse_date(spec["end"], start)
    frequency = spec.get("frequency") or "daily"
    per_day = int(spec.get("posts_per_day") or 1) if frequency == "per_day" else 1
    wanted = set(spec.get("weekdays") or [])
    weekly_target = int(spec.get("posts_per_week") or 3)
    dates = []
    day = start
    week_counts: dict[tuple[int, int], int] = {}
    while day <= end:
        include = False
        if frequency == "daily" or frequency == "per_day":
            include = True
        elif frequency == "weekdays":
            include = WEEKDAY_NAMES[day.weekday()] in wanted
        elif frequency == "weekly":
            key = day.isocalendar()[:2]
            used = week_counts.get(key, 0)
            # Spread posts across the week: Mon, Wed, Fri, then remaining days.
            order = [0, 2, 4, 1, 3, 5, 6]
            rank = order.index(day.weekday())
            include = used < weekly_target and rank < weekly_target
            if include:
                week_counts[key] = used + 1
        if include:
            dates.extend([day.isoformat()] * per_day)
        day += timedelta(days=1)
    return dates


def _pillars(spec: dict) -> list[str]:
    niche = spec.get("niche") or "the topic"
    return [f"{niche} basics", "Mistakes to avoid", "A simple routine", "Proof and progress", "Offer and next step"]


def template_strategy(spec: dict) -> dict:
    pillars = _pillars(spec)
    hinglish = spec.get("language") == "hinglish"
    return {
        "source": "template",
        "positioning": f"{spec.get('name')}: {spec.get('goal') or 'show up consistently'} for {spec.get('audience') or 'the audience'}.",
        "pillars": pillars,
        "weekly_themes": [f"Week theme: {p}" for p in pillars],
        "hook_styles": ["A direct question", "A costly mistake", "A before-and-after"] if not hinglish
        else ["Seedha sawaal", "Ek costly mistake", "Pehle aur baad"],
        "cta_plan": spec.get("goal") or "Ask viewers to follow for the next post.",
        "hashtag_sets": [["#reels", "#challenge"], ["#" + re.sub(r"[^\w]", "", spec.get("niche") or "content")[:24] or "tips"]],
    }


def template_post(spec: dict, strategy: dict, day_number: int, when: str, index: int) -> dict:
    pillars = strategy.get("pillars") or _pillars(spec)
    pillar = pillars[index % len(pillars)]
    mix = spec.get("content_mix") or ["talking-head"]
    fmt = mix[index % len(mix)]
    if fmt not in FORMATS:
        fmt = "talking-head"
    niche = spec.get("niche") or spec.get("name") or "this"
    hinglish = spec.get("language") == "hinglish"
    if hinglish:
        hook = f"Day {day_number}: {niche} mein yeh galti mat karna."
        script = f"{hook} Aaj ka focus {pillar} hai. Ek simple step try karo, phir kal wapas aana."
        caption = f"Day {day_number} of {spec.get('name')}. {spec.get('goal') or ''}".strip()
    else:
        hook = f"Day {day_number}: stop making this {niche} mistake."
        script = f"{hook} Today's focus is {pillar}. Try one simple step, then come back tomorrow."
        caption = f"Day {day_number} of {spec.get('name')}. {spec.get('goal') or ''}".strip()
    tags = (strategy.get("hashtag_sets") or [["#reels"]])[index % len(strategy.get("hashtag_sets") or [["#reels"]])]
    return {
        "id": jobs.new_id(),
        "date": when,
        "day_number": day_number,
        "pillar": pillar,
        "title": f"Day {day_number}: {pillar}",
        "hook": hook,
        "script": script,
        "caption": caption[:2200],
        "hashtags": tags[: settings.max_hashtags],
        "format": fmt,
        "notes": f"Film a talking-head open, then B-roll that shows {pillar}.",
        "status": "scripted",
        "saved_id": "",
        "ugc_id": "",
        "job_id": "",
        "clip_id": "",
        "thumb_url": "",
    }


def _llm_strategy(spec: dict) -> dict | None:
    if settings.llm_provider == "none":
        return None
    try:
        data = llm.complete_json(
            "Plan a short-form content campaign. Return JSON with positioning, pillars, weekly_themes, hook_styles, cta_plan, hashtag_sets. "
            "pillars, weekly_themes, hook_styles are arrays of strings. hashtag_sets is an array of string arrays. No invented statistics.",
            json.dumps(spec, ensure_ascii=False),
        )
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("positioning"):
        return None
    base = template_strategy(spec)
    for key in ("positioning", "cta_plan"):
        if data.get(key):
            base[key] = str(data[key])[:500]
    for key in ("pillars", "weekly_themes", "hook_styles"):
        if isinstance(data.get(key), list) and data[key]:
            base[key] = [str(x)[:160] for x in data[key][:8]]
    if isinstance(data.get("hashtag_sets"), list) and data["hashtag_sets"]:
        base["hashtag_sets"] = [[str(t) for t in group][: settings.max_hashtags] for group in data["hashtag_sets"][:6] if isinstance(group, list)]
    base["source"] = settings.llm_provider
    return base


def _llm_batch(spec: dict, strategy: dict, slots: list[dict]) -> list[dict] | None:
    if settings.llm_provider == "none":
        return None
    try:
        data = llm.complete_json(
            "Write short-form posts for a content calendar. Return JSON {posts:[...]} with one object per requested slot, same order. "
            "Each post has title, hook, script, caption, hashtags, format, notes, pillar. format is talking-head, ugc, clip, or carousel. "
            "script is a short spoken script. No invented statistics or guarantees.",
            json.dumps({"campaign": spec, "strategy": strategy, "slots": slots}, ensure_ascii=False),
        )
    except Exception:
        return None
    posts = data.get("posts") if isinstance(data, dict) else None
    if not isinstance(posts, list) or len(posts) < len(slots):
        return None
    return posts


def generate(campaign_id: str) -> dict:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    spec = normalize(campaign)
    strategy = _llm_strategy(spec) or template_strategy(spec)
    dates = schedule_dates(spec)
    posts = []
    start = _parse_date(spec["start"], date.today())
    for offset in range(0, len(dates), BATCH):
        chunk = dates[offset:offset + BATCH]
        slots = []
        for i, when in enumerate(chunk):
            day_number = (_parse_date(when, start) - start).days + 1
            slots.append({"date": when, "day_number": day_number, "index": offset + i})
        generated = _llm_batch(spec, strategy, slots)
        for i, slot in enumerate(slots):
            post = template_post(spec, strategy, slot["day_number"], slot["date"], slot["index"])
            if generated and isinstance(generated[i], dict):
                item = generated[i]
                for key in ("title", "hook", "script", "caption", "notes", "pillar"):
                    if item.get(key):
                        post[key] = str(item[key])[:2200]
                if isinstance(item.get("hashtags"), list) and item["hashtags"]:
                    post["hashtags"] = [str(t) for t in item["hashtags"]][: settings.max_hashtags]
                if item.get("format") in FORMATS:
                    post["format"] = item["format"]
            posts.append(post)
    return update(campaign_id, strategy=strategy, posts=posts, status="planned")


def create(raw: dict) -> dict:
    spec = normalize(raw)
    now = time.time()
    campaign = {
        "id": jobs.new_id(),
        **spec,
        "archived": False,
        "status": "draft",
        "strategy": {},
        "posts": [],
        "created": now,
        "updated": now,
    }
    with _lock:
        _write(campaign)
    return copy.deepcopy(campaign)


def update(campaign_id: str, **fields) -> dict:
    with _lock:
        campaign = _read(campaign_id)
        if not campaign:
            raise KeyError(campaign_id)
        campaign.update(fields)
        campaign["updated"] = time.time()
        _write(campaign)
        return copy.deepcopy(campaign)


def save_brief(campaign_id: str, raw: dict) -> dict:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    spec = normalize({**campaign, **raw})
    return update(campaign_id, **spec)


def _post(campaign: dict, post_id: str) -> dict:
    post = next((p for p in campaign.get("posts") or [] if p.get("id") == post_id), None)
    if not post:
        raise KeyError(post_id)
    return post


def update_post(campaign_id: str, post_id: str, fields: dict) -> dict:
    with _lock:
        campaign = _read(campaign_id)
        if not campaign:
            raise KeyError(campaign_id)
        post = _post(campaign, post_id)
        for key in ("title", "hook", "script", "caption", "notes", "pillar", "format", "date"):
            if key in fields and fields[key] is not None:
                post[key] = str(fields[key])[:2200]
        if "hashtags" in fields and isinstance(fields["hashtags"], list):
            post["hashtags"] = [str(t) for t in fields["hashtags"]][: settings.max_hashtags]
        if "status" in fields:
            status = str(fields["status"])
            if status not in STATUSES:
                raise ValueError("Unknown status")
            post["status"] = status
        if "date" in fields:
            start = _parse_date(campaign["start"], date.today())
            post["day_number"] = (_parse_date(post["date"], start) - start).days + 1
        campaign["updated"] = time.time()
        _write(campaign)
        return copy.deepcopy(campaign)


def regenerate_post(campaign_id: str, post_id: str) -> dict:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    post = _post(campaign, post_id)
    spec = normalize(campaign)
    strategy = campaign.get("strategy") or template_strategy(spec)
    fresh = template_post(spec, strategy, post.get("day_number") or 1, post.get("date") or spec["start"], post.get("day_number") or 1)
    generated = _llm_batch(spec, strategy, [{"date": post["date"], "day_number": post.get("day_number"), "index": 0}])
    if generated and isinstance(generated[0], dict):
        item = generated[0]
        for key in ("title", "hook", "script", "caption", "notes", "pillar"):
            if item.get(key):
                fresh[key] = str(item[key])[:2200]
    fresh["id"] = post_id
    fresh["status"] = "scripted"
    fresh["saved_id"] = post.get("saved_id") or ""
    fresh["ugc_id"] = post.get("ugc_id") or ""
    posts = [fresh if p["id"] == post_id else p for p in campaign["posts"]]
    return update(campaign_id, posts=posts)


def duplicate_post(campaign_id: str, post_id: str) -> dict:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    post = copy.deepcopy(_post(campaign, post_id))
    post["id"] = jobs.new_id()
    post["title"] = (post.get("title") or "Post") + " copy"
    post["status"] = "idea"
    post["saved_id"] = ""
    post["thumb_url"] = ""
    posts = campaign["posts"]
    idx = next(i for i, p in enumerate(posts) if p["id"] == post_id)
    posts.insert(idx + 1, post)
    return update(campaign_id, posts=posts)


def delete_post(campaign_id: str, post_id: str) -> dict:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    posts = [p for p in campaign["posts"] if p["id"] != post_id]
    if len(posts) == len(campaign["posts"]):
        raise KeyError(post_id)
    return update(campaign_id, posts=posts)


def attach_saved(campaign_id: str, post_id: str, saved_id: str) -> dict:
    saved = library.get(saved_id)
    if not saved:
        raise KeyError(saved_id)
    campaign = update_post(campaign_id, post_id, {})
    with _lock:
        campaign = _read(campaign_id)
        post = _post(campaign, post_id)
        post["saved_id"] = saved_id
        post["job_id"] = saved.get("job_id") or ""
        post["clip_id"] = saved.get("clip_id") or ""
        post["thumb_url"] = saved.get("thumb_url") or ""
        if post.get("status") in ("idea", "scripted", "filmed"):
            post["status"] = "edited"
        campaign["updated"] = time.time()
        _write(campaign)
        return copy.deepcopy(campaign)


def handoff_ugc(campaign_id: str, post_id: str) -> dict:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    post = _post(campaign, post_id)
    project = ugc.create({
        "product": campaign.get("name") or post.get("title") or "Campaign ad",
        "audience": campaign.get("audience") or "",
        "pain": campaign.get("goal") or post.get("hook") or "",
        "offer": (campaign.get("strategy") or {}).get("cta_plan") or campaign.get("goal") or "",
        "tone": campaign.get("tone") or "friendly",
        "language": campaign.get("language") or "en",
        "length": 30,
        "custom_script": post.get("script") or post.get("hook") or "",
    })
    ugc.generate_script(project["id"])
    with _lock:
        campaign = _read(campaign_id)
        target = _post(campaign, post_id)
        target["ugc_id"] = project["id"]
        if target.get("status") == "idea":
            target["status"] = "scripted"
        campaign["updated"] = time.time()
        _write(campaign)
    return {"campaign": get(campaign_id), "ugc": ugc.get(project["id"])}


def sync_saved(job_id: str, clip_id: str, saved: dict) -> None:
    """When a linked render lands in Saved Videos, mark matching posts Edited."""
    if not saved:
        return
    for path in campaigns_dir().glob("*/campaign.json"):
        try:
            campaign = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        changed = False
        for post in campaign.get("posts") or []:
            if post.get("job_id") == job_id and post.get("clip_id") == clip_id:
                post["saved_id"] = saved.get("id") or post.get("saved_id") or ""
                post["thumb_url"] = saved.get("thumb_url") or ""
                if post.get("status") in ("idea", "scripted", "filmed"):
                    post["status"] = "edited"
                changed = True
        if changed:
            campaign["updated"] = time.time()
            with _lock:
                _write(campaign)


def export_csv(campaign_id: str) -> str:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["date", "day", "status", "pillar", "format", "title", "hook", "script", "caption", "hashtags", "notes"])
    for post in campaign.get("posts") or []:
        writer.writerow([
            post.get("date"), post.get("day_number"), post.get("status"), post.get("pillar"), post.get("format"),
            post.get("title"), post.get("hook"), post.get("script"), post.get("caption"),
            " ".join(post.get("hashtags") or []), post.get("notes"),
        ])
    return buf.getvalue()


def export_markdown(campaign_id: str) -> str:
    campaign = get(campaign_id)
    if not campaign:
        raise KeyError(campaign_id)
    strategy = campaign.get("strategy") or {}
    lines = [f"# {campaign.get('name')}", "", strategy.get("positioning") or "", "", "## Calendar", ""]
    for post in campaign.get("posts") or []:
        lines += [
            f"### {post.get('date')} · Day {post.get('day_number')} · {post.get('title')}",
            f"- Status: {post.get('status')}",
            f"- Pillar: {post.get('pillar')}",
            f"- Format: {post.get('format')}",
            f"- Hook: {post.get('hook')}",
            "",
            post.get("script") or "",
            "",
            post.get("caption") or "",
            " ".join(post.get("hashtags") or []),
            "",
            post.get("notes") or "",
            "",
        ]
    return "\n".join(lines)


def unlink_saved(saved_id: str) -> None:
    for path in campaigns_dir().glob("*/campaign.json"):
        try:
            campaign = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        changed = False
        for post in campaign.get("posts") or []:
            if post.get("saved_id") == saved_id:
                post["saved_id"] = ""
                post["thumb_url"] = ""
                post["job_id"] = ""
                post["clip_id"] = ""
                changed = True
        if changed:
            campaign["updated"] = time.time()
            with _lock:
                _write(campaign)


def mark_posted_for_saved(saved_id: str) -> None:
    for path in campaigns_dir().glob("*/campaign.json"):
        try:
            campaign = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        changed = False
        for post in campaign.get("posts") or []:
            if post.get("saved_id") == saved_id and post.get("status") != "posted":
                post["status"] = "posted"
                changed = True
        if changed:
            campaign["updated"] = time.time()
            with _lock:
                _write(campaign)


def delete(campaign_id: str) -> None:
    folder = campaigns_dir() / campaign_id
    if not folder.exists():
        raise KeyError(campaign_id)
    shutil.rmtree(folder)
