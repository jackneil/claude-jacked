"""The dashboard functions that this branch grew fit the 50-line guardrail.

JACKED_GUARDRAILS.md: "Functions/methods: 30 lines average, 50 lines max."
drawAccountsView (accounts-gate.js), _usageUpdateCardDOM
(usage-card-patch.js) and jackedWS.connect (websocket.js) grew past it on
this branch. Each one is now split into parts that fit it. A top-level
function ends at the first "}" in column 0; a jackedWS method ends at the
first "    }," line.
"""

import re
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js"
MAX_LINES = 50

SPLIT = {
    "accounts-gate.js": ["drawAccountsView", "_saveAccountsViewState", "_restoreAccountsLogs",
                         "_restoreAccountsViewState"],
    "usage-card-patch.js": ["_usageUpdateCardDOM", "_mergeUsageIntoState", "_patchUsageBars",
                            "_patchPlanLabel", "_patchCacheAge"],
    "websocket.js": ["connect", "_onSocketOpen", "_onSocketMessage", "_onSocketClose"],
}


def _function_lines(text, name):
    """The line count of a top-level function or a jackedWS method, or None."""
    lines = text.split("\n")
    top = re.compile(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(")
    method = re.compile(r"    (?:async\s+)?" + re.escape(name) + r"\s*\([^)]*\)\s*\{$")
    for start, line in enumerate(lines):
        if top.match(line):
            end_mark = "}"
        elif method.match(line):
            end_mark = "    },"
        else:
            continue
        for end in range(start + 1, len(lines)):
            if lines[end] == end_mark:
                return end - start + 1
    return None


@pytest.mark.parametrize("script,name", [(s, n) for s, names in SPLIT.items() for n in names])
def test_each_split_function_fits_the_guardrail(script, name):
    count = _function_lines((JS / script).read_text(encoding="utf-8"), name)
    assert count is not None, f"{name} is not in {script}"
    assert count <= MAX_LINES, f"{script} {name} is {count} lines"


def test_the_measure_reads_both_shapes():
    text = "function a() {\n    x();\n}\nconst o = {\n    m(v) {\n        y();\n    },\n};\n"
    assert (_function_lines(text, "a"), _function_lines(text, "m"), _function_lines(text, "z")) == (3, 3, None)
