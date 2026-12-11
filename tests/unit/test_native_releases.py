"""Unit tests for jacked.native_update.releases."""

from __future__ import annotations

import hashlib
import http.server
import json
import threading
from functools import partial
from pathlib import Path

import pytest

from jacked.native_update import releases


def test_allow_loopback_is_false_in_shipped_code():
    assert releases.ALLOW_LOOPBACK is False


def test_parse_sha256sums_valid_and_rejects_bad():
    h1 = "a" * 64
    h2 = "B" * 64
    parsed = releases.parse_sha256sums(f"# comment\n{h1}  Jacked-Setup.exe\n{h2} *jacked-linux-x64.tar.gz\n")
    assert parsed == {
        "Jacked-Setup.exe": h1,
        "jacked-linux-x64.tar.gz": "b" * 64,
    }
    with pytest.raises(ValueError):
        releases.parse_sha256sums(f"{h1}  foo\n{h1}  foo\n")
    with pytest.raises(ValueError):
        releases.parse_sha256sums(f"{h1}  ../evil.exe\n")
    with pytest.raises(ValueError):
        releases.parse_sha256sums("short  Jacked-Setup.exe\n")


def test_validate_download_url_allowlist():
    releases.validate_download_url("https://github.com/jackneil/claude-jacked/releases/latest")
    releases.validate_download_url("https://objects.githubusercontent.com/github-production-release-asset/1")
    for bad in (
        "http://github.com/jackneil/claude-jacked/releases/latest",
        "https://evil.com/Jacked-Setup.exe",
        "file:///etc/passwd",
        "https://user:pass@github.com/foo",
    ):
        with pytest.raises(ValueError):
            releases.validate_download_url(bad)


def _start_server(directory: Path):
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

    handler = partial(QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_get_latest_github_release_requires_both_sums_and_asset(tmp_path):
    server = _start_server(tmp_path)
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        # Missing SHA256SUMS.txt -> returns None (no phantom badge)
        (tmp_path / "latest.json").write_text(
            json.dumps({
                "tag_name": "v0.118.0",
                "assets": [
                    {"name": "Jacked-windows-x64.zip", "browser_download_url": f"{base}/Jacked-windows-x64.zip", "size": 10},
                ],
            }),
            encoding="utf-8",
        )
        assert releases._get_latest_github_release_impl(
            platform_tag="windows-x64", _base_url=base, _allow_loopback=True
        ) is None

        # Both present -> returns ReleaseInfo
        (tmp_path / "latest.json").write_text(
            json.dumps({
                "tag_name": "v0.118.0",
                "html_url": "https://github.com/jackneil/claude-jacked/releases/tag/v0.118.0",
                "assets": [
                    {"name": "SHA256SUMS.txt", "browser_download_url": f"{base}/SHA256SUMS.txt", "size": 100},
                    {"name": "Jacked-windows-x64.zip", "browser_download_url": f"{base}/Jacked-windows-x64.zip", "size": 12},
                ],
            }),
            encoding="utf-8",
        )
        info = releases._get_latest_github_release_impl(
            platform_tag="windows-x64", _base_url=base, _allow_loopback=True
        )
        assert info is not None
        assert info.version == "0.118.0"
        assert info.asset_name == "Jacked-windows-x64.zip"
    finally:
        server.shutdown()


def test_download_verified_asset_succeeds_and_rejects_mismatch(tmp_path):
    serve_dir = tmp_path / "serve"
    dest_dir = tmp_path / "dest"
    serve_dir.mkdir()
    payload = b"hello jacked native bundle payload"
    digest = hashlib.sha256(payload).hexdigest()
    (serve_dir / "Jacked-windows-x64.zip").write_bytes(payload)
    (serve_dir / "SHA256SUMS.txt").write_text(f"{digest}  Jacked-windows-x64.zip\n", encoding="utf-8")

    server = _start_server(serve_dir)
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        rel = releases.ReleaseInfo(
            version="0.118.0",
            tag="v0.118.0",
            sums_url=f"{base}/SHA256SUMS.txt",
            asset_name="Jacked-windows-x64.zip",
            asset_url=f"{base}/Jacked-windows-x64.zip",
        )
        out = releases.download_verified_asset(rel, dest_dir, _allow_loopback=True)
        assert out.read_bytes() == payload

        # Corrupt the payload without updating SHA256SUMS.txt
        (serve_dir / "Jacked-windows-x64.zip").write_bytes(b"tampered")
        with pytest.raises(ValueError, match="checksum mismatch"):
            releases.download_verified_asset(rel, dest_dir / "bad", _allow_loopback=True)
        # Ensure no temp residue remains in bad dest dir
        assert list((dest_dir / "bad").iterdir()) == []
    finally:
        server.shutdown()


def test_redirect_to_disallowed_host_is_refused():
    class RedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "https://evil.example/payload.zip")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with pytest.raises(ValueError, match="disallowed download host"):
            releases._read_bounded(f"{base}/latest.json", limit=1024, timeout=2.0, allow_loopback=True)
    finally:
        server.shutdown()
