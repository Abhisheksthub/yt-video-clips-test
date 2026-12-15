"""Minimal JSON-mode clients for Gemini and Groq (both have free tiers)."""
from __future__ import annotations

import json
import re
import time

import httpx

from .config import settings


def _parse_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"[\[{].*[\]}]", text, flags=re.S)
        if m:
            return json.loads(m.group(0))
        raise


def _post(url: str, headers: dict, body: dict):
    last = ""
    for attempt in range(5):
        r = httpx.post(url, headers=headers, json=body, timeout=180)
        if r.status_code == 429 or r.status_code >= 500:
            last = f"HTTP {r.status_code}"
            wait = float(r.headers.get("retry-after") or (2 ** attempt) * 4)
            time.sleep(min(wait, 60))
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"LLM error {r.status_code}: {r.text[:300]}")
        return r.json()
    raise RuntimeError(f"LLM kept failing ({last}). Free-tier rate limit? Wait a minute and retry.")


def complete_json(system: str, user: str, provider: str | None = None):
    provider = provider or settings.llm_provider
    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent"
        data = _post(
            url,
            {"x-goog-api-key": settings.gemini_api_key},
            {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7},
            },
        )
        try:
            text = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError):
            raise RuntimeError(f"Gemini returned no content: {str(data)[:300]}")
        return _parse_json(text)
    if provider == "groq":
        data = _post(
            "https://api.groq.com/openai/v1/chat/completions",
            {"Authorization": f"Bearer {settings.groq_api_key}"},
            {
                "model": settings.groq_llm_model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"},
                "temperature": 0.7,
            },
        )
        return _parse_json(data["choices"][0]["message"]["content"])
    raise RuntimeError("No LLM provider configured.")
