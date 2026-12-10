"""The PasserJack build (AC6, AC4 passerjack mode) and the render check (AC11)."""

from __future__ import annotations

import doctest
import json
import os
import re
import subprocess

import pytest

from tests.unit.skills.test_show_me_build import SCRIPTS, TEMPLATES, page_data, run_build
from tests.unit.skills.test_show_me_manifest import compare, decide, sample_folder, shot

import binpath  # noqa: E402
import build  # noqa: E402
import bundle  # noqa: E402
from manifest import IMAGE_KINDS  # noqa: E402

NODE = binpath.find_on_path(bundle.NODE, os.environ.get("PATH", ""), executable=True)
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")


@pytest.fixture
def base(tmp_path):
    return sample_folder(tmp_path)


def pj_build(base, tmp_path, data, name="out"):
    code, err = run_build(base, data, tmp_path / name, "--target", "passerjack")
    return code, err, tmp_path / name


@pytest.mark.parametrize("shape", [decide, compare])
def test_a_passerjack_page_is_a_form_with_no_local_send(base, tmp_path, shape):
    code, err, out = pj_build(base, tmp_path, shape())
    assert code == 0, err
    html = (out / "index.html").read_text(encoding="utf-8")
    assert '<meta name="passerjack-form" content="yes">' in html
    assert re.search(r'<html lang="en" data-home="passerjack">', html)
    assert not re.search(r"\bfetch\b|localStorage|sessionStorage|function sendLocal", html)
    assert "LOCAL-SEND" not in html and "X-Show-Me-Token" not in html
    submit = re.findall(r'<button type="submit"[^>]*>', html)
    assert len(submit) == 1 and submit[0].endswith(" disabled>")
    assert len(re.findall(r"<[a-z]+\b[^>]*\sdisabled[\s>]", html.split("<script>")[0])) == 1


def test_a_local_page_has_no_passerjack_meta_and_an_enabled_send(base, tmp_path):
    assert run_build(base, decide(), tmp_path / "out")[0] == 0
    html = (tmp_path / "out" / "index.html").read_text(encoding="utf-8")
    assert "passerjack-form" not in html and " disabled>" not in html


def test_passerjack_refuses_a_private_manifest(base, tmp_path):
    code, err, out = pj_build(base, tmp_path, decide(private=True))
    assert code == 2 and "private" in err
    assert not out.exists()


def test_passerjack_refuses_a_page_over_95_kb(base, tmp_path):
    data = decide()
    data["items"][0]["body"] = "x" * (96 * 1024)
    code, err, out = pj_build(base, tmp_path, data)
    assert code == 2 and "95 KB" in err
    assert not out.exists() or not any(out.iterdir())
    assert run_build(base, data, tmp_path / "local")[0] == 0


def test_publish_json_lists_only_out_dir_files_with_their_types(base, tmp_path):
    shot(base, "r/c.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 40)
    data = compare(title="Redesign")
    data["screens"][0]["afters"].append({"key": "c", "label": "Direction C", "src": "r/c.jpg"})
    code, err, out = pj_build(base, tmp_path, data)
    assert code == 0, err
    publish = json.loads((out / "publish.json").read_text(encoding="utf-8"))
    assert publish["title"] == "Redesign, round 1"
    assert publish["body"]
    parts = publish["parts"]
    assert [p["partName"] for p in parts] == ["index.html", "shots/settings-before.png", "shots/settings-a.png",
                                              "shots/settings-b.png", "shots/settings-c.jpg"]
    assert [p["contentType"] for p in parts] == ["text/html", "image/png", "image/png", "image/png", "image/jpeg"]
    for part in parts:
        assert part["sizeBytes"] == (out / part["partName"]).stat().st_size
        assert (out / part["partName"]).resolve().is_relative_to(out.resolve())
    assert set(publish) == {"title", "body", "parts"}


def test_publish_json_never_lists_the_record_files(base, tmp_path):
    code, err, out = pj_build(base, tmp_path, decide())
    names = [p["partName"] for p in json.loads((out / "publish.json").read_text(encoding="utf-8"))["parts"]]
    assert not {"page.json", "publish.json", "answers.json", "server.json"} & set(names)
    assert json.loads((out / "page.json").read_text(encoding="utf-8"))["home"] == "passerjack"


def test_the_bundle_and_binpath_doctests_pass():
    """bundle's doctests (drop_local_send, check_size) were never run by any test."""
    for module in (bundle, binpath):
        result = doctest.testmod(module)
        assert result.failed == 0 and result.attempted > 0, module.__name__


def test_every_image_kind_the_manifest_accepts_has_an_upload_type():
    """A second hand-kept extension list let an accepted image fail publish_record with a KeyError."""
    assert {ext: bundle.PART_TYPES[ext] for ext in IMAGE_KINDS} == {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


@pytest.mark.real_render_check
def test_the_render_check_never_runs_a_node_from_the_current_folder(tmp_path, monkeypatch):
    """shutil.which searches the current folder first on Windows, so a node planted in a repo ran at build time."""
    planted = tmp_path / bundle.NODE
    planted.write_text("planted", encoding="utf-8")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path), ".", "relative"]))
    assert bundle.render_check("<p>x</p>") == "render check skipped: node is not on PATH"


def test_more_than_64_parts_is_refused(base, tmp_path):
    data = decide()
    data["items"][0]["images"] = ["shots/retry.png"] * 64
    code, err, out = pj_build(base, tmp_path, data)
    assert code == 2 and "64" in err


def test_the_publish_body_is_plain_text(base, tmp_path):
    code, err, out = pj_build(base, tmp_path, decide(intro="Pick what ships."))
    body = json.loads((out / "publish.json").read_text(encoding="utf-8"))["body"]
    assert "Pick what ships." in body and "<" not in body and "**" not in body


def test_every_ui_string_passes_the_lint_with_any_agent_name(base, tmp_path):
    from manifest import lint

    for agent in ("Claude", "Codex"):
        ui = build.read_ui((TEMPLATES / "bridge.js").read_text(encoding="utf-8"), agent)
        assert lint(ui.values()) == [], agent


# --- render check ------------------------------------------------------------

def render(path) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, str(SCRIPTS / "render_check.js"), str(path)], capture_output=True, text=True, timeout=60)


@needs_node
@pytest.mark.parametrize("body", [
    "throw new Error('boom');",
    "const x = ;",
    "require('fs');",
    "process.exit(0);",
    "document.getElementById('x').textContent = undefinedName;",
    "document.addEventListener('DOMContentLoaded', () => { throw new Error('late'); });",
])
def test_the_render_check_fails_a_page_whose_script_throws(tmp_path, body):
    page = tmp_path / "bad.html"
    page.write_text(f"<html><body><script>{body}</script></body></html>", encoding="utf-8")
    proc = render(page)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert proc.stderr.strip()


@needs_node
@pytest.mark.parametrize("end", ["</script foo>", "</script\t\n bar>", "</SCRIPT/>"])
def test_the_render_check_reads_every_end_tag_the_browser_reads(tmp_path, end):
    """Defect: the check matched only "</script\\s*>", so a script closed as "</script foo>"
    was never run and its throw passed (CodeQL js/bad-tag-filter)."""
    page = tmp_path / "end.html"
    page.write_text(f"<html><body><script>throw new Error('boom');{end}</body></html>", encoding="utf-8")
    assert render(page).returncode == 1


@needs_node
def test_the_render_check_stops_a_script_that_never_ends(tmp_path):
    page = tmp_path / "loop.html"
    page.write_text("<script>for (;;) {}</script>", encoding="utf-8")
    proc = render(page)
    assert proc.returncode == 1 and "timed out" in proc.stderr.lower()


@needs_node
def test_the_render_check_skips_json_islands_and_passes_a_built_page(base, tmp_path):
    for shape in (decide, compare):
        out = tmp_path / shape.__name__
        assert run_build(base, shape(), out)[0] == 0
        page = out / "index.html"
        text = page.read_text(encoding="utf-8").replace(
            "</head>", '<script type="application/json" id="show-me-answers">{not js</script></head>')
        page.write_text(text, encoding="utf-8")
        proc = render(page)
        assert proc.returncode == 0, proc.stderr


@needs_node
@pytest.mark.real_render_check
def test_a_build_whose_page_throws_is_refused_and_writes_nothing(base, tmp_path, monkeypatch):
    real = build._template

    def broken(name):
        text = real(name)
        return text + "\nthrow new Error('broken template');\n" if name == "compare.js" else text

    monkeypatch.setattr(build, "_template", broken)
    code, err = run_build(base, compare(), tmp_path / "out")
    assert code == 2 and "broken template" in err
    assert not (tmp_path / "out").exists()


@pytest.mark.real_render_check
def test_without_node_the_build_says_the_check_was_skipped(base, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", "")
    assert run_build(base, decide(), tmp_path / "out")[0] == 0
    assert "render check skipped" in capsys.readouterr().out


@needs_node
@pytest.mark.real_render_check
def test_with_node_the_build_says_the_check_passed(base, tmp_path, capsys):
    assert run_build(base, decide(), tmp_path / "out")[0] == 0
    assert "render check passed" in capsys.readouterr().out


def test_the_passerjack_data_is_the_same_as_the_local_data(base, tmp_path):
    assert run_build(base, compare(), tmp_path / "local")[0] == 0
    code, err, out = pj_build(base, tmp_path, compare())
    local = page_data((tmp_path / "local" / "index.html").read_text(encoding="utf-8"))
    assert page_data((out / "index.html").read_text(encoding="utf-8")) == local
