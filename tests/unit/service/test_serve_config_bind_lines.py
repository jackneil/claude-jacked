"""The bind-error lines of ``serve_config.can_bind``: one line per address, error and interval.

Rulings R3-e, R4-g and R5-d. Moved from test_serve_config.py.
"""

from __future__ import annotations



from tests.unit.service.test_serve_config import (
    _Socket,
    _patch_sockets,
)


# --- R3-e (N6): one bind-error line for each stretch of errors ------------------


def _fixed_clock(monkeypatch):
    from jacked.service import serve_config

    now = [1000.0]
    monkeypatch.setattr(serve_config, "_clock", lambda: now[0])
    return now


def test_a_bind_error_that_comes_back_after_a_good_bind_is_logged_again(monkeypatch, caplog):
    """EMFILE, a good bind, then EMFILE after the interval: two WARNINGs (R3-e, R5-d)."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    for bind_error in (OSError(errno.EMFILE, "test"), None):
        _patch_sockets(monkeypatch, _Socket(bind_error=bind_error))
        assert serve_config.can_bind("100.64.0.9") is True
    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    assert serve_config.can_bind("100.64.0.9") is True

    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_config"]
    assert len(lines) == 2 and all("(EMFILE)" in line and "more" not in line for line in lines)


def test_a_foreign_address_ends_a_stretch_of_bind_errors_too(monkeypatch, caplog):
    """EMFILE, EADDRNOTAVAIL (the address is not on this machine), then EMFILE
    after the interval: the stretch ended, and the next error has its own line."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    for bind_error in (OSError(errno.EMFILE, "test"), OSError(errno.EADDRNOTAVAIL, "test")):
        _patch_sockets(monkeypatch, _Socket(bind_error=bind_error))
        serve_config.can_bind("100.64.0.9")
    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    serve_config.can_bind("100.64.0.9")

    assert len([r for r in caplog.records if r.name == "jacked.service.serve_config"]) == 2


# --- R5-d (F4, L-6, BIND-FOLD-RESIDUAL): a good bind keeps the interval clock ---


def test_a_flapping_error_writes_one_line_per_interval(monkeypatch, caplog):
    """L-6: EMFILE and a good bind of the same address, 100 times in one interval."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    for _ in range(100):
        for bind_error in (OSError(errno.EMFILE, "test"), None):
            _patch_sockets(monkeypatch, _Socket(bind_error=bind_error))
            serve_config.can_bind("100.64.0.9")
        now[0] += 0.1
    assert len(_bind_lines(caplog)) == 1

    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    _patch_sockets(monkeypatch, _Socket())
    serve_config.can_bind("100.64.0.9")
    assert len(_bind_lines(caplog)) == 1  # a good bind writes no line (PR2-B)
    serve_config.flush_bind_warnings()  # the tick of the check loop

    lines = _bind_lines(caplog)
    assert lines[1:] == ["99 more bind tests failed (EMFILE) before a bind of that address worked."]


def test_the_folded_count_of_a_stretch_that_a_good_bind_ends_is_written(monkeypatch, caplog):
    """F4 and R6-3: 5 EMFILE, a good bind, then the loop flush after the interval:
    the 4 are written. That count line is the line of the new interval, so the
    next EMFILE folds and writes no line."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    for _ in range(5):
        serve_config.can_bind("100.64.0.9")
    _patch_sockets(monkeypatch, _Socket())
    serve_config.can_bind("100.64.0.9")
    assert len(_bind_lines(caplog)) == 1

    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    serve_config.can_bind("100.64.0.9")
    serve_config.flush_bind_warnings()
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    serve_config.can_bind("100.64.0.9")

    lines = _bind_lines(caplog)
    assert lines[1:] == ["4 more bind tests failed (EMFILE) before a bind of that address worked."]


def test_a_count_is_written_by_the_loop_flush_and_never_by_another_key(monkeypatch, caplog):
    """PR2-B: each key is independent, so a bind test of another address writes no
    line of this key. The loop flush writes the count and starts a new interval."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _ByAddress({"fe80::1": OSError(errno.EINVAL, "test")}))
    for _ in range(3):
        serve_config.can_bind("fe80::1")
    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    serve_config.can_bind("100.64.0.9")
    assert len(_bind_lines(caplog)) == 1
    serve_config.flush_bind_warnings()

    assert _bind_lines(caplog)[1:] == ["2 more bind tests failed (EINVAL) since the last line."]
    assert serve_config._bind_warnings == {("fe80::1", "EINVAL"): (now[0], 0, False)}


def test_each_test_starts_with_no_bind_error_logged():
    """The conftest fixture resets the logged errors, so no test depends on the order."""
    from jacked.service import serve_config

    assert serve_config._bind_warnings == {}


# --- R4-g (BIND-LOG-1, L-6): one line per address and error, per interval -------


class _ByAddress(_Socket):
    """A fake socket whose bind raises the error that ``errors`` gives for the address."""

    def __init__(self, errors):
        super().__init__()
        self.errors = errors

    def bind(self, address):
        error = self.errors.get(address[0])
        if error is not None:
            raise error


def _bind_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_config"]


def test_a_foreign_address_does_not_end_the_stretch_of_another_address(monkeypatch, caplog):
    """BIND-LOG-1: fe80::1 always fails with EINVAL. A tailnet peer between the
    checks gets EADDRNOTAVAIL. That answer is about another address."""
    import errno
    import logging

    from jacked.service import serve_config

    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _ByAddress({"fe80::1": OSError(errno.EINVAL, "test"),
                                            "100.64.0.9": OSError(errno.EADDRNOTAVAIL, "test")}))
    for _ in range(5):
        assert serve_config.can_bind("fe80::1") is True
        assert serve_config.can_bind("100.64.0.9") is False

    lines = _bind_lines(caplog)
    assert len(lines) == 1 and "(EINVAL)" in lines[0]


def test_one_bind_error_line_per_interval_with_the_folded_count(monkeypatch, caplog):
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = [1000.0]
    monkeypatch.setattr(serve_config, "_clock", lambda: now[0])
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    for _ in range(100):
        serve_config.can_bind("100.64.0.9")
        now[0] += 0.1
    assert len(_bind_lines(caplog)) == 1

    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    serve_config.can_bind("100.64.0.9")

    lines = _bind_lines(caplog)
    assert len(lines) == 2
    assert "(99 more since the last line)" in lines[1]  # R5-d: no window that can be old
    assert "100.64" not in " ".join(lines)


def test_another_address_with_the_same_error_has_its_own_line(monkeypatch, caplog):
    import errno
    import logging

    from jacked.service import serve_config

    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    for ip in ("100.64.0.9", "100.64.0.10", "100.64.0.9", "100.64.0.10"):
        serve_config.can_bind(ip)

    assert len(_bind_lines(caplog)) == 2


def test_the_bind_error_line_names_an_address_not_a_client(caplog):
    """Review L5 of PR-2: the same test checks a client address and the target
    of a raw TCP forward in the serve config (_reaches_this_machine), so the
    line names neither as a client."""
    import logging

    from jacked.service import serve_config

    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    serve_config._warn_bind_error("100.64.0.7", "EMFILE")

    line = caplog.records[-1].getMessage()
    assert line == "Could not test whether an address is on this machine (EMFILE). jacked counts it as this machine."
    assert "client" not in line
