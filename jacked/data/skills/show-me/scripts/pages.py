"""The two page shapes: the DATA rows each page draws and the answer fields it holds.

``build.py`` calls these. Every answer field is written into the HTML here, so
it exists when the document loads; the page's script only fills in words and
pictures. Images are not copied here: ``Shots`` names each copy, and the build
copies them once every check has passed.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import html  # noqa: E402
import shutil  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

from manifest import DEFAULT_OPTIONS  # noqa: E402

# The UI string that names each default option.
DEFAULT_LABELS = {"good": "optionGood", "change": "optionChange", "unsure": "optionUnsure"}
# A compare screen's four choices, with the UI string that names each.
COMPARE_CHOICES = (("ship", "choiceShip"), ("ship-fix", "choiceShipFix"),
                   ("keep", "choiceKeep"), ("unsure", "choiceUnsure"))


class Shots:
    """The images a page shows: a build-chosen name for each, copied later."""

    def __init__(self) -> None:
        self.copies: list[tuple[Path, str]] = []
        self._used: set[str] = set()

    def add(self, src: Path, stem: str) -> str:
        """Name one copy and return its page path.

        >>> shots = Shots()
        >>> shots.add(Path("a/x.PNG"), "item-1"), shots.add(Path("b/y.png"), "item-1")
        ('shots/item-1.png', 'shots/item-1-2.png')
        """
        suffix = src.suffix.lower()
        name, n = f"{stem}{suffix}", 2
        while name in self._used:
            name, n = f"{stem}-{n}{suffix}", n + 1
        self._used.add(name)
        self.copies.append((src, name))
        return f"shots/{name}"

    def write(self, out_dir: Path) -> None:
        """Copy every named image into OUT_DIR/shots."""
        folder = out_dir / "shots"
        folder.mkdir(parents=True, exist_ok=True)
        for src, name in self.copies:
            shutil.copyfile(src, folder / name)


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


def _options(item: dict, ui: dict[str, str]) -> list[dict]:
    """An item's options, with the template's words for the default ones."""
    if item["options"] is not None:
        return item["options"]
    return [{"value": v, "label": ui[DEFAULT_LABELS[v]], "image": None} for v in DEFAULT_OPTIONS]


def decide_items(m: dict, ui: dict[str, str], shots: Shots) -> list[dict]:
    """The DATA rows of a decide page; names a copy of each picture."""
    rows = []
    for item in m["items"]:
        pics = [shots.add(p, f"{item['id']}-{n}") for n, p in enumerate(item["images"], 1)]
        options = []
        for option in _options(item, ui):
            pic = None
            if option["image"] is not None:
                pics.append(shots.add(option["image"], f"{item['id']}-{option['value']}"))
                pic = len(pics) - 1
            options.append({"value": option["value"], "label": option["label"], "pic": pic})
        rows.append({"id": item["id"], "title": item["title"], "body": parse_body(item["body"]),
                     "options": options, "recommend": item["recommend"], "why": item["why"],
                     "source": item["source"], "sourceHref": web_href(item["source"]), "pics": pics})
    return rows


def compare_screens(m: dict, shots: Shots) -> list[dict]:
    """The DATA rows of a compare page, afters in manifest order; names each copy."""
    rows = []
    for screen in m["screens"]:
        sid = screen["id"]
        before = shots.add(screen["before"], f"{sid}-before")
        afters = [{"key": a["key"], "label": a["label"], "hint": a["hint"],
                   "src": shots.add(a["src"], f"{sid}-{a['key']}")} for a in screen["afters"]]
        rows.append({"id": sid, "label": screen["label"], "note": screen["note"],
                     "before": before, "afters": afters, "flags": screen["flags"]})
    return rows


def _radio(name: str, value: str, *, checked: bool = False, ui_key: str | None = None) -> str:
    """One labelled radio in a row; the words come from UI (ui_key) or from the script."""
    name, value = html.escape(name), html.escape(value)
    words = f' data-ui="{ui_key}"' if ui_key else ""
    mark = " checked" if checked else ""
    return (f'<div class="option-row"><label class="option" for="{name}-{value}">'
            f'<input type="radio" name="{name}" id="{name}-{value}" value="{value}"{mark}>'
            f'<span class="option-text"{words}></span></label></div>')


def _item_html(item: dict, ui: dict[str, str]) -> str:
    """The static markup of one item: its answer fields, and empty boxes the script fills."""
    iid = html.escape(item["id"])
    rows = [_radio(f"choice-{item['id']}", o["value"], checked=o["value"] == item["recommend"])
            for o in _options(item, ui)]
    return "\n".join([
        f'<fieldset class="item waits" id="item-{iid}">',
        '<legend class="item-title"></legend>',
        '<div class="item-body"></div>',
        '<div class="item-pics"></div>',
        '<div class="options">', *rows, '</div>',
        '<div class="item-meta"></div>',
        f'<label class="note-label" for="note-{iid}" data-ui="note"></label>',
        f'<textarea class="note" name="note-{iid}" id="note-{iid}" rows="2"></textarea>',
        '</fieldset>'])


def _closing_html(m: dict, send_off: bool) -> str:
    """The end of every form: Anything else, the hidden sent-at and the one submit button.

    ``send_off`` writes the button disabled: a PasserJack page turns it on at ready.
    """
    submit = html.escape(f"{m['key']}-r{m['round']}")
    off = " disabled" if send_off else ""
    return "\n".join([
        '<section class="else waits">',
        '<label class="else-label" for="else" data-ui="else"></label>',
        '<textarea name="else" id="else" rows="3"></textarea>',
        '</section>',
        '<label for="sent-at" data-ui="sentAt" hidden></label>',
        '<textarea name="sent-at" id="sent-at" hidden></textarea>',
        '<div class="send-bar">',
        f'<button type="submit" name="show-me" value="{submit}" id="send" class="primary" data-ui="send"{off}></button>',
        '<p id="send-status" class="status" role="status" aria-live="polite"></p>',
        '</div>'])


def form_html(m: dict, ui: dict[str, str], send_off: bool = False) -> str:
    """Every answer field of a decide page, written into the HTML so it exists at load."""
    return "\n".join([*(_item_html(item, ui) for item in m["items"]), _closing_html(m, send_off)])


def _screen_html(screen: dict) -> str:
    """One compare screen's fields: Which one (2+ afters), the four choices, note and pins."""
    raw = screen["id"]
    sid = html.escape(raw)
    pick = []
    if len(screen["afters"]) > 1:
        pick = ['<div class="question pick">', '<p class="q" data-ui="whichOne"></p>',
                *(_radio(f"pick-{raw}", a["key"]) for a in screen["afters"]), '</div>']
    return "\n".join([
        f'<fieldset class="screen waits" id="screen-{sid}" data-screen="{sid}">',
        '<legend class="screen-title"></legend>',
        '<p class="screen-note"></p>',
        *pick,
        '<div class="question choices">',
        '<p class="q" data-ui="choiceQuestion"></p>',
        *(_radio(f"choice-{raw}", value, ui_key=key) for value, key in COMPARE_CHOICES),
        '<p class="hint" data-ui="pickFirst" hidden></p>',
        '</div>',
        f'<label class="note-label" for="note-{sid}" data-ui="screenNote"></label>',
        f'<textarea class="note" name="note-{sid}" id="note-{sid}" rows="2"></textarea>',
        '<div class="pins-box"><p class="q" data-ui="pinsHeading"></p><ol class="pin-list"></ol></div>',
        f'<label for="pins-{sid}" data-ui="pins" hidden></label>',
        f'<textarea name="pins-{sid}" id="pins-{sid}" hidden></textarea>',
        '<button type="button" class="send-here" data-ui="sendAll"></button>',
        '</fieldset>'])


def compare_form_html(m: dict, send_off: bool = False) -> str:
    """Every answer field of a compare page, written into the HTML so it exists at load."""
    return "\n".join([*(_screen_html(s) for s in m["screens"]), _closing_html(m, send_off)])
