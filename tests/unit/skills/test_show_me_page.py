"""The built pages' behavior in node (AC2, AC4, AC5 page side), for each shape.

Each test builds a real page with build.py and runs its one inline script
over a small DOM (tests/unit/skills/_show_me_dom.py).
"""

from __future__ import annotations

import shutil

import pytest

from tests.unit.skills._show_me_dom import run_page
from tests.unit.skills.test_show_me_build import run_build
from tests.unit.skills.test_show_me_manifest import compare, decide, sample_folder

import serve  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

# What each shape's first question is called, and a choice that is not preselected.
SHAPES = {
    "decide": {"make": decide, "choice": "choice-theme", "value": "calm", "note": "note-auth-retry"},
    "compare": {"make": compare, "choice": "choice-settings", "value": "keep", "note": "note-settings"},
}


@pytest.fixture(params=sorted(SHAPES))
def shape(request):
    return request.param


def page(tmp_path, shape: str, target: str = "local", **top) -> str:
    base = sample_folder(tmp_path / "src")
    out = tmp_path / f"{shape}-{target}"
    code, err = run_build(base, SHAPES[shape]["make"](**top), out, "--target", target)
    assert code == 0, err
    return (out / "index.html").read_text(encoding="utf-8")


def snippet(shape: str, body: str) -> str:
    spec = SHAPES[shape]
    return (f'const CHOICE = "{spec["choice"]}"; const VALUE = "{spec["value"]}"; const NOTE = "{spec["note"]}";\n'
            + body)


def test_passerjack_writes_nothing_before_ready(tmp_path, shape):
    result = run_page(tmp_path, page(tmp_path, shape, "passerjack"), snippet(shape, """
        const before = byName(CHOICE).map((r) => r.checked);
        labelFor(CHOICE + "-" + VALUE).click();
        byName(CHOICE).find((r) => r.value === VALUE).click();
        $("#send").click();
        for (const b of $$("button.send-here")) b.click();
        out({ inputs, changed: byName(CHOICE).map((r) => r.checked).join() !== before.join(),
              sentAt: byName("sent-at")[0].value, state: state(), sendDisabled: $("#send").disabled,
              submits, status: status() });
    """))
    assert result == {"inputs": [], "changed": False, "sentAt": "", "state": None, "sendDisabled": True,
                      "submits": [], "status": "Opening the page..."}


def test_saved_values_fill_the_page_after_ready(tmp_path, shape):
    result = run_page(tmp_path, page(tmp_path, shape, "passerjack"), snippet(shape, """
        byName(CHOICE).find((r) => r.value === VALUE).checked = true;
        byName(NOTE)[0].value = "saved note";
        if (byName("pins-settings").length) byName("pins-settings")[0].value = "1 [today] 41%,18%: old menu";
        fire("passerjack:ready", { saves: true });
        const pins = $$(".pin-list li").map((li) => li.textContent);
        out({ state: state(), choice: checkedOf(CHOICE), note: byName(NOTE)[0].value, pins,
              sendDisabled: $("#send").disabled, inputs });
    """))
    assert result["state"] == "ready" and result["sendDisabled"] is False and result["inputs"] == []
    assert result["choice"] == SHAPES[shape]["value"] and result["note"] == "saved note"
    if shape == "compare":
        assert result["pins"] == ["1old menuToday×"]


def test_a_click_writes_its_field_and_dispatches_input(tmp_path, shape):
    result = run_page(tmp_path, page(tmp_path, shape, "passerjack"), snippet(shape, """
        fire("passerjack:ready", { saves: true });
        labelFor(CHOICE + "-" + VALUE).click();
        out({ choice: checkedOf(CHOICE), inputs });
    """))
    assert result["choice"] == SHAPES[shape]["value"]
    assert SHAPES[shape]["choice"] in result["inputs"]


def test_submit_stamps_sent_at_and_never_claims_delivery(tmp_path, shape):
    result = run_page(tmp_path, page(tmp_path, shape, "passerjack"), snippet(shape, """
        fire("passerjack:ready", { saves: true });
        $("#send").click();
        out({ sentAt: byName("sent-at")[0].value, inputs, submits, status: status() });
    """))
    assert result["sentAt"].endswith("Z") and "sent-at" in result["inputs"]
    assert result["submits"] == ["send"]
    assert result["status"] == "PasserJack's bar above this page shows where your answers went."


def test_submit_announces_an_untouched_preselected_radio(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "decide", "passerjack"), """
        fire("passerjack:ready", { saves: true });
        $("#send").click();
        out({ inputs, preset: checkedOf("choice-auth-retry") });
    """)
    assert result["preset"] == "good" and "choice-auth-retry" in result["inputs"]


def test_exactly_one_button_submits_and_each_screen_send_uses_it(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare", "passerjack"), """
        fire("passerjack:ready", { saves: true });
        const submitters = $$("button").filter((b) => b.type === "submit").map((b) => b.id);
        for (const b of $$("button.send-here")) b.click();
        out({ submitters, submits, sentAt: byName("sent-at")[0].value !== "" });
    """)
    assert result == {"submitters": ["send"], "submits": ["send"], "sentAt": True}


def test_a_passerjack_page_opened_top_level_is_read_only(tmp_path, shape):
    result = run_page(tmp_path, page(tmp_path, shape, "passerjack"), snippet(shape, """
        labelFor(CHOICE + "-" + VALUE).click();
        $("#send").click();
        out({ state: state(), status: status(), choice: checkedOf(CHOICE), inputs, submits,
              readOnly: $$("textarea").every((t) => t.readOnly), sendDisabled: $("#send").disabled,
              drawn: $("#page-title").textContent });
    """), top=True)
    assert result["state"] == "readonly" and result["status"].startswith("This copy is for reading only")
    assert result["choice"] != SHAPES[shape]["value"] and result["inputs"] == [] and result["submits"] == []
    assert result["readOnly"] and result["sendDisabled"] and result["drawn"]


def test_too_large_names_the_box(tmp_path, shape):
    result = run_page(tmp_path, page(tmp_path, shape, "passerjack"), snippet(shape, """
        fire("passerjack:ready", { saves: true });
        fire("passerjack:too-large", { name: NOTE, bytes: 20000, maxBytes: 16384 });
        out({ status: status() });
    """))
    words = {"decide": "1. Retry failed sign-ins: Your note", "compare": "Settings: Notes on this screen"}[shape]
    assert words in result["status"] and "too long" in result["status"]


def test_another_devices_change_is_drawn(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare", "passerjack"), """
        fire("passerjack:ready", { saves: true });
        const pins = byName("pins-settings")[0];
        pins.value = "1 [a] 5%,6%: from the phone";
        pins.dispatchEvent(new Event("input", { bubbles: true }));
        out({ pins: $$(".pin-list li").map((li) => li.textContent) });
    """)
    assert result["pins"] == ["1from the phoneProposed, Direction A×"]


def test_ship_it_waits_for_a_pick(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare"), """
        labelFor("choice-settings-ship").click();
        const blocked = checkedOf("choice-settings");
        const hint = !$("#screen-settings .hint").hidden;
        labelFor("pick-settings-b").click();
        labelFor("choice-settings-ship").click();
        out({ blocked, hint, after: checkedOf("choice-settings"), pick: checkedOf("pick-settings"),
              shown: $("#after-hint").textContent, disabled: $$("input").some((i) => i.disabled) });
    """)
    assert result == {"blocked": "", "hint": True, "after": "ship", "pick": "b", "shown": "Direction B",
                      "disabled": False}


def test_the_first_after_is_shown_first(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare"), """
        out({ src: $("#surface-after img").src, today: $("#surface-today img").src,
              hidden: $$("fieldset.screen").map((f) => f.hidden) });
    """)
    assert result == {"src": "shots/settings-a.png", "today": "shots/settings-before.png", "hidden": [False]}


def test_a_click_pins_a_note_on_one_line_with_its_image(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare"), """
        for (const side of ["today", "after"]) {
            const surface = $("#surface-" + side);
            surface._w = 400; surface._h = 300;
            const img = surface.querySelector("img");
            img.naturalWidth = 800; img.naturalHeight = 600;
            img.dispatchEvent(new Event("load"));
        }
        const surface = $("#surface-after");
        const at = { clientX: 200, clientY: 150, pageX: 200, pageY: 150, pointerType: "mouse", button: 0 };
        surface.dispatchEvent(new MouseEvent("pointerdown", at));
        surface.dispatchEvent(new MouseEvent("pointerup", at));
        await advance(300);
        const where = $("#pop-where").textContent;
        $("#pop-box textarea").value = "header\\r\\nactions  look odd";
        $("#pop-save").click();
        out({ where, pins: byName("pins-settings")[0].value, marks: $$("#surface-after .pin").length,
              popHidden: $("#pop").hidden, height: $("#surface-after").style.height });
    """)
    assert result["where"] == "Note 1 on Proposed, Direction A"
    assert result["pins"] == "1 [a] 50%,50%: header actions  look odd"
    assert result["marks"] == 1 and result["popHidden"] is True and result["height"] == "300px"


def test_a_tap_on_a_phone_pins_only_with_the_toggle(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare"), """
        const surface = $("#surface-today");
        surface._w = 400; surface._h = 300;
        const img = surface.querySelector("img");
        img.naturalWidth = 400; img.naturalHeight = 300;
        img.dispatchEvent(new Event("load"));
        const tap = { clientX: 10, clientY: 10, pageX: 10, pageY: 10, pointerType: "touch", button: 0 };
        surface.dispatchEvent(new MouseEvent("pointerdown", tap));
        surface.dispatchEvent(new MouseEvent("pointerup", tap));
        await advance(300);
        const first = $("#pop").hidden;
        $("#pin-mode").click();
        surface.dispatchEvent(new MouseEvent("pointerdown", tap));
        surface.dispatchEvent(new MouseEvent("pointerup", tap));
        await advance(300);
        out({ first, second: $("#pop").hidden, toggle: $("#pin-mode").getAttribute("aria-pressed") });
    """, narrow=True)
    assert result == {"first": True, "second": False, "toggle": "true"}


def test_the_wheel_zooms_only_a_zoomed_image_or_with_ctrl(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "compare"), """
        for (const side of ["after", "today"]) {
            const box = $("#surface-" + side);
            box._w = 400; box._h = 300;
            const img = box.querySelector("img");
            img.naturalWidth = 400; img.naturalHeight = 300;
            img.dispatchEvent(new Event("load"));
        }
        const surface = $("#surface-today");
        const plain = surface.dispatchEvent(new MouseEvent("wheel", { cancelable: true, deltaY: -100, clientX: 5, clientY: 5 }));
        const ctrl = surface.dispatchEvent(new MouseEvent("wheel", { cancelable: true, deltaY: -100, ctrlKey: true, clientX: 5, clientY: 5 }));
        const zoomed = surface.dispatchEvent(new MouseEvent("wheel", { cancelable: true, deltaY: 50, clientX: 5, clientY: 5 }));
        out({ plain, ctrl, zoomed, level: $("#zoom-level").textContent !== "100%" });
    """)
    assert result == {"plain": True, "ctrl": False, "zoomed": False, "level": True}


def test_local_send_carries_the_token_header(tmp_path, shape):
    html = serve.inject(page(tmp_path, shape), "tok-123", None)
    result = run_page(tmp_path, html, """
        $("#send").click();
        await flush();
        const again = fetches.length;
        $("#send").click();
        await flush();
        const guarded = fetches.length;
        skip(5001);
        $("#send").click();
        await flush();
        out({ first: fetches[0], again, guarded, total: fetches.length, status: status() });
    """)
    first = result["first"]
    assert first["url"] == "send" and first["method"] == "POST"
    assert first["headers"] == {"Content-Type": "application/json", "X-Show-Me-Token": "tok-123"}
    assert first["body"]["fields"]["sent-at"].endswith("Z") and first["body"]["round"] == 1
    assert (result["again"], result["guarded"], result["total"]) == (1, 1, 2)
    assert result["status"].startswith("Sent. Claude has them.")


def test_a_local_page_without_a_token_posts_nothing(tmp_path):
    result = run_page(tmp_path, page(tmp_path, "decide"), """
        $("#send").click();
        await flush();
        $("#send").click();
        await flush();
        out({ fetches: fetches.length, status: status() });
    """)
    assert result["fetches"] == 0 and result["status"].startswith("This copy of the page is not connected")


def test_a_failed_local_send_can_be_sent_again_at_once(tmp_path):
    html = serve.inject(page(tmp_path, "decide"), "tok", None)
    result = run_page(tmp_path, html, """
        $("#send").click();
        await flush();
        $("#send").click();
        await flush();
        out({ fetches: fetches.length, status: status() });
    """, fetch_status=403)
    assert result["fetches"] == 2 and result["status"].startswith("Not sent")


def test_the_local_page_applies_the_saved_answers_island(tmp_path, shape):
    spec = SHAPES[shape]
    saved = {"fields": {spec["choice"]: spec["value"], spec["note"]: "</script><script>bad()</script>",
                        "else": "</textarea>still text", "__proto__": "x"}}
    html = serve.inject(page(tmp_path, shape), "tok", saved)
    result = run_page(tmp_path, html, snippet(shape, """
        out({ choice: checkedOf(CHOICE), note: byName(NOTE)[0].value, other: byName("else")[0].value, inputs,
              scripts: $$("script").length });
    """))
    assert result == {"choice": spec["value"], "note": "</script><script>bad()</script>",
                      "other": "</textarea>still text", "inputs": [], "scripts": 2}
