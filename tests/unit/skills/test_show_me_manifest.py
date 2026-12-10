"""The /show-me manifest rules (AC1) and the plain-word lint (AC10).

``manifest.py`` is the frozen API that /reimagine imports too, so each refusal
here names the field the person has to fix.
"""

from __future__ import annotations

import doctest
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "jacked" / "data" / "skills" / "show-me" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import manifest  # noqa: E402
from manifest import BANNED, ManifestError, labels, lint, validate  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 24
GIF = b"GIF89a" + b"\x00" * 24
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 16


def shot(folder: Path, name: str, data: bytes = PNG) -> Path:
    """Write a tiny image file and return its path."""
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def decide(**top) -> dict:
    """A valid decide manifest; keyword arguments replace top-level keys."""
    data = {
        "shape": "decide", "private": False, "title": "Settings page", "key": "settings-plan",
        "items": [
            {"id": "auth-retry", "title": "Retry failed sign-ins", "body": "**Why now:** it fails\n- one",
             "recommend": "good", "why": "Fewer support calls", "source": "https://example.com/doc",
             "images": ["shots/retry.png"]},
            {"id": "theme", "title": "Pick a theme",
             "options": [{"value": "calm", "label": "Calm"}, {"value": "loud", "label": "Loud",
                                                              "image": "shots/loud.png"}]},
        ],
    }
    data.update(top)
    return data


def compare(**top) -> dict:
    """A valid compare manifest; keyword arguments replace top-level keys."""
    data = {
        "shape": "compare", "private": False, "title": "Redesign", "key": "redesign",
        "screens": [{"id": "settings", "label": "Settings", "note": "the page", "before": "shots/settings.png",
                     "afters": [{"key": "a", "label": "Direction A", "hint": "same layout", "src": "r/a.png"},
                                {"key": "b", "label": "Direction B", "src": "r/b.png"}],
                     "flags": ["Invented a Billing tab"]}],
    }
    data.update(top)
    return data


def sample_folder(tmp_path: Path) -> Path:
    """A manifest folder holding every image the two sample manifests name."""
    folder = tmp_path / "round"
    for name in ("shots/retry.png", "shots/loud.png", "shots/settings.png", "r/a.png", "r/b.png"):
        shot(folder, name)
    return folder


@pytest.fixture
def base(tmp_path):
    return sample_folder(tmp_path)


def refused(data: dict, base: Path, image_root: Path | None = None) -> str:
    """The field a refused manifest names."""
    with pytest.raises(ManifestError) as caught:
        validate(data, base, image_root)
    assert caught.value.field in str(caught.value)
    return caught.value.field


def test_the_doctests_pass():
    assert doctest.testmod(manifest).failed == 0


def test_a_decide_manifest_comes_back_normalized(base):
    m = validate(decide(), base)
    assert m["round"] == 1 and m["intro"] == "" and m["decided"] == [] and m["allowWords"] == []
    first, second = m["items"]
    assert first["options"] is None and first["recommend"] == "good"
    assert first["images"] == [(base / "shots/retry.png").resolve()]
    assert second["options"][1]["image"] == (base / "shots/loud.png").resolve()
    assert second["recommend"] is None and second["body"] == ""


def test_a_compare_manifest_comes_back_normalized(base):
    m = validate(compare(), base)
    screen = m["screens"][0]
    assert screen["before"] == (base / "shots/settings.png").resolve()
    assert [a["key"] for a in screen["afters"]] == ["a", "b"]
    assert screen["afters"][1]["hint"] == "" and screen["flags"] == ["Invented a Billing tab"]


@pytest.mark.parametrize("data, field", [
    ([], "manifest"),
    (decide(shape="poll"), "shape"),
    ({k: v for k, v in decide().items() if k != "private"}, "private"),
    (decide(private="false"), "private"),
    (decide(private=0), "private"),
    (decide(key="Settings"), "key"),
    (decide(key="constructor"), "key"),
    (decide(round=0), "round"),
    (decide(round=True), "round"),
    (decide(title=5), "title"),
    (decide(items=[]), "items"),
    (compare(screens=[]), "screens"),
])
def test_top_level_refusals_name_the_field(base, data, field):
    assert refused(data, base) == field


@pytest.mark.parametrize("bad", ["Auth", "-lead", "a_b", "x" * 42, "", "__proto__", "constructor", "prototype", 7])
def test_a_bad_or_reserved_item_id_is_refused(base, bad):
    data = decide()
    data["items"][0]["id"] = bad
    assert refused(data, base) == "items[0].id"


@pytest.mark.parametrize("bad", ["Settings", "__proto__", "x" * 42])
def test_a_bad_or_reserved_screen_id_is_refused(base, bad):
    data = compare()
    data["screens"][0]["id"] = bad
    assert refused(data, base) == "screens[0].id"


def test_a_41_character_id_is_the_longest_allowed(base):
    data = decide()
    data["items"][0]["id"] = "a" * 41
    assert validate(data, base)["items"][0]["id"] == "a" * 41


def test_duplicate_ids_are_refused(base):
    data = decide()
    data["items"][1]["id"] = "auth-retry"
    assert refused(data, base) == "items[1].id"
    data = compare()
    data["screens"].append(dict(data["screens"][0]))
    assert refused(data, base) == "screens[1].id"


@pytest.mark.parametrize("path, value, field", [
    (("items", 0, "title"), None, "items[0].title"),
    (("items", 1, "options", 0, "label"), 3, "items[1].options[0].label"),
    (("screens", 0, "label"), ["Settings"], "screens[0].label"),
    (("screens", 0, "afters", 0, "label"), {"x": 1}, "screens[0].afters[0].label"),
])
def test_a_non_string_label_is_refused(base, path, value, field):
    data = decide() if path[0] == "items" else compare()
    node = data
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    assert refused(data, base) == field


@pytest.mark.parametrize("key", ["today", "__proto__", "Direction", "a_b"])
def test_a_bad_or_reserved_after_key_is_refused(base, key):
    data = compare()
    data["screens"][0]["afters"][0]["key"] = key
    assert refused(data, base) == "screens[0].afters[0].key"


def test_a_duplicate_after_key_is_refused(base):
    data = compare()
    data["screens"][0]["afters"][1]["key"] = "a"
    assert refused(data, base) == "screens[0].afters[1].key"


def test_today_is_only_reserved_as_an_after_key(base):
    data = decide()
    data["items"][0]["id"] = "today"
    assert validate(data, base)["items"][0]["id"] == "today"


def test_a_screen_with_no_afters_is_refused(base):
    data = compare()
    data["screens"][0]["afters"] = []
    assert refused(data, base) == "screens[0].afters"


def test_a_recommend_outside_the_options_is_refused(base):
    data = decide()
    data["items"][1]["recommend"] = "good"
    assert refused(data, base) == "items[1].recommend"


def test_duplicate_or_bad_option_values_are_refused(base):
    data = decide()
    data["items"][1]["options"][1]["value"] = "calm"
    assert refused(data, base) == "items[1].options[1].value"
    data["items"][1]["options"][1]["value"] = "Loud!"
    assert refused(data, base) == "items[1].options[1].value"


def test_an_absolute_image_outside_the_folder_is_refused(base, tmp_path):
    outside = shot(tmp_path / "elsewhere", "secret.png")
    data = decide()
    data["items"][0]["images"] = [str(outside)]
    assert refused(data, base) == "items[0].images[0]"


def test_a_dot_dot_image_outside_the_folder_is_refused(base, tmp_path):
    shot(tmp_path, "secret.png")
    data = compare()
    data["screens"][0]["before"] = "../secret.png"
    assert refused(data, base) == "screens[0].before"


@pytest.mark.parametrize("raw", ["\\\\host\\share\\x.png", "//host/share/x.png", "\\\\?\\C:\\x.png",
                                 "\\\\.\\C:\\x.png", "/\\host\\share\\x.png"])
def test_a_network_or_device_image_path_is_refused_before_it_is_opened(base, raw):
    """resolve() on \\\\host\\share contacted the host (an SMB auth leak) before the folder rule refused it."""
    data = decide()
    data["items"][0]["images"] = [raw]
    with pytest.raises(ManifestError) as caught:
        validate(data, base)
    assert caught.value.field == "items[0].images[0]" and "network or device path" in str(caught.value)


def test_an_image_root_admits_a_folder_outside_the_manifest(base, tmp_path):
    outside = shot(tmp_path / "captures", "secret.png")
    data = decide()
    data["items"][0]["images"] = [str(outside)]
    assert validate(data, base, tmp_path / "captures")["items"][0]["images"] == [outside.resolve()]


def test_an_absolute_image_inside_the_folder_is_allowed(base):
    data = decide()
    data["items"][0]["images"] = [str((base / "shots/retry.png").resolve())]
    assert validate(data, base)["items"][0]["images"] == [(base / "shots/retry.png").resolve()]


def _link(link: Path, target: Path) -> None:
    """A link to a folder: a symlink, else a Windows junction (no privilege needed)."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if sys.platform != "win32":
        pytest.skip("cannot make a folder link here")
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def test_an_image_through_a_link_that_leaves_the_folder_is_refused(base, tmp_path):
    outside = tmp_path / "outside"
    shot(outside, "secret.png")
    _link(base / "linked", outside)
    data = decide()
    data["items"][0]["images"] = ["linked/secret.png"]
    assert refused(data, base) == "items[0].images[0]"


@pytest.mark.parametrize("name, data, words", [
    ("logo.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "SVG"),
    ("shot.bmp", b"BM" + b"\x00" * 30, "extension"),
    ("shot.png", JPEG, "PNG"),
    ("shot.jpg", PNG, "JPEG"),
    ("shot.webp", GIF, "WEBP"),
    ("shot.gif", b"\x00" * 30, "GIF"),
])
def test_a_bad_image_kind_is_refused(base, name, data, words):
    shot(base, name, data)
    manifest_data = decide()
    manifest_data["items"][0]["images"] = [name]
    with pytest.raises(ManifestError) as caught:
        validate(manifest_data, base)
    assert caught.value.field == "items[0].images[0]" and words in str(caught.value)


@pytest.mark.parametrize("name, data", [("a.png", PNG), ("a.jpg", JPEG), ("a.jpeg", JPEG),
                                        ("a.gif", GIF), ("a.webp", WEBP), ("A.PNG", PNG)])
def test_each_allowed_kind_passes(base, name, data):
    shot(base, name, data)
    manifest_data = decide()
    manifest_data["items"][0]["images"] = [name]
    assert validate(manifest_data, base)["items"][0]["images"][0].name == name


def test_an_image_over_15_mb_is_refused(base):
    big = shot(base, "big.png")
    with big.open("r+b") as handle:
        handle.truncate(15 * 1024 * 1024 + 1)
    data = decide()
    data["items"][0]["images"] = ["big.png"]
    with pytest.raises(ManifestError) as caught:
        validate(data, base)
    assert caught.value.field == "items[0].images[0]" and "15 MB" in str(caught.value)


def test_a_missing_image_is_refused(base):
    data = compare()
    data["screens"][0]["afters"][1]["src"] = "r/gone.png"
    with pytest.raises(ManifestError) as caught:
        validate(data, base)
    assert caught.value.field == "screens[0].afters[1].src" and "missing" in str(caught.value)


def test_labels_lists_the_titles_and_button_words_only(base):
    m = validate(decide(decided=["Keep the sidebar"], intro="Say what you think"), base)
    assert labels(m) == ["Settings page", "Retry failed sign-ins", "Pick a theme", "Calm", "Loud"]
    m = validate(compare(), base)
    assert labels(m) == ["Redesign", "Settings", "Direction A", "Direction B"]


def test_banned_holds_the_plan_words():
    assert set(BANNED) == {"card", "verdict", "round-trip", "typed", "narrowed"}


@pytest.mark.parametrize("label", ["Pick a card", "Your VERDICT", "One round-trip", "Typed answer",
                                   "Narrowed list", "Cards", "Left", " right ", "Plan — two"])
def test_the_lint_flags_a_banned_label(label):
    assert lint([label, "Fine words"]) == [label]


@pytest.mark.parametrize("label", ["Cardinal rule", "Left sidebar", "Turn right at the end", "Typeface"])
def test_the_lint_passes_plain_labels(label):
    assert lint([label]) == []


def test_allow_words_exempt_a_real_product_name():
    assert lint(["Cards"], allow_words=["Cards"]) == []
    assert lint(["Cards", "Card"], allow_words=["cards"]) == ["Card"]
    assert lint(["Plan — two"], allow_words=["—"]) == ["Plan — two"]


def test_a_banned_word_in_a_body_note_or_why_is_not_linted(base):
    data = decide()
    data["items"][0].update(body="the card verdict", why="typed and narrowed", source="left")
    assert lint(labels(validate(data, base))) == []
    data["items"][0]["title"] = "The card"
    assert lint(labels(validate(data, base))) == ["The card"]
