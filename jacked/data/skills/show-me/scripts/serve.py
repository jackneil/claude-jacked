"""Serve one local /show-me page and take its answers: serve.py DIR [--open] [--idle-minutes 120].

It binds 127.0.0.1 on a port the OS picks, with an exclusive bind, prints
the URL, and with --open opens it in the default browser. It answers only
when Host is exactly 127.0.0.1:<port>, and serves only /, /index.html and
the shots the build wrote (DIR/page.json): no listing, no answers file, no
other file. A per-run token goes into the served page in memory only. A
Send is a POST to /send with the exact Origin, Content-Type
application/json and the token in X-Show-Me-Token; it appends one line to
DIR/answers.log and rewrites DIR/answers.json. A later GET of the page
carries the latest answers as one inert JSON island. The server stays up
after a Send and exits after the idle period; DIR/server.json holds its pid
and port while it runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse  # noqa: E402
import datetime as dt  # noqa: E402
import hmac  # noqa: E402
import http.server  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import socket  # noqa: E402
import time  # noqa: E402
import webbrowser  # noqa: E402
from typing import Callable  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

from build import script_json  # noqa: E402

MAX_BODY = 2 * 1024 * 1024
SERVED_RE = re.compile(r"index\.html|shots/[a-z0-9][a-z0-9.-]*\.(?:png|jpe?g|webp|gif)")
TYPES = {".html": "text/html; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".webp": "image/webp", ".gif": "image/gif"}


class ServeError(Exception):
    """A folder this server will not serve."""


def served_paths(folder: Path, names: list[str]) -> dict[str, str]:
    """The exact request paths the server answers, each to its file name.

    >>> served_paths(Path("."), ["index.html", "shots/a-1.png", "../x.png", "shots/b.svg"])
    {'/': 'index.html', '/index.html': 'index.html', '/shots/a-1.png': 'shots/a-1.png'}
    """
    paths = {}
    for name in names:
        if isinstance(name, str) and SERVED_RE.fullmatch(name):
            paths["/" + name] = name
    if "/index.html" in paths:
        paths["/"] = "index.html"
    return dict(sorted(paths.items()))


def inject(page: str, token: str, latest: dict | None) -> str:
    """The page with the token meta tag and the latest answers island, in memory.

    >>> inject("<head></head>", "t0k", {"fields": {"else": "</script>"}})
    '<head><meta name="show-me-token" content="t0k">\\n<script type="application/json" id="show-me-answers">{"fields": {"else": "\\\\u003c/script>"}}</script>\\n</head>'
    """
    extra = f'<meta name="show-me-token" content="{token}">\n'
    if latest:
        extra += f'<script type="application/json" id="show-me-answers">{script_json({"fields": latest["fields"]})}</script>\n'
    return page.replace("</head>", extra + "</head>", 1)


class ExclusiveServer(http.server.ThreadingHTTPServer):
    """A server that refuses a port another server already holds.

    HTTPServer sets SO_REUSEADDR, and on Windows that lets a second server
    bind a port that one already listens on, so the browser would reach the
    wrong page. Windows gets SO_EXCLUSIVEADDRUSE instead.
    """

    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class ShowMeServer(ExclusiveServer):
    """One round's page on 127.0.0.1, with its token and its latest answers."""

    def __init__(self, folder: Path, idle_seconds: float, port: int = 0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.folder = Path(folder).resolve()
        try:
            record = json.loads((self.folder / "page.json").read_text(encoding="utf-8"))
            self.page = (self.folder / "index.html").read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            raise ServeError(f"{self.folder} is not a built /show-me page; build it again ({exc})") from None
        self.schema = record.get("schema") or {}
        self.paths = served_paths(self.folder, record.get("files") or [])
        self.token = secrets.token_urlsafe(32)
        self.latest = self._read_latest()
        self.idle_seconds = idle_seconds
        self.clock = clock
        self.last_seen = clock()
        super().__init__(("127.0.0.1", port), Handler)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def _read_latest(self) -> dict | None:
        try:
            latest = json.loads((self.folder / "answers.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return latest if isinstance(latest, dict) and isinstance(latest.get("fields"), dict) else None

    def save(self, record: dict) -> None:
        """Append one Send to answers.log and keep it as the latest."""
        line = json.dumps(record, ensure_ascii=True)
        with (self.folder / "answers.log").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
        (self.folder / "answers.json").write_text(line + "\n", encoding="utf-8", newline="\n")
        self.latest = record


def _valid_send(body: bytes, schema: dict) -> dict | None:
    """The Send record when the body is this page's answers, else None."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("key") != schema.get("key") or data.get("round") != schema.get("round"):
        return None
    fields = data.get("fields")
    if not isinstance(fields, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in fields.items()):
        return None
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    return {"key": data["key"], "round": data["round"], "fields": fields, "receivedAt": stamp}


class Handler(http.server.BaseHTTPRequestHandler):
    server: ShowMeServer
    server_version = "show-me"
    sys_version = ""

    def log_message(self, *args) -> None:
        """Quiet: the console shows only the URL."""

    def end_headers(self) -> None:
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _reply(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        self.server.last_seen = self.server.clock()
        return self.headers.get_all("Host") == [f"127.0.0.1:{self.server.port}"]

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            self.send_error(403)
            return
        name = self.server.paths.get(urlsplit(self.path).path)
        if name is None:
            self.send_error(404)
            return
        if name == "index.html":
            page = inject(self.server.page, self.server.token, self.server.latest)
            self._reply(200, page.encode("utf-8"), TYPES[".html"])
            return
        try:
            data = (self.server.folder / name).read_bytes()
        except OSError:
            self.send_error(404)
            return
        self._reply(200, data, TYPES[Path(name).suffix.lower()])

    def _send_refusal(self) -> int | None:
        """The status that refuses this POST, or None when it may be read."""
        port = self.server.port
        if not self._host_ok() or self.headers.get_all("Origin") != [f"http://127.0.0.1:{port}"]:
            return 403
        given = (self.headers.get("X-Show-Me-Token") or "").encode("utf-8", "surrogateescape")
        if not hmac.compare_digest(given, self.server.token.encode("ascii")):
            return 403
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return 415
        length = self.headers.get("Content-Length") or ""
        if not length.isdigit():
            return 411
        return 413 if int(length) > MAX_BODY else None

    def do_POST(self) -> None:  # noqa: N802
        if urlsplit(self.path).path != "/send":
            self._host_ok()
            self.send_error(404)
            return
        refusal = self._send_refusal()
        if refusal is not None:
            self.close_connection = True
            self.send_error(refusal)
            return
        record = _valid_send(self.rfile.read(int(self.headers["Content-Length"])), self.server.schema)
        if record is None:
            self.send_error(400, "not the answers of this page")
            return
        self.server.save(record)
        self._reply(200, b'{"ok": true}', "application/json")


def serve_until_idle(server: ShowMeServer, tick: float = 0.5) -> None:
    """Answer requests until none came for the idle period."""
    server.timeout = tick
    while server.clock() - server.last_seen < server.idle_seconds:
        server.handle_request()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="serve.py", description="Serve one local /show-me page.")
    parser.add_argument("folder", metavar="DIR", type=Path, help="the round's OUT_DIR")
    parser.add_argument("--open", action="store_true", help="open the page in the default browser")
    parser.add_argument("--idle-minutes", type=float, default=120, help="exit after this long with no request")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Serve until idle; 2 when the folder or the port is refused."""
    args = _parser().parse_args(argv)
    try:
        server = ShowMeServer(args.folder, idle_seconds=args.idle_minutes * 60)
    except (ServeError, OSError) as exc:
        print(f"show-me serve refused: {exc}", file=sys.stderr)
        return 2
    url = f"http://127.0.0.1:{server.port}/"
    record = server.folder / "server.json"
    record.write_text(json.dumps({"pid": os.getpid(), "port": server.port, "url": url}) + "\n", encoding="utf-8")
    print(url, flush=True)
    try:
        if args.open:
            webbrowser.open(url)
        serve_until_idle(server)
    finally:
        server.server_close()
        record.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
