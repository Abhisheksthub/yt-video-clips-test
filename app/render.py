"""FFmpeg rendering: trim -> 9:16 reframe -> animated captions + hook overlay -> H.264/AAC."""
from __future__ import annotations

import json
import statistics
import subprocess
import textwrap
from pathlib import Path

from .config import settings

W, H = 1080, 1920
YELLOW = "&H0000D6FF&"  # ASS colours are BGR


def probe(path: Path) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr[-300:]}")
    data = json.loads(proc.stdout)
    stream = data["streams"][0]
    return {"width": int(stream["width"]), "height": int(stream["height"]),
            "duration": float(data["format"]["duration"])}


# --------------------------------------------------------------- words
def _fake_words(seg: dict) -> list[dict]:
    toks = seg["text"].split()
    if not toks:
        return []
    step = (seg["end"] - seg["start"]) / len(toks)
    return [{"word": t, "start": seg["start"] + i * step, "end": seg["start"] + (i + 1) * step}
            for i, t in enumerate(toks)]


def clip_words(segments: list[dict], start: float, end: float) -> list[dict]:
    out = []
    for s in segments:
        if s["end"] < start or s["start"] > end:
            continue
        for w in (s.get("words") or _fake_words(s)):
            if w["start"] >= start - 0.05 and w["end"] <= end + 0.3:
                out.append(w)
    return out


# ----------------------------------------------------------------- ASS
def _ts(t: float) -> str:
    t = max(t, 0.0)
    h, m, s = int(t // 3600), int(t % 3600 // 60), t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_ass(words: list[dict], hook: str, clip_start: float, duration: float) -> str:
    font = settings.caption_font
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},80,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,70,70,430,1
Style: Hook,{font},70,&H00000000,&H000000FF,{YELLOW[:-1]},&H00000000,-1,0,0,0,100,100,0,0,3,22,0,8,70,70,250,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    if hook.strip():
        wrapped = "\\N".join(textwrap.wrap(_esc(hook.strip()).upper(), width=18)[:4])
        events.append(f"Dialogue: 1,{_ts(0)},{_ts(min(3.4, duration))},Hook,,0,0,0,,{{\\fad(150,300)}}{wrapped}")

    # Group words into short on-screen chunks that always fit the width (<=15 letters, <=3 words).
    def _len(x: dict) -> int:
        return len(x["word"].strip(",.;:"))

    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= 3 or sum(_len(x) for x in cur) + _len(w) > 15):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if w["word"].endswith((".", "?", "!", ",", ";")) and len(cur) >= 2:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)

    for chunk in chunks:
        for i, w in enumerate(chunk):
            t0 = w["start"] - clip_start
            t1 = (chunk[i + 1]["start"] if i + 1 < len(chunk) else w["end"] + 0.08) - clip_start
            t1 = min(max(t1, t0 + 0.06), duration)
            if t0 >= duration:
                continue
            parts = []
            for j, x in enumerate(chunk):
                label = _esc(x["word"].strip(",.;:")).upper()
                if j == i:
                    parts.append(f"{{\\1c{YELLOW}\\fscx112\\fscy112}}{label}{{\\r}}")
                else:
                    parts.append(label)
            events.append(f"Dialogue: 0,{_ts(t0)},{_ts(t1)},Cap,,0,0,0,,{' '.join(parts)}")
    return head + "\n".join(events) + "\n"


# --------------------------------------------------------------- reframe
def face_center_x(src: Path, start: float, end: float) -> float | None:
    """Median x-position (px) of the largest detected face across the clip, or None."""
    try:
        import cv2
    except ImportError:
        return None
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    except Exception:
        return None
    if cascade.empty():  # e.g. OpenCV 5.x wheels don't ship the data file -> centre crop instead
        return None
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return None
    xs: list[float] = []
    samples = 10
    for k in range(samples):
        t = start + (end - start) * (k + 0.5) / samples
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        scale = 640 / frame.shape[1]
        small = cv2.resize(frame, (640, int(frame.shape[0] * scale)))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(40, 40))
        if len(faces):
            x, _, w, h = max(faces, key=lambda f: f[2] * f[3])
            xs.append((x + w / 2) / scale)
    cap.release()
    return statistics.median(xs) if len(xs) >= 2 else None


def _filter_graph(mode: str, src_w: int, src_h: int, cx: float | None) -> str:
    ar = src_w / src_h
    tail = "subtitles=clip.ass[v]"
    if ar <= (W / H) + 0.02:  # already portrait: just scale
        return f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},{tail}"
    if mode == "blur":
        return (
            "[0:v]split=2[a][b];"
            f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=40:6[bg];"
            f"[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,{tail}"
        )
    crop_w = int(src_h * W / H) // 2 * 2
    center = cx if (mode == "smart" and cx is not None) else src_w / 2
    x = int(min(max(center - crop_w / 2, 0), src_w - crop_w))
    return f"[0:v]crop={crop_w}:{src_h}:{x}:0,scale={W}:{H}:flags=lanczos,{tail}"


def render_clip(src: Path, out: Path, start: float, end: float, words: list[dict],
                hook: str, mode: str = "smart") -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    duration = end - start
    cx = face_center_x(src, start, end) if mode == "smart" and info["width"] / info["height"] > 0.6 else None

    # Per-clip file name so parallel/rerenders don't collide.
    ass_name = f"{out.stem}.ass"
    ass_path = out.parent / ass_name
    ass_path.write_text(build_ass(words, hook, start, duration), encoding="utf-8")
    graph = _filter_graph(mode, info["width"], info["height"], cx).replace("clip.ass", ass_name)

    tmp_name = f"{out.stem}.part.mp4"
    cmd = [
        "ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", str(src.resolve()), "-t", f"{duration:.3f}",
        "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart", tmp_name,
    ]
    # cwd = clip folder so the subtitles filter gets a plain relative path (no escaping issues).
    proc = subprocess.run(cmd, cwd=str(out.parent), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-600:]}")
    (out.parent / tmp_name).replace(out)

    thumb = out.with_suffix(".jpg")
    subprocess.run(
        ["ffmpeg", "-y", "-ss", f"{min(1.2, duration / 2):.2f}", "-i", str(out), "-frames:v", "1", "-q:v", "3", str(thumb)],
        capture_output=True,
    )
