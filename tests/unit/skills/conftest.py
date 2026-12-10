"""Shared fixtures for the skill script tests.

The /show-me build runs the page's script in node before it writes anything
(``build.render_check``). That costs a node start per build, and most tests
build a page only to read it, so here the check is a stub that lets the
build go on. A test that needs the real check (a refusal of a
throwing page, the no-node message, the node-passed message) carries the
marker ``real_render_check``. The node page harness (``_show_me_dom.py``)
runs real node on its own and is not touched.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SHOW_ME_SCRIPTS = Path(__file__).resolve().parents[3] / "jacked" / "data" / "skills" / "show-me" / "scripts"


def _stub_render_check(page: str) -> str:
    """A line unlike the real check's, so a test that needs real node cannot pass on the stub."""
    return "render check stubbed"


@pytest.fixture(autouse=True)
def _render_check_stub(request, monkeypatch):
    """Replace build.render_check with a stub unless the test is marked real_render_check."""
    if request.node.get_closest_marker("real_render_check"):
        return
    if str(SHOW_ME_SCRIPTS) not in sys.path:
        monkeypatch.syspath_prepend(str(SHOW_ME_SCRIPTS))
    import build

    assert Path(build.__file__).resolve().parent == SHOW_ME_SCRIPTS, "another module named build is loaded"
    monkeypatch.setattr(build, "render_check", _stub_render_check)
