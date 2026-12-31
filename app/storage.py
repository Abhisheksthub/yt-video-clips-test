"""Disk usage and path-safe deletion confined to the data directory."""
from __future__ import annotations

import shutil
from pathlib import Path

from .config import settings


def data_root() -> Path:
    return settings.data_dir.resolve()


def confined(path: Path) -> Path:
    root = data_root()
    resolved = path.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError("Refusing to touch a path outside the data directory.")
    return resolved


def folder_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    if path.is_file():
        return path.stat().st_size
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def usage() -> dict:
    root = data_root()
    parts = {}
    for name in ("jobs", "saved", "ugc", "campaigns"):
        parts[name] = folder_size(root / name)
    total = folder_size(root)
    return {"bytes": total, "label": human(total), "parts": {k: human(v) for k, v in parts.items()}}


def human(n: int) -> str:
    size = float(max(0, n))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def remove_file(path: Path) -> int:
    target = confined(path)
    if not target.is_file():
        return 0
    size = target.stat().st_size
    target.unlink()
    return size


def remove_tree(path: Path) -> int:
    target = confined(path)
    size = folder_size(target)
    if target.is_dir():
        shutil.rmtree(target)
    elif target.is_file():
        target.unlink()
    return size
