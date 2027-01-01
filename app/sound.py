"""Event-driven sound design: spaced SFX, stems, ducking, and loudness."""
from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

from .config import BASE_DIR

SFX_DIR = BASE_DIR / "assets" / "sfx"

# Intensity 0 is the quietest usable hit. Higher numbers are reserved for drops.
CATALOG = {
    "whoosh_soft": {"file": "whoosh_soft.wav", "intensity": 1, "stem": "whoosh"},
    "whoosh": {"file": "whoosh.wav", "intensity": 2, "stem": "whoosh"},
    "pop_soft": {"file": "pop_soft.wav", "intensity": 1, "stem": "pops"},
    "pop": {"file": "pop.wav", "intensity": 2, "stem": "pops"},
    "click": {"file": "click.wav", "intensity": 1, "stem": "pops"},
    "typing": {"file": "typing.wav", "intensity": 1, "stem": "pops"},
    "hit": {"file": "hit.wav", "intensity": 3, "stem": "hits"},
    "boom": {"file": "boom.wav", "intensity": 4, "stem": "hits"},
    "impact": {"file": "impact.wav", "intensity": 3, "stem": "hits"},
    "riser": {"file": "riser.wav", "intensity": 3, "stem": "hits"},
    "paper": {"file": "paper.wav", "intensity": 1, "stem": "foley"},
    "camera": {"file": "camera.wav", "intensity": 2, "stem": "foley"},
    "shutter": {"file": "shutter.wav", "intensity": 2, "stem": "foley"},
    "swoosh": {"file": "swoosh.wav", "intensity": 2, "stem": "whoosh"},
    "ding": {"file": "ding.wav", "intensity": 2, "stem": "pops"},
}

EVENT_SFX = {
    "cut": "whoosh_soft",
    "transition": "whoosh",
    "card": "whoosh",
    "emphasis": "pop",
    "zoom": "whoosh_soft",
    "highlight": "click",
    "swap": "boom",
    "typing": "typing",
}


def sfx_file(name: str) -> Path | None:
    spec = CATALOG.get(Path(name or "").stem)
    if not spec:
        return None
    path = SFX_DIR / spec["file"]
    return path if path.is_file() else None


def list_sfx() -> list[str]:
    return sorted(name for name in CATALOG if sfx_file(name))


def schedule(events: list[dict], intensity: str = "subtle", min_gap: float = 0.18, per_second: int = 3) -> list[dict]:
    """Place one SFX per visual event, with a minimum gap and a cap per second."""
    if intensity in ("", "off", None):
        return []
    cap = 2 if intensity == "subtle" else per_second
    gap = 0.28 if intensity == "subtle" else min_gap
    planned = []
    for ev in events:
        kind = ev.get("type") or ""
        name = ev.get("sfx") or EVENT_SFX.get(kind)
        if intensity == "subtle" and name in ("boom", "impact", "riser"):
            name = "hit" if name != "riser" else "whoosh"
        if not name or not sfx_file(name):
            continue
        planned.append({
            "t": max(0.0, float(ev.get("t") or 0)),
            "sfx": name,
            "stem": CATALOG[name]["stem"],
            "intensity": CATALOG[name]["intensity"],
        })
    planned.sort(key=lambda e: (e["t"], -e["intensity"]))
    kept = []
    for ev in planned:
        if kept and ev["t"] - kept[-1]["t"] < gap:
            if ev["intensity"] > kept[-1]["intensity"]:
                kept[-1] = ev
            continue
        window = [k for k in kept if ev["t"] - k["t"] < 1.0]
        if len(window) >= cap:
            continue
        kept.append(ev)
    return kept


def write_wav(path: Path, samples: np.ndarray, sr: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1, 1)
    pcm = (clipped * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(pcm.tobytes())


def _env(n: int, attack: float, release: float) -> np.ndarray:
    t = np.linspace(0, 1, n, endpoint=False)
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    r = np.clip((1 - t) / max(release, 1e-4), 0, 1)
    return np.minimum(a, r)


def synthesize_pack(dest: Path | None = None) -> list[str]:
    """Write the original CC0 sound pack. Safe to call again; existing files are kept."""
    dest = dest or SFX_DIR
    dest.mkdir(parents=True, exist_ok=True)
    sr = 44100
    made = []

    def noise(seconds: float) -> np.ndarray:
        return np.random.default_rng(7).normal(0, 1, int(sr * seconds))

    specs = {
        "whoosh_soft.wav": lambda: _whoosh(sr, 0.28, 0.22),
        "whoosh.wav": lambda: _whoosh(sr, 0.38, 0.38),
        "swoosh.wav": lambda: _whoosh(sr, 0.32, 0.3),
        "pop_soft.wav": lambda: _pop(sr, 0.07, 620, 0.28),
        "pop.wav": lambda: _pop(sr, 0.09, 480, 0.42),
        "click.wav": lambda: _pop(sr, 0.035, 1400, 0.22),
        "typing.wav": lambda: _typing(sr),
        "hit.wav": lambda: _boom(sr, 0.28, 90, 0.55),
        "boom.wav": lambda: _boom(sr, 0.55, 52, 0.8),
        "impact.wav": lambda: _boom(sr, 0.32, 70, 0.62),
        "riser.wav": lambda: _riser(sr),
        "paper.wav": lambda: _paper(sr),
        "camera.wav": lambda: _camera(sr),
        "shutter.wav": lambda: _camera(sr),
        "ding.wav": lambda: _pop(sr, 0.22, 880, 0.3),
    }
    for name, maker in specs.items():
        path = dest / name
        if not path.is_file() or path.stat().st_size < 100:
            write_wav(path, maker(), sr)
            made.append(name)
    return made


def _whoosh(sr: int, seconds: float, gain: float) -> np.ndarray:
    n = int(sr * seconds)
    rng = np.random.default_rng(3)
    raw = rng.normal(0, 1, n)
    # Simple one-pole lowpass that opens, then closes.
    out = np.zeros(n)
    state = 0.0
    for i in range(n):
        t = i / n
        cutoff = 0.08 + 0.55 * math.sin(math.pi * t)
        state += cutoff * (raw[i] - state)
        out[i] = state
    return out * _env(n, 0.18, 0.35) * gain


def _pop(sr: int, seconds: float, freq: float, gain: float) -> np.ndarray:
    n = int(sr * seconds)
    t = np.arange(n) / sr
    tone = np.sin(2 * math.pi * freq * t) * np.exp(-t * 38)
    return tone * gain


def _boom(sr: int, seconds: float, freq: float, gain: float) -> np.ndarray:
    n = int(sr * seconds)
    t = np.arange(n) / sr
    body = np.sin(2 * math.pi * freq * t) * np.exp(-t * 7)
    click = np.sin(2 * math.pi * 180 * t) * np.exp(-t * 40) * 0.25
    return (body + click) * gain


def _riser(sr: int) -> np.ndarray:
    n = int(sr * 0.7)
    t = np.arange(n) / sr
    freq = 180 + 520 * (t / t[-1])
    phase = np.cumsum(2 * math.pi * freq / sr)
    return np.sin(phase) * _env(n, 0.7, 0.08) * 0.28


def _typing(sr: int) -> np.ndarray:
    n = int(sr * 0.16)
    out = np.zeros(n)
    for at in (0.0, 0.045, 0.09):
        start = int(at * sr)
        click = _pop(sr, 0.03, 1600, 0.2)
        out[start:start + len(click)] += click[: max(0, n - start)]
    return out


def _paper(sr: int) -> np.ndarray:
    n = int(sr * 0.18)
    rng = np.random.default_rng(11)
    raw = rng.normal(0, 1, n)
    return raw * _env(n, 0.05, 0.4) * 0.12


def _camera(sr: int) -> np.ndarray:
    n = int(sr * 0.12)
    t = np.arange(n) / sr
    a = np.sin(2 * math.pi * 1900 * t) * np.exp(-t * 70)
    b = np.sin(2 * math.pi * 900 * t) * np.exp(-np.maximum(t - 0.04, 0) * 50) * (t > 0.04)
    return (a + b) * 0.35


def mix_filter(voice_label: str, music_label: str | None, sfx: list[tuple[int, float, str]],
               duration: float, lufs: float = -14.0) -> tuple[list[str], str]:
    """Build an audio filter that ducks music under voice and normalizes near -14 LUFS."""
    parts = []
    stems = [voice_label]
    if music_label:
        parts.append(f"{voice_label}asplit=2[voice][voicesc]")
        parts.append(f"{music_label}sidechaincompress=threshold=0.03:ratio=9:attack=12:release=280[ducked]")
        stems = ["[voice]", "[ducked]"]
    for i, (idx, at, _stem) in enumerate(sfx):
        delay = int(max(0.0, at) * 1000)
        parts.append(f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=mono,volume=0.42,adelay={delay}|{delay}[sx{i}]")
        stems.append(f"[sx{i}]")
    if len(stems) == 1 and stems[0] == voice_label:
        parts.append(f"{voice_label}loudnorm=I={lufs}:TP=-1.5:LRA=11[aout]")
    else:
        parts.append("".join(stems) + f"amix=inputs={len(stems)}:duration=first:normalize=0,loudnorm=I={lufs}:TP=-1.5:LRA=11[aout]")
    return parts, "[aout]"
