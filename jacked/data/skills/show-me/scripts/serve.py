"""Serve one local /show-me page and take its answers: serve.py DIR [--open] [--idle-minutes 120].

It binds 127.0.0.1 on a port the OS picks, with an exclusive bind, prints
the URL, and with --open opens it in the default browser. It answers only
when Host is exactly 127.0.0.1:<port>, and serves only /, /index.html, the
shots the build wrote (DIR/page.json) and GET /alive (204, the page's ping):
no listing, no answers file, no other file. A per-run token goes into the
served page in memory only. A Send is a POST to /send with the exact Origin,
Content-Type application/json and the token in X-Show-Me-Token; it appends
one line to DIR/answers.log and rewrites DIR/answers.json. A later GET of
the page carries the latest answers as one inert JSON island.

The page belongs to one browser. The URL carries a one-time launch code
(?k=); the first GET / with it gets the session cookie show-me-<port> and a
small page that reloads / from this origin (so a link clicked inside another
site still sends the strict cookie), and every later request needs that
cookie. A local process that never held the cookie gets 403. Cookies are
not kept apart by port, so another server on 127.0.0.1 that this browser
visits also receives it: the lock stops other local processes, not a
hostile server the person's browser talks to.

The server stays up after a Send. It exits after the idle period (only a
request with the right Host and the session counts), at the next tick after
DIR/closed appears, or when DIR/server.json names a newer server for the
round; a Send to a closed round gets 409. It prints one stderr line per
refused request and one with the reason it stopped. DIR/server.json (mode
0600) holds its pid, port and launch link while it runs. A page.json whose
home is passerjack is refused: that round lives on PasserJack.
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
import threading  # noqa: E402
import time  # noqa: E402
import webbrowser  # noqa: E402
from typing import Callable  # noqa: E402
from urllib.parse import parse_qs, urlsplit  # noqa: E402

from build import script_json  # noqa: E402
from manifest import IMAGE_KINDS, IMAGE_MIME  # noqa: E402

MAX_BODY = 2 * 1024 * 1024
SERVED_RE = re.compile(r"index\.html|shots/[a-z0-9][a-z0-9.-]*\.(?:%s)"
                       % "|".join(re.escape(suffix[1:]) for suffix in sorted(IMAGE_KINDS)))
TYPES = {".html": "text/html; charset=utf-8", **{suffix: IMAGE_MIME[kind] for suffix, kind in IMAGE_KINDS.items()}}
METHODS = frozenset({"GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS", "PATCH", "CONNECT", "TRACE"})
LOCKED_PAGE = (b'<!DOCTYPE html>\n<meta charset="utf-8">\n<title>show-me</title>\n'
               b"<p>This page opens only in the browser that opened its link first. "
               b"Ask the agent for a new link.</p>\n")
# A same-origin reload: Set-Cookie with a redirect kept the navigation cross-site when the
# link was clicked inside another site, so the browser held back the strict cookie.
OPEN_PAGE = (b'<!DOCTYPE html>\n<meta charset="utf-8">\n<meta http-equiv="refresh" content="0; url=/">\n'
             b'<title>show-me</title>\n<p><a href="/">Open the page</a></p>\n')


class ServeError(Exception):
    """A folder this server will not serve."""


def served_paths(names: list[str]) -> dict[str, str]:
    """The exact request paths the server answers, each to its file name.

    >>> served_paths(["index.html", "shots/a-1.png", "../x.png", "shots/b.svg"])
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


def safe_path(path: str) -> str:
    """A request path fit for the stderr line: no query, only [A-Za-z0-9/._-], at most 80 chars.

    >>> safe_path("/a b/\\u00e9<x>?token=abc")
    '/a?b/??x?'
    >>> len(safe_path("/" + "x" * 200))
    80
    """
    return re.sub(r"[^A-Za-z0-9/._-]", "?", path.split("?", 1)[0])[:80]


def utf8_ok(text: str) -> bool:
    """False for a string that cannot be written as UTF-8 (a lone surrogate).

    >>> utf8_ok("caf\\u00e9"), utf8_ok("\\ud800")
    (True, False)
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def cookie_values(header: str, name: str) -> list[str]:
    """Every raw value of cookie NAME in a Cookie header, in one linear pass.

    No unquoting, and a pair this server does not own never spoils the rest:
    another site's odd cookie on 127.0.0.1 must not lock the person out.

    >>> cookie_values('a b=1 2; x="open; bad@key; show-me-80=xyz; show-me-80=q', "show-me-80")
    ['xyz', 'q']
    >>> cookie_values('show-me-80="a b"', "show-me-80"), cookie_values("", "show-me-80")
    (['"a b"'], [])
    """
    found = []
    for pair in header.split(";"):
        key, sep, value = pair.partition("=")
        if sep and key.strip() == name:
            found.append(value.strip())
    return found


def same_secret(given: str, secret: str) -> bool:
    """Constant-time equality of a client's string and one of ours; any string is safe to pass.

    >>> same_secret("abc", "abc"), same_secret("ab\\u00e9", "abc"), same_secret("\\udcff", "abc")
    (True, False, False)
    >>> same_secret("\\ud800", "abc")
    False
    """
    try:
        given_bytes = given.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(given_bytes, secret.encode("ascii"))


def record_pid(record: Path) -> object:
    """The pid that DIR/server.json names, or None when it is missing or unreadable."""
    try:
        return json.loads(record.read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return None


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


def _page_record(folder: Path) -> tuple[dict, str]:
    """(page.json, index.html) of a built local round, else ServeError."""
    try:
        record = json.loads((folder / "page.json").read_text(encoding="utf-8"))
        page = (folder / "index.html").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ServeError(f"{folder} is not a built /show-me page; build it again ({exc})") from None
    if not isinstance(record, dict):
        raise ServeError(f"{folder}/page.json is not a page record; build it again")
    if record.get("home") == "passerjack":
        raise ServeError(f"{folder} is a PasserJack round; serve.py serves only local rounds")
    if (folder / "closed").exists():
        raise ServeError(f"{folder}: round closed; start a new round instead")
    return record, page


class ShowMeServer(ExclusiveServer):
    """One round's page on 127.0.0.1, with its token and its latest answers."""

    def __init__(self, folder: Path, idle_seconds: float, port: int = 0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.folder = Path(folder).resolve()
        record, self.page = _page_record(self.folder)
        self.schema = record.get("schema") or {}
        self.paths = served_paths(record.get("files") or [])
        self.token = secrets.token_urlsafe(32)
        self.launch_code = secrets.token_urlsafe(24)
        self.launch_used = False
        self.session = secrets.token_urlsafe(32)
        self.latest = self._read_latest()
        self.lock = threading.Lock()
        self.idle_seconds = idle_seconds
        self.clock = clock
        self.last_seen = clock()
        super().__init__(("127.0.0.1", port), Handler)

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        """The launch link: it opens the page in the first browser that follows it."""
        return f"http://127.0.0.1:{self.port}/?k={self.launch_code}"

    @property
    def cookie_name(self) -> str:
        """Cookies are shared across ports on one host; the port only keeps two show-me names apart."""
        return f"show-me-{self.port}"

    def take_launch(self, given: str) -> str | None:
        """Use up the launch code: None when GIVEN is it and unused, else the refusal reason."""
        if not same_secret(given, self.launch_code):
            return "no session"
        with self.lock:
            if self.launch_used:
                return "link used"
            self.launch_used = True
        self.last_seen = self.clock()
        return None

    @property
    def closed(self) -> bool:
        """True once rounds.py close wrote DIR/closed."""
        return (self.folder / "closed").exists()

    @property
    def superseded(self) -> bool:
        """True when DIR/server.json names another process: a newer server owns the round now."""
        owner = record_pid(self.folder / "server.json")
        return owner is not None and owner != os.getpid()

    def _read_latest(self) -> dict | None:
        try:
            latest = json.loads((self.folder / "answers.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return latest if isinstance(latest, dict) and isinstance(latest.get("fields"), dict) else None

    def save(self, record: dict) -> bool:
        """Append one Send to answers.log and keep it as the latest; False when the round is closed."""
        line = json.dumps(record, ensure_ascii=True)
        with self.lock:
            if self.closed:
                return False
            with (self.folder / "answers.log").open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
            (self.folder / "answers.json").write_text(line + "\n", encoding="utf-8", newline="\n")
            self.latest = record
        return True


def _valid_send(body: bytes, schema: dict) -> dict | None:
    """The Send record when the body is this page's answers, else None."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("key") != schema.get("key") or data.get("round") != schema.get("round"):
        return None
    fields = data.get("fields")
    if not isinstance(fields, dict) or not all(isinstance(k, str) and isinstance(v, str) and utf8_ok(k) and utf8_ok(v)
                                               for k, v in fields.items()):
        return None
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    return {"key": data["key"], "round": data["round"], "fields": fields, "receivedAt": stamp}


class Handler(http.server.BaseHTTPRequestHandler):
    server: ShowMeServer
    server_version = "show-me"
    sys_version = ""
    why = ""

    def log_message(self, *args) -> None:
        """Quiet: refusals get their own line from send_error."""

    def end_headers(self) -> None:
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def _log_refusal(self, code: int) -> None:
        """One stderr line: method, status, a fixed reason and the safe path.

        Never the token, the body or the client's own words.
        """
        method = self.command if self.command in METHODS else "?"
        reason = self.why or self.responses.get(code, ("refused",))[0]
        self.why = ""
        path = urlsplit(getattr(self, "path", "") or "").path
        # Only a path this server knows is printed: any other path is the requester's own words.
        shown = safe_path(path) if path in ("/send", "/alive") or path in self.server.paths else "other"
        print(f"refused {method} {code} {reason} {shown}", file=sys.stderr, flush=True)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Refuse with one stderr line (_log_refusal). A 409 has no body."""
        self._log_refusal(code)
        if code != 409:
            super().send_error(code, None, None)
            return
        self.send_response(409)
        self.send_header("Connection", "close")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _refuse(self, code: int, why: str) -> None:
        self.why = why
        self.send_error(code)

    def _reply(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        """True when Host is exactly ours."""
        return self.headers.get_all("Host") == [f"127.0.0.1:{self.server.port}"]

    def _session_ok(self) -> bool:
        """True when the request carries this server's session cookie; only such a request keeps the server alive."""
        given = cookie_values("; ".join(self.headers.get_all("Cookie") or []), self.server.cookie_name)
        if not any(same_secret(value, self.server.session) for value in given):
            return False
        self.server.last_seen = self.server.clock()
        return True

    def _launch(self, query: str) -> None:
        """A page request without the session: trade the unused launch code for the cookie, else 403."""
        why = self.server.take_launch((parse_qs(query).get("k") or [""])[0])
        if why is not None:
            self.why = why
            self._log_refusal(403)
            self._reply(403, LOCKED_PAGE, TYPES[".html"])
            return
        self.send_response(200)
        self.send_header("Set-Cookie", f"{self.server.cookie_name}={self.server.session}; HttpOnly; SameSite=Strict; Path=/")
        self.send_header("Content-Type", TYPES[".html"])
        self.send_header("Content-Length", str(len(OPEN_PAGE)))
        self.end_headers()
        self.wfile.write(OPEN_PAGE)

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            self._refuse(403, "wrong host")
            return
        parts = urlsplit(self.path)
        name = self.server.paths.get(parts.path)
        if not self._session_ok():
            if name == "index.html":
                self._launch(parts.query)
            else:
                self._refuse(403, "no session")
            return
        if parts.path == "/alive":
            self.send_response(204)
            self.end_headers()
            return
        if name is None:
            self._refuse(404, "not served")
            return
        if name == "index.html":
            page = inject(self.server.page, self.server.token, self.server.latest)
            self._reply(200, page.encode("utf-8"), TYPES[".html"])
            return
        try:
            data = (self.server.folder / name).read_bytes()
        except OSError:
            self._refuse(404, "file gone")
            return
        self._reply(200, data, TYPES[Path(name).suffix.lower()])

    def _send_refusal(self) -> tuple[int, str] | None:
        """(status, reason) that refuses this POST, or None when it may be read."""
        if not self._host_ok():
            return 403, "wrong host"
        if not self._session_ok():
            return 403, "no session"
        if urlsplit(self.path).path != "/send":
            return 404, "not served"
        if self.headers.get_all("Origin") != [f"http://127.0.0.1:{self.server.port}"]:
            return 403, "wrong origin"
        if not same_secret(self.headers.get("X-Show-Me-Token") or "", self.server.token):
            return 403, "wrong token"
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return 415, "not json"
        length = self.headers.get("Content-Length") or ""
        if not (length.isascii() and length.isdigit()):
            return 411, "no length"
        return (413, "too large") if int(length) > MAX_BODY else None

    def do_POST(self) -> None:  # noqa: N802
        refusal = self._send_refusal()
        if refusal is not None:
            self.close_connection = True
            self._refuse(*refusal)
            return
        record = _valid_send(self.rfile.read(int(self.headers["Content-Length"])), self.server.schema)
        if record is None:
            self._refuse(400, "not the answers of this page")
            return
        if not self.server.save(record):
            self._refuse(409, "round closed")
            return
        self._reply(200, b'{"ok": true}', "application/json")


def serve_until_idle(server: ShowMeServer, tick: float = 0.5) -> str:
    """Answer requests until the round closes, a newer server takes it, or none came for the idle period; the reason."""
    server.timeout = tick
    while True:
        if server.closed:
            return "round closed"
        if server.superseded:
            return "superseded"
        if server.clock() - server.last_seen >= server.idle_seconds:
            return "idle"
        server.handle_request()


def remove_if_ours(record: Path, pid: int) -> None:
    """Delete server.json only when it names this process: a newer server may own it now."""
    if record_pid(record) == pid:
        record.unlink(missing_ok=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="serve.py", description="Serve one local /show-me page.")
    parser.add_argument("folder", metavar="DIR", type=Path, help="the round's OUT_DIR")
    parser.add_argument("--open", action="store_true", help="open the page in the default browser")
    parser.add_argument("--idle-minutes", type=float, default=120, help="exit after this long with no request")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Serve until idle or closed; 2 when the folder or the port is refused."""
    args = _parser().parse_args(argv)
    try:
        server = ShowMeServer(args.folder, idle_seconds=args.idle_minutes * 60)
    except (ServeError, OSError) as exc:
        print(f"show-me serve refused: {exc}", file=sys.stderr)
        return 2
    url = server.url
    record = server.folder / "server.json"
    pid = os.getpid()
    # The link is a credential until a browser uses it: no other user may read the file.
    with os.fdopen(os.open(record, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"pid": pid, "port": server.port, "url": url}) + "\n")
    print(url, flush=True)
    try:
        if args.open and not webbrowser.open(url):
            print("could not open a browser: give the person the URL", file=sys.stderr, flush=True)
        reason = serve_until_idle(server)
        print(f"show-me serve stopped: {reason}", file=sys.stderr, flush=True)
    finally:
        server.server_close()
        remove_if_ours(record, pid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
