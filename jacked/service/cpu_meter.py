"""The CPU meter of the service: what it measures, and how doctor reads it.

``GET /api/version`` sends two numbers: the CPU seconds of the process and the
seconds since it started. ``jacked doctor`` prints their ratio as a share of
one core. The share is an average since the start, so a problem that starts
late moves it slowly.
"""

from __future__ import annotations

import time

# The service imports this module while it starts, so this is its start time to
# within a few seconds. ``time.process_time`` counts from the process start.
_STARTED = time.monotonic()

#: Doctor marks a share above this percentage of one core.
HIGH_PERCENT = 5.0

#: A younger service is not judged: it reads the whole history at its start.
SETTLED_SECONDS = 600.0


def uptime_seconds() -> float:
    """Seconds since this process started.

    >>> 0 <= uptime_seconds() <= uptime_seconds()
    True
    """
    return time.monotonic() - _STARTED


def cpu_line(response) -> str | None:
    """The line that ``jacked doctor`` prints for an ``/api/version`` answer.

    None when the answer does not have the numbers: an older service does not
    send them, and another program can hold the port.

    >>> from types import SimpleNamespace
    >>> def line(cpu, up):
    ...     return cpu_line(SimpleNamespace(json=lambda: {"cpu_seconds": cpu, "uptime_seconds": up}))
    >>> line(43.2, 3600.0)
    '[bold]Service CPU:[/bold] 1.2% of a core since start'
    >>> line(1036.8, 3600.0)
    '[bold]Service CPU:[/bold] [yellow]28.8% of a core since start, more than the normal 5%[/yellow]'
    >>> line(100.0, 599.0)
    '[bold]Service CPU:[/bold] 16.7% of a core since start'
    >>> cpu_line(SimpleNamespace(json=lambda: {"current": "0.124.2"})) is None
    True
    """
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    used, uptime = payload.get("cpu_seconds"), payload.get("uptime_seconds")
    if not isinstance(used, (int, float)) or not isinstance(uptime, (int, float)) or uptime <= 0:
        return None
    percent = 100 * used / uptime
    share = f"{percent:.1f}% of a core since start"
    if uptime >= SETTLED_SECONDS and percent > HIGH_PERCENT:
        share = f"[yellow]{share}, more than the normal {HIGH_PERCENT:.0f}%[/yellow]"
    return f"[bold]Service CPU:[/bold] {share}"
