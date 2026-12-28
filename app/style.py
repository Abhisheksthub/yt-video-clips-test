"""Turn a free-text edit / style prompt into clear parameter overrides.

Only unambiguous requests change the job options. Vague wording is left for the
LLM prompts (hook, caption, clip selection) and does not flip switches.
"""
from __future__ import annotations

import re

# (compiled pattern, field updates). First match for a field wins.
_RULES: list[tuple[re.Pattern, dict]] = [
    (re.compile(r"\b(no|without|disable|skip|don't|do not)\b.{0,24}\b(jump[- ]?cuts?|silence(?:s)?|tighten(?:ing)?|filler)", re.I),
     {"tighten": False}),
    (re.compile(r"\b(keep|leave)\b.{0,16}\b(pauses?|silences?|breaths?)\b", re.I),
     {"tighten": False}),
    (re.compile(r"\b(snappy|faster|aggressive|tight)\b.{0,20}\b(pace|pacing|cuts?|edit)", re.I),
     {"tighten": True, "silence_gap": 0.28}),
    (re.compile(r"\b(relaxed|slow(?:er)?|natural)\b.{0,20}\b(pace|pacing|edit)", re.I),
     {"tighten": True, "silence_gap": 0.75}),
    (re.compile(r"\b(no|without|disable|skip|don't|do not)\b.{0,20}\b(punch[- ]?in|zooms?)\b", re.I),
     {"zoom": False}),
    (re.compile(r"\b(add|use|with|enable)\b.{0,16}\b(punch[- ]?in|zooms?)\b", re.I),
     {"zoom": True}),
    (re.compile(r"\b(no|without|disable|skip|don't|do not)\b.{0,20}\b(captions?|subtitles?|karaoke)\b", re.I),
     {"captions": False}),
    (re.compile(r"\b(no|without|disable|skip|don't|do not)\b.{0,20}\b(hook(?: overlay)?|title card)\b", re.I),
     {"hook_overlay": False}),
    (re.compile(r"\b(no|without|disable|skip|don't|do not)\b.{0,20}\b(progress bar)\b", re.I),
     {"progress_bar": False}),
    (re.compile(r"\b(no|without|disable|skip|don't|do not)\b.{0,16}\b(music|soundtrack|background track)\b", re.I),
     {"music": ""}),
    (re.compile(r"\b(blurred? background|letterbox|blur(?:red)? bars?)\b", re.I),
     {"reframe": "blur"}),
    (re.compile(r"\b(cent(?:er|re)[- ]crop|fill(?: the)? frame)\b", re.I),
     {"reframe": "fill"}),
    (re.compile(r"\b(smart[- ]reframe|follow (?:the )?faces?)\b", re.I),
     {"reframe": "smart"}),
]


def apply_style_overrides(opts: dict, prompt: str) -> dict:
    """Return a copy of opts with clear style-prompt requests applied."""
    out = dict(opts)
    text = (prompt or "").strip()
    if not text:
        return out
    applied: set[str] = set()
    for pattern, updates in _RULES:
        if not pattern.search(text):
            continue
        for key, value in updates.items():
            if key in applied:
                continue
            out[key] = value
            applied.add(key)
    return out
