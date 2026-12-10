"""What a page needs for its home: the PasserJack bundle and the render check.

``build.py`` calls these. A PasserJack page drops the local Send block,
declares itself a form, stays under 95 KB and comes with publish.json: the
card's title, its plain body and the upload parts list, drawn only from
files inside OUT_DIR. The render check runs the page's script in node
before anything is written; node is found on PATH by hand (binpath.py), never
in the current folder.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402

from binpath import find_on_path  # noqa: E402
from manifest import IMAGE_KINDS, IMAGE_MIME  # noqa: E402

MAX_PAGE_BYTES = 95 * 1024
MAX_PARTS = 64
FORM_META = '<meta name="passerjack-form" content="yes">'
LOCAL_SEND_RE = re.compile(r"[ \t]*/\*LOCAL-SEND\*/.*?/\*END-LOCAL-SEND\*/\n?", re.S)
PART_TYPES = {".html": "text/html", **{ext: IMAGE_MIME[kind] for ext, kind in IMAGE_KINDS.items()}}
NODE = "node.exe" if os.name == "nt" else "node"
CHECKER = Path(__file__).resolve().parent / "render_check.js"


class BundleError(Exception):
    """A page that cannot go to its home as built."""


def drop_local_send(bridge: str) -> str:
    """The bridge without its one local Send block (the only fetch).

    >>> drop_local_send("a\\n  /*LOCAL-SEND*/ fetch() /*END-LOCAL-SEND*/\\nb")
    'a\\nb'
    """
    if len(LOCAL_SEND_RE.findall(bridge)) != 1:
        raise BundleError("bridge.js must hold exactly one /*LOCAL-SEND*/ block")
    return LOCAL_SEND_RE.sub("", bridge)


def check_size(page: str, parts: int) -> None:
    """Refuse a PasserJack page over 95 KB, or more parts than one upload script takes.

    >>> check_size("x" * 10, 2)
    >>> check_size("x" * (95 * 1024 + 1), 2)
    Traceback (most recent call last):
    ...
    bundle.BundleError: the page is 95.0 KB and PasserJack takes 95 KB at most: shorten the bodies or split the round
    """
    size = len(page.encode("utf-8"))
    if size > MAX_PAGE_BYTES:
        raise BundleError(f"the page is {size / 1024:.1f} KB and PasserJack takes 95 KB at most: "
                          "shorten the bodies or split the round")
    if parts > MAX_PARTS:
        raise BundleError(f"the page has {parts} files and one upload takes {MAX_PARTS} at most: split the round")


def publish_record(m: dict, agent: str, out_dir: Path, names: list[str]) -> dict:
    """publish.json: the card title, a plain body and the parts, each a file inside OUT_DIR."""
    root = out_dir.resolve()
    parts = []
    for name in names:
        path = out_dir / name
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            raise BundleError(f"{name} is not a file inside {out_dir}")
        parts.append({"partName": name, "contentType": PART_TYPES[path.suffix.lower()],
                      "sizeBytes": path.stat().st_size})
    words = [m["intro"].strip()] if m["intro"].strip() else []
    words.append(f"Answer on the page, then press Send to {agent}.")
    return {"title": f"{m['title']}, round {m['round']}", "body": " ".join(words), "parts": parts}


def render_check(page: str) -> str:
    """Run the page's script in node; a throw refuses the build. Says what happened."""
    node = find_on_path(NODE, os.environ.get("PATH", ""), executable=True)
    if node is None:
        return "render check skipped: node is not on PATH"
    try:
        proc = subprocess.run([str(node), str(CHECKER), "-"], input=page, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BundleError(f"the render check could not run: {exc}") from None
    if proc.returncode != 0:
        why = (proc.stderr.strip() or proc.stdout.strip() or "no message")[:600]
        raise BundleError(f"the page's script fails the render check: {why}")
    return "render check passed"
