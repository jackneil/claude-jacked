"""The /show-me manifest: validation, image rules and the plain-word lint.

``build.py`` imports this, and so does /reimagine. The public names are
frozen: ``ManifestError``, ``validate``, ``labels``, ``lint``, ``BANNED``,
``sniff``, ``MAX_IMAGE_BYTES``, ``IMAGE_KINDS`` and ``IMAGE_MIME``. Every
refusal names the field to fix, as a path such as ``items[0].images[1]``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import re  # noqa: E402
from typing import Iterable  # noqa: E402

SHAPES = ("compare", "decide")
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
RESERVED = frozenset({"__proto__", "constructor", "prototype"})
AFTER_RESERVED = RESERVED | {"today"}
DEFAULT_OPTIONS = ("good", "change", "unsure")
MAX_IMAGE_BYTES = 15 * 1024 * 1024
# The kind each allowed extension must hold, as its magic bytes say.
IMAGE_KINDS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".gif": "GIF"}
# The content type each kind is served and uploaded as.
IMAGE_MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
# Two leading slashes of either kind: a network share (\\host\share) or a device path (\\?\, \\.\).
REMOTE_RE = re.compile(r"[\\/]{2}")
EM_DASH = chr(0x2014)

#: Words a label may not use (whole words, any case, plural too).
BANNED: tuple[str, ...] = ("card", "verdict", "round-trip", "typed", "narrowed")
#: Words a label may not be on its own.
BANNED_ALONE: tuple[str, ...] = ("left", "right")
_BANNED_RE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in BANNED) + r")s?\b", re.I)


class ManifestError(ValueError):
    """A manifest the build refuses; ``field`` names what to fix."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field


def sniff(head: bytes) -> str | None:
    """The image kind that the first bytes of a file show, or None.

    >>> sniff(b"\\x89PNG\\r\\n\\x1a\\n....")
    'PNG'
    >>> sniff(b"RIFF\\x00\\x00\\x00\\x00WEBPVP8 ")
    'WEBP'
    >>> sniff(b"<svg xmlns=") is None
    True
    """
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    return None


def _image(raw: object, field: str, roots: list[Path]) -> Path:
    """The resolved path of one image, after every AC1 image rule."""
    if not isinstance(raw, str) or not raw.strip():
        raise ManifestError(field, "must be an image path")
    if REMOTE_RE.match(raw.lstrip()):
        raise ManifestError(field, "a network or device path is not allowed: copy the image into the manifest folder")
    candidate = Path(raw) if Path(raw).is_absolute() else roots[0] / raw
    try:
        path = candidate.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise ManifestError(field, f"missing image: {raw}") from None
    if not any(path.is_relative_to(root) for root in roots):
        raise ManifestError(field, "the image is outside the manifest folder and --image-root")
    if not path.is_file():
        raise ManifestError(field, f"missing image: {raw}")
    suffix = path.suffix.lower()
    if suffix in (".svg", ".svgz"):
        raise ManifestError(field, "SVG is not allowed: send a PNG, JPEG, WEBP or GIF")
    kind = IMAGE_KINDS.get(suffix)
    if kind is None:
        raise ManifestError(field, "the extension must be .png, .jpg, .jpeg, .webp or .gif")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ManifestError(field, "the image is over 15 MB")
    with path.open("rb") as handle:
        if sniff(handle.read(16)) != kind:
            raise ManifestError(field, f"the file is not a {kind} image")
    return path


def _text(value: object, field: str, *, default: str | None = None) -> str:
    """A string field; ``default`` (when given) stands in for a missing one.

    A lone surrogate (JSON "\\ud800") cannot be written as UTF-8, so it is refused here.

    >>> _text("\\ud800", "title")
    Traceback (most recent call last):
    ...
    manifest.ManifestError: title: holds a broken character (a lone surrogate): retype the text
    """
    if value is None and default is not None:
        return default
    if not isinstance(value, str) or (default is None and not value.strip()):
        raise ManifestError(field, "must be text" if default is not None else "must be non-empty text")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ManifestError(field, "holds a broken character (a lone surrogate): retype the text") from None
    return value


def _texts(value: object, field: str) -> list[str]:
    """An optional list of strings."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ManifestError(field, "must be a list of text")
    return [_text(v, f"{field}[{i}]") for i, v in enumerate(value)]


def _slug(value: object, field: str, seen: set[str], reserved: frozenset = RESERVED) -> str:
    """An id or key: the id pattern, not reserved, not seen before."""
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ManifestError(field, "use 1 to 41 of a-z, 0-9 and -, starting with a letter or digit")
    if value in reserved:
        raise ManifestError(field, f"{value} is a reserved name")
    if value in seen:
        raise ManifestError(field, f"{value} is used twice")
    seen.add(value)
    return value


def _list(value: object, field: str) -> list:
    """A non-empty list."""
    if not isinstance(value, list) or not value:
        raise ManifestError(field, "must be a non-empty list")
    return value


def _entry(value: object, field: str) -> dict:
    """One object of a list."""
    if not isinstance(value, dict):
        raise ManifestError(field, "must be an object")
    return value


def _options(raw: object, field: str, roots: list[Path]) -> list[dict] | None:
    """An item's own options, or None for the default Good / Change / Not sure."""
    if raw is None:
        return None
    seen: set[str] = set()
    out = []
    for i, entry in enumerate(_list(raw, field)):
        entry = _entry(entry, f"{field}[{i}]")
        image = entry.get("image")
        out.append({"value": _slug(entry.get("value"), f"{field}[{i}].value", seen),
                    "label": _text(entry.get("label"), f"{field}[{i}].label"),
                    "image": None if image is None else _image(image, f"{field}[{i}].image", roots)})
    return out


def _item(raw: object, field: str, seen: set[str], roots: list[Path]) -> dict:
    """One decide item."""
    raw = _entry(raw, field)
    options = _options(raw.get("options"), f"{field}.options", roots)
    values = [o["value"] for o in options] if options else list(DEFAULT_OPTIONS)
    recommend = raw.get("recommend")
    if recommend is not None and recommend not in values:
        raise ManifestError(f"{field}.recommend", "must be one of the item's option values")
    images = raw.get("images") or []
    if not isinstance(images, list):
        raise ManifestError(f"{field}.images", "must be a list of image paths")
    return {"id": _slug(raw.get("id"), f"{field}.id", seen),
            "title": _text(raw.get("title"), f"{field}.title"),
            "body": _text(raw.get("body"), f"{field}.body", default=""),
            "options": options, "recommend": recommend,
            "why": _text(raw.get("why"), f"{field}.why", default=""),
            "source": _text(raw.get("source"), f"{field}.source", default=""),
            "images": [_image(p, f"{field}.images[{i}]", roots) for i, p in enumerate(images)]}


def _screen(raw: object, field: str, seen: set[str], roots: list[Path]) -> dict:
    """One compare screen with its afters."""
    raw = _entry(raw, field)
    keys: set[str] = set()
    afters = []
    for i, after in enumerate(_list(raw.get("afters"), f"{field}.afters")):
        where = f"{field}.afters[{i}]"
        after = _entry(after, where)
        afters.append({"key": _slug(after.get("key"), f"{where}.key", keys, AFTER_RESERVED),
                       "label": _text(after.get("label"), f"{where}.label"),
                       "hint": _text(after.get("hint"), f"{where}.hint", default=""),
                       "src": _image(after.get("src"), f"{where}.src", roots)})
    return {"id": _slug(raw.get("id"), f"{field}.id", seen),
            "label": _text(raw.get("label"), f"{field}.label"),
            "note": _text(raw.get("note"), f"{field}.note", default=""),
            "before": _image(raw.get("before"), f"{field}.before", roots),
            "afters": afters, "flags": _texts(raw.get("flags"), f"{field}.flags")}


def _round(value: object) -> int:
    """The round number: a whole number from 1, default 1."""
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 9999:
        raise ManifestError("round", "must be a whole number from 1 to 9999")
    return value


def validate(data: dict, base: Path, image_root: Path | None = None) -> dict:
    """The normalized manifest, with each image as a resolved ``Path``.

    ``base`` is the manifest's folder; images must resolve (symlinks and
    junctions followed) under it or under ``image_root``.
    """
    if not isinstance(data, dict):
        raise ManifestError("manifest", "must be a JSON object")
    shape = data.get("shape")
    if shape not in SHAPES:
        raise ManifestError("shape", "must be compare or decide")
    if not isinstance(data.get("private"), bool):
        raise ManifestError("private", "is required: true keeps the page on this machine, false lets it leave")
    roots = [Path(base).resolve()] + ([Path(image_root).resolve()] if image_root is not None else [])
    out = {"shape": shape, "private": data["private"], "title": _text(data.get("title"), "title"),
           "round": _round(data.get("round")), "key": _slug(data.get("key"), "key", set()),
           "intro": _text(data.get("intro"), "intro", default=""),
           "decided": _texts(data.get("decided"), "decided"),
           "allowWords": _texts(data.get("allowWords"), "allowWords")}
    seen: set[str] = set()
    if shape == "decide":
        rows = _list(data.get("items"), "items")
        out["items"] = [_item(r, f"items[{i}]", seen, roots) for i, r in enumerate(rows)]
    else:
        rows = _list(data.get("screens"), "screens")
        out["screens"] = [_screen(r, f"screens[{i}]", seen, roots) for i, r in enumerate(rows)]
    return out


def labels(manifest: dict) -> list[str]:
    """The label strings of a validated manifest: the words on headings and buttons.

    Bodies, notes, why, source, hints, flags, intro and decided are prose and
    are not listed.
    """
    out = [manifest["title"]]
    for item in manifest.get("items", []):
        out.append(item["title"])
        out.extend(option["label"] for option in item["options"] or [])
    for screen in manifest.get("screens", []):
        out.append(screen["label"])
        out.extend(after["label"] for after in screen["afters"])
    return out


def lint(labels: Iterable[str], allow_words: Iterable[str] = ()) -> list[str]:
    """The labels that use a banned word, in order, each once.

    >>> lint(["Pick a card", "Left", "Left sidebar", "Cardinal", "Cards"], allow_words=["cards"])
    ['Pick a card', 'Left']
    >>> lint(["A " + EM_DASH + " B"])
    ['A — B']
    """
    allowed = {w.lower() for w in allow_words}
    found: list[str] = []
    for label in labels:
        words = [m.group(0).lower() for m in _BANNED_RE.finditer(label)]
        alone = label.strip().strip(".:!?").lower()
        bad = (any(w not in allowed for w in words) or EM_DASH in label
               or (alone in BANNED_ALONE and alone not in allowed))
        if bad and label not in found:
            found.append(label)
    return found
