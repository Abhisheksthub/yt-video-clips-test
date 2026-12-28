"""Automatic editing decisions: tighten pacing and plan zoom punch-ins.

Works on word timestamps (absolute seconds in the source video) and produces "shots": consecutive
pieces of the source, each with a zoom level. Cuts remove silences and filler words (jump cuts);
long stretches of continuous speech are split into shorter shots at sentence boundaries purely so the
zoom can change, which gives the familiar punch-in rhythm without cutting any audio.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

FILLERS = {"um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm", "mm", "mmm", "ah"}
ZOOM_CYCLE = [1.0, 1.12, 1.0, 1.2, 1.0, 1.15]


@dataclass
class EditOptions:
    tighten: bool = True        # remove silences and filler words (jump cuts)
    zoom: bool = True           # alternate punch-in zooms
    progress_bar: bool = True   # thin progress bar near the top
    music: str = ""             # "", "auto" or the file name of a track in the music folder
    gap: float = 0.45           # silence longer than this is cut (seconds)
    pad: float = 0.07           # breathing room kept around speech
    max_shot: float = 5.0       # longest stretch before the zoom level changes
    captions: bool = True       # karaoke word-by-word captions
    caption_color: str = "#FFD600"
    caption_size: int = 80
    caption_margin_v: int = 430  # ASS MarginV: larger = higher on the 9:16 frame
    hook_overlay: bool = True
    music_volume: float = 0.28


@dataclass
class Shot:
    start: float  # absolute source seconds
    end: float
    zoom: float = 1.0

    @property
    def length(self) -> float:
        return self.end - self.start


def _clamp(value, lo, hi, default):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def options_from_job(opts: dict) -> EditOptions:
    """Job options may predate editing (old jobs) so every key falls back to a default."""
    return EditOptions(
        tighten=bool(opts.get("tighten", True)),
        zoom=bool(opts.get("zoom", True)),
        progress_bar=bool(opts.get("progress_bar", True)),
        music=str(opts.get("music", "") or ""),
        gap=_clamp(opts.get("silence_gap", 0.45), 0.15, 2.0, 0.45),
        captions=bool(opts.get("captions", True)),
        caption_color=str(opts.get("caption_color") or "#FFD600"),
        caption_size=int(_clamp(opts.get("caption_size", 80), 40, 140, 80)),
        caption_margin_v=int(_clamp(opts.get("caption_margin_v", 430), 120, 900, 430)),
        hook_overlay=bool(opts.get("hook_overlay", True)),
        music_volume=_clamp(opts.get("music_volume", 0.28), 0.0, 1.0, 0.28),
    )


def _norm(word: str) -> str:
    return re.sub(r"[^\w']", "", word.lower())


def is_filler(word: str) -> bool:
    return _norm(word) in FILLERS


def _keep_ranges(words: list[dict], start: float, end: float, o: EditOptions) -> list[tuple[float, float]]:
    runs: list[list[float]] = []
    cur: list[float] | None = None
    for w in words:
        if is_filler(w["word"]):
            if cur:
                runs.append(cur)
                cur = None
            continue
        if cur and w["start"] - cur[1] <= o.gap:
            cur[1] = max(cur[1], w["end"])
        else:
            if cur:
                runs.append(cur)
            cur = [w["start"], w["end"]]
    if cur:
        runs.append(cur)

    padded = [(max(start, s - o.pad), min(end, e + o.pad)) for s, e in runs]
    merged: list[tuple[float, float]] = []
    for s, e in padded:
        if e <= s:
            continue
        if merged and s <= merged[-1][1] + 0.001:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    long_enough = [r for r in merged if r[1] - r[0] >= 0.5]
    return long_enough or merged


def _split_long(s: float, e: float, words: list[dict], max_shot: float) -> list[tuple[float, float]]:
    """Split a long continuous stretch at sentence ends (or word ends) so the zoom can change."""
    pieces: list[tuple[float, float]] = []
    cut = s
    while e - cut > max_shot * 1.3:
        lo, hi = cut + max_shot * 0.6, cut + max_shot * 1.15
        cands = [w for w in words if lo <= w["end"] <= hi and w["end"] < e - 0.8]
        if cands:
            sentence = [w for w in cands if w["word"].rstrip().endswith((".", "?", "!"))]
            pool = sentence or cands
            point = min(pool, key=lambda w: abs(w["end"] - (cut + max_shot)))["end"] + 0.02
        else:
            point = cut + max_shot
        pieces.append((cut, point))
        cut = point
    pieces.append((cut, e))
    return pieces


def plan_shots(words: list[dict], start: float, end: float, o: EditOptions) -> list[Shot]:
    """Return the shots (in playback order) for one clip. Never returns an empty list."""
    ranges = [(start, end)]
    if o.tighten and words:
        kept = _keep_ranges(words, start, end, o)
        total = sum(e - s for s, e in kept)
        # If tightening would gut the clip (e.g. bad timestamps), keep the original cut.
        if kept and total >= min(4.0, (end - start) * 0.5):
            ranges = kept

    pieces: list[tuple[float, float]] = []
    for s, e in ranges:
        pieces.extend(_split_long(s, e, words, o.max_shot) if o.zoom else [(s, e)])

    shots = []
    for i, (s, e) in enumerate(pieces):
        zoom = ZOOM_CYCLE[i % len(ZOOM_CYCLE)] if o.zoom and len(pieces) > 1 else 1.0
        shots.append(Shot(round(s, 3), round(e, 3), zoom))
    return shots


def merge_contiguous(shots: list[Shot]) -> list[tuple[float, float]]:
    """Audio ranges: shots that touch each other are one uninterrupted piece of sound."""
    out: list[list[float]] = []
    for sh in shots:
        if out and abs(sh.start - out[-1][1]) < 0.002:
            out[-1][1] = sh.end
        else:
            out.append([sh.start, sh.end])
    return [(a, b) for a, b in out]


def total_length(shots: list[Shot]) -> float:
    return sum(s.length for s in shots)


def remap_words(words: list[dict], shots: list[Shot], drop_fillers: bool) -> list[dict]:
    """Move caption words onto the edited timeline (starting at 0); words that were cut are dropped."""
    out: list[dict] = []
    offset = 0.0
    for sh in shots:
        for w in words:
            if drop_fillers and is_filler(w["word"]):
                continue
            if sh.start - 0.001 <= w["start"] < sh.end - 0.001:
                ns = offset + (w["start"] - sh.start)
                ne = offset + min(w["end"], sh.end) - sh.start
                out.append({"word": w["word"], "start": ns, "end": max(ne, ns + 0.05)})
        offset += sh.length
    return out
