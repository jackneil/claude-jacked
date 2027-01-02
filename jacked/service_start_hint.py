"""The command that the CLI names when the jacked service is not running.

``jacked doctor`` and ``jacked awake`` both print it. It is not in
``jacked.cli``, because ``jacked.cli`` imports the module of ``jacked awake``.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def service_start_command() -> str:
    """The command that brings the service up the right way on this machine.

    With autostart enabled, `jacked service start` runs the service in the
    foreground (it is also the supervisor's entry point) and never returns,
    which reads as "stuck" (#178i); `jacked service restart` hands the start to
    the supervisor instead. Without autostart, `service start` is the command.
    """
    try:
        from jacked.service.autostart import AutostartState
        from jacked.service.platform import inspect_autostart

        if inspect_autostart().state is AutostartState.OWNED_ENABLED:
            return "jacked service restart"
    except Exception:
        logger.debug("Autostart state unreadable", exc_info=True)
    return "jacked service start"
