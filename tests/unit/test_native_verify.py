"""Unit tests for jacked.native_update.verify."""

from __future__ import annotations

import io
import json
import plistlib
import stat
import subprocess
import sys
import tarfile
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from jacked.native_update import verify


def test_safe_extract_zip_blocks_zip_slip_and_symlinks(tmp_path):
    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as zf:
        zf.writestr("runtime/hello.txt", b"ok")
    out = verify.safe_extract_zip(good, tmp_path / "out_good")
    assert (out / "runtime" / "hello.txt").read_bytes() == b"ok"

    slip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip, "w") as zf:
        zf.writestr("../../outside.txt", b"bad")
    with pytest.raises(ValueError, match="traversal"):
        verify.safe_extract_zip(slip, tmp_path / "out_slip")

    sym = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym, "w") as zf:
        zi = zipfile.ZipInfo("link")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, b"/etc/passwd")
    with pytest.raises(ValueError, match="symlinks are refused"):
        verify.safe_extract_zip(sym, tmp_path / "out_sym")


def test_safe_extract_tar_gz_blocks_traversal_and_escaping_symlink(tmp_path):
    good = tmp_path / "good.tar.gz"
    with tarfile.open(good, "w:gz") as tf:
        data = b"hello"
        ti = tarfile.TarInfo("0.118.0/bin/jacked")
        ti.size = len(data)
        ti.mode = 0o755
        tf.addfile(ti, io.BytesIO(data))
    out = verify.safe_extract_tar_gz(good, tmp_path / "tar_good")
    assert (out / "0.118.0" / "bin" / "jacked").read_bytes() == b"hello"

    escape_sym = tmp_path / "escape.tar.gz"
    with tarfile.open(escape_sym, "w:gz") as tf:
        ti = tarfile.TarInfo("0.118.0/link")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "../../../../etc/passwd"
        tf.addfile(ti)
    with pytest.raises(ValueError):
        verify.safe_extract_tar_gz(escape_sym, tmp_path / "tar_escape")


def test_verify_windows_signature_modes(tmp_path):
    target = tmp_path / "jacked.exe"
    target.write_bytes(b"mz")
    # Unsigned permitted when require_signature=False
    res = verify.verify_windows_signature(target, require_signature=False)
    assert res.ok and res.mode == "checksum-only"

    # Valid signature with wrong CN is rejected when require_signature=True
    with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"status": "Valid", "subject": "CN=Other Corp"}))):
        bad = verify.verify_windows_signature(target, require_signature=True)
        assert not bad.ok and "unexpected signer" in bad.reason

    # Valid signature with prefix-spoofed CN is rejected by exact RDN boundary check
    with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"status": "Valid", "subject": "CN=JackMD LLC Holdings, O=Attacker"}))):
        spoofed = verify.verify_windows_signature(target, require_signature=True)
        assert not spoofed.ok and "unexpected signer" in spoofed.reason

    # Valid signature with expected publisher passes
    with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"status": "Valid", "subject": "CN=JackMD LLC, O=JackMD LLC"}))):
        ok = verify.verify_windows_signature(target, require_signature=True)
        assert ok.ok and ok.mode == "authenticode"


def test_verify_windows_bundle_signatures_checks_runtime_and_launchers(tmp_path):
    (tmp_path / "runtime").mkdir()
    (tmp_path / "bin").mkdir()
    (tmp_path / "runtime" / "python.exe").write_bytes(b"py")
    (tmp_path / "bin" / "jacked.exe").write_bytes(b"cli")
    (tmp_path / "bin" / "jackedw.exe").write_bytes(b"gui")

    # Fails if runtime/python.exe is unsigned even when bin/jacked.exe is validly signed.
    def _fake_sig(path, **_kw):
        if path.name == "python.exe":
            return verify.VerifyResult(False, "authenticode", "signature status is NotSigned")
        return verify.VerifyResult(True, "authenticode", "CN=JackMD LLC")

    with patch("jacked.native_update.verify.verify_windows_signature", side_effect=_fake_sig):
        res = verify.verify_windows_bundle_signatures(tmp_path, require_signature=True)
    assert not res.ok and "NotSigned" in res.reason


def test_verify_macos_app_bundle_id_and_signature(tmp_path):
    app = tmp_path / "Jacked.app"
    (app / "Contents").mkdir(parents=True)
    plist_path = app / "Contents" / "Info.plist"
    plist_path.write_bytes(plistlib.dumps({"CFBundleIdentifier": "wrong.id"}))
    assert not verify.verify_macos_app(app, require_signature=False).ok

    plist_path.write_bytes(plistlib.dumps({"CFBundleIdentifier": "ai.hank.jacked"}))
    ok_unsigned = verify.verify_macos_app(app, require_signature=False)
    assert ok_unsigned.ok and ok_unsigned.mode == "checksum-only"

    with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
        ok_signed = verify.verify_macos_app(app, require_signature=True)
        assert ok_signed.ok and ok_signed.mode == "codesign"

    with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="invalid")):
        bad_signed = verify.verify_macos_app(app, require_signature=True)
        assert not bad_signed.ok


@pytest.mark.skipif(sys.platform != "darwin", reason="csreq ships with macOS")
def test_macos_requirement_compiles_as_literal_source(tmp_path):
    """codesign -R reads a bare argument as a requirements FILE, so a pin that
    is not literal source refuses every signed update. csreq parses the
    argument by the same rule and needs no signed app."""
    compiled = tmp_path / "requirement.bin"
    proc = subprocess.run(
        ["/usr/bin/csreq", "-r", verify.macos_requirement(), "-b", str(compiled)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert compiled.stat().st_size > 0
