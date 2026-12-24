"""The statusline's context segment: percent full, tokens used, and the window.

Claude Code compacts when the context nears the AUTO-COMPACT window, which can
be far smaller than the model. Since 2.1.336 the payload's ``used_percentage``
counts against that window, but the payload names only the model's full size.

The percent is therefore the evidence, and a window is shown only when it
reproduces that percent. The settings say which exact number the user chose.
They cannot be trusted alone, because a statusline does not see the
``--autocompact`` flag, managed settings, or a window that Claude Code raised
for one conversation. Never add a table of per-model windows here: Anthropic
retunes ``auto``, and the payload already carries the result.

Stdlib only, like the rest of the renderer (see jacked/statusline.py).
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

from jacked.statusline_account import snapshot_path
from jacked.statusline_common import (
    RESET,
    _fmt_tokens,
    _pct_color,
    _round_pct,
    _sum_usage,
)
from jacked.statusline_hints import _number

_KEY = "autoCompactWindow"
_ENV_KEY = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
_OFF_ENV_KEYS = ("DISABLE_AUTO_COMPACT", "DISABLE_COMPACT")
_MIN_WINDOW = 100_000
_ROUND_STEPS = (100_000, 50_000, 10_000, 1_000)
# used_percentage counts input only; output tokens are not part of it.
_INPUT_KEYS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)


def _window_tokens(value) -> int | None:
    """A configured window in tokens, or None for "auto" and unusable values.

    >>> _window_tokens(400000), _window_tokens("180k"), _window_tokens("1M")
    (400000, 180000, 1000000)
    >>> _window_tokens("200")   # Claude Code raises a small value to its minimum
    100000
    >>> _window_tokens("auto"), _window_tokens(True), _window_tokens(None)
    (None, None, None)
    """
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d{1,9}(?:\.\d+)?)\s*([km]?)\s*", value, re.I)
        if match is None:
            return None
        scale = {"": 1, "k": 1_000, "m": 1_000_000}[match[2].lower()]
        value = float(match[1]) * scale
    number = _number(value)
    return None if number is None else max(int(number), _MIN_WINDOW)


def _names_model(key: str, model_id: str) -> bool:
    """True when a ``modelSettings`` key covers *model_id*.

    A key also covers the dated, ``[1m]`` and provider spellings of its model,
    but never a later version of the same family.

    >>> _names_model("claude-opus-5-5", "us.anthropic.claude-opus-5-5-v1:0")
    True
    >>> _names_model("claude-opus-5", "claude-opus-5-20260101[1m]")
    True
    >>> _names_model("claude-opus-5", "claude-opus-5-6")
    False
    >>> _names_model("claude-opus-5", "anthropic/claude-opus-5.6")
    False
    """
    pattern = re.escape(key.lower()) + r"(?![-.]?\d{1,2}(?!\d))"
    return bool(key) and re.search(pattern, model_id.lower()) is not None


def _read_settings(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, RecursionError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _settings_scopes(payload: dict, home: str) -> list[dict]:
    """Local, project and user settings, strongest first."""
    files = [snapshot_path(home).with_name("settings.json")]
    workspace = payload.get("workspace")
    project = workspace.get("project_dir") if isinstance(workspace, dict) else None
    if isinstance(project, str) and project:
        folder = Path(project) / ".claude"
        files = [folder / "settings.local.json", folder / "settings.json", *files]
    return [_read_settings(path) for path in files]


def _is_compaction_off(scopes: list[dict]) -> bool:
    if any(
        os.environ.get(key, "").strip().lower() in ("1", "true", "yes", "on")
        for key in _OFF_ENV_KEYS
    ):
        return True
    switches = (settings.get("autoCompactEnabled") for settings in scopes)
    return next((value for value in switches if isinstance(value, bool)), True) is False


def _model_window(settings: dict, payload: dict):
    """The raw modelSettings window of this session's model, or None."""
    model = payload.get("model")
    model_id = model.get("id") if isinstance(model, dict) else None
    per_model = settings.get("modelSettings")
    if not isinstance(per_model, dict) or not isinstance(model_id, str):
        return None
    for key, entry in per_model.items():
        if isinstance(entry, dict) and _names_model(key, model_id):
            return entry.get(_KEY)
    return None


def _chosen_window(payload: dict, home: str) -> float | None:
    """The window the user chose, by Claude Code's precedence; None on auto.

    Only the strongest setting counts: an "auto" there hides a size saved in a
    weaker place. With compaction off the percent counts against the whole
    model, which is no limit here.
    """
    scopes = _settings_scopes(payload, home)
    if _is_compaction_off(scopes):
        return math.inf
    from_env = _window_tokens(os.environ.get(_ENV_KEY))
    if from_env is not None:
        return from_env
    for settings in scopes:
        for value in (_model_window(settings, payload), settings.get(_KEY)):
            window = _window_tokens(value)
            if window is not None or value == "auto":
                return window
    return None


def _fits(window: float, tokens: float, percent: float) -> bool:
    """True when *tokens* of *window* is shown as *percent*.

    Claude Code rounds to a whole percent and stops at 100.

    >>> _fits(400000, 62127, 16), _fits(1000000, 62127, 16)
    (True, False)
    >>> _fits(400000, 450000, 100), _fits(1000000, 450000, 100)
    (True, False)
    """
    exact = tokens * 100 / window
    return exact >= 99.5 if percent >= 100 else abs(exact - percent) <= 0.5


def _roundest_fit(tokens: float, percent: float, size: int) -> int | None:
    """The one round window that gives *percent*: people and Anthropic pick those.

    None when two equally round windows fit, or when the percent says nothing.

    >>> _roundest_fit(62127, 16, 1000000), _roundest_fit(61535, 34, 1000000)
    (400000, 180000)
    >>> _roundest_fit(13600, 3, 1000000)   # 400k and 500k both fit
    >>> _roundest_fit(450000, 100, 1000000), _roundest_fit(500, 0, 1000000)
    (None, None)
    """
    if not 1 <= percent < 100:
        return None
    low = max(tokens * 100 / (percent + 0.5), min(_MIN_WINDOW, size))
    high = min(tokens * 100 / (percent - 0.5), size)
    if low > high:
        return None
    for step in _ROUND_STEPS:
        first, last = math.ceil(low / step), math.floor(high / step)
        if first <= last:
            return first * step if first == last else None
    return None


def _effective_window(payload: dict, home: str, tokens: float, size: int) -> int | None:
    """The window used_percentage counts against, or None when unknown."""
    percent = float(payload["context_window"]["used_percentage"])
    chosen = _chosen_window(payload, home)
    # The full size fits when Claude Code is older than 2.1.336, or when
    # compaction is off in a place this process cannot see.
    for window in (size if chosen is None else min(chosen, size), size):
        if _fits(window, tokens, percent):
            return int(window)
    return _roundest_fit(tokens, percent, size)


def context_segment(payload: dict, home: str) -> str:
    """Render "ctx 38% (152k/400k)", or "" when the payload has no reading."""
    ctx = payload.get("context_window")
    pct = _round_pct(ctx.get("used_percentage")) if isinstance(ctx, dict) else None
    if pct is None:
        return ""
    segment = f"ctx {_pct_color(pct)}{pct}%{RESET}"
    usage = ctx.get("current_usage")
    used = _sum_usage(usage)
    size = _number(ctx.get("context_window_size"))
    if not used or _number(used) is None or size is None or size < 1:
        return segment
    tokens = float(_sum_usage({key: usage.get(key) for key in _INPUT_KEYS}) or used)
    window = _effective_window(payload, home, tokens, int(size))
    if window is None:
        return f"{segment} ({_fmt_tokens(used)})"
    return f"{segment} ({_fmt_tokens(used)}/{_fmt_tokens(window)})"
