"""Node runs of the Settings feature table and the token-usage helpers.

The feature table's rows carry the hooks other code reads (data-feature-row for
the filter, data-display-name for the toggle toast); losing one left the filter
inert with every test green, because no test rendered a row. The usage helpers
decide what the Analytics page shows for real numbers and for an empty day.
"""

import json
import shutil
import subprocess

import pytest

from tests.unit.test_web_js_features_split import _STUB_JS
from tests.unit.test_web_js_swap_ui import WEB_JS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

_SCRIPTS = (
    "utils.js", "components/settings.js", "components/feature-table.js",
    "components/usage-overview.js", "components/usage-sessions.js",
)


def _run_js(tmp_path, expression_js):
    """Run ``expression_js`` with the dashboard scripts loaded; return its JSON value.

    Only this repo's own first-party JS is loaded, and injected values go through
    ``json.dumps`` so they arrive as data.
    """
    program = "\n".join(
        [_STUB_JS, *((WEB_JS / s).read_text(encoding="utf-8") for s in _SCRIPTS),
         f"process.stdout.write('<<<J>>>' + JSON.stringify(({expression_js})) + '<<<J>>>');"]
    )
    script = tmp_path / "usage_harness.js"
    script.write_text(program, encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}"
    out = proc.stdout
    start = out.index("<<<J>>>") + len("<<<J>>>")
    return json.loads(out[start:out.index("<<<J>>>", start)])


def test_feature_table_rows_keep_the_hooks_the_filter_and_toast_read(tmp_path):
    items = [
        {"name": "a", "display_name": 'Fancy "A"', "description": "d", "model": "inherit",
         "installed": True, "source_available": True},
        {"name": "b", "description": "", "installed": False, "source_available": True},
    ]
    html = _run_js(tmp_path, f"renderFeatureTable({json.dumps(items)}, 'agent', {{showModel: true}})")
    rows = html.split('class="feature-table-row')[1:]
    assert len(rows) == 2
    assert all("data-feature-row" in r and 'role="cell"' in r for r in rows)
    assert 'data-display-name="Fancy &quot;A&quot;"' in rows[0]
    assert rows[1].lstrip().startswith("disabled")
    assert 'data-category="agent"' in rows[0] and "inherit" in rows[0]
    # the toggle is named by the label the row shows, not the internal id (WCAG 2.5.3)
    assert 'aria-label="Enable Fancy &quot;A&quot;"' in rows[0]
    assert "feature-table with-model" in html
    plain = _run_js(tmp_path, f"renderFeatureTable({json.dumps(items)}, 'command')")
    assert "with-model" not in plain and "feature-table-model" not in plain


def test_usage_helpers_name_projects_and_size_counts(tmp_path):
    got = _run_js(tmp_path, "[_decodeProjectName('C--Github-claimmaker'), _decodeProjectName('-home-user-x'),"
                            " _usageTokens(1321500000), _usageTokens(412000000), _usageTokens(96000), _usageTokens(750),"
                            " _usageDuration(1401), _usageDuration(45), _usageDuration(0), _usageDuration(null)]")
    assert got == ["claimmaker", "user-x", "1.3B", "412.0M", "96K", "750", "23h 21m", "45m", "&lt;1m", "-"]


def test_an_empty_day_is_not_graded_a_failing_cache(tmp_path):
    """No usage (or a failed fetch) used to grade 0% as a red F."""
    empty, healthy = _run_js(tmp_path, "[_renderHealthBanner({}), _renderHealthBanner({total_tokens: 5, cache_hit_ratio: 0.896})]")
    assert "No usage in the last 24 hours" in empty and ">F<" not in empty and "bg-red" not in empty
    assert ">90%<" in healthy and ">A<" in healthy
