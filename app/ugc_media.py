"""UGC images and voiceover. Gemini when a key is set; local fallbacks otherwise."""
from __future__ import annotations

import asyncio
import base64
import platform
import shutil
import subprocess
import textwrap
from pathlib import Path

import httpx

from .config import settings

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
IMAGE_MODELS = ("gemini-2.5-flash-image", "gemini-2.0-flash-preview-image-generation")
TTS_MODELS = ("gemini-3.8-flash-lite-tts", "gemini-2.5-flash-preview-tts")
GEMINI_VOICES = ("Kore", "Puck", "Charon", "Aoede", "Fenrir")
LOCAL_VOICES = (
    {"id": "local-en", "label": "Local English", "lang": "en"},
    {"id": "local-hi", "label": "Local Hindi", "lang": "hi"},
    {"id": "local-en-fast", "label": "Local English, brighter", "lang": "en+f3"},
)
MAC_VOICE_PREF = ("Samantha", "Daniel", "Alex")
NO_VOICE = (
    "No voice engine is available. Add GEMINI_API_KEY to .env, use a macOS built-in voice, "
    "install edge-tts, run `brew install espeak-ng`, or record or upload your own voiceover."
)


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {proc.stderr[-400:]}")


def audio_duration(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        return max(0.4, float(proc.stdout.strip()))
    except ValueError:
        return 2.0


PALETTES = {
    "premium": ("0x2a1848", "0xd4a017"),
    "calm": ("0x12343a", "0x7dcea0"),
    "urgent": ("0x3a1020", "0xff6b4a"),
    "funny": ("0x1d2a6b", "0xffd166"),
    "friendly": ("0x1a2744", "0x5b8def"),
}
STOP = {"the", "a", "an", "and", "or", "to", "of", "if", "is", "it", "this", "that", "for", "with", "you", "your"}


def headline_from(text: str) -> str:
    words = [w for w in re_words(text) if w.lower() not in STOP]
    return " ".join(words[:4]) or "Watch this"


def re_words(text: str) -> list[str]:
    import re
    return re.findall(r"[A-Za-z0-9']+", text or "")


def text_card(text: str, dest: Path, width: int = 1080, height: int = 1920, tone: str = "friendly") -> Path:
    """Premium fallback card: brand gradient and a short kinetic headline, never a black screen."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    c0, c1 = PALETTES.get(tone, PALETTES["friendly"])
    headline = headline_from(text)
    wrapped = textwrap.fill(headline.upper(), width=12)
    safe = wrapped.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    vf = (
        f"drawtext=fontfile={FONT}:text='{safe}':fontcolor=white:fontsize=92:"
        f"line_spacing=16:x=(w-text_w)/2:y=(h-text_h)/2-40:borderw=3:bordercolor=black@0.35"
    )
    _run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"gradients=s={width}x{height}:c0={c0}:c1={c1}:x0=0:y0=0:x1={width}:y1={height}:d=1",
          "-vf", vf, "-frames:v", "1", "-update", "1", str(dest)])
    return dest


def _gemini_image(prompt: str, dest: Path) -> bool:
    if not settings.gemini_api_key:
        return False
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"], "imageConfig": {"aspectRatio": "9:16"}},
    }
    headers = {"x-goog-api-key": settings.gemini_api_key}
    for model in IMAGE_MODELS:
        try:
            r = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers=headers, json=body, timeout=120,
            )
            if r.status_code >= 400:
                continue
            parts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
            for part in parts:
                blob = part.get("inlineData") or part.get("inline_data") or {}
                data = blob.get("data")
                if data:
                    dest.write_bytes(base64.b64decode(data))
                    return dest.is_file() and dest.stat().st_size > 100
        except Exception:
            continue
    return False


def generate_scene_image(prompt: str, dest: Path, fallback_text: str) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if _gemini_image(prompt, dest):
        return {"path": str(dest), "source": "gemini"}
    text_card(fallback_text or prompt, dest)
    return {"path": str(dest), "source": "kinetic-card"}


def _write_wav_from_pcm(pcm: bytes, dest: Path, rate: int = 24000) -> None:
    import wave
    with wave.open(str(dest), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)


def _gemini_tts(text: str, voice: str, dest: Path) -> bool:
    if not settings.gemini_api_key:
        return False
    headers = {"x-goog-api-key": settings.gemini_api_key}
    body = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    for model in TTS_MODELS:
        try:
            r = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers=headers, json=body, timeout=120,
            )
            if r.status_code >= 400:
                continue
            parts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
            for part in parts:
                blob = part.get("inlineData") or part.get("inline_data") or {}
                data = blob.get("data")
                if not data:
                    continue
                raw = base64.b64decode(data)
                mime = str(blob.get("mimeType") or blob.get("mime_type") or "")
                if raw[:4] == b"RIFF" or "wav" in mime:
                    dest.write_bytes(raw)
                else:
                    _write_wav_from_pcm(raw, dest)
                return dest.is_file() and dest.stat().st_size > 100
        except Exception:
            continue
    return False


def _is_darwin() -> bool:
    return platform.system() == "Darwin"


def mac_voices() -> list[str]:
    if not _is_darwin() or not shutil.which("say"):
        return []
    try:
        proc = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in (proc.stdout or "").splitlines():
        name = line.split()[0] if line.strip() else ""
        if name:
            found.append(name)
    preferred = [name for name in MAC_VOICE_PREF if name in found]
    return preferred or (["default"] if shutil.which("say") else [])


def edge_available() -> bool:
    if shutil.which("edge-tts"):
        return True
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def active_engine() -> str:
    if settings.gemini_api_key:
        return "gemini"
    if mac_voices():
        return "macos"
    if edge_available():
        return "edge"
    if shutil.which("espeak-ng"):
        return "espeak"
    return "none"


def engine_label(engine: str | None = None) -> str:
    engine = engine or active_engine()
    return {
        "gemini": "Gemini TTS",
        "macos": "macOS built-in voice",
        "edge": "edge-tts",
        "espeak": "espeak-ng",
        "none": "no voice engine",
    }.get(engine, engine)


def _say_tts(text: str, voice: str, dest: Path) -> bool:
    voices = mac_voices()
    if not voices:
        return False
    chosen = voice[4:] if voice.startswith("say-") else ""
    if chosen not in voices and chosen != "default":
        chosen = voices[0]
    aiff = dest.with_suffix(".aiff")
    cmd = ["say", "-o", str(aiff)]
    if chosen and chosen != "default":
        cmd += ["-v", chosen]
    cmd.append(text)
    try:
        _run(cmd)
        _run(["ffmpeg", "-y", "-i", str(aiff), str(dest)])
    except RuntimeError:
        return False
    finally:
        aiff.unlink(missing_ok=True)
    return dest.is_file() and dest.stat().st_size > 100


def _edge_tts(text: str, dest: Path) -> bool:
    if not edge_available():
        return False
    mp3 = dest.with_suffix(".mp3")
    try:
        if shutil.which("edge-tts"):
            _run(["edge-tts", "--text", text, "--write-media", str(mp3)])
        else:
            import edge_tts

            async def _save() -> None:
                await edge_tts.Communicate(text, "en-US-JennyNeural").save(str(mp3))

            asyncio.run(_save())
        _run(["ffmpeg", "-y", "-i", str(mp3), str(dest)])
    except Exception:
        return False
    finally:
        mp3.unlink(missing_ok=True)
    return dest.is_file() and dest.stat().st_size > 100


def _espeak_tts(text: str, voice: str, dest: Path) -> bool:
    if not shutil.which("espeak-ng"):
        return False
    lang = "hi" if voice == "local-hi" else "en"
    rate = "165" if voice == "local-en-fast" else "145"
    try:
        _run(["espeak-ng", "-v", lang, "-s", rate, "-w", str(dest), text])
    except RuntimeError:
        return False
    return dest.is_file() and dest.stat().st_size > 100


def speak(text: str, dest: Path, voice: str = "local-en", speed: float = 1.0) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = dest.with_name(dest.stem + ".raw.wav")
    source = ""
    gemini_voice = voice if voice in GEMINI_VOICES else "Kore"
    if settings.gemini_api_key and _gemini_tts(text, gemini_voice, raw):
        source = "gemini"
    elif _say_tts(text, voice, raw):
        source = "macos"
    elif _edge_tts(text, raw):
        source = "edge"
    elif _espeak_tts(text, voice if voice.startswith("local") else "local-en", raw):
        source = "espeak"
    else:
        raise RuntimeError(NO_VOICE)
    speed = min(1.4, max(0.7, float(speed or 1.0)))
    if abs(speed - 1.0) < 0.02:
        raw.replace(dest)
    else:
        _run(["ffmpeg", "-y", "-i", str(raw), "-filter:a", f"atempo={speed:.3f}", str(dest)])
        raw.unlink(missing_ok=True)
    return {"path": str(dest), "source": source, "duration": round(audio_duration(dest), 2)}


def voice_options() -> list[dict]:
    options = []
    if settings.gemini_api_key:
        options.extend({"id": name, "label": f"Gemini {name}", "provider": "gemini"} for name in GEMINI_VOICES)
    for name in mac_voices():
        label = "macOS default voice" if name == "default" else f"macOS {name}"
        options.append({"id": f"say-{name}", "label": label, "provider": "macos"})
    if edge_available():
        options.append({"id": "edge-jenny", "label": "edge-tts Jenny", "provider": "edge"})
    if shutil.which("espeak-ng"):
        options.extend({**v, "provider": "espeak"} for v in LOCAL_VOICES)
    return options
