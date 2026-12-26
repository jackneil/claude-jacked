"""Curated off-PATH binary locations and subprocess env/argv helpers."""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable, Mapping

from jacked.winproc import system_program

# CLIs whose installer puts launchers inside a vendor folder under HOME.
_VENDOR_HOME_BINS: dict[str, tuple[str, ...]] = {
    "grok": (".grok", "bin"),  # xAI Grok installer
    "agy": (".agy", "bin"),  # Antigravity CLI installer
}

# CLIs whose Windows installer puts launchers under %LOCALAPPDATA%.
_WIN_VENDOR_LOCALAPPDATA: dict[str, tuple[str, ...]] = {
    "claude": ("Programs", "claude"),
    "agy": ("agy", "bin"),
    "codex": ("Programs", "OpenAI", "Codex", "bin"),
    "jacked": ("Jacked", "bin"),
}

# CLIs bundled inside macOS .app bundles.
_MAC_VENDOR_APP_BINS: dict[str, tuple[str, ...]] = {
    "codex": ("Codex.app", "Contents", "Resources"),
    "jacked": ("Jacked.app", "Contents", "MacOS"),
}

_WIN_KNOWN_EXTS = frozenset({".exe", ".cmd", ".bat", ".com"})
_WIN_EXEC_EXTS = (".exe", ".cmd", ".bat")
_NVM_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:$|[^0-9])")


def _nvm_sort_key(dirname: str) -> tuple[int, int, int] | None:
    match = _NVM_VERSION_RE.match(dirname)
    if not match:
        return None
    major, minor, patch = match.groups()
    return (int(major), int(minor or 0), int(patch or 0))


def nvm_node_bin_dirs(nvm_root: str, *, is_win: bool) -> list[str]:
    """Return nvm version bin directories sorted newest-first without recursing."""
    if not os.path.isdir(nvm_root):
        return []
    versioned: list[tuple[tuple[int, int, int], str]] = []
    try:
        entries = list(os.scandir(nvm_root))
    except OSError:
        return []
    for entry in entries:
        key = _nvm_sort_key(entry.name)
        if key is None or not entry.is_dir():
            continue
        bin_dir = entry.path if is_win else os.path.join(entry.path, "bin")
        versioned.append((key, bin_dir))
    versioned.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in versioned]


def target_filenames(name: str, *, is_win: bool) -> list[str]:
    if not is_win:
        return [name]
    _, ext = os.path.splitext(name)
    if ext.lower() in _WIN_KNOWN_EXTS:
        return [name]
    return [f"{name}{suffix}" for suffix in _WIN_EXEC_EXTS]


def _windows_dirs(
    stem: str,
    home: str | None,
    *,
    home_explicit: bool,
    clean_dir: Callable[[str | None, str], str | None],
) -> list[str]:
    dirs: list[str] = []
    if home_explicit:
        local_app = os.path.join(home, "AppData", "Local") if home else None
        roaming_app = os.path.join(home, "AppData", "Roaming") if home else None
        nvm_symlink = None
        prog_files = None
    else:
        local_app = clean_dir(os.environ.get("LOCALAPPDATA"), "LOCALAPPDATA") or (
            os.path.join(home, "AppData", "Local") if home else None
        )
        roaming_app = clean_dir(os.environ.get("APPDATA"), "APPDATA") or (
            os.path.join(home, "AppData", "Roaming") if home else None
        )
        nvm_symlink = clean_dir(os.environ.get("NVM_SYMLINK"), "NVM_SYMLINK")
        prog_files = clean_dir(os.environ.get("ProgramFiles"), "ProgramFiles")

    if local_app:
        dirs.append(os.path.join(local_app, "uv", "bin"))
        vendor_local = _WIN_VENDOR_LOCALAPPDATA.get(stem)
        if vendor_local:
            dirs.append(os.path.join(local_app, *vendor_local))
        dirs.extend((
            os.path.join(local_app, "Microsoft", "WinGet", "Links"),
            os.path.join(local_app, "pnpm"),
            os.path.join(local_app, "Volta", "bin"),
        ))
        if stem == "node":
            dirs.append(os.path.join(local_app, "Programs", "nodejs"))
    if roaming_app:
        dirs.extend((
            os.path.join(roaming_app, "npm"),
            os.path.join(roaming_app, "fnm", "aliases", "default"),
        ))
        dirs.extend(nvm_node_bin_dirs(os.path.join(roaming_app, "nvm"), is_win=True))
    if nvm_symlink:
        dirs.append(nvm_symlink)
    if prog_files and stem == "node":
        dirs.append(os.path.join(prog_files, "nodejs"))
    return dirs


def _default_clean_dir(directory: str | None, label: str = "path") -> str | None:
    if not directory:
        return None
    parts = directory.replace("\\", "/").split("/")
    if not os.path.isabs(directory) or ".." in parts:
        logging.getLogger("jacked.findbin").warning(
            "find_bin: ignored %s: not an absolute path without '..'", label
        )
        return None
    return os.path.normpath(directory)


def _posix_dirs(stem: str, home: str | None, *, home_explicit: bool, platform: str) -> list[str]:
    dirs: list[str] = []
    if home:
        if platform == "darwin":
            dirs.extend((
                os.path.join(home, "Library", "pnpm"),
                os.path.join(home, "Library", "Application Support", "fnm", "aliases", "default", "bin"),
            ))
            mac_app = _MAC_VENDOR_APP_BINS.get(stem)
            if mac_app:
                dirs.append(os.path.join(home, "Applications", *mac_app))
        else:
            dirs.extend((
                os.path.join(home, ".local", "share", "pnpm"),
                os.path.join(home, ".local", "share", "fnm", "aliases", "default", "bin"),
                os.path.join(home, ".nix-profile", "bin"),
            ))
        dirs.extend(nvm_node_bin_dirs(os.path.join(home, ".nvm", "versions", "node"), is_win=False))
    if not home_explicit:
        if platform == "darwin":
            mac_app = _MAC_VENDOR_APP_BINS.get(stem)
            if mac_app:
                dirs.append(os.path.join("/Applications", *mac_app))
            dirs.extend(("/opt/homebrew/bin", "/usr/local/bin"))
        else:
            dirs.extend(("/home/linuxbrew/.linuxbrew/bin", "/snap/bin"))
    return dirs


def _common_home_dirs(stem: str, home: str) -> list[str]:
    dirs = [os.path.join(home, ".local", "bin"), os.path.join(home, ".cargo", "bin")]
    vendor_home = _VENDOR_HOME_BINS.get(stem)
    if vendor_home:
        dirs.append(os.path.join(home, *vendor_home))
    dirs.extend((
        os.path.join(home, ".bun", "bin"),
        os.path.join(home, ".volta", "bin"),
        os.path.join(home, ".npm-global", "bin"),
        os.path.join(home, ".local", "share", "mise", "shims"),
        os.path.join(home, ".asdf", "shims"),
    ))
    return dirs


def candidate_dirs(
    name: str,
    home: str | None = None,
    *,
    home_explicit: bool = False,
    platform: str = sys.platform,
) -> list[str]:
    """The off-PATH install folders to search for ``name``, in priority order, present or not."""
    is_win = platform == "win32"
    stem = os.path.splitext(name)[0].lower()
    dirs: list[str] = []
    for var in ("UV_TOOL_BIN_DIR", "XDG_BIN_HOME"):
        cleaned = _default_clean_dir(os.environ.get(var), var)
        if cleaned:
            dirs.append(cleaned)
    if home:
        dirs.extend(_common_home_dirs(stem, home))
    if is_win:
        if home:
            dirs.append(os.path.join(home, "scoop", "shims"))
        dirs.extend(_windows_dirs(
            stem, home, home_explicit=home_explicit, clean_dir=_default_clean_dir
        ))
    else:
        dirs.extend(_posix_dirs(stem, home, home_explicit=home_explicit, platform=platform))

    return list(dict.fromkeys(os.path.normpath(d) for d in dirs if d))


def candidate_paths(
    name: str,
    home: str | None = None,
    *,
    home_explicit: bool = False,
    platform: str = sys.platform,
) -> list[str]:
    """Return existing candidate binary paths in priority order before trust checks."""
    is_win = platform == "win32"
    targets = target_filenames(name, is_win=is_win)
    unique_dirs = candidate_dirs(name, home, home_explicit=home_explicit, platform=platform)
    raw_candidates = [os.path.join(d, target) for d in unique_dirs for target in targets]
    # On Windows, os.access(path, os.X_OK) can report False for valid launchers
    # under UAC or synced folders, so an existing file with an executable extension suffices.
    return [
        path
        for path in dict.fromkeys(raw_candidates)
        if os.path.isfile(path) and (is_win or os.access(path, os.X_OK))
    ]


def build_cli_env(
    binary: str,
    base_env: Mapping[str, str] | None = None,
    *,
    find_node: Callable[[], str | None] | None = None,
    is_win: bool | None = None,
) -> dict[str, str]:
    """Build subprocess env ensuring ``binary``'s dir (and ``node`` if needed) are on PATH."""
    win = (sys.platform == "win32") if is_win is None else is_win
    env = dict(os.environ if base_env is None else base_env)
    entries = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    seen = {p.lower() if win else p for p in entries}

    bin_dir = os.path.dirname(binary)
    if bin_dir:
        norm = bin_dir.lower() if win else bin_dir
        if norm not in seen:
            entries.insert(0, bin_dir)
            seen.add(norm)

    if find_node is not None and ((win and binary.lower().endswith((".cmd", ".bat"))) or not win):
        node_bin = find_node()
        if node_bin:
            node_dir = os.path.dirname(node_bin)
            norm_node = node_dir.lower() if win else node_dir
            if node_dir and norm_node not in seen:
                entries.append(node_dir)
                seen.add(norm_node)

    if entries:
        env["PATH"] = os.pathsep.join(entries)
    return env


def cli_exec_argv(
    binary: str,
    *args: str,
    is_win: bool | None = None,
) -> list[str]:
    """Wrap Windows ``.cmd`` / ``.bat`` shims with ``cmd.exe /d /c``."""
    win = (sys.platform == "win32") if is_win is None else is_win
    if win and binary.lower().endswith((".cmd", ".bat")):
        return [system_program("cmd"), "/d", "/c", binary, *args]
    return [binary, *args]
