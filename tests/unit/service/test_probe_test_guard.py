"""The guard of the probe tests (``tests/_tailscale_fixtures.py``, rulings R5-k and PR2-E, review L9).

In every test, a "tailscale serve check failed" record fails the test
unless the test asks for ``allow_failed_check``: no list of file names can
miss a probe test. The guard listens on the ``jacked.service`` logger, so
it covers ``serve_lifespan`` as well as ``serve_forward``. Each case runs in
a child pytest whose conftest imports the guard, in a test file with a name
that no list holds.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

_INNER = '''
import asyncio
import logging

from jacked.service import serve_forward, serve_lifespan


class _RaisingProbe:
    def first_check(self):
        raise RuntimeError("the first check raised")

    def watch(self):
        pass

    def note_stuck(self):
        pass


def _start_with_a_first_check_that_raises(monkeypatch):
    monkeypatch.setattr(serve_forward, "PROBE", _RaisingProbe())
    asyncio.run(serve_lifespan.start())


def test_lifespan_check_raises(monkeypatch):
    _start_with_a_first_check_that_raises(monkeypatch)


def test_lifespan_check_raises_on_purpose(monkeypatch, allow_failed_check):
    _start_with_a_first_check_that_raises(monkeypatch)


def test_watch_check_raises():
    logging.getLogger("jacked.service.serve_forward").warning("The tailscale serve check failed (RuntimeError).")
'''


def test_the_guard_fails_a_probe_test_whose_lifespan_check_raised(tmp_path):
    (tmp_path / "conftest.py").write_text(
        "from tests._tailscale_fixtures import _no_failed_probe_check, allow_failed_check  # noqa: F401\n",
        encoding="utf-8",
    )
    (tmp_path / "test_any_route.py").write_text(_INNER, encoding="utf-8")
    root = str(Path(__file__).resolve().parents[3])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [root, os.environ.get("PYTHONPATH")]))}

    child = subprocess.run(
        [sys.executable, "-m", "pytest", "test_any_route.py", "-q", "-rA", "-p", "no:cacheprovider", "-p", "no:randomly",
         "--rootdir", str(tmp_path), "-c", os.devnull],
        cwd=tmp_path, capture_output=True, text=True, timeout=120, env=env,
    )

    out = child.stdout
    # The guard fails a test in its teardown, so pytest counts that test as passed and as an error.
    assert re.search(r"\b3 passed, 2 errors\b", out), out[-2000:]
    errors = set(re.findall(r"^ERROR test_any_route\.py::(\w+)", out, re.M))
    assert errors == {"test_lifespan_check_raises", "test_watch_check_raises"}, out[-2000:]
    assert "The first tailscale serve check failed (RuntimeError)" in out
