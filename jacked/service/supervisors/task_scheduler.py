"""Transactional Windows Task Scheduler installation and rollback."""

from __future__ import annotations

import logging
import os
import re
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from jacked.atomic_io import replace_with_retry
from jacked.service.spec import ServiceSpec
from jacked.service.supervisors._winproc import system_program
from jacked.service.supervisors._artifacts import (
    ArtifactDisposition,
    SupervisorAction,
    SupervisorArtifact,
    extract_marker,
    reconcile_artifact,
    restore_artifact,
    snapshot_artifact,
)
from jacked.service.supervisors._helpers import atomic_write
from jacked.service.supervisors._task_xml import first_line, query_task_xml, task_trigger_identity

logger = logging.getLogger(__name__)

_RUN_OPTIONS = {
    "capture_output": True,
    "text": True,
    # schtasks writes its messages in the console code page; a byte that
    # code page cannot decode must not turn a refusal into a crash.
    "errors": "replace",
    "timeout": 15,
    "check": False,
}


@dataclass(frozen=True)
class _InstallRequest:
    spec: ServiceSpec
    path: Path
    expected: SupervisorArtifact
    run: Any


@dataclass(frozen=True)
class _Evidence:
    previous_artifact: bytes | None
    previous_task: bytes | None
    legacy_path: Path
    legacy_content: bytes | None


@dataclass(frozen=True)
class _Transition:
    request: _InstallRequest
    evidence: _Evidence
    task_backup: Path | None
    legacy_backup: Path | None
    prior_running: bool = False


def install_task_supervisor(
    spec: ServiceSpec,
    path: Path,
    expected: SupervisorArtifact,
    *,
    run: Any,
) -> SupervisorAction:
    """Replace one exact owned task and restore all prior state on failure."""

    request = _InstallRequest(spec, path, expected, run)
    inspection, artifact = snapshot_artifact(path, expected)
    if inspection.disposition is ArtifactDisposition.FOREIGN:
        return SupervisorAction(False, "refused", inspection.reason)
    legacy_path = _legacy_windows_startup_path()
    legacy_content = _known_legacy_vbs(legacy_path)
    if (legacy_path.exists() or legacy_path.is_symlink()) and legacy_content is None:
        return SupervisorAction(False, "refused", "Startup VBS identity is foreign")
    previous_task = _inspect_registered_task(request)
    if isinstance(previous_task, SupervisorAction):
        return previous_task
    evidence = _Evidence(artifact, previous_task, legacy_path, legacy_content)
    prepared = _prepare_transition(request, evidence)
    if isinstance(prepared, SupervisorAction):
        return prepared
    return _reconcile_and_activate(prepared)


def _inspect_registered_task(
    request: _InstallRequest,
) -> bytes | None | SupervisorAction:
    try:
        queried = query_task_xml(
            request.run, request.spec.service_id, timeout=_RUN_OPTIONS["timeout"]
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return SupervisorAction(False, "install", type(exc).__name__)
    if queried.absent:
        return None
    if queried.returncode != 0:
        return SupervisorAction(
            False,
            "refused",
            f"Task Scheduler inspection exit {queried.returncode}"
            + (f": {queried.stderr}" if queried.stderr else ""),
        )
    content = queried.xml
    if content is None:
        return SupervisorAction(False, "refused", "registered task XML is unreadable")
    marker = extract_marker(content, request.spec.supervisor)
    if marker is None or any(
        marker.get(key) != request.expected.marker[key]
        for key in ("owner", "service_id")
    ) or task_action(content) is None:
        return SupervisorAction(False, "refused", "registered task is foreign")
    return content


def _prepare_transition(
    request: _InstallRequest, evidence: _Evidence
) -> _Transition | SupervisorAction:
    legacy_backup = (
        _retire_legacy_vbs(evidence.legacy_path, evidence.legacy_content)
        if evidence.legacy_content
        else None
    )
    if evidence.legacy_content and legacy_backup is None:
        return SupervisorAction(False, "refused", "legacy Startup VBS backup failed")
    task_backup = (
        _stage_task_backup(request.path, evidence.previous_task)
        if evidence.previous_task
        else None
    )
    if evidence.previous_task and task_backup is None:
        _restore_legacy_vbs(evidence.legacy_path, legacy_backup, evidence.legacy_content)
        return SupervisorAction(False, "refused", "registered task backup failed")
    return _Transition(request, evidence, task_backup, legacy_backup)


def _reconcile_and_activate(transition: _Transition) -> SupervisorAction:
    request = transition.request
    try:
        reconciled = reconcile_artifact(request.path, request.expected)
    except OSError as exc:
        return _failed_transition(transition, type(exc).__name__, False)
    if reconciled.disposition is ArtifactDisposition.FOREIGN:
        is_restored = _restore_legacy_vbs(
            transition.evidence.legacy_path,
            transition.legacy_backup,
            transition.evidence.legacy_content,
        )
        _remove_task_backup(
            transition.task_backup, transition.evidence.previous_task
        )
        reason = reconciled.reason
        if not is_restored:
            reason += "; legacy backup restore failed"
        return SupervisorAction(False, "refused", reason)
    return _activate_task(transition)


def _registered_task_matches(
    previous: bytes, expected: SupervisorArtifact, supervisor: Any
) -> bool:
    return (
        extract_marker(previous, supervisor) == expected.marker
        and task_action(previous) == task_action(expected.content)
        and task_trigger_identity(previous) == task_trigger_identity(expected.content)
    )


def _activate_task(transition: _Transition) -> SupervisorAction:
    request = transition.request
    previous = transition.evidence.previous_task
    skip_create = (
        previous is not None
        and _registered_task_matches(previous, request.expected, request.spec.supervisor)
    )
    try:
        if not skip_create:
            created = request.run(
                [
                    system_program("schtasks"),
                    "/Create",
                    "/TN",
                    request.spec.service_id,
                    "/XML",
                    str(request.path),
                    "/F",
                ],
                **_RUN_OPTIONS,
            )
            if created.returncode != 0:
                return _failed_transition(
                    transition, _step_failed("/Create", created), previous is None
                )
        if previous is not None:
            ended = request.run(
                [system_program("schtasks"), "/End", "/TN", request.spec.service_id],
                **_RUN_OPTIONS,
            )
            if ended.returncode not in {0, 1}:
                return _failed_transition(
                    transition, _step_failed("/End", ended), not skip_create
                )
            transition = replace(transition, prior_running=ended.returncode == 0)
        started = request.run(
            [system_program("schtasks"), "/Run", "/TN", request.spec.service_id],
            **_RUN_OPTIONS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _failed_transition(transition, type(exc).__name__, not skip_create)
    if started.returncode != 0:
        return _failed_transition(transition, _step_failed("/Run", started), not skip_create)
    _remove_task_backup(transition.task_backup, previous)
    return SupervisorAction(
        True, "install", f"activated {request.spec.generation[:12]}"
    )


def _step_reason(step: str, returncode: int, stderr: str) -> str:
    """``schtasks /Create exit 1: ERROR: ...``; schtasks messages carry no secrets.

    >>> _step_reason("/Create", 1, "ERROR: The task XML is malformed.")
    'schtasks /Create exit 1: ERROR: The task XML is malformed.'
    >>> _step_reason("/Run", 2, "")
    'schtasks /Run exit 2'
    """
    reason = f"schtasks {step} exit {returncode}"
    return f"{reason}: {stderr}" if stderr else reason


def _step_failed(step: str, result: Any) -> str:
    reason = _step_reason(step, result.returncode, first_line(getattr(result, "stderr", None)))
    logger.warning("Task Scheduler step failed: %s", reason)
    return reason


def task_action(content: bytes) -> tuple[str, str, str] | None:
    """Extract the executable identity fields from a task definition."""

    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return None
    values = {}
    for item in root.iter():
        name = item.tag.rsplit("}", 1)[-1]
        if name in {"Command", "Arguments", "WorkingDirectory"}:
            values[name] = item.text or ""
    if "Command" not in values or "Arguments" not in values:
        return None
    return (
        values["Command"],
        values["Arguments"],
        values.get("WorkingDirectory", ""),
    )


def _legacy_windows_startup_path() -> Path:
    appdata = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "jacked.vbs"
    )


def _known_legacy_vbs(path: Path) -> bytes | None:
    try:
        status = path.lstat()
        content = path.read_bytes()
    except (FileNotFoundError, OSError):
        return None
    if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
        return None
    if os.name == "posix" and status.st_uid != os.getuid():
        return None
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    pattern = re.compile(
        r'^Set WshShell = CreateObject\("WScript\.Shell"\)\r?\n'
        r'^WshShell\.Run """[^\r\n"]+"" (?:-m jacked )?service start'
        r'(?: --(?:host|port) [^\s"&|;]+)*", 0, False\r?\n?$',
        re.MULTILINE | re.IGNORECASE,
    )
    if not pattern.fullmatch(text):
        return None
    return _harden_legacy_windows_file(path, content)


def _harden_legacy_windows_file(path: Path, content: bytes) -> bytes | None:
    """Privatize one current-user-owned legacy artifact before trusting it."""

    if os.name != "nt":
        return content
    from jacked.service.windows_state import ensure_private_windows_file

    try:
        ensure_private_windows_file(path)
        return content if path.read_bytes() == content else None
    except (OSError, ValueError) as exc:
        logger.warning(
            "Legacy Windows artifact hardening failed for %s: %s",
            path,
            type(exc).__name__,
        )
        return None


class _LegacyVbsTargetChanged(Exception):
    """A legacy VBS rename target changed while a Windows retry paused."""


def _abort_when(changed: Callable[[], bool]) -> Callable[[], None]:
    """A ``before_retry`` check that stops the rename when ``changed()``.

    A Windows retry pauses while another handle holds a file, and another
    writer can fill the rename target in that pause. The rename must then
    stop, not overwrite what that writer put there.
    """

    def recheck() -> None:
        if changed():
            raise _LegacyVbsTargetChanged

    return recheck


def _retire_legacy_vbs(path: Path, content: bytes) -> Path | None:
    backup = path.with_name(f"{path.name}.pre-v2")

    def foreign_backup() -> bool:
        # The backup slot must be free or hold this same script.
        return backup.exists() and backup.read_bytes() != content

    try:
        if foreign_backup():
            return None
        replace_with_retry(path, backup, before_retry=_abort_when(foreign_backup))
    except (OSError, _LegacyVbsTargetChanged):
        return None
    return backup if backup.read_bytes() == content else None


def _restore_legacy_vbs(path: Path, backup: Path | None, content: bytes) -> bool:
    """Move the retired script ``content`` back from ``backup`` to ``path``.

    Return True when there is no backup to restore, or when ``path`` now
    holds ``content`` and the backup is gone. Any other result is False.
    """
    if backup is None:
        return True

    def blocked() -> bool:
        # The script slot must be free and the backup must still hold the
        # retired script.
        return path.exists() or not backup.exists() or backup.read_bytes() != content

    try:
        # The first check is inside the try too: the backup can go between
        # exists() and read_bytes(), and that read then raises OSError.
        if blocked():
            return False
        replace_with_retry(backup, path, before_retry=_abort_when(blocked))
        return path.read_bytes() == content and not backup.exists()
    except (OSError, _LegacyVbsTargetChanged):
        return False


def _rollback_new_task(transition: _Transition) -> bool:
    request = transition.request
    try:
        checked = query_task_xml(
            request.run, request.spec.service_id, timeout=_RUN_OPTIONS["timeout"]
        )
        if checked.absent:
            return True
        registered = checked.xml
        if checked.returncode != 0 or registered is None or (
            extract_marker(registered, request.spec.supervisor)
            != request.expected.marker
        ) or task_action(registered) != task_action(request.expected.content):
            return False
        deleted = request.run(
            [system_program("schtasks"), "/Delete", "/TN", request.spec.service_id, "/F"],
            **_RUN_OPTIONS,
        )
        return deleted.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _stage_task_backup(path: Path, content: bytes) -> Path | None:
    backup = path.with_name(f".{path.name}.transition-backup")
    try:
        atomic_write(backup, content)
        return backup if backup.read_bytes() == content else None
    except OSError:
        return None


def _restore_previous_task(transition: _Transition) -> bool:
    request = transition.request
    backup = transition.task_backup
    if backup is None or not backup.exists():
        return False
    try:
        restored = request.run(
            [
                system_program("schtasks"),
                "/Create",
                "/TN",
                request.spec.service_id,
                "/XML",
                str(backup),
                "/F",
            ],
            **_RUN_OPTIONS,
        )
        if restored.returncode != 0 or not transition.prior_running:
            return restored.returncode == 0
        started = request.run(
            [system_program("schtasks"), "/Run", "/TN", request.spec.service_id],
            **_RUN_OPTIONS,
        )
        return started.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _failed_transition(
    transition: _Transition, reason: str, task_replaced: bool
) -> SupervisorAction:
    evidence = transition.evidence
    if evidence.previous_task is None:
        manager_ok = _rollback_new_task(transition) if task_replaced else True
    elif task_replaced:
        manager_ok = _restore_previous_task(transition)
    else:
        manager_ok = True
    artifact_ok = restore_artifact(
        transition.request.path,
        transition.request.expected,
        evidence.previous_artifact,
    )
    legacy_ok = (
        _restore_legacy_vbs(
            evidence.legacy_path, transition.legacy_backup, evidence.legacy_content
        )
        if manager_ok
        else False
    )
    if manager_ok and artifact_ok and legacy_ok:
        _remove_task_backup(transition.task_backup, evidence.previous_task)
        suffix = "; previous Task Scheduler state restored"
    else:
        retained = transition.task_backup or transition.legacy_backup
        suffix = (
            "; rollback failed, recovery evidence retained at "
            f"{retained or transition.request.path}"
        )
    return SupervisorAction(False, "install", f"{reason}{suffix}")


def _remove_task_backup(path: Path | None, expected: bytes | None) -> None:
    if path is None or expected is None:
        return
    try:
        status = path.lstat()
        if (
            stat.S_ISREG(status.st_mode)
            and status.st_nlink == 1
            and path.read_bytes() == expected
        ):
            path.unlink()
    except OSError:
        return
