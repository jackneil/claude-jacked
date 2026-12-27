"""Does this hook run inside a subagent? The shared check of the jacked hooks (#404).

``agent_id`` in the hook payload is the signal. Measured live on 2026-12-27 with
a logging hook, in one session whose subagent compacted and one that compacted
by itself:

- ``PreCompact`` and ``SessionStart`` (source ``compact``) fire INSIDE the
  subagent, and their payloads have ``agent_id`` and ``agent_type``.
- The main session's ``SessionStart`` (``startup`` and ``compact``),
  ``PreCompact``, ``Stop`` and ``SessionEnd`` have no ``agent_id``.
- ``Stop`` and ``SessionEnd`` fire for the main session only. A subagent ends
  with ``SubagentStop``.
- Claude Code sets ``CLAUDE_CODE_PARENT_SESSION_ID`` and
  ``CLAUDE_CODE_AGENT_TYPE`` in no hook. They stay here only as a fallback,
  because #404 asked to keep them; no version is known to set them.
- Inside the subagent, ``session_id`` and ``transcript_path`` are the PARENT
  session's. Never use them to find a subagent.

An in-process teammate also has an ``agent_id``, and it counts as a subagent
here: it is a worker, and what these hooks print or capture is for the main loop.
"""

from __future__ import annotations

import os


def is_subagent(payload: object = None) -> bool:
    """True when the hook that got ``payload`` runs inside a subagent.

    >>> is_subagent({"session_id": "s1", "source": "startup"})
    False
    >>> is_subagent({"session_id": "s1", "source": "compact", "agent_id": "a1"})
    True
    >>> is_subagent({"session_id": "s1", "agent_id": ""})
    False
    >>> is_subagent("agent_id")
    False
    """
    if isinstance(payload, dict) and payload.get("agent_id"):
        return True
    return bool(os.environ.get("CLAUDE_CODE_PARENT_SESSION_ID") or os.environ.get("CLAUDE_CODE_AGENT_TYPE"))
