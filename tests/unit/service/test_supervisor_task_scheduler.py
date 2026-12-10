import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import ntpath
from jacked.winproc import system_program


from jacked.service.spec import SupervisorKind
from jacked.service.supervisors import (
    install_owned_supervisor,
)
from jacked.service.supervisors._task_xml import decode_task_xml, encode_task_xml
from tests.unit.service.supervisor_test_support import (
    _secure_test_path,
    installed_artifact as _installed_artifact,
)


def _previous_generation(content: bytes, generation: str) -> bytes:
    """The same task at an older generation (the artifact is UTF-16 text)."""
    previous = encode_task_xml(
        decode_task_xml(content).replace(generation, "0" * len(generation))
    )
    assert previous != content
    return previous


def test_install_task_refuses_while_legacy_startup_vbs_exists(tmp_path, monkeypatch):
    spec, environment, _, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    appdata = tmp_path / "AppData" / "Roaming"
    startup = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    legacy = startup / "jacked.vbs"
    legacy.write_text("legacy", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))
    runner = Mock()

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert "Startup VBS identity is foreign" in result.reason
    runner.assert_not_called()


def test_install_task_retires_known_legacy_vbs_and_runs_task(tmp_path, monkeypatch):
    spec, environment, _, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    appdata = tmp_path / "AppData" / "Roaming"
    legacy = (
        appdata
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "jacked.vbs"
    )
    legacy.parent.mkdir(parents=True)
    legacy_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        'WshShell.Run """C:\\bin\\jacked.exe"" service start'
        ' --port 8321", 0, False\n'
    )
    legacy.write_text(legacy_content, encoding="utf-8")
    _secure_test_path(legacy)
    monkeypatch.setenv("APPDATA", str(appdata))
    runner = Mock(
        side_effect=[
            SimpleNamespace(returncode=3, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
        ]
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is True
    assert not legacy.exists()
    assert legacy.with_name("jacked.vbs.pre-v2").read_text() == legacy_content
    assert runner.call_args_list[1].args[0][:2] == [system_program("schtasks"), "/Create"]
    assert runner.call_args_list[2].args[0] == [
        system_program("schtasks"),
        "/Run",
        "/TN",
        "ai.hank.jacked",
    ]


def test_install_task_foreign_registered_definition_never_changes_disk(tmp_path):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    previous = _previous_generation(rendered.content, spec.generation)
    path.write_bytes(previous)
    runner = Mock(return_value=SimpleNamespace(returncode=0, stdout="<Task />"))

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert "registered task is foreign" in result.reason
    assert path.read_bytes() == previous
    assert runner.call_count == 1


def test_install_task_run_failure_restores_stopped_task_and_artifact(tmp_path):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    previous = _previous_generation(rendered.content, spec.generation)
    path.write_bytes(previous)
    runner = Mock(
        side_effect=[
            SimpleNamespace(returncode=0, stdout=decode_task_xml(previous)),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=1, stdout=""),
            SimpleNamespace(returncode=5, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
        ]
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert "previous Task Scheduler state restored" in result.reason
    assert path.read_bytes() == previous
    assert runner.call_count == 5
    assert not path.with_name(f".{path.name}.transition-backup").exists()


def test_install_task_reports_and_retains_failed_rollback_evidence(tmp_path):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    previous = _previous_generation(rendered.content, spec.generation)
    path.write_bytes(previous)
    runner = Mock(
        side_effect=[
            SimpleNamespace(returncode=0, stdout=decode_task_xml(previous)),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=5, stdout=""),
            SimpleNamespace(returncode=5, stdout=""),
        ]
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    backup = path.with_name(f".{path.name}.transition-backup")
    assert result.ok is False
    assert "rollback failed" in result.reason
    assert str(backup) in result.reason
    assert backup.read_bytes() == previous
    assert path.read_bytes() == previous


def test_ambiguous_task_create_is_deleted_before_legacy_vbs_returns(
    tmp_path, monkeypatch
):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    appdata = tmp_path / "AppData" / "Roaming"
    legacy = (
        appdata
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "jacked.vbs"
    )
    legacy.parent.mkdir(parents=True)
    legacy.write_text(
        'Set WshShell = CreateObject("WScript.Shell")\n'
        'WshShell.Run """C:\\bin\\jacked.exe"" service start'
        ' --port 8321", 0, False\n',
        encoding="utf-8",
    )
    _secure_test_path(legacy)
    monkeypatch.setenv("APPDATA", str(appdata))
    calls = []

    def run(command, **_kwargs):
        calls.append(command)
        if ntpath.basename(command[0]).lower() == "powershell.exe" and len(calls) == 1:
            return SimpleNamespace(returncode=3, stdout="")
        if command[1] == "/Create":
            raise subprocess.TimeoutExpired("schtasks", 15)
        if ntpath.basename(command[0]).lower() == "powershell.exe":
            return SimpleNamespace(returncode=0, stdout=decode_task_xml(rendered.content))
        if command[1] == "/Delete":
            assert not legacy.exists()
            return SimpleNamespace(returncode=0, stdout="")
        raise AssertionError(command)

    result = install_owned_supervisor(spec, path, environment=environment, run=run)

    assert result.ok is False
    assert "previous Task Scheduler state restored" in result.reason
    assert legacy.exists()
    steps = ["query" if ntpath.basename(call[0]).lower() == "powershell.exe" else call[1] for call in calls]
    assert steps == ["query", "/Create", "query", "/Delete"]


def test_is_known_legacy_artifact_recognises_the_pre_v2_startup_vbs(tmp_path):
    from jacked.service.supervisors import is_known_legacy_artifact

    legacy = tmp_path / "jacked.vbs"
    legacy.write_text(
        'Set WshShell = CreateObject("WScript.Shell")\n'
        'WshShell.Run """C:\\bin\\jacked.exe"" service start --port 8321", 0, False\n',
        encoding="utf-8",
    )
    _secure_test_path(legacy)

    assert is_known_legacy_artifact(
        legacy, "ai.hank.jacked", SupervisorKind.TASK_SCHEDULER
    )


def test_is_known_legacy_artifact_rejects_a_foreign_startup_vbs(tmp_path):
    from jacked.service.supervisors import is_known_legacy_artifact

    legacy = tmp_path / "jacked.vbs"
    legacy.write_text('WshShell.Run "format c:", 0, False\n', encoding="utf-8")
    _secure_test_path(legacy)

    assert not is_known_legacy_artifact(
        legacy, "ai.hank.jacked", SupervisorKind.TASK_SCHEDULER
    )


def test_is_known_legacy_artifact_rejects_the_owned_task_xml(tmp_path):
    from jacked.service.supervisors import is_known_legacy_artifact

    spec, _environment, _rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )

    assert not is_known_legacy_artifact(
        path, spec.service_id, SupervisorKind.TASK_SCHEDULER
    )


# --- #165i: schtasks reads task XML as UTF-16 -------------------------------

_MALFORMED = (
    "ERROR: The task XML is malformed.\n\n"
    "(1,40)::ERROR: unable to switch the encoding\n"
)


def _query_output(content: bytes) -> bytes:
    """Task XML the way the COM query writes it: UTF-8 text that still
    declares UTF-16."""
    return decode_task_xml(content).encode("utf-8")


def test_rendered_task_is_utf16_with_a_matching_declaration(tmp_path):
    import codecs
    from xml.etree import ElementTree

    _, _, rendered, _ = _installed_artifact(tmp_path, SupervisorKind.TASK_SCHEDULER)
    assert rendered.content.startswith(codecs.BOM_UTF16_LE)
    text = rendered.content.decode("utf-16")
    assert text.startswith('<?xml version="1.0" encoding="UTF-16"?>')
    assert ElementTree.fromstring(rendered.content).tag.endswith("Task")


def test_create_failure_names_the_step_and_the_schtasks_message(tmp_path):
    spec, environment, _, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    runner = Mock(
        side_effect=[
            SimpleNamespace(returncode=3, stdout=b"", stderr=b""),
            SimpleNamespace(returncode=1, stdout="", stderr=_MALFORMED),
            SimpleNamespace(returncode=3, stdout=b"", stderr=b""),
        ]
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert result.reason.startswith(
        "schtasks /Create exit 1: ERROR: The task XML is malformed."
    )
    assert "previous Task Scheduler state restored" in result.reason


def test_a_registered_task_read_back_is_owned_and_its_backup_restores(tmp_path):
    """The second install reads our own task back. Its backup must be a file
    schtasks /Create accepts: canonical UTF-16, never re-encoded UTF-8."""
    from xml.etree import ElementTree

    from jacked.service.supervisors import extract_marker

    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    previous = _previous_generation(rendered.content, spec.generation)
    path.write_bytes(previous)
    restored_from = []

    def run(argv, **kwargs):
        if ntpath.basename(argv[0]).lower() == "powershell.exe":
            return SimpleNamespace(returncode=0, stdout=_query_output(previous), stderr=b"")
        if argv[1] == "/Create" and ".transition-backup" in argv[5]:
            restored_from.append(Path(argv[5]).read_bytes())
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv[1] == "/Run" and not restored_from:
            return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: Access is denied.\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = install_owned_supervisor(spec, path, environment=environment, run=run)

    assert result.ok is False
    assert result.reason.startswith("schtasks /Run exit 1: ERROR: Access is denied.")
    assert "previous Task Scheduler state restored" in result.reason
    assert restored_from == [previous]  # the bytes schtasks will accept
    marker = extract_marker(restored_from[0], SupervisorKind.TASK_SCHEDULER)
    assert marker["generation"] == "0" * len(spec.generation)
    assert ElementTree.fromstring(restored_from[0]).tag.endswith("Task")


def test_a_utf8_artifact_from_an_older_jacked_is_replaced(tmp_path):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    body = decode_task_xml(rendered.content).split("?>", 1)[1].lstrip()
    legacy = ("<?xml version='1.0' encoding='utf-8'?>\n" + body).encode("utf-8")
    path.write_bytes(legacy)
    runner = Mock(
        side_effect=[
            SimpleNamespace(returncode=3, stdout=b"", stderr=b""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        ]
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is True, result.reason
    assert path.read_bytes() == rendered.content


# --- the legacy VBS renames under a Windows retry ------------------------------

LEGACY_VBS = (
    b'Set WshShell = CreateObject("WScript.Shell")\r\n'
    b'WshShell.Run """C:\\bin\\jacked.exe"" service start", 0, False\r\n'
)


def _windows_rename_refused_once(monkeypatch, during_pause) -> list:
    """The first rename is refused while another handle holds a file, and
    ``during_pause`` runs in the retry pause (a concurrent writer)."""
    from jacked import atomic_io

    tries: list = []
    real_replace = os.replace

    def replace(src, dst):
        tries.append(Path(dst).name)
        if len(tries) == 1:
            raise PermissionError(13, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(atomic_io.sys, "platform", "win32")
    monkeypatch.setattr(atomic_io.os, "replace", replace)
    monkeypatch.setattr(atomic_io.time, "sleep", lambda _seconds: during_pause())
    return tries


def test_retiring_the_legacy_vbs_keeps_a_backup_written_in_the_retry_pause(
    tmp_path, monkeypatch
):
    from jacked.service.supervisors.task_scheduler import _retire_legacy_vbs

    legacy = tmp_path / "jacked.vbs"
    legacy.write_bytes(LEGACY_VBS)
    backup = tmp_path / "jacked.vbs.pre-v2"
    tries = _windows_rename_refused_once(
        monkeypatch, lambda: backup.write_bytes(b"concurrent")
    )

    assert _retire_legacy_vbs(legacy, LEGACY_VBS) is None
    assert backup.read_bytes() == b"concurrent"
    assert legacy.read_bytes() == LEGACY_VBS
    assert tries == ["jacked.vbs.pre-v2"]  # not tried again after the change


def test_restoring_the_legacy_vbs_keeps_a_script_written_in_the_retry_pause(
    tmp_path, monkeypatch
):
    from jacked.service.supervisors.task_scheduler import _restore_legacy_vbs

    legacy = tmp_path / "jacked.vbs"
    backup = tmp_path / "jacked.vbs.pre-v2"
    backup.write_bytes(LEGACY_VBS)
    tries = _windows_rename_refused_once(
        monkeypatch, lambda: legacy.write_bytes(b"concurrent")
    )

    assert _restore_legacy_vbs(legacy, backup, LEGACY_VBS) is False
    assert legacy.read_bytes() == b"concurrent"
    assert backup.read_bytes() == LEGACY_VBS
    assert tries == ["jacked.vbs"]


def test_restoring_the_legacy_vbs_refuses_a_backup_changed_in_the_retry_pause(
    tmp_path, monkeypatch
):
    """The startup slot stays free, but another writer changes the backup in
    the retry pause. The retry must not publish the changed backup."""
    from jacked.service.supervisors.task_scheduler import _restore_legacy_vbs

    legacy = tmp_path / "jacked.vbs"
    backup = tmp_path / "jacked.vbs.pre-v2"
    backup.write_bytes(LEGACY_VBS)
    tries = _windows_rename_refused_once(
        monkeypatch, lambda: backup.write_bytes(b"changed in the pause")
    )

    assert _restore_legacy_vbs(legacy, backup, LEGACY_VBS) is False
    assert not legacy.exists()
    assert backup.read_bytes() == b"changed in the pause"
    assert tries == ["jacked.vbs"]  # one refused try, no retry rename


def test_restoring_the_legacy_vbs_reports_a_script_changed_at_the_rename(
    tmp_path, monkeypatch
):
    """The last check and the rename are two steps. When the backup changes
    between them, the restore reports a failure, not a restored script."""
    from jacked import atomic_io
    from jacked.service.supervisors.task_scheduler import _restore_legacy_vbs

    legacy = tmp_path / "jacked.vbs"
    backup = tmp_path / "jacked.vbs.pre-v2"
    backup.write_bytes(LEGACY_VBS)
    real_replace = os.replace

    def change_then_rename(src, dst):
        Path(src).write_bytes(b"changed at the rename")
        real_replace(src, dst)

    monkeypatch.setattr(atomic_io.os, "replace", change_then_rename)

    assert _restore_legacy_vbs(legacy, backup, LEGACY_VBS) is False
    assert legacy.read_bytes() == b"changed at the rename"
    assert not backup.exists()


def test_restoring_the_legacy_vbs_refuses_a_backup_it_cannot_read(tmp_path):
    """The first check reads the backup inside the same error handling as the
    retry: a backup that cannot be read stops the restore, it is no crash."""
    from jacked.service.supervisors.task_scheduler import _restore_legacy_vbs

    legacy = tmp_path / "jacked.vbs"
    backup = tmp_path / "jacked.vbs.pre-v2"
    backup.mkdir()  # it exists, but reading it raises an OSError

    assert _restore_legacy_vbs(legacy, backup, LEGACY_VBS) is False
    assert not legacy.exists() and backup.is_dir()


def _place_legacy_vbs(tmp_path, monkeypatch) -> Path:
    """A known pre-v2 startup script in a test APPDATA."""
    appdata = tmp_path / "AppData" / "Roaming"
    startup = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    legacy = startup / "jacked.vbs"
    legacy.write_bytes(LEGACY_VBS)
    _secure_test_path(legacy)
    monkeypatch.setenv("APPDATA", str(appdata))
    return legacy


def test_a_failed_task_backup_puts_the_legacy_vbs_back(tmp_path, monkeypatch):
    """The prepare step retires the script, then the task backup fails: the
    retired script goes back to the startup slot."""
    from jacked.service.supervisors import task_scheduler

    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    previous = _previous_generation(rendered.content, spec.generation)
    path.write_bytes(previous)
    legacy = _place_legacy_vbs(tmp_path, monkeypatch)
    monkeypatch.setattr(task_scheduler, "_stage_task_backup", lambda _path, _content: None)
    runner = Mock(
        return_value=SimpleNamespace(returncode=0, stdout=decode_task_xml(previous))
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert "registered task backup failed" in result.reason
    assert legacy.read_bytes() == LEGACY_VBS
    assert not legacy.with_name("jacked.vbs.pre-v2").exists()
    assert runner.call_count == 1  # the task query only


def test_a_foreign_artifact_at_reconcile_puts_the_legacy_vbs_back(tmp_path, monkeypatch):
    """The reconcile step finds a foreign task file after the script was
    retired: the retired script goes back, and the reason says no more."""
    from jacked.service.supervisors import task_scheduler
    from jacked.service.supervisors._artifacts import (
        ArtifactDisposition,
        ArtifactInspection,
    )

    spec, environment, _, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    legacy = _place_legacy_vbs(tmp_path, monkeypatch)
    monkeypatch.setattr(
        task_scheduler,
        "reconcile_artifact",
        lambda _path, _expected: ArtifactInspection(
            ArtifactDisposition.FOREIGN, "task file is foreign"
        ),
    )
    runner = Mock(return_value=SimpleNamespace(returncode=3, stdout=""))

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert result.reason == "task file is foreign"  # no "legacy backup restore failed"
    assert legacy.read_bytes() == LEGACY_VBS
    assert not legacy.with_name("jacked.vbs.pre-v2").exists()
    assert runner.call_count == 1  # the task query only


def test_the_legacy_vbs_renames_land_on_retry_when_nothing_changed(tmp_path, monkeypatch):
    from jacked.service.supervisors.task_scheduler import (
        _restore_legacy_vbs,
        _retire_legacy_vbs,
    )

    legacy = tmp_path / "jacked.vbs"
    legacy.write_bytes(LEGACY_VBS)
    tries = _windows_rename_refused_once(monkeypatch, lambda: None)

    backup = _retire_legacy_vbs(legacy, LEGACY_VBS)
    assert backup == tmp_path / "jacked.vbs.pre-v2"
    assert backup.read_bytes() == LEGACY_VBS and not legacy.exists()
    assert tries == ["jacked.vbs.pre-v2", "jacked.vbs.pre-v2"]

    tries.clear()
    assert _restore_legacy_vbs(legacy, backup, LEGACY_VBS) is True
    assert legacy.read_bytes() == LEGACY_VBS and not backup.exists()


def test_matching_registered_task_skips_schtasks_create(tmp_path):
    """When registered task XML already matches expected marker/action/trigger, skip /Create."""
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if ntpath.basename(argv[0]).lower() == "powershell.exe":
            return SimpleNamespace(returncode=0, stdout=_query_output(rendered.content), stderr=b"")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = install_owned_supervisor(spec, path, environment=environment, run=run)

    assert result.ok is True, result.reason
    verbs = [argv[1] for argv in calls if ntpath.basename(argv[0]).lower() == "schtasks.exe"]
    assert verbs == ["/End", "/Run"]


def test_failed_create_with_previous_task_does_not_rollback_create_or_strand_backup(tmp_path):
    """If /Create fails while a prior task is registered, do not run backup /Create or strand .transition-backup."""
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    previous = _previous_generation(rendered.content, spec.generation)
    path.write_bytes(previous)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if ntpath.basename(argv[0]).lower() == "powershell.exe":
            return SimpleNamespace(returncode=0, stdout=_query_output(previous), stderr=b"")
        if argv[1] == "/Create":
            return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: Access is denied.\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = install_owned_supervisor(spec, path, environment=environment, run=run)

    assert result.ok is False
    assert "Access is denied" in result.reason
    schtasks_calls = [argv for argv in calls if ntpath.basename(argv[0]).lower() == "schtasks.exe"]
    assert len(schtasks_calls) == 1
    assert not path.with_name(f".{path.name}.transition-backup").exists()


def test_stale_mismatched_transition_backup_is_overwritten_cleanly(tmp_path):
    from jacked.service.supervisors.task_scheduler import _stage_task_backup

    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    backup = path.with_name(f".{path.name}.transition-backup")
    backup.write_bytes(b"stale-backup")
    staged = _stage_task_backup(path, rendered.content)
    assert staged == backup
    assert backup.read_bytes() == rendered.content
