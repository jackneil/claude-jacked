import hashlib
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
import ntpath
from jacked.winproc import system_program

from jacked.service.spec import SupervisorKind
from jacked.service.supervisors import (
    ArtifactDisposition,
    inspect_artifact,
    install_owned_supervisor,
    reconcile_artifact,
    render_launchd,
    render_systemd_user,
    render_task_scheduler,
    restart_owned_supervisor,
)
from jacked.service.supervisors.uninstall import uninstall_owned_supervisor
from jacked.service.supervisors._transition import SupervisorTransitionLease
from tests.unit.service.supervisor_test_support import (
    installed_artifact as _installed_artifact,
)
from tests.unit.service.supervisor_test_support import make_spec as _spec


def _missing_systemd_runner():
    return Mock(
        side_effect=[
            SimpleNamespace(
                returncode=0,
                stdout=(
                    "LoadState=not-found\nFragmentPath=\n"
                    "ActiveState=inactive\nUnitFileState=disabled\n"
                ),
            ),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
        ]
    )


@pytest.mark.parametrize(
    ("kind", "renderer", "needle"),
    [
        (SupervisorKind.LAUNCHD, render_launchd, b"/usr/bin/env"),
        (
            SupervisorKind.SYSTEMD_USER,
            render_systemd_user,
            b"ExecStart=/usr/bin/env -i",
        ),
        (SupervisorKind.TASK_SCHEDULER, render_task_scheduler, b"IgnoreNew"),
    ],
)
def test_renderers_embed_exact_generation_and_clean_launch(kind, renderer, needle):
    spec = _spec(kind)
    environment = {"HOME": "/tmp/user", "PATH": "/usr/bin:/bin"}
    if kind is SupervisorKind.TASK_SCHEDULER:
        environment["JACKED_SERVICE_USER"] = "sid:S-1-5-21-123"
    artifact = renderer(spec, environment=environment)
    # A task definition is UTF-16 (#165i); compare the text, not raw bytes.
    text = (
        artifact.content.decode("utf-16")
        if kind is SupervisorKind.TASK_SCHEDULER
        else artifact.content.decode("utf-8")
    )
    assert spec.generation in text
    assert needle.decode() in text
    assert "OPENAI_API_KEY" not in text
    if kind is SupervisorKind.TASK_SCHEDULER:
        assert "ExecutionPolicy Bypass" in text
        assert "ExecutionPolicy AllSigned" not in text
        assert "windows/2004/02/mit/task" in text
        root = ElementTree.fromstring(artifact.content)
        namespace = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        assert (
            root.findtext("./t:Principals/t:Principal/t:UserId", namespaces=namespace)
            == "S-1-5-21-123"
        )
        assert root.find("./t:Actions", namespace).attrib["Context"] == "CurrentUser"


def test_systemd_unit_retries_failed_starts_with_bounded_limits():
    spec = _spec(SupervisorKind.SYSTEMD_USER)
    rendered = render_systemd_user(spec, environment={"HOME": "/tmp/user"})
    text = rendered.content.decode("utf-8")
    unit_section, service_section = text.split("[Service]", 1)

    assert "StartLimitIntervalSec=300" in unit_section
    assert "StartLimitBurst=5" in unit_section
    assert "Restart=on-failure" in service_section
    assert "RestartSec=5" in service_section


def test_launchd_plist_keeps_keepalive_on_failure_only():
    import plistlib

    spec = _spec(SupervisorKind.LAUNCHD)
    rendered = render_launchd(spec, environment={"HOME": "/tmp/user"})
    payload = plistlib.loads(rendered.content)

    assert payload["KeepAlive"] == {"SuccessfulExit": False}
    assert payload["RunAtLoad"] is True


def test_reconcile_is_idempotent_and_refuses_foreign_artifact(tmp_path):
    spec = _spec(SupervisorKind.SYSTEMD_USER)
    artifact = render_systemd_user(
        spec, environment={"HOME": "/tmp/user", "PATH": "/usr/bin:/bin"}
    )
    path = tmp_path / "jacked.service"
    assert inspect_artifact(path, artifact).disposition is ArtifactDisposition.MISSING
    assert (
        reconcile_artifact(path, artifact).disposition is ArtifactDisposition.INSTALLED
    )
    assert (
        reconcile_artifact(path, artifact).disposition is ArtifactDisposition.MATCHING
    )

    path.write_text("[Unit]\nDescription=someone else's service\n")
    before = path.read_bytes()
    result = reconcile_artifact(path, artifact)
    assert result.disposition is ArtifactDisposition.FOREIGN
    assert path.read_bytes() == before


def test_restart_never_invokes_supervisor_for_foreign_artifact(tmp_path):
    from unittest.mock import Mock

    launcher = tmp_path / "launcher"
    launcher.write_bytes(b"launcher")
    launcher.chmod(0o700)
    spec = _spec(
        SupervisorKind.SYSTEMD_USER,
        launcher_path=launcher,
        launcher_hash=hashlib.sha256(b"launcher").hexdigest(),
    )
    path = tmp_path / "jacked.service"
    path.write_text("[Unit]\nDescription=foreign\n")
    runner = Mock()
    result = restart_owned_supervisor(
        spec,
        path,
        environment={"HOME": "/tmp/user", "PATH": "/usr/bin:/bin"},
        run=runner,
    )
    assert result.ok is False
    assert result.action == "refused"
    runner.assert_not_called()


@pytest.mark.parametrize("operation", ["install", "restart", "uninstall"])
def test_all_native_mutators_share_one_transition_lease(tmp_path, operation):
    spec, environment, _, path = _installed_artifact(
        tmp_path, SupervisorKind.SYSTEMD_USER
    )
    runner = Mock()

    with SupervisorTransitionLease(path, spec.service_id):
        if operation == "install":
            result = install_owned_supervisor(
                spec, path, environment=environment, run=runner
            )
        elif operation == "restart":
            result = restart_owned_supervisor(
                spec, path, environment=environment, run=runner
            )
        else:
            result = uninstall_owned_supervisor(
                spec, path, environment=environment, run=runner
            )

    assert result.ok is False
    assert result.action == "refused"
    assert "transition" in result.reason
    runner.assert_not_called()


def test_restart_invokes_exact_owned_supervisor(tmp_path):
    from unittest.mock import Mock

    launcher = tmp_path / "launcher"
    launcher.write_bytes(b"launcher")
    launcher.chmod(0o700)
    spec = _spec(
        SupervisorKind.SYSTEMD_USER,
        launcher_path=launcher,
        launcher_hash=hashlib.sha256(b"launcher").hexdigest(),
    )
    artifact = render_systemd_user(
        spec, environment={"HOME": "/tmp/user", "PATH": "/usr/bin:/bin"}
    )
    path = tmp_path / "jacked.service"
    reconcile_artifact(path, artifact)
    runner = Mock(
        side_effect=[
            SimpleNamespace(
                returncode=0,
                stdout=(
                    f"LoadState=loaded\nFragmentPath={path}\nNeedDaemonReload=no\n"
                ),
            ),
            SimpleNamespace(returncode=0, stdout=""),
        ]
    )
    result = restart_owned_supervisor(
        spec,
        path,
        environment={"HOME": "/tmp/user", "PATH": "/usr/bin:/bin"},
        run=runner,
    )
    assert result.ok is True
    assert runner.call_args_list[1].args[0] == [
        "systemctl",
        "--user",
        "restart",
        "jacked.service",
    ]


def test_install_reconciles_before_systemd_activation(tmp_path):
    launcher = tmp_path / "launcher"
    launcher.write_bytes(b"launcher")
    launcher.chmod(0o700)
    spec = _spec(
        SupervisorKind.SYSTEMD_USER,
        launcher_path=launcher,
        launcher_hash=hashlib.sha256(b"launcher").hexdigest(),
    )
    artifact = tmp_path / "jacked.service"
    runner = _missing_systemd_runner()

    result = install_owned_supervisor(
        spec,
        artifact,
        environment={"HOME": "/tmp/user", "PATH": "/usr/bin:/bin"},
        run=runner,
    )

    assert result.ok is True
    assert artifact.exists()
    assert runner.call_args_list[1].args[0] == [
        "systemctl",
        "--user",
        "daemon-reload",
    ]
    assert runner.call_args_list[2].args[0] == [
        "systemctl",
        "--user",
        "enable",
        "jacked.service",
    ]
    assert runner.call_args_list[3].args[0] == [
        "systemctl",
        "--user",
        "restart",
        "jacked.service",
    ]


def test_install_systemd_refuses_foreign_loaded_fragment_before_write(tmp_path):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.SYSTEMD_USER
    )
    previous = rendered.content.replace(
        spec.generation.encode(), b"0" * len(spec.generation)
    )
    path.write_bytes(previous)
    runner = Mock(
        return_value=SimpleNamespace(
            returncode=0,
            stdout=(
                "LoadState=loaded\nFragmentPath=/tmp/foreign.service\n"
                "ActiveState=active\nUnitFileState=enabled\n"
            ),
        )
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert "identity differs" in result.reason
    assert path.read_bytes() == previous
    assert runner.call_count == 1


def test_install_systemd_restores_old_generation_after_restart_failure(tmp_path):
    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.SYSTEMD_USER
    )
    previous = rendered.content.replace(
        spec.generation.encode(), b"0" * len(spec.generation)
    )
    path.write_bytes(previous)
    runner = Mock(
        side_effect=[
            SimpleNamespace(
                returncode=0,
                stdout=(
                    f"LoadState=loaded\nFragmentPath={path}\n"
                    "ActiveState=active\nUnitFileState=enabled\n"
                ),
            ),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=5, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
        ]
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert "previous systemd state restored" in result.reason
    assert path.read_bytes() == previous
    assert runner.call_args_list[4].args[0][-1] == "daemon-reload"
    assert runner.call_args_list[5].args[0][-2:] == ["enable", "jacked.service"]
    assert runner.call_args_list[6].args[0][-2:] == ["restart", "jacked.service"]


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_task_restart_recognizes_its_own_task_read_back_as_utf8(tmp_path, bom):
    """#165i: the read-back XML is UTF-8 text that still declares UTF-16.
    Re-encoding it as-is made the restart refuse its own task as
    "identity differs"."""
    from jacked.service.supervisors._task_xml import decode_task_xml

    spec, environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    printed = bom + decode_task_xml(rendered.content).encode("utf-8")
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if ntpath.basename(argv[0]).lower() == "powershell.exe":
            return SimpleNamespace(returncode=0, stdout=printed, stderr=b"")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = restart_owned_supervisor(spec, path, environment=environment, run=run)

    assert result.ok is True, result.reason
    assert calls[-1] == [system_program("schtasks"), "/Run", "/TN", spec.service_id]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<plist version="1.0"><dict><key>JackedOwner</key>',
            id="truncated-xml",
        ),
        pytest.param(
            b'<plist version="1.0"><dict><key>JackedOwner</key>'
            b"<date>bad</date></dict></plist>",
            id="malformed-date",
        ),
        pytest.param(
            b'<plist version="1.0"><dict><key>JackedOwner</key>'
            b"<integer>x</integer></dict></plist>",
            id="malformed-integer",
        ),
        pytest.param(
            b'<plist version="1.0"><array><string>JackedOwner</string></array></plist>',
            id="array-root",
        ),
    ],
)
def test_a_corrupt_launchd_plist_has_no_marker_and_reads_as_foreign(tmp_path, content):
    """plistlib raises expat's ExpatError for malformed XML (a truncated
    file) and AttributeError for a malformed date, not only ValueError."""
    from jacked.service.supervisors import extract_marker

    _spec_unused, _environment, rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.LAUNCHD
    )
    path.write_bytes(content)

    assert extract_marker(content, SupervisorKind.LAUNCHD) is None
    inspection = inspect_artifact(path, rendered)
    assert inspection.disposition is ArtifactDisposition.FOREIGN
    assert inspection.reason == "artifact has no valid jacked ownership marker"


def test_a_task_marker_that_is_not_an_object_is_no_marker():
    """A "JACKED-MARKER:[1]" description parsed to a list, and the owner
    checks then called .get on it."""
    from jacked.service.supervisors import extract_marker

    task = (
        b'<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        b"<RegistrationInfo><Description>JACKED-MARKER:[1]</Description>"
        b"</RegistrationInfo></Task>"
    )

    assert extract_marker(task, SupervisorKind.TASK_SCHEDULER) is None


def test_rendered_task_includes_logon_trigger_user_id(tmp_path):
    from xml.etree import ElementTree

    _spec, _env, rendered, _path = _installed_artifact(
        tmp_path, SupervisorKind.TASK_SCHEDULER
    )
    root = ElementTree.fromstring(rendered.content)
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    user_id = root.find(".//t:Triggers/t:LogonTrigger/t:UserId", ns)
    assert user_id is not None
    assert user_id.text == "S-1-5-21-123"


def test_install_systemd_reports_install_action_when_user_bus_unavailable(tmp_path):
    spec, environment, _rendered, path = _installed_artifact(
        tmp_path, SupervisorKind.SYSTEMD_USER
    )
    runner = Mock(
        return_value=SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Failed to connect to bus: No medium found",
        )
    )

    result = install_owned_supervisor(spec, path, environment=environment, run=runner)

    assert result.ok is False
    assert result.action == "install"
    assert "user bus unavailable" in result.reason
