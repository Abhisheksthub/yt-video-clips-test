"""Free trend research: Google Trends daily RSS + Google News RSS. No API keys."""
from __future__ import annotations

import html
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ReelForge/1.0"}
_cache: dict[tuple, tuple[float, list]] = {}
TTL = 3600


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _cached(key: tuple):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    return None


def get_trends(geo: str = "IN", limit: int = 20) -> list[dict]:
    """Currently trending searches in a country: [{title, traffic, news:[...]}]."""
    key = ("trends", geo)
    cached = _cached(key)
    if cached is not None:
        return cached
    urls = [
        f"https://trends.google.com/trending/rss?geo={geo}",
        f"https://trends.google.com/trends/trendingsearches/daily/rss?geo={geo}",
    ]
    for url in urls:
        try:
            r = httpx.get(url, headers=UA, timeout=15, follow_redirects=True)
            r.raise_for_status()
            root = ET.fromstring(r.content)
        except Exception:
            continue
        items: list[dict] = []
        for it in root.iter("item"):
            d = {"title": "", "traffic": "", "news": []}
            for ch in it:
                name = _local(ch.tag)
                if name == "title":
                    d["title"] = html.unescape((ch.text or "").strip())
                elif name == "approx_traffic":
                    d["traffic"] = (ch.text or "").strip()
                elif name == "news_item":
                    for sub in ch:
                        if _local(sub.tag) == "news_item_title":
                            d["news"].append(html.unescape((sub.text or "").strip()))
            if d["title"]:
                items.append(d)
        if items:
            items = items[:limit]
            _cache[key] = (time.time(), items)
            return items
    return []


_STOP = set("the a an and or of to in on for with is are was were be this that it you your how why what i we my our at by from as".split())


def topic_keywords(meta: dict, niche: str = "") -> list[str]:
    """Pick up to 3 search phrases describing the video's topic."""
    out: list[str] = []
    for part in re.split(r"[,\n]", niche or ""):
        if part.strip():
            out.append(part.strip())
    for tag in meta.get("tags", [])[:4]:
        if tag and tag.lower() not in [o.lower() for o in out]:
            out.append(tag)
    title_words = [w for w in re.findall(r"[\w']+", meta.get("title", "")) if w.lower() not in _STOP]
    if title_words:
        out.append(" ".join(title_words[:5]))
    return out[:3]


def topic_news(queries: list[str], geo: str = "IN", per_query: int = 5) -> list[str]:
    """Fresh headlines about the video's topic (Google News RSS)."""
    headlines: list[str] = []
    for q in queries:
        key = ("news", geo, q.lower())
        cached = _cached(key)
        if cached is None:
            url = (
                f"https://news.google.com/rss/search?q={quote_plus(q)}"
                f"&hl=en-{geo}&gl={geo}&ceid={geo}:en"
            )
            titles: list[str] = []
            try:
                r = httpx.get(url, headers=UA, timeout=15, follow_redirects=True)
                r.raise_for_status()
                root = ET.fromstring(r.content)
                for it in root.iter("item"):
                    t = it.find("title")
                    if t is not None and t.text:
                        titles.append(re.sub(r"\s+-\s+[^-]+$", "", html.unescape(t.text.strip())))
                    if len(titles) >= per_query:
                        break
            except Exception:
                titles = []
            _cache[key] = (time.time(), titles)
            cached = titles
        headlines.extend(cached)
    seen, uniq = set(), []
    for h in headlines:
        if h.lower() not in seen:
            seen.add(h.lower())
            uniq.append(h)
    return uniq[:15]
