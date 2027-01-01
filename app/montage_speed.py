"""Speed effects for transition reels: slow-mo, fast-forward, reverse, freeze, and ramps."""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

SPEED_MIN = 0.25
SPEED_MAX = 4.0


def clamp_speed(value, default: float = 1.0) -> float:
    try:
        speed = float(value)
    except (TypeError, ValueError):
        speed = default
    if speed == 0:
        return default
    sign = -1.0 if speed < 0 else 1.0
    return round(sign * max(SPEED_MIN, min(SPEED_MAX, abs(speed))), 3)


def source_fps(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    raw = (proc.stdout or "").strip()
    if "/" in raw:
        num, den = raw.split("/", 1)
        try:
            return float(num) / max(float(den), 1e-6)
        except ValueError:
            return 30.0
    try:
        return float(raw)
    except ValueError:
        return 30.0


def ramp_segments(duration: float, speed: float, ramp_in: float | None, ramp_out: float | None,
                  reverse: bool = False, freeze: bool = False) -> list[dict]:
    """Split a slot into short constant-speed pieces. Output durations sum to the slot length."""
    duration = max(0.25, float(duration))
    if freeze:
        return [{"duration": round(duration, 3), "speed": 0.0, "reverse": False, "freeze": True}]
    start_speed = clamp_speed(ramp_in if ramp_in not in (None, "") else speed)
    end_speed = clamp_speed(ramp_out if ramp_out not in (None, "") else speed)
    if reverse:
        start_speed = -abs(start_speed)
        end_speed = -abs(end_speed)
    if abs(start_speed - end_speed) < 0.04:
        return [{"duration": round(duration, 3), "speed": start_speed, "reverse": reverse, "freeze": False}]
    count = max(4, min(10, int(round(duration / 0.12))))
    piece = duration / count
    segments = []
    for i in range(count):
        t = i / max(1, count - 1)
        # Smoothstep so the ramp eases instead of jumping.
        ease = t * t * (3 - 2 * t)
        seg_speed = start_speed + (end_speed - start_speed) * ease
        segments.append({
            "duration": round(piece, 3),
            "speed": round(seg_speed, 3),
            "reverse": reverse,
            "freeze": False,
        })
    # Keep the slot length exact after rounding.
    drift = round(duration - sum(s["duration"] for s in segments), 3)
    segments[-1]["duration"] = round(segments[-1]["duration"] + drift, 3)
    return segments


def detect_shot_speed(path: Path, start: float, duration: float) -> dict:
    """Estimate speed from motion rate and duplicated or interpolated frames."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(start * fps)))
    prev = None
    diffs = []
    limit = max(2, int(duration * fps))
    for _ in range(limit):
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(cv2.resize(frame, (80, 140)), cv2.COLOR_BGR2GRAY)
        if prev is not None:
            diffs.append(float(np.mean(cv2.absdiff(gray, prev))))
        prev = gray
    cap.release()
    if not diffs:
        return {"speed": 1.0, "duplicate_ratio": 0.0, "motion": 0.0, "interpolated": False}
    arr = np.array(diffs, dtype=np.float32)
    duplicate_ratio = float(np.mean(arr < 1.2))
    motion = float(np.median(arr))
    interpolated = duplicate_ratio > 0.25 and float(np.mean(arr < 4.0)) > 0.45
    return {
        "speed": 1.0,
        "duplicate_ratio": round(duplicate_ratio, 3),
        "motion": round(motion, 3),
        "interpolated": interpolated,
    }


def classify_speeds(shots: list[dict]) -> list[dict]:
    motions = [float(s.get("motion") or 0) for s in shots if float(s.get("motion") or 0) > 0]
    baseline = float(np.median(motions)) if motions else 1.0
    out = []
    for shot in shots:
        item = dict(shot)
        motion = float(item.get("motion") or 0)
        dup = float(item.get("duplicate_ratio") or 0)
        speed = 1.0
        if dup >= 0.45 or item.get("interpolated"):
            speed = 0.5
        elif baseline > 0 and motion < baseline * 0.45:
            speed = 0.5
        elif baseline > 0 and motion > baseline * 1.8:
            speed = 2.0
        item["speed"] = speed
        item["ramp_in"] = speed
        item["ramp_out"] = speed
        item["reverse"] = False
        # A locked-off shot repeats frames. That is slow or still, not an automatic freeze effect.
        item["freeze"] = False
        out.append(item)
    return out


def smooth_source(path: Path, cache_dir: Path, enabled: bool) -> Path:
    """Cache an optical-flow interpolation when the source frame rate is too low for slow-mo."""
    if not enabled:
        return path
    fps = source_fps(path)
    if fps >= 48:
        return path
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / f"{path.stem}-smooth.mp4"
    if dest.is_file() and dest.stat().st_mtime >= path.stat().st_mtime and dest.stat().st_size > 1000:
        return dest
    proc = subprocess.run([
        "ffmpeg", "-y", "-i", str(path),
        "-vf", "minterpolate=fps=60:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(dest),
    ], capture_output=True, text=True)
    if proc.returncode != 0 or not dest.is_file():
        return path
    return dest
