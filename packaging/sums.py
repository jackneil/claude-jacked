"""Canonical SHA256SUMS.txt writer for native release assets."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

ALL_RELEASE_ASSETS = (
    "Jacked-Setup.exe",
    "Jacked-windows-x64.zip",
    "Jacked-macos-arm64.dmg",
    "jacked-linux-x64.tar.gz",
    "jacked-linux-arm64.tar.gz",
    "install.sh",
)

PLATFORM_ASSETS = {
    "windows-x64": ("Jacked-Setup.exe", "Jacked-windows-x64.zip"),
    "macos-arm64": ("Jacked-macos-arm64.dmg",),
    "linux-x64": ("jacked-linux-x64.tar.gz", "install.sh"),
    "linux-arm64": ("jacked-linux-arm64.tar.gz", "install.sh"),
}

SUMS_FILENAME = "SHA256SUMS.txt"


def sha256_file(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of *path*."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(131_072):
            h.update(chunk)
    return h.hexdigest()


def write_sums(folder: Path, *, platform_tag: str | None = None) -> Path:
    """Write ``SHA256SUMS.txt`` inside *folder*; refuse missing or unexpected assets."""
    expected = (
        tuple(sorted(PLATFORM_ASSETS[platform_tag]))
        if platform_tag is not None
        else tuple(sorted(ALL_RELEASE_ASSETS))
    )
    out_path = folder / SUMS_FILENAME
    if out_path.exists():
        raise FileExistsError(f"{out_path} already exists; refusing to overwrite")

    actual_files = sorted(p.name for p in folder.iterdir() if p.is_file())
    missing = [name for name in expected if name not in actual_files]
    if missing:
        raise FileNotFoundError(f"missing release asset(s): {', '.join(missing)}")
    extra = [name for name in actual_files if name not in expected]
    if extra:
        raise ValueError(f"unexpected file(s) in release folder: {', '.join(extra)}")

    lines = [f"{sha256_file(folder / name)}  {name}" for name in expected]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description="Write canonical SHA256SUMS.txt")
    ap.add_argument("folder", type=Path)
    ap.add_argument("--platform", choices=sorted(PLATFORM_ASSETS), default=None)
    args = ap.parse_args()
    write_sums(args.folder, platform_tag=args.platform)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
