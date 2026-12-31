from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


class Settings:
    """All configuration comes from environment variables / the .env file."""

    def __init__(self) -> None:
        self.base_dir = BASE_DIR
        self.data_dir = Path(_env("DATA_DIR") or (BASE_DIR / "data"))
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

        # --- AI providers (all have free tiers) ---
        self.gemini_api_key = _env("GEMINI_API_KEY")
        self.gemini_model = _env("GEMINI_MODEL", "gemini-2.5-flash")
        self.groq_api_key = _env("GROQ_API_KEY")
        self.groq_llm_model = _env("GROQ_LLM_MODEL", "llama-3.3-70b-versatile")
        self.groq_whisper_model = _env("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo")
        self.llm_provider_pref = _env("LLM_PROVIDER", "auto").lower()
        self.transcribe_pref = _env("TRANSCRIBE_PROVIDER", "auto").lower()
        self.whisper_model_size = _env("WHISPER_MODEL_SIZE", "base")

        # --- Trend research ---
        self.trends_geo = (_env("TRENDS_GEO", "IN") or "IN").upper()

        # --- Instagram Graph API ---
        self.ig_user_id = _env("IG_USER_ID")
        self.ig_access_token = _env("IG_ACCESS_TOKEN")
        self.instagram_app_id = _env("INSTAGRAM_APP_ID")
        self.instagram_app_secret = _env("INSTAGRAM_APP_SECRET")
        self.instagram_redirect_uri = _env(
            "INSTAGRAM_REDIRECT_URI",
            "https://reelforge.ak3039370.workers.dev/api/instagram/callback",
        )
        self.ig_api_host = _env("IG_API_HOST", "graph.facebook.com")
        self.graph_version = _env("GRAPH_VERSION", "v23.0")
        self.public_base_url = _env("PUBLIC_BASE_URL").rstrip("/")

        # --- App ---
        self.app_password = _env("APP_PASSWORD")
        # Shared secret the Cloudflare Worker sends in X-Origin-Secret. When set, every request
        # without it is refused, so only the Worker (via the private tunnel) can use the app.
        self.origin_secret = _env("ORIGIN_SECRET")
        self.caption_font = _env("CAPTION_FONT", "Arial")
        # Royalty-free tracks you put here can be mixed under the speech (see README "Editing").
        self.music_dir = Path(_env("MUSIC_DIR") or (BASE_DIR / "assets" / "music"))
        self.max_hashtags = _int("MAX_HASHTAGS", 5)
        self.max_source_minutes = _int("MAX_SOURCE_MINUTES", 120)
        # Local / direct-to-backend uploads. The Cloudflare Worker gateway has a
        # lower plan-based request-body limit (100 MB on Free/Pro) and enforces it.
        self.max_upload_mb = _int("MAX_UPLOAD_MB", 2048)
        self.gateway_upload_mb = _int("GATEWAY_UPLOAD_MB", 100)
        self.ytdlp_cookies = _env("YTDLP_COOKIES_FILE") or _env("YTDLP_COOKIES")
        # Browser name for yt-dlp --cookies-from-browser, e.g. chrome, safari, firefox, brave.
        self.ytdlp_cookies_from_browser = _env("YTDLP_COOKIES_FROM_BROWSER")
        self.ytdlp_proxy = _env("YTDLP_PROXY")
        # Optional stock B-roll. Without a key, Edit Studio skips Pexels and uses uploads only.
        self.pexels_api_key = _env("PEXELS_API_KEY")
        self.sfx_dir = BASE_DIR / "assets" / "sfx"

    @property
    def max_upload_bytes(self) -> int:
        return max(1, self.max_upload_mb) * 1024 * 1024

    # Resolved providers ---------------------------------------------------
    @property
    def llm_provider(self) -> str:
        pref = self.llm_provider_pref
        if pref == "gemini":
            return "gemini" if self.gemini_api_key else "none"
        if pref == "groq":
            return "groq" if self.groq_api_key else "none"
        if self.gemini_api_key:
            return "gemini"
        if self.groq_api_key:
            return "groq"
        return "none"

    @property
    def transcribe_provider(self) -> str:
        pref = self.transcribe_pref
        if pref == "local":
            return "local"
        if pref == "groq":
            return "groq" if self.groq_api_key else "local"
        return "groq" if self.groq_api_key else "local"

    @property
    def instagram_configured(self) -> bool:
        if self.ig_user_id and self.ig_access_token:
            return True
        try:
            from . import ig_oauth
            return ig_oauth.connected()
        except Exception:
            return False


settings = Settings()
