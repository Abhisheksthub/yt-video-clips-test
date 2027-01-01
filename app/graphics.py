"""Frame-by-frame motion and RGBA overlay compositing."""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

from . import motion


def apply_zoom(src: Path, dest: Path, punches: list[dict], style: str = "spring", blur: bool = True) -> Path:
    """Re-render a clip with eased or spring zooms. Optional motion blur follows zoom speed."""
    cap = cv2.VideoCapture(str(src))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1920)
    tmp = dest.with_suffix(".motion.mp4")
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    prev = None
    prev_zoom = 1.0
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = index / fps
        zoom = motion.zoom_curve(t, punches, style=style)
        framed = _zoom_frame(frame, zoom)
        if blur and prev is not None and abs(zoom - prev_zoom) > 0.004:
            framed = cv2.addWeighted(framed, 0.72, prev, 0.28, 0)
        writer.write(framed)
        prev = framed
        prev_zoom = zoom
        index += 1
    cap.release()
    writer.release()
    _remux(src, tmp, dest)
    tmp.unlink(missing_ok=True)
    return dest


def _zoom_frame(frame: np.ndarray, zoom: float) -> np.ndarray:
    if zoom <= 1.001:
        return frame
    h, w = frame.shape[:2]
    nh, nw = int(h * zoom), int(w * zoom)
    scaled = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_CUBIC)
    x = max(0, (nw - w) // 2)
    y = max(0, (nh - h) // 2)
    return scaled[y:y + h, x:x + w]


def overlay_rgba(base: Path, overlay: Path, dest: Path) -> Path:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", str(base), "-i", str(overlay),
         "-filter_complex", "[0:v][1:v]overlay=0:0:format=auto[v]",
         "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(dest)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"overlay failed: {proc.stderr[-400:]}")
    return dest


def _remux(src: Path, video: Path, dest: Path) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", str(video), "-i", str(src), "-map", "0:v", "-map", "1:a?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(dest)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"motion remux failed: {proc.stderr[-400:]}")
