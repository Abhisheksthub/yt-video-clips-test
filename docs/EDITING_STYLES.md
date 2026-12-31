# Short-form editing styles in ReelForge

This note records the 2026 short-form techniques that separate a plain cut from a finished Reel, and which of those Edit Studio implements.

Sources checked: Submagic talking-head guide (Dec 2026), OpusClip TikTok editing research (Apr 2026), CapCut short-form workflow notes, and current creator breakdowns of Hormozi / MrBeast-style captions, magic zooms, B-roll cutaways, and ducked music.

## What well-edited Reels usually do

| Technique | Why it shows up in viral clips | ReelForge |
|---|---|---|
| Jump cuts / silence and filler removal | Dead air kills retention | Yes, existing tighten pass; pacing presets change the silence threshold |
| Word-by-word captions | Most views start muted; captions are the most-used short-form feature | Yes, with style presets |
| Caption emphasis (colour + scale pop) | Hormozi / MrBeast looks highlight the spoken word | Yes |
| Punch-in zooms | A framing change stands in for a second camera | Yes |
| Slow Ken Burns zoom | Keeps a static talking head from freezing | Yes, optional |
| Zoom on an emphasis word | Hits the key noun or number | Yes, planned by Automatic Edit |
| Shake / impact zoom | Short energy hit on a punchline | Yes, optional |
| First-second hook zoom | Visual interrupt in the scroll | Yes |
| Hook title card | States the payoff in the first seconds | Yes, existing hook overlay plus style choice |
| B-roll / cutaways | Show the thing being said; cover a jump | Yes: user upload always; Pexels when `PEXELS_API_KEY` is set; skipped cleanly otherwise |
| Picture-in-picture or full-frame cutaway | Two common B-roll layouts | Yes |
| Transitions | Hard cut, crossfade, whip/zoom, flash, glitch | Yes, applied at segment joins; a failed transition falls back to a hard cut |
| Mood music + ducking | Music supports tone without covering speech | Yes |
| Sound effects | Whoosh on a cut, pop on a graphic, riser into a reveal | Yes, original bundled SFX, auto-placed |
| Auto emoji on keywords | Light visual punctuation | Yes, optional and sparse |
| Colour grade / grain / vignette | Makes phone footage feel finished | Yes |
| Progress bar | Watch-through cue | Yes |
| CTA end card | "Follow for more" | Yes |
| Logo / watermark | Branding | Yes, optional upload |
| Speed / pacing presets | Fast, normal, relaxed | Yes |

## Style presets

- **Viral / Hormozi** — fast pacing, punch-ins, bold yellow karaoke captions, hook card, whoosh/pop SFX, upbeat music.
- **Podcast** — relaxed pacing, minimal captions, light zoom, chill music, few SFX.
- **Storytelling / Suspense** — slower zooms, suspense music, riser/impact SFX, cinematic grade.
- **Cinematic** — Ken Burns, teal-orange grade, vignette, dramatic bed, restrained captions.
- **Minimal** — clean captions, no SFX, no B-roll, gentle grade.

Automatic Edit reads the clip transcript and, when Gemini or Groq is configured, asks for an edit plan. If no key is set or the model fails, a deterministic fallback places zooms on sentence starts, emphasis on strong words and numbers, SFX on cuts and emphasis, and B-roll keywords from the spoken nouns.

## Editing engine choice

ReelForge renders with **FFmpeg**, and keeps that as the reliable path.

- **FFmpeg** is already required, runs locally on macOS, and can trim, zoom, caption (ASS), overlay B-roll, mix SFX, duck music, grade colour, and burn a CTA in one encode. It is the fastest and most predictable option for this app.
- **MoviePy** is MIT-licensed and pleasant for Python compositing, but it calls FFmpeg underneath and is substantially slower. It would not improve caption or transition quality enough to justify a second render stack.
- **Remotion** can make richer motion graphics, but it is source-available rather than OSI open source, needs a Node + headless Chromium render, and its free licence stops at small teams. That is a poor default for a local Mac app.

So Edit Studio builds a richer FFmpeg filter graph from the saved edit plan. If an optional piece fails — no Pexels key, missing B-roll, missing SFX — the render continues without that piece.

## Optional keys

- `PEXELS_API_KEY` — stock B-roll search. Without it, Automatic Edit still writes keywords, and the user can upload their own clips or images.
- Gemini or Groq — smarter Automatic Edit plans. Without a key, the offline planner is used.
