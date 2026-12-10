"""Build one /show-me page from a manifest.

Usage: python -I build.py MANIFEST OUT_DIR [--target local|passerjack] [--image-root DIR] [--agent NAME]

OUT_DIR must be a new or empty folder (one folder per round). The build
validates the manifest (manifest.py), lints every label, copies each image
into OUT_DIR/shots under a name it chooses, and writes OUT_DIR/index.html
plus OUT_DIR/page.json (the page's home, the files serve.py may serve and
the fields wait.py and answers.py check). --target passerjack also writes
OUT_DIR/publish.json (bundle.py). The page's script passes a render check in node first, when node is found.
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
from dataclasses import dataclass  # noqa: E402
from typing import Callable  # noqa: E402

from answers import schema  # noqa: E402
from bundle import FORM_META, BundleError, check_size, drop_local_send, publish_record, render_check  # noqa: E402
from manifest import ManifestError, labels, lint, validate  # noqa: E402
from pages import Shots, compare_form_html, compare_screens, decide_items, form_html  # noqa: E402

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
SLOT_RE = re.compile(r"@@([A-Z]+)@@")
UI_RE = re.compile(r"/\*UI\*/(\{.*?\})/\*END-UI\*/", re.S)
AGENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,29}")
TARGETS = ("local", "passerjack")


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


def _template(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _load(manifest_path: Path, options: Options) -> dict:
    """The validated manifest, or a refusal that names the field."""
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("manifest", f"cannot read {manifest_path.name}: {exc}") from None
    return validate(data, manifest_path.resolve().parent, options.image_root)


def _check(m: dict, ui: dict[str, str], options: Options, out_dir: Path) -> None:
    """Refuse a page the build must not write: a private page leaving, banned words, a used folder."""
    if options.target not in TARGETS:
        raise BuildError(f"--target must be one of {', '.join(TARGETS)}")
    if options.target == "passerjack" and m["private"] is not False:
        raise ManifestError("private", "is true, so the page stays on this machine: build it with --target local")
    bad = lint([*labels(m), *ui.values()], m["allowWords"])
    if bad:
        raise ManifestError("labels", "use plain words, or add a real product name to allowWords: "
                            + "; ".join(repr(label) for label in bad))
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise BuildError(f"OUT_DIR must be a new or empty folder (one per round): {out_dir}")


def render(m: dict, ui: dict[str, str], bridge: str, options: Options, shots: Shots) -> str:
    """The whole page of either shape, as text; names the image copies in ``shots``."""
    data = {"shape": m["shape"], "key": m["key"], "round": m["round"], "title": m["title"],
            "intro": m["intro"], "decided": m["decided"], "ui": ui}
    board = options.target == "passerjack"
    slots = {"HOME": options.target, "TITLE": html.escape(m["title"]), "HEAD": FORM_META if board else "",
             "CSS": _template("common.css"),
             "BRIDGE": UI_RE.sub("DATA.ui", drop_local_send(bridge) if board else bridge, count=1)}
    if m["shape"] == "decide":
        data["items"] = decide_items(m, ui, shots)
        slots["FORM"] = form_html(m, ui, send_off=board)
    else:
        data["screens"] = compare_screens(m, shots)
        slots["FORM"] = compare_form_html(m, send_off=board)
        slots["SCRIPT"] = _template("compare.js")
    slots["DATA"] = script_json(data)
    return fill(_template(f"{m['shape']}.html"), slots)


def build(manifest_path: Path, out_dir: Path, options: Options = Options(),
          say: Callable[[str], object] = lambda text: None) -> Path:
    """Validate, lint, check, then copy the images and write the page; return its path.

    Nothing is written until every check passed, the render check included.
    A write that fails removes what this build wrote and is refused.
    """
    if not AGENT_RE.fullmatch(options.agent):
        raise BuildError("--agent must be 1 to 30 letters, digits, spaces, dots, - or _")
    m = _load(manifest_path, options)
    bridge = _template("bridge.js")
    ui = read_ui(bridge, options.agent)
    _check(m, ui, options, out_dir)
    shots = Shots()
    try:
        page = render(m, ui, bridge, options, shots)
        if options.target == "passerjack":
            check_size(page, len(shots.copies) + 1)
        say(render_check(page))
    except BundleError as exc:
        raise BuildError(str(exc)) from None
    fresh = not out_dir.exists()
    try:
        shots.write(out_dir)
        (out_dir / "index.html").write_text(page, encoding="utf-8", newline="\n")
        record = page_record(m, shots, options.target)
        _write_json(out_dir / "page.json", record)
        if options.target == "passerjack":
            _write_json(out_dir / "publish.json", publish_record(m, options.agent, out_dir, record["files"]))
    except (OSError, UnicodeError, BundleError) as exc:
        left = _undo(out_dir, shots, fresh)
        why = str(exc) if isinstance(exc, BundleError) else f"could not write the page into {out_dir}: {exc}"
        raise BuildError(why + (f" (could not remove {', '.join(left)})" if left else "")) from None
    return out_dir / "index.html"


def _undo(out_dir: Path, shots: Shots, fresh: bool) -> list[str]:
    """Remove what a failed write left, so the next build finds OUT_DIR new or empty again.

    Only the files this build writes are removed, then shots/, then OUT_DIR
    itself when this build made it. Returns what could not be removed.
    """
    names = ["index.html", "page.json", "publish.json", *(f"shots/{name}" for _, name in shots.copies)]
    left = []
    for path in [*(out_dir / name for name in names), out_dir / "shots", *([out_dir] if fresh else [])]:
        try:
            if path.is_dir() and not path.is_symlink():
                path.rmdir()
            elif path.exists() or path.is_symlink():
                path.unlink()
        except OSError:
            left.append(str(path))
    return left


def page_record(m: dict, shots: Shots, home: str = "local") -> dict:
    """What serve.py and wait.py read about the page: its home, key, round, files and fields."""
    files = ["index.html", *(f"shots/{name}" for _, name in shots.copies)]
    return {"home": home, "key": m["key"], "round": m["round"], "shape": m["shape"], "files": files,
            "schema": schema(m)}


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")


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
        page = build(args.manifest, args.out_dir, Options(args.target, args.image_root, args.agent), say=print)
    except (ManifestError, BuildError) as exc:
        report(f"show-me build refused: {exc}")
        return 2
    print(page)
    return 0


if __name__ == "__main__":
    sys.exit(main())
