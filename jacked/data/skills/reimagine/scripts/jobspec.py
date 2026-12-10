"""The /reimagine job file: its checks, the render prompts and the compare manifest.

A job file is JSON. Image paths resolve under the job file's folder (or
``--image-root``) and follow the /show-me image rules::

    {
      "title": "Settings redesign",              # the compare page's title
      "key": "settings-redesign",                # a-z, 0-9 and -, up to 41
      "private": false,                          # REQUIRED; true never leaves this machine
      "context": "A web app teams use to ...",   # optional: the product, in a line or two
      "screens": [                               # 1 or more
        {"id": "settings", "label": "Settings", "note": "What the screen is for",
         "image": "shots/settings-desktop.png"}
      ],
      "directions": [                            # 1 to 3
        {"key": "a", "label": "Direction A", "hint": "denser",
         "prompt": "What this direction tries"}
      ],
      "fence": false,                            # true: layout only, keep the pane layout
      "params": {"resolution": "2k", "thinking_level": "high",
                 "output_format": "png", "aspect_ratio": "auto"},
      "allowWords": []                           # lint exemptions for real product names
    }

Each screen gets one render per direction. The job is checked by building
the compare manifest it will become (each render stood in by its screenshot)
and running /show-me's ``manifest.validate`` and ``manifest.lint`` on it.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import json  # noqa: E402
import re  # noqa: E402

import manifest  # noqa: E402
from manifest import ManifestError  # noqa: E402

MODEL = "nano_banana_3"
MAX_DIRECTIONS = 3
MAX_TEXT = 1500
ASPECTS = ("auto", "1:1", "3:2", "2:3", "4:3", "3:4", "4:5", "5:4", "9:16", "16:9", "21:9")
#: The only CLI params a job may set, with their allowed values.
PARAMS = {"resolution": ("1k", "2k", "4k"), "thinking_level": ("minimal", "medium", "high"),
          "output_format": ("png", "jpg", "webp"), "aspect_ratio": ASPECTS}
DEFAULT_PARAMS = {"resolution": "2k", "thinking_level": "high", "output_format": "png",
                  "aspect_ratio": "auto"}
INTRO = ("Each screen shows today beside the rendered directions. A render is a mockup, "
         "not a spec: the list beside it says what it made up.")
FREE = ("Reimagine this screen from scratch, the way a top product design team would. The "
        "screenshot shows the information and the actions its users need: keep all of that "
        "information, the same data values and the same workflow, but you are free to rethink "
        "the layout, the grouping, the hierarchy, the navigation and which things are primary "
        "or secondary. Make the next action obvious and the screen easy to read at a glance.")
FENCE = ("Redesign this screen at the same size. Keep every piece of information, every control, "
         "the same data, the same workflow and the same pane layout. Change only the visual "
         "treatment: type hierarchy, alignment, spacing, grouping inside each pane and color.")
STYLE = ("Do not add features, tabs, buttons, data or text that the screenshot does not show. "
         "No gradients, no glow, no colored bars on the left edge of rows, boxes or cards, no "
         "emoji, no decorative illustration. Every word crisp and legible. A flat, "
         "pixel-precise UI screenshot, not a device mockup.")
_AFTER_FIELD = re.compile(r"^screens\[\d+\]\.afters\[(\d+)\]")
_SRC_FIELD = re.compile(r"^screens\[(\d+)\]\.afters\[\d+\]\.src$")


def job_field(field: str) -> str:
    """The job-file name of a field the compare-manifest check named.

    >>> job_field("screens[1].before")
    'screens[1].image'
    >>> job_field("screens[0].afters[2].key")
    'directions[2].key'
    >>> job_field("screens[3].afters[0].src")
    'screens[3].image'
    >>> job_field("title")
    'title'

    While a job is checked, each render is stood in by its screenshot, so a
    refused ``src`` is the screen's image.
    """
    src = _SRC_FIELD.match(field)
    if src:
        return f"screens[{src.group(1)}].image"
    if field.endswith(".before"):
        return field[: -len(".before")] + ".image"
    return _AFTER_FIELD.sub(r"directions[\1]", field)


def render_name(screen_id: str, direction_key: str) -> str:
    """The jobs-file name of one render; ``.`` is outside the id pattern, so names never clash.

    >>> render_name("settings", "a")
    'settings.a'
    """
    return f"{screen_id}.{direction_key}"


def _entries(value: object, field: str, most: int | None = None) -> list[dict]:
    """A non-empty list of objects, at most ``most`` long."""
    if not isinstance(value, list) or not value or not all(isinstance(v, dict) for v in value):
        raise ManifestError(field, "must be a non-empty list of objects")
    if most is not None and len(value) > most:
        raise ManifestError(field, f"use 1 to {most}")
    return value


def _prose(value: object, field: str, *, required: bool = False) -> str:
    """A text field that goes into the prompt."""
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ManifestError(field, "must be non-empty text" if required else "must be text")
    if len(value) > MAX_TEXT:
        raise ManifestError(field, f"keep it under {MAX_TEXT} characters")
    return value.strip()


def _params(raw: object) -> dict:
    """The CLI params: the defaults, then the job's, from the allowlist only."""
    if raw is None:
        return dict(DEFAULT_PARAMS)
    if not isinstance(raw, dict):
        raise ManifestError("params", "must be an object")
    out = dict(DEFAULT_PARAMS)
    for name, value in raw.items():
        if name not in PARAMS:
            raise ManifestError(f"params.{name}", f"only {', '.join(PARAMS)} can be set")
        if value not in PARAMS[name]:
            raise ManifestError(f"params.{name}", f"use one of {', '.join(PARAMS[name])}")
        out[name] = value
    return out


def compare_manifest(job: dict, afters: dict[str, str] | None = None, round_: int = 1) -> dict:
    """The /show-me compare manifest of a job.

    ``afters`` maps each render name to its image path; without it, each
    render is stood in by its screenshot, so the job can be checked before
    anything is rendered.
    """
    screens = []
    for screen in job["screens"]:
        image = str(screen.get("image"))
        screens.append({
            "id": screen.get("id"), "label": screen.get("label"), "note": screen.get("note"),
            "before": screen.get("image"), "flags": [],
            "afters": [{"key": d.get("key"), "label": d.get("label"), "hint": d.get("hint"),
                        "src": (afters or {}).get(render_name(str(screen.get("id")), str(d.get("key"))),
                                                  image)}
                       for d in job["directions"]]})
    return {"shape": "compare", "private": job.get("private"), "title": job.get("title"),
            "key": job.get("key"), "round": round_, "intro": INTRO,
            "allowWords": job.get("allowWords"), "screens": screens}


def check_job(data: object, base: Path, image_root: Path | None = None) -> dict:
    """The checked job, with each screen's image as a resolved ``Path``."""
    if not isinstance(data, dict):
        raise ManifestError("job", "must be a JSON object")
    screens = _entries(data.get("screens"), "screens")
    directions = _entries(data.get("directions"), "directions", MAX_DIRECTIONS)
    if not isinstance(data.get("fence", False), bool):
        raise ManifestError("fence", "must be true or false")
    draft = {**data, "screens": screens, "directions": directions}
    try:
        checked = manifest.validate(compare_manifest(draft), base, image_root)
    except ManifestError as error:
        raise ManifestError(job_field(error.field), str(error).split(": ", 1)[-1]) from None
    hits = manifest.lint(manifest.labels(checked), checked["allowWords"])
    if hits:
        raise ManifestError("labels", "a label uses a banned word: " + "; ".join(hits))
    return {"title": checked["title"], "key": checked["key"], "private": checked["private"],
            "context": _prose(data.get("context"), "context"), "fence": data.get("fence", False),
            "params": _params(data.get("params")), "allowWords": checked["allowWords"],
            "screens": [{"id": s["id"], "label": s["label"],
                         "note": _prose(raw.get("note"), f"screens[{i}].note"), "image": s["before"]}
                        for i, (s, raw) in enumerate(zip(checked["screens"], screens))],
            "directions": [{"key": d["key"], "label": d["label"], "hint": d["hint"],
                            "prompt": _prose(raw.get("prompt"), f"directions[{i}].prompt", required=True)}
                           for i, (d, raw) in enumerate(zip(checked["screens"][0]["afters"], directions))]}


def load_job(path: Path, image_root: Path | None = None) -> dict:
    """Read and check a job file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ManifestError("job", f"cannot read {Path(path).name}: {error}") from None
    return check_job(data, Path(path).resolve().parent, image_root)


def prompt(job: dict, screen: dict, direction: dict) -> str:
    """The prompt of one render: free by default, layout only when the job is fenced."""
    parts = [FENCE if job["fence"] else FREE]
    if job["context"]:
        parts.append(f"The product: {job['context']}")
    if screen["note"]:
        parts.append(f"This screen: {screen['note']}")
    parts += [f"This direction: {direction['prompt']}", STYLE]
    return " ".join(parts)


def render_args(job: dict, screen: dict, direction: dict) -> list[str]:
    """The CLI arguments after ``generate cost`` or ``generate create`` for one render."""
    args = [MODEL, "--prompt", prompt(job, screen, direction),
            "--image-references", str(screen["image"])]
    for name in sorted(job["params"]):
        args += [f"--{name}", job["params"][name]]
    return args
