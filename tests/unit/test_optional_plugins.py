"""Unit tests for the optional-plugin list and the Firecrawl CLI rec."""

from unittest import mock

from jacked.cli import _OPTIONAL_PLUGINS, _recommend_external_tools

# ---------------------------------------------------------------------------
# _OPTIONAL_PLUGINS — the ids `jacked doctor` can name
# ---------------------------------------------------------------------------


class TestOptionalPluginIds:
    def test_review_plugin_is_the_real_code_review_id(self):
        # pr-review-toolkit@claude-plugins-official does not exist; the real
        # review plugin is code-review@claude-plugins-official.
        assert "code-review@claude-plugins-official" in _OPTIONAL_PLUGINS
        assert not any("pr-review-toolkit" in p for p in _OPTIONAL_PLUGINS)

    def test_firecrawl_is_not_a_listed_plugin(self):
        # We use the firecrawl CLI, not the buggy MCP plugin.
        assert not any("firecrawl" in p for p in _OPTIONAL_PLUGINS)


# ---------------------------------------------------------------------------
# _recommend_external_tools
# ---------------------------------------------------------------------------


def _doctor_output(monkeypatch, which, enabled=()):
    monkeypatch.setattr("shutil.which", which)
    monkeypatch.setattr("jacked.cli._installed_plugins", lambda: set(enabled))
    fake_console = mock.MagicMock()
    monkeypatch.setattr("jacked.cli.console", fake_console)
    _recommend_external_tools()
    return " ".join(str(c) for c in fake_console.print.call_args_list)


class TestPluginRecommendation:
    def test_doctor_lists_the_plugins_that_are_off_with_what_they_cost(self, monkeypatch):
        # Doctor is now the only place a user learns these exist (#410), so it
        # must name the ones that are off and say what superpowers adds.
        printed = _doctor_output(
            monkeypatch, lambda n: f"/usr/bin/{n}",
            enabled={"playwright@claude-plugins-official"},
        )
        assert "superpowers" in printed and "4 KB" in printed
        assert "playwright" not in printed


class TestFirecrawlRecommendation:
    def test_recommends_cli_when_firecrawl_missing(self, monkeypatch):
        # firecrawl absent, everything else present (isolate the firecrawl rec)
        printed = _doctor_output(
            monkeypatch, lambda n: None if n == "firecrawl" else f"/usr/bin/{n}"
        )
        assert "firecrawl-cli" in printed

    def test_no_recommendation_when_firecrawl_present(self, monkeypatch):
        printed = _doctor_output(monkeypatch, lambda n: f"/usr/bin/{n}")
        assert "firecrawl-cli" not in printed
