"""The /show-me build for the local target: the decide page (AC1, AC3, AC4, AC10).

The page's behavior in a browser is proven by the node page harness of a
later task; these tests read the built HTML and the templates.
"""

from __future__ import annotations

import doctest
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.skills.test_show_me_manifest import SCRIPTS, decide, sample_folder, shot

import build  # noqa: E402  (SCRIPTS is on sys.path through the import above)
import pages  # noqa: E402
from manifest import lint  # noqa: E402

TEMPLATES = SCRIPTS.parent / "templates"
RAW_HTML_SINK = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write")


def run_build(base: Path, data: dict, out: Path, *extra: str) -> tuple[int, str]:
    """Write the manifest into ``base`` and run the build CLI; return (code, stderr)."""
    path = base / "manifest.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    errors: list[str] = []
    code = build.main([str(path), str(out), *extra], err=errors.append)
    return code, "\n".join(errors)


@pytest.fixture
def base(tmp_path):
    """A manifest folder holding the sample images."""
    return sample_folder(tmp_path)


@pytest.fixture
def page(base, tmp_path):
    """The built decide page of the sample manifest."""
    code, err = run_build(base, decide(decided=["Keep the sidebar"]), tmp_path / "out")
    assert code == 0, err
    return (tmp_path / "out" / "index.html").read_text(encoding="utf-8")


def page_data(html: str) -> dict:
    """The DATA object written into the page."""
    line = next(ln for ln in html.splitlines() if ln.startswith("const DATA = "))
    return json.loads(line[len("const DATA = "):].rstrip(";"))


def test_the_doctests_pass():
    assert doctest.testmod(build).failed == 0
    assert doctest.testmod(pages).failed == 0
    assert doctest.testmod(pages).attempted >= 4


@pytest.mark.parametrize(("script", "word"), [
    ("build.py", "--image-root"), ("serve.py", "--idle-minutes"), ("wait.py", "--after"),
    ("answers.py", "check"), ("rounds.py", "set-target"),
])
def test_each_script_runs_under_isolated_python(script, word):
    """-I leaves the script's folder off sys.path; each script puts it back."""
    proc = subprocess.run([sys.executable, "-I", str(SCRIPTS / script), "--help"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert word in proc.stdout


def test_the_page_has_one_form_and_one_submit_button(page):
    assert len(re.findall(r"<form\b", page)) == 1
    buttons = re.findall(r"<button\b[^>]*>", page)
    submits = [b for b in buttons if 'type="button"' not in b]
    assert submits == ['<button type="submit" name="show-me" value="settings-plan-r1" id="send" class="primary" data-ui="send">']


def test_every_answer_field_is_in_the_html_at_load(page):
    radios = re.findall(r'<input type="radio" name="([^"]+)" id="[^"]+" value="([^"]+)"', page)
    assert radios == [("choice-auth-retry", "good"), ("choice-auth-retry", "change"),
                      ("choice-auth-retry", "unsure"), ("choice-theme", "calm"), ("choice-theme", "loud")]
    for name in ("note-auth-retry", "note-theme", "else"):
        assert re.search(rf'<textarea [^>]*name="{name}"', page), name
    assert re.search(r'<textarea name="sent-at" id="sent-at" hidden></textarea>', page)


def test_there_is_no_one_line_input_and_no_required_control(page):
    assert all('type="radio"' in tag for tag in re.findall(r"<input\b[^>]*>", page))
    assert not re.search(r"\brequired\b", page)


def test_recommend_is_a_checked_attribute(page):
    checked = re.findall(r'<input type="radio" name="([^"]+)" id="[^"]+" value="([^"]+)" checked>', page)
    assert checked == [("choice-auth-retry", "good")]


def test_script_breakouts_in_text_stay_data(base, tmp_path):
    data = decide(intro="<!--<script>alert(1)</script>")
    data["items"][0].update(body="</script><script>alert(2)</script>", why="<!--<script")
    code, err = run_build(base, data, tmp_path / "out")
    assert code == 0, err
    html = (tmp_path / "out" / "index.html").read_text(encoding="utf-8")
    assert len(re.findall(r"<script\b", html, re.I)) == 1
    assert len(re.findall(r"</script", html, re.I)) == 1
    assert "<!--" not in html.split("<script>", 1)[1]
    assert "<" not in next(ln for ln in html.splitlines() if ln.startswith("const DATA = "))
    assert page_data(html)["intro"] == "<!--<script>alert(1)</script>"


def test_images_are_copied_under_names_the_build_chooses(base, tmp_path, page):
    shots = sorted(p.name for p in (tmp_path / "out" / "shots").iterdir())
    assert shots == ["auth-retry-1.png", "theme-loud.png"]
    items = page_data(page)["items"]
    assert items[0]["pics"] == ["shots/auth-retry-1.png"]
    assert items[1]["pics"] == ["shots/theme-loud.png"] and items[1]["options"][1]["pic"] == 0
    assert "retry.png" not in page and str(base) not in page


def test_bodies_become_blocks_and_only_web_sources_are_links(page, base, tmp_path):
    first = page_data(page)["items"][0]
    assert first["body"] == [{"p": [["Why now:", True], [" it fails", False]]}, {"ul": [[["one", False]]]}]
    assert first["sourceHref"] == "https://example.com/doc"
    data = decide()
    data["items"][0]["source"] = "javascript:alert(1)"
    assert run_build(base, data, tmp_path / "out2")[0] == 0
    item = page_data((tmp_path / "out2" / "index.html").read_text(encoding="utf-8"))["items"][0]
    assert item["source"] == "javascript:alert(1)" and item["sourceHref"] is None


def test_a_refusal_names_the_field_and_writes_nothing(base, tmp_path):
    data = decide()
    del data["private"]
    code, err = run_build(base, data, tmp_path / "out")
    assert code == 2 and "private" in err
    assert not (tmp_path / "out").exists()


def test_the_out_dir_must_be_new_or_empty(base, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    assert run_build(base, decide(), out)[0] == 0
    code, err = run_build(base, decide(), out)
    assert code == 2 and "empty" in err


@pytest.mark.parametrize("made_first", [True, False])
def test_a_failed_write_cleans_up_so_the_next_build_can_use_the_folder(base, tmp_path, monkeypatch, made_first):
    """A full disk mid-write left a half-filled OUT_DIR (and a traceback) that every later build refused."""
    out = tmp_path / "out"
    if made_first:
        out.mkdir()
    real = build._write_json

    def full_disk(path, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(build, "_write_json", full_disk)
    code, err = run_build(base, decide(), out)
    assert code == 2 and "could not write the page" in err
    assert (out.exists() and not any(out.iterdir())) if made_first else not out.exists()
    monkeypatch.setattr(build, "_write_json", real)
    assert run_build(base, decide(), out)[0] == 0


def test_a_lone_surrogate_in_the_manifest_is_refused_not_a_traceback(base, tmp_path):
    """JSON "\\ud800" in a body made the UTF-8 page write raise UnicodeEncodeError mid-build."""
    data = decide()
    data["items"][0]["body"] = "fine \ud800 text"
    code, err = run_build(base, data, tmp_path / "out")
    assert code == 2 and "items[0].body" in err and "surrogate" in err
    assert not (tmp_path / "out").exists()


def test_a_banned_word_in_a_label_refuses_the_build(base, tmp_path):
    data = decide(title="Pick a card")
    code, err = run_build(base, data, tmp_path / "out")
    assert code == 2 and "Pick a card" in err
    assert run_build(base, decide(title="Pick a card", allowWords=["card"]), tmp_path / "out2")[0] == 0


def test_the_agent_name_is_a_build_value(base, tmp_path, page):
    assert page_data(page)["ui"]["send"] == "Send to Claude"
    assert run_build(base, decide(), tmp_path / "codex", "--agent", "Codex")[0] == 0
    html = (tmp_path / "codex" / "index.html").read_text(encoding="utf-8")
    assert page_data(html)["ui"]["sent"] == "Sent. Codex has them."
    assert run_build(base, decide(), tmp_path / "bad", "--agent", "<b>x</b>")[0] == 2


def test_an_image_root_reaches_outside_the_manifest_folder(base, tmp_path):
    outside = shot(tmp_path / "captures", "wide.png")
    data = decide()
    data["items"][0]["images"] = [str(outside)]
    assert run_build(base, data, tmp_path / "out")[0] == 2
    assert run_build(base, data, tmp_path / "out", "--image-root", str(tmp_path / "captures"))[0] == 0


def test_the_page_is_marked_local(page):
    assert re.search(r'<html lang="en" data-home="local">', page)


def test_a_source_link_opens_in_a_new_tab_only_from_the_checked_href():
    """The build sets sourceHref only for http(s); the page links nothing else."""
    script = (TEMPLATES / "decide.html").read_text(encoding="utf-8")
    link = re.search(r"if \(item\.sourceHref\) \{(.*?)\}", script, re.S).group(1)
    assert "link.href = item.sourceHref;" in link and 'link.target = "_blank";' in link
    assert script.count(".href =") == 1


def test_no_template_has_a_raw_html_sink():
    found = [p.name for p in TEMPLATES.iterdir() if RAW_HTML_SINK.search(p.read_text(encoding="utf-8"))]
    assert found == []


def ui_strings() -> dict:
    """The UI object of bridge.js, read straight from the file."""
    text = (TEMPLATES / "bridge.js").read_text(encoding="utf-8")
    match = re.search(r"/\*UI\*/(\{.*?\})/\*END-UI\*/", text, re.S)
    assert match, "bridge.js must hold one UI object between /*UI*/ and /*END-UI*/"
    return json.loads(match.group(1))


def test_every_ui_string_passes_the_lint():
    strings = ui_strings()
    assert {"send", "sent"} <= set(strings)
    assert lint(strings.values()) == []
    assert strings["send"] == "Send to {agent}" and strings["sent"] == "Sent. {agent} has them."


def test_the_templates_hold_no_wording_of_their_own():
    html = (TEMPLATES / "decide.html").read_text(encoding="utf-8")
    markup = re.sub(r"<script>.*?</script>|<style>.*?</style>|<[^>]+>", "", html, flags=re.S)
    assert re.sub(r"@@[A-Z]+@@|\s", "", markup) == ""


def test_the_local_send_contract_is_in_the_bridge():
    """Static reads; the node page harness proves the behavior."""
    js = (TEMPLATES / "bridge.js").read_text(encoding="utf-8")
    local = re.search(r"/\*LOCAL-SEND\*/(.*?)/\*END-LOCAL-SEND\*/", js, re.S).group(1)
    assert '"X-Show-Me-Token"' in local and '"application/json"' in local
    assert 'meta[name="show-me-token"]' in local and "res.status === 200" in local
    assert "fetch(" not in js.replace(local, "")
    assert "RESEND_MS = 5000" in js and "toISOString()" in js
    assert not re.search(r"\.disabled\s*=\s*true", js)
