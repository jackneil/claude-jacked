"""Tests for the coverage comparison: the Cobertura reader, the lost-lines rule and ``jacked tests covdiff``.

The rule tests run on data: the real captures of ``tests/fixtures/testdiet/coverage`` or a small XML file, with the
file set of a tree in memory and no process. The flow tests run ``covdiff`` on the coverage world: the real
repository of the sample project with one batch.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jacked.testdiet import covdiff, ledger_rows, privacy
from tests._testdiet import git
from tests._testdiet_coverage import (
    AFTER_XML,
    BEFORE_XML,
    CALC_TESTS,
    DIVIDE,
    LOST,
    TREE_FILES,
    commit_all,
    coverage_ledger,
    coverage_world,
)
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_collect import invoke
from tests.unit.test_testdiet_ledger import FAKE_MACHINE

#: The test files of the baseline of the sample project.
TEST_FILES = frozenset({CALC_TESTS, DIVIDE})


def _xml(tmp_path, body: str, head: str = "", name: str = "c.xml"):
    path = tmp_path / name
    path.write_text(f'<?xml version="1.0" ?>{head}<coverage version="7.14.0">{body}</coverage>', encoding="utf-8")
    return path


def _class(filename: str, lines: dict[int, int]) -> str:
    rows = "".join(f'<line number="{n}" hits="{hits}"/>' for n, hits in lines.items())
    return f'<class name="c" filename="{filename}"><lines>{rows}</lines></class>'


def _side(path, holds=TREE_FILES, root="/work"):
    return covdiff.resolve_cobertura(covdiff.parse_cobertura(path), holds, root)


# --------------------------------------------------------------------------- the lost-lines rule, on data


def test_a_production_line_that_lost_its_only_test_is_listed(monkeypatch):
    no_processes(monkeypatch)
    before, after = _side(BEFORE_XML), _side(AFTER_XML, TREE_FILES - {DIVIDE})
    lost, not_compared = covdiff.compare(before, after, frozenset({DIVIDE}), TEST_FILES)
    assert lost == [{"file": "src/calc.py", "lines": LOST}]
    assert not_compared == []


def test_a_line_of_a_test_file_is_not_a_lost_line(monkeypatch):
    # The divide tests are gone after the batch: their own lines are not covered, and they are no lost lines.
    no_processes(monkeypatch)
    before, after = _side(BEFORE_XML), _side(AFTER_XML, TREE_FILES - {DIVIDE})
    lost, _ = covdiff.compare(before, after, frozenset(), TEST_FILES)
    assert [entry["file"] for entry in lost] == ["src/calc.py"]


def test_a_line_shift_in_a_changed_file_is_not_a_lost_line(monkeypatch):
    no_processes(monkeypatch)
    before = covdiff.Resolved(lines={"src/calc.py": frozenset({4, 5, 13})}, not_read={})
    after = covdiff.Resolved(lines={"src/calc.py": frozenset({5, 6, 14})}, not_read={})
    lost, not_compared = covdiff.compare(before, after, frozenset({"src/calc.py"}), frozenset())
    assert lost == []
    assert not_compared == [{"file": "src/calc.py", "reason": "changed"}]


def test_a_changed_file_is_listed_as_not_compared_and_each_other_file_is_compared(monkeypatch):
    no_processes(monkeypatch)
    before = covdiff.Resolved(lines={"src/a.py": frozenset({1, 2}), "src/b.py": frozenset({7})}, not_read={})
    after = covdiff.Resolved(lines={"src/a.py": frozenset({1})}, not_read={})
    lost, not_compared = covdiff.compare(before, after, frozenset({"src/a.py"}), frozenset())
    # A file that the after report does not hold covers no line: each line it covered before is lost.
    assert lost == [{"file": "src/b.py", "lines": [7]}]
    assert not_compared == [{"file": "src/a.py", "reason": "changed"}]


def test_a_filename_that_two_sources_resolve_to_two_files_is_not_compared(tmp_path, monkeypatch):
    no_processes(monkeypatch)
    sources = "<sources><source>/work/src</source><source>/work/lib</source></sources>"
    body = sources + "<packages><package><classes>" + _class("util.py", {3: 1}) + _class("calc.py", {4: 1}) \
        + _class("gone.py", {1: 1}) + "</classes></package></packages>"
    side = _side(_xml(tmp_path, body), frozenset({"src/util.py", "lib/util.py", "src/calc.py"}))
    assert side.lines == {"src/calc.py": frozenset({4})}
    assert side.not_read == {"util.py": "two-files", "gone.py": "not-in-tree"}
    lost, not_compared = covdiff.compare(side, side, frozenset(), frozenset())
    assert lost == [] and not_compared == [{"file": "gone.py", "reason": "not-in-tree"},
                                           {"file": "util.py", "reason": "two-files"}]


def test_the_root_of_the_machine_that_wrote_the_report_maps_its_sources_to_the_top(tmp_path, monkeypatch):
    # A hosted runner writes its own absolute path: --report-root names it (ruling 11).
    no_processes(monkeypatch)
    body = "<sources><source>/home/runner/work/app/app/src</source></sources><packages><package><classes>" \
        + _class("calc.py", {4: 2, 5: 0}) + "</classes></package></packages>"
    path = _xml(tmp_path, body)
    assert _side(path, root="/home/runner/work/app/app").lines == {"src/calc.py": frozenset({4})}
    assert _side(path, root="/work").not_read == {"calc.py": "not-in-tree"}


def test_an_absolute_file_name_outside_the_root_keeps_only_its_last_part(tmp_path, monkeypatch):
    # The ledger is a tracked file: a path of another machine (a home folder, for example) never goes into it.
    no_processes(monkeypatch)
    body = "<packages><package><classes>" + _class("/home/zed9/venv/lib/site.py", {1: 1}) \
        + _class("/work/src/calc.py", {4: 1}) + "</classes></package></packages>"
    side = _side(_xml(tmp_path, body))
    assert side.lines == {"src/calc.py": frozenset({4})}
    assert side.not_read == {"site.py": "not-in-tree"}


@pytest.mark.parametrize("name, shown", [
    ("C:\\Users\\zed9\\app\\win.py", "win.py"),
    ("\\\\host\\share\\unc.py", "unc.py"),
    ("..\\..\\zed9\\back.py", "back.py"),
    ("../../home/zed9/up.py", "up.py"),
    ("lib/./gone.py", "lib/gone.py"),
], ids=["windows", "unc", "windows-relative", "climbs-out", "relative"])
def test_a_file_name_that_is_not_a_path_inside_the_top_keeps_only_its_last_part(tmp_path, monkeypatch, name, shown):
    no_processes(monkeypatch)
    body = "<packages><package><classes>" + _class(name, {1: 1}) + "</classes></package></packages>"
    assert _side(_xml(tmp_path, body)).not_read == {shown: "not-in-tree"}


def test_the_reader_keeps_the_sha_of_the_bytes_that_it_read(monkeypatch):
    no_processes(monkeypatch)
    assert covdiff.parse_cobertura(BEFORE_XML).sha256 == hashlib.sha256(BEFORE_XML.read_bytes()).hexdigest()


@pytest.mark.parametrize("head, body, refused", [
    ('<!DOCTYPE coverage SYSTEM "http://cobertura.sourceforge.net/xml/coverage-04.dtd">', "", False),
    ('<!DOCTYPE coverage SYSTEM "coverage-04.dtd" []>', "", True),
    ('<!DOCTYPE coverage [<!ENTITY a "b">]>', "", True),
    ('<!DOCTYPE coverage SYSTEM "coverage-04.dtd">', '<sources><source>&a;</source></sources>', True),
    ("", "<sources><source>/work</source>", True),
], ids=["system-id", "empty-internal-subset", "entity", "undefined-entity", "not-complete"])
def test_a_doctype_with_a_system_id_is_read_and_an_internal_subset_is_refused(tmp_path, monkeypatch, head, body,
                                                                               refused):
    no_processes(monkeypatch)
    path = _xml(tmp_path, body, head)
    if refused:
        with pytest.raises(covdiff.CoverageError):
            covdiff.parse_cobertura(path)
    else:
        assert covdiff.parse_cobertura(path).covered == {}


def test_the_reader_needs_the_expat_floor_of_the_junit_reader(tmp_path, monkeypatch):
    # Ruling 19: one shared check of the expat version, no copy.
    import pyexpat

    no_processes(monkeypatch)
    monkeypatch.setattr(pyexpat, "version_info", (2, 4, 0))
    with pytest.raises(covdiff.CoverageError, match="expat 2.4.0"):
        covdiff.parse_cobertura(BEFORE_XML)


# --------------------------------------------------------------------------- the shape of the block (ruling 32)


def _block(**over) -> dict:
    side = {"xml_sha256": "ab" * 32, "tree": "cd" * 20}
    block = {"before": dict(side), "after": dict(side), "lost": [{"file": "src/calc.py", "lines": [13, 14]}],
             "not_compared": [{"file": "src/a.py", "reason": "changed"}]}
    block.update(over)
    return block


def _static(block) -> list[str]:
    value = coverage_ledger("ab" * 20, "cd" * 20, "20261128T090000000000Z-0a0b0c0d", before="ef" * 20)
    value["coverage"] = block
    return [p.text for p in ledger_rows.static_problems(value, Path("/work")) if "coverage" in p.text]


@pytest.mark.parametrize("block, line", [
    (None, None),
    (_block(), None),
    (_block(extra=1), "the field extra is not a field of the coverage block"),
    (_block(before={"xml_sha256": "x", "tree": "cd" * 20}), "the coverage block before has no valid xml_sha256"),
    (_block(after={"xml_sha256": "ab" * 32}), "the coverage block after is not an object with xml_sha256 and tree"),
    (_block(after={"xml_sha256": "ab" * 32, "tree": "cd" * 20, "x": 1}),
     "the field x is not a field of a side of the coverage block"),
    (_block(lost=[{"file": "src/calc.py", "lines": [14, 13]}]), "a lost entry of the coverage block"),
    (_block(lost=[{"file": "/abs.py", "lines": [1]}]), "a lost entry of the coverage block"),
    (_block(not_compared=[{"file": "a.py", "reason": "later"}]), "a not_compared entry of the coverage block"),
    ([], "the field coverage is not an object"),
], ids=["none", "valid", "unknown-key", "bad-sha", "side-field", "side-unknown-key", "unsorted-lines",
        "absolute-file", "bad-reason", "not-object"])
def test_ledger_verify_checks_the_shape_of_the_coverage_block(monkeypatch, block, line):
    no_processes(monkeypatch)
    found = _static(block)
    assert found == [] if line is None else any(line in text for text in found), found


# --------------------------------------------------------------------------- covdiff, the command


def _covdiff(world, before_commit: str, after_commit: str):
    return invoke("covdiff", "--before", str(BEFORE_XML), "--before-commit", before_commit, "--after", str(AFTER_XML),
                  "--after-commit", after_commit, "--report-root", "/work", "--ledger", str(world.ledger_path))


def test_the_coverage_block_holds_the_sha_of_each_file_and_both_trees(tmp_path, monkeypatch):
    world = coverage_world(tmp_path, monkeypatch)
    result = _covdiff(world, world.base_commit, world.after_commit)
    assert result.exit_code == 0, result.stderr
    assert result.stdout.splitlines() == ["coverage: 4 lost lines in 1 file, 0 files not compared"]
    block = json.loads(world.ledger_path.read_bytes())["coverage"]
    assert block == {
        "before": {"xml_sha256": hashlib.sha256(BEFORE_XML.read_bytes()).hexdigest(), "tree": world.base_tree},
        "after": {"xml_sha256": hashlib.sha256(AFTER_XML.read_bytes()).hexdigest(), "tree": world.after_tree},
        "lost": [{"file": "src/calc.py", "lines": LOST}], "not_compared": []}


def test_a_production_file_that_the_branch_changed_is_not_compared(tmp_path, monkeypatch):
    # The flow reads the changed files from git: a line shift in src/calc.py moves every line number.
    world = coverage_world(tmp_path, monkeypatch)
    calc = world.top / "src/calc.py"
    calc.write_bytes(b"# a new first line\n" + calc.read_bytes())
    shifted, shifted_tree = commit_all(world.top, "batch 1: a speed repair of calc")
    value = json.loads(world.ledger_path.read_bytes())
    value["batches"]["1"]["after"] = shifted_tree
    world.ledger_path.write_text(json.dumps(value, indent=1, sort_keys=True) + "\n", encoding="ascii")
    commit_all(world.top, "the ledger")
    result = _covdiff(world, world.base_commit, shifted)
    assert result.exit_code == 0, result.stderr
    block = json.loads(world.ledger_path.read_bytes())["coverage"]
    assert block["lost"] == [] and block["not_compared"] == [{"file": "src/calc.py", "reason": "changed"}]


def test_covdiff_refuses_an_after_commit_that_does_not_match_the_last_after(tmp_path, monkeypatch):
    world = coverage_world(tmp_path, monkeypatch)
    kept = world.ledger_path.read_bytes()
    result = _covdiff(world, world.base_commit, world.base_commit)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "jacked tests: the after commit does not match the after tree of batch 1 outside the run files: 1 path, "
        f"such as {DIVIDE}"]
    assert world.ledger_path.read_bytes() == kept


def test_covdiff_refuses_a_before_commit_that_does_not_match_base_tree(tmp_path, monkeypatch):
    # Ruling 26: the before side must be the base tree.
    world = coverage_world(tmp_path, monkeypatch)
    result = _covdiff(world, world.after_commit, world.after_commit)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"jacked tests: the before commit does not match base_tree outside the run files: 1 path, such as {DIVIDE}"]
    assert git(world.top, "status", "--porcelain") == ""


def test_covdiff_refuses_a_block_that_holds_a_private_value_and_writes_nothing(tmp_path, monkeypatch):
    world = coverage_world(tmp_path, monkeypatch)
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)
    body = "<sources><source>/work</source></sources><packages><package><classes>" \
        + _class(f"src/{FAKE_MACHINE.login}/notes.py", {1: 1}) + "</classes></package></packages>"
    xml = _xml(tmp_path, body, name="private.xml")
    kept = world.ledger_path.read_bytes()
    result = invoke("covdiff", "--before", str(xml), "--before-commit", world.base_commit, "--after", str(AFTER_XML),
                    "--after-commit", world.after_commit, "--report-root", "/work", "--ledger", str(world.ledger_path))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: the coverage block holds a private value of this machine (a "
                                          "file name of a Cobertura file); nothing is written"]
    assert FAKE_MACHINE.login not in result.stderr and world.ledger_path.read_bytes() == kept

