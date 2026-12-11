"""Build a self-contained native claude-jacked runtime bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = Path(__file__).resolve().parent / "python-standalone.json"
ALLOWED_RUNTIME_HOST = "github.com"

_PRUNE_STDLIB_DIRS = ("test", "idlelib", "tkinter", "turtledemo", "ensurepip")


def read_repo_version(repo_root: Path = REPO_ROOT) -> str:
    """Parse ``__version__`` from ``jacked/__init__.py`` without importing it."""
    text = (repo_root / "jacked" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*["\']([0-9A-Za-z._+-]+)["\']', text, re.M)
    if not match:
        raise ValueError("could not locate __version__ in jacked/__init__.py")
    return match.group(1)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(131_072):
            h.update(chunk)
    return h.hexdigest()


def _download_standalone_python(
    platform_tag: str,
    cache_dir: Path,
    manifest_path: Path = MANIFEST_PATH,
) -> Path:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = manifest["platforms"][platform_tag]
    filename = entry["filename"]
    expected = entry["sha256"].lower()
    url = entry["url"]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / filename
    if cached.is_file() and _sha256_file(cached) == expected:
        return cached

    tmp = cache_dir / f".{filename}.{os.getpid()}.tmp"
    req = urllib.request.Request(url, headers={"User-Agent": "claude-jacked-builder"})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as out:
            while chunk := resp.read(131_072):
                out.write(chunk)
        actual = _sha256_file(tmp)
        if actual != expected:
            raise ValueError(f"python-build-standalone sha256 mismatch: {actual} != {expected}")
        os.replace(tmp, cached)
        return cached
    finally:
        tmp.unlink(missing_ok=True)


def _safe_extract_runtime(archive: Path, runtime_dir: Path) -> None:
    """Extract Astral ``python/`` tarball safely into *runtime_dir*."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    root = runtime_dir.resolve()
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf:
            name = member.name.replace("\\", "/")
            if name == "python" or name == "./python":
                continue
            if name.startswith("./"):
                name = name[2:]
            if name.startswith("python/"):
                name = name[len("python/"):]
            if not name or name.startswith("/") or ".." in Path(name).parts:
                continue
            target = (root / name).resolve()
            target.relative_to(root)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if member.issym():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.symlink(member.linkname, target)
                continue
            if member.islnk():
                link_rel = member.linkname.replace("\\", "/")
                if link_rel.startswith("python/"):
                    link_rel = link_rel[len("python/"):]
                link_target = (root / link_rel).resolve()
                link_target.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.link(link_target, target)
                continue
            if not member.isreg():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if os.name == "posix" and (member.mode & stat.S_IXUSR):
                os.chmod(target, (member.mode & 0o755) | 0o600)


def _prune_runtime(runtime_dir: Path, is_windows: bool) -> None:
    lib_dir = runtime_dir / ("Lib" if is_windows else "lib/python3.11")
    for sub in _PRUNE_STDLIB_DIRS:
        shutil.rmtree(lib_dir / sub, ignore_errors=True)
    shutil.rmtree(runtime_dir / "share", ignore_errors=True)


def _runtime_python(runtime_dir: Path, platform_tag: str) -> Path:
    if platform_tag.startswith("windows"):
        return runtime_dir / "python.exe"
    return runtime_dir / "bin" / "python3"


def _split_rumps_requirement(req_path: Path, bin_out: Path, sdist_out: Path) -> None:
    """Separate the ``rumps==...`` hash block from a uv-exported requirements file."""
    bin_lines: list[str] = []
    sdist_lines: list[str] = []
    in_rumps = False
    for raw in req_path.read_text(encoding="utf-8").splitlines(keepends=True):
        stripped = raw.strip()
        if not stripped:
            (sdist_lines if in_rumps else bin_lines).append(raw)
            continue
        if stripped.startswith("#"):
            (sdist_lines if in_rumps else bin_lines).append(raw)
            continue
        if not raw.startswith((" ", "\t")):
            in_rumps = stripped.lower().startswith("rumps==")
        (sdist_lines if in_rumps else bin_lines).append(raw)
        if not stripped.endswith("\\") and not raw.startswith((" ", "\t")):
            in_rumps = False
    bin_out.write_text("".join(bin_lines), encoding="utf-8")
    sdist_out.write_text("".join(sdist_lines), encoding="utf-8")


def _find_uv() -> str:
    uv = shutil.which("uv")
    if not uv:
        raise FileNotFoundError("uv is required to build native bundle dependencies from uv.lock")
    return uv


def _run(cmd: list[str], cwd: Path = REPO_ROOT) -> None:
    proc = subprocess.run(cmd, cwd=cwd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed (exit {proc.returncode}): {' '.join(cmd)}")


def build_bundle(
    *,
    platform_tag: str,
    out_dir: Path,
    version_override: str | None = None,
    wheel_path: Path | None = None,
    cache_dir: Path | None = None,
    require_signature: bool = False,
    install_root_rel: str = "../..",
    skip_preflight: bool = False,
) -> Path:
    """Assemble and smoke-test a self-contained native bundle in *out_dir*."""
    version = version_override or read_repo_version()
    uv = _find_uv()
    effective_cache = cache_dir or (Path(tempfile.gettempdir()) / "jacked-python-standalone-cache")
    out_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir = out_dir / "runtime"
    shutil.rmtree(runtime_dir, ignore_errors=True)

    standalone_tgz = _download_standalone_python(platform_tag, effective_cache)
    _safe_extract_runtime(standalone_tgz, runtime_dir)
    py_exe = _runtime_python(runtime_dir, platform_tag)
    if not py_exe.is_file():
        raise FileNotFoundError(f"runtime Python missing after extraction: {py_exe}")
    if platform_tag.startswith("windows") and not (runtime_dir / "pythonw.exe").is_file():
        raise FileNotFoundError(
            f"pythonw.exe missing from Windows standalone runtime {runtime_dir}; "
            "switch windows-x64 pin in packaging/python-standalone.json from install_only_stripped to install_only"
        )

    with tempfile.TemporaryDirectory(prefix="jacked-bundle-build-") as work:
        work_dir = Path(work)
        req_txt = work_dir / "requirements.txt"
        _run([
            uv, "export", "--frozen", "--no-dev", "--no-emit-project",
            "--format", "requirements-txt", "--python", "3.11",
            "-o", str(req_txt),
        ])
        if platform_tag == "macos-arm64":
            # rumps is sdist-only in uv.lock; keep --only-binary=:all: for every other package.
            bin_req = work_dir / "req-binary.txt"
            sdist_req = work_dir / "req-rumps.txt"
            _split_rumps_requirement(req_txt, bin_req, sdist_req)
            _run([
                uv, "pip", "install",
                "--python", str(py_exe),
                "--no-deps",
                "--require-hashes",
                "--only-binary", ":all:",
                "-r", str(bin_req),
            ])
            if sdist_req.read_text(encoding="utf-8").strip():
                _run([
                    uv, "pip", "install",
                    "--python", str(py_exe),
                    "--no-deps",
                    "--require-hashes",
                    "-r", str(sdist_req),
                ])
        else:
            _run([
                uv, "pip", "install",
                "--python", str(py_exe),
                "--no-deps",
                "--require-hashes",
                "--only-binary", ":all:",
                "-r", str(req_txt),
            ])

        if wheel_path is None:
            wheel_dir = work_dir / "dist"
            wheel_cmd = [uv, "build", "--wheel", "--out-dir", str(wheel_dir)]
            # Fall back cleanly when running offline with cached hatchling.
            try:
                _run(wheel_cmd)
            except RuntimeError:
                _run([uv, "build", "--wheel", "--offline", "--out-dir", str(wheel_dir)])
            wheels = list(wheel_dir.glob("*.whl"))
            if not wheels:
                raise FileNotFoundError("no wheel produced by uv build")
            built_wheel = wheels[0]
        else:
            built_wheel = wheel_path

        _run([uv, "pip", "install", "--python", str(py_exe), "--no-deps", str(built_wheel)])

    _prune_runtime(runtime_dir, platform_tag.startswith("windows"))
    subprocess.run([str(py_exe), "-I", "-m", "compileall", "-q", str(runtime_dir)], check=False)

    marker = {
        "schema": 1,
        "format": "native-bundle",
        "version": version,
        "platform": platform_tag,
        "install_root_rel": install_root_rel,
        "repo": "jackneil/claude-jacked",
        "require_signature": bool(require_signature),
    }
    (out_dir / "jacked-bundle.json").write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")

    # Smoke checks on the assembled runtime.
    smoke_code = (
        "import certifi, pathlib, jacked; "
        "from jacked.native_update import releases; "
        "assert releases.ALLOW_LOOPBACK is False; "
        "assert pathlib.Path(certifi.where()).is_file(); "
        "print(jacked.__version__)"
    )
    probe = subprocess.run([str(py_exe), "-I", "-c", smoke_code], capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        raise RuntimeError(f"bundle smoke import check failed:\n{probe.stderr}\n{probe.stdout}")

    if not skip_preflight:
        with tempfile.TemporaryDirectory(prefix="jacked-preflight-home-") as pf_home:
            pf_env = {
                **os.environ,
                "HOME": pf_home,
                "USERPROFILE": pf_home,
                "JACKED_HOME": pf_home,
            }
            preflight = subprocess.run(
                [str(py_exe), "-I", "-m", "jacked", "service", "preflight", "--timeout", "120"],
                capture_output=True,
                text=True,
                env=pf_env,
                check=False,
            )
            if preflight.returncode != 0:
                raise RuntimeError(f"bundle service preflight failed:\n{preflight.stdout}\n{preflight.stderr}")

    return out_dir


def main() -> int:
    ap = argparse.ArgumentParser(description="Build standalone native claude-jacked bundle")
    ap.add_argument("--print-version", action="store_true", help="Print jacked version and exit")
    ap.add_argument("--platform", choices=["windows-x64", "macos-arm64", "linux-x64", "linux-arm64"])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--version", default=None)
    ap.add_argument("--wheel", type=Path, default=None)
    ap.add_argument("--cache-dir", type=Path, default=None)
    ap.add_argument("--install-root-rel", default="../..")
    ap.add_argument("--require-signature", action="store_true")
    ap.add_argument("--skip-preflight", action="store_true")
    args = ap.parse_args()
    if args.print_version:
        print(read_repo_version())
        return 0
    if not args.platform or not args.out:
        ap.error("--platform and --out are required unless --print-version is specified")
    build_bundle(
        platform_tag=args.platform,
        out_dir=args.out,
        version_override=args.version,
        wheel_path=args.wheel,
        cache_dir=args.cache_dir,
        require_signature=args.require_signature,
        install_root_rel=args.install_root_rel,
        skip_preflight=args.skip_preflight,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
