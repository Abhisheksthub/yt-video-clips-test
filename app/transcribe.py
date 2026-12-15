"""Speech-to-text with word-level timestamps.

Providers:
  * groq  - Groq's hosted Whisper (free tier, fast, needs GROQ_API_KEY)
  * local - faster-whisper on your own CPU/GPU (free, no key, slower)
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Callable

import httpx

from .config import settings

Progress = Callable[[float, str], None]
_local_model = None
GROQ_CHUNK_SECONDS = 600


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {proc.stderr[-400:]}")


def _extract_audio(video: Path, out: Path) -> None:
    _run(["ffmpeg", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
          "-c:a", "libmp3lame", "-b:a", "32k", str(out)])


def _attach_words(segments: list[dict], words: list[dict]) -> list[dict]:
    """Give each segment the words that fall inside it."""
    words = sorted(words, key=lambda w: w["start"])
    i = 0
    for seg in segments:
        seg["words"] = []
        while i < len(words) and words[i]["start"] < seg["end"] + 0.05:
            if words[i]["start"] >= seg["start"] - 0.05:
                seg["words"].append(words[i])
            i += 1
    return segments


def _groq_chunk(path: Path, language: str) -> dict:
    url = "https://api.groq.com/openai/v1/audio/transcriptions"
    headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
    data = {
        "model": settings.groq_whisper_model,
        "response_format": "verbose_json",
        "timestamp_granularities[]": ["word", "segment"],
        "temperature": "0",
    }
    if language:
        data["language"] = language
    for attempt in range(5):
        with open(path, "rb") as f:
            r = httpx.post(url, headers=headers, data=data,
                           files={"file": (path.name, f, "audio/mpeg")}, timeout=300)
        if r.status_code == 429 or r.status_code >= 500:
            wait = float(r.headers.get("retry-after") or (2 ** attempt) * 3)
            time.sleep(min(wait, 60))
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Groq transcription error {r.status_code}: {r.text[:300]}")
        return r.json()
    raise RuntimeError("Groq is rate-limiting transcription. Wait a minute, or set TRANSCRIBE_PROVIDER=local.")


def _transcribe_groq(audio: Path, language: str, progress: Progress):
    for old in audio.parent.glob("chunk_*.mp3"):
        old.unlink()
    _run(["ffmpeg", "-y", "-i", str(audio), "-f", "segment", "-segment_time",
          str(GROQ_CHUNK_SECONDS), "-c", "copy", str(audio.parent / "chunk_%03d.mp3")])
    chunks = sorted(audio.parent.glob("chunk_*.mp3"))
    segments: list[dict] = []
    words: list[dict] = []
    detected = language
    for idx, chunk in enumerate(chunks):
        offset = idx * GROQ_CHUNK_SECONDS
        res = _groq_chunk(chunk, language)
        detected = detected or res.get("language", "")
        for s in res.get("segments", []):
            segments.append({"start": s["start"] + offset, "end": s["end"] + offset,
                             "text": s["text"].strip()})
        for w in res.get("words", []):
            word = (w.get("word") or "").strip()
            if word:
                words.append({"word": word, "start": w["start"] + offset, "end": w["end"] + offset})
        progress((idx + 1) / len(chunks), f"Transcribing ({idx + 1}/{len(chunks)})…")
    return _attach_words(segments, words), detected


def _transcribe_local(audio: Path, language: str, progress: Progress):
    global _local_model
    from faster_whisper import WhisperModel

    if _local_model is None:
        progress(0.0, f"Loading Whisper '{settings.whisper_model_size}' model (first run downloads it)…")
        _local_model = WhisperModel(settings.whisper_model_size, device="auto", compute_type="auto")
    segs, info = _local_model.transcribe(
        str(audio), language=language or None, word_timestamps=True, vad_filter=True, beam_size=1
    )
    total = max(info.duration, 1.0)
    out: list[dict] = []
    for s in segs:
        words = [
            {"word": w.word.strip(), "start": float(w.start), "end": float(w.end)}
            for w in (s.words or [])
            if w.word.strip()
        ]
        out.append({"start": float(s.start), "end": float(s.end), "text": s.text.strip(), "words": words})
        progress(min(s.end / total, 1.0), "Transcribing locally…")
    return out, info.language


def transcribe(video: Path, work_dir: Path, language: str, progress: Progress) -> dict:
    audio = work_dir / "audio.mp3"
    progress(0.0, "Extracting audio…")
    _extract_audio(video, audio)
    provider = settings.transcribe_provider
    if provider == "groq":
        segments, lang = _transcribe_groq(audio, language, progress)
    else:
        segments, lang = _transcribe_local(audio, language, progress)
    segments = [s for s in segments if s["text"]]
    if not segments:
        raise RuntimeError("No speech was detected in this video.")
    return {"language": lang or language or "en", "provider": provider, "segments": segments}
