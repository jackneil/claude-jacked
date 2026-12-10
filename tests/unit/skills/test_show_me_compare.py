"""The /show-me compare page (AC2, AC4): what the build writes into it.

The page's behavior is proven by the node page harness (test_show_me_page.py);
these tests read the built HTML and the templates.
"""

from __future__ import annotations

import re

import pytest

from tests.unit.skills.test_show_me_build import TEMPLATES, page_data, run_build
from tests.unit.skills.test_show_me_manifest import compare, sample_folder

VIEWPORT_UNIT = re.compile(r"\d\s*(?:vh|svh|dvh|lvh)\b")
FULL_HEIGHT = re.compile(r"(?:^|[\s,}])(?:html|body)\b[^{]*\{[^}]*\bheight\s*:\s*100%", re.S)


@pytest.fixture
def base(tmp_path):
    return sample_folder(tmp_path)


def built(base, tmp_path, data, name="out") -> str:
    code, err = run_build(base, data, tmp_path / name)
    assert code == 0, err
    return (tmp_path / name / "index.html").read_text(encoding="utf-8")


@pytest.fixture
def page(base, tmp_path):
    return built(base, tmp_path, compare(decided=["Keep the sidebar"]))


def one_after() -> dict:
    data = compare()
    data["screens"][0]["afters"] = data["screens"][0]["afters"][:1]
    return data


def test_screens_afters_and_flags_are_data_with_the_first_after_first(page, tmp_path):
    screen = page_data(page)["screens"][0]
    assert [a["key"] for a in screen["afters"]] == ["a", "b"]
    assert screen["before"] == "shots/settings-before.png"
    assert [a["src"] for a in screen["afters"]] == ["shots/settings-a.png", "shots/settings-b.png"]
    assert screen["flags"] == ["Invented a Billing tab"] and screen["label"] == "Settings"
    assert screen["afters"][0]["hint"] == "same layout"
    shots = sorted(p.name for p in (tmp_path / "out" / "shots").iterdir())
    assert shots == ["settings-a.png", "settings-b.png", "settings-before.png"]


def test_the_compare_page_has_every_answer_field_and_one_submit(page):
    choices = re.findall(r'<input type="radio" name="choice-settings" id="[^"]+" value="([^"]+)"', page)
    assert choices == ["ship", "ship-fix", "keep", "unsure"]
    picks = re.findall(r'<input type="radio" name="pick-settings" id="[^"]+" value="([^"]+)"', page)
    assert picks == ["a", "b"]
    for name in ("note-settings", "pins-settings", "else", "sent-at"):
        assert re.search(rf'<textarea [^>]*name="{name}"', page), name
    buttons = re.findall(r"<button\b[^>]*>", page)
    submits = [b for b in buttons if 'type="button"' not in b]
    assert submits == ['<button type="submit" name="show-me" value="redesign-r1" id="send" class="primary" data-ui="send">']
    assert len(re.findall(r'<button type="button" class="send-here"', page)) == 1


def test_a_pick_group_exists_only_with_two_or_more_afters(base, tmp_path):
    html = built(base, tmp_path, one_after())
    assert 'name="pick-' not in html
    assert len(re.findall(r'name="choice-settings"', html)) == 4


def test_no_control_in_either_shape_is_required(page, base, tmp_path):
    from tests.unit.skills.test_show_me_manifest import decide

    for html in (page, built(base, tmp_path, decide(), "decide")):
        assert not re.search(r"\brequired\b", html)
        assert all('type="radio"' in tag for tag in re.findall(r"<input\b[^>]*>", html))


def test_the_compare_page_is_marked_local_and_has_one_script(page):
    assert re.search(r'<html lang="en" data-home="local">', page)
    assert len(re.findall(r"<script\b", page)) == 1


def test_the_narrow_width_block_exists():
    css = (TEMPLATES / "compare.html").read_text(encoding="utf-8")
    assert "@media (max-width: 699px)" in css
    assert re.search(r"@media \(max-width: 699px\)[^@]*\.work\s*\{[^}]*grid-template-columns:\s*1fr", css)


@pytest.mark.parametrize("name", ["compare.html", "decide.html", "common.css", "compare.js", "bridge.js"])
def test_no_template_uses_a_viewport_height_or_a_full_height_root(name):
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    assert not VIEWPORT_UNIT.search(text)
    assert not FULL_HEIGHT.search(text)
    assert "touch-action: none" not in text


def test_the_height_checks_can_fail():
    assert VIEWPORT_UNIT.search("body { height: 100dvh; }")
    assert FULL_HEIGHT.search("html, body { margin: 0; height: 100%; }")
    assert not FULL_HEIGHT.search(".pane { height: 100%; }")


@pytest.mark.parametrize("name", ["compare.html", "compare.js", "bridge.js", "decide.html"])
def test_no_template_keeps_its_own_storage(name):
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    assert not re.search(r"localStorage|sessionStorage|document\.cookie|indexedDB", text)


def test_the_compare_template_holds_no_wording_of_its_own():
    html = (TEMPLATES / "compare.html").read_text(encoding="utf-8")
    markup = re.sub(r"<script>.*?</script>|<style>.*?</style>|<[^>]+>", "", html, flags=re.S)
    assert re.sub(r"@@[A-Z]+@@|\s", "", markup) == ""


def test_the_compare_script_draws_no_wording_of_its_own():
    """Every string the script puts on the page comes from UI or DATA."""
    js = (TEMPLATES / "compare.js").read_text(encoding="utf-8")
    drawn = re.findall(r"el\(\s*\"[a-z0-9]+\"\s*,\s*[^,()]+,\s*\"([^\"]+)\"", js)
    assert drawn == []
    assert not re.search(r"textContent\s*=\s*[\"'`][A-Za-z]", js)


def test_wheel_zoom_waits_for_a_zoomed_image_or_ctrl():
    js = (TEMPLATES / "compare.js").read_text(encoding="utf-8")
    wheel = re.search(r'addEventListener\("wheel", \(event\) => \{(.*?)\n    \}', js, re.S).group(1)
    assert "event.ctrlKey" in wheel and "z > 1" in wheel
    assert wheel.index("return") < wheel.index("preventDefault")


def test_each_screen_send_presses_the_one_submit_button():
    js = (TEMPLATES / "compare.js").read_text(encoding="utf-8")
    bridge = (TEMPLATES / "bridge.js").read_text(encoding="utf-8")
    assert "Bridge.submit()" in js
    assert "form.requestSubmit(send)" in bridge


def test_the_gate_on_ship_it_is_script_only():
    """Ship it waits for a pick by script; no control gets disabled or required."""
    js = (TEMPLATES / "compare.js").read_text(encoding="utf-8")
    assert 'NEEDS_PICK = ["ship", "ship-fix"]' in js
    assert "aria-disabled" in js
    assert not re.search(r"\.disabled\s*=|setAttribute\(\"disabled\"|required", js)
