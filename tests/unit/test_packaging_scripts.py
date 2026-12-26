"""Unit tests for native packaging scripts, manifests, and installer templates."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_DIR = REPO_ROOT / "packaging"


def _load_script(rel_path: str, module_name: str):
    path = PACKAGING_DIR / rel_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_python_standalone_manifest_pins_all_four_platforms():
    manifest = json.loads((PACKAGING_DIR / "python-standalone.json").read_text(encoding="utf-8"))
    assert manifest["python_version"].startswith("3.11.")
    platforms = manifest["platforms"]
    assert set(platforms) == {"windows-x64", "macos-arm64", "linux-x64", "linux-arm64"}
    for tag, entry in platforms.items():
        assert entry["url"].startswith("https://github.com/astral-sh/python-build-standalone/releases/download/"), tag
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), tag
        assert entry["filename"].endswith(".tar.gz"), tag


def test_sums_write_sums_happy_path_and_strict_checks(tmp_path):
    sums_mod = _load_script("sums.py", "_jacked_packaging_sums")
    for name in sums_mod.ALL_RELEASE_ASSETS:
        (tmp_path / name).write_bytes(f"payload:{name}\n".encode("utf-8"))

    out = sums_mod.write_sums(tmp_path)
    assert out == tmp_path / "SHA256SUMS.txt"
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(sums_mod.ALL_RELEASE_ASSETS)
    for line in lines:
        digest, fname = line.split("  ", 1)
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert fname in sums_mod.ALL_RELEASE_ASSETS

    with pytest.raises(FileExistsError):
        sums_mod.write_sums(tmp_path)

    out.unlink()
    (tmp_path / "unexpected.txt").write_text("bad", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected"):
        sums_mod.write_sums(tmp_path)
    (tmp_path / "unexpected.txt").unlink()

    (tmp_path / "install.sh").unlink()
    with pytest.raises(FileNotFoundError, match="missing"):
        sums_mod.write_sums(tmp_path)


def test_icons_generates_ico_iconset_and_png(tmp_path):
    icons_mod = _load_script("icons.py", "_jacked_packaging_icons")
    ico = icons_mod.make_ico(icons_mod.DEFAULT_SRC, tmp_path / "Jacked.ico")
    assert ico.is_file() and ico.stat().st_size > 0

    iconset = icons_mod.make_iconset(icons_mod.DEFAULT_SRC, tmp_path / "Jacked.iconset")
    assert (iconset / "icon_16x16.png").is_file()
    assert (iconset / "icon_512x512@2x.png").is_file()

    png = icons_mod.make_png(icons_mod.DEFAULT_SRC, tmp_path / "jacked.png")
    assert png.is_file() and png.stat().st_size > 0
    # Verify rendered PNG keeps both dark badge pixels and green foreground silhouette pixels.
    from PIL import Image

    with Image.open(png) as rendered:
        raw_colors = rendered.convert("RGB").getcolors(maxcolors=65536) or []
        colors = {rgb for _count, rgb in raw_colors}
    assert len(colors) >= 2 and (22, 27, 34) in colors and (34, 197, 94) in colors


def test_build_bundle_version_and_split_rumps_requirement(tmp_path):
    bb = _load_script("build_bundle.py", "_jacked_packaging_build_bundle")
    ver = bb.read_repo_version(REPO_ROOT)
    assert re.fullmatch(r"[0-9A-Za-z._+-]+", ver)

    proc = subprocess.run(
        [sys.executable, str(PACKAGING_DIR / "build_bundle.py"), "--print-version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == ver

    req = tmp_path / "reqs.txt"
    req.write_text(
        "click==8.5.0 \\\n"
        "    --hash=sha256:aaaa\n"
        "rumps==0.4.0 ; sys_platform == 'darwin' \\\n"
        "    --hash=sha256:bbbb \\\n"
        "    --hash=sha256:cccc\n"
        "    # via claude-jacked\n"
        "rich==14.0.0 \\\n"
        "    --hash=sha256:dddd\n",
        encoding="utf-8",
    )
    bin_req = tmp_path / "bin.txt"
    sdist_req = tmp_path / "sdist.txt"
    bb._split_rumps_requirement(req, bin_req, sdist_req)
    bin_text = bin_req.read_text(encoding="utf-8")
    sdist_text = sdist_req.read_text(encoding="utf-8")
    assert "click==8.5.0" in bin_text
    assert "rich==14.0.0" in bin_text
    assert "rumps==" not in bin_text
    assert "rumps==0.4.0" in sdist_text
    assert "--hash=sha256:cccc" in sdist_text
    assert "rich==14.0.0" not in sdist_text


def test_installer_iss_and_linux_install_sh_safety_invariants():
    iss = (PACKAGING_DIR / "windows" / "installer.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert "RedirectionGuard=no" in iss  # else Jacked cannot follow Codex's own folder links
    assert "ChangesEnvironment=yes" in iss
    assert "{localappdata}\\Jacked" in iss
    assert "\u2014" not in iss

    install_sh = (PACKAGING_DIR / "linux" / "install.sh").read_text(encoding="utf-8")
    assert "SHA256SUMS.txt" in install_sh
    assert "validate_token" in install_sh
    assert "Icon=$INSTALL_ROOT/current/share/jacked.png" in install_sh
    assert "service preflight" in install_sh

    win_c = (PACKAGING_DIR / "launchers" / "win_launcher.c").read_text(encoding="utf-8")
    assert "FILE_ATTRIBUTE_REPARSE_POINT" in win_c
    assert "dir_is_safe" in win_c
    assert "validate_version_token" in win_c

    mac_c = (PACKAGING_DIR / "launchers" / "mac_launcher.c").read_text(encoding="utf-8")
    assert 'strcmp(base, "Jacked")' in mac_c
