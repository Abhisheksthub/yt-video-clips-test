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

# Editing styles

A Reel Skill is the editing recipe. It is JSON with `name`, `length`, `music` (`bpm`, `beats`, `drops`), `grade`, `text_style`, and ordered `slots`. Each slot has `n`, `start`, `duration`, `shot`, `subject`, `description`, `transition_in`, `transition_out`, `speed`, `ramp_in`, `ramp_out`, `reverse`, `freeze`, `effect`, and `align` (`beat`, `drop`, or `free`). Speed is `0.25` to `0.75` for slow motion and `1.5` to `4` for fast forward. A ramp eases from `ramp_in` to `ramp_out` across the slot. Saved skills live in the Transition Reel library and can be reused on a new project.

Vibe presets still live in `styles/*.json` for grade defaults. Adding a file adds a vibe. The app reads every `*.json` in that folder at request time, so a new style does not need a code change.

Edit Studio presets are separate and still live in `app/studio.py`. This document is the format for montage vibes.

## File format

Each file is one JSON object:

```json
{
  "id": "warm-golden",
  "label": "Warm golden",
  "pacing": {"beats_per_cut": 2, "min_shot": 0.55, "max_shot": 2.0, "drop_beats": 1},
  "transitions": ["crossfade", "lightleak", "flash"],
  "grade": {
    "contrast": 1.08,
    "saturation": 1.12,
    "warmth": 0.16,
    "brightness": 0.03,
    "vignette": 0.22,
    "grain": 0.04,
    "bw": false
  },
  "text": {"enabled": true, "intro": true, "outro": true, "style": "warm-title"},
  "sfx": "whoosh",
  "speed_ramp": true,
  "light_leak": true
}
```

| Field | Meaning |
|---|---|
| `id` | Stable id stored on the project. Use the filename without `.json`. |
| `label` | Name shown in the vibe menu. |
| `pacing.beats_per_cut` | How many song beats a normal shot lasts. `1` cuts on every beat. |
| `pacing.min_shot` / `max_shot` | Shot length limits in seconds. Reference shot lengths are clamped to this range. |
| `pacing.drop_beats` | Beats per cut while a detected drop is active. `1` cuts faster on drops. |
| `transitions` | Cycle used when there is no reference. Names: `crossfade`, `flash`, `fade`, `whip`, `zoom`, `glitch`, `lightleak`, `spin`, `hard`. |
| `grade.contrast` | `1` is unchanged. Typical range `0.8` to `1.4`. |
| `grade.saturation` | `1` is unchanged. `0` with `bw: true` makes black and white. |
| `grade.warmth` | Positive warms the image, negative cools it. Typical range `-0.2` to `0.2`. |
| `grade.brightness` | Small lift or drop, about `-0.1` to `0.1`. |
| `grade.vignette` | `0` is off. Above `0.05` adds a vignette. |
| `grade.grain` | `0` is off. Above `0.02` adds film grain. |
| `grade.bw` | `true` forces a black-and-white grade. |
| `text.enabled` | When true, the planner can place an intro title and an outro line. |
| `text.intro` / `text.outro` | Which ends get text. |
| `text.style` | Label for a later editing skill. The renderer currently draws a simple title. |
| `sfx` | Bundled effect name, or `""` for none. |
| `speed_ramp` | When true, shots that land on a drop play slightly faster. |
| `light_leak` | Hint for a later skill. The current renderer uses the grade and transitions. |

## Reference matching

When a reference reel is analyzed, its shot lengths and transition guesses override the vibe pacing and transition cycle. The vibe grade is then nudged toward the reference palette, contrast, saturation, and warmth.

## Adding a style

1. Copy an existing file in `styles/`.
2. Change `id`, `label`, and the fields above.
3. Restart is not required. Reload Transition Reel and the new label appears.

A later editing skill can add fields. Unknown fields are ignored by the current planner, so extra keys are safe.
