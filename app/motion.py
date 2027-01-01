"""Easing curves and spring motion for zooms, overlays, and captions."""
from __future__ import annotations

import math


def _clamp01(t: float) -> float:
    return 0.0 if t <= 0 else 1.0 if t >= 1 else float(t)


def linear(t: float) -> float:
    return _clamp01(t)


def ease_out_cubic(t: float) -> float:
    t = _clamp01(t)
    return 1 - (1 - t) ** 3


def ease_in_out_quint(t: float) -> float:
    t = _clamp01(t)
    if t < 0.5:
        return 16 * t ** 5
    return 1 - ((-2 * t + 2) ** 5) / 2


def ease_out_expo(t: float) -> float:
    t = _clamp01(t)
    return 1.0 if t >= 1 else 1 - 2 ** (-10 * t)


def ease_out_back(t: float, overshoot: float = 1.4) -> float:
    """Overshoot ease. At t=1 the value is 1; the peak sits above 1."""
    t = _clamp01(t)
    c1 = overshoot
    c3 = c1 + 1
    return 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2


EASINGS = {
    "linear": linear,
    "easeOutCubic": ease_out_cubic,
    "easeInOutQuint": ease_in_out_quint,
    "easeOutExpo": ease_out_expo,
    "easeOutBack": ease_out_back,
}


def ease(name: str, t: float) -> float:
    return EASINGS.get(name, ease_out_cubic)(t)


def spring(t: float, tension: float = 180.0, damping: float = 16.0, mass: float = 1.0) -> float:
    """Damped spring from 0 to 1. tension/damping set speed and overshoot."""
    if t <= 0:
        return 0.0
    omega = math.sqrt(max(tension, 1.0) / max(mass, 0.05))
    zeta = damping / (2 * math.sqrt(max(tension, 1.0) * max(mass, 0.05)))
    if zeta < 1:
        wd = omega * math.sqrt(1 - zeta * zeta)
        env = math.exp(-zeta * omega * t)
        return 1 - env * (math.cos(wd * t) + (zeta * omega / wd) * math.sin(wd * t))
    env = math.exp(-omega * t)
    return 1 - env * (1 + omega * t)


def spring_scale(local_t: float, start: float = 0.8, peak_hold: float = 1.0,
                 tension: float = 220.0, damping: float = 14.0) -> float:
    """Pop from `start` toward `peak_hold`, with a short overshoot."""
    amount = spring(local_t, tension=tension, damping=damping)
    return start + (peak_hold - start) * amount


def cubic_bezier(t: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """CSS-style cubic Bezier easing. x1/x2 are control-point x values."""
    t = _clamp01(t)
    # Solve x(u) = t with a few Newton steps, then return y(u).
    u = t
    for _ in range(6):
        x = 3 * (1 - u) ** 2 * u * x1 + 3 * (1 - u) * u ** 2 * x2 + u ** 3
        dx = 3 * (1 - u) ** 2 * x1 + 6 * (1 - u) * u * (x2 - x1) + 3 * u ** 2 * (1 - x2)
        if abs(dx) < 1e-6:
            break
        u = _clamp01(u - (x - t) / dx)
    return 3 * (1 - u) ** 2 * u * y1 + 3 * (1 - u) * u ** 2 * y2 + u ** 3


def keyframe(t: float, start: float, end: float, duration: float, easing: str = "easeOutCubic") -> float:
    if duration <= 0:
        return end
    return start + (end - start) * ease(easing, t / duration)


def zoom_curve(t: float, punches: list[dict], base: float = 1.0, style: str = "spring") -> float:
    """Zoom at time t. Each punch is {t, zoom, duration}."""
    z = base
    for punch in punches:
        at = float(punch.get("t") or 0)
        target = float(punch.get("zoom") or 1.08)
        dur = max(0.12, float(punch.get("duration") or 0.32))
        local = t - at
        if local < 0:
            continue
        if style == "linear":
            amount = min(1.0, local / dur)
        elif style == "ease":
            amount = ease_out_cubic(local / dur)
        else:
            amount = spring(local, tension=200, damping=15)
        z = max(z, 1.0 + (target - 1.0) * amount)
    return z
