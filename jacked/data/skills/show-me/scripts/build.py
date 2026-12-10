"""Build one /show-me page from a manifest.

Usage: python -I build.py MANIFEST OUT_DIR [--target local] [--image-root DIR] [--agent NAME]

OUT_DIR must be a new or empty folder (one folder per round). The build
validates the manifest (manifest.py), lints every label, copies each image
into OUT_DIR/shots under a name it chooses, and writes OUT_DIR/index.html.
Manifest text goes into the page only as DATA, a JSON island with every "<"
escaped; the page's script draws it with created nodes.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse  # noqa: E402
import html  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from typing import Callable  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

from manifest import DEFAULT_OPTIONS, ManifestError, labels, lint, validate  # noqa: E402

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
SLOT_RE = re.compile(r"@@([A-Z]+)@@")
UI_RE = re.compile(r"/\*UI\*/(\{.*?\})/\*END-UI\*/", re.S)
AGENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,29}")
# The UI string that names each default option.
DEFAULT_LABELS = {"good": "optionGood", "change": "optionChange", "unsure": "optionUnsure"}
TARGETS = ("local",)


class BuildError(Exception):
    """A refusal that is not about one manifest field."""


@dataclass(frozen=True)
class Options:
    """How to build: the page's home, an extra image folder and the agent's name."""

    target: str = "local"
    image_root: Path | None = None
    agent: str = "Claude"


def script_json(data: object) -> str:
    """JSON that is inert inside a script element: every "<" is escaped.

    >>> script_json({"note": "</script><!--"})
    '{"note": "\\\\u003c/script>\\\\u003c!--"}'
    """
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def runs(text: str) -> list[list]:
    """Text split into [text, bold] runs on ** pairs; a lone ** stays text.

    >>> runs("**Why:** it fails")
    [['Why:', True], [' it fails', False]]
    >>> runs("a **b")
    [['a **b', False]]
    """
    parts = text.split("**")
    if len(parts) % 2 == 0:
        parts = parts[:-2] + [parts[-2] + "**" + parts[-1]]
    return [[part, i % 2 == 1] for i, part in enumerate(parts) if part]


def parse_body(text: str) -> list[dict]:
    """A body as blocks: {"p": runs} paragraphs and {"ul": [runs, ...]} lists.

    A line that starts with "- " is a bullet; a blank line ends a paragraph.

    >>> parse_body("**Why now:** it fails\\n- one\\n- two\\n\\nlast")
    [{'p': [['Why now:', True], [' it fails', False]]}, {'ul': [[['one', False]], [['two', False]]]}, {'p': [['last', False]]}]
    """
    blocks: list[dict] = []
    para: list[str] = []

    def end_para() -> None:
        if para:
            blocks.append({"p": runs("\n".join(para))})
            para.clear()

    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("- "):
            end_para()
            if not blocks or "ul" not in blocks[-1]:
                blocks.append({"ul": []})
            blocks[-1]["ul"].append(runs(line[2:]))
        elif line.strip():
            para.append(line)
        else:
            end_para()
    end_para()
    return blocks


def web_href(source: str) -> str | None:
    """The source as a link target when it is an http(s) URL, else None.

    >>> web_href("https://example.com/a?b=1")
    'https://example.com/a?b=1'
    >>> web_href("javascript:alert(1)") is None, web_href("notes.md") is None
    (True, True)
    """
    text = source.strip()
    if any(ord(c) < 32 for c in text):
        return None
    parts = urlsplit(text)
    return text if parts.scheme in ("http", "https") and parts.netloc else None


def read_ui(bridge: str, agent: str) -> dict[str, str]:
    """The UI object of bridge.js, with {agent} filled in."""
    found = UI_RE.findall(bridge)
    if len(found) != 1:
        raise BuildError("bridge.js must hold exactly one UI object between /*UI*/ and /*END-UI*/")
    return {key: value.replace("{agent}", agent) for key, value in json.loads(found[0]).items()}


def fill(template: str, slots: dict[str, str]) -> str:
    """The template with each @@SLOT@@ replaced, in one pass.

    Each slot must appear exactly once, and inserted text is never scanned
    again, so a manifest string that holds "@@DATA@@" stays text.

    >>> fill("a @@X@@ b @@Y@@", {"X": "@@Y@@", "Y": "2"})
    'a @@Y@@ b 2'
    """
    names = SLOT_RE.findall(template)
    if sorted(names) != sorted(slots):
        raise BuildError(f"the template slots {sorted(names)} do not match {sorted(slots)}")
    return SLOT_RE.sub(lambda m: slots[m.group(1)], template)


def _copy(src: Path, stem: str, shots: Path, used: set[str]) -> str:
    """Copy one image into shots under a build-chosen name; return its page path."""
    suffix = src.suffix.lower()
    name, n = f"{stem}{suffix}", 2
    while name in used:
        name, n = f"{stem}-{n}{suffix}", n + 1
    used.add(name)
    shutil.copyfile(src, shots / name)
    return f"shots/{name}"


def _options(item: dict, ui: dict[str, str]) -> list[dict]:
    """An item's options, with the template's words for the default ones."""
    if item["options"] is not None:
        return item["options"]
    return [{"value": v, "label": ui[DEFAULT_LABELS[v]], "image": None} for v in DEFAULT_OPTIONS]


def decide_items(m: dict, ui: dict[str, str], shots: Path) -> list[dict]:
    """The DATA rows of a decide page; copies each picture into shots."""
    used: set[str] = set()
    rows = []
    for item in m["items"]:
        pics = [_copy(p, f"{item['id']}-{n}", shots, used) for n, p in enumerate(item["images"], 1)]
        options = []
        for option in _options(item, ui):
            pic = None
            if option["image"] is not None:
                pics.append(_copy(option["image"], f"{item['id']}-{option['value']}", shots, used))
                pic = len(pics) - 1
            options.append({"value": option["value"], "label": option["label"], "pic": pic})
        rows.append({"id": item["id"], "title": item["title"], "body": parse_body(item["body"]),
                     "options": options, "recommend": item["recommend"], "why": item["why"],
                     "source": item["source"], "sourceHref": web_href(item["source"]), "pics": pics})
    return rows


def _item_html(item: dict, ui: dict[str, str]) -> str:
    """The static markup of one item: its answer fields, and empty boxes the script fills."""
    iid = html.escape(item["id"])
    rows = []
    for option in _options(item, ui):
        value = html.escape(option["value"])
        checked = " checked" if option["value"] == item["recommend"] else ""
        rows.append(f'<div class="option-row"><label class="option" for="choice-{iid}-{value}">'
                    f'<input type="radio" name="choice-{iid}" id="choice-{iid}-{value}" value="{value}"{checked}>'
                    f'<span class="option-text"></span></label></div>')
    return "\n".join([
        f'<fieldset class="item" id="item-{iid}">',
        '<legend class="item-title"></legend>',
        '<div class="item-body"></div>',
        '<div class="item-pics"></div>',
        '<div class="options">', *rows, '</div>',
        '<div class="item-meta"></div>',
        f'<label class="note-label" for="note-{iid}" data-ui="note"></label>',
        f'<textarea class="note" name="note-{iid}" id="note-{iid}" rows="2"></textarea>',
        '</fieldset>'])


def form_html(m: dict, ui: dict[str, str]) -> str:
    """Every answer field of a decide page, written into the HTML so it exists at load."""
    submit = html.escape(f"{m['key']}-r{m['round']}")
    return "\n".join([
        *(_item_html(item, ui) for item in m["items"]),
        '<section class="else">',
        '<label class="else-label" for="else" data-ui="else"></label>',
        '<textarea name="else" id="else" rows="3"></textarea>',
        '</section>',
        '<label for="sent-at" data-ui="sentAt" hidden></label>',
        '<textarea name="sent-at" id="sent-at" hidden></textarea>',
        '<div class="send-bar">',
        f'<button type="submit" name="show-me" value="{submit}" id="send" class="primary" data-ui="send"></button>',
        '<p id="send-status" class="status" role="status" aria-live="polite"></p>',
        '</div>'])


def _load(manifest_path: Path, options: Options) -> dict:
    """The validated manifest, or a refusal that names the field."""
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("manifest", f"cannot read {manifest_path.name}: {exc}") from None
    return validate(data, manifest_path.resolve().parent, options.image_root)


def _check(m: dict, ui: dict[str, str], options: Options, out_dir: Path) -> None:
    """Refuse a page the build must not write: a shape not built yet, banned words, a used folder."""
    if options.target not in TARGETS:
        raise BuildError(f"--target must be one of {', '.join(TARGETS)}")
    if m["shape"] != "decide":
        raise ManifestError("shape", "this build makes decide pages only so far")
    bad = lint([*labels(m), *ui.values()], m["allowWords"])
    if bad:
        raise ManifestError("labels", "use plain words, or add a real product name to allowWords: "
                            + "; ".join(repr(label) for label in bad))
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise BuildError(f"OUT_DIR must be a new or empty folder (one per round): {out_dir}")


def build(manifest_path: Path, out_dir: Path, options: Options = Options()) -> Path:
    """Validate, lint, copy the images and write OUT_DIR/index.html; return its path."""
    if not AGENT_RE.fullmatch(options.agent):
        raise BuildError("--agent must be 1 to 30 letters, digits, spaces, dots, - or _")
    m = _load(manifest_path, options)
    bridge = (TEMPLATES / "bridge.js").read_text(encoding="utf-8")
    ui = read_ui(bridge, options.agent)
    _check(m, ui, options, out_dir)
    shots = out_dir / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    data = {"shape": m["shape"], "key": m["key"], "round": m["round"], "title": m["title"],
            "intro": m["intro"], "decided": m["decided"], "ui": ui,
            "items": decide_items(m, ui, shots)}
    page = fill((TEMPLATES / "decide.html").read_text(encoding="utf-8"), {
        "HOME": options.target, "TITLE": html.escape(m["title"]),
        "CSS": (TEMPLATES / "common.css").read_text(encoding="utf-8"),
        "FORM": form_html(m, ui), "DATA": script_json(data),
        "BRIDGE": UI_RE.sub("DATA.ui", bridge, count=1)})
    target = out_dir / "index.html"
    target.write_text(page, encoding="utf-8", newline="\n")
    return target


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="build.py", description="Build one /show-me page from a manifest.")
    parser.add_argument("manifest", metavar="MANIFEST", type=Path, help="the manifest JSON file")
    parser.add_argument("out_dir", metavar="OUT_DIR", type=Path, help="a new or empty folder for this round")
    parser.add_argument("--target", default="local", choices=TARGETS, help="where the page lives (default local)")
    parser.add_argument("--image-root", metavar="DIR", type=Path, help="a second folder images may come from")
    parser.add_argument("--agent", metavar="NAME", default="Claude", help="the name on the Send button")
    return parser


def main(argv: list[str] | None = None, err: Callable[[str], object] | None = None) -> int:
    """The CLI: 0 with the page path printed, 2 with the refusal on stderr."""
    args = _parser().parse_args(argv)
    report = err or (lambda text: print(text, file=sys.stderr))
    try:
        page = build(args.manifest, args.out_dir, Options(args.target, args.image_root, args.agent))
    except (ManifestError, BuildError) as exc:
        report(f"show-me build refused: {exc}")
        return 2
    print(page)
    return 0


if __name__ == "__main__":
    sys.exit(main())
