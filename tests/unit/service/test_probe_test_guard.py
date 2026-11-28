"""The guard of the probe tests (``tests/unit/service/conftest.py``, rulings R5-k and PR2-E).

In a probe test file, a "tailscale serve check failed" record fails the test
unless the test asks for ``allow_failed_check``. The guard listens on the
``jacked.service`` logger, so it covers ``serve_lifespan`` as well as
``serve_forward``. Each case runs in a child pytest with a copy of the
conftest, in a test file with the name of a probe test file.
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
    (tmp_path / "conftest.py").write_text(Path(__file__).with_name("conftest.py").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "test_serve_store.py").write_text(_INNER, encoding="utf-8")

    child = subprocess.run(
        [sys.executable, "-m", "pytest", "test_serve_store.py", "-q", "-rA", "-p", "no:cacheprovider", "-p", "no:randomly",
         "--rootdir", str(tmp_path), "-c", os.devnull],
        cwd=tmp_path, capture_output=True, text=True, timeout=120,
    )

    out = child.stdout
    # The guard fails a test in its teardown, so pytest counts that test as passed and as an error.
    assert re.search(r"\b3 passed, 2 errors\b", out), out[-2000:]
    errors = set(re.findall(r"^ERROR test_serve_store\.py::(\w+)", out, re.M))
    assert errors == {"test_lifespan_check_raises", "test_watch_check_raises"}, out[-2000:]
    assert "The first tailscale serve check failed (RuntimeError)" in out
