"""Unit tests for the optional-plugin list and the Firecrawl CLI rec."""

import json
from unittest import mock

from jacked.cli import _recommend_external_tools


def _doctor_output(monkeypatch, tmp_path, which, enabled_plugins=None):
    """What `_recommend_external_tools` prints, with a real settings.json."""
    monkeypatch.setenv("JACKED_HOME", str(tmp_path))
    if enabled_plugins is not None:
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": enabled_plugins}), encoding="utf-8"
        )
    monkeypatch.setattr("shutil.which", which)
    fake_console = mock.MagicMock()
    monkeypatch.setattr("jacked.cli.console", fake_console)
    _recommend_external_tools()
    return " ".join(str(c) for c in fake_console.print.call_args_list)


class TestPluginRecommendation:
    def test_doctor_lists_only_the_plugins_settings_has_no_entry_for(self, monkeypatch, tmp_path):
        # Doctor is now the only place a user learns these exist (#410). It
        # names one with no entry and says what superpowers costs; one that is
        # on, and one the user turned off, are choices already made.
        printed = _doctor_output(
            monkeypatch, tmp_path, lambda n: f"/usr/bin/{n}",
            enabled_plugins={
                "playwright@claude-plugins-official": True,
                "frontend-design@claude-plugins-official": False,
            },
        )
        assert "superpowers" in printed and "4 KB" in printed
        assert "playwright" not in printed
        assert "frontend-design" not in printed


class TestFirecrawlRecommendation:
    def test_recommends_cli_when_firecrawl_missing(self, monkeypatch, tmp_path):
        # firecrawl absent, everything else present (isolate the firecrawl rec)
        printed = _doctor_output(
            monkeypatch, tmp_path, lambda n: None if n == "firecrawl" else f"/usr/bin/{n}"
        )
        assert "firecrawl-cli" in printed

    def test_no_recommendation_when_firecrawl_present(self, monkeypatch, tmp_path):
        printed = _doctor_output(monkeypatch, tmp_path, lambda n: f"/usr/bin/{n}")
        assert "firecrawl-cli" not in printed
