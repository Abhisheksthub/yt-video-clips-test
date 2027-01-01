"""Local person cutout. Uses MediaPipe when it is installed, otherwise skips cleanly."""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

from .config import BASE_DIR

MODEL = BASE_DIR / "assets" / "models" / "selfie_segmenter.tflite"


def available() -> bool:
    if not MODEL.is_file():
        return False
    try:
        import mediapipe  # noqa: F401
        from mediapipe.tasks.python import vision  # noqa: F401
    except Exception:
        return False
    return True


_SEGMENTER = None


def _segmenter():
    global _SEGMENTER
    if _SEGMENTER is None:
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision
        options = vision.ImageSegmenterOptions(
            base_options=python.BaseOptions(model_asset_path=str(MODEL)),
            output_category_mask=True,
            output_confidence_masks=True,
        )
        _SEGMENTER = vision.ImageSegmenter.create_from_options(options)
    return _SEGMENTER


def person_mask(frame: np.ndarray) -> np.ndarray | None:
    """Return a float mask in 0..1, or None when segmentation is unavailable."""
    if not available():
        return None
    import mediapipe as mp

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    result = _segmenter().segment(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
    if result.confidence_masks:
        mask = np.squeeze(result.confidence_masks[-1].numpy_view()).astype(np.float32)
    else:
        raw = np.squeeze(result.category_mask.numpy_view())
        mask = (raw > 0).astype(np.float32)
    if mask.shape[:2] != frame.shape[:2]:
        mask = cv2.resize(mask, (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_LINEAR)
    return np.clip(mask, 0, 1)


def grid_background(width: int, height: int, dark: bool = False) -> np.ndarray:
    if dark:
        bg = np.full((height, width, 3), (28, 22, 18), np.uint8)
        line = (48, 78, 140)
    else:
        bg = np.full((height, width, 3), (236, 232, 226), np.uint8)
        line = (210, 206, 198)
    for x in range(0, width, 48):
        cv2.line(bg, (x, 0), (x, height), line, 1)
    for y in range(0, height, 48):
        cv2.line(bg, (0, y), (width, y), line, 1)
    return bg


def composite_cutout(src: Path, dest: Path, background: str = "grid", behind_text: str = "") -> bool:
    """Place the person over a clean background. Returns False when segmentation is unavailable."""
    if not available():
        return False
    cap = cv2.VideoCapture(str(src))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1920)
    tmp = dest.with_suffix(".cut.mp4")
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    bg = grid_background(width, height, dark=background == "dark")
    wrote = False
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        mask = person_mask(frame)
        if mask is None:
            cap.release()
            writer.release()
            tmp.unlink(missing_ok=True)
            return False
        canvas = bg.copy()
        if behind_text:
            cv2.putText(canvas, behind_text[:18], (70, int(height * 0.28)), cv2.FONT_HERSHEY_SIMPLEX, 3.2, (40, 70, 160), 8, cv2.LINE_AA)
        alpha = mask[..., None]
        canvas = (frame.astype(np.float32) * alpha + canvas.astype(np.float32) * (1 - alpha)).astype(np.uint8)
        writer.write(canvas)
        wrote = True
    cap.release()
    writer.release()
    if not wrote:
        tmp.unlink(missing_ok=True)
        return False
    _remux(src, tmp, dest)
    tmp.unlink(missing_ok=True)
    return dest.is_file()


def swap_background(src: Path, dest: Path, at: float, shake: bool = True) -> bool:
    """On the drop, keep the person and replace the background, with a short impact shake."""
    if not available():
        return False
    cap = cv2.VideoCapture(str(src))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1920)
    tmp = dest.with_suffix(".swap.mp4")
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    bg = grid_background(width, height, dark=True)
    index = 0
    wrote = False
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = index / fps
        if t >= at:
            mask = person_mask(frame)
            if mask is None:
                cap.release()
                writer.release()
                tmp.unlink(missing_ok=True)
                return False
            alpha = mask[..., None]
            frame = (frame.astype(np.float32) * alpha + bg.astype(np.float32) * (1 - alpha)).astype(np.uint8)
            if shake and t - at < 0.28:
                decay = 1 - (t - at) / 0.28
                dx = int(10 * decay * np.sin(index * 1.7))
                dy = int(8 * decay * np.cos(index * 1.3))
                matrix = np.float32([[1, 0, dx], [0, 1, dy]])
                frame = cv2.warpAffine(frame, matrix, (width, height), borderMode=cv2.BORDER_REFLECT)
        writer.write(frame)
        wrote = True
        index += 1
    cap.release()
    writer.release()
    if not wrote:
        return False
    _remux(src, tmp, dest)
    tmp.unlink(missing_ok=True)
    return dest.is_file()


def _remux(src: Path, video: Path, dest: Path) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", str(video), "-i", str(src), "-map", "0:v", "-map", "1:a?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(dest)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-300:])
