"""Visual hierarchy presets: safe zones, palette, and stimulus spacing."""
from __future__ import annotations

PRESETS = {
    "explainer": {
        "label": "Tech Explainer (clean grid)",
        "caption_preset": "explainer",
        "palette": {"bg": "#F4F0EA", "text": "#111827", "accent": "#2563EB"},
        "font": "Inter",
        "background": "grid",
        "max_elements": 3,
        "stimulus_gap": 1.6,
        "cta_scale": 1.18,
    },
    "luxe": {
        "label": "Dark Luxe (brown/orange)",
        "caption_preset": "luxe",
        "palette": {"bg": "#2A1810", "text": "#FFF4E6", "accent": "#E87A2E"},
        "font": "Montserrat",
        "background": "dark",
        "max_elements": 2,
        "stimulus_gap": 1.8,
        "cta_scale": 1.14,
    },
    "beatdrop": {
        "label": "Beat-drop Transition",
        "caption_preset": "hormozi",
        "palette": {"bg": "#101014", "text": "#FFFFFF", "accent": "#FFB347"},
        "font": "Montserrat",
        "background": "swap",
        "max_elements": 2,
        "stimulus_gap": 1.5,
        "cta_scale": 1.2,
    },
}

SAFE_9x16 = {"top": 180, "bottom": 320, "side": 64}


def apply_taste(plan: dict, preset: str) -> dict:
    spec = PRESETS.get(preset)
    if not spec:
        return plan
    out = dict(plan)
    out["taste_preset"] = preset
    out["caption_preset"] = spec["caption_preset"]
    out["caption_color"] = spec["palette"]["accent"]
    out["cutout_background"] = spec["background"]
    out["cta_scale"] = spec["cta_scale"]
    return out


def space_events(events: list[dict], gap: float = 1.6, limit: int = 3) -> list[dict]:
    """Keep stimuli from landing on top of each other."""
    kept = []
    for ev in sorted(events, key=lambda e: float(e.get("t") or 0)):
        if kept and float(ev.get("t") or 0) - float(kept[-1].get("t") or 0) < gap * 0.45:
            continue
        window = [k for k in kept if float(ev.get("t") or 0) - float(k.get("t") or 0) < gap]
        if len(window) >= limit:
            continue
        kept.append(ev)
    return kept
