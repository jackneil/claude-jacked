"""The node harnesses of the dashboard tests share one core.

tests/_node_page_harness.py holds the fake clock, the fake WebSocket and the
error list. A second copy of them drifts: a promise chain that settles under
one copy and not under another makes a test pass for the wrong reason.
"""

import re
import shutil
from pathlib import Path

import pytest

from tests._node_page_harness import node_program, run_node

TESTS = Path(__file__).resolve().parents[1]
CORE = TESTS / "_node_page_harness.py"

# The definitions that only the shared core may hold.
_CORE_DEFINITIONS = {
    "FakeWebSocket": re.compile(r"class\s+FakeWebSocket\b"),
    "advance": re.compile(r"async\s+function\s+advance\s*\("),
    # The timer table of the fake clock. A no-op setTimeout stub is not a clock.
    "fake clock": re.compile(r"const\s+timers\s*=\s*new\s+Map\(\)"),
}


def test_only_the_shared_core_defines_the_clock_and_the_socket():
    copies = []
    for path in sorted(TESTS.rglob("*.py")):
        if path == CORE or path == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8")
        copies += [f"{path.relative_to(TESTS)}: {name}" for name, pat in _CORE_DEFINITIONS.items() if pat.search(text)]
    assert not copies, "use tests/_node_page_harness.py, not a copy: " + ", ".join(copies)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_advance_settles_a_deep_promise_chain_and_runs_an_interval(tmp_path):
    result = run_node(tmp_path, node_program("", r"""
let depth = 0;
let step = Promise.resolve();
for (let i = 0; i < 10; i++) step = step.then(() => new Promise((r) => realSetImmediate(r))).then(() => { depth++; });
let ticks = 0;
const id = setInterval(() => { ticks++; }, 1000);
await advance(3500);
clearInterval(id);
out({ depth, ticks, now: Date.now() });
"""), "core.js")
    assert result == {"depth": 10, "ticks": 3, "now": 3500}
