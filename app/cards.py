"""Screenshot-to-card styler: rounded corners, shadow, optional window bar."""
from __future__ import annotations

from pathlib import Path


def style_card(src: Path, dest: Path, window_bar: bool = True, radius: int = 28) -> Path:
    from PIL import Image, ImageDraw, ImageFilter

    image = Image.open(src).convert("RGBA")
    image.thumbnail((860, 1100))
    w, h = image.size
    bar = 42 if window_bar else 0
    card = Image.new("RGBA", (w, h + bar), (255, 255, 255, 255))
    if window_bar:
        draw = ImageDraw.Draw(card)
        draw.rectangle((0, 0, w, bar), fill=(236, 236, 238, 255))
        for i, color in enumerate(((255, 95, 87), (255, 189, 46), (40, 200, 64))):
            x = 18 + i * 22
            draw.ellipse((x, 14, x + 14, 28), fill=color)
    card.paste(image, (0, bar))
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, card.size[0] - 1, card.size[1] - 1), radius=radius, fill=255)
    card.putalpha(mask)
    shadow = Image.new("RGBA", (card.size[0] + 36, card.size[1] + 36), (0, 0, 0, 0))
    blob = Image.new("RGBA", card.size, (0, 0, 0, 90))
    blob.putalpha(mask.point(lambda p: 90 if p else 0))
    shadow.paste(blob, (16, 18), blob)
    shadow = shadow.filter(ImageFilter.GaussianBlur(10))
    shadow.alpha_composite(card, (8, 6))
    dest.parent.mkdir(parents=True, exist_ok=True)
    shadow.save(dest)
    return dest
