"""FFmpeg rendering: edit (cuts, zooms) -> 9:16 reframe -> animated captions, hook, progress bar, music -> H.264/AAC."""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import textwrap
from pathlib import Path

from . import editor
from .config import settings

W, H = 1080, 1920
YELLOW = "&H0000D6FF&"  # ASS colours are BGR
_HEX_COLOR = re.compile(r"^#?([0-9A-Fa-f]{6})$")


def hex_to_ass(color: str, fallback: str = YELLOW) -> str:
    """Convert #RRGGBB to an ASS &HAABBGGRR colour."""
    m = _HEX_COLOR.match((color or "").strip())
    if not m:
        return fallback
    rr, gg, bb = m.group(1)[0:2], m.group(1)[2:4], m.group(1)[4:6]
    return f"&H00{bb}{gg}{rr}&".upper()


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
    audio = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return {"width": int(stream["width"]), "height": int(stream["height"]),
            "duration": float(data["format"]["duration"]), "has_audio": "audio" in audio.stdout}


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


CAPTION_STYLES = {
    "hormozi": {"upper": True, "outline": 7, "box": False, "size_boost": 0},
    "mrbeast": {"upper": True, "outline": 10, "box": False, "size_boost": 6},
    "minimal": {"upper": False, "outline": 3, "box": False, "size_boost": -12},
    "karaoke_box": {"upper": True, "outline": 0, "box": True, "size_boost": 0},
}


def build_ass(words: list[dict], hook: str, clip_start: float, duration: float, *,
              captions: bool = True, caption_color: str = "#FFD600", caption_size: int = 80,
              caption_margin_v: int = 430, hook_overlay: bool = True,
              caption_style: str = "hormozi", emphasis: list[str] | None = None,
              emojis: dict | None = None, cta_text: str = "") -> str:
    font = settings.caption_font
    highlight = hex_to_ass(caption_color)
    style = CAPTION_STYLES.get(caption_style) or CAPTION_STYLES["hormozi"]
    size = int(max(40, min(140, (caption_size or 80) + style["size_boost"])))
    margin_v = int(max(120, min(900, caption_margin_v or 430)))
    border = 3 if style["box"] else 1
    outline = style["outline"]
    emph = {re.sub(r"[^\w']", "", w).lower() for w in (emphasis or [])}
    emoji_map = {k.lower(): v for k, v in (emojis or {}).items()}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,{border},{outline},2,2,70,70,{margin_v},1
Style: Hook,{font},70,&H00000000,&H000000FF,{highlight[:-1]},&H00000000,-1,0,0,0,100,100,0,0,3,22,0,8,70,70,250,1
Style: Cta,{font},54,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,0,2,70,70,220,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    if hook_overlay and hook.strip():
        wrapped = "\\N".join(textwrap.wrap(_esc(hook.strip()).upper(), width=18)[:4])
        events.append(f"Dialogue: 1,{_ts(0)},{_ts(min(3.4, duration))},Hook,,0,0,0,,{{\\fad(150,300)}}{wrapped}")

    if not captions:
        return head + "\n".join(events) + "\n"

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
                raw = x["word"].strip(",.;:")
                label = _esc(raw).upper() if style["upper"] else _esc(raw)
                key = re.sub(r"[^\w']", "", raw).lower()
                if emoji_map.get(key):
                    label = f"{label} {emoji_map[key]}"
                pop = 124 if key in emph else 112
                if j == i:
                    parts.append(f"{{\\1c{highlight}\\fscx82\\fscy82\\t(0,90,\\fscx{pop}\\fscy{pop})}}{label}{{\\r}}")
                else:
                    parts.append(label)
            events.append(f"Dialogue: 0,{_ts(t0)},{_ts(t1)},Cap,,0,0,0,,{' '.join(parts)}")
    if cta_text.strip() and duration > 1.2:
        events.append(
            f"Dialogue: 2,{_ts(max(0.0, duration - 1.6))},{_ts(duration)},Cta,,0,0,0,,{_esc(cta_text.strip())}"
        )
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


def _reframe(mode: str, src_w: int, src_h: int, cx: float | None) -> str:
    """Filter graph turning input [0:v] into a 1080x1920 stream labelled [vf]."""
    ar = src_w / src_h
    if ar <= (W / H) + 0.02:  # already portrait: just scale
        return f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}[vf]"
    if mode == "blur":
        return (
            "[0:v]split=2[a][b];"
            f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=40:6[bg];"
            f"[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[vf]"
        )
    crop_w = int(src_h * W / H) // 2 * 2
    center = cx if (mode == "smart" and cx is not None) else src_w / 2
    x = int(min(max(center - crop_w / 2, 0), src_w - crop_w))
    return f"[0:v]crop={crop_w}:{src_h}:{x}:0,scale={W}:{H}:flags=lanczos[vf]"


def build_graph(mode: str, info: dict, cx: float | None, shots: list[editor.Shot], clip_start: float,
                ass_name: str, total: float, progress_bar: bool, music: bool, music_volume: float = 0.28) -> str:
    """The full filter_complex: reframe -> per-shot trim+zoom -> concat -> captions -> progress bar; audio likewise."""
    n = len(shots)
    parts = [_reframe(mode, info["width"], info["height"], cx)]

    # ---- video
    if n > 1:
        parts.append(f"[vf]split={n}" + "".join(f"[s{i}]" for i in range(n)))
    labels = []
    for i, sh in enumerate(shots):
        a, b = sh.start - clip_start, sh.end - clip_start
        zoom = ""
        if sh.zoom > 1.001:
            # Ease the punch-in instead of jumping straight to the zoomed crop.
            ease = f"(1-pow(1-min(t/0.28\\,1)\\,3))"
            z = f"(1+({sh.zoom:.4f}-1)*{ease})"
            zoom = (f",scale=w='trunc({W}*{z}/2)*2':h='trunc({H}*{z}/2)*2':eval=frame:flags=bicubic,"
                    f"crop={W}:{H}")
        src_label = f"s{i}" if n > 1 else "vf"
        parts.append(f"[{src_label}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS{zoom},setsar=1[v{i}]")
        labels.append(f"[v{i}]")
    if n > 1:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=0[vc]")
    else:
        parts.append("[v0]null[vc]")
    parts.append(f"[vc]subtitles={ass_name}[vs]")
    if progress_bar:
        parts.append(f"color=c=0xFF5C8A:s={W}x10:r=30:d={total:.3f}[bar]")
        parts.append(f"[vs][bar]overlay=x='-w+w*t/{total:.3f}':y=70:shortest=1[v]")
    else:
        parts.append("[vs]null[v]")

    # ---- audio
    if info.get("has_audio"):
        ranges = editor.merge_contiguous(shots)
        m = len(ranges)
        if m > 1:
            parts.append(f"[0:a]asplit={m}" + "".join(f"[x{i}]" for i in range(m)))
        alabels = []
        for i, (rs, re_) in enumerate(ranges):
            a, b = rs - clip_start, re_ - clip_start
            src_label = f"x{i}" if m > 1 else "0:a"
            fade = ""
            if m > 1:  # tiny fades at each cut so jump cuts never click
                dur = b - a
                fade = f",afade=t=in:d=0.015,afade=t=out:st={max(dur - 0.015, 0):.3f}:d=0.015"
            parts.append(f"[{src_label}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS{fade}[a{i}]")
            alabels.append(f"[a{i}]")
        parts.append(("".join(alabels) + f"concat=n={m}:v=0:a=1[ac]") if m > 1 else "[a0]anull[ac]")
        speech = "ac"
    else:
        speech = None

    if music:
        fade_out = max(total - 1.2, 0)
        parts.append(f"[1:a]volume={music_volume},afade=t=in:d=1.0,afade=t=out:st={fade_out:.3f}:d=1.2,"
                     f"atrim=duration={total:.3f}[mus]")
        if speech:
            # music dips automatically whenever someone is talking
            parts.append(f"[{speech}]asplit=2[sp1][sp2]")
            parts.append("[mus][sp1]sidechaincompress=threshold=0.03:ratio=10:attack=15:release=350[duck]")
            parts.append("[sp2][duck]amix=inputs=2:duration=first:normalize=0[mix]")
            parts.append("[mix]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
        else:
            parts.append("[mus]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    elif speech:
        parts.append(f"[{speech}]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    return ";".join(parts)


MUSIC_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".aac"}
MUSIC_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
}


def list_music() -> list[str]:
    d = Path(settings.music_dir)
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix.lower() in MUSIC_EXTS)


def music_file(name: str) -> Path | None:
    """Return a track path only if it is a real file inside the music folder."""
    safe = Path(name or "").name
    if not safe or safe not in list_music():
        return None
    path = Path(settings.music_dir) / safe
    return path if path.is_file() else None


def resolve_music(choice: str, seed: str = "") -> Path | None:
    """'' -> none, 'auto' -> a track picked by seed (stable for re-renders), else a specific file name."""
    tracks = list_music()
    if not choice or not tracks:
        return None
    if choice == "auto":
        return Path(settings.music_dir) / tracks[sum(map(ord, seed)) % len(tracks)]
    name = Path(choice).name  # never let a path through
    return Path(settings.music_dir) / name if name in tracks else None


def render_clip(src: Path, out: Path, start: float, end: float, words: list[dict], hook: str,
                mode: str = "smart", edit: editor.EditOptions | None = None, music_path: Path | None = None,
                studio: dict | None = None) -> dict:
    """Render one Reel. Returns {"duration": seconds, "shots": n, "cuts": removed seconds}."""
    out.parent.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    cx = face_center_x(src, start, end) if mode == "smart" and info["width"] / info["height"] > 0.6 else None

    if edit is None:  # plain cut: one shot, no zoom
        shots = [editor.Shot(start, end, 1.0)]
        cap_words, progress = words, False
    else:
        shots = editor.plan_shots(words, start, end, edit)
        cap_words, progress = editor.remap_words(words, shots, edit.tighten), edit.progress_bar
    total = editor.total_length(shots)
    if edit is None:
        cap_words = [{**w, "start": w["start"] - start, "end": w["end"] - start} for w in words]

    captions = True if edit is None else edit.captions
    hook_overlay = True if edit is None else edit.hook_overlay
    caption_color = "#FFD600" if edit is None else edit.caption_color
    caption_size = 80 if edit is None else edit.caption_size
    caption_margin_v = 430 if edit is None else edit.caption_margin_v
    music_volume = 0.28 if edit is None else edit.music_volume
    overlay_hook = hook if hook_overlay else ""

    # Per-clip file name so parallel/rerenders don't collide.
    ass_name = f"{out.stem}.ass"
    studio = studio or {}
    emphasis = [e.get("word", "") for e in studio.get("events") or [] if e.get("type") == "emphasis"]
    emojis = {e.get("word", ""): e.get("emoji", "") for e in studio.get("events") or [] if e.get("type") == "emoji"}
    cta = studio.get("cta_text") if studio.get("cta") else ""
    kinetic = bool(studio.get("kinetic_captions"))
    (out.parent / ass_name).write_text(
        build_ass(cap_words, overlay_hook, 0.0, total, captions=captions and not kinetic, caption_color=caption_color,
                  caption_size=caption_size, caption_margin_v=caption_margin_v, hook_overlay=hook_overlay,
                  caption_style=studio.get("caption_style") or "hormozi", emphasis=emphasis,
                  emojis=emojis, cta_text=cta or ""),
        encoding="utf-8",
    )
    graph = build_graph(mode, info, cx, shots, start, ass_name, total, progress, music_path is not None, music_volume)

    tmp_name = f"{out.stem}.part.mp4"
    cmd = ["ffmpeg", "-y", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src.resolve())]
    if music_path is not None:
        cmd += ["-stream_loop", "-1", "-i", str(music_path.resolve())]
    has_audio_out = info.get("has_audio") or music_path is not None
    cmd += ["-filter_complex", graph, "-map", "[v]"]
    if has_audio_out:
        cmd += ["-map", "[aout]"]
    cmd += ["-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30"]
    if has_audio_out:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "44100"]
    cmd += ["-movflags", "+faststart", tmp_name]
    # cwd = clip folder so the subtitles filter gets a plain relative path (no escaping issues).
    proc = subprocess.run(cmd, cwd=str(out.parent), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-600:]}")
    (out.parent / tmp_name).replace(out)
    if studio:
        apply_studio_polish(out, studio, total, cap_words, emphasis)

    thumb = out.with_suffix(".jpg")
    subprocess.run(
        ["ffmpeg", "-y", "-ss", f"{min(1.2, total / 2):.2f}", "-i", str(out), "-frames:v", "1", "-q:v", "3", str(thumb)],
        capture_output=True,
    )
    return {"duration": round(total, 2), "shots": len(shots), "cuts": round((end - start) - total, 2)}


GRADE_FILTERS = {
    "warm": "eq=saturation=1.08:gamma=1.03,colorbalance=rs=0.08:bs=-0.05",
    "cinematic": "eq=contrast=1.08:saturation=0.92,colorbalance=rs=0.05:bs=0.08",
    "bw": "hue=s=0",
    "vibrant": "eq=saturation=1.28:contrast=1.06",
    "none": "",
}


def studio_video_filters(plan: dict) -> str:
    """Return a comma-joined video filter chain for colour, grain, vignette, and hook zoom."""
    parts = []
    grade = GRADE_FILTERS.get(plan.get("grade") or "none") or ""
    if grade:
        parts.append(grade)
    if plan.get("vignette"):
        parts.append("vignette=PI/5")
    if plan.get("grain"):
        parts.append("noise=alls=5:allf=t")
    # Hook zoom and Ken Burns are applied later by the motion engine, not zoompan.
    if plan.get("shake"):
        parts.append("crop=1060:1884:10+4*sin(n/3):18+3*cos(n/4),scale=1080:1920")
    transition = plan.get("transition") or "cut"
    if transition == "flash":
        parts.append("fade=t=in:st=0:d=0.12:color=white")
    elif transition == "glitch":
        parts.append("noise=alls=18:allf=t:enable='lt(t,0.18)'")
    elif transition == "whip":
        parts.append("tmix=frames=3:weights='1 1 1':enable='lt(t,0.2)'")
    return ",".join(parts)


def apply_studio_polish(path: Path, plan: dict, duration: float, words: list[dict] | None = None,
                        emphasis: list[str] | None = None) -> None:
    """Second pass: grade, motion, kinetic captions, B-roll, logo, SFX. Failures leave the base render untouched."""
    from . import captions as captions_mod
    from . import graphics
    from . import sound
    from . import studio as studio_mod
    from . import taste
    if plan.get("taste_preset"):
        plan = taste.apply_taste(plan, plan.get("taste_preset"))

    vf = studio_video_filters(plan)
    inputs = ["-i", str(path)]
    filters = []
    last_v = "0:v"
    if vf:
        filters.append(f"[0:v]{vf}[vb]")
        last_v = "vb"

    broll_items = []
    next_idx = 1
    for item in plan.get("broll") or []:
        src = Path(item.get("file") or "")
        if src.is_file():
            inputs += ["-i", str(src)]
            broll_items.append((next_idx, item, src))
            next_idx += 1

    for idx, item, src in broll_items:
        at = max(0.0, float(item.get("at") or 0))
        dur = max(0.4, float(item.get("duration") or 1.5))
        mode = item.get("mode") or "full"
        filters.append(
            f"[{idx}:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[br{idx}]"
            if mode != "pip" else
            f"[{idx}:v]scale=420:-2,setsar=1[br{idx}]"
        )
        overlay = f"overlay=0:0:enable='between(t,{at:.2f},{at + dur:.2f})'" if mode != "pip" else \
            f"overlay=W-w-48:180:enable='between(t,{at:.2f},{at + dur:.2f})'"
        filters.append(f"[{last_v}][br{idx}]{overlay}[v{idx}]")
        last_v = f"v{idx}"

    logo = Path(plan.get("logo") or "")
    if logo.is_file():
        inputs += ["-i", str(logo)]
        logo_idx = next_idx
        next_idx += 1
        filters.append(f"[{logo_idx}:v]scale=160:-1[logo]")
        filters.append(f"[{last_v}][logo]overlay=W-w-36:36[vlogo]")
        last_v = "vlogo"

    sfx_events = []
    intensity = plan.get("sound_intensity") or ("subtle" if plan.get("sfx") else "off")
    if plan.get("sfx") or intensity not in ("", "off", None):
        scheduled = sound.schedule(plan.get("events") or [], intensity=intensity or "subtle")
        for ev in scheduled:
            sp = sound.sfx_file(ev["sfx"])
            if sp:
                sfx_events.append((float(ev["t"]), sp))

    info = probe(path)
    cmd = ["ffmpeg", "-y", *inputs]
    audio_maps = []
    if info.get("has_audio"):
        audio_maps.append("[0:a]")
    for j, (at, sp) in enumerate(sfx_events[:16]):
        cmd += ["-i", str(sp)]
        idx = next_idx
        next_idx += 1
        delay_ms = int(max(0.0, at) * 1000)
        filters.append(f"[{idx}:a]volume=0.55,adelay={delay_ms}|{delay_ms}[sfx{j}]")
        audio_maps.append(f"[sfx{j}]")

    if not filters and not sfx_events:
        _apply_motion_and_captions(path, plan, duration, words or [], emphasis or [])
        return

    if filters:
        # Ensure a named video output.
        if last_v == "0:v":
            filters.append("[0:v]null[vout]")
            last_v = "vout"
        elif not last_v.startswith("v") and last_v != "vb":
            pass
    else:
        filters.append("[0:v]null[vout]")
        last_v = "vout"

    if len(audio_maps) > 1:
        filters.append("".join(audio_maps) + f"amix=inputs={len(audio_maps)}:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
        amap = "[aout]"
    elif audio_maps:
        amap = "0:a"
    else:
        amap = None

    tmp = path.with_name(path.stem + ".studio.mp4")
    cmd += ["-filter_complex", ";".join(filters), "-map", f"[{last_v}]"]
    if amap:
        cmd += ["-map", amap]
    cmd += ["-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        _apply_motion_and_captions(path, plan, duration, words or [], emphasis or [])
        return
    tmp.replace(path)
    _apply_motion_and_captions(path, plan, duration, words or [], emphasis or [])


def _apply_motion_and_captions(path: Path, plan: dict, duration: float, words: list[dict], emphasis: list[str]) -> None:
    from . import captions as captions_mod
    from . import graphics

    punches = []
    if plan.get("hook_zoom"):
        punches.append({"t": 0.0, "zoom": 1.08, "duration": 0.36})
    if plan.get("ken_burns"):
        punches.append({"t": 0.0, "zoom": 1.06, "duration": max(0.8, duration)})
    for ev in plan.get("events") or []:
        if ev.get("type") == "zoom":
            punches.append({"t": float(ev.get("t") or 0), "zoom": 1.12, "duration": 0.28})
    style = plan.get("motion_style") or "spring"
    if punches and style != "off":
        moved = path.with_name(path.stem + ".motion.mp4")
        try:
            graphics.apply_zoom(path, moved, punches, style=style, blur=bool(plan.get("motion_blur", True)))
            moved.replace(path)
        except Exception:
            moved.unlink(missing_ok=True)
    if plan.get("cutout"):
        from . import cutout
        cut = path.with_name(path.stem + ".cutout.mp4")
        try:
            if cutout.composite_cutout(path, cut, plan.get("cutout_background") or "grid", plan.get("behind_text") or ""):
                cut.replace(path)
            else:
                cut.unlink(missing_ok=True)
        except Exception:
            cut.unlink(missing_ok=True)
    if plan.get("kinetic_captions") and words:
        overlay = path.with_name(path.stem + ".captions.mov")
        composed = path.with_name(path.stem + ".kinetic.mp4")
        try:
            preset = plan.get("caption_preset") or "hormozi"
            captions_mod.render_overlay(
                words, duration, overlay, preset=preset, emphasis=emphasis,
                highlight=bool(plan.get("highlight_box")),
            )
            graphics.overlay_rgba(path, overlay, composed)
            composed.replace(path)
        except Exception:
            composed.unlink(missing_ok=True)
        finally:
            overlay.unlink(missing_ok=True)
