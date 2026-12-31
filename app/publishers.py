"""Publisher registry. Instagram is live; other platforms are listed but disabled."""
from __future__ import annotations

PLATFORMS = [
    {"id": "instagram", "label": "Instagram", "enabled": True, "coming_soon": False},
    {"id": "youtube_shorts", "label": "YouTube Shorts", "enabled": False, "coming_soon": True},
    {"id": "tiktok", "label": "TikTok", "enabled": False, "coming_soon": True},
    {"id": "facebook", "label": "Facebook", "enabled": False, "coming_soon": True},
    {"id": "linkedin", "label": "LinkedIn", "enabled": False, "coming_soon": True},
]


def list_platforms() -> list[dict]:
    return [dict(p) for p in PLATFORMS]


def get_platform(platform_id: str) -> dict | None:
    for item in PLATFORMS:
        if item["id"] == platform_id:
            return dict(item)
    return None
