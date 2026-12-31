"""UGC images and voiceover. Gemini when a key is set; local fallbacks otherwise."""
from __future__ import annotations

import base64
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


def text_card(text: str, dest: Path, width: int = 1080, height: int = 1920) -> Path:
    """Styled fallback visual when image generation is unavailable."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    wrapped = textwrap.fill((text or "UGC scene").strip()[:140], width=22)
    safe = wrapped.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    vf = (
        f"drawtext=fontfile={FONT}:text='{safe}':fontcolor=white:fontsize=54:"
        f"line_spacing=12:x=(w-text_w)/2:y=(h-text_h)/2:box=1:boxcolor=0x1a1a25@0.85:boxborderw=28"
    )
    _run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x13131b:s={width}x{height}:d=1",
          "-vf", vf, "-frames:v", "1", str(dest)])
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
    return {"path": str(dest), "source": "text-card"}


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


def _local_tts(text: str, voice: str, dest: Path) -> None:
    if not shutil.which("espeak-ng"):
        raise RuntimeError("No voice engine is available. Add a Gemini key or install espeak-ng.")
    lang = "hi" if voice == "local-hi" else "en"
    speed = "165" if voice == "local-en-fast" else "145"
    wav = dest.with_suffix(".wav")
    _run(["espeak-ng", "-v", lang, "-s", speed, "-w", str(wav), text])
    if dest != wav:
        wav.replace(dest)


def speak(text: str, dest: Path, voice: str = "local-en", speed: float = 1.0) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = "local"
    gemini_voice = voice if voice in GEMINI_VOICES else "Kore"
    used_gemini = voice in GEMINI_VOICES or (settings.gemini_api_key and voice.startswith("gemini"))
    raw = dest.with_name(dest.stem + ".raw.wav")
    if used_gemini and _gemini_tts(text, gemini_voice, raw):
        source = "gemini"
    else:
        _local_tts(text, voice if voice.startswith("local") else "local-en", raw)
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
    options.extend({**v, "provider": "local"} for v in LOCAL_VOICES)
    return options
