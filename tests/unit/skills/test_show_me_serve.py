"""The /show-me local server (AC5), driven with raw requests on a loopback port.

The only real process is this in-process server thread on port 0.
"""

from __future__ import annotations

import http.client
import json
import re
import threading

import pytest

from tests.unit.skills.test_show_me_build import run_build
from tests.unit.skills.test_show_me_manifest import decide, sample_folder

import serve  # noqa: E402  (SCRIPTS is on sys.path through the imports above)


def request(port: int, method: str, path: str, *, headers: dict | None = None,
            body: bytes | None = None, host: str | None = None, length: int | None = None):
    """One raw request; returns (status, headers, body)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", f"127.0.0.1:{port}" if host is None else host)
    for name, value in (headers or {}).items():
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


@pytest.fixture
def server(out):
    srv = serve.ShowMeServer(out, idle_seconds=600)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()
    thread.join(5)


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
    for path in ("/", "/nope", "/shots/auth-retry-1.png"):
        headers = request(server.port, "GET", path)[1]
        assert headers["referrer-policy"] == "no-referrer", path
        assert headers["cache-control"] == "no-store", path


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

    monkeypatch.setattr(serve, "serve_until_idle", stop_at_once)
    assert serve.main([str(out), "--open", "--idle-minutes", "1"]) == 0
    url = capsys.readouterr().out.strip().splitlines()[0]
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/", url)
    assert opened == [url] and seen["port"] == int(url.rsplit(":", 1)[1].strip("/")) and seen["pid"] > 0
