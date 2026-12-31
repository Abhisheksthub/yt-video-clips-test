"""Instagram Login OAuth. Tokens stay on the server in data/instagram.json."""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from .config import settings

SCOPES = "instagram_business_basic,instagram_business_content_publish"
SETUP_STEPS = [
    "Create a Meta app at developers.facebook.com and add the Instagram product.",
    "Choose Instagram API with Instagram Login.",
    "Add this redirect URI exactly: the HTTPS callback shown below.",
    "While the app is in Development, add the Instagram account as a tester and accept the invite.",
    "Request instagram_business_basic and instagram_business_content_publish.",
    "Put INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET, and INSTAGRAM_REDIRECT_URI in .env, then restart ReelForge.",
    "Other people can connect only after Meta app review for publishing and, if Meta asks, business verification.",
]


def store_path() -> Path:
    return settings.data_dir / "instagram.json"


def _read() -> dict:
    path = store_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def app_configured() -> bool:
    return bool(settings.instagram_app_id and settings.instagram_app_secret and settings.instagram_redirect_uri)


def connected() -> bool:
    data = _read()
    return bool(data.get("access_token") and data.get("user_id"))


def credentials() -> tuple[str, str]:
    """Return (user_id, token), preferring the connected account over .env."""
    refresh_if_needed()
    data = _read()
    if data.get("access_token") and data.get("user_id"):
        return str(data["user_id"]), str(data["access_token"])
    return settings.ig_user_id, settings.ig_access_token


def public_status() -> dict:
    data = _read()
    expires = float(data.get("expires_at") or 0)
    return {
        "app_configured": app_configured(),
        "connected": connected(),
        "manual": bool(settings.ig_user_id and settings.ig_access_token),
        "username": data.get("username") or "",
        "account_type": data.get("account_type") or "",
        "profile_picture_url": data.get("profile_picture_url") or "",
        "expires_at": expires,
        "redirect_uri": settings.instagram_redirect_uri,
        "setup_steps": SETUP_STEPS,
        "scopes": SCOPES,
    }


def authorize_url() -> str:
    if not app_configured():
        raise RuntimeError("Instagram app is not configured.")
    state = secrets.token_urlsafe(24)
    data = _read()
    data["oauth_state"] = state
    data["oauth_state_at"] = time.time()
    _write(data)
    query = urlencode({
        "client_id": settings.instagram_app_id,
        "redirect_uri": settings.instagram_redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
    })
    return f"https://www.instagram.com/oauth/authorize?{query}"


def _client() -> httpx.Client:
    return httpx.Client(timeout=60)


def finish(code: str, state: str) -> dict:
    data = _read()
    expected = data.get("oauth_state") or ""
    if not expected or not secrets.compare_digest(expected, state or ""):
        raise RuntimeError("Instagram login state did not match. Start Connect Instagram again.")
    if time.time() - float(data.get("oauth_state_at") or 0) > 600:
        raise RuntimeError("Instagram login expired. Start Connect Instagram again.")
    with _client() as client:
        short = client.post("https://api.instagram.com/oauth/access_token", data={
            "client_id": settings.instagram_app_id,
            "client_secret": settings.instagram_app_secret,
            "grant_type": "authorization_code",
            "redirect_uri": settings.instagram_redirect_uri,
            "code": code,
        })
        if short.status_code >= 400:
            raise RuntimeError(_error_text(short))
        short_data = short.json()
        token = short_data.get("access_token") or ""
        user_id = str(short_data.get("user_id") or "")
        if not token:
            raise RuntimeError("Instagram did not return an access token.")
        long = client.get("https://graph.instagram.com/access_token", params={
            "grant_type": "ig_exchange_token",
            "client_secret": settings.instagram_app_secret,
            "access_token": token,
        })
        if long.status_code >= 400:
            raise RuntimeError(_error_text(long))
        long_data = long.json()
        token = long_data.get("access_token") or token
        expires_in = int(long_data.get("expires_in") or 60 * 24 * 3600)
        profile = client.get("https://graph.instagram.com/v23.0/me", params={
            "fields": "user_id,username,account_type,profile_picture_url",
            "access_token": token,
        })
        if profile.status_code >= 400:
            raise RuntimeError(_friendly(profile))
        me = profile.json()
    account_type = str(me.get("account_type") or "")
    if account_type and account_type.upper() not in ("BUSINESS", "MEDIA_CREATOR", "CREATOR"):
        raise RuntimeError("This Instagram account is not a Business or Creator account. Switch the account type, then connect again.")
    saved = {
        "user_id": str(me.get("user_id") or user_id),
        "username": me.get("username") or "",
        "account_type": account_type,
        "profile_picture_url": me.get("profile_picture_url") or "",
        "access_token": token,
        "expires_at": time.time() + expires_in,
        "connected_at": time.time(),
    }
    _write(saved)
    return public_status()


def refresh_if_needed() -> None:
    data = _read()
    token = data.get("access_token") or ""
    expires = float(data.get("expires_at") or 0)
    if not token or not expires or expires - time.time() > 7 * 24 * 3600:
        return
    try:
        with _client() as client:
            r = client.get("https://graph.instagram.com/refresh_access_token", params={
                "grant_type": "ig_refresh_token",
                "access_token": token,
            })
        if r.status_code >= 400:
            return
        body = r.json()
        if body.get("access_token"):
            data["access_token"] = body["access_token"]
            data["expires_at"] = time.time() + int(body.get("expires_in") or 60 * 24 * 3600)
            _write(data)
    except httpx.HTTPError:
        return


def disconnect() -> None:
    data = _read()
    for key in ("access_token", "user_id", "username", "account_type", "profile_picture_url", "expires_at", "oauth_state"):
        data.pop(key, None)
    _write(data)


def _error_text(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        body = {}
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return str(body.get("error_message") or resp.text[:240] or f"HTTP {resp.status_code}")


def _friendly(resp: httpx.Response) -> str:
    text = _error_text(resp)
    low = text.lower()
    if "expired" in low or "session" in low:
        return "The Instagram token expired. Connect Instagram again."
    if "rate" in low or resp.status_code == 429:
        return "Instagram rate limit reached. Wait and try again."
    return text
