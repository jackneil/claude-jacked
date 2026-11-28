"""The fake tailscale CLI of every test, and the fixture that installs a serve config.

``tests/conftest.py`` imports both fixtures, so pytest finds them for every
test. Moved from tests/conftest.py.
"""

import json
import logging
import subprocess

import pytest

STATUS_ARGS = ["status", "--json", "--peers=false"]


def status_text(tun: bool | None = True) -> str:
    """The answer of ``tailscale status --json --peers=false``, in the shape of the real CLI.

    The keys are those of ``ipnstate.Status`` that tailscale 1.9x prints
    (read on this Mac, 2026-11-28), with example values. ``tun=None`` drops
    the ``TUN`` key, as a CLI older than 1.36 does.
    """
    status = {
        "Version": "1.90.6-example",
        "TUN": tun,
        "BackendState": "Running",
        "HaveNodeKey": True,
        "AuthURL": "",
        "TailscaleIPs": ["100.64.12.7", "fd7a:115c:a1e0::7"],
        "Self": {"ID": "nExample", "HostName": "studio", "DNSName": "studio.tailnet-example.ts.net.",
                 "OS": "linux", "TailscaleIPs": ["100.64.12.7", "fd7a:115c:a1e0::7"], "Online": True},
        "Health": [],
        "MagicDNSSuffix": "tailnet-example.ts.net",
        "CurrentTailnet": {"Name": "example.github", "MagicDNSSuffix": "tailnet-example.ts.net", "MagicDNSEnabled": True},
        "CertDomains": None,
        "Peer": None,
        "User": None,
        "ClientVersion": None,
        "ExtraRecords": None,
    }
    if tun is None:
        del status["TUN"]
    return json.dumps(status)


def with_status(run, tun: bool | None = True):
    """``run`` for ``tailscale serve status``, and a status answer (:func:`status_text`) for ``tailscale status``.

    ``run`` never sees the status call, so a fake that counts its calls
    counts one call for each check.
    """
    text = status_text(tun)

    def answer(args, timeout):
        if list(args) == STATUS_ARGS:
            return subprocess.CompletedProcess(["tailscale", *args], 0, text, "")
        return run(args, timeout)

    return answer


@pytest.fixture(autouse=True)
def _fake_tailscale_serve_status(request, monkeypatch):
    """No test reads the real ``tailscale serve`` config.

    ``request_is_local`` asks ``jacked.service.serve_forward`` whether a raw
    TCP forward exists, so almost every route test reaches it. Each test
    gets a fresh probe (no cache leaks from one test to the next) whose fake
    CLI reports no serve config, which checks at once instead of in a
    thread, and which starts no watch thread. A call of the real CLI (a
    probe built with no ``run``) fails the test. A test that needs a
    forward installs its own probe. A test marked ``real_tailscale_seam``
    keeps the real ``_run_cli`` and must mock ``subprocess.run`` itself.
    """
    from jacked.service import serve_config, serve_forward, tailscale_cli
    from jacked.service.serve_config import LocalAddresses

    real_calls: list[list[str]] = []

    def _real_cli(args, timeout):
        real_calls.append(list(args))
        raise RuntimeError("test tripwire: the real tailscale CLI")

    @with_status
    def _no_serve_config(args, timeout):
        return subprocess.CompletedProcess(["tailscale", *args], 0, "{}\n", "")

    if request.node.get_closest_marker("real_tailscale_seam") is None:
        monkeypatch.setattr(serve_forward, "_run_cli", _real_cli)
    # No sign of tailscaled (serve_config asks when no CLI is found): the
    # answer never depends on the paths of the host. A test sets its own.
    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: ())
    # No bind error and no refused CLI is logged yet, so no log test depends on the test order.
    monkeypatch.setattr(serve_config, "_bind_warnings", {})
    monkeypatch.setattr(tailscale_cli, "_logged_refusals", frozenset())
    # No status read has given this node's names yet (the Host guard reads them).
    from jacked.service import tun_mode

    monkeypatch.setattr(tun_mode, "_self_names", frozenset())
    monkeypatch.setattr(
        serve_forward,
        "PROBE",
        serve_forward.ServeForwardProbe(
            run=_no_serve_config,
            spawn=lambda check: check(),
            watch_spawn=lambda loop: None,
            local=LocalAddresses,
        ),
    )
    yield
    assert not real_calls, f"a test ran the real tailscale CLI: {real_calls}"


@pytest.fixture
def tailscale_serve_config(monkeypatch):
    """Install a fake ``tailscale serve status --json`` answer.

    Call it with the config (a dict, dumped as JSON) or with a callable that
    stands in for the CLI. ``tun`` sets the TUN mode that ``tailscale status``
    reports (:func:`with_status`): False is userspace-networking mode, None a
    CLI that does not report it. The callable never sees that call. Other
    keyword arguments go to the probe (``local``, ``store``). The service port is 8321 and no bind plan is
    active, so ``serve_forward.service_port()`` is 8321. The address test
    (``serve_config.is_own_address``) is a loopback-only fake, so no answer
    depends on the addresses of the host. Returns the probe.
    """
    from jacked.api.remote_access import is_loopback_address
    from jacked.service import bind, serve_config, serve_forward
    from jacked.service.serve_config import LocalAddresses

    monkeypatch.setattr(bind, "_active_plan", None)
    monkeypatch.setenv("JACKED_PORT", "8321")
    # With no plan, serve_forward.plan_addresses reads JACKED_HOST.
    monkeypatch.delenv("JACKED_HOST", raising=False)
    # Never the host's own interfaces: only loopback is "this machine" here.
    # A test that needs another answer patches serve_config.is_own_address.
    monkeypatch.setattr(serve_config, "is_own_address", is_loopback_address)

    def install(config, *, tun=True, **options):
        if callable(config):
            run = config
        else:
            text = json.dumps(config)

            def run(args, timeout):
                return subprocess.CompletedProcess(["tailscale", *args], 0, text, "")

        options = {"local": LocalAddresses, **options}
        probe = serve_forward.ServeForwardProbe(
            run=with_status(run, tun), spawn=lambda check: check(), watch_spawn=lambda loop: None, **options
        )
        monkeypatch.setattr(serve_forward, "PROBE", probe)
        return probe

    return install


# A check of the serve-forward probe that raises fails the test that ran it
# (rulings R5-k and PR2-E): a probe that catches the error and logs it would
# let a test pass while the code under test fails. The guard covers every
# test, so no list of probe test files can miss one (review L9 of PR-2). The
# probe of _fake_tailscale_serve_status never raises.
_FAILED_CHECK = "tailscale serve check failed"


@pytest.fixture
def allow_failed_check():
    """A test that makes a check step raise on purpose asks for this fixture."""


@pytest.fixture(autouse=True)
def _no_failed_probe_check(request):
    """Fail a test whose serve-forward check raised (the probe logs a values-free WARNING)."""
    if "allow_failed_check" in request.fixturenames:
        yield
        return
    failed = []

    class _Catch(logging.Handler):
        def emit(self, record):
            if _FAILED_CHECK in record.getMessage():
                failed.append(record.getMessage())

    handler = _Catch(logging.WARNING)
    # The parent of serve_forward and serve_lifespan, so each check of the probe is covered (ruling PR2-E).
    log = logging.getLogger("jacked.service")
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)
    if failed:
        pytest.fail(f"a tailscale serve check raised in this test: {failed}")
