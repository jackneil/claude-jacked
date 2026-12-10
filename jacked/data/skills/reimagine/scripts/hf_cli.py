"""The Higgsfield CLI for /reimagine: find it, run it, read its answers, fetch images.

On Windows npm installs the CLI as ``higgsfield.cmd``, and cmd.exe re-parses
every argument of a ``.cmd``, so a prompt holding ``&`` or ``%`` would run as
a command. This module never runs the ``.cmd``: it runs node with the JS entry
that the shim names, exactly as the shim would. PATH is walked by hand, so the
current folder (which Windows searches first) and relative entries are never
used.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import urllib.request  # noqa: E402
from decimal import Decimal, InvalidOperation  # noqa: E402

import manifest  # noqa: E402
from binpath import find_on_path  # noqa: E402

JS_ENTRY = ("node_modules", "@higgsfield", "cli", "bin", "higgsfield.js")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
IMAGE_URL_RE = re.compile(r"\.(png|jpe?g|webp|gif)(\?|$)", re.I)
MAX_DOWNLOAD = manifest.MAX_IMAGE_BYTES
TIMEOUT_SECONDS = 60
EXTENSIONS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}
INSTALL = ("the Higgsfield CLI is not on PATH: install it with npm "
           "(npm install -g @higgsfield/cli), then run higgsfield auth login")
REINSTALL = ("reinstall the Higgsfield CLI with npm (npm install -g @higgsfield/cli): "
             "its JS entry is missing beside higgsfield.cmd, and the .cmd itself is never run")


class Refused(RuntimeError):
    """A step render.py will not take, with the reason to show the person."""


class CliFailed(Refused):
    """A CLI run that started and gave no clean answer; ``said`` is what it printed."""

    def __init__(self, message: str, said: str) -> None:
        super().__init__(message)
        self.said = said


SAID_MAX = 2000


def _text(stream: object) -> str:
    """One captured stream as text, whatever type the run left it as.

    >>> [_text(None), _text(b"ok"), _text("ok")]
    ['', 'ok', 'ok']
    """
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream if isinstance(stream, str) else ""


def _said(stdout: object, stderr: object) -> str:
    """What a CLI run printed, stdout then stderr, capped at ``SAID_MAX`` characters.

    >>> _said("out", b"err")
    'out\\nerr'
    >>> len(_said("x" * 5000, None))
    2000
    """
    return "\n".join(part for part in (_text(stdout).strip(), _text(stderr).strip()) if part)[:SAID_MAX]


def resolve_cli(windows: bool | None = None, path_env: str | None = None) -> list[str]:
    """The argv prefix that runs the Higgsfield CLI without a shell."""
    windows = os.name == "nt" if windows is None else windows
    path_env = os.environ.get("PATH", "") if path_env is None else path_env
    if not windows:
        exe = find_on_path("higgsfield", path_env, executable=True)
        if exe is None:
            raise Refused(INSTALL)
        return [str(exe)]
    shim = find_on_path("higgsfield.cmd", path_env)
    if shim is None:
        raise Refused(INSTALL)
    entry = shim.parent.joinpath(*JS_ENTRY)
    if not entry.is_file():
        raise Refused(REINSTALL)
    node = shim.parent / "node.exe"
    if not node.is_file():
        node = find_on_path("node.exe", path_env)
    if node is None:
        raise Refused("the Higgsfield CLI needs node.exe on PATH: install Node.js")
    return [str(node), str(entry)]


def run_cli(cli: list[str], args: list[str], timeout: int = 300) -> object:
    """Run one CLI command with ``--json`` (list argv, no shell) and parse its answer.

    Once the run has started, every failure raises ``CliFailed`` carrying what
    the CLI printed, so a caller can keep it.
    """
    verb = " ".join(args[:2])
    try:
        done = subprocess.run([*cli, *args, "--json"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", check=False, timeout=timeout)
    except subprocess.TimeoutExpired as late:
        raise CliFailed(f"higgsfield {verb} took over {timeout} s", _said(late.stdout, late.stderr)) from None
    if done.returncode != 0:
        said = (done.stderr or done.stdout or "").strip()[:500]
        raise CliFailed(f"higgsfield {verb} failed: {said}", _said(done.stdout, done.stderr))
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise CliFailed(f"higgsfield {verb} did not answer JSON", _said(done.stdout, done.stderr)) from None


def credits_of(answer: object) -> Decimal:
    """The price in a ``generate cost`` answer; anything unreadable refuses.

    >>> credits_of({"credits": 1.75})
    Decimal('1.75')
    >>> credits_of({"credits": 2})
    Decimal('2')
    """
    value = answer.get("credits") if isinstance(answer, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise Refused(f"the price answer has no credits number: {json.dumps(answer)[:200]}")
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        raise Refused(f"the price answer's credits is not a number: {value!r}") from None
    if not price.is_finite() or price < 0:
        raise Refused(f"the price answer's credits is not a price: {value!r}")
    return price


def find_ids(answer: object) -> list[str]:
    """Job ids anywhere in a create answer: UUIDs under ``id`` or ``job_id``, or bare.

    >>> find_ids({"job_set": {"id": "0b7c6f43-2d0a-4e3b-9a51-000000000001",
    ...           "jobs": [{"job_id": "0b7c6f43-2d0a-4e3b-9a51-000000000001"}, {"id": "nope"}]}})
    ['0b7c6f43-2d0a-4e3b-9a51-000000000001']
    >>> find_ids(["0b7c6f43-2d0a-4e3b-9a51-000000000002", "not-an-id"])
    ['0b7c6f43-2d0a-4e3b-9a51-000000000002']
    """
    out: list[str] = []
    if isinstance(answer, dict):
        for key, value in answer.items():
            if key in ("id", "job_id") and isinstance(value, str):
                out += [value] if UUID_RE.fullmatch(value) else []
            else:
                out += find_ids(value)
    elif isinstance(answer, list):
        for value in answer:
            out += find_ids(value)
    elif isinstance(answer, str) and UUID_RE.fullmatch(answer):
        out.append(answer)
    return list(dict.fromkeys(out))


def find_urls(answer: object) -> list[str]:
    """Image URLs on https anywhere in a wait answer, in order, each once.

    >>> find_urls({"a": ["https://x.example.com/t.webp", "http://x.example.com/p.png"],
    ...            "b": {"c": "https://x.example.com/r.png?sig=1", "d": "https://x.example.com/page"}})
    ['https://x.example.com/t.webp', 'https://x.example.com/r.png?sig=1']
    """
    out: list[str] = []
    if isinstance(answer, dict):
        for value in answer.values():
            out += find_urls(value)
    elif isinstance(answer, list):
        for value in answer:
            out += find_urls(value)
    elif isinstance(answer, str) and answer.startswith("https://"):
        if IMAGE_URL_RE.search(answer.split("#", 1)[0]):
            out.append(answer)
    return list(dict.fromkeys(out))


def pick_render(urls: list[str]) -> str | None:
    """The render among a wait answer's image URLs: the last one.

    The CLI listed a thumbnail, then the uploaded screenshot, then the
    result; render.py also refuses a download whose bytes are the screenshot.

    >>> pick_render(["https://x.example.com/t.webp", "https://x.example.com/in.png",
    ...              "https://x.example.com/out.png"])
    'https://x.example.com/out.png'
    >>> pick_render([]) is None
    True
    """
    return urls[-1] if urls else None


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another https URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).lower().startswith("https://"):
            raise Refused(f"a download redirected off https: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_HttpsOnly)


def _open(request: urllib.request.Request):
    """Open one download with the https-only redirects and the timeout."""
    return _OPENER.open(request, timeout=TIMEOUT_SECONDS)


def _read_capped(response) -> bytes:
    """The body, refusing one over the cap without reading it all."""
    length = response.headers.get("Content-Length")
    if length is not None and length.isdigit() and int(length) > MAX_DOWNLOAD:
        raise Refused(f"the download is over {MAX_DOWNLOAD // (1024 * 1024)} MB")
    chunks, total = [], 0
    while total <= MAX_DOWNLOAD:
        chunk = response.read(1024 * 1024)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > MAX_DOWNLOAD:
        raise Refused(f"the download is over {MAX_DOWNLOAD // (1024 * 1024)} MB")
    return b"".join(chunks)


def fetch_image(url: str) -> tuple[bytes, str]:
    """Download one render over https: its bytes and its file extension."""
    if not url.lower().startswith("https://"):
        raise Refused(f"downloads are https only: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "reimagine-render"})
    with _open(request) as response:
        if not str(response.geturl()).lower().startswith("https://"):
            raise Refused(f"a download landed off https: {response.geturl()}")
        data = _read_capped(response)
    kind = manifest.sniff(data[:16])
    if kind is None:
        raise Refused(f"the download is not a PNG, JPEG, WEBP or GIF image: {url}")
    return data, EXTENSIONS[kind]
