"""GitHub Releases query and verified asset download for native bundles."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import ssl
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from jacked.atomic_io import replace_with_retry
from jacked.native_update import (
    ALLOWED_DOWNLOAD_HOSTS,
    GITHUB_REPO,
    SUMS_ASSET_NAME,
)
from jacked.native_update.bundle import (
    current_platform_tag,
    native_asset_name,
    validate_version_token,
)

logger = logging.getLogger(__name__)

# Shipped builds must leave this False. Tests and CI build-smoke verify it.
ALLOW_LOOPBACK = False

JSON_MAX_BYTES = 2 * 1024 * 1024
SUMS_MAX_BYTES = 256 * 1024
ASSET_MAX_BYTES = 250 * 1024 * 1024

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")


@dataclass(frozen=True)
class ReleaseInfo:
    """Release metadata required to download and verify one platform asset."""

    version: str
    tag: str
    sums_url: str
    asset_name: str
    asset_url: str
    asset_size: int | None = None
    html_url: str = ""


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse ``SHA256SUMS.txt`` lines into ``{filename: lowercase_sha256}``.

    Refuses malformed non-empty lines or duplicate filenames.

    >>> parse_sha256sums("a" * 64 + "  Jacked-Setup.exe\\n")
    {'Jacked-Setup.exe': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'}
    >>> parse_sha256sums("not-a-hash  foo\\n")
    Traceback (most recent call last):
    ...
    ValueError: malformed SHA256SUMS line
    """
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SUM_LINE_RE.fullmatch(line)
        if not match:
            raise ValueError("malformed SHA256SUMS line")
        digest = match.group(1).lower()
        name = Path(match.group(2).strip()).name
        if not name or name != match.group(2).strip() or not _HEX64_RE.fullmatch(digest):
            raise ValueError("malformed SHA256SUMS entry")
        if name in result:
            raise ValueError(f"duplicate SHA256SUMS entry: {name}")
        result[name] = digest
    return result


def _is_loopback_host(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def validate_download_url(url: str, *, allow_loopback: bool = False) -> str:
    """Verify URL uses HTTPS (or HTTP only when loopback allowed) on allowlisted hosts.

    >>> validate_download_url("https://github.com/jackneil/claude-jacked/releases/latest")
    'https://github.com/jackneil/claude-jacked/releases/latest'
    >>> validate_download_url("https://evil.example/payload.zip")
    Traceback (most recent call last):
    ...
    ValueError: disallowed download host
    """
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if allow_loopback and ALLOW_LOOPBACK:
        pass  # pragma: no cover
    if allow_loopback and _is_loopback_host(host) and parsed.scheme in ("http", "https"):
        return url
    if parsed.scheme != "https":
        raise ValueError("disallowed download scheme")
    if host not in ALLOWED_DOWNLOAD_HOSTS:
        raise ValueError("disallowed download host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("disallowed userinfo in URL")
    return url


class _PinnedHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce scheme and host allowlist on every redirect hop."""

    def __init__(self, *, allow_loopback: bool = False):
        super().__init__()
        self._allow_loopback = allow_loopback

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validate_download_url(resolved, allow_loopback=self._allow_loopback)
        next_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if next_req is not None:
            # Strip sensitive headers if crossing hosts.
            next_req.headers.pop("Authorization", None)
        return next_req


def _ssl_context() -> ssl.SSLContext:
    """Build TLS context anchored on certifi when available."""
    try:
        import certifi

        cafile = certifi.where()
        if cafile and os.path.isfile(cafile):
            return ssl.create_default_context(cafile=cafile)
    except Exception:
        pass
    return ssl.create_default_context()


def _build_opener(*, allow_loopback: bool = False) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = [
        _PinnedHostRedirectHandler(allow_loopback=allow_loopback),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    ]
    if allow_loopback:
        # Loopback mock servers bypass environment HTTP proxies cleanly.
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _read_bounded(url: str, *, limit: int, timeout: float, allow_loopback: bool) -> bytes:
    validate_download_url(url, allow_loopback=allow_loopback)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "claude-jacked-updater",
            "Accept": "application/vnd.github+json",
        },
    )
    opener = _build_opener(allow_loopback=allow_loopback)
    with opener.open(req, timeout=timeout) as resp:
        validate_download_url(resp.geturl(), allow_loopback=allow_loopback)
        content_len = resp.headers.get("Content-Length")
        if content_len:
            try:
                if int(content_len) > limit:
                    raise ValueError(f"response exceeds limit ({limit} bytes)")
            except ValueError as exc:
                if "exceeds limit" in str(exc):
                    raise
        chunks: list[bytes] = []
        total = 0
        while chunk := resp.read(min(65_536, limit + 1 - total)):
            total += len(chunk)
            if total > limit:
                raise ValueError(f"response exceeds limit ({limit} bytes)")
            chunks.append(chunk)
        return b"".join(chunks)


def _tag_to_version(tag: str) -> str:
    stripped = tag[1:] if tag.startswith("v") else tag
    return validate_version_token(stripped)


def get_latest_github_release(
    repo: str = GITHUB_REPO,
    timeout: float = 5.0,
    platform_tag: str | None = None,
    *,
    _base_url: str | None = None,
    _allow_loopback: bool = False,
) -> ReleaseInfo | None:
    """Query GitHub Releases ``latest``; return ReleaseInfo only if complete.

    Requires BOTH ``SHA256SUMS.txt`` and the platform asset to be published so
    a mid-upload release never triggers a failing update notification.
    """
    plat = platform_tag or current_platform_tag()
    if not plat:
        return None
    try:
        wanted_asset = native_asset_name(plat)
    except ValueError:
        return None

    allow_lb = bool(_allow_loopback and _base_url)
    url = (
        f"{_base_url.rstrip('/')}/latest.json"
        if _base_url
        else f"https://api.github.com/repos/{repo}/releases/latest"
    )
    try:
        raw = _read_bounded(url, limit=JSON_MAX_BYTES, timeout=timeout, allow_loopback=allow_lb)
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        logger.debug("GitHub release check failed: %s", type(exc).__name__)
        return None

    if not isinstance(data, dict) or data.get("draft"):
        return None
    tag = str(data.get("tag_name") or "")
    try:
        version = _tag_to_version(tag)
    except ValueError:
        return None

    assets = data.get("assets")
    if not isinstance(assets, list):
        return None
    by_name = {
        a.get("name"): a
        for a in assets
        if isinstance(a, dict) and isinstance(a.get("name"), str)
    }
    sums_asset = by_name.get(SUMS_ASSET_NAME)
    plat_asset = by_name.get(wanted_asset)
    if not sums_asset or not plat_asset:
        return None

    sums_url = str(sums_asset.get("browser_download_url") or "")
    asset_url = str(plat_asset.get("browser_download_url") or "")
    try:
        validate_download_url(sums_url, allow_loopback=allow_lb)
        validate_download_url(asset_url, allow_loopback=allow_lb)
    except ValueError:
        return None

    raw_size = plat_asset.get("size")
    asset_size = int(raw_size) if isinstance(raw_size, int) and raw_size > 0 else None
    return ReleaseInfo(
        version=version,
        tag=tag,
        sums_url=sums_url,
        asset_name=wanted_asset,
        asset_url=asset_url,
        asset_size=asset_size,
        html_url=str(data.get("html_url") or ""),
    )


# The real probe, for tests: tests/conftest.py stubs get_latest_github_release.
_get_latest_github_release_impl = get_latest_github_release


def download_verified_asset(
    release: ReleaseInfo,
    dest_dir: Path,
    *,
    timeout: float = 120.0,
    _allow_loopback: bool = False,
) -> Path:
    """Download ``SHA256SUMS.txt`` and *release.asset_name*, verifying SHA-256."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    sums_bytes = _read_bounded(
        release.sums_url,
        limit=SUMS_MAX_BYTES,
        timeout=min(timeout, 30.0),
        allow_loopback=_allow_loopback,
    )
    sums = parse_sha256sums(sums_bytes.decode("utf-8"))
    expected = sums.get(release.asset_name)
    if not expected:
        raise ValueError(f"{SUMS_ASSET_NAME} is missing checksum for {release.asset_name}")

    validate_download_url(release.asset_url, allow_loopback=_allow_loopback)
    req = urllib.request.Request(
        release.asset_url,
        headers={"User-Agent": "claude-jacked-updater"},
    )
    opener = _build_opener(allow_loopback=_allow_loopback)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{release.asset_name}.", dir=dest_dir)
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    total = 0
    try:
        with os.fdopen(fd, "wb") as out_fh:
            with opener.open(req, timeout=timeout) as resp:
                validate_download_url(resp.geturl(), allow_loopback=_allow_loopback)
                while chunk := resp.read(min(131_072, ASSET_MAX_BYTES + 1 - total)):
                    total += len(chunk)
                    if total > ASSET_MAX_BYTES:
                        raise ValueError("asset exceeds maximum allowed download size")
                    hasher.update(chunk)
                    out_fh.write(chunk)
                out_fh.flush()
                os.fsync(out_fh.fileno())
        actual = hasher.hexdigest().lower()
        if actual != expected:
            raise ValueError(
                f"checksum mismatch for {release.asset_name}: expected {expected}, got {actual}"
            )
        final_path = dest_dir / release.asset_name
        replace_with_retry(tmp_path, final_path)
        return final_path
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
