"""Shared dark-glass palette, font loader, vector icons, and Win32 BGRA helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw, ImageFont

# Approved dark-glass palette (matches /show-me mockups and /panel HUD)
GLASS_BG = (14, 17, 23, 236)
SURFACE_BG = (22, 27, 36, 245)
SURFACE_ACTIVE_BG = (20, 42, 44, 242)
SURFACE_HOVER_BG = (32, 39, 52, 250)
BORDER = (38, 45, 58, 255)
BORDER_LIGHT = (56, 66, 84, 255)
BORDER_ACTIVE = (45, 212, 191, 140)
TEXT_PRIMARY = (241, 245, 249, 255)
TEXT_MUTED = (148, 163, 184, 255)
# 4.7:1 or more on every surface above (WCAG AA for the 10 px labels)
TEXT_DIM = (132, 146, 166, 255)
TEXT_UNKNOWN = (100, 116, 139, 255)  # the gray of a dot or bar with no reading

GREEN = (52, 211, 153, 255)
YELLOW = (251, 191, 36, 255)
RED = (248, 113, 113, 255)
VIOLET = (139, 92, 246, 255)
TEAL = (45, 212, 191, 255)
BLUE = (96, 165, 250, 255)
CYAN = (34, 211, 238, 255)

BAR_TRACK = (51, 65, 85, 230)
BAR_MARKER = (255, 255, 255, 220)

PROVIDER_COLORS = {
    "claude": VIOLET,
    "codex": BLUE,
    "grok": (226, 232, 240, 255),
    "antigravity": CYAN,
}

STATUS_COLORS = {
    "green": GREEN,
    "yellow": YELLOW,
    "red": RED,
}

_FONT_DIRS = (
    Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
    Path("/System/Library/Fonts"),
    Path("/usr/share/fonts/truetype"),
)
_UI_CANDIDATES = {
    "regular": ("segoeui.ttf", "SFNS.ttf", "DejaVuSans.ttf"),
    "semibold": ("seguisb.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf"),
    "bold": ("segoeuib.ttf", "seguisb.ttf", "DejaVuSans-Bold.ttf"),
    "mono": ("CascadiaMono.ttf", "consola.ttf", "DejaVuSansMono.ttf"),
}


@dataclass(frozen=True)
class HitRect:
    """Clickable logical-coordinate region mapped to an overlay action."""

    x: int
    y: int
    w: int
    h: int
    action: str
    payload: dict[str, Any] = field(default_factory=dict)

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h


def hit_test(rects: list[HitRect], px: int, py: int) -> Optional[HitRect]:
    """Return topmost ``HitRect`` containing *(px, py)*, or None."""
    for rect in reversed(rects):
        if rect.contains(px, py):
            return rect
    return None


@lru_cache(maxsize=64)
def load_font(size: int, weight: str = "regular") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load Segoe UI / Cascadia Mono with safe cross-platform fallback."""
    names = _UI_CANDIDATES.get(weight, _UI_CANDIDATES["regular"])
    px = max(8, int(size))
    for directory in _FONT_DIRS:
        if not directory.is_dir():
            continue
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                try:
                    return ImageFont.truetype(str(candidate), px)
                except OSError:
                    continue
    return ImageFont.load_default()


def composite_rounded_rect(
    base_img: Image.Image,
    bbox: tuple[int, int, int, int],
    radius: int,
    fill: tuple[int, int, int, int],
    outline: Optional[tuple[int, int, int, int]] = None,
    width: int = 1,
) -> None:
    """Alpha-composite a rounded rectangle onto *base_img* cleanly (no punch-through)."""
    layer = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle(bbox, radius=radius, fill=fill, outline=outline, width=width)
    base_img.alpha_composite(layer)


def status_color(color_key: Optional[str]) -> tuple[int, int, int, int]:
    """Map summary color key ('green'/'yellow'/'red') to RGBA."""
    return STATUS_COLORS.get(color_key or "green", GREEN)


def draw_icon(
    draw: ImageDraw.ImageDraw,
    name: str,
    box: tuple[int, int, int, int],
    color: tuple[int, int, int, int],
    stroke: int = 2,
) -> None:
    """Draw a crisp vector icon inside *box* (never relies on Unicode font glyphs)."""
    x0, y0, x1, y1 = box
    w = max(2, x1 - x0)
    h = max(2, y1 - y0)
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    if name == "dot":
        draw.ellipse([x0, y0, x1, y1], fill=color)
    elif name == "pause":
        bar_w = max(2, w // 4)
        gap = max(2, w // 5)
        draw.rounded_rectangle([cx - gap // 2 - bar_w, y0 + 1, cx - gap // 2, y1 - 1], radius=1, fill=color)
        draw.rounded_rectangle([cx + gap // 2, y0 + 1, cx + gap // 2 + bar_w, y1 - 1], radius=1, fill=color)
    elif name == "play":
        draw.polygon([(x0 + 2, y0 + 1), (x1 - 1, cy), (x0 + 2, y1 - 1)], fill=color)
    elif name == "close":
        draw.line([(x0 + 2, y0 + 2), (x1 - 2, y1 - 2)], fill=color, width=stroke)
        draw.line([(x1 - 2, y0 + 2), (x0 + 2, y1 - 2)], fill=color, width=stroke)
    elif name == "check":
        pts = [(x0 + 1, cy), (x0 + int(w * 0.4), y1 - 2), (x1 - 1, y0 + 2)]
        draw.line(pts, fill=color, width=stroke, joint="curve")
    elif name == "bolt":
        pts = [
            (cx + int(w * 0.1), y0),
            (x0 + 1, cy + 1),
            (cx, cy + 1),
            (cx - int(w * 0.1), y1),
            (x1 - 1, cy - 1),
            (cx, cy - 1),
        ]
        draw.polygon(pts, fill=color)
    elif name == "arrow":
        draw.line([(x0 + 2, y1 - 2), (x1 - 2, y0 + 2)], fill=color, width=stroke)
        draw.line([(cx, y0 + 2), (x1 - 2, y0 + 2), (x1 - 2, cy)], fill=color, width=stroke)
    elif name == "warn":
        draw.polygon([(cx, y0 + 1), (x1 - 1, y1 - 1), (x0 + 1, y1 - 1)], outline=color, width=stroke)
        draw.line([(cx, y0 + int(h * 0.35)), (cx, y1 - int(h * 0.32))], fill=color, width=stroke)
        draw.point((cx, y1 - max(2, stroke + 1)), fill=color)


def dim_image(img: Image.Image, factor: float) -> Image.Image:
    """Multiply the alpha channel of *img* by *factor* in (0.0, 1.0]."""
    if factor >= 0.999:
        return img
    out = img.copy()
    alpha = out.getchannel("A").point(lambda a: int(round(a * max(0.0, factor))))
    out.putalpha(alpha)
    return out


def rgba_to_premultiplied_bgra(img: Image.Image) -> bytes:
    """Convert RGBA Pillow image to Win32 ``UpdateLayeredWindow`` premultiplied BGRA.

    Pillow premultiplies in C ("RGBa"), byte for byte what a per-pixel Python
    loop gives at ~1/150 of the cost: a toast redraws every 80 ms on the
    tray's thread, beside the server's.
    """
    return img.convert("RGBA").convert("RGBa").tobytes("raw", "BGRa")


@lru_cache(maxsize=4096)
def _glyph_mask(font, ch: str) -> bytes:
    side = int(getattr(font, "size", 16)) * 2 + 8
    img = Image.new("L", (side, side), 0)
    ImageDraw.Draw(img).text((4, 4), ch, font=font, fill=255)
    return img.tobytes()


def can_draw(text: str, font) -> bool:
    """True when *font* has a glyph for every character of *text*.

    A face draws its .notdef box for a character it lacks, and Pillow has no
    fallback font: a CJK, Hangul or emoji account name would show as boxes.
    """
    notdef = _glyph_mask(font, "\U000f0000")  # private use: no face has it
    return all(ch.isspace() or _glyph_mask(font, ch) != notdef for ch in set(text))


def drawable_label(text: str, fallback: Optional[str], font) -> str:
    """*text* when *font* can draw it, else *fallback* (the email), else *text*.

    >>> font = load_font(24)
    >>> drawable_label("Work", "a@x.com", font)
    'Work'
    >>> drawable_label("\U000f0001\U000f0002", "a@x.com", font)
    'a@x.com'
    """
    if not text or can_draw(text, font) or not fallback:
        return text
    return fallback
