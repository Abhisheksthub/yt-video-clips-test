"""Offline beat, cut, color, and clip-quality analysis for transition reels."""
from __future__ import annotations

import math
import subprocess
import wave
from pathlib import Path

import cv2
import numpy as np

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {proc.stderr[-400:]}")


def probe_duration(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        return max(0.2, float(proc.stdout.strip()))
    except ValueError:
        return 1.0


def decode_mono(path: Path, dest: Path, sr: int = 22050) -> tuple[np.ndarray, int]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "wav", str(dest)])
    with wave.open(str(dest), "rb") as wav:
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
        samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, rate


def _onset_envelope(samples: np.ndarray, hop: int = 512) -> np.ndarray:
    if samples.size < hop * 4:
        return np.zeros(1, dtype=np.float32)
    n = 1 + (len(samples) - hop) // hop
    energy = np.empty(n, dtype=np.float32)
    for i in range(n):
        chunk = samples[i * hop:(i + 1) * hop]
        energy[i] = float(np.sqrt(np.mean(chunk * chunk) + 1e-12))
    flux = np.maximum(0.0, np.diff(energy, prepend=energy[0]))
    # Smooth a little so a click has one peak.
    kernel = np.array([0.2, 0.6, 0.2], dtype=np.float32)
    return np.convolve(flux, kernel, mode="same")


def detect_beats(path: Path, work: Path) -> dict:
    """Return bpm, beat times, onset strength, and drop times. Uses librosa when installed."""
    try:
        import librosa  # type: ignore
        y, sr = librosa.load(str(path), sr=22050, mono=True)
        tempo, beats = librosa.beat.beat_track(y=y, sr=sr, units="time")
        onset = librosa.onset.onset_strength(y=y, sr=sr)
        times = librosa.times_like(onset, sr=sr)
        energy = onset / (float(np.max(onset)) + 1e-6)
        drops = _drops(times, energy)
        bpm = float(np.atleast_1d(tempo)[0])
        return {
            "bpm": round(bpm, 1),
            "beats": [round(float(t), 3) for t in beats],
            "energy": [{"t": round(float(t), 3), "v": round(float(v), 3)} for t, v in zip(times[::4], energy[::4])],
            "drops": drops,
            "engine": "librosa",
        }
    except Exception:
        pass
    samples, sr = decode_mono(path, work / "beats.wav")
    hop = 512
    env = _onset_envelope(samples, hop)
    times = np.arange(len(env)) * hop / sr
    thresh = float(np.median(env) + 1.4 * np.std(env))
    min_gap = int(0.22 * sr / hop)
    peaks = []
    last = -min_gap
    for i in range(1, len(env) - 1):
        if env[i] >= env[i - 1] and env[i] >= env[i + 1] and env[i] >= thresh and i - last >= min_gap:
            peaks.append(i)
            last = i
    peak_times = [float(times[i]) for i in peaks]
    bpm = _bpm(peak_times)
    beats = _grid(peak_times, bpm, probe_duration(path))
    energy = env / (float(np.max(env)) + 1e-6)
    return {
        "bpm": round(bpm, 1),
        "beats": [round(t, 3) for t in beats],
        "energy": [{"t": round(float(t), 3), "v": round(float(v), 3)} for t, v in zip(times[::3], energy[::3])],
        "drops": _drops(times, energy),
        "engine": "numpy",
    }


def _bpm(peaks: list[float]) -> float:
    if len(peaks) < 3:
        return 120.0
    gaps = np.diff(peaks)
    gaps = gaps[(gaps > 0.25) & (gaps < 1.2)]
    if gaps.size == 0:
        return 120.0
    bpm = 60.0 / float(np.median(gaps))
    while bpm < 70:
        bpm *= 2
    while bpm > 180:
        bpm /= 2
    return bpm


def _grid(peaks: list[float], bpm: float, duration: float) -> list[float]:
    step = 60.0 / max(bpm, 1.0)
    start = peaks[0] if peaks else 0.0
    # Walk backward so the grid covers the song from the first beat.
    while start - step >= 0:
        start -= step
    beats = []
    t = start
    while t <= duration + 0.01:
        beats.append(t)
        t += step
    return beats


def _drops(times, energy) -> list[float]:
    if len(energy) < 8:
        return []
    energy = np.asarray(energy, dtype=np.float32)
    times = np.asarray(times, dtype=np.float32)
    win = max(3, len(energy) // 24)
    smooth = np.convolve(energy, np.ones(win) / win, mode="same")
    rise = np.diff(smooth, prepend=smooth[0])
    thresh = float(np.percentile(rise, 92))
    drops = []
    last = -10.0
    for t, r, v in zip(times, rise, smooth):
        if r >= thresh and v >= 0.55 and float(t) - last > 1.2:
            drops.append(round(float(t), 3))
            last = float(t)
    return drops[:8]


def _hist(frame) -> np.ndarray:
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
    cv2.normalize(hist, hist)
    return hist


def _ahash(frame) -> np.ndarray:
    gray = cv2.cvtColor(cv2.resize(frame, (16, 16)), cv2.COLOR_BGR2GRAY)
    return gray > float(np.mean(gray))


def _same_scene(a, b) -> tuple[bool, float]:
    """True when frames on both sides of a candidate cut still look like one shot."""
    corr = float(cv2.compareHist(_hist(a), _hist(b), cv2.HISTCMP_CORREL))
    hash_dist = float(np.mean(_ahash(a) != _ahash(b)))
    edges_a = cv2.Canny(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), 60, 140)
    edges_b = cv2.Canny(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), 60, 140)
    edge_corr = float(cv2.compareHist(
        cv2.calcHist([edges_a], [0], None, [8], [0, 256]),
        cv2.calcHist([edges_b], [0], None, [8], [0, 256]),
        cv2.HISTCMP_CORREL,
    ))
    same = corr >= 0.82 and hash_dist <= 0.28 and edge_corr >= 0.7
    confidence = max(0.0, min(1.0, (1.0 - corr) * 0.7 + hash_dist * 0.3))
    return same, confidence


def _pyscene_cuts(path: Path) -> list[float] | None:
    try:
        from scenedetect import AdaptiveDetector, ContentDetector, SceneManager, open_video
    except Exception:
        return None
    try:
        video = open_video(str(path))
        manager = SceneManager()
        manager.add_detector(AdaptiveDetector(adaptive_threshold=3.0, min_scene_len=15))
        manager.detect_scenes(video, show_progress=False)
        scenes = manager.get_scene_list()
        if not scenes:
            video = open_video(str(path))
            manager = SceneManager()
            manager.add_detector(ContentDetector(threshold=27.0, min_scene_len=15))
            manager.detect_scenes(video, show_progress=False)
            scenes = manager.get_scene_list()
        return [round(start.get_seconds(), 3) for start, _end in scenes]
    except Exception:
        return None


def detect_cuts(path: Path, threshold: float = 0.22) -> dict:
    """Shot boundaries that ignore pans, exposure shifts, and compression flicker."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frames = []
    brightness = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        small = cv2.resize(frame, (64, 114))
        frames.append(small)
        brightness.append(float(np.mean(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))))
    cap.release()
    duration = len(frames) / fps if fps else probe_duration(path)
    scores = [0.0]
    for i in range(1, len(frames)):
        scores.append(float(np.mean(cv2.absdiff(frames[i], frames[i - 1]))) / 255.0)
    candidates = _pyscene_cuts(path)
    if candidates is None:
        candidates = [0.0]
        window = []
        for i, score in enumerate(scores):
            window.append(score)
            if len(window) > 12:
                window.pop(0)
            adaptive = float(np.mean(window) + 2.4 * np.std(window))
            if score >= max(threshold, adaptive) and i / fps - candidates[-1] >= 0.2:
                candidates.append(i / fps)
    if not candidates or candidates[0] != 0.0:
        candidates = [0.0] + [c for c in candidates if c > 0.05]
    kept = [0.0]
    confidence = [1.0]
    min_shot = 0.55
    for cut in candidates[1:]:
        idx = min(len(frames) - 1, max(1, int(round(cut * fps))))
        before = frames[max(0, idx - 3)]
        after = frames[min(len(frames) - 1, idx + 3)]
        same, conf = _same_scene(before, after)
        flash = brightness[idx] > 235 and (idx + 2 >= len(brightness) or brightness[min(len(brightness) - 1, idx + 2)] < 220)
        if same and not flash:
            continue
        gap = cut - kept[-1]
        if gap < min_shot and not flash:
            continue
        kept.append(cut)
        confidence.append(round(conf if not flash else max(conf, 0.8), 3))
    if duration - kept[-1] < 0.35 and len(kept) > 1:
        kept.pop()
        confidence.pop()
    end_cuts = kept + [duration]
    shots = [round(end_cuts[i + 1] - end_cuts[i], 3) for i in range(len(end_cuts) - 1)]
    return {
        "cuts": [round(c, 3) for c in kept],
        "shots": shots,
        "duration": round(duration, 3),
        "confidence": confidence,
        "brightness": brightness[:: max(1, len(brightness) // 40)],
    }


def classify_transitions(path: Path, cuts: list[float]) -> list[str]:
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    kinds = []
    for cut in cuts[1:]:
        frame_i = max(0, int(cut * fps) - 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_i)
        ok1, a = cap.read()
        ok2, b = cap.read()
        if not (ok1 and ok2):
            kinds.append("hard")
            continue
        ga = cv2.cvtColor(cv2.resize(a, (64, 114)), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (64, 114)), cv2.COLOR_BGR2GRAY)
        jump = float(np.mean(cv2.absdiff(ga, gb)))
        bright = float(np.mean(gb))
        # Motion blur proxy: Laplacian drop across the cut.
        sharp_a = float(cv2.Laplacian(ga, cv2.CV_64F).var())
        sharp_b = float(cv2.Laplacian(gb, cv2.CV_64F).var())
        if bright > 230 or jump > 80:
            kinds.append("flash")
        elif sharp_b < sharp_a * 0.45 and jump > 18:
            kinds.append("whip")
        elif jump < 22:
            kinds.append("fade")
        else:
            kinds.append("hard")
    cap.release()
    return kinds


def color_look(path: Path, samples: int = 8) -> dict:
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) or 1
    rgbs, sats, contrasts, warms = [], [], [], []
    for i in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int((i + 0.5) * total / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        small = cv2.resize(frame, (80, 140))
        rgb = small[:, :, ::-1].astype(np.float32)
        rgbs.append(rgb.reshape(-1, 3).mean(axis=0))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        sats.append(float(np.mean(hsv[:, :, 1])) / 255.0)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        contrasts.append(float(np.std(gray)) / 128.0)
        warms.append(float(np.mean(rgb[:, :, 0]) - np.mean(rgb[:, :, 2])) / 255.0)
    cap.release()
    if not rgbs:
        return {"palette": ["#888888"], "contrast": 1.0, "saturation": 1.0, "warmth": 0.0, "label": "neutral"}
    mean = np.mean(rgbs, axis=0)
    palette = ["#%02x%02x%02x" % tuple(int(max(0, min(255, c))) for c in mean)]
    contrast = float(np.mean(contrasts))
    saturation = float(np.mean(sats))
    warmth = float(np.mean(warms))
    if saturation < 0.12:
        label = "black and white"
    elif warmth > 0.08 and contrast > 0.45:
        label = "warm high-contrast"
    elif warmth > 0.06:
        label = "warm"
    elif warmth < -0.05:
        label = "cool"
    elif contrast > 0.55:
        label = "high-contrast"
    else:
        label = "neutral"
    return {
        "palette": palette,
        "contrast": round(contrast, 3),
        "saturation": round(saturation, 3),
        "warmth": round(warmth, 3),
        "label": label,
    }


def text_moments(path: Path, cuts: list[float]) -> list[float]:
    """Bright, high-edge frames near the start of a shot are treated as possible titles."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    moments = []
    for cut in cuts[:12]:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(cut * fps) + 2)
        ok, frame = cap.read()
        if not ok:
            continue
        gray = cv2.cvtColor(cv2.resize(frame, (120, 200)), cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 80, 160)
        if float(np.mean(edges)) > 18 and float(np.std(gray)) > 40:
            moments.append(round(cut, 3))
    cap.release()
    return moments


def score_clip(path: Path, favorite: float | None = None) -> dict:
    """Pick a strong in-point: sharp, moving, reasonably bright, not shaky."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    duration = probe_duration(path)
    cascade = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    prev = None
    samples = []
    idx = 0
    step = max(1, int(fps // 6))
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            small = cv2.resize(frame, (160, 284))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            bright = float(np.mean(gray))
            motion = 0.0 if prev is None else float(np.mean(cv2.absdiff(gray, prev)))
            shake = motion > 28
            faces = 0
            if not cascade.empty():
                faces = len(cascade.detectMultiScale(gray, 1.2, 4))
            samples.append({
                "t": idx / fps,
                "sharp": sharp,
                "bright": bright,
                "motion": motion,
                "shake": shake,
                "faces": faces,
            })
            prev = gray
        idx += 1
    cap.release()
    if not samples:
        return {"in": 0.0, "score": 0.0, "duration": duration}
    sharps = np.array([s["sharp"] for s in samples])
    motions = np.array([s["motion"] for s in samples])
    best = None
    for sample in samples:
        bright_ok = 1.0 if 35 <= sample["bright"] <= 220 else 0.4
        score = (
            (sample["sharp"] / (float(np.max(sharps)) + 1e-6)) * 0.45
            + (sample["motion"] / (float(np.max(motions)) + 1e-6)) * 0.25
            + bright_ok * 0.15
            + (0.15 if sample["faces"] else 0.0)
            - (0.25 if sample["shake"] else 0.0)
        )
        if favorite is not None and abs(sample["t"] - favorite) < 0.6:
            score += 0.35
        if best is None or score > best["score"]:
            best = {"in": round(sample["t"], 3), "score": round(float(score), 3), "duration": round(duration, 3)}
    return best or {"in": 0.0, "score": 0.0, "duration": duration}


def _frame_at(path: Path, t: float):
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(t * fps)))
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


def describe_shot(path: Path, start: float, duration: float) -> dict:
    """Offline shot read: type, subject hint, motion, brightness, and color."""
    mid = start + max(0.05, duration / 2)
    frame = _frame_at(path, mid)
    later = _frame_at(path, min(start + duration - 0.04, mid + 0.12))
    if frame is None:
        return {"shot": "wide", "subject": "scene", "motion": "still", "brightness": 0.5, "color": "#888888",
                "description": "wide scene"}
    small = cv2.resize(frame, (160, 284))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    bright = float(np.mean(gray)) / 255.0
    edges = float(np.mean(cv2.Canny(gray, 80, 160))) / 255.0
    cascade = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    faces = [] if cascade.empty() else cascade.detectMultiScale(gray, 1.2, 4)
    motion = 0.0
    if later is not None:
        motion = float(np.mean(cv2.absdiff(gray, cv2.cvtColor(cv2.resize(later, (160, 284)), cv2.COLOR_BGR2GRAY))))
    face_area = 0.0
    if len(faces):
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
        face_area = (w * h) / float(gray.shape[0] * gray.shape[1])
    if len(faces) and face_area > 0.12:
        shot, subject = "close-up", "face"
    elif len(faces):
        shot, subject = "medium", "face"
    elif edges > 0.12 and bright > 0.7:
        shot, subject = "text", "on-screen text"
    elif edges > 0.14 and face_area == 0 and motion < 4:
        shot, subject = "unknown shot type", "unclear subject"
    elif bright < 0.28:
        shot, subject = "wide", "dark scene"
    elif motion > 10:
        shot, subject = "unknown shot type", "moving scene"
    else:
        shot, subject = "unknown shot type", "scene"
    move = "moving" if motion > 8 else "still"
    rgb = small[:, :, ::-1].reshape(-1, 3).mean(axis=0)
    color = "#%02x%02x%02x" % tuple(int(max(0, min(255, c))) for c in rgb)
    return {
        "shot": shot,
        "subject": subject,
        "motion": move,
        "brightness": round(bright, 3),
        "color": color,
        "edges": round(edges, 3),
        "description": f"{subject}, {shot}, {move}" if shot != "unknown shot type" else f"unknown shot type, {subject}, {move}",
    }


def gemini_verify_cuts(path: Path) -> dict | None:
    """Send the reference video and ask for real shot boundaries. None when unavailable."""
    from .config import settings
    if not settings.gemini_api_key:
        return None
    import base64
    import httpx
    blob = path.read_bytes()
    if len(blob) > 18_000_000:
        proxy = path.with_suffix(".gemini.mp4")
        try:
            _run(["ffmpeg", "-y", "-i", str(path), "-vf", "scale=480:-2", "-c:v", "libx264", "-preset", "veryfast",
                  "-crf", "28", "-c:a", "aac", "-b:a", "64k", str(proxy)])
            blob = proxy.read_bytes()
        except RuntimeError:
            return None
        if len(blob) > 18_000_000:
            return None
    prompt = (
        "Watch this reference reel. Return JSON {confident:boolean, cuts:[{time, confidence, shot, subject, framing, camera_move, description}]}. "
        "time is seconds from the start. The first cut is 0. confidence is 0 to 1. "
        "Only mark a cut where the shot actually changes. A pan, zoom, or exposure shift is not a cut."
    )
    try:
        r = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent",
            headers={"x-goog-api-key": settings.gemini_api_key},
            json={"contents": [{"role": "user", "parts": [
                {"text": prompt},
                {"inlineData": {"mimeType": "video/mp4", "data": base64.b64encode(blob).decode()}},
            ]}], "generationConfig": {"responseMimeType": "application/json"}},
            timeout=120,
        )
        if r.status_code >= 400:
            return None
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        data = __import__("json").loads(text)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def apply_gemini_cuts(cuts: dict, verdict: dict | None) -> dict:
    """Prefer Gemini boundaries when it is confident and the times are usable."""
    if not verdict or not verdict.get("confident"):
        kept = dict(cuts)
        kept.setdefault("source", "heuristic")
        return kept
    rows = verdict.get("cuts") if isinstance(verdict.get("cuts"), list) else []
    times = []
    confidence = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            t = float(row.get("time"))
        except (TypeError, ValueError):
            continue
        conf = float(row.get("confidence") or 0)
        if conf < 0.6 or t < 0 or t >= float(cuts.get("duration") or 0) - 0.2:
            continue
        if times and t - times[-1] < 0.35:
            continue
        times.append(round(t, 3))
        confidence.append(round(conf, 3))
    if not times or times[0] != 0.0:
        times = [0.0] + [t for t in times if t > 0.05]
        confidence = [1.0] + confidence[: max(0, len(times) - 1)]
    if len(times) < 1:
        kept = dict(cuts)
        kept.setdefault("source", "heuristic")
        return kept
    duration = float(cuts["duration"])
    shots = [round((times[i + 1] if i + 1 < len(times) else duration) - times[i], 3) for i in range(len(times))]
    updated = dict(cuts)
    updated.update({"cuts": times, "shots": shots, "confidence": confidence, "source": "gemini", "gemini_shots": rows})
    return updated


def gemini_describe_shots(path: Path, shots: list[dict]) -> list[dict] | None:
    """Ask Gemini vision to label sampled shot frames. Returns None when unavailable."""
    from .config import settings
    if not settings.gemini_api_key or not shots:
        return None
    import base64
    import httpx
    parts = [{"text": (
        "Describe each attached frame in order. Return JSON {shots:[{shot,subject,framing,camera_move,description}]}. "
        "shot is one of wide, medium, close-up, detail, face, product, text. "
        "subject is what the shot shows. framing is the composition. camera_move is pan, tilt, push, handheld, or still."
    )}]
    for shot in shots[:16]:
        frame = _frame_at(path, float(shot["start"]) + float(shot["duration"]) / 2)
        if frame is None:
            continue
        ok, buf = cv2.imencode(".jpg", cv2.resize(frame, (270, 480)))
        if not ok:
            continue
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(buf.tobytes()).decode()}})
    if len(parts) < 2:
        return None
    try:
        r = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent",
            headers={"x-goog-api-key": settings.gemini_api_key},
            json={"contents": [{"role": "user", "parts": parts}],
                  "generationConfig": {"responseMimeType": "application/json"}},
            timeout=90,
        )
        if r.status_code >= 400:
            return None
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        data = __import__("json").loads(text)
        rows = data.get("shots") if isinstance(data, dict) else None
        return rows if isinstance(rows, list) else None
    except Exception:
        return None


def analyze_reference(path: Path, work: Path) -> dict:
    detected = detect_cuts(path)
    detected.setdefault("source", "heuristic")
    cuts = apply_gemini_cuts(detected, gemini_verify_cuts(path))
    transitions = classify_transitions(path, cuts["cuts"])
    look = color_look(path)
    work.mkdir(parents=True, exist_ok=True)
    audio = work / "ref-audio.wav"
    beats = {"bpm": 0, "beats": [], "drops": [], "engine": "none"}
    try:
        _run(["ffmpeg", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "22050", str(audio)])
        if audio.is_file() and audio.stat().st_size > 1000:
            beats = detect_beats(audio, work)
    except RuntimeError:
        pass
    aligned = 0
    if beats["beats"] and cuts["cuts"]:
        for cut in cuts["cuts"][1:]:
            if min(abs(cut - b) for b in beats["beats"]) <= 0.09:
                aligned += 1
    cut_n = max(0, len(cuts["cuts"]) - 1)
    align_ratio = (aligned / cut_n) if cut_n else 0.0
    avg = float(np.mean(cuts["shots"])) if cuts["shots"] else 0.0
    flash_n = transitions.count("flash")
    summary = (
        f"{cut_n} cuts, avg {avg:.1f}s, "
        + ("cuts on every beat" if align_ratio >= 0.6 else "cuts loosely follow the song")
        + (", flash transitions on drops" if flash_n else "")
        + f", {look['label']} grade"
    )
    return {
        "cuts": cuts["cuts"],
        "shots": cuts["shots"],
        "cut_count": cut_n,
        "avg_shot": round(avg, 3),
        "duration": cuts["duration"],
        "transitions": transitions,
        "look": look,
        "beats": beats,
        "align_ratio": round(align_ratio, 3),
        "text_moments": text_moments(path, cuts["cuts"]),
        "summary": summary,
        "audio": str(audio) if audio.is_file() else "",
        "shot_notes": _shot_notes(path, cuts, transitions, beats),
        "confidence": cuts.get("confidence") or [],
        "cut_source": cuts.get("source") or "heuristic",
    }


def detect_shot_speed(path: Path, start: float, duration: float) -> dict:
    from . import montage_speed
    return montage_speed.detect_shot_speed(path, start, duration)


def classify_speeds(notes: list[dict]) -> list[dict]:
    from . import montage_speed
    return montage_speed.classify_speeds(notes)


def _shot_notes(path: Path, cuts: dict, transitions: list[str], beats: dict) -> list[dict]:
    notes = []
    starts = cuts["cuts"]
    durs = cuts["shots"]
    for i, (start, dur) in enumerate(zip(starts, durs)):
        note = describe_shot(path, start, dur)
        confs = cuts.get("confidence") or []
        note.update({
            "n": i + 1,
            "start": round(start, 3),
            "duration": round(dur, 3),
            "transition_out": transitions[i] if i < len(transitions) else "hard",
            "confidence": confs[i] if i < len(confs) else None,
        })
        rows = cuts.get("gemini_shots") or []
        if i < len(rows) and isinstance(rows[i], dict):
            row = rows[i]
            for key in ("shot", "subject", "framing", "camera_move", "description"):
                if row.get(key):
                    note[key] = str(row[key])[:160]
            if row.get("camera_move") and not row.get("motion"):
                note["motion"] = str(row["camera_move"])[:40]
            note["vision"] = "gemini"
        speed = detect_shot_speed(path, start, dur)
        note.update(speed)
        notes.append(note)
    notes = classify_speeds(notes)
    vision = gemini_describe_shots(path, notes)
    if vision:
        for note, row in zip(notes, vision):
            if not isinstance(row, dict):
                continue
            for key in ("shot", "subject", "motion", "description", "framing", "camera_move"):
                if row.get(key):
                    note[key] = str(row[key])[:160]
            if not row.get("description"):
                bits = [str(row.get(k) or "") for k in ("subject", "shot", "framing", "camera_move") if row.get(k)]
                if bits:
                    note["description"] = ", ".join(bits)[:160]
            note["vision"] = "gemini"
    else:
        for note in notes:
            note.setdefault("vision", "heuristic")
    drops = beats.get("drops") or []
    beat_times = beats.get("beats") or []
    for note in notes:
        start = note["start"]
        if any(abs(start - d) <= 0.12 for d in drops):
            note["align"] = "drop"
        elif beat_times and min(abs(start - b) for b in beat_times) <= 0.09:
            note["align"] = "beat"
        else:
            note["align"] = "free"
    return notes
