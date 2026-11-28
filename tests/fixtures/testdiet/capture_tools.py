"""The toolchain of a capture: exact tool versions, verified downloads and the installs (capture.py).

A move from ``capture.py`` (round 3 of the Task 2 fixes, R3-8: the script
passed the 500-line limit). Each tool and each package was published 14
days or more before the capture date (``CUTOFF``). The release binaries of
``gotestsum`` and ``cargo-nextest`` are checked against their published
SHA-256. Nothing is installed outside the temporary folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

# Exact versions, with the publish date of each one (from the registry).
PYTHON_PACKAGES = {
    "pytest": ("9.2.0", "2026-10-27"),
    "pytest-rerunfailures": ("16.7", "2026-09-17"),
}
NPM_PACKAGES = {
    "vitest": ("5.1.0", "2026-11-02"),
    "jest": ("30.5.2", "2026-09-18"),
    "jest-junit": ("17.0.0", "2026-04-24"),
    "@playwright/test": ("1.65.0", "2026-11-05"),
}
GOTESTSUM = ("1.13.0", "2025-09-11")
# No package (direct or transitive) published after this date is installed:
# npm install --before and uv pip install --exclude-newer. It is 14 days
# before the capture date of 2026-11-26.
CUTOFF = "2026-11-12"
NEXTEST = ("0.9.151", "2026-11-03")


class CaptureError(RuntimeError):
    """A step of the capture failed. The message says which step."""


def run_command(argv: list[str], cwd: Path, env: dict[str, str], *, check: bool = True) -> subprocess.CompletedProcess:
    """Run one command. Return the result. Raise CaptureError when check is on and it fails."""
    proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL)
    if check and proc.returncode != 0:
        raise CaptureError(
            f"{' '.join(argv)} exited {proc.returncode}\n"
            f"{proc.stdout.decode(errors='replace')}\n{proc.stderr.decode(errors='replace')}"
        )
    return proc


def _download(url: str, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / url.rsplit("/", 1)[1]
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 (fixed https URL)
        target.write_bytes(response.read())
    return target


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract(archive: Path, member_name: str, bin_dir: Path) -> Path:
    with tarfile.open(archive) as tar:
        member = next((m for m in tar.getmembers() if Path(m.name).name == member_name and m.isfile()), None)
        if member is None:
            raise CaptureError(f"{archive.name} has no file {member_name}")
        tar.extract(member, archive.parent / "x", filter="data")
    binary = bin_dir / member_name
    shutil.copyfile(archive.parent / "x" / member.name, binary)
    binary.chmod(0o755)
    return binary


def _platform_keys() -> tuple[str, str]:
    """The release asset names of gotestsum and cargo-nextest for this system."""
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin":
        return (f"darwin_{'arm64' if machine == 'arm64' else 'amd64'}", "universal-apple-darwin")
    if system == "Linux" and machine in ("x86_64", "amd64"):
        return ("linux_amd64", "x86_64-unknown-linux-gnu")
    if system == "Linux" and machine in ("aarch64", "arm64"):
        return ("linux_arm64", "aarch64-unknown-linux-gnu")
    raise CaptureError(f"no release binary is set for {system} {machine}")


def install_gotestsum(tmp: Path, bin_dir: Path) -> dict:
    version = GOTESTSUM[0]
    key = _platform_keys()[0]
    base = f"https://github.com/gotestyourself/gotestsum/releases/download/v{version}"
    archive = _download(f"{base}/gotestsum_{version}_{key}.tar.gz", tmp / "dl-gotestsum")
    sums = _download(f"{base}/gotestsum-{version}-checksums.txt", tmp / "dl-gotestsum-sums")
    expected = {line.split()[1]: line.split()[0] for line in sums.read_text().splitlines() if line.strip()}
    actual = _sha256(archive)
    if expected.get(archive.name) != actual:
        raise CaptureError(f"checksum of {archive.name} does not match the published value")
    _extract(archive, "gotestsum", bin_dir)
    return {"version": version, "published": GOTESTSUM[1], "asset": archive.name, "sha256": actual}


def install_nextest(tmp: Path, bin_dir: Path) -> dict:
    version = NEXTEST[0]
    key = _platform_keys()[1]
    base = f"https://github.com/nextest-rs/nextest/releases/download/cargo-nextest-{version}"
    name = f"cargo-nextest-{version}-{key}.tar.gz"
    archive = _download(f"{base}/{name}", tmp / "dl-nextest")
    sums = _download(f"{base}/cargo-nextest-{version}-{key}.sha256", tmp / "dl-nextest-sums")
    expected = sums.read_text().split()[0]
    actual = _sha256(archive)
    if expected != actual:
        raise CaptureError(f"checksum of {name} does not match the published value")
    _extract(archive, "cargo-nextest", bin_dir)
    return {"version": version, "published": NEXTEST[1], "asset": name, "sha256": actual}


def install_python(tmp: Path, env: dict[str, str]) -> tuple[Path, dict]:
    venv = tmp / "venv"
    run_command(["uv", "venv", "--quiet", str(venv)], tmp, env)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    pins = [f"{name}=={version}" for name, (version, _) in PYTHON_PACKAGES.items()]
    run_command(["uv", "pip", "install", "--quiet", "--exclude-newer", f"{CUTOFF}T00:00:00Z",
          "--python", str(python), *pins], tmp, env)
    py_version = run_command([str(python), "-c", "import sys; print(sys.version.split()[0])"], tmp, env)
    return python, {"python": py_version.stdout.decode().strip()}


def write_package_json(work: Path, names: list[str]) -> None:
    manifest = {
        "name": "testdiet-sample",
        "private": True,
        "devDependencies": {name: NPM_PACKAGES[name][0] for name in names},
    }
    (work / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="")


NPM_INSTALL = ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", "--save-exact",
               f"--before={CUTOFF}"]
