"""The /show-me local server (AC5), driven with raw requests on a loopback port.

The only real process is this in-process server thread on port 0.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import threading

import pytest

from tests.unit.skills.test_show_me_build import run_build
from tests.unit.skills.test_show_me_manifest import decide, sample_folder

import serve  # noqa: E402  (SCRIPTS is on sys.path through the imports above)


# port -> the "name=value" session cookie a running server gave its first browser.
SESSIONS: dict[int, str] = {}


def request(port: int, method: str, path: str, *, headers: dict | None = None,
            body: bytes | None = None, host: str | None = None, length: int | None = None,
            session: bool = True):
    """One raw request; returns (status, headers, body). It carries the server's session
    cookie unless session is False or headers names its own Cookie."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", f"127.0.0.1:{port}" if host is None else host)
    headers = dict(headers or {})
    if session and port in SESSIONS and "Cookie" not in headers:
        headers["Cookie"] = SESSIONS[port]
    for name, value in headers.items():
        conn.putheader(name, value)
    if body is not None or length is not None:
        conn.putheader("Content-Length", str(len(body) if length is None else length))
    conn.endheaders(body)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data


@pytest.fixture
def out(tmp_path):
    base = sample_folder(tmp_path)
    code, err = run_build(base, decide(), tmp_path / "out")
    assert code == 0, err
    return tmp_path / "out"


def launch(srv) -> tuple[int, dict, bytes]:
    """Follow the launch link the way the first browser does: GET /?k=<code>, no cookie."""
    return request(srv.port, "GET", f"/?k={srv.launch_code}", session=False)


def login(srv) -> None:
    """Use up the launch code once and keep its cookie for later requests to this server."""
    status, headers, _ = launch(srv)
    assert status == 200 and "set-cookie" in headers, status
    SESSIONS[srv.port] = headers["set-cookie"].split(";", 1)[0]


@contextlib.contextmanager
def running(srv, *, logged_in: bool = True):
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        if logged_in:
            login(srv)
        yield srv
    finally:
        SESSIONS.pop(srv.port, None)
        srv.shutdown()
        srv.server_close()
        thread.join(5)


@pytest.fixture
def server(out):
    with running(serve.ShowMeServer(out, idle_seconds=600)) as srv:
        yield srv


def good_headers(srv) -> dict:
    return {"Origin": f"http://127.0.0.1:{srv.port}", "Content-Type": "application/json",
            "X-Show-Me-Token": srv.token}


def post(srv, payload: dict, **changes):
    headers = good_headers(srv)
    for name, value in changes.items():
        name = name.replace("_", "-")
        if value is None:
            headers.pop(name, None)
        else:
            headers[name] = value
    return request(srv.port, "POST", "/send", headers=headers, body=json.dumps(payload).encode())


def answer(**fields) -> dict:
    return {"key": "settings-plan", "round": 1, "fields": {"choice-auth-retry": "good", **fields}}


def test_the_doctests_pass():
    import doctest

    assert doctest.testmod(serve).failed == 0


def test_a_get_carries_the_token_only_in_memory(server, out):
    status, headers, body = request(server.port, "GET", "/")
    page = body.decode("utf-8")
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert f'<meta name="show-me-token" content="{server.token}">' in page
    assert server.token not in (out / "index.html").read_text(encoding="utf-8")
    assert len(server.token) >= 32
    assert request(server.port, "GET", "/index.html")[0] == 200


def test_every_answer_has_the_privacy_headers(server):
    """Also the anti-framing headers: without them another site can frame the page and click Send."""
    for path in ("/", "/nope", "/shots/auth-retry-1.png", "/alive"):
        headers = request(server.port, "GET", path)[1]
        assert headers["referrer-policy"] == "no-referrer", path
        assert headers["cache-control"] == "no-store", path
        assert headers["content-security-policy"] == "frame-ancestors 'none'", path
        assert headers["x-frame-options"] == "DENY", path
        assert headers["cross-origin-resource-policy"] == "same-origin", path


@pytest.mark.parametrize("host", ["localhost:{port}", "127.0.0.1", "evil.example", "127.0.0.1:{port}.evil.example"])
def test_a_wrong_host_is_refused(server, host):
    assert request(server.port, "GET", "/", host=host.format(port=server.port))[0] == 403


def test_the_shots_the_build_wrote_are_served_with_their_type(server):
    status, headers, body = request(server.port, "GET", "/shots/auth-retry-1.png")
    assert status == 200 and headers["content-type"] == "image/png" and body.startswith(b"\x89PNG")


@pytest.mark.parametrize("path", [
    "/shots/", "/shots", "/answers.json", "/answers.log", "/page.json", "/server.json", "/manifest.json",
    "/../index.html", "/shots/../index.html", "/%2e%2e/index.html", "/shots/%2e%2e/page.json",
    "/index.html::$DATA", "/index.html.", "/shots/auth-retry-1.png.", "/INDEX.HTML", "/shots/missing.png",
])
def test_anything_off_the_allowlist_is_404(server, path):
    (server.folder / "answers.json").write_text("{}", encoding="utf-8")
    assert request(server.port, "GET", path)[0] == 404


@pytest.mark.parametrize("changes", [
    {"X-Show-Me-Token": None}, {"X-Show-Me-Token": "wrong"}, {"X-Show-Me-Token": "tokén"},
    {"Origin": "null"}, {"Origin": None}, {"Origin": "http://localhost:{port}"},
    {"Origin": "http://127.0.0.1:{port}.evil.example"},
])
def test_a_post_without_origin_or_token_is_403(server, changes):
    changes = {k: (v.format(port=server.port) if isinstance(v, str) else v) for k, v in changes.items()}
    headers = good_headers(server)
    for name, value in changes.items():
        if value is None:
            headers.pop(name)
        else:
            headers[name] = value
    body = json.dumps(answer()).encode()
    if "X-Show-Me-Token" in headers:
        # http.client sends latin-1 header bytes; a non-ASCII token must still be refused.
        headers["X-Show-Me-Token"] = headers["X-Show-Me-Token"].encode("utf-8").decode("latin-1")
    assert request(server.port, "POST", "/send", headers=headers, body=body)[0] == 403
    assert not (server.folder / "answers.log").exists()


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_a_post_with_the_wrong_content_type_is_415(server, ctype):
    assert post(server, answer(), Content_Type=ctype)[0] == 415


def test_a_post_with_a_wrong_host_is_403(server):
    body = json.dumps(answer()).encode()
    assert request(server.port, "POST", "/send", headers=good_headers(server), body=body, host="evil.example")[0] == 403


def test_a_body_over_2_mb_is_413(server):
    status = request(server.port, "POST", "/send", headers=good_headers(server), length=2 * 1024 * 1024 + 1)[0]
    assert status == 413


def test_a_non_ascii_digit_length_is_411(server):
    """'²'.isdigit() is True but int('²') raises: the thread died with a traceback and no answer."""
    headers = {**good_headers(server), "Content-Length": "\xb2"}
    assert request(server.port, "POST", "/send", headers=headers)[0] == 411


def test_a_lone_surrogate_in_an_answer_is_400_and_the_page_still_serves(server):
    """A Send holding '\\ud800' was saved, then every GET of the page died encoding it to UTF-8."""
    assert post(server, answer(**{"else": "\ud800"}))[0] == 400
    assert not (server.folder / "answers.log").exists()
    assert request(server.port, "GET", "/")[0] == 200


def test_a_post_for_another_page_is_400(server):
    assert post(server, {**answer(), "key": "other"})[0] == 400
    assert post(server, {**answer(), "round": 2})[0] == 400
    assert post(server, {**answer(), "fields": {"note-auth-retry": 3}})[0] == 400
    assert not (server.folder / "answers.log").exists()


def test_a_good_post_is_logged_and_the_next_get_shows_it(server):
    assert post(server, answer(**{"note-auth-retry": "first"}))[0] == 200
    assert post(server, answer(**{"note-auth-retry": "second"}))[0] == 200
    lines = (server.folder / "answers.log").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["fields"]["note-auth-retry"] for line in lines] == ["first", "second"]
    latest = json.loads((server.folder / "answers.json").read_text(encoding="utf-8"))
    assert latest["fields"]["note-auth-retry"] == "second"
    page = request(server.port, "GET", "/")[2].decode("utf-8")
    island = re.search(r'<script type="application/json" id="show-me-answers">(.*?)</script>', page, re.S)
    assert json.loads(island.group(1))["fields"]["note-auth-retry"] == "second"


def test_script_and_textarea_breakouts_in_answers_stay_data(server):
    evil = "</script><script>alert(1)</script></textarea><!--"
    assert post(server, answer(**{"note-auth-retry": evil, "else": evil}))[0] == 200
    page = request(server.port, "GET", "/")[2].decode("utf-8")
    assert len(re.findall(r"<script\b", page, re.I)) == 2
    assert len(re.findall(r"</script", page, re.I)) == 2
    assert len(re.findall(r'id="show-me-answers"', page)) == 1
    assert len(re.findall(r"</textarea", page, re.I)) == len(re.findall(r"<textarea\b", page, re.I))
    island = re.search(r'id="show-me-answers">(.*?)</script>', page, re.S).group(1)
    assert "<" not in island
    assert json.loads(island)["fields"]["else"] == evil


def test_a_restarted_server_keeps_the_latest_answers(server, out):
    assert post(server, answer(**{"else": "keep me"}))[0] == 200
    again = serve.ShowMeServer(out, idle_seconds=600)
    try:
        assert again.latest["fields"]["else"] == "keep me"
    finally:
        again.server_close()


def test_a_second_bind_on_the_same_port_fails(server, out):
    with pytest.raises(OSError):
        serve.ShowMeServer(out, idle_seconds=600, port=server.port)


def test_the_server_exits_when_idle(out):
    ticks = iter([0.0, 0.0, 0.1, 0.2, 5.0, 10.0, 20.0])
    srv = serve.ShowMeServer(out, idle_seconds=3, clock=lambda: next(ticks))
    try:
        done = threading.Event()
        thread = threading.Thread(target=lambda: (serve.serve_until_idle(srv, tick=0.01), done.set()), daemon=True)
        thread.start()
        assert done.wait(10), "the server did not stop when idle"
    finally:
        srv.server_close()


def test_a_folder_without_its_page_record_is_refused(tmp_path):
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    with pytest.raises(serve.ServeError):
        serve.ShowMeServer(tmp_path, idle_seconds=1)


def test_main_writes_server_json_and_opens_the_page(out, monkeypatch, capsys):
    opened = []
    seen = {}
    monkeypatch.setattr(serve.webbrowser, "open", lambda url: opened.append(url) or True)

    def stop_at_once(srv, **kwargs):
        seen.update(json.loads((out / "server.json").read_text(encoding="utf-8")))
        seen["mode"] = (out / "server.json").stat().st_mode
        return "idle"

    monkeypatch.setattr(serve, "serve_until_idle", stop_at_once)
    assert serve.main([str(out), "--open", "--idle-minutes", "1"]) == 0
    url = capsys.readouterr().out.strip().splitlines()[0]
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/\?k=[A-Za-z0-9_-]{32}", url)
    assert match and opened == [url] and seen["url"] == url
    assert seen["port"] == int(match.group(1)) and seen["pid"] > 0
    if os.name != "nt":
        # The launch link is a credential until used: other users must not read it.
        assert seen["mode"] & 0o077 == 0


@pytest.mark.parametrize("owner", ["ours", "a newer server"])
def test_main_says_why_it_stopped_and_removes_only_its_own_server_json(out, monkeypatch, capsys, owner):
    """A silent exit left the agent guessing; an old server deleted the record of the newer one."""
    monkeypatch.setattr(serve.webbrowser, "open", lambda url: False)

    def stop(srv, **kwargs):
        if owner != "ours":
            (out / "server.json").write_text(json.dumps({"pid": -1, "port": 1}), encoding="utf-8")
        return "round closed"

    monkeypatch.setattr(serve, "serve_until_idle", stop)
    assert serve.main([str(out), "--open"]) == 0
    err = capsys.readouterr().err
    assert "could not open a browser: give the person the URL" in err
    assert "show-me serve stopped: round closed" in err
    assert (out / "server.json").exists() is (owner != "ours")


def test_a_passerjack_round_is_refused(out, capsys):
    """serve.py served a PasserJack round's folder, so its answers went to a log nobody reads."""
    record = json.loads((out / "page.json").read_text(encoding="utf-8"))
    (out / "page.json").write_text(json.dumps({**record, "home": "passerjack"}), encoding="utf-8")
    assert serve.main([str(out)]) == 2
    assert "PasserJack round" in capsys.readouterr().err
    assert not (out / "server.json").exists()


def test_a_closed_round_is_refused_before_it_opens_a_tab(out, capsys, monkeypatch):
    """serve.py on a closed round wrote server.json, opened a browser tab and only then
    stopped, handing the person a dead page."""
    opened = []
    monkeypatch.setattr(serve.webbrowser, "open", opened.append)
    (out / "closed").write_text("", encoding="utf-8")
    assert serve.main([str(out), "--open"]) == 2
    assert "round closed" in capsys.readouterr().err
    assert opened == [] and not (out / "server.json").exists()


def test_alive_keeps_the_server_up_and_a_wrong_host_does_not(out):
    """An open page made no request while the person read it, so the server died under it;
    and a request with a wrong Host refreshed the idle clock before it was refused."""
    now = [0.0]
    with running(serve.ShowMeServer(out, idle_seconds=60, clock=lambda: now[0])) as srv:
        now[0] = 100.0
        status, _, body = request(srv.port, "GET", "/alive")
        assert (status, body, srv.last_seen) == (204, b"", 100.0)
        now[0] = 200.0
        assert request(srv.port, "GET", "/alive", host="evil.example")[0] == 403
        assert request(srv.port, "GET", "/", host="localhost")[0] == 403
        assert srv.last_seen == 100.0


def test_a_closed_round_answers_send_409_and_the_server_stops(server):
    """After rounds.py close, a Send was still taken and the server kept running to its idle end."""
    (server.folder / "closed").write_text("", encoding="utf-8")
    status, _, body = post(server, answer())
    assert (status, body) == (409, b"")
    assert not (server.folder / "answers.log").exists()
    assert request(server.port, "GET", "/")[0] == 200
    assert serve.serve_until_idle(server, tick=0.01) == "round closed"


def test_each_refusal_prints_one_line_without_the_token_or_the_body(server, capsys):
    """Refusals were silent (log_message was a no-op), so a broken Send left no trace; and a
    path the server does not know is the requester's own words, so it is never printed."""
    capsys.readouterr()
    body = json.dumps(answer(**{"else": "SECRET-BODY"})).encode()
    headers = {**good_headers(server), "Origin": "http://evil.example"}
    assert request(server.port, "POST", "/send", headers=headers, body=body)[0] == 403
    assert request(server.port, "GET", "/nope<b>?t=" + server.token)[0] == 404
    assert request(server.port, "PUT", "/")[0] == 501
    err = capsys.readouterr().err.splitlines()
    assert err == ["refused POST 403 wrong origin /send", "refused GET 404 not served other",
                   "refused PUT 501 Not Implemented /"]
    assert server.token not in "\n".join(err)


def test_two_sends_at_once_leave_answers_json_equal_to_the_last_log_line(server, monkeypatch):
    """Without a lock, Send A's answers.json write landed after Send B, so the page and the log disagreed."""
    original = serve.Path.write_text
    a_inside, b_done = threading.Event(), threading.Event()

    def write_text(self, *args, **kwargs):
        if self.name == "answers.json" and not a_inside.is_set():
            a_inside.set()
            b_done.wait(0.5)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(serve.Path, "write_text", write_text)
    first = threading.Thread(target=post, args=(server, answer(**{"else": "A"})))
    first.start()
    assert a_inside.wait(5)
    assert post(server, answer(**{"else": "B"}))[0] == 200
    b_done.set()
    first.join(5)
    last = (server.folder / "answers.log").read_text(encoding="utf-8").splitlines()[-1]
    assert (server.folder / "answers.json").read_text(encoding="utf-8").strip() == last


def test_every_image_kind_the_manifest_takes_is_served_with_its_type():
    """serve.py kept its own extension list, so a kind the manifest accepted could 404 on the page."""
    for suffix, kind in serve.IMAGE_KINDS.items():
        assert serve.served_paths([f"shots/a{suffix}"]) == {f"/shots/a{suffix}": f"shots/a{suffix}"}
        assert serve.TYPES[suffix] == serve.IMAGE_MIME[kind]


@pytest.fixture
def fresh(out):
    """A running server whose launch code no browser has used yet."""
    with running(serve.ShowMeServer(out, idle_seconds=600), logged_in=False) as srv:
        yield srv


def test_a_get_without_the_session_is_403_and_carries_no_token(fresh):
    """Defect: any local process could GET the page and its token with the right Host header."""
    status, headers, body = request(fresh.port, "GET", "/")
    assert status == 403 and headers["content-type"].startswith("text/html")
    assert fresh.token.encode() not in body
    assert b"opens only in the browser that opened its link first" in body
    assert request(fresh.port, "GET", "/index.html")[0] == 403


def test_the_launch_code_sets_the_cookie_once_and_then_the_page_serves(fresh):
    """Defect: any local process could GET the page and its token; the first browser now owns it.
    A 303 with the cookie kept a link clicked inside another site cross-site, so the browser
    held back the strict cookie: the launch answer is a page that reloads / from this origin."""
    status, headers, body = launch(fresh)
    assert status == 200 and "location" not in headers and fresh.token.encode() not in body
    assert b'http-equiv="refresh" content="0; url=/"' in body
    parts = [part.strip() for part in headers["set-cookie"].split(";")]
    assert parts[0] == f"show-me-{fresh.port}={fresh.session}"
    assert set(parts[1:]) == {"HttpOnly", "SameSite=Strict", "Path=/"}
    for path in ("/", f"/?k={fresh.launch_code}"):
        status, _, body = request(fresh.port, "GET", path, headers={"Cookie": parts[0]})
        assert status == 200 and f'content="{fresh.token}"' in body.decode("utf-8")


def test_a_second_browser_with_the_used_link_is_403(fresh, capsys):
    """Defect: any local process could GET the page and its token, even after the person opened it."""
    login(fresh)
    capsys.readouterr()
    status, _, body = launch(fresh)
    assert status == 403 and fresh.token.encode() not in body and "set-cookie" not in launch(fresh)[1]
    assert capsys.readouterr().err.splitlines() == ["refused GET 403 link used /"] * 2


@pytest.mark.parametrize("cookie", [
    None, "show-me-{port}=wrong", "show-me-1=" + "{session}",
    'show-me-{port}="{session}', "show-me-{port}={session}\xe9",
])
def test_a_wrong_code_or_a_bad_cookie_is_403_not_500(fresh, cookie):
    """Defect: any local process could GET the page and its token; a guessed code or a mangled
    cookie must be a plain 403, never a dead thread."""
    assert request(fresh.port, "GET", "/?k=wrong-code")[0] == 403
    headers = {} if cookie is None else {"Cookie": cookie.format(port=fresh.port, session=fresh.session)}
    status, _, body = request(fresh.port, "GET", "/", headers=headers)
    assert status == 403 and fresh.token.encode() not in body
    assert launch(fresh)[0] == 200, "a refused request used up the launch code"


@pytest.mark.parametrize("other", ["bad@key=1", "a b=1 2", 'x="open', "\xe9=\xe9", "path=/"])
def test_another_sites_odd_cookie_does_not_lock_the_person_out(server, other):
    """Defect: SimpleCookie drops the whole header at the first pair it dislikes, so any other
    site's cookie on 127.0.0.1 turned the person's own session into a 403."""
    for cookie in (f"{other}; {SESSIONS[server.port]}", f"{SESSIONS[server.port]}; {other}"):
        assert request(server.port, "GET", "/", headers={"Cookie": cookie})[0] == 200


def test_a_newer_server_for_the_round_stops_the_old_one(server):
    """Defect: a new link left the old server and its session alive for hours, so whoever used
    the first link kept the page and Send."""
    (server.folder / "server.json").write_text(json.dumps({"pid": os.getpid() + 1}), encoding="utf-8")
    assert serve.serve_until_idle(server, tick=0.01) == "superseded"


def test_every_other_route_needs_the_session_and_only_a_session_moves_the_idle_clock(out, capsys):
    """Defect: any local process could GET the page and its token, ping /alive to keep the
    server up forever, or reach the shots and /send without ever opening the link."""
    now = [0.0]
    with running(serve.ShowMeServer(out, idle_seconds=60, clock=lambda: now[0]), logged_in=False) as srv:
        now[0] = 50.0
        login(srv)
        assert srv.last_seen == 50.0
        now[0] = 100.0
        capsys.readouterr()
        body = json.dumps(answer()).encode()
        assert request(srv.port, "GET", "/alive", session=False)[0] == 403
        assert request(srv.port, "GET", "/shots/auth-retry-1.png", session=False)[0] == 403
        assert request(srv.port, "GET", "/", session=False)[0] == 403
        assert request(srv.port, "POST", "/send", headers=good_headers(srv), body=body, session=False)[0] == 403
        assert srv.last_seen == 50.0 and not (srv.folder / "answers.log").exists()
        assert "refused POST 403 no session /send" in capsys.readouterr().err
        assert request(srv.port, "GET", "/alive")[0] == 204 and srv.last_seen == 100.0
