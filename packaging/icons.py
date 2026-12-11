"""Render Windows .ico, macOS .iconset PNGs, and Linux .png icons from tray-mark.png."""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = REPO_ROOT / "jacked" / "data" / "icons" / "tray-mark.png"
_ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
_ICONSET_SPECS = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]


def _render_badge(src_png: Path, size: int) -> Image.Image:
    """Place the silhouette mark centered on a clean rounded-square badge."""
    bg = Image.new("RGBA", (size, size), (22, 27, 34, 255))
    mark = Image.open(src_png).convert("RGBA")
    pad = max(2, int(size * 0.14))
    inner = size - 2 * pad
    resized = mark.resize((inner, inner), Image.Resampling.LANCZOS)
    tinted = Image.new("RGBA", (inner, inner), (34, 197, 94, 255))
    bg.paste(tinted, (pad, pad), resized.getchannel("A"))
    return bg


def make_ico(src_png: Path, out_ico: Path) -> Path:
    """Write multi-resolution Windows ``.ico`` file."""
    out_ico.parent.mkdir(parents=True, exist_ok=True)
    master = _render_badge(src_png, 256)
    master.save(out_ico, format="ICO", sizes=_ICO_SIZES)
    return out_ico


def make_iconset(src_png: Path, out_dir: Path) -> Path:
    """Populate a macOS ``.iconset`` directory ready for ``iconutil -c icns``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, px in _ICONSET_SPECS:
        _render_badge(src_png, px).save(out_dir / name, format="PNG")
    return out_dir


def make_png(src_png: Path, out_png: Path, size: int = 256) -> Path:
    """Write a square PNG icon for Linux desktop entries."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    _render_badge(src_png, size).save(out_png, format="PNG")
    return out_png


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate Jacked platform icons")
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC)
    ap.add_argument("--ico", type=Path, default=None)
    ap.add_argument("--iconset", type=Path, default=None)
    ap.add_argument("--png", type=Path, default=None)
    args = ap.parse_args()
    if args.ico:
        make_ico(args.src, args.ico)
    if args.iconset:
        make_iconset(args.src, args.iconset)
    if args.png:
        make_png(args.src, args.png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
