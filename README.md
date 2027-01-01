# ReelForge: YouTube link or raw video → viral Reels → Instagram

Paste a YouTube link **or upload a raw video**. ReelForge transcribes it, researches what's trending, has an AI pick the
best moments (or edits the whole file as one Reel) and write hooks, captions and hashtags, renders 9:16 Reels with
animated captions, and posts them to Instagram. Everything runs on your own machine using free tools.

```
YouTube URL ─► yt-dlp ─┐
Raw video upload ──────┴─► Whisper (local or Groq) ─► trend research ─► Gemini/Groq picks clips
          ─► FFmpeg (trim · 9:16 reframe · karaoke captions · hook overlay) ─► review ─► Edit Studio ─► Instagram Graph API
```

> **Use your own videos, a client's, or licensed content.** Downloading from YouTube can break YouTube's terms, and
> reposting other people's videos can get your Instagram account struck. The UI makes you confirm you have the rights.

## Put it on the web

A Cloudflare Worker (login + website) in front of this app on your PC, reached through a private tunnel, so you can use it from any device:
**[docs/DEPLOY.md](docs/DEPLOY.md)**.

## Quick start

Requires **Python 3.10+** and **FFmpeg** on your PATH (`ffmpeg -version`). Windows: `winget install ffmpeg` · Mac: `brew install ffmpeg` · Ubuntu: `sudo apt install ffmpeg`.

Transition Reel renders with **MLT** when `melt` is installed. Mac: `brew install mlt`. Ubuntu: `sudo apt install melt`. Without `melt`, the reel still renders with FFmpeg and the app says so. The `.mlt` and `.kdenlive` project files are written either way.

```bash
cd reelforge
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# Premium captions need Pillow, which is in requirements.txt. Mac Apple silicon, Python 3.12:
# pip install 'pillow>=10.4'
cp .env.example .env                                   # then add your keys (below)
python run.py                                          # open http://127.0.0.1:8000
python selftest.py                                     # optional: offline checks
```

The coloured chips at the top of the page show what is connected.

## Keys and accounts: what you need

| What | Needed? | Free? | Where | Put in `.env` |
|---|---|---|---|---|
| **Gemini API key** | Strongly recommended (AI clip picking, hooks, captions, trend matching) | Free tier | https://aistudio.google.com/apikey | `GEMINI_API_KEY` |
| **Groq API key** | Optional. Fast hosted Whisper transcription, and an LLM fallback | Free tier | https://console.groq.com/keys | `GROQ_API_KEY` |
| **Instagram connection** | Only to auto-post. Without it you still get finished MP4s to download | Free | see below | `IG_USER_ID`, `IG_ACCESS_TOKEN` |
| Trend research | Nothing to set up (Google Trends + Google News feeds) | Free | n/a | `TRENDS_GEO=IN` |
| Cloudflare Tunnel | Optional, see "Posting method" | Free | `cloudflared` | `PUBLIC_BASE_URL` |

With **no keys at all** the app still works: it transcribes locally and picks clips with a rule-based heuristic.
Quality is noticeably lower, with no AI-written hooks or trend matching.

No plugins are needed. There is nothing to install in your browser.

## Premium editing

Edit Studio can re-render with spring or eased motion, kinetic captions, and spaced sound design. Motion uses cubic easing and a damped spring instead of a linear `zoompan`. Captions are drawn as transparent frames with Inter or Montserrat, in 1–3 word chunks, with keyword color and an optional highlight box. Sound effects are original CC0 sounds in `assets/sfx`, documented in `assets/sfx/SOURCES.md`. Font licenses are in `assets/fonts`.

In Edit Studio, set Motion style, Caption preset, Kinetic captions, Highlight box, Sound design intensity, taste preset, person cutout, and B-roll picker, then Re-render. Automatic Edit still builds a plan in one click.

Person cutout uses MediaPipe Selfie Segmentation when the optional package is installed:

```bash
pip install mediapipe
```

The model is bundled at `assets/models/selfie_segmenter.tflite`. If MediaPipe is missing, cutout is skipped and the edit still renders. Do not let MediaPipe replace OpenCV with version 5; keep `opencv-python-headless<5` from `requirements.txt`. On a Mac with Apple silicon and Python 3.12, install with the same `pip install` commands inside the venv.

Saved Videos has a **Download project** button. It writes a zip with the MP4, FCPXML for Final Cut or DaVinci, and an OpenTimelineIO file.

## Transition Reel

**Transition Reel** follows reference, skill, clips, edit, final video. Analyze a reference reel to get a saved Reel Skill: slot timings, shot descriptions, transitions, beat alignment, and grade. When `GEMINI_API_KEY` is set, the reference video is sent to Gemini to verify shot boundaries, with a confidence on each cut, and to describe subject, framing, and camera move. If Gemini is unsure, the local detector keeps its cuts. Without a key, uncertain shots are labeled `unknown shot type`. The skill step shows a mini-timeline of the reference cuts. The finished 9:16 reel crops toward a detected face, joins shots with a short crossfade, and ends the song on a nearby beat with a short fade. The skill produces a clips-needed list. Upload clips in that order. ReelForge checks them, rearranges a poor order, and explains each move. A manual timeline placement stays locked. The edit keeps the reference length and puts cuts on the skill beat map. Each slot can use slow motion, fast forward, reverse, freeze frame, or a speed ramp. Smooth slow motion can interpolate frames when the source frame rate is low; turn that off for a faster render. Reference audio can be reused only if you have the rights; a different song re-fits the cuts to its beats.

Finished reels land in Saved Videos with the Transition Reel badge. Download the Shotcut `.mlt` or the `.kdenlive` project to keep editing by hand. Vibe files are documented in [docs/EDITING_STYLES.md](docs/EDITING_STYLES.md).

## Delete videos and jobs

Saved Videos, recent jobs, clip review, Edit Studio, and UGC projects can delete the actual files under `data/`. A job delete can also remove saved copies from that job. A job that is still processing is refused until it finishes. Saved Videos shows how much space `data/` uses.

## Post Content

**Post Content** connects Instagram with Instagram Login. Set `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`, and `INSTAGRAM_REDIRECT_URI` once. The redirect URI must be HTTPS, for example `https://reelforge.ak3039370.workers.dev/api/instagram/callback`. The Worker forwards that callback to the app. Local OAuth needs an HTTPS tunnel or the Worker URL, because Instagram rejects a plain localhost redirect. If the Meta app is not configured, the page shows the setup steps. A manual `IG_USER_ID` and `IG_ACCESS_TOKEN` still work as an advanced fallback.

Before other people can connect, Meta needs app review for `instagram_business_content_publish`, and business verification if Meta asks for it. While the app is in Development, only testers can connect.

## Connect Instagram

1. Your Instagram must be a **Professional** account (Business or Creator).
2. Create an app at https://developers.facebook.com → add the **Instagram** product.
3. Pick one route:
   - **Facebook Login route** (account linked to a Facebook Page): in the Graph API Explorer request `instagram_basic`,
     `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`; make a long-lived token. Find your IG user id with
     `GET /me/accounts?fields=instagram_business_account`. Keep `IG_API_HOST=graph.facebook.com`.
   - **Instagram Login route**: use "Instagram API with Instagram Login" with the `instagram_business_content_publish`
     permission; set `IG_API_HOST=graph.instagram.com`; your id comes from `GET /me`.
4. Put the id and token in `.env`, restart, and use the **Instagram** chip / try posting one clip.

While your Meta app is in *Development* mode it can post to accounts that have a role on the app (your own), so App Review is only
needed if you later build this for other people's accounts. Tokens expire (long-lived ≈ 60 days), so regenerate when posting starts failing.
Instagram caps API publishing per account per 24h (around 100; check Meta's current docs). Meta changes the API, so if a call fails,
set `GRAPH_VERSION` to the current version.

### Posting method
- **Default: direct upload** (resumable upload). Nothing public is needed.
- **Public URL mode**: set `PUBLIC_BASE_URL` to an https URL that reaches this app, for example
  `cloudflared tunnel --url http://localhost:8000`. Instagram then downloads each clip from `/media/<job>/<clip>.mp4`.
  **Set `APP_PASSWORD` first**, because the tunnel exposes your UI. Only the finished clips under `/media/` stay open for Instagram;
  the source video and transcripts are never served.

## How it picks "viral" clips

1. **Trend research**: current trending searches in your country (Google Trends) plus fresh news headlines about the
   video's topic (Google News), using your niche keywords, the video's tags and its title.
2. **AI selection**: Gemini/Groq receives the timestamped transcript plus that research and chooses self-contained moments with
   a strong first 3 seconds, a payoff and a clean ending. It writes the on-screen hook, caption (with a comment/save prompt) and hashtags,
   and notes the trend angle it used. It is told never to mislead.
3. **Snap + validate**: timestamps snap to sentence boundaries, lengths are enforced, and overlapping clips are dropped.
4. **Render**: 1080×1920, H.264/AAC, loudness-normalised, word-by-word captions in the safe zone, hook text over the first 3 seconds.

**Honest limits:** nobody can guarantee views. The 0-100 score is the AI's estimate, not a prediction. Instagram doesn't offer
free hashtag-trend data, so "trending" here means what's trending on Google/News in your region. You get the best results from
strong source videos, so review every clip, edit the hook or caption, and post at times your audience is active.

## Raw video uploads

The sidebar has **YouTube URL**, **Upload Raw Video**, **Edit Studio**, **UGC Content**, **Campaigns**, and **Saved Videos**. Hash routes such as `#/saved` keep each view linkable.

Open **Upload Raw Video** and drop an `.mp4`, `.mov`, `.mkv`, `.webm` or `.m4v` file. Two modes:

- **Full Reel Edit** — the whole video (optional trim start/end) becomes one 9:16 Reel: jump cuts, punch-in zooms,
  karaoke captions, optional 3-second hook, progress bar, optional ducked music, loudness normalisation. Hook, caption
  and hashtags can be typed in or left for the AI.
- **Highlight Clips** — the same AI clip-selection pipeline used for YouTube, producing 1–8 highlight Reels.

The upload endpoint streams the file to `data/jobs/<id>/` in 1 MiB chunks so large videos are never loaded entirely
into memory. Direct-to-app uploads honour `MAX_UPLOAD_MB` (default 2048). Through the Cloudflare Worker gateway the
plan request-body limit applies (100 MB on Free/Pro); see [docs/DEPLOY.md](docs/DEPLOY.md).

An optional **Edit instructions / style prompt** is fed into the AI hook, caption and clip-selection prompts. Clear
requests such as “no zooms”, “snappy pacing” or “blurred background” also flip the matching editing controls.

## Edit Studio

**Campaigns** plans a posting calendar from a brief. Strategy and scripts use Gemini or Groq when a key is set, otherwise a deterministic offline plan. Each post can be edited, rescheduled, handed to the UGC builder, or linked to a Saved Video. Export the calendar as CSV or Markdown. Marking a post as posted is manual.

**UGC Content** builds a short ad from a brief or a pasted script. The script is split into editable scenes. Each scene can use an uploaded photo or clip, or a generated image when `GEMINI_API_KEY` is set. Voiceover tries Gemini TTS, then the macOS `say` voice, then edge-tts if installed, then espeak-ng. You can also record or upload your own voiceover. The finished 9:16 ad, plus optional 1:1 and 16:9 versions, is saved to Saved Videos and can be opened in Edit Studio.

**Edit Studio** lists finished clips from every job. **Edit this clip** opens the same editor: Automatic Edit, style presets (Viral/Hormozi, Podcast,
Storytelling/Suspense, Cinematic, Minimal), and controls for zooms, B-roll, transitions, mood music, sound effects,
caption styles, hook text, colour, pacing, and a CTA/logo. See [docs/EDITING_STYLES.md](docs/EDITING_STYLES.md).

## Editing (what makes it more than a cut)

Every Reel is edited automatically, and each part can be switched off on the form (and again on each clip before a re-render):

- **Tighten pacing**: silences longer than ~0.45 s and filler words ("um", "uh") are cut out as jump cuts, with tiny audio fades so
  nothing clicks. Captions are re-timed to the shorter video. The clip card shows how many seconds of pauses were removed.
- **Punch-in zooms**: the shot alternates between wide and close-up (100% / 112% / 120% / 115%) at every cut and at sentence ends in
  long stretches, the usual way talking-head Reels keep attention.
- **Progress bar**: a thin bar near the top that fills as the video plays.
- **Captions**: word-by-word with the active word highlighted and a small pop-in, plus the hook text over the first 3 seconds.
- **Background music** (optional): five original royalty-free beds ship in `assets/music/`. Preview a track in the browser,
  pick Auto, or upload your own `.mp3` / `.wav` / `.m4a` / `.aac` / `.ogg` with **+ Upload music**. Tracks are mixed quietly
  under the speech and dip automatically while someone talks. Instagram's own music library can't be used through the API.

Planned, not built: stock B-roll cut-ins from a free library (needs a free Pexels key), emoji in captions, sound-effect whooshes.

## Settings that matter (`.env`)

`TRENDS_GEO` (country) · `WHISPER_MODEL_SIZE` (`tiny`/`base`/`small`/`medium` for local transcription) · `MAX_HASHTAGS` ·
`CAPTION_FONT` (an installed bold font, e.g. `Montserrat ExtraBold`) · `MUSIC_DIR` (default `assets/music`) · `MAX_SOURCE_MINUTES` ·
`MAX_UPLOAD_MB` · `APP_PASSWORD`.

## Troubleshooting

- **YouTube download fails / HTTP 403 / "confirm you're not a bot"**: update (`pip install -U "yt-dlp[default]"`), install
  [Deno](https://deno.com) so yt-dlp can solve YouTube's JavaScript challenges, then retry. If YouTube still blocks anonymous
  downloads from your IP, set `YTDLP_COOKIES_FROM_BROWSER=chrome` (or `safari`, `firefox`, `brave`) in `.env` and restart, or
  export a `cookies.txt` and set `YTDLP_COOKIES_FILE`. You can also skip YouTube and use the **Upload Raw Video** tab.
- **First local transcription is slow**: it downloads the Whisper model once. Use `WHISPER_MODEL_SIZE=tiny`, or add a Groq key.
- **Gemini/Groq 429 errors**: free-tier rate limits. The app retries; for long videos wait a minute and retry.
- **Smart reframe just centre-crops**: that happens when no face is found or OpenCV 5.x is installed (it lacks the face data file).
  Use `opencv-python-headless<5` as pinned in `requirements.txt`.
- **Instagram "media not ready" / error codes**: the clip log in the UI shows Instagram's own message. Common causes are an expired
  token, a missing permission, or a non-Professional account.

## Project layout

```
app/main.py        FastAPI routes + UI hosting      app/clipper.py     AI/heuristic clip picking
app/pipeline.py    stage orchestration              app/render.py      FFmpeg + captions + reframing      app/editor.py   jump cuts + zoom planning
app/downloader.py  yt-dlp                           app/instagram.py   Graph API publishing
app/upload.py      streamed raw-video uploads       app/style.py       style-prompt parameter overrides
app/transcribe.py  Whisper (local/Groq)             app/trends.py      Google Trends/News research
app/library.py     saved-videos index               app/publishers.py  posting platform registry
app/campaigns.py   campaign strategy and calendar   app/ugc.py         UGC briefs, scripts, scenes
app/ugc_media.py   image and voice fallbacks
app/ugc_render.py  UGC assembly and aspect variants
app/llm.py         Gemini / Groq JSON clients       static/index.html  the website
```
Job data lives in `data/jobs/<id>/` (source video, transcript, clips). Finished renders are copied into `data/saved/` and shown in Saved Videos. Download and Instagram posting happen there. Delete a job folder to remove a job; delete a saved video from the library to remove that finished file.
