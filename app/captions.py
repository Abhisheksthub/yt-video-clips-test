"""Kinetic captions: 1-3 word chunks, spring pop-in, keyword color, highlight box."""
from __future__ import annotations

import re
from pathlib import Path

from . import motion
from .config import BASE_DIR

FONT_DIR = BASE_DIR / "assets" / "fonts"

PRESETS = {
    "explainer": {
        "font": "Inter-Bold.ttf",
        "size": 64,
        "fill": (255, 255, 255, 255),
        "accent": (37, 99, 235, 255),
        "stroke": (15, 23, 42, 180),
        "upper": False,
        "highlight": True,
        "y": 1380,
    },
    "hormozi": {
        "font": "Montserrat-ExtraBold.ttf",
        "size": 78,
        "fill": (255, 255, 255, 255),
        "accent": (255, 214, 0, 255),
        "stroke": (0, 0, 0, 230),
        "upper": True,
        "highlight": False,
        "y": 1320,
    },
    "luxe": {
        "font": "Montserrat-Bold.ttf",
        "size": 70,
        "fill": (255, 244, 230, 255),
        "accent": (232, 122, 46, 255),
        "stroke": (42, 24, 16, 220),
        "upper": False,
        "highlight": True,
        "y": 1360,
    },
}

STOP = {"the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "it", "this", "that"}


def font_path(name: str) -> Path:
    path = FONT_DIR / name
    if path.is_file():
        return path
    fallback = FONT_DIR / "Inter-Bold.ttf"
    return fallback if fallback.is_file() else path


def chunk_words(words: list[dict], max_words: int = 3) -> list[list[dict]]:
    """Group word timestamps into phrase-aware chunks of at most 3 words."""
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    for word in words:
        token = (word.get("word") or "").strip()
        if not token:
            continue
        if cur and (len(cur) >= max_words or _break_before(cur[-1], word)):
            chunks.append(cur)
            cur = []
        cur.append(word)
        if token.endswith((".", "?", "!", ",", ";", ":")) and cur:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def _break_before(prev: dict, word: dict) -> bool:
    gap = float(word.get("start") or 0) - float(prev.get("end") or 0)
    return gap > 0.45


def keywords(words: list[dict], extra: list[str] | None = None) -> set[str]:
    found = {re.sub(r"[^\w']", "", w).lower() for w in (extra or []) if w}
    for word in words:
        token = re.sub(r"[^\w']", "", word.get("word") or "")
        if not token or token.lower() in STOP:
            continue
        if token[:1].isupper() or any(ch.isdigit() for ch in token) or len(token) >= 7:
            found.add(token.lower())
    return found


def render_overlay(words: list[dict], duration: float, dest: Path, preset: str = "explainer",
                   emphasis: list[str] | None = None, highlight: bool | None = None,
                   fps: int = 30, size: tuple[int, int] = (1080, 1920)) -> Path:
    """Write a transparent caption movie. Requires Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    spec = dict(PRESETS.get(preset) or PRESETS["explainer"])
    if highlight is not None:
        spec["highlight"] = highlight
    font = ImageFont.truetype(str(font_path(spec["font"])), int(spec["size"]))
    keys = keywords(words, emphasis)
    chunks = chunk_words(words)
    width, height = size
    frames_dir = dest.parent / (dest.stem + "-frames")
    frames_dir.mkdir(parents=True, exist_ok=True)
    n = max(1, int(round(duration * fps)))
    active_box = None
    for i in range(n):
        t = i / fps
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        chunk = _chunk_at(chunks, t)
        if chunk:
            local = t - float(chunk[0]["start"])
            scale = motion.spring_scale(local, start=0.8, peak_hold=1.0)
            labels = []
            for word in chunk:
                raw = (word.get("word") or "").strip(",.;:")
                label = raw.upper() if spec["upper"] else raw
                key = re.sub(r"[^\w']", "", raw).lower()
                labels.append((label, key in keys))
            text = " ".join(label for label, _ in labels)
            box = draw.textbbox((0, 0), text, font=font)
            tw, th = box[2] - box[0], box[3] - box[1]
            x = (width - tw) / 2
            y = spec["y"]
            target = (x - 28, y - 18, x + tw + 28, y + th + 22)
            if spec["highlight"]:
                active_box = _morph(active_box, target, 0.28)
                _round_box(draw, active_box, spec["accent"])
            # Draw each word so keywords can take the accent color.
            cursor = x
            for label, hot in labels:
                color = spec["accent"] if hot else spec["fill"]
                _draw_scaled(image, label, font, cursor, y, scale, color, spec["stroke"])
                cursor += draw.textlength(label + " ", font=font)
        image.save(frames_dir / f"{i:05d}.png")
    _encode_overlay(frames_dir, dest, fps)
    return dest


def _chunk_at(chunks: list[list[dict]], t: float) -> list[dict] | None:
    for chunk in chunks:
        start = float(chunk[0]["start"])
        end = float(chunk[-1]["end"]) + 0.08
        if start <= t <= end:
            return chunk
    return None


def _morph(current, target, amount: float):
    if current is None:
        return target
    return tuple(c + (n - c) * amount for c, n in zip(current, target))


def _round_box(draw, box, color) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle((x0, y0, x1, y1), radius=18, outline=color, width=6)
    handle = 10
    for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
        draw.rectangle((x - handle / 2, y - handle / 2, x + handle / 2, y + handle / 2), fill=color)


def _draw_scaled(base, text, font, x, y, scale, fill, stroke) -> None:
    from PIL import Image, ImageDraw
    # Render the word, then scale it around its own origin for the pop.
    pad = 16
    probe = ImageDraw.Draw(base)
    box = probe.textbbox((0, 0), text, font=font)
    w, h = max(1, box[2] - box[0]), max(1, box[3] - box[1])
    layer = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.text((pad, pad), text, font=font, fill=fill, stroke_width=3, stroke_fill=stroke)
    if abs(scale - 1) > 0.01:
        nw, nh = max(1, int(layer.width * scale)), max(1, int(layer.height * scale))
        layer = layer.resize((nw, nh), Image.Resampling.BICUBIC)
    base.alpha_composite(layer, (int(x - pad * scale), int(y - pad * scale)))


def _encode_overlay(frames_dir: Path, dest: Path, fps: int) -> None:
    import subprocess
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["ffmpeg", "-y", "-framerate", str(fps), "-i", str(frames_dir / "%05d.png"),
         "-c:v", "qtrle", "-pix_fmt", "argb", str(dest)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"caption overlay failed: {proc.stderr[-400:]}")
