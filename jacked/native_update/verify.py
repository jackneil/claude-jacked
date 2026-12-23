"""Archive safety extraction and platform signature verification."""

from __future__ import annotations

import json
import os
import plistlib
import re
import stat
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from jacked.native_update import MAC_BUNDLE_ID, MAC_TEAM_ID, WINDOWS_PUBLISHER
from jacked.winproc import system_program

_MAX_ARCHIVE_FILES = 35_000
_MAX_ARCHIVE_BYTES = 1_200_000_000


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of a bundle/executable verification check."""

    ok: bool
    mode: str
    reason: str = ""


def _safe_member_target(dest_root: Path, member_name: str) -> Path:
    """Resolve *member_name* under *dest_root* or raise on traversal."""
    normalized = member_name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise ValueError(f"unsafe archive path: {member_name}")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError(f"path traversal in archive member: {member_name}")
    target = (dest_root / Path(*parts)).resolve()
    root_resolved = dest_root.resolve()
    target.relative_to(root_resolved)
    return target


def safe_extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    max_files: int = _MAX_ARCHIVE_FILES,
    max_bytes: int = _MAX_ARCHIVE_BYTES,
) -> Path:
    """Extract a zip safely, blocking Zip Slip, symlinks, and bombs."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = dest_dir.resolve()
    total_bytes = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ValueError(f"archive has too many files ({len(infos)})")
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f"zip symlinks are refused: {info.filename}")
            if info.file_size > max_bytes:
                raise ValueError(f"member exceeds size limit: {info.filename}")
            target = _safe_member_target(root_resolved, info.filename)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                while chunk := src.read(131_072):
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise ValueError("archive uncompressed size exceeds limit")
                    dst.write(chunk)
    return dest_dir


def _link_target_within_root(target_dir: Path, linkname: str, root_resolved: Path) -> None:
    """Validate that a POSIX symlink/hardlink target cannot escape *root_resolved*."""
    if os.path.isabs(linkname):
        raise ValueError(f"absolute link target refused: {linkname}")
    resolved = (target_dir / linkname).resolve()
    resolved.relative_to(root_resolved)


def safe_extract_tar_gz(
    tar_path: Path,
    dest_dir: Path,
    *,
    max_files: int = _MAX_ARCHIVE_FILES,
    max_bytes: int = _MAX_ARCHIVE_BYTES,
) -> Path:
    """Extract a ``.tar.gz`` safely, blocking traversal, devices, and escaping links."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = dest_dir.resolve()
    total_bytes = 0
    count = 0
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf:
            count += 1
            if count > max_files:
                raise ValueError(f"archive has too many entries ({count})")
            target = _safe_member_target(root_resolved, member.name)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if member.issym():
                _link_target_within_root(target.parent, member.linkname, root_resolved)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.symlink(member.linkname, target)
                continue
            if member.islnk():
                link_target = _safe_member_target(root_resolved, member.linkname)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.link(link_target, target)
                continue
            if not member.isreg():
                raise ValueError(f"special archive member refused: {member.name}")
            if member.size > max_bytes:
                raise ValueError(f"member exceeds size limit: {member.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(target, "wb") as dst:
                while chunk := src.read(131_072):
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise ValueError("archive uncompressed size exceeds limit")
                    dst.write(chunk)
            if os.name == "posix" and member.mode:
                os.chmod(target, (member.mode & 0o755) | 0o600)
    return dest_dir


def verify_windows_signature(
    path: Path,
    *,
    expected_publisher: str = WINDOWS_PUBLISHER,
    require_signature: bool = False,
) -> VerifyResult:
    """Verify Authenticode publisher signature when *require_signature* is True."""
    if not require_signature:
        return VerifyResult(True, "checksum-only", "Authenticode enforcement disabled")
    if not path.is_file():
        return VerifyResult(False, "authenticode", f"missing target: {path.name}")
    ps = system_program("powershell")
    script = (
        "$sig = Get-AuthenticodeSignature -LiteralPath $env:JACKED_VERIFY_TARGET; "
        "$sub = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }; "
        "[pscustomobject]@{ status = [string]$sig.Status; subject = $sub } | ConvertTo-Json -Compress"
    )
    env = {**os.environ, "JACKED_VERIFY_TARGET": str(path)}
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return VerifyResult(False, "authenticode", f"signature check failed: {type(exc).__name__}")
    if proc.returncode != 0:
        return VerifyResult(False, "authenticode", f"powershell exited {proc.returncode}")
    try:
        data = json.loads(proc.stdout.strip() or "{}")
    except ValueError:
        return VerifyResult(False, "authenticode", "unparseable Authenticode response")
    status_val = str(data.get("status") or "")
    subject = str(data.get("subject") or "")
    if status_val != "Valid":
        return VerifyResult(False, "authenticode", f"signature status is {status_val or 'Unknown'}")
    if not re.search(rf"(?:^|,\s*)CN={re.escape(expected_publisher)}(?=,|$)", subject):
        return VerifyResult(False, "authenticode", "unexpected signer subject")
    return VerifyResult(True, "authenticode", subject)


def verify_windows_bundle_signatures(
    bundle_dir: Path,
    *,
    expected_publisher: str = WINDOWS_PUBLISHER,
    require_signature: bool = False,
) -> VerifyResult:
    """Verify Authenticode across all critical PE binaries in a staged Windows bundle."""
    if not require_signature:
        return VerifyResult(True, "checksum-only", "Authenticode enforcement disabled")

    targets: list[Path] = [bundle_dir / "runtime" / "python.exe"]
    pyw = bundle_dir / "runtime" / "pythonw.exe"
    if pyw.is_file():
        targets.append(pyw)
    for exe_name in ("jacked.exe", "jackedw.exe"):
        candidate = bundle_dir / "bin" / exe_name
        if candidate.is_file():
            targets.append(candidate)
    runtime_dir = bundle_dir / "runtime"
    if runtime_dir.is_dir():
        targets.extend(sorted(runtime_dir.glob("*.dll")))

    seen: set[Path] = set()
    last_ok = VerifyResult(True, "authenticode", "")
    for target in targets:
        if target in seen:
            continue
        seen.add(target)
        res = verify_windows_signature(
            target,
            expected_publisher=expected_publisher,
            require_signature=require_signature,
        )
        if not res.ok:
            return res
        last_ok = res
    return last_ok


def macos_requirement(bundle_id: str = MAC_BUNDLE_ID, team_id: str = MAC_TEAM_ID) -> str:
    """Return the ``codesign -R`` argument that pins a Developer ID build.

    ``codesign`` and ``csreq`` read a bare argument as a FILE of requirements;
    literal source text must start with ``=``. The two certificate fields are
    Apple's Developer ID intermediate and Developer ID Application leaf.

    >>> macos_requirement("ai.example.app", "TEAM123456")[:42]
    '=identifier "ai.example.app" and anchor ap'
    >>> 'certificate leaf[subject.OU] = "TEAM123456"' in macos_requirement("a.b", "TEAM123456")
    True
    """
    return (
        f'=identifier "{bundle_id}" and anchor apple generic '
        "and certificate 1[field.1.2.840.113635.100.6.2.6] exists "
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] exists "
        f'and certificate leaf[subject.OU] = "{team_id}"'
    )


def verify_macos_app(
    app_path: Path,
    *,
    team_id: str = MAC_TEAM_ID,
    bundle_id: str = MAC_BUNDLE_ID,
    require_signature: bool = False,
) -> VerifyResult:
    """Verify macOS ``.app`` bundle ID and, when required, Developer ID codesign."""
    plist_path = app_path / "Contents" / "Info.plist"
    try:
        plist = plistlib.loads(plist_path.read_bytes())
    except (OSError, ValueError) as exc:
        return VerifyResult(False, "macos-app", f"unreadable Info.plist: {type(exc).__name__}")
    actual_id = plist.get("CFBundleIdentifier")
    if actual_id != bundle_id:
        return VerifyResult(False, "macos-app", f"unexpected bundle id: {actual_id!r}")
    if not require_signature:
        return VerifyResult(True, "checksum-only", "Developer ID enforcement disabled")

    codesign_bin = "/usr/bin/codesign"
    try:
        deep = subprocess.run(
            [codesign_bin, "--verify", "--deep", "--strict", str(app_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if deep.returncode != 0:
            return VerifyResult(False, "codesign", "codesign deep verification failed")
        pinned = subprocess.run(
            [codesign_bin, "--verify", "-R", macos_requirement(bundle_id, team_id), str(app_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if pinned.returncode != 0:
            return VerifyResult(False, "codesign", "codesign team/bundle requirement failed")
    except (OSError, subprocess.SubprocessError) as exc:
        return VerifyResult(False, "codesign", f"codesign failed: {type(exc).__name__}")
    return VerifyResult(True, "codesign", f"{bundle_id} ({team_id})")
