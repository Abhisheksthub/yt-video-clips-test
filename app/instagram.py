"""Instagram Graph API Reels publishing.

Two ways to hand the video to Instagram:
  * public URL  - Instagram downloads it from PUBLIC_BASE_URL (e.g. a free Cloudflare Tunnel)
  * resumable   - we upload the file bytes directly (no public URL needed)
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

import httpx

from .config import settings


class IGError(Exception):
    pass


def _client() -> httpx.Client:
    return httpx.Client(timeout=120)


def _base() -> str:
    from . import ig_oauth
    host = "graph.instagram.com" if ig_oauth.connected() else settings.ig_api_host
    return f"https://{host}/{settings.graph_version}"


def _creds() -> tuple[str, str]:
    from . import ig_oauth
    return ig_oauth.credentials()


def _redact(text: str) -> str:
    token = _creds()[1] or settings.ig_access_token
    return text.replace(token, "***") if token else text


def _check(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        data = {"raw": resp.text[:300]}
    if resp.status_code >= 400 or (isinstance(data, dict) and "error" in data):
        err = data.get("error", {}) if isinstance(data, dict) else {}
        msg = err.get("error_user_msg") or err.get("message") or str(data)[:300]
        raise IGError(_redact(f"{msg} (HTTP {resp.status_code}, code {err.get('code')})"))
    return data


def build_caption(caption: str, hashtags: list[str]) -> str:
    tags = " ".join(hashtags[: settings.max_hashtags])
    text = caption.strip()
    if tags:
        text = f"{text}\n\n{tags}"
    return text[:2200]


def check_connection() -> dict:
    if not settings.instagram_configured:
        raise IGError("Connect Instagram, or add IG_USER_ID and IG_ACCESS_TOKEN in .env.")
    with _client() as c:
        try:
            user_id, token = _creds()
            r = c.get(f"{_base()}/{user_id}",
                      params={"fields": "username", "access_token": token})
            data = _check(r)
        except httpx.HTTPError as exc:
            raise IGError(_redact(str(exc)))
    return {"username": data.get("username", ""), "id": data.get("id", settings.ig_user_id)}


def publish_reel(video_path: Path, caption: str, public_url: str | None = None,
                 share_to_feed: bool = True, thumb_offset_ms: int | None = 1500,
                 poll_seconds: int = 600, log: Callable[[str], None] = print) -> dict:
    if not settings.instagram_configured:
        raise IGError("Instagram is not configured (IG_USER_ID / IG_ACCESS_TOKEN).")
    ig, token = _creds()
    try:
        with _client() as c:
            payload = {
                "media_type": "REELS",
                "caption": caption,
                "share_to_feed": "true" if share_to_feed else "false",
                "access_token": token,
            }
            if thumb_offset_ms is not None:
                payload["thumb_offset"] = str(thumb_offset_ms)
            if public_url:
                payload["video_url"] = public_url
            else:
                payload["upload_type"] = "resumable"

            log("Creating Instagram media container…")
            created = _check(c.post(f"{_base()}/{ig}/media", data=payload))
            container = created["id"]

            if not public_url:
                size = video_path.stat().st_size
                upload_uri = created.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{settings.graph_version}/{container}"
                log("Uploading video bytes…")
                with open(video_path, "rb") as f:
                    r = c.post(upload_uri, headers={
                        "Authorization": f"OAuth {token}",
                        "offset": "0",
                        "file_size": str(size),
                    }, content=f.read(), timeout=600)
                _check(r)

            log("Waiting for Instagram to process the video…")
            deadline = time.time() + poll_seconds
            status = ""
            while time.time() < deadline:
                st = _check(c.get(f"{_base()}/{container}",
                                  params={"fields": "status_code,status", "access_token": token}))
                status = st.get("status_code", "")
                if status == "FINISHED":
                    break
                if status in ("ERROR", "EXPIRED"):
                    raise IGError(f"Instagram processing failed: {st.get('status', status)}")
                time.sleep(5)
            else:
                raise IGError(f"Timed out waiting for Instagram to process the video (last status: {status}).")

            log("Publishing…")
            pub = _check(c.post(f"{_base()}/{ig}/media_publish",
                                data={"creation_id": container, "access_token": token}))
            media_id = pub["id"]
            permalink = ""
            try:
                info = _check(c.get(f"{_base()}/{media_id}",
                                    params={"fields": "permalink", "access_token": token}))
                permalink = info.get("permalink", "")
            except IGError:
                pass
            return {"media_id": media_id, "permalink": permalink}
    except httpx.HTTPError as exc:
        raise IGError(_redact(f"Network error talking to Instagram: {exc}"))
