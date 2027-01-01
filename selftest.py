"""Offline self-test: python selftest.py

Builds a synthetic 90s video + transcript, then exercises clip picking, FFmpeg rendering, the
FastAPI endpoints (with download/transcribe stubbed out) and the Instagram publish flow
(against a mocked Graph API). It makes NO real network calls.
"""
import json
import os
import re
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

from app import campaigns, clipper, downloader, ig_oauth, instagram, jobs, library, montage, montage_analyze, montage_mlt, montage_render, pipeline, render, storage, studio, style, trends, ugc, ugc_media, ugc_render, upload  # noqa: E402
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
bundled = Path(__file__).parent / "assets" / "music"
bundled_tracks = sorted(p.name for p in bundled.glob("*.mp3"))
check(set(bundled_tracks) >= {"chill-lofi.mp3", "cinematic-ambient.mp3", "deep-focus.mp3", "modern-tech.mp3",
                            "upbeat-energy.mp3", "suspense-tension.mp3", "dramatic-bed.mp3"},
      f"bundled music tracks present ({bundled_tracks})")
settings.music_dir = bundled
check(render.list_music() == bundled_tracks, "list_music sees the bundled tracks")
bm = render.resolve_music("chill-lofi.mp3")
check(bm is not None and bm.exists() and render.music_file("../README.txt") is None, "bundled track resolves and path escape is blocked")
res_b = render.render_clip(src, tmp / "edit_bundled" / "clip.mp4", e_start, e_end, ewords, "h", "fill", eo, bm)
check(render.probe(tmp / "edit_bundled" / "clip.mp4")["has_audio"] and res_b["duration"] > 5,
      "render with a selected bundled music track")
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

# ---- style prompt overrides + upload helpers --------------------------------
ov = style.apply_style_overrides({"tighten": True, "zoom": True, "reframe": "smart", "music": "auto"},
                                 "snappy pacing, no zooms, blurred background, no music")
check(ov["tighten"] is True and ov["silence_gap"] == 0.28, "style: snappy pacing lowers the silence threshold")
check(ov["zoom"] is False and ov["reframe"] == "blur" and ov["music"] == "", "style: clear requests flip zoom/reframe/music")
plain = style.apply_style_overrides({"zoom": True}, "make it feel premium and cinematic")
check(plain["zoom"] is True, "style: vague wording does not flip controls")
check(upload.extension_of("clip.MOV") == ".mov", "upload: extension check is case-insensitive")
try:
    upload.extension_of("notes.txt")
    check(False, "upload: .txt should be rejected")
except Exception as exc:
    check(getattr(exc, "status_code", None) == 400, "upload: unsupported type rejected")
copy = clipper.heuristic_full_copy(transcript, meta, {"niche": "finance"})
check(copy["hook"] and copy["caption"] and copy["hashtags"], "full-reel heuristic writes hook, caption, hashtags")
user_copy = clipper.write_full_copy(transcript, meta, [], [], {"hook": "My custom hook", "caption": "Mine", "hashtags": ["#Mine"]})
check(user_copy["hook"] == "My custom hook" and user_copy["caption"] == "Mine" and user_copy["hashtags"] == ["#Mine"],
      "full-reel user hook/caption/hashtags win")
ass_off = render.build_ass(words, "HOOK", 0.0, 10.0, captions=False, hook_overlay=False)
check("Dialogue:" not in ass_off, "captions and hook overlay can be switched off")
ass_style = render.build_ass(words, "HOOK", 0.0, 10.0, caption_color="#00FF88", caption_size=64, caption_margin_v=300)
check("Style: Cap,Arial,64," in ass_style and ",300,1" in ass_style, "caption size and vertical position land in ASS")
check(render.hex_to_ass("#00FF88") == "&H0088FF00&", "caption highlight colour converts to ASS BGR")

# ---- YouTube download helpers (offline) --------------------------------------
check(downloader.strip_ansi("\x1b[0;31mERROR:\x1b[0m unable to download") == "ERROR: unable to download",
      "ANSI escape codes are stripped from yt-dlp errors")
check(downloader.strip_ansi("[0;31mERROR: [0m HTTP Error 403") == "ERROR:  HTTP Error 403",
      "bare colour codes without ESC are stripped")
check(downloader.is_forbidden_error("ERROR: unable to download video data: HTTP Error 403: Forbidden"),
      "403 / Forbidden errors are detected")
check(downloader.cookies_from_browser_tuple("chrome") == ("chrome", None, None, None),
      "cookies-from-browser accepts chrome")
check(downloader.cookies_from_browser_tuple("Safari:Default") == ("safari", "Default", None, None),
      "cookies-from-browser accepts safari with a profile")
try:
    downloader.cookies_from_browser_tuple("netscape")
    check(False, "unsupported browser should be rejected")
except ValueError:
    check(True, "unsupported cookies-from-browser value is rejected")

settings.ytdlp_cookies_from_browser = "brave"
opts = downloader.build_ydl_opts(tmp / "ydl", player_clients=["web_safari"])
check(opts["no_color"] is True and "ejs:github" in opts["remote_components"],
      "yt-dlp opts disable colour and allow EJS remote components")
check(opts["cookiesfrombrowser"][0] == "brave" and opts["extractor_args"]["youtube"]["player_client"] == ["web_safari"],
      "yt-dlp opts pass cookies-from-browser and player_client fallback")
settings.ytdlp_cookies_from_browser = ""

class _FakeYDL:
    attempts = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        clients = ((self.opts.get("extractor_args") or {}).get("youtube") or {}).get("player_client")
        _FakeYDL.attempts.append({"download": download, "clients": clients, "no_color": self.opts.get("no_color")})
        if not clients:
            raise RuntimeError("\x1b[0;31mERROR:\x1b[0m unable to download video data: HTTP Error 403: Forbidden")
        dest = Path(self.opts["outtmpl"].replace("%(ext)s", "mp4"))
        dest.write_bytes(b"fake-mp4")
        return {"id": "abc", "title": "Fallback video", "duration": 42, "webpage_url": url,
                "channel": "Test", "tags": [], "description": ""}

ydl_dir = tmp / "ydl-fallback"
meta_fb, path_fb = downloader.download("https://www.youtube.com/watch?v=abc123", ydl_dir, ydl_cls=_FakeYDL)
check(len(_FakeYDL.attempts) == 2 and _FakeYDL.attempts[0]["download"] is True and _FakeYDL.attempts[0]["clients"] is None,
      "download uses a single extract_info(download=True) pass")
check(_FakeYDL.attempts[1]["clients"] == ["default", "-web_embedded"] and meta_fb["title"] == "Fallback video" and path_fb.exists(),
      "403 on the default client falls back to the next player_client strategy")

class _Always403:
    def __init__(self, opts):
        self.opts = opts
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def extract_info(self, url, download=False):
        raise RuntimeError("[0;31mERROR: [0m HTTP Error 403: Forbidden")

try:
    downloader.download("https://www.youtube.com/watch?v=abc123", tmp / "ydl-403", ydl_cls=_Always403)
    check(False, "persistent 403 should raise")
except RuntimeError as exc:
    msg = str(exc)
    check("YTDLP_COOKIES_FROM_BROWSER=chrome" in msg and "Upload Raw Video" in msg and "\x1b" not in msg and "[0;31m" not in msg,
          "persistent 403 returns actionable guidance without ANSI codes")

# Config reads YTDLP_COOKIES_FROM_BROWSER from the environment on Settings init.
_old = os.environ.get("YTDLP_COOKIES_FROM_BROWSER")
os.environ["YTDLP_COOKIES_FROM_BROWSER"] = "firefox"
from app.config import Settings  # noqa: E402
check(Settings().ytdlp_cookies_from_browser == "firefox", "Settings reads YTDLP_COOKIES_FROM_BROWSER")
if _old is None:
    os.environ.pop("YTDLP_COOKIES_FROM_BROWSER", None)
else:
    os.environ["YTDLP_COOKIES_FROM_BROWSER"] = _old

# ---- Edit Studio (offline) ---------------------------------------------------
check(set(studio.list_sfx()) >= {"whoosh", "pop", "click", "boom", "whoosh_soft", "paper"},
      "bundled sound effects listed")
from app import captions, motion, sound
check(motion.ease_out_cubic(0) == 0 and motion.ease_out_cubic(1) == 1 and motion.ease_in_out_quint(0.5) == 0.5,
      "easing curves start, end, and ease")
check(motion.spring(0) == 0 and motion.spring(0.45) > 1.0 and abs(motion.spring(1.2) - 1) < 0.08,
      "spring overshoots, then settles")
chunks = captions.chunk_words([
    {"word": "Stop", "start": 0.0, "end": 0.2},
    {"word": "doing", "start": 0.2, "end": 0.4},
    {"word": "this.", "start": 0.4, "end": 0.7},
    {"word": "Now", "start": 1.4, "end": 1.6},
])
check(len(chunks) == 2 and len(chunks[0]) == 3 and chunks[1][0]["word"] == "Now",
      "kinetic captions chunk into short phrases")
spaced = sound.schedule([
    {"t": 0.0, "type": "zoom"}, {"t": 0.05, "type": "emphasis"}, {"t": 0.1, "type": "cut"},
    {"t": 1.2, "type": "swap"},
], intensity="full")
check(len(spaced) == 2 and spaced[1]["sfx"] == "boom", "sound design keeps a gap and caps hits per second")
from app import broll, cards, cutout, export_project, taste
check(taste.PRESETS["explainer"]["caption_preset"] == "explainer" and taste.SAFE_9x16["top"] >= 160,
      "taste presets include the tech explainer safe zone")
check(len(taste.space_events([{"t": 0.2}, {"t": 0.4}, {"t": 2.2}], gap=1.6, limit=2)) == 2,
      "taste layer spaces overlapping stimuli")
queries = broll.rank_queries("Show the laptop screen and the city street")
check(queries and any("laptop" in q or "screen" in q or "city" in q for q in queries),
      "semantic picker builds a visual query from the line")
card_src = tmp / "shot.png"
subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=white:s=640x360:d=1", "-frames:v", "1", "-update", "1", str(card_src)], capture_output=True)
card_out = cards.style_card(card_src, tmp / "card.png")
check(card_out.is_file() and card_out.stat().st_size > 1000, "screenshot card gets rounded corners and a window bar")
check(cutout.available() in (True, False), "cutout reports whether local segmentation is installed")
export_dir = tmp / "export"
export_dir.mkdir()
sample_vid = tmp / "export-src.mp4"
subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x560:d=1", "-pix_fmt", "yuv420p", str(sample_vid)], capture_output=True)
export_project.write_fcpxml(sample_vid, export_dir / "project.fcpxml", 2.0, "Sample")
export_project.write_otio(sample_vid, export_dir / "project.otio", 2.0, "Sample")
zipped = export_project.write_zip(sample_vid, export_dir / "project.zip", {"project.fcpxml": export_dir / "project.fcpxml"})
check((export_dir / "project.fcpxml").read_text().startswith("<?xml") and "Timeline.1" in (export_dir / "project.otio").read_text() and zipped.is_file(),
      "editable export writes FCPXML, OpenTimelineIO, and a zip")
plan = studio.fallback_plan(segments, clips[0]["start"], clips[0]["end"], clips[0]["hook"], "viral")
check(plan["source"] == "fallback" and plan["events"] and plan["caption_style"] == "hormozi",
      "offline Automatic Edit builds a viral plan")
check(any(e.get("type") == "emphasis" for e in plan["events"]), "fallback plan marks emphasis words")
plan_dir = tmp / "planjob"
plan_dir.mkdir()
saved = studio.save_plan(plan_dir, "abc123abc123", plan)
loaded = studio.load_plan(plan_dir, "abc123abc123")
check(loaded["caption_style"] == saved["caption_style"] and loaded["events"], "edit plan save/load")
for grade in ("warm", "cinematic", "bw", "vibrant", "none"):
    vf = render.studio_video_filters({"grade": grade, "vignette": grade == "cinematic", "grain": False,
                                      "hook_zoom": grade == "viral", "transition": "flash" if grade == "warm" else "cut"})
    check(isinstance(vf, str), f"studio filter chain builds for grade={grade}")
check("vignette" in render.studio_video_filters({"grade": "cinematic", "vignette": True}), "cinematic plan enables vignette")
studio_plan = studio.apply_preset(plan, "suspense")
studio_plan["broll"] = []
studio_plan["sfx"] = True
studio_plan["events"] = [{"t": 0.0, "type": "sfx", "sfx": "whoosh"}, {"t": 1.2, "type": "emphasis", "word": "secret", "sfx": "pop"}]
studio_out = tmp / "studio" / "clip.mp4"
render.render_clip(src, studio_out, e_start, e_end, ewords, "Studio hook", "fill", eo, None, studio_plan)
info_s = render.probe(studio_out)
check(studio_out.exists() and info_s["width"] == 1080 and info_s["height"] == 1920 and info_s["has_audio"],
      "studio render with grade, SFX, captions, and hook produces a 9:16 reel")

# ---- API + pipeline (download / transcribe stubbed) ---------------------------------------
pipeline.downloader.download = lambda url, wd, prog=None: ({**meta, "source_file": str(src)}, src)
pipeline.transcribe.transcribe = lambda *a, **k: transcript
pipeline.trends.get_trends = lambda geo, limit=20: [{"title": "Union Budget", "traffic": "200K+", "news": []}]
pipeline.trends.topic_news = lambda q, geo, per_query=5: ["RBI keeps repo rate unchanged"]

with TestClient(app) as client:
    h = client.get("/api/health").json()
    check(h["ffmpeg"] and h["llm_provider"] == "none" and not h["instagram"] and h["music_tracks"] == [], "GET /api/health")
    home = client.get("/")
    check(home.status_code == 200 and "Upload Raw Video" in home.text and "Full Reel Edit" in home.text,
          "GET / serves the UI with upload + edit modes")
    check("#/youtube" in home.text and "#/upload" in home.text and "#/edit" in home.text
          and "#/ugc" in home.text and "#/montage" in home.text and "#/campaigns" in home.text and "#/saved" in home.text and "hashchange" in home.text,
          "UI exposes hash routes for the sidebar views")
    check("Write script" in home.text and "Assemble ad" in home.text and "Saved Videos" in home.text,
          "UI includes the UGC ad builder and Saved Videos")
    check("Generate strategy and calendar" in home.text and "Export CSV" in home.text,
          "UI includes the campaigns planner")
    check("#/post" in home.text and "Post Content" in home.text and "Connect Instagram" in home.text,
          "UI includes Post Content and Connect Instagram")
    check("Delete whole job" in home.text and "Delete selected" in home.text,
          "UI includes job and bulk saved-video deletion")
    check("Saved ✓ — view in Saved Videos" in home.text,
          "generation review points finished clips at Saved Videos")
    check(h.get("max_upload_mb") and ".mp4" in h.get("upload_extensions", []), "health reports upload limits")
    check("Preview" in home.text and "+ Upload music" in home.text, "UI includes music preview and upload controls")

    settings.music_dir = Path(__file__).parent / "assets" / "music"
    listed = client.get("/api/music").json()["tracks"]
    check("chill-lofi.mp3" in listed and "upbeat-energy.mp3" in listed, "GET /api/music lists bundled tracks")
    preview = client.get("/api/music/chill-lofi.mp3")
    check(preview.status_code == 200 and preview.headers["content-type"].startswith("audio/") and len(preview.content) > 10000,
          "bundled track can be previewed")
    check(client.get("/api/music/../README.txt").status_code in (404, 422), "music preview blocks path traversal")
    bad_music = client.post("/api/music/upload", files={"file": ("notes.txt", b"not audio", "text/plain")})
    check(bad_music.status_code == 400, "music upload rejects unsupported formats")
    wav_bytes = (tmp / "music" / "track one.wav").read_bytes()
    up_music = client.post("/api/music/upload", files={"file": ("../../My Song!.wav", wav_bytes, "audio/wav")})
    check(up_music.status_code == 200, f"custom music upload accepted ({up_music.status_code} {up_music.text[:160]})")
    uploaded_name = up_music.json()["name"]
    check(uploaded_name == "My-Song.wav" and "My-Song.wav" in up_music.json()["tracks"],
          "uploaded music filename is sanitised")
    check(client.get("/api/music/My-Song.wav").status_code == 200, "uploaded music can be previewed")
    (settings.music_dir / "My-Song.wav").unlink(missing_ok=True)
    settings.music_dir = tmp / "no-music"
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
    listed_saved = client.get("/api/saved").json()["videos"]
    auto = next((v for v in listed_saved if v["job_id"] == job_id and v["clip_id"] == cid), None)
    check(auto and auto["source_type"] == "youtube" and auto["video_url"].endswith(".mp4"),
          "successful render auto-saves into the library")
    check(client.get(auto["video_url"]).status_code == 200, "saved video media is served")
    check(any(v["id"] == auto["id"] for v in client.get("/api/saved?source=youtube").json()["videos"]),
          "saved videos can be filtered by source")
    check(any(v["id"] == auto["id"] for v in client.get("/api/saved?q=" + auto["title"][:8]).json()["videos"]),
          "saved videos can be searched")
    check(client.get("/api/editables").json()["clips"], "Edit Studio lists finished clips")
    plats = client.get("/api/publishers").json()["platforms"]
    check(any(p["id"] == "instagram" and p["enabled"] for p in plats)
          and any(p["id"] == "tiktok" and not p["enabled"] for p in plats),
          "publisher registry lists Instagram and coming-soon platforms")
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

    page = client.get(f"/edit/{job_id}/{cid}")
    check(page.status_code == 200 and "Edit Studio" in page.text and "Automatic Edit" in page.text, "Edit Studio page serves")
    auto = client.post(f"/api/jobs/{job_id}/clips/{cid}/auto-edit?preset=podcast")
    check(auto.status_code == 200 and auto.json()["plan"]["preset"] == "podcast", "auto-edit API returns a plan")
    plan_body = auto.json()["plan"]
    plan_body["cta_text"] = "Follow for more"
    saved_plan = client.put(f"/api/jobs/{job_id}/clips/{cid}/plan", json={"plan": plan_body})
    check(saved_plan.status_code == 200 and saved_plan.json()["plan"]["cta_text"] == "Follow for more", "edit plan save API")
    check(client.get(f"/api/jobs/{job_id}/clips/{cid}/plan").json()["plan"]["preset"] == "podcast", "edit plan load API")
    broll_img = tmp / "broll.jpg"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=orange:s=640x640", "-frames:v", "1", str(broll_img)],
                   check=True, capture_output=True)
    with open(broll_img, "rb") as fh:
        up_b = client.post(f"/api/jobs/{job_id}/clips/{cid}/broll",
                           files={"file": ("cutaway.jpg", fh, "image/jpeg")},
                           data={"at": "1.0", "duration": "1.2", "mode": "pip", "keyword": "studio"})
    check(up_b.status_code == 200 and up_b.json()["plan"]["broll"], "B-roll upload stored on the plan")
    bad_b = client.post(f"/api/jobs/{job_id}/clips/{cid}/broll", files={"file": ("x.txt", b"nope", "text/plain")})
    check(bad_b.status_code == 400, "B-roll upload rejects unsupported types")
    rr_studio = client.post(f"/api/jobs/{job_id}/clips/{cid}/studio-render")
    check(rr_studio.status_code == 200, "studio re-render accepted")
    for _ in range(90):
        cl = next(x for x in client.get(f"/api/jobs/{job_id}").json()["clips"] if x["id"] == cid)
        if cl["status"] != "rendering":
            break
        time.sleep(1)
    check(cl["status"] == "ready", f"studio re-render finished ({cl.get('error', '')})")
    studio_saved = next((v for v in client.get("/api/saved").json()["videos"] if v["job_id"] == job_id and v["clip_id"] == cid), None)
    check(studio_saved and studio_saved["source_type"] == "edit_studio", "studio re-render updates the saved video")
    check(client.get(f"/media/{job_id}/{cid}.mp4").status_code == 200, "edited studio output is downloadable")
    check(client.get(f"/api/jobs/{job_id}/clips/{cid}/previous.mp4").status_code == 200, "previous render kept for comparison")
    check(client.get("/api/sfx").json()["sfx"] and client.get("/api/sfx/whoosh").status_code == 200, "SFX preview endpoints")

    # custom editing controls on re-render
    rr2 = client.post(f"/api/jobs/{job_id}/clips/{cid}/rerender", json={
        "hook": " Tweaked hook", "tighten": False, "zoom": False, "progress_bar": False,
        "captions": False, "hook_overlay": False, "reframe": "blur", "silence_gap": 0.8,
        "caption_color": "#00FF88", "caption_size": 64, "caption_margin_v": 280, "music_volume": 0.1,
    })
    check(rr2.status_code == 200, "re-render with custom editing controls accepted")
    for _ in range(90):
        cl = next(x for x in client.get(f"/api/jobs/{job_id}").json()["clips"] if x["id"] == cid)
        if cl["status"] != "rendering":
            break
        time.sleep(1)
    check(cl["status"] == "ready" and cl["edit_options"]["tighten"] is False and cl["edit_options"]["reframe"] == "blur",
          "re-render stored and applied custom editing controls")
    check(cl["edit"]["shots"] == 1, "turning jump cuts and zooms off re-renders a single shot")

    # ---- raw video upload: validation + Full Reel Edit + Highlight Clips ----
    with open(src, "rb") as fh:
        bad = client.post("/api/jobs/upload", files={"file": ("notes.txt", fh, "text/plain")},
                          data={"rights_confirmed": "true"})
    check(bad.status_code == 400, "upload rejects unsupported file types")
    with open(src, "rb") as fh:
        norights = client.post("/api/jobs/upload", files={"file": ("raw.mp4", fh, "video/mp4")},
                               data={"rights_confirmed": "false", "edit_mode": "full"})
    check(norights.status_code == 400, "upload rejected without rights confirmation")

    def wait_job(jid, seconds=180):
        job = {}
        for _ in range(seconds):
            job = client.get(f"/api/jobs/{jid}").json()
            if job["status"] in ("review", "error"):
                return job
            time.sleep(1)
        return job

    with open(src, "rb") as fh:
        up = client.post("/api/jobs/upload", files={"file": ("studio-take.mp4", fh, "video/mp4")},
                         data={"rights_confirmed": "true", "edit_mode": "full", "num_clips": "2",
                               "min_len": "20", "max_len": "40", "reframe": "fill",
                               "style_prompt": "snappy pacing, punchy hook",
                               "hook": "Full reel hook", "caption": "Full reel caption",
                               "hashtags": "#studio #reel", "trim_start": "2", "trim_end": "40"})
    check(up.status_code == 200, f"raw upload accepted ({up.status_code} {up.text[:200]})")
    full_id = up.json()["id"]
    saved_src = list((Path(settings.jobs_dir) / full_id).glob("source.*"))
    check(saved_src and saved_src[0].stat().st_size == src.stat().st_size, "upload streamed the file into the job folder")
    full_job = wait_job(full_id)
    check(full_job["status"] == "review", f"full reel pipeline finished (status={full_job['status']} {full_job.get('error', '')})")
    check(full_job.get("source") == "upload" and len(full_job["clips"]) == 1, "full reel mode produced exactly one clip")
    fc = full_job["clips"][0]
    check(fc["status"] == "ready" and fc["hook"] == "Full reel hook" and fc["caption"] == "Full reel caption",
          "full reel used the user hook and caption")
    check(abs(fc["start"] - 2) < 0.05 and abs(fc["end"] - 40) < 0.05, "full reel honoured trim start/end")
    check(full_job["options"].get("silence_gap") == 0.28, "style prompt applied snappy pacing on the upload job")
    r = client.get(f"/media/{full_id}/{fc['id']}.mp4")
    check(r.status_code == 200 and r.headers["content-type"] == "video/mp4" and len(r.content) > 1000,
          "full reel MP4 is downloadable")
    check(client.get(f"/media/{full_id}/source.mp4").status_code == 404, "uploaded source is not publicly served")

    with open(src, "rb") as fh:
        up2 = client.post("/api/jobs/upload", files={"file": ("highlights.mp4", fh, "video/mp4")},
                          data={"rights_confirmed": "true", "edit_mode": "highlights", "num_clips": "2",
                                "min_len": "20", "max_len": "40", "reframe": "fill"})
    check(up2.status_code == 200, "highlight-mode upload accepted")
    hi_id = up2.json()["id"]
    hi_job = wait_job(hi_id)
    check(hi_job["status"] == "review", f"highlight upload pipeline finished (status={hi_job['status']} {hi_job.get('error', '')})")
    ready_hi = [x for x in hi_job["clips"] if x["status"] == "ready"]
    check(1 <= len(ready_hi) <= 2, f"highlight mode rendered {len(ready_hi)} clip(s) from the raw video")
    hid = ready_hi[0]["id"]
    r = client.get(f"/media/{hi_id}/{hid}.mp4")
    check(r.status_code == 200 and len(r.content) > 1000, "highlight clip from raw upload is downloadable")
    listed = client.get("/api/jobs").json()
    check(any(j["id"] == full_id and j.get("source") == "upload" for j in listed), "recent jobs include the upload")
    saved_all = client.get("/api/saved").json()["videos"]
    check(any(v["job_id"] == full_id and v["source_type"] == "raw_full" for v in saved_all),
          "full reel render is saved as raw_full")
    check(any(v["job_id"] == hi_id and v["source_type"] == "raw_highlights" for v in saved_all),
          "highlight render is saved as raw_highlights")
    check(any(v["job_id"] == job_id and v["clip_id"] == cid for v in saved_all),
          "the edited YouTube clip remains in Saved Videos")

    # import an older finished clip that is not yet in the library
    orphan_job, orphan_clip = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
    orphan_dir = Path(settings.jobs_dir) / orphan_job / "clips"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    shutil_src = Path(settings.jobs_dir) / job_id / "clips" / f"{cid}.mp4"
    (orphan_dir / f"{orphan_clip}.mp4").write_bytes(shutil_src.read_bytes())
    jpg = shutil_src.with_suffix(".jpg")
    if jpg.exists():
        (orphan_dir / f"{orphan_clip}.jpg").write_bytes(jpg.read_bytes())
    (Path(settings.jobs_dir) / orphan_job / "job.json").write_text(json.dumps({
        "id": orphan_job, "url": "https://youtu.be/orphan", "source": "youtube", "filename": "",
        "options": {"edit_mode": "highlights"}, "status": "review", "meta": {"title": "Imported orphan"},
        "clips": [{"id": orphan_clip, "status": "ready", "hook": "Imported orphan", "caption": "old caption",
                   "hashtags": ["#old"], "duration": 12, "studio": False}],
        "created": time.time(),
    }), encoding="utf-8")
    imported = library.import_existing()
    check(imported >= 1, "startup import copies finished clips that were not in the library")
    check(any(v["job_id"] == orphan_job and v["title"] == "Imported orphan" for v in client.get("/api/saved").json()["videos"]),
          "imported clip appears in Saved Videos")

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

    full_saved = next(v for v in client.get("/api/saved").json()["videos"] if v["job_id"] == full_id)
    check(client.patch(f"/api/saved/{full_saved['id']}", json={"caption": "Saved caption", "hashtags": ["reel"]}).status_code == 200,
          "saved video caption can be edited")
    check(client.post(f"/api/saved/{full_saved['id']}/publish").status_code == 200, "Instagram publish from Saved Videos accepted")
    posted = {}
    for _ in range(30):
        posted = client.get(f"/api/saved/{full_saved['id']}").json()
        last = (posted.get("posts") or [{}])[-1]
        if last.get("status") in ("published", "error"):
            break
        time.sleep(0.5)
    last = (posted.get("posts") or [{}])[-1]
    check(last.get("status") == "published" and str(last.get("permalink", "")).endswith("/reel/XYZ/"),
          f"saved-video Instagram publish flow ok ({last})")
    check(client.post(f"/api/saved/{full_saved['id']}/publish?platform=tiktok").status_code == 400,
          "coming-soon platforms cannot be posted yet")
    orphan = next(v for v in client.get("/api/saved").json()["videos"] if v["job_id"] == orphan_job)
    check(client.delete(f"/api/saved/{orphan['id']}").status_code == 200, "saved video delete accepted")
    check(client.get(f"/api/saved/{orphan['id']}").status_code == 404, "deleted saved video is gone")
    check(client.get(orphan["video_url"]).status_code == 404, "deleted saved video file is gone")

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

    # ---- UGC ad builder (offline template, local TTS, assembly) ----
    brief = {"product": "FocusBrew", "audience": "busy students", "pain": "afternoon crashes",
             "offer": "Try the starter pack", "tone": "friendly", "language": "hinglish", "length": 30}
    script = ugc.template_script(brief)
    check(script["source"] == "template" and len(script["scenes"]) >= 6 and script["scenes"][0]["beat"] == "hook",
          "brief-to-script template fallback writes UGC beats")
    check("FocusBrew" in script["scenes"][3]["line"] and script["hook"], "template script uses the brief")
    created = client.post("/api/ugc", json=brief)
    check(created.status_code == 200 and created.json()["id"], "UGC project created")
    pid = created.json()["id"]
    written = client.post(f"/api/ugc/{pid}/script")
    check(written.status_code == 200 and written.json()["script"]["source"] == "template" and written.json()["scenes"],
          "script API uses the offline template when no LLM key is set")
    scenes = written.json()["scenes"]
    scenes[0]["line"] = "Edited hook line"
    scenes[0], scenes[1] = scenes[1], scenes[0]
    saved_scenes = client.patch(f"/api/ugc/{pid}", json={"scenes": scenes})
    check(saved_scenes.status_code == 200 and saved_scenes.json()["scenes"][1]["line"] == "Edited hook line",
          "scene text edit and reorder persist")
    added = saved_scenes.json()["scenes"] + [{"beat": "cta", "line": "Last call to try it", "on_screen": "Last call", "visual": "product"}]
    check(client.patch(f"/api/ugc/{pid}", json={"scenes": added}).json()["scenes"][-1]["line"] == "Last call to try it",
          "scene can be added")
    regen = client.post(f"/api/ugc/{pid}/scenes/{added[0]['id']}/regenerate")
    check(regen.status_code == 200 and regen.json()["scenes"][0]["line"], "scene regenerate returns a spoken line")
    spoken = tmp / "ugc-line.wav"
    tts = ugc_media.speak("Stop scrolling if this sounds familiar.", spoken, "local-en", 1.0)
    check(spoken.is_file() and tts["source"] in ("espeak", "macos", "edge", "gemini") and tts["duration"] > 0.4,
          "local TTS fallback writes a voice line")
    check(client.get("/api/health").json().get("ugc_voice_engine") in ("espeak", "macos", "edge", "gemini", "none"),
          "health reports the UGC voice engine")
    real_gemini, real_say, real_edge, real_espeak = ugc_media._gemini_tts, ugc_media._say_tts, ugc_media._edge_tts, ugc_media._espeak_tts
    order = []
    def fake_engine(name, ok):
        def _inner(text, voice, dest):
            order.append(name)
            if ok:
                dest.write_bytes(spoken.read_bytes())
            return ok
        return _inner
    ugc_media._gemini_tts = fake_engine("gemini", False)
    ugc_media._say_tts = fake_engine("macos", False)
    ugc_media._edge_tts = lambda text, dest: order.append("edge") or False
    ugc_media._espeak_tts = fake_engine("espeak", True)
    settings.gemini_api_key = "test-key"
    mocked = ugc_media.speak("Fallback line", tmp / "ugc-fallback.wav", "Kore", 1.0)
    check(order == ["gemini", "macos", "edge", "espeak"] and mocked["source"] == "espeak",
          "TTS fallback tries Gemini, macOS say, edge-tts, then espeak-ng")
    ugc_media._espeak_tts = fake_engine("espeak", False)
    try:
        ugc_media.speak("No engine", tmp / "ugc-none.wav", "local-en", 1.0)
        check(False, "missing voice engines should raise")
    except RuntimeError as exc:
        msg = str(exc)
        check("GEMINI_API_KEY" in msg and "macOS" in msg and "brew install espeak-ng" in msg and "record or upload" in msg,
              "missing voice engine error lists every option")
    ugc_media._gemini_tts, ugc_media._say_tts = real_gemini, real_say
    ugc_media._edge_tts, ugc_media._espeak_tts = real_edge, real_espeak
    settings.gemini_api_key = ""
    img = client.post(f"/api/ugc/{pid}/scenes/{regen.json()['scenes'][0]['id']}/image")
    check(img.status_code == 200 and img.json()["scenes"][0].get("asset"), "scene image falls back to a styled text card")
    settings.music_dir = Path(__file__).parent / "assets" / "music"
    client.patch(f"/api/ugc/{pid}", json={"aspects": ["9:16", "1:1"], "music": "auto",
                                         "voice": {"mode": "ai", "voice": "local-en", "speed": 1.0}})
    started = client.post(f"/api/ugc/{pid}/render")
    check(started.status_code == 200, "UGC render accepted")
    project = {}
    for _ in range(180):
        project = client.get(f"/api/ugc/{pid}").json()
        if project.get("status") in ("ready", "error"):
            break
        time.sleep(1)
    check(project.get("status") == "ready", f"UGC assembly finished ({project.get('error', '')})")
    ad = client.get(f"/api/ugc/{pid}/ad.mp4?aspect=9:16")
    square = client.get(f"/api/ugc/{pid}/ad.mp4?aspect=1:1")
    check(ad.status_code == 200 and len(ad.content) > 1000, "9:16 UGC ad rendered")
    check(square.status_code == 200 and len(square.content) > 1000, "1:1 UGC variant rendered")
    info = render.probe(Path(settings.data_dir) / "ugc" / pid / "ad-9x16.mp4")
    square_info = render.probe(Path(settings.data_dir) / "ugc" / pid / "ad-1x1.mp4")
    check(info["width"] == 1080 and info["height"] == 1920 and info["has_audio"], "UGC ad is 9:16 with voiceover")
    check(square_info["width"] == 1080 and square_info["height"] == 1080, "UGC variant is 1:1")
    saved_ugc = client.get("/api/saved?source=ugc").json()["videos"]
    check(any(v["id"] == project.get("saved_id") and v["source_type"] == "ugc" for v in saved_ugc),
          "UGC render auto-saves to Saved Videos")
    check(client.get(f"/edit/{project['job_id']}/{project['clip_id']}").status_code == 200,
          "UGC ad can be opened in Edit Studio")
    listed = client.get("/api/ugc").json()["projects"]
    check(any(p["id"] == pid for p in listed), "past UGC projects are listed")

    messy = """
# FocusBrew launch ad
**Goal:** stop the scroll.
1. **Hook (0 to 3 seconds):**
> Stop scrolling if your afternoons disappear.
A stressed founder at a desk looking at a laptop. Use a stock photo or generate it with Gemini.
2. **Problem (3 to 8 seconds):**
> I kept losing the day after lunch and the notes piled up on the desk while the calendar stayed messy and nobody answered.
Visual: A screenshot of a messy calendar. Blur the names.
3. Scene 3 - Solution
> Then I tried FocusBrew and the afternoon came back, and I finished the work I had been putting off all week.
Upload a product shot of the can.
Script:
> Try the starter pack today.
"""
    parsed = ugc.parse_custom_script(messy)
    spoken = " ".join(s["line"] for s in parsed["scenes"]).lower()
    visuals = " ".join(s["visual"] for s in parsed["scenes"]).lower()
    check(parsed["scenes"] and all(s["line"] for s in parsed["scenes"]), "messy paste produces spoken scenes")
    check("stop scrolling if your afternoons disappear" in spoken and "try the starter pack today" in spoken,
          "quoted script lines become the voiceover")
    check(all(bad not in spoken for bad in ("stock photo", "screenshot", "0 to 3", "gemini", "blur the names", "upload a product")),
          "timings and visual directions stay out of the voiceover")
    check("stock photo" in visuals and "screenshot" in visuals and "product shot" in visuals,
          "visual directions land on scene prompts")
    long_brief = {"product": "FocusBrew", "custom_script": messy, "length": 15, "tone": "premium"}
    messy_proj = client.post("/api/ugc", json=long_brief).json()
    messy_script = client.post(f"/api/ugc/{messy_proj['id']}/script").json()
    check(messy_script.get("estimate", 0) > 15 * 1.25 and "longer" in (messy_script.get("message") or ""),
          "preview warns when the spoken script is longer than the target")
    tightened = client.post(f"/api/ugc/{messy_proj['id']}/tighten").json()
    check(tightened.get("estimate", 99) < messy_script["estimate"], "tighten to fit shortens the spoken script")
    settings.music_dir = Path(__file__).parent / "assets" / "music"
    client.patch(f"/api/ugc/{messy_proj['id']}", json={"music": "auto", "voice": {"mode": "ai", "voice": "local-en", "speed": 1.2}})
    client.post(f"/api/ugc/{messy_proj['id']}/render")
    messy_done = {}
    for _ in range(180):
        messy_done = client.get(f"/api/ugc/{messy_proj['id']}").json()
        if messy_done.get("status") in ("ready", "error"):
            break
        time.sleep(1)
    check(messy_done.get("status") == "ready", f"messy UGC paste renders ({messy_done.get('error', '')})")
    ad_path = Path(settings.data_dir) / "ugc" / messy_proj["id"] / "ad-9x16.mp4"
    check((messy_done.get("renders") or {}).get("9:16", {}).get("music") == "cinematic-ambient.mp3",
          "premium tone picks the cinematic music bed")
    voice_wav = Path(settings.data_dir) / "ugc" / messy_proj["id"] / "render" / "voice.wav"
    mix_wav = Path(settings.data_dir) / "ugc" / messy_proj["id"] / "render" / "mix-check.wav"
    subprocess.run(["ffmpeg", "-y", "-i", str(ad_path), "-ac", "1", "-ar", "44100", str(mix_wav)], capture_output=True)
    def _rms(path):
        proc = subprocess.run(["ffmpeg", "-i", str(path), "-af", "astats=metadata=1:reset=0", "-f", "null", "-"],
                              capture_output=True, text=True)
        vals = [float(x) for x in re.findall(r"RMS level dB: (-?[\d.]+)", proc.stderr)]
        return vals[-1] if vals else -99
    check(mix_wav.is_file() and voice_wav.is_file() and abs(_rms(mix_wav) - _rms(voice_wav)) > 0.4,
          "final mix is not voice-only, so the music bed is present")
    frame = Path(settings.data_dir) / "ugc" / messy_proj["id"] / "render" / "frame.rgb"
    subprocess.run(["ffmpeg", "-y", "-ss", "0.4", "-i", str(ad_path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", str(frame)],
                   capture_output=True)
    raw = frame.read_bytes()
    avg = sum(raw) / max(1, len(raw))
    check(avg > 28, f"fallback visual is not a plain black screen (avg {avg:.1f})")
    transcript = json.loads((Path(settings.jobs_dir) / messy_done["job_id"] / "transcript.json").read_text())
    said = " ".join(seg["text"] for seg in transcript["segments"]).lower()
    check("stock photo" not in said and "0 to 3" not in said, "captions use spoken lines only")

    # ---- Transition reel ----
    click = tmp / "click.wav"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=1000:duration=0.04", "-af", "apad=pad_dur=0.46",
                    "-t", "0.5", str(tmp / "click-one.wav")], capture_output=True)
    # 120 BPM click track: a short tone every half second.
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "aevalsrc=if(lt(mod(t\\,0.5)\\,0.04)\\,0.8*sin(2*PI*1000*t)\\,0):s=22050:d=4",
                    str(click)], capture_output=True)
    beats = montage_analyze.detect_beats(click, tmp / "beat-work")
    check(beats["beats"] and 100 <= beats["bpm"] <= 140, f"click track tempo is near 120 BPM ({beats['bpm']})")
    gaps = [beats["beats"][i + 1] - beats["beats"][i] for i in range(len(beats["beats"]) - 1)]
    check(gaps and abs(sorted(gaps)[len(gaps) // 2] - 0.5) < 0.08, "detected beats land on the half-second clicks")

    ref = tmp / "ref-cuts.mp4"
    subprocess.run(["ffmpeg", "-y",
                    "-f", "lavfi", "-i", "color=c=red:s=320x568:d=1",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x568:d=1",
                    "-f", "lavfi", "-i", "color=c=white:s=320x568:d=1",
                    "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0,fps=30",
                    "-pix_fmt", "yuv420p", str(ref)], capture_output=True)
    cuts = montage_analyze.detect_cuts(ref)
    check(len(cuts["cuts"]) >= 3 and any(abs(c - 1.0) < 0.2 for c in cuts["cuts"]) and any(abs(c - 2.0) < 0.2 for c in cuts["cuts"]),
          f"reference cut detection finds the known color cuts ({cuts['cuts']})")
    continuous = tmp / "continuous.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x568:r=30:d=7.7",
                    "-vf", "eq=brightness='0.08*sin(t)':eval=frame,crop=320:568:x='20*sin(t)':y=0",
                    "-pix_fmt", "yuv420p", str(continuous)], capture_output=True)
    one = montage_analyze.detect_cuts(continuous)
    check(len(one["cuts"]) == 1 and one["shots"] and abs(one["duration"] - 7.7) < 0.2,
          f"a continuous pan with brightness change stays one shot ({one['cuts']})")
    warm = tmp / "warm.mp4"
    cool = tmp / "cool.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0xc46a2d:s=160x280:d=1", "-pix_fmt", "yuv420p", str(warm)], capture_output=True)
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x2d4ac4:s=160x280:d=1", "-pix_fmt", "yuv420p", str(cool)], capture_output=True)
    warm_look = montage_analyze.color_look(warm)
    cool_look = montage_analyze.color_look(cool)
    check(warm_look["warmth"] > cool_look["warmth"] + 0.15, "color look extraction separates warm and cool clips")
    heuristic = montage_analyze.detect_cuts(continuous)
    unsure = montage_analyze.apply_gemini_cuts(heuristic, {"confident": False, "cuts": [
        {"time": 0, "confidence": 0.95}, {"time": 2.0, "confidence": 0.95}]})
    check(unsure["cuts"] == heuristic["cuts"] and unsure.get("source") == "heuristic",
          "unconfident Gemini leaves the local cut list")
    sure = montage_analyze.apply_gemini_cuts(dict(heuristic, source="heuristic"), {"confident": True, "cuts": [
        {"time": 0.0, "confidence": 0.96}, {"time": 2.4, "confidence": 0.91}, {"time": 5.0, "confidence": 0.4}]})
    check(sure.get("source") == "gemini" and sure["cuts"] == [0.0, 2.4] and sure["confidence"][1] == 0.91,
          "confident Gemini cuts replace the local detector and keep per-cut confidence")
    real_verify = montage_analyze.gemini_verify_cuts
    real_describe = montage_analyze.gemini_describe_shots
    settings.gemini_api_key = "test-key"
    montage_analyze.gemini_verify_cuts = lambda path: {"confident": True, "cuts": [
        {"time": 0.0, "confidence": 0.97, "shot": "wide", "subject": "moving color bars",
         "framing": "full frame", "camera_move": "pan",
         "description": "moving color bars, wide, full frame, pan"}]}
    montage_analyze.gemini_describe_shots = lambda path, shots: [
        {"shot": "wide", "subject": "moving color bars", "framing": "full frame",
         "camera_move": "pan", "description": "moving color bars, wide, full frame, pan"}]
    gem = montage_analyze.analyze_reference(continuous, tmp / "gem-work")
    check(gem.get("cut_source") == "gemini" and gem["cuts"] == [0.0] and "color bars" in gem["shot_notes"][0]["description"],
          "mocked Gemini verification keeps one confident shot and a real description")
    montage_analyze.gemini_verify_cuts = lambda path: {"confident": False, "cuts": [
        {"time": 0, "confidence": 0.2}, {"time": 3.0, "confidence": 0.2}]}
    local = montage_analyze.analyze_reference(continuous, tmp / "gem-work-2")
    check(local.get("cut_source") == "heuristic" and len(local["cuts"]) == 1,
          "low-confidence Gemini does not invent cuts on a one-shot reference")
    montage_analyze.gemini_verify_cuts = real_verify
    montage_analyze.gemini_describe_shots = real_describe
    settings.gemini_api_key = ""
    plain_note = montage_analyze.describe_shot(continuous, 1.0, 1.0)
    check(plain_note["shot"] != "detail" and ("unknown shot type" in plain_note["description"] or plain_note["shot"] in ("wide", "medium", "close-up", "text")),
          "offline shot notes say unknown shot type instead of a repeated label")
    grade = montage_render._grade_filter({"grade": {"contrast": 1.8, "saturation": 1.9, "vignette": 0.1, "grain": 0.01}}, None)
    check("contrast=1.250" in grade and "saturation=1.250" in grade and "vignette" not in grade and "noise=" not in grade,
          "grade defaults stay restrained")
    land = tmp / "face-land.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=gray:s=640x360:d=0.6", "-pix_fmt", "yuv420p", str(land)],
                   capture_output=True)
    import cv2
    real_cascade = cv2.CascadeClassifier

    class FakeCascade:
        def empty(self):
            return False
        def detectMultiScale(self, *a, **k):
            return [(480, 80, 90, 90)]

    cv2.CascadeClassifier = lambda *a, **k: FakeCascade()
    crop_x = montage_render.face_crop_x(land, 0.1, 1080, 1920)
    cv2.CascadeClassifier = real_cascade
    check(crop_x != "(iw-ow)/2" and float(crop_x) > 40, f"face-aware crop shifts toward the detected face ({crop_x})")

    montage_clips = []
    for i, color in enumerate(("red", "blue", "white")):
        path = tmp / f"montage-{i}.mp4"
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=360x640:d=2", "-pix_fmt", "yuv420p", str(path)], capture_output=True)
        montage_clips.append(path)
    ref_song = tmp / "ref-song.mp4"
    subprocess.run(["ffmpeg", "-y", "-i", str(ref), "-i", str(click), "-shortest", "-c:v", "copy", "-c:a", "aac", str(ref_song)],
                   capture_output=True)
    created_m = client.post("/api/montage", json={"title": "Beat reel"})
    check(created_m.status_code == 200 and created_m.json()["id"], "transition reel project created")
    mid = created_m.json()["id"]
    with ref_song.open("rb") as fh:
        ref_up = client.post(f"/api/montage/{mid}/reference", files={"file": ("ref.mp4", fh, "video/mp4")})
    check(ref_up.status_code == 200, "reference reel upload")
    analyzed = client.post(f"/api/montage/{mid}/analyze")
    skill = analyzed.json().get("skill") or {}
    check(analyzed.status_code == 200 and skill.get("slots") and skill.get("length"),
          "reference analysis writes a reel skill")
    check(all("confidence" in slot for slot in skill["slots"]), "skill slots carry per-cut confidence")
    prog = analyzed.json().get("progress") or {}
    log = prog.get("log") or []
    percents = [row.get("percent") or 0 for row in log]
    check(prog.get("percent") == 100 and percents == sorted(percents) and any(row.get("stage") == "building skill" for row in log),
          "analysis progress reaches 100 with a monotonic stage log")
    unsaved = client.post("/api/montage", json={"title": "Unsaved"}).json()
    with ref_song.open("rb") as fh:
        client.post(f"/api/montage/{unsaved['id']}/reference", files={"file": ("ref.mp4", fh, "video/mp4")})
    client.post(f"/api/montage/{unsaved['id']}/analyze")
    client.post(f"/api/montage/{unsaved['id']}/generate")
    failed = {}
    for _ in range(40):
        failed = client.get(f"/api/montage/{unsaved['id']}").json()
        if failed.get("status") in ("error", "ready"):
            break
        time.sleep(0.2)
    check(failed.get("status") == "error" and "Save the skill" in (failed.get("error") or ""),
          "generate refuses an unsaved skill and records the error on the progress bar")
    check(analyzed.json().get("shot_list") and analyzed.json()["shot_list"][0].startswith("Slot 1:"),
          "skill produces a clips-needed shot list")
    saved_skill = client.post("/api/reel-skills", json={"project_id": mid, "name": "Color cuts"})
    check(saved_skill.status_code == 200 and saved_skill.json().get("name") == "Color cuts", "reel skill can be saved")
    # Upload the matching clips in reverse order so auto-arrange has to fix the sequence.
    for path in reversed(montage_clips):
        with path.open("rb") as fh:
            up = client.post(f"/api/montage/{mid}/clips", files={"file": (path.name, fh, "video/mp4")})
        check(up.status_code == 200, f"montage clip upload {path.name}")
    arranged = client.post(f"/api/montage/{mid}/arrange")
    notes = " ".join(arranged.json().get("arrange_notes") or [])
    placements = arranged.json().get("placements") or []
    check(arranged.status_code == 200 and placements and "Moved clip" in notes,
          f"shuffled clips are auto-arranged with a reason ({notes})")
    planned = arranged
    timeline = planned.json().get("timeline") or []
    beat_times = ((planned.json().get("skill") or {}).get("music") or {}).get("beats") or []
    aligned = timeline and beat_times and all(
        slot["start"] == 0 or min(abs(slot["start"] - b) for b in beat_times) < 0.12 for slot in timeline
    )
    check(planned.status_code == 200 and len(timeline) >= 3 and aligned, "skill cuts and transitions sit on the beat map")
    mlt_path = Path(settings.data_dir) / "montage" / mid / "project.mlt"
    montage_mlt.build_mlt(planned.json(), mlt_path)
    info = montage_mlt.inspect_mlt(mlt_path)
    check(info["root"] == "mlt" and info["clips"] >= len(timeline) and info["transitions"] >= 1,
          "MLT XML is valid and matches the timeline clip and transition count")
    slow_id = timeline[0]["id"]
    fast_id = timeline[1]["id"]
    client.patch(f"/api/montage/{mid}/timeline/{slow_id}", json={"speed": 0.5, "ramp_in": 0.5, "ramp_out": 0.5})
    sped = client.patch(f"/api/montage/{mid}/timeline/{fast_id}", json={"speed": 2.0, "ramp_in": 1.8, "ramp_out": 0.5, "reverse": False})
    slots = sped.json().get("timeline") or []
    check(slots[0]["speed"] == 0.5 and slots[1]["speed"] == 2.0 and slots[1]["ramp_out"] == 0.5,
          "timeline speed, ramp, and slow-mo controls persist")
    from app.montage_speed import ramp_segments
    ramp = ramp_segments(1.0, 1.0, 1.8, 0.45)
    check(len(ramp) >= 4 and abs(sum(s["duration"] for s in ramp) - 1.0) < 0.02 and ramp[0]["speed"] > ramp[-1]["speed"],
          "speed ramp splits a slot into easing constant-speed segments")
    montage_mlt.build_mlt(sped.json(), mlt_path)
    check(montage_mlt.inspect_mlt(mlt_path)["timewarps"] >= 2, "MLT project uses timewarp producers for speed changes")
    client.patch(f"/api/montage/{mid}", json={"smooth_slowmo": False})
    rendered = montage_render.assemble(mid)
    reel = Path(settings.data_dir) / "montage" / mid / "reel.mp4"
    probe = render.probe(reel)
    skill_len = float((client.get(f"/api/montage/{mid}").json().get("skill") or {}).get("length") or 0)
    check(rendered["status"] == "ready" and reel.is_file() and probe["width"] == 1080 and probe["height"] == 1920 and probe["has_audio"],
          f"transition reel renders ({rendered.get('engine')})")
    check(skill_len and abs(float(probe.get("duration") or 0) - skill_len) < 0.45,
          f"finished reel matches the reference length ({probe.get('duration')} vs {skill_len})")
    review = montage_render.review_render(reel)
    check(review["checked"] >= 6 and review["black_frames"] == 0, "sampled reel frames are not black")
    check(probe.get("has_audio"), "finished reel keeps a soundtrack")
    if montage_render.melt_available():
        check((Path(settings.data_dir) / "montage" / mid / "reel-melt.mp4").is_file(),
              "melt still renders the Shotcut project when installed")
    else:
        forced = montage_render.assemble(mid, force_ffmpeg=True)
        check(forced.get("engine") == "ffmpeg", "FFmpeg fallback renders when melt is missing")
    saved_m = client.get("/api/saved?source=transition_reel").json()["videos"]
    check(any(v["id"] == rendered.get("saved_id") and v["source_type"] == "transition_reel" for v in saved_m),
          "transition reel auto-saves to Saved Videos")
    check(client.get(f"/api/montage/{mid}/project.mlt").status_code == 200, "Shotcut project file downloads")
    check(client.get(f"/edit/{rendered['job_id']}/{rendered['clip_id']}").status_code == 200,
          "transition reel can be opened in Edit Studio")
    low = tmp / "lowfps.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=160x280:r=12:d=0.6", "-pix_fmt", "yuv420p", str(low)],
                   capture_output=True)
    from app.montage_speed import smooth_source
    cached = smooth_source(low, tmp / "smooth-cache", True)
    check(cached != low and cached.is_file(), "smooth slow-mo caches an interpolated clip")
    again = smooth_source(low, tmp / "smooth-cache", True)
    check(again == cached, "interpolated slow-mo clip is reused from cache")

    # Multi-clip uploader: append, reorder, remove, photos, and a no-reference edit.
    plain = client.post("/api/montage", json={"title": "Clips and song"}).json()
    plain_id = plain["id"]
    uploaded_ids = []
    for path in montage_clips[:2]:
        with path.open("rb") as fh:
            up = client.post(f"/api/montage/{plain_id}/clips", files={"file": (path.name, fh, "video/mp4")})
        check(up.status_code == 200, f"no-reference clip upload {path.name}")
        uploaded_ids = [c["id"] for c in up.json()["clips"]]
    photo = tmp / "still.jpg"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=orange:s=480x640:d=1", "-frames:v", "1", "-update", "1", str(photo)],
                   capture_output=True)
    with photo.open("rb") as fh:
        photo_up = client.post(f"/api/montage/{plain_id}/clips", files={"file": ("still.jpg", fh, "image/jpeg")})
    photo_clip = photo_up.json()["clips"][-1]
    check(photo_up.status_code == 200 and photo_clip.get("kind") == "image" and photo_clip.get("duration", 0) >= 3,
          "photo upload becomes a timed still with motion")
    check(len(photo_up.json()["clips"]) == 3, "additional clips append instead of replacing the set")
    ordered = list(reversed(photo_up.json()["clips"]))
    reordered = client.patch(f"/api/montage/{plain_id}", json={"clips": ordered}).json()
    check([c["id"] for c in reordered["clips"]] == [c["id"] for c in ordered], "clip reorder persists")
    removed = client.delete(f"/api/montage/{plain_id}/clips/{reordered['clips'][0]['id']}").json()
    check(len(removed["clips"]) == 2 and all(c["id"] != reordered["clips"][0]["id"] for c in removed["clips"]),
          "one clip can be removed")
    with click.open("rb") as fh:
        client.post(f"/api/montage/{plain_id}/song", files={"file": ("click.wav", fh, "audio/wav")})
    client.patch(f"/api/montage/{plain_id}", json={"vibe": "vibrant-travel", "length": 10, "smooth_slowmo": False})
    planned_plain = client.post(f"/api/montage/{plain_id}/plan")
    check(planned_plain.status_code == 200 and planned_plain.json().get("timeline") and not (planned_plain.json().get("skill") or {}).get("slots"),
          "clips and a song build an edit without a reference")
    plain_render = montage_render.assemble(plain_id)
    check(plain_render.get("status") == "ready", f"no-reference transition reel renders ({plain_render.get('error', '')})")
    plain_reel = Path(settings.data_dir) / "montage" / plain_id / "reel.mp4"
    plain_review = montage_render.review_render(plain_reel)
    check(plain_review["checked"] >= 6 and plain_review["black_frames"] == 0, "clips-and-song reel has no black sampled frames")
    plain_slots = plain_render.get("timeline") or client.get(f"/api/montage/{plain_id}").json().get("timeline") or []
    check(plain_slots and all((slot.get("transition") or "crossfade") in ("crossfade", "flash") for slot in plain_slots[1:]),
          "a simple clips and song edit uses crossfades, with flash only on a drop")
    tone = tmp / "tone.wav"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=4", str(tone)], capture_output=True)
    with tone.open("rb") as fh:
        client.post(f"/api/montage/{plain_id}/song", files={"file": ("tone.wav", fh, "audio/wav")})
    client.post(f"/api/montage/{plain_id}/plan")
    montage_render.assemble(plain_id, force_ffmpeg=True)
    tone_reel = Path(settings.data_dir) / "montage" / plain_id / "reel.mp4"
    tone_dur = montage_analyze.probe_duration(tone_reel)
    mid_wav = tmp / "tone-mid.wav"
    end_wav = tmp / "tone-end.wav"
    subprocess.run(["ffmpeg", "-y", "-ss", f"{tone_dur / 2:.3f}", "-t", "0.2", "-i", str(tone_reel), "-vn", str(mid_wav)], capture_output=True)
    subprocess.run(["ffmpeg", "-y", "-ss", f"{max(0.0, tone_dur - 0.16):.3f}", "-t", "0.14", "-i", str(tone_reel), "-vn", str(end_wav)], capture_output=True)

    def _wav_rms(path):
        proc = subprocess.run(["ffmpeg", "-i", str(path), "-af", "astats=metadata=1:reset=0", "-f", "null", "-"],
                              capture_output=True, text=True)
        vals = [float(x) for x in re.findall(r"RMS level dB: (-?[\d.]+)", proc.stderr)]
        return vals[-1] if vals else -99

    check(_wav_rms(end_wav) < _wav_rms(mid_wav) - 2.0,
          f"song fades at the end instead of cutting mid-beat ({_wav_rms(end_wav):.1f} vs {_wav_rms(mid_wav):.1f})")
    merged = client.post(f"/api/montage/{mid}/slots", json={"action": "merge", "index": 0})
    check(merged.status_code == 200 and len(merged.json()["skill"]["slots"]) < len(skill["slots"]),
          "adjacent skill slots can be merged")
    one_clip = client.post("/api/montage", json={"title": "One clip"}).json()
    with montage_clips[0].open("rb") as fh:
        client.post(f"/api/montage/{one_clip['id']}/clips", files={"file": ("one.mp4", fh, "video/mp4")})
    client.post(f"/api/montage/{one_clip['id']}/skill/{saved_skill.json()['id']}")
    reused = client.post(f"/api/montage/{one_clip['id']}/arrange")
    check(reused.status_code == 200 and reused.json().get("timeline"),
          "fewer clips than slots still builds a timeline")
    cancel_id = client.post("/api/montage", json={"title": "Cancel me"}).json()["id"]
    with montage_clips[0].open("rb") as fh:
        client.post(f"/api/montage/{cancel_id}/clips", files={"file": ("one.mp4", fh, "video/mp4")})
    with click.open("rb") as fh:
        client.post(f"/api/montage/{cancel_id}/song", files={"file": ("click.wav", fh, "audio/wav")})
    client.post(f"/api/montage/{cancel_id}/plan")
    client.post(f"/api/montage/{cancel_id}/render")
    client.post(f"/api/montage/{cancel_id}/cancel")
    cancelled = {}
    for _ in range(80):
        cancelled = client.get(f"/api/montage/{cancel_id}").json()
        if cancelled.get("status") in ("ready", "error", "cancelled") or cancelled.get("cancel"):
            break
        time.sleep(0.2)
    check(cancelled.get("cancel") is True, "render cancel flag is stored")

    # ---- Campaigns ----
    daily = campaigns.schedule_dates(campaigns.normalize({
        "name": "30-Day Trading Challenge", "duration": 30, "start": "2026-01-01", "frequency": "daily"}))
    check(len(daily) == 30 and daily[0] == "2026-01-01" and daily[-1] == "2026-01-30",
          "daily 30-day schedule has one post per day")
    weekly = campaigns.schedule_dates(campaigns.normalize({
        "name": "3x", "duration": 30, "start": "2026-01-01", "frequency": "weekly", "posts_per_week": 3}))
    check(10 <= len(weekly) <= 15 and len(set(weekly)) == len(weekly),
          f"3x/week schedule spreads posts across the month ({len(weekly)})")
    created_c = client.post("/api/campaigns", json={
        "name": "30-Day Trading Challenge", "niche": "trading", "goal": "Post one lesson every day",
        "audience": "new traders", "duration": 30, "start": "2026-01-01", "frequency": "daily",
        "language": "hinglish", "content_mix": ["talking-head", "ugc", "clip"]})
    check(created_c.status_code == 200, "campaign created")
    camp_id = created_c.json()["id"]
    generated = client.post(f"/api/campaigns/{camp_id}/generate")
    check(generated.status_code == 200 and generated.json()["strategy"]["source"] == "template",
          "offline strategy fallback builds a campaign plan")
    posts = generated.json()["posts"]
    check(len(posts) == 30 and posts[0]["script"] and posts[0]["status"] == "scripted",
          "30-day daily calendar is generated in batches")
    check(len({p["date"] for p in posts}) == 30, "each daily post has its own date")
    first = posts[0]
    edited = client.patch(f"/api/campaigns/{camp_id}/posts/{first['id']}", json={
        "script": "Edited trading script", "date": "2026-01-03", "status": "filmed"})
    moved = next(p for p in edited.json()["posts"] if p["id"] == first["id"])
    check(moved["script"] == "Edited trading script" and moved["date"] == "2026-01-03" and moved["status"] == "filmed",
          "post edit, reschedule, and status flow persist")
    regen = client.post(f"/api/campaigns/{camp_id}/posts/{first['id']}/regenerate")
    check(regen.status_code == 200 and next(p for p in regen.json()["posts"] if p["id"] == first["id"])["script"],
          "one post can be regenerated")
    dup = client.post(f"/api/campaigns/{camp_id}/posts/{first['id']}/duplicate")
    check(len(dup.json()["posts"]) == 31, "post can be duplicated")
    hand = client.post(f"/api/campaigns/{camp_id}/posts/{first['id']}/ugc")
    check(hand.status_code == 200 and hand.json()["ugc"]["brief"]["custom_script"] and hand.json()["ugc"]["scenes"],
          "UGC hand-off pre-fills a project from the post script")
    saved_one = client.get("/api/saved").json()["videos"][0]
    attached = client.post(f"/api/campaigns/{camp_id}/posts/{first['id']}/attach", json={"saved_id": saved_one["id"]})
    linked = next(p for p in attached.json()["posts"] if p["id"] == first["id"])
    check(linked["saved_id"] == saved_one["id"] and linked["status"] == "edited" and linked.get("thumb_url") is not None,
          "attaching a saved video marks the post edited")
    csv_body = client.get(f"/api/campaigns/{camp_id}/export.csv")
    md_body = client.get(f"/api/campaigns/{camp_id}/export.md")
    check(csv_body.status_code == 200 and "Edited trading script" not in csv_body.text and "Day 1" in csv_body.text,
          "CSV export includes the calendar")
    check(md_body.status_code == 200 and "30-Day Trading Challenge" in md_body.text, "Markdown script doc exports")
    check(any(c["id"] == camp_id for c in client.get("/api/campaigns").json()["campaigns"]), "campaigns are listed")
    check(client.patch(f"/api/campaigns/{camp_id}", json={"archived": True}).json()["archived"] is True, "campaign can be archived")
    check(client.delete(f"/api/campaigns/{camp_id}").status_code == 200, "campaign can be deleted")

    # ---- deletion removes files, and Instagram OAuth ----
    usage = client.get("/api/storage").json()
    check(usage.get("bytes", 0) > 0 and usage.get("label"), "storage usage reports data folder size")
    clip_file = Path(settings.jobs_dir) / hi_id / "clips" / f"{hid}.mp4"
    check(clip_file.is_file(), "highlight clip file exists before delete")
    deleted_clip = client.delete(f"/api/jobs/{hi_id}/clips/{hid}?delete_saved=true")
    check(deleted_clip.status_code == 200 and deleted_clip.json().get("freed_bytes", 0) > 0, "clip delete reports freed space")
    check(not clip_file.exists(), "clip delete removes the rendered MP4")
    check(library.find_by_clip(hi_id, hid) is None, "clip delete can also remove the saved copy")

    busy_job = jobs.create_job("https://youtu.be/busy", {}, source="youtube")
    jobs.update(busy_job["id"], status="running")
    check(client.delete(f"/api/jobs/{busy_job['id']}").status_code == 409, "processing job cannot be deleted")
    jobs.update(busy_job["id"], status="review")

    link_camp = client.post("/api/campaigns", json={"name": "Link cleanup", "duration": 7, "start": "2026-02-01"}).json()
    client.post(f"/api/campaigns/{link_camp['id']}/generate")
    saved_left = next(v for v in client.get("/api/saved").json()["videos"] if v["job_id"] == full_id)
    post_id = client.get(f"/api/campaigns/{link_camp['id']}").json()["posts"][0]["id"]
    client.post(f"/api/campaigns/{link_camp['id']}/posts/{post_id}/attach", json={"saved_id": saved_left["id"]})
    job_folder = Path(settings.jobs_dir) / saved_left["job_id"]
    gone = client.delete(f"/api/jobs/{saved_left['job_id']}?delete_saved=true")
    check(gone.status_code == 200 and not job_folder.exists(), "job delete removes the job folder")
    check(library.get(saved_left["id"]) is None, "job delete also removes saved copies")
    linked = client.get(f"/api/campaigns/{link_camp['id']}").json()["posts"][0]
    check(linked.get("saved_id") == "", "campaign link is cleared when the saved video is deleted")

    ugc_folder = Path(settings.data_dir) / "ugc" / pid
    check(client.delete(f"/api/ugc/{pid}").status_code == 200 and not ugc_folder.exists(), "UGC project delete removes its folder")
    try:
        storage.remove_tree(Path(settings.data_dir).parent / "outside-delete")
        check(False, "path traversal delete should fail")
    except ValueError:
        check(True, "delete refuses paths outside the data directory")

    status = client.get("/api/instagram/status").json()
    check(status["app_configured"] is False and status["setup_steps"] and "instagram.com/oauth" not in str(status),
          "Instagram status shows the setup guide when the app is not configured")
    guide = client.get("/api/instagram/connect").json()
    check(guide.get("ok") is False and guide.get("setup_steps"), "Connect Instagram returns the setup guide when not configured")

    settings.instagram_app_id = "app123"
    settings.instagram_app_secret = "secret123"
    settings.instagram_redirect_uri = "https://reelforge.ak3039370.workers.dev/api/instagram/callback"
    started = client.get("/api/instagram/connect").json()
    check(started.get("ok") and "instagram.com/oauth/authorize" in started["url"] and "instagram_business_content_publish" in started["url"],
          "authorize URL includes publish scope")
    state = ig_oauth._read().get("oauth_state")

    class FakeResp:
        def __init__(self, payload, status=200):
            self.status_code = status
            self._payload = payload
            self.text = json.dumps(payload)
        def json(self):
            return self._payload

    class FakeClient:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def post(self, url, data=None):
            assert "oauth/access_token" in url and data["code"] == "code123"
            return FakeResp({"access_token": "short-token", "user_id": "1789"})
        def get(self, url, params=None):
            if "refresh_access_token" in url:
                return FakeResp({"access_token": "refreshed-token", "expires_in": 5184000})
            if url.endswith("/access_token"):
                return FakeResp({"access_token": "long-token", "expires_in": 5184000})
            if url.endswith("/me"):
                return FakeResp({"user_id": "1789", "username": "demo_creator", "account_type": "BUSINESS",
                                 "profile_picture_url": "https://example.com/p.jpg"})
            return FakeResp({"error": {"message": "unexpected"}}, 400)

    ig_oauth._client = lambda: FakeClient()
    cb = client.get(f"/api/instagram/callback?code=code123&state={state}")
    check(cb.status_code == 200 and "Instagram connected" in cb.text, "OAuth callback stores the long-lived token")
    connected = client.get("/api/instagram/status").json()
    check(connected["connected"] and connected["username"] == "demo_creator" and connected["account_type"] == "BUSINESS",
          "connected Instagram account is shown without exposing the token")
    check("long-token" not in json.dumps(connected) and "access_token" not in connected, "token stays server-side")
    stored = ig_oauth._read()
    stored["expires_at"] = time.time() + 60
    ig_oauth._write(stored)
    ig_oauth.refresh_if_needed()
    check(ig_oauth._read().get("access_token") == "refreshed-token", "token refreshes before expiry")
    stored = ig_oauth._read()
    stored["access_token"] = "SECRET_TOKEN"
    ig_oauth._write(stored)

    settings.ig_user_id, settings.ig_access_token = "1789", "SECRET_TOKEN"
    instagram._client = lambda: httpx.Client(transport=httpx.MockTransport(handler))
    post_target = client.get("/api/saved").json()["videos"][0]
    posted = client.post(f"/api/saved/{post_target['id']}/publish?thumb_offset_ms=1200")
    check(posted.status_code == 200, "Post Content publish accepted")
    last = {}
    for _ in range(30):
        item = client.get(f"/api/saved/{post_target['id']}").json()
        posts_ig = [p for p in item.get("posts") or [] if p.get("platform") == "instagram"]
        last = posts_ig[-1] if posts_ig else {}
        if last.get("status") in ("published", "error"):
            break
        time.sleep(0.4)
    check(last.get("status") == "published", f"Post Content publish records history ({last})")
    check(client.post("/api/instagram/disconnect").json()["connected"] is False, "disconnect clears the connected account")

    ig_oauth._write({"oauth_state": "abc", "oauth_state_at": time.time()})
    bad = client.get("/api/instagram/callback?code=code123&state=nope")
    check(bad.status_code == 400, "OAuth callback rejects a mismatched state")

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
