"""Offline self-test: python selftest.py

Builds a synthetic 90s video + transcript, then exercises clip picking, FFmpeg rendering, the
FastAPI endpoints (with download/transcribe stubbed out) and the Instagram publish flow
(against a mocked Graph API). It makes NO real network calls.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

tmp = Path(tempfile.mkdtemp(prefix="reelforge-test-"))
os.environ.update({"DATA_DIR": str(tmp / "data"), "GEMINI_API_KEY": "", "GROQ_API_KEY": "",
                   "IG_USER_ID": "", "IG_ACCESS_TOKEN": "", "APP_PASSWORD": "", "PUBLIC_BASE_URL": ""})
sys.path.insert(0, str(Path(__file__).parent))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import clipper, instagram, jobs, pipeline, render, trends  # noqa: E402
from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402

ok_count = 0


def check(cond, label):
    global ok_count
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        sys.exit(1)
    ok_count += 1


# ---- synthetic source -------------------------------------------------------
src = tmp / "source.mp4"
subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "90",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)],
               check=True, capture_output=True)
check(src.exists(), "synthetic 1920x1080 source video created")

SENTENCES = [
    "Welcome back everyone and thanks for watching this video.",
    "Here is the biggest mistake nobody tells you about money.",
    "Most people save 10 percent and never invest a single rupee.",
    "Why does this keep happening to smart people?",
    "Because nobody teaches the simple rule that changed my life.",
    "Stop spending on things that lose value every single year.",
    "I learned this after losing 5 lakh in one bad decision.",
    "What if you could automate everything in 3 simple steps?",
    "Step one is to pay yourself first before any bills.",
    "Step two is to invest in a low cost index fund every month.",
    "Step three is to never touch it for 10 years, that is the secret.",
    "This is the truth that banks do not want you to hear.",
]
segments, t = [], 0.0
for i in range(30):
    text = SENTENCES[i % len(SENTENCES)]
    words, wt = [], t
    for tok in text.split():
        words.append({"word": tok, "start": round(wt, 2), "end": round(wt + 0.32, 2)})
        wt += 0.34
    segments.append({"start": round(t, 2), "end": round(wt, 2), "text": text, "words": words})
    t = wt + 0.15
total = segments[-1]["end"]
transcript = {"language": "en", "provider": "test", "segments": segments}
meta = {"title": "Money mistakes", "description": "", "channel": "Test", "tags": ["money", "investing"], "duration": 90}
opts = {"num_clips": 3, "min_len": 20, "max_len": 40, "reframe": "smart", "niche": "finance",
        "language": "", "auto_publish": False}

# ---- clip selection ---------------------------------------------------------
clips = clipper.select_clips(transcript, meta, [], [], opts, lambda m: None)
check(1 <= len(clips) <= 3, f"heuristic picked {len(clips)} clip(s)")
check(all(opts["min_len"] * 0.7 <= c["duration"] <= opts["max_len"] + 1 for c in clips), "clip lengths within limits")
check(all(0.0 <= c["start"] < c["end"] <= total + 1 for c in clips), "clip timestamps valid")
check(all(c["hook"] and c["caption"] and c["hashtags"] for c in clips), "hook + caption + hashtags present")

# LLM output normalisation (what Gemini/Groq would return)
raw = [{"start": 5.0, "end": 40.0, "score": 91, "hook": "The biggest money mistake nobody mentions today",
        "caption": "Stop doing this.\nWhat would you change?", "hashtags": ["#Money", "investing", "#money", "a b c"],
        "reason": "bold claim", "trend_angle": ""},
       {"start": 10.0, "end": 45.0, "score": 80, "hook": "overlaps the first", "caption": "x", "hashtags": []},
       {"start": 500, "end": 600, "score": 99}]
norm = clipper.normalize(raw, segments, opts, "gemini")
check(len(norm) == 1 and norm[0]["score"] == 91, "normalize: snaps, drops overlaps and out-of-range clips")
check(norm[0]["hashtags"] == ["#Money", "#investing", "#abc"], "normalize: hashtags cleaned and de-duplicated")
check(len(norm[0]["hook"].split()) <= 12, "normalize: hook limited to 12 words")

# ---- rendering ----------------------------------------------------------------
c = clips[0]
words = render.clip_words(segments, c["start"], c["end"])
check(len(words) > 10, f"{len(words)} caption words in clip range")
ass = render.build_ass(words, c["hook"], c["start"], c["duration"])
check("Dialogue: 1," in ass and "Dialogue: 0," in ass, "ASS has hook + caption events")

for mode in ("smart", "fill", "blur"):
    out = tmp / f"out_{mode}" / "clip.mp4"
    render.render_clip(src, out, c["start"], c["end"], words, c["hook"], mode)
    info = render.probe(out)
    check(info["width"] == 1080 and info["height"] == 1920, f"render mode={mode}: 1080x1920")
    check(abs(info["duration"] - c["duration"]) < 0.6, f"render mode={mode}: duration {info['duration']:.1f}s")
    check(out.with_suffix(".jpg").exists(), f"render mode={mode}: thumbnail written")

# ---- editing: jump cuts, zooms, progress bar, music ---------------------------------------
from app import editor  # noqa: E402
import cv2  # noqa: E402

SCRIPT = [("so", 0), ("um", 0), ("here", 0), ("is", 0), ("the", 0), ("thing", 1.0), ("nobody", 0), ("tells", 0),
          ("you", 0), ("about", 0), ("money.", 1.4), ("Stop", 0), ("uh", 0), ("saving", 0), ("and", 0), ("start", 0),
          ("investing", 0), ("today.", 0.9)]
ewords, et = [], 5.0
for _ in range(3):
    for tok, extra in SCRIPT:
        ewords.append({"word": tok, "start": round(et, 2), "end": round(et + 0.32, 2)})
        et += 0.34 + extra
e_start, e_end = 4.5, min(et + 0.5, 88.0)
eo = editor.EditOptions()
shots = editor.plan_shots(ewords, e_start, e_end, eo)
etotal = editor.total_length(shots)
check(etotal < (e_end - e_start) - 4, f"tighten: {e_end - e_start:.1f}s -> {etotal:.1f}s of speech")
check(all(a.end <= b.start + 0.002 for a, b in zip(shots, shots[1:])), "shots are in order and never overlap")
check(len({round(sh.zoom, 2) for sh in shots}) > 1, f"zoom punch-ins planned ({len(shots)} shots)")
nw = editor.remap_words(ewords, shots, True)
check(not any(editor.is_filler(w["word"]) for w in nw) and nw[0]["start"] < 1.0, "filler words removed, captions start at 0")
check(all(0 <= w["start"] < w["end"] <= etotal + 0.01 for w in nw), "captions fit the edited timeline")
off = editor.plan_shots(ewords, e_start, e_end, editor.EditOptions(tighten=False, zoom=False))
check(len(off) == 1 and abs(off[0].length - (e_end - e_start)) < 0.002 and off[0].zoom == 1.0, "edits off -> untouched single shot")
nowords = editor.plan_shots([], 0, 30, eo)
check(abs(editor.total_length(nowords) - 30) < 0.01 and nowords[0].start == 0, "no word timings -> nothing cut, all 30s kept")

out = tmp / "edit_full" / "clip.mp4"
res = render.render_clip(src, out, e_start, e_end, ewords, "Edited hook", "fill", eo)
info = render.probe(out)
check(info["width"] == 1080 and info["height"] == 1920, "edited render is 1080x1920")
check(abs(info["duration"] - etotal) < 0.5 and abs(res["duration"] - etotal) < 0.01, f"edited length matches plan ({info['duration']:.1f}s)")
check(info["has_audio"], "edited render keeps audio")
cap = cv2.VideoCapture(str(out))
cap.set(cv2.CAP_PROP_POS_MSEC, info["duration"] * 0.85 * 1000)
ok_frame, frame = cap.read()
cap.release()
b, g, r = [int(v) for v in frame[75, 200]]
check(ok_frame and abs(r - 255) < 50 and abs(g - 92) < 60 and abs(b - 138) < 60, f"progress bar visible (pixel RGB {r},{g},{b})")
cap = cv2.VideoCapture(str(out)); cap.set(cv2.CAP_PROP_POS_MSEC, info["duration"] * 0.2 * 1000); _, early = cap.read(); cap.release()
check(not (abs(int(early[75, 1000][2]) - 255) < 50 and abs(int(early[75, 1000][1]) - 92) < 60), "progress bar is still short early in the clip")

# no progress bar / no zoom / no cuts still renders
res2 = render.render_clip(src, tmp / "edit_off" / "clip.mp4", e_start, e_end, ewords, "h", "blur",
                          editor.EditOptions(tighten=False, zoom=False, progress_bar=False))
check(abs(res2["duration"] - (e_end - e_start)) < 0.01 and res2["shots"] == 1, "all edits off renders a plain 1-shot clip")

# music
mdir = tmp / "music"
mdir.mkdir()
subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=44100", "-t", "4", str(mdir / "track one.wav")],
               check=True, capture_output=True)
settings.music_dir = mdir
check(render.list_music() == ["track one.wav"], "music folder listed")
check(render.resolve_music("auto", "seed").name == "track one.wav" and render.resolve_music("../../etc/passwd") is None
      and render.resolve_music("") is None, "music choice resolves safely (no path escape)")
mp = render.resolve_music("track one.wav")
res3 = render.render_clip(src, tmp / "edit_music" / "clip.mp4", e_start, e_end, ewords, "h", "fill", eo, mp)
i3 = render.probe(tmp / "edit_music" / "clip.mp4")
check(i3["has_audio"] and abs(i3["duration"] - res3["duration"]) < 0.5, "render with looping music track (4s track, longer clip)")

# source with no audio at all
silent = tmp / "silent.mp4"
subprocess.run(["ffmpeg", "-y", "-i", str(src), "-t", "30", "-an", "-c:v", "copy", str(silent)], check=True, capture_output=True)
render.render_clip(silent, tmp / "edit_noaudio" / "clip.mp4", 5, 25, [w for w in ewords if w["end"] < 25], "h", "fill", eo)
check(not render.probe(tmp / "edit_noaudio" / "clip.mp4")["has_audio"], "silent source without music renders (no audio track)")
render.render_clip(silent, tmp / "edit_noaudio_m" / "clip.mp4", 5, 25, [w for w in ewords if w["end"] < 25], "h", "fill", eo, mp)
check(render.probe(tmp / "edit_noaudio_m" / "clip.mp4")["has_audio"], "silent source + music gets the music track")
settings.music_dir = tmp / "no-music"

# ---- trend feed parsing (sample feeds in the documented RSS shape; no network) ------------------
TRENDS_XML = (b'<?xml version="1.0"?><rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>'
              b'<item><title>ipl auction</title><ht:approx_traffic>200K+</ht:approx_traffic>'
              b'<ht:news_item><ht:news_item_title>IPL auction &amp;#39;live&amp;#39; updates</ht:news_item_title></ht:news_item></item>'
              b'<item><title>union budget</title><ht:approx_traffic>50K+</ht:approx_traffic></item></channel></rss>')
NEWS_XML = (b'<?xml version="1.0"?><rss version="2.0"><channel><item><title>RBI holds repo rate - The Hindu</title></item>'
            b'<item><title>Gold hits record high - Mint</title></item></channel></rss>')


class _Resp:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass


trends.httpx.get = lambda url, **k: _Resp(TRENDS_XML if "trending" in url else NEWS_XML)
tl = trends.get_trends("ZZ")
check(len(tl) == 2 and tl[0]["title"] == "ipl auction" and tl[0]["traffic"] == "200K+" and tl[0]["news"], "trends RSS parsed")
nl = trends.topic_news(["rbi"], "ZZ")
check(nl == ["RBI holds repo rate", "Gold hits record high"], "news RSS parsed, source suffix stripped")
check(trends.topic_keywords({"title": "How to save money fast", "tags": ["finance"]}, "stocks")[:2] == ["stocks", "finance"],
      "topic keywords: niche first, then tags")
trends._cache.clear()

# ---- API + pipeline (download / transcribe stubbed) ---------------------------------------
pipeline.downloader.download = lambda url, wd, prog=None: ({**meta, "source_file": str(src)}, src)
pipeline.transcribe.transcribe = lambda *a, **k: transcript
pipeline.trends.get_trends = lambda geo, limit=20: [{"title": "Union Budget", "traffic": "200K+", "news": []}]
pipeline.trends.topic_news = lambda q, geo, per_query=5: ["RBI keeps repo rate unchanged"]

with TestClient(app) as client:
    h = client.get("/api/health").json()
    check(h["ffmpeg"] and h["llm_provider"] == "none" and not h["instagram"] and h["music_tracks"] == [], "GET /api/health")
    check(client.get("/").status_code == 200, "GET / serves the UI")
    body = {"url": "https://www.youtube.com/watch?v=abc123", "num_clips": 2, "min_len": 20, "max_len": 40}
    check(client.post("/api/jobs", json=body).status_code == 400, "job rejected without rights confirmation")
    check(client.post("/api/jobs", json={**body, "rights_confirmed": True, "url": "https://evil.example/x"}).status_code == 400,
          "job rejected for non-YouTube URL")
    check(client.post("/api/jobs", json={**body, "rights_confirmed": True, "url": "http://localhost/secret"}).status_code == 400,
          "job rejected for localhost URL")
    res = client.post("/api/jobs", json={**body, "rights_confirmed": True})
    check(res.status_code == 200, "job created")
    job_id = res.json()["id"]
    for _ in range(120):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("review", "error"):
            break
        time.sleep(1)
    check(job["status"] == "review", f"pipeline finished (status={job['status']} {job.get('error', '')})")
    check(job["trends"] and job["news"], "trend research stored on job")
    ready = [x for x in job["clips"] if x["status"] == "ready"]
    check(len(ready) == len(job["clips"]) >= 1, f"{len(ready)} clip(s) rendered")
    cid = ready[0]["id"]
    r = client.get(f"/media/{job_id}/{cid}.mp4")
    check(r.status_code == 200 and r.headers["content-type"] == "video/mp4", "clip served at /media")
    check(client.get(f"/media/{job_id}/source.mp4").status_code == 404, "source video is NOT publicly served")
    check(client.get(f"/media/{job_id}/../{job_id}/job.json").status_code in (404, 422), "path traversal blocked")

    check(client.patch(f"/api/jobs/{job_id}/clips/{cid}", json={"caption": "New caption", "hashtags": ["a", "#b", "b"]}).status_code == 200,
          "caption/hashtag edit")
    saved = next(x for x in client.get(f"/api/jobs/{job_id}").json()["clips"] if x["id"] == cid)
    check(saved["caption"] == "New caption" and saved["hashtags"] == ["#a", "#b"], "edit persisted")

    rr = client.post(f"/api/jobs/{job_id}/clips/{cid}/rerender", json={"hook": "A brand new hook"})
    check(rr.status_code == 200, "re-render with new hook accepted")
    for _ in range(60):
        cl = next(x for x in client.get(f"/api/jobs/{job_id}").json()["clips"] if x["id"] == cid)
        if cl["status"] != "rendering":
            break
        time.sleep(1)
    check(cl["status"] == "ready" and cl["hook"] == "A brand new hook", "re-render finished")

    check(client.post(f"/api/jobs/{job_id}/clips/{cid}/publish").status_code == 400, "publish blocked until Instagram configured")

    # ---- Instagram flow against a mocked Graph API ----
    settings.ig_user_id, settings.ig_access_token = "1789", "SECRET_TOKEN"
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        p = request.url.path
        if request.method == "POST" and p.endswith("/1789/media"):
            form = request.content.decode()
            assert "media_type=REELS" in form
            return httpx.Response(200, json={"id": "container1", "uri": "https://rupload.facebook.com/ig-api-upload/v23.0/container1"})
        if request.method == "POST" and "rupload" in str(request.url):
            assert request.headers["authorization"] == "OAuth SECRET_TOKEN" and request.headers["file_size"].isdigit()
            return httpx.Response(200, json={"success": True})
        if request.method == "GET" and p.endswith("/container1"):
            return httpx.Response(200, json={"status_code": "FINISHED", "id": "container1"})
        if request.method == "POST" and p.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "media77"})
        if request.method == "GET" and p.endswith("/media77"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/XYZ/"})
        return httpx.Response(400, json={"error": {"message": "unexpected " + p, "code": 1}})

    instagram._client = lambda: httpx.Client(transport=httpx.MockTransport(handler))
    check(client.post(f"/api/jobs/{job_id}/clips/{cid}/publish").status_code == 200, "publish accepted")
    for _ in range(30):
        cl = next(x for x in client.get(f"/api/jobs/{job_id}").json()["clips"] if x["id"] == cid)
        if cl["publish"].get("status") in ("published", "error"):
            break
        time.sleep(0.5)
    check(cl["publish"].get("status") == "published" and cl["publish"]["permalink"].endswith("/reel/XYZ/"),
          f"resumable-upload publish flow ok ({cl['publish']})")
    check(client.post(f"/api/jobs/{job_id}/clips/{cid}/publish").status_code == 409, "double-publish blocked")

    # public-URL mode
    settings.public_base_url = "https://example.trycloudflare.com"
    seen = {}

    def handler2(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/1789/media"):
            seen["form"] = request.content.decode()
            return httpx.Response(200, json={"id": "container1"})
        return handler(request)

    instagram._client = lambda: httpx.Client(transport=httpx.MockTransport(handler2))
    res2 = instagram.publish_reel(tmp / "source.mp4", "cap", "https://example.trycloudflare.com/media/a/b.mp4", poll_seconds=5, log=lambda m: None)
    check("video_url=" in seen["form"] and res2["media_id"] == "media77", "public-URL publish flow ok")

    # error path + token redaction
    instagram._client = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": {"message": "Bad token SECRET_TOKEN", "code": 190}})))
    try:
        instagram.publish_reel(src, "cap", None, log=lambda m: None)
        check(False, "error path should raise")
    except instagram.IGError as exc:
        check("SECRET_TOKEN" not in str(exc) and "190" in str(exc), "Instagram errors surfaced with token redacted")

    # auth middleware
    settings.app_password = "pw123"
    check(client.get("/api/health").status_code == 401, "APP_PASSWORD blocks UI/API without login")
    check(client.get("/api/health", auth=("me", "pw123")).status_code == 200, "APP_PASSWORD accepts correct password")
    check(client.get(f"/media/{job_id}/{cid}.mp4").status_code == 200, "/media stays reachable for Instagram")

    # gateway mode: ORIGIN_SECRET locks everything, including /media
    settings.app_password, settings.origin_secret = "", "gw-secret-1"
    check(client.get("/api/health").status_code == 403, "ORIGIN_SECRET: request without header refused")
    check(client.get("/api/health", headers={"X-Origin-Secret": "wrong"}).status_code == 403, "ORIGIN_SECRET: wrong header refused")
    check(client.get(f"/media/{job_id}/{cid}.mp4").status_code == 403, "ORIGIN_SECRET: /media also locked")
    check(client.get("/api/health", headers={"X-Origin-Secret": "gw-secret-1"}).status_code == 200, "ORIGIN_SECRET: correct header accepted")
    rng = client.get(f"/media/{job_id}/{cid}.mp4", headers={"X-Origin-Secret": "gw-secret-1", "Range": "bytes=0-99"})
    check(rng.status_code == 206 and len(rng.content) == 100, "video Range requests work (needed for playback)")

print(f"\nAll {ok_count} checks passed.")
