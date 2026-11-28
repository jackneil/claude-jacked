"""Tests for jacked.testdiet.ids: one normalized test ID for each runner.

The IDs of a real report must equal the IDs of the real listing of the same
project, so that a check of removed and added tests can compare them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from jacked.testdiet.ids import detect_runner, normalize
from jacked.testdiet.listing import ListingFormError, ids_from_listing
from jacked.testdiet.junit import read_junit
from jacked.testdiet.model import ListingError
from jacked.testdiet.privacy import Machine
from tests._testdiet import (
    REPORT_ROOT,
    fixture_listing,
    fixture_project,
    fixture_reports,
    private_hits,
)

LISTED_BY_NAME = ("pytest", "vitest", "playwright", "nextest")    # this tuple is fixed by the plan
# "vitest list" prints no skipped test, even with --no-staticParse.
LISTING_OMITS_SKIPPED = {"vitest"}
LOCATION = re.compile(r":\d+:\d+")


def _read(runner: str):
    return read_junit(fixture_reports(runner), root=fixture_project(runner), report_root=REPORT_ROOT)


def _listed(capture: str, runner: str | None = None) -> list[str]:
    return ids_from_listing(runner or capture, fixture_listing(capture), root=Path(REPORT_ROOT))


#: The captures of a runner whose list command is not the default (ruling 42: the JSON listing of nextest,
#: and the run with --run-ignored all, which reports the #[ignore] test that the listing holds).
CAPTURES = {"nextest": ("nextest_ignored", "nextest_json")}


@pytest.mark.parametrize("runner", LISTED_BY_NAME)
def test_ids_of_the_report_equal_ids_of_the_listing(runner):
    report, listed_capture = CAPTURES.get(runner, (runner, runner))
    cases = _read(report).tests
    if runner in LISTING_OMITS_SKIPPED:
        assert any(case.state == "skipped" for case in cases)
        cases = [case for case in cases if case.state != "skipped"]
    listed = _listed(listed_capture, runner)
    assert len(listed) == len(set(listed))
    assert sorted(listed) == sorted(case.id for case in cases)


def test_the_nextest_json_listing_holds_the_ignored_test_that_the_default_run_omits():
    # Ruling 42, on the captures: the default run (and the text listing) omit tests::skipped (#[ignore]).
    listed = _listed("nextest_json", "nextest")
    default = {case.id for case in _read("nextest").tests}
    assert set(listed) - default == {"sample tests::skipped"} and default <= set(listed)
    assert "sample tests::skipped" not in fixture_listing("nextest")


@pytest.mark.parametrize("text", [fixture_listing("nextest"), "sample tests::passes\n"])
def test_a_nextest_text_listing_is_refused_by_its_form(text):
    with pytest.raises(ListingFormError, match="the nextest listing is not the JSON listing"):
        ids_from_listing("nextest", text, root=Path(REPORT_ROOT))


def _json(**over) -> str:
    data = json.loads(fixture_listing("nextest_json"))
    data.update(over)
    return json.dumps(data)


@pytest.mark.parametrize("text", [
    "{", '{"rust-suites": []}', '{"x": 1}', '{"rust-suites": {"sample": {"testcases": []}}}',
    '{"rust-suites": {"sample": {"testcases": {"t": {"filter-match": {"status": "maybe"}}}}}}',
    '{"rust-suites": {"sample": {"testcases": {"t": {}}}}}',
    '{"rust-suites": {"sample": {"testcases": {"t": {"filter-match": {"status": "mismatch", "reason": 5}}}}}}',
    '{"rust-suites": {"sample": {"testcases": {"t": {"filter-match": {"status": "mismatch"}}}}}}',
])
def test_a_nextest_json_listing_of_a_shape_that_the_reader_does_not_know_is_refused(text):
    with pytest.raises(ListingFormError, match="nextest JSON listing"):
        ids_from_listing("nextest", text, root=Path(REPORT_ROOT))


def test_the_nextest_reader_keeps_matches_and_ignored_and_drops_another_mismatch():
    data = json.loads(fixture_listing("nextest_json"))
    cases = data["rust-suites"]["sample"]["testcases"]
    cases["tests::passes"]["filter-match"] = {"status": "mismatch", "reason": "string"}
    # The real listing has more fields: the reader reads only the ones that it needs.
    data["rust-build-meta"] = {"target-directory": "/work/target"}
    data["rust-suites"]["sample"]["binary-path"] = "/work/target/debug/deps/sample"
    listed = ids_from_listing("nextest", json.dumps(data), root=Path(REPORT_ROOT))
    assert "sample tests::passes" not in listed and "sample tests::skipped" in listed
    assert ids_from_listing("nextest", "", root=Path(REPORT_ROOT)) == []


def test_jest_lists_files_only_and_each_report_file_is_listed():
    listed = _listed("jest")
    assert sorted(listed) == ["src/other.test.js", "src/sample.test.js"]
    assert all(" > " not in item for item in listed)
    report_files = {case.file for case in _read("jest").tests}
    assert report_files == set(listed)
    for case in _read("jest").tests:
        assert case.id.startswith(case.file + " > ")


def test_go_lists_top_level_tests_and_each_report_id_starts_with_a_listed_name():
    listed = _listed("go")
    assert "example.com/sample/calc.TestTable" in listed
    assert all("/" not in item.rsplit(".", 1)[1] for item in listed)
    for case in _read("go").tests:
        assert any(case.id == name or case.id.startswith(name + "/") for name in listed), case.id
    assert "example.com/sample/calc.TestGroup/nested/in_nested_group" in {c.id for c in _read("go").tests}


def test_pytest_class_parametrized_and_nested_ids_have_the_file():
    cases = {case.id: case for case in _read("pytest").tests}
    for test_id in ("tests/test_sample.py::TestGroup::test_in_class",
                    "tests/test_sample.py::TestGroup::TestNested::test_in_nested_class",
                    "tests/test_sample.py::test_parametrized[1]",
                    "tests/test_sample.py::test_parametrized[2]"):
        assert cases[test_id].file == "tests/test_sample.py"


def test_a_playwright_id_has_no_line_or_column():
    ids = [case.id for case in _read("playwright").tests] + _listed("playwright")
    assert "tests/sample.spec.js › group › nested › in nested group" in ids
    assert LOCATION.search(fixture_listing("playwright"))
    assert not any(LOCATION.search(item) for item in ids)


def test_a_playwright_test_that_moved_down_keeps_its_id():
    assert fixture_listing("playwright") != fixture_listing("playwright_moved")
    before = {case.id for case in _read("playwright").tests}
    after = {case.id for case in _read("playwright_moved").tests}
    assert before == after and "tests/sample.spec.js › passes" in after
    assert sorted(_listed("playwright")) == sorted(_listed("playwright_moved", "playwright"))


@pytest.mark.parametrize("runner,classname,file", [
    ("pytest", "..", None),
    ("pytest", "tests..test_sample", None),
    ("pytest", "tests.test_sample", "../tests/test_sample.py"),
    ("vitest", "../src/a.test.js", None),
    ("vitest", "/abs/src/a.test.js", None),
    ("vitest", "C:\\abs\\a.test.js", None),
    ("vitest", "src//a.test.js", None),
    ("vitest", "C:a.test.js", None),
    ("vitest", "C:..\\x.js", None),
    ("playwright", "C:a.spec.js", None),
    ("jest", "", "C:..\\x.test.js"),
    ("playwright", "tests/../../a.spec.js", None),
    ("jest", "", "../a.test.js"),
    ("jest", "", "/abs/a.test.js"),
    ("go", "example.com/sample/../calc", None),
    ("nextest", "../sample", None),
])
def test_a_class_name_that_leaves_the_root_gives_no_file(tmp_path, runner, classname, file):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_sample.py").write_bytes(b"def test_a():\n    pass\n")
    _, found = normalize(runner, classname, "test_a", file, root=tmp_path, report_root=REPORT_ROOT)
    assert found is None


def test_a_listing_of_a_module_that_cannot_import_raises_listing_error():
    with pytest.raises(ListingError, match="error"):
        ids_from_listing("pytest", fixture_listing("pytest_import_error"), root=Path(REPORT_ROOT))


@pytest.mark.parametrize("runner,line", [
    ("vitest", "Error: Failed to load url ./missing.js"),
    ("go", "FAIL\texample.com/sample/calc [build failed]"),
    ("playwright", "Error: No tests found"),
    ("jest", "Error: Could not find a config file"),
])
def test_an_error_line_of_each_listing_raises_listing_error(runner, line):
    with pytest.raises(ListingError):
        ids_from_listing(runner, line + "\n", root=Path(REPORT_ROOT))


def test_a_listing_with_crlf_line_ends_gives_the_same_ids():
    # A Windows checkout can hold the listing with CRLF already.
    text = fixture_listing("pytest").replace("\r\n", "\n")
    assert ids_from_listing("pytest", text.replace("\n", "\r\n"), root=Path(".")) == _listed("pytest")


def test_go_names_of_two_packages_stay_apart():
    text = "TestA\nok  \texample.com/m/a\t0.1s\nTestA\nok  \texample.com/m/b\t0.1s\n"
    assert ids_from_listing("go", text, root=Path(".")) == ["example.com/m/a.TestA", "example.com/m/b.TestA"]


@pytest.mark.parametrize("runner", ["pytest", "vitest", "jest", "playwright", "go", "nextest"])
def test_detect_runner_names_each_real_report(runner):
    assert read_junit(fixture_reports(runner), root=fixture_project(runner)).runner == runner


def test_detect_runner_gives_unknown_for_a_report_it_does_not_know():
    assert detect_runner({"name": "custom"}, {"classname": "a.b"}) == "unknown"


def test_private_hits_finds_a_login_only_in_a_path_or_before_an_at_sign():
    # A hosted runner logs in as "runner", a word that prose uses: a plain word is not a hit.
    assert private_hits("made by jack.", Machine(host="box.lan", login="jack", home="/home/zz")) == []
    assert private_hits("JACK ran it", Machine(host="box.lan", login="jack", home="/home/zz")) == []
    assert private_hits("at /srv/JACK/x", Machine(host="box.lan", login="jack", home="/home/zz")) == ["jack"]
    assert private_hits("at C:\\jack", Machine(host="box.lan", login="jack", home="/home/zz")) == ["jack"]
    assert private_hits("mail jack@box", Machine(host="h.lan", login="jack", home="/home/zz")) == ["jack"]


def test_private_hits_accepts_a_word_that_only_contains_the_login():
    text = "jacked jack_x xjack 1jack /jacked /jack_x xjack@"
    assert private_hits(text, Machine(host="box.lan", login="jack", home="/home/zz")) == []


def test_private_hits_finds_the_home_path_with_either_separator():
    for text in ("at /home/jack/x", "at \\home\\jack\\x", "AT /HOME/JACK/x"):
        assert "/home/jack" in private_hits(text, Machine(host="h.lan", login="zz", home="/home/jack"))
    assert private_hits("C:/Users/jo/x", Machine(host="h", login="zz", home="C:\\Users\\jo")) == ["C:\\Users\\jo"]


def test_private_hits_finds_the_host_and_its_first_part():
    assert private_hits("on box.lan", Machine(host="box.lan", login="zz", home="/h/zz")) == ["box.lan", "box"]
    assert private_hits("on box today", Machine(host="box.lan", login="zz", home="/h/zz")) == ["box"]
    assert private_hits("on boxes", Machine(host="box.lan", login="zz", home="/h/zz")) == []


# --------------------------------------------------------------------------- the lookup memo


class _Counter:
    def __init__(self, monkeypatch):
        from jacked.testdiet import treelookup

        self.calls = 0
        for name in ("_is_file_in_root", "_read_tree_file"):
            real = getattr(treelookup, name)
            monkeypatch.setattr(treelookup, name, self._wrap(real))
        real_listdir, real_walk = treelookup.os.listdir, treelookup.os.walk
        monkeypatch.setattr(treelookup.os, "listdir", self._wrap(real_listdir))
        monkeypatch.setattr(treelookup.os, "walk", self._wrap(real_walk))
        monkeypatch.setattr(treelookup.tomllib, "loads", self._wrap(treelookup.tomllib.loads))

    def _wrap(self, func):
        def counted(*args, **kwargs):
            self.calls += 1
            return func(*args, **kwargs)
        return counted


def _lookup_tree(root: Path) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_bytes(b"def test_x():\n    pass\n")
    (root / "go.mod").write_bytes(b"module example.com/m\n")
    (root / "pkg").mkdir()
    (root / "pkg" / "a_test.go").write_bytes(b"package pkg\n\nfunc TestA(t *testing.T) {}\n")
    (root / "Cargo.toml").write_bytes(b'[package]\nname = "crate"\n')
    (root / "src").mkdir()
    (root / "src" / "lib.rs").write_bytes(b"#[test]\nfn test_b() {}\n")
    return root


@pytest.mark.parametrize("call", [
    lambda lookup: lookup.pytest_module("tests.test_a"),
    lambda lookup: lookup.go_file("example.com/m/pkg", "TestA"),
    lambda lookup: lookup.rust_file("crate", "test_b"),
], ids=["pytest", "go", "nextest"])
def test_a_second_lookup_of_the_same_key_does_not_touch_the_file_system(tmp_path, monkeypatch, call):
    from jacked.testdiet.treelookup import TreeLookup

    lookup = TreeLookup(_lookup_tree(tmp_path))
    counter = _Counter(monkeypatch)
    first = call(lookup)
    assert first is not None and counter.calls > 0
    before = counter.calls
    assert call(lookup) == first
    assert counter.calls == before


def test_the_go_lookup_lists_a_package_folder_one_time(tmp_path, monkeypatch):
    from jacked.testdiet.treelookup import TreeLookup

    root = _lookup_tree(tmp_path)
    (root / "pkg" / "b_test.go").write_bytes(b"package pkg\n\nfunc TestB(t *testing.T) {}\n")
    lookup = TreeLookup(root)
    from jacked.testdiet import treelookup

    listed = []
    real = treelookup.os.listdir
    monkeypatch.setattr(treelookup.os, "listdir", lambda path: listed.append(path) or real(path))
    assert lookup.go_file("example.com/m/pkg", "TestA") == "pkg/a_test.go"
    assert lookup.go_file("example.com/m/pkg", "TestB") == "pkg/b_test.go"
    assert len(listed) == 1


def test_a_playwright_location_needs_ascii_digits():
    from jacked.testdiet import listing

    assert listing._PLAYWRIGHT_LOCATION.match("a.spec.ts:12:3 › t")
    assert listing._PLAYWRIGHT_LOCATION.match("a.spec.ts:١٢:3 › t") is None


def _View(paths, folder):
    """A recorded tree of a gate in a folder: a real ``TreeView`` that holds ``paths``, so its rules are the real ones.

    No git tree is read: the paths are given (ruling 36, and R2-19 for the folders).
    """
    from jacked.testdiet.treefiles import TreeView

    view = TreeView(Path("."), "0" * 40, folder)
    view._paths = frozenset(paths)
    return view


def test_the_playwright_separator_has_one_copy():
    # R3-10, R3-14 (the R2-20 class): the listing parser reads FILE_SEPARATORS, so no module spells the separator.
    import jacked.testdiet.listing as listing_module
    from jacked.testdiet.ids import FILE_SEPARATORS

    assert re.escape(FILE_SEPARATORS["playwright"]) in listing_module._PLAYWRIGHT_LOCATION.pattern
    assert "\u203a" not in Path(listing_module.__file__).read_text(encoding="utf-8")


def test_the_pytest_separator_has_one_copy_in_ids():
    # R4-6: ids builds each pytest ID with FILE_SEPARATORS["pytest"]; a literal "::" there was a second copy.
    from jacked.testdiet import ids as ids_module

    source = Path(ids_module.__file__).read_text(encoding="utf-8")
    assert 'f"{classname}::{name}"' not in source


def test_row_claims_has_no_batch_parameter():
    # R4-6: the batch parameter of batch_history.row_claims had no caller; it is gone, with its docstring branch.
    import inspect

    from jacked.testdiet import batch_history

    assert list(inspect.signature(batch_history.row_claims).parameters) == ["ledger"]
    assert "With ``batch``" not in batch_history.row_claims.__doc__


# --------------------------------------------------------------------------- R2-19: a folder name with a dot


def test_a_pytest_class_name_finds_a_module_in_a_folder_whose_name_holds_a_dot():
    # R2-19, on the captured pytest_dotted run (pytest 9.2.0): the class name tests.api.v2.test_x is the file
    # tests/api.v2/test_x.py, so the JUnit IDs are the IDs of the listing.
    from tests._testdiet import REPORT_ROOT, fixture_listing, fixture_project, fixture_reports

    project = fixture_project("pytest_dotted")
    cases = read_junit(fixture_reports("pytest_dotted"), root=project, report_root=REPORT_ROOT).tests
    listed = ids_from_listing("pytest", fixture_listing("pytest_dotted"), root=project)
    assert sorted(case.id for case in cases) == sorted(listed) == [
        "tests/api.v2/test_x.py::TestGroup::test_two", "tests/api.v2/test_x.py::test_one", "tests/test_ok.py::test_ok"]
    assert {case.file for case in cases} == {"tests/api.v2/test_x.py", "tests/test_ok.py"}


def test_the_recorded_tree_of_a_gate_in_a_folder_finds_a_dotted_folder_too(tmp_path):
    from jacked.testdiet.treelookup import TreeLookup

    lookup = TreeLookup(tmp_path, _View({"app/tests/api.v2/test_x.py", "app/tests/test_ok.py"}, "app"))
    assert normalize("pytest", "tests.api.v2.test_x.TestGroup", "test_two", None, root=tmp_path, lookup=lookup) == (
        "tests/api.v2/test_x.py::TestGroup::test_two", "tests/api.v2/test_x.py")
    # A folder at the top (rootdir at the top) with a dot in its name.
    top = TreeLookup(tmp_path, _View({"lib.v1/tests/test_y.py"}, "app"))
    assert normalize("pytest", "lib.v1.tests.test_y", "test_a", None, root=tmp_path, lookup=top) == (
        "lib.v1/tests/test_y.py::test_a", "lib.v1/tests/test_y.py")


def test_two_files_with_one_dotted_name_keep_the_class_name_and_say_why(tmp_path, capsys):
    # tests/api.v2/test_x.py and tests/api/v2/test_x.py both give tests.api.v2.test_x: never a guess.
    from jacked.testdiet.treelookup import TreeLookup

    lookup = TreeLookup(tmp_path, _View({"tests/api.v2/test_x.py", "tests/api/v2/test_x.py"}, "."))
    for name in ("test_one", "test_two"):
        assert normalize("pytest", "tests.api.v2.test_x", name, None, root=tmp_path, lookup=lookup) == (
            f"tests.api.v2.test_x::{name}", None)
    err = capsys.readouterr().err
    assert err.count("the pytest class name tests.api.v2.test_x is the dotted name of 2 files, such as "
                     "tests/api.v2/test_x.py and tests/api/v2/test_x.py") == 1  # one line for the class name


def test_a_pytest_gate_in_a_folder_gets_the_listing_id_from_a_view_of_its_recorded_tree(tmp_path):
    from jacked.testdiet.treelookup import TreeLookup

    # pytest with its rootdir in sub names the class tests.test_x; its listing prints tests/test_x.py::...
    # The view proves the file in the recorded tree (sub/tests/test_x.py); the file stays as pytest names it.
    lookup = TreeLookup(tmp_path, _View({"sub/tests/test_x.py", "sub/tests/test_y.py"}, "sub"))
    assert normalize("pytest", "tests.test_x.TestG", "test_c", None, root=tmp_path, lookup=lookup) == (
        "tests/test_x.py::TestG::test_c", "tests/test_x.py")
    # The longest dotted prefix that the tree holds is the file: tests.test_y.TestH is a class in test_y.py.
    assert normalize("pytest", "tests.test_y.TestH", "test_d", None, root=tmp_path, lookup=lookup) == (
        "tests/test_y.py::TestH::test_d", "tests/test_y.py")
    # A rootdir at the top names the folder itself; the gate folder path is tried first and is not there.
    top_root = TreeLookup(tmp_path, _View({"sub/tests/test_x.py"}, "sub"))
    assert normalize("pytest", "sub.tests.test_x", "test_a", None, root=tmp_path, lookup=top_root) == (
        "sub/tests/test_x.py::test_a", "sub/tests/test_x.py")
    # A class name that the recorded tree does not hold keeps the class name, as before.
    assert normalize("pytest", "tests.test_none", "test_a", None, root=tmp_path, lookup=lookup) == (
        "tests.test_none::test_a", None)
    # The view, not the work tree, decides: the work tree at the top holds no tests/test_x.py here.
    assert not (tmp_path / "tests").exists()
    # With no view, the lookup reads the work tree at the top, as before.
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_bytes(b"def test_a():\n    pass\n")
    assert normalize("pytest", "tests.test_x", "test_a", None, root=tmp_path) == (
        "tests/test_x.py::test_a", "tests/test_x.py")
