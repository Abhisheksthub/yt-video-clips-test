"""Pick viral clip moments and write hooks / captions / hashtags.

With a Gemini or Groq key the LLM does the work, using fresh trend research as context.
Without a key a rule-based heuristic keeps the app usable (lower quality).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Callable

from . import llm
from .config import settings

SYSTEM = """You are a senior short-form video editor and growth strategist for Instagram Reels.
You receive a timestamped transcript of a long YouTube video plus fresh trend research.
Find the moments most likely to earn views, watch-through, shares and saves as standalone Reels.

SELECTION RULES
- Each clip must stand alone: a viewer with zero context understands it and gets a payoff.
- The first 3 seconds must grab attention: a bold claim, surprising fact, concrete number, open loop, strong emotion or a sharp question.
- Start at the beginning of a sentence and end on a complete thought. Prefer a strong last line.
- Skip intros, outros, sponsor reads, housekeeping, "like and subscribe", and rambling.
- Prefer stories, contrarian takes, specific numbers, step-by-step tips, emotional peaks and quotable lines.
- Clips must not overlap and must respect the length limits given.
- Use the trend research only where it genuinely fits what is said. Never invent a connection and never mislead: the hook and caption must be truthful to what the clip actually delivers.

WRITING RULES
- hook: on-screen text for the first 3 seconds, max 10 words, curiosity-driven, plain and punchy.
- caption: 1-3 short lines in the video's own language/register (match Hinglish if the speaker mixes Hindi and English), front-load the hook, end with a question or call to action that invites comments, saves or shares. No hashtags inside the caption.
- hashtags: relevant to the clip, a mix of 1-2 broad and 2-3 niche tags, no spam or banned-style tags.
- score: 0-100 honest estimate of viral potential. Most clips should score between 40 and 85.
- reason: one sentence on why this clip should work.
- trend_angle: which trend or topic it ties into, or an empty string.

Return ONLY JSON in exactly this shape:
{"clips":[{"start":12.4,"end":47.9,"score":78,"hook":"...","title":"...","caption":"...","hashtags":["#tag"],"reason":"...","trend_angle":"..."}]}
start/end are seconds from the start of the video, matching the transcript timestamps."""


# ---------------------------------------------------------------- helpers
def make_windows(segments: list[dict], window_s: int, overlap_s: int = 45) -> list[list[dict]]:
    if not segments:
        return []
    total = segments[-1]["end"]
    wins, t = [], 0.0
    while t < total:
        end = t + window_s
        part = [s for s in segments if s["end"] > t and s["start"] < end]
        if part:
            wins.append(part)
        if end >= total:
            break
        t = end - overlap_s
    return wins


def _lines(segments: list[dict]) -> str:
    return "\n".join(f"[{s['start']:.1f}] {s['text'].strip()}" for s in segments if s["text"].strip())


def _fmt_trends(trends: list[dict]) -> str:
    if not trends:
        return "(unavailable)"
    parts = []
    for t in trends[:15]:
        extra = f" ({t['traffic']})" if t.get("traffic") else ""
        parts.append(t["title"] + extra)
    return "; ".join(parts)


def _user_prompt(window, meta, trends, news, opts, ask) -> str:
    return (
        f"VIDEO TITLE: {meta.get('title', '')}\n"
        f"CHANNEL: {meta.get('channel', '')}\n"
        f"DESCRIPTION: {(meta.get('description') or '')[:500]}\n"
        f"CREATOR NICHE / KEYWORDS: {opts.get('niche') or '(not given)'}\n"
        f"AUDIENCE REGION: {settings.trends_geo}\n"
        f"TRENDING SEARCHES NOW: {_fmt_trends(trends)}\n"
        f"RELATED NEWS HEADLINES: {'; '.join(news) if news else '(none)'}\n"
        f"USER EDIT / STYLE INSTRUCTIONS: {(opts.get('style_prompt') or '').strip() or '(none)'}\n"
        f"Follow those instructions for pacing, hook style, tone and caption vibe. Never invent facts.\n\n"
        f"LIMITS: each clip {opts['min_len']}-{opts['max_len']} seconds. Return up to {ask} best clips. "
        f"Max {settings.max_hashtags} hashtags per clip.\n\n"
        f"TRANSCRIPT (each line starts with its start time in seconds):\n{_lines(window)}"
    )


def _snap(start: float, end: float, segments: list[dict]) -> tuple[float, float]:
    starts = [s["start"] for s in segments]
    ends = [s["end"] for s in segments]
    ns = min(starts, key=lambda x: abs(x - start))
    ne = min(ends, key=lambda x: abs(x - end))
    if ne <= ns:
        ne = end
    return ns, ne


def _fit_length(ns: float, ne: float, segments: list[dict], min_len: float, max_len: float):
    ends = sorted(s["end"] for s in segments if s["end"] > ns)
    if ne - ns > max_len:
        cands = [e for e in ends if e - ns <= max_len]
        ne = cands[-1] if cands else ns + max_len
    if ne - ns < min_len:
        cands = [e for e in ends if min_len <= e - ns <= max_len]
        if cands:
            ne = cands[0]
    return ns, ne


def _clean_tags(tags, limit: int) -> list[str]:
    out, seen = [], set()
    for t in tags or []:
        t = re.sub(r"[^\w]", "", str(t), flags=re.UNICODE)
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        out.append("#" + t)
        if len(out) >= limit:
            break
    return out


def _trim_words(text: str, n: int) -> str:
    words = str(text).split()
    return " ".join(words[:n])


def _overlap(a: dict, b: dict) -> float:
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    shorter = min(a["end"] - a["start"], b["end"] - b["start"])
    return inter / shorter if shorter > 0 else 0.0


def normalize(raw: list[dict], segments: list[dict], opts: dict, source: str) -> list[dict]:
    min_len, max_len = opts["min_len"], opts["max_len"]
    total = segments[-1]["end"]
    clips = []
    for c in raw:
        try:
            start, end = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= start < end <= total + 2):
            continue
        ns, ne = _snap(start, min(end, total), segments)
        ns, ne = _fit_length(ns, ne, segments, min_len, max_len)
        if ne - ns < min_len * 0.7 or ne - ns > max_len + 1:
            continue
        clips.append({
            "start": round(ns, 2),
            "end": round(ne, 2),
            "duration": round(ne - ns, 2),
            "score": int(max(0, min(100, float(c.get("score", 50) or 50)))),
            "hook": _trim_words(c.get("hook") or c.get("title") or "", 12),
            "title": str(c.get("title") or "")[:120],
            "caption": str(c.get("caption") or "").strip()[:1500],
            "hashtags": _clean_tags(c.get("hashtags"), settings.max_hashtags),
            "reason": str(c.get("reason") or "")[:300],
            "trend_angle": str(c.get("trend_angle") or "")[:200],
            "source": source,
        })
    clips.sort(key=lambda c: c["score"], reverse=True)
    kept: list[dict] = []
    for c in clips:
        if all(_overlap(c, k) < 0.3 for k in kept):
            kept.append(c)
    return kept


# -------------------------------------------------------------- heuristic
STRONG = re.compile(
    r"\b(secret|mistake|never|always|stop|truth|nobody|no one|everyone|worst|best|biggest|free|million|billion|"
    r"lakh|crore|how to|why|what if|warning|hack|proof|shocking|insane|crazy|changed my life|rule|simple|"
    r"fastest|\d+\s+(?:ways|tips|steps|reasons|things|mistakes))\b",
    re.I,
)
FILLER = re.compile(r"\b(subscribe|sponsor|sponsored|link in (?:the )?description|welcome back|thanks for watching|"
                    r"smash (?:the )?like|patreon|before we (?:start|begin))\b", re.I)
STOPWORDS = set("""about after again also because being could every first from have here into just like make more most
other over really right same should still such than that their them then there these they thing think this those
through very want were what when where which while with would your you're it's don't""".split())


def heuristic_clips(segments: list[dict], meta: dict, opts: dict) -> list[dict]:
    min_len, max_len = opts["min_len"], opts["max_len"]
    total = segments[-1]["end"]
    cands = []
    for i, first in enumerate(segments):
        j, text_parts = i, []
        while j < len(segments) and segments[j]["end"] - first["start"] <= max_len:
            text_parts.append(segments[j]["text"])
            dur = segments[j]["end"] - first["start"]
            if dur >= min_len:
                text = " ".join(text_parts)
                words = len(text.split())
                score = 0.0
                score += min(5, len(STRONG.findall(text))) * 3
                score += min(3, text.count("?")) * 2
                score += min(4, len(re.findall(r"\d", text)))
                score += min(3, text.count("!"))
                if 2.0 <= words / dur <= 3.6:
                    score += 3
                if STRONG.search(first["text"]) or "?" in first["text"]:
                    score += 4
                if FILLER.search(text):
                    score -= 10
                if first["start"] < 20 or segments[j]["end"] > total - 20:
                    score -= 3
                cands.append((score, first["start"], segments[j]["end"], text, first["text"]))
            j += 1
    cands.sort(key=lambda x: x[0], reverse=True)
    picked: list[dict] = []
    for score, start, end, text, first_text in cands:
        cand = {"start": start, "end": end}
        if any(_overlap(cand, p) >= 0.1 for p in picked):
            continue
        freq = Counter(w for w in re.findall(r"[a-zA-Z]{5,}", text.lower()) if w not in STOPWORDS)
        tags = [t.replace(" ", "") for t in meta.get("tags", [])[:3]] + [w for w, _ in freq.most_common(4)]
        sentences = re.split(r"(?<=[.!?])\s+", text.strip())
        picked.append({
            "start": round(start, 2), "end": round(end, 2), "duration": round(end - start, 2),
            "score": int(max(20, min(75, 40 + score * 2))),
            "hook": _trim_words(re.sub(r"[.!,;:]+$", "", first_text.strip()), 10),
            "title": meta.get("title", "")[:100],
            "caption": (" ".join(sentences[:2])[:220] + "\n\nSave this and share it with someone who needs it."),
            "hashtags": _clean_tags(tags, settings.max_hashtags),
            "reason": "Picked by keyword/pace heuristics (add a Gemini or Groq key for AI-written hooks and trend matching).",
            "trend_angle": "",
            "source": "heuristic",
        })
        if len(picked) >= opts["num_clips"]:
            break
    return picked


# ------------------------------------------------------------------ main
def select_clips(transcript: dict, meta: dict, trends: list[dict], news: list[str], opts: dict,
                 log: Callable[[str], None] = print) -> list[dict]:
    segments = transcript["segments"]
    provider = settings.llm_provider
    n = opts["num_clips"]
    if provider == "none":
        log("No LLM key set - using rule-based clip picking (lower quality).")
        return heuristic_clips(segments, meta, opts)

    window_s = 2400 if provider == "gemini" else 540
    windows = make_windows(segments, window_s)
    ask = min(8, max(3, n * 2)) if len(windows) == 1 else 3
    raw_all: list[dict] = []
    for i, win in enumerate(windows):
        log(f"Asking {provider} for clips (part {i + 1}/{len(windows)})…")
        try:
            raw = llm.complete_json(SYSTEM, _user_prompt(win, meta, trends, news, opts, ask), provider)
        except Exception as exc:  # keep going with other windows
            log(f"LLM call failed: {exc}")
            continue
        items = raw if isinstance(raw, list) else raw.get("clips", [])
        raw_all.extend(x for x in items if isinstance(x, dict))

    clips = normalize(raw_all, segments, opts, provider)
    if not clips:
        log("LLM returned no usable clips - falling back to heuristics.")
        return heuristic_clips(segments, meta, opts)
    return clips[:n]


FULL_SYSTEM = """You package a complete talking video as one Instagram Reel.
Write an on-screen hook, caption and hashtags that match the transcript and any user style instructions.
Never invent facts. Match the speaker's language/register.

Return ONLY JSON:
{"hook":"...","title":"...","caption":"...","hashtags":["#tag"],"reason":"...","trend_angle":"...","score":70}

- hook: max 10 words, curiosity-driven, plain and punchy, for the first 3 seconds.
- caption: 1-3 short lines, front-load the hook, end with a question or call to action. No hashtags inside the caption.
- hashtags: a mix of broad and niche tags.
- score: 0-100 honest estimate of viral potential.
"""


def _full_user_prompt(transcript: dict, meta: dict, trends: list[dict], news: list[str], opts: dict) -> str:
    return (
        f"VIDEO TITLE: {meta.get('title', '')}\n"
        f"CREATOR NICHE / KEYWORDS: {opts.get('niche') or '(not given)'}\n"
        f"AUDIENCE REGION: {settings.trends_geo}\n"
        f"TRENDING SEARCHES NOW: {_fmt_trends(trends)}\n"
        f"RELATED NEWS HEADLINES: {'; '.join(news) if news else '(none)'}\n"
        f"USER EDIT / STYLE INSTRUCTIONS: {(opts.get('style_prompt') or '').strip() or '(none)'}\n"
        f"Max {settings.max_hashtags} hashtags.\n\n"
        f"TRANSCRIPT:\n{_lines(transcript.get('segments') or [])}"
    )


def heuristic_full_copy(transcript: dict, meta: dict, opts: dict) -> dict:
    segments = transcript.get("segments") or []
    text = " ".join(s.get("text", "") for s in segments).strip()
    first = (segments[0]["text"] if segments else meta.get("title") or "Watch this").strip()
    sentences = re.split(r"(?<=[.!?])\s+", text) if text else [first]
    freq = Counter(w for w in re.findall(r"[a-zA-Z]{5,}", text.lower()) if w not in STOPWORDS)
    tags = [t.replace(" ", "") for t in meta.get("tags", [])[:3]] + [w for w, _ in freq.most_common(4)]
    hook = (opts.get("hook") or "").strip() or _trim_words(re.sub(r"[.!,;:]+$", "", first), 10)
    caption = (opts.get("caption") or "").strip() or (
        (" ".join(sentences[:2])[:220] + "\n\nSave this and share it with someone who needs it.") if sentences else ""
    )
    hashtags = opts.get("hashtags") or _clean_tags(tags, settings.max_hashtags)
    if isinstance(hashtags, str):
        hashtags = _clean_tags(hashtags.split(), settings.max_hashtags)
    return {
        "hook": _trim_words(hook, 12),
        "title": str(meta.get("title") or "")[:120],
        "caption": caption[:1500],
        "hashtags": _clean_tags(hashtags, settings.max_hashtags),
        "reason": "Full-video Reel edit.",
        "trend_angle": "",
        "score": 70,
        "source": "heuristic",
    }


def write_full_copy(transcript: dict, meta: dict, trends: list[dict], news: list[str], opts: dict,
                    log: Callable[[str], None] = print) -> dict:
    """Hook / caption / hashtags for a single full-length Reel. User-provided fields win."""
    base = heuristic_full_copy(transcript, meta, opts)
    provider = settings.llm_provider
    if provider != "none":
        try:
            log(f"Asking {provider} to write the Reel hook and caption…")
            raw = llm.complete_json(FULL_SYSTEM, _full_user_prompt(transcript, meta, trends, news, opts), provider)
            if isinstance(raw, dict):
                if raw.get("hook"):
                    base["hook"] = _trim_words(raw["hook"], 12)
                if raw.get("caption"):
                    base["caption"] = str(raw["caption"]).strip()[:1500]
                if raw.get("hashtags"):
                    base["hashtags"] = _clean_tags(raw.get("hashtags"), settings.max_hashtags)
                if raw.get("title"):
                    base["title"] = str(raw["title"])[:120]
                if raw.get("reason"):
                    base["reason"] = str(raw["reason"])[:300]
                if raw.get("trend_angle"):
                    base["trend_angle"] = str(raw["trend_angle"])[:200]
                try:
                    base["score"] = int(max(0, min(100, float(raw.get("score", 70) or 70))))
                except (TypeError, ValueError):
                    pass
                base["source"] = provider
        except Exception as exc:
            log(f"LLM copy failed ({exc}); using a simple hook and caption.")

    if (opts.get("hook") or "").strip():
        base["hook"] = _trim_words(opts["hook"].strip(), 12)
    if (opts.get("caption") or "").strip():
        base["caption"] = str(opts["caption"]).strip()[:1500]
    if opts.get("hashtags"):
        tags = opts["hashtags"]
        if isinstance(tags, str):
            tags = tags.split()
        base["hashtags"] = _clean_tags(tags, settings.max_hashtags)
    if not opts.get("hook_overlay", True) and not (opts.get("hook") or "").strip():
        # Keep the written hook for Instagram packaging even if the overlay is off.
        pass
    return base
