"""Tests for the root of each side of ``covdiff``: the folder of the work tree on the machine that wrote a Cobertura file.

The rule tests run on data: the real captures of ``tests/fixtures/testdiet/coverage`` with their root text set to
another folder, or a small XML file, with the file set of a tree in memory and no process. The flow tests run
``covdiff`` on the coverage world. One live test runs real coverage.py in two checkouts of the coverage world, which
is the shape that step 8 of the skill makes: no fixture text is rewritten there.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jacked.testdiet import covdiff, covresolve
from tests._testdiet import git
from tests._testdiet_coverage import AFTER_XML, BEFORE_XML, CALC_TESTS, DIVIDE, LOST, TREE_FILES, coverage_world
from tests._testdiet_rules import no_processes
from tests.fixtures.testdiet.capture_coverage import DROP
from tests.unit.test_testdiet_collect import invoke

#: The root text of the two captures (``capture.py coverage`` writes it).
CAPTURE_ROOT = b"/work"


def _rooted(tmp_path: Path, source: Path, root: str, name: str) -> Path:
    path = tmp_path / name
    path.write_bytes(source.read_bytes().replace(b"<source>" + CAPTURE_ROOT, b"<source>" + root.encode()))
    return path


def _xml(tmp_path: Path, sources: list[str], classes: dict[str, dict[int, int]], name: str = "c.xml") -> Path:
    rows = "".join(f'<class name="c" filename="{file}"><lines>'
                   + "".join(f'<line number="{n}" hits="{h}"/>' for n, h in lines.items()) + "</lines></class>"
                   for file, lines in classes.items())
    body = "<sources>" + "".join(f"<source>{s}</source>" for s in sources) + "</sources>" \
        + f"<packages><package><classes>{rows}</classes></package></packages>"
    path = tmp_path / name
    path.write_text(f'<?xml version="1.0" ?><coverage version="7.14.0">{body}</coverage>', encoding="utf-8")
    return path


def _resolve(path: Path, holds=TREE_FILES, roots=("/x/run",), given=False, side="before"):
    choice = covresolve.RootChoice(side=side, roots=tuple(roots), given=given)
    return covresolve.resolve_side(covdiff.parse_cobertura(path), holds, choice)


# --------------------------------------------------------------------------- the rules, on data


def test_a_side_with_no_flag_takes_its_root_from_its_own_sources(tmp_path, monkeypatch):
    # Step 8 writes the base file in another checkout: its source is that checkout, not the top of this work tree.
    no_processes(monkeypatch)
    before = _resolve(_rooted(tmp_path, BEFORE_XML, "/tmp/scratch-base", "b.xml"))
    after = _resolve(_rooted(tmp_path, AFTER_XML, "/x/run", "a.xml"), TREE_FILES - {DIVIDE})
    lost, _ = covdiff.compare(before, after, covdiff.left_out({CALC_TESTS, DIVIDE}, (), ()))
    assert lost == [{"file": "src/calc.py", "lines": LOST}]


def test_a_source_below_the_root_takes_the_root_above_it(tmp_path, monkeypatch):
    # --cov=src writes the folder src as the source, and each name below it.
    no_processes(monkeypatch)
    found = _resolve(_xml(tmp_path, ["/tmp/wt/src"], {"calc.py": {4: 1, 5: 0}}))
    assert found.lines == {"src/calc.py": frozenset({4})} and found.not_read == {}


def test_a_windows_source_resolves_through_its_drive_root(tmp_path, monkeypatch):
    no_processes(monkeypatch)
    path = _xml(tmp_path, ["C:\\a\\repo\\src"], {"calc.py": {4: 1}})
    assert _resolve(path).lines == {"src/calc.py": frozenset({4})}
    assert _resolve(path, roots=("C:\\a\\repo",), given=True).lines == {"src/calc.py": frozenset({4})}


def test_two_roots_that_each_resolve_a_file_are_refused(tmp_path, monkeypatch):
    # A unique root only: the count of the files that each root resolves never decides.
    no_processes(monkeypatch)
    path = _xml(tmp_path, ["/r/a/b"], {"x.py": {1: 1}})
    with pytest.raises(covdiff.CoverageError) as caught:
        _resolve(path, frozenset({"a/b/x.py", "b/x.py"}))
    assert "--before-report-root" in str(caught.value) and "\n" not in str(caught.value)


@pytest.mark.parametrize("sources, classes, given, words", [
    (["/nowhere/at/all"], {"zzz.py": {1: 1}}, False, "resolves no file of the tree"),
    (["/home/runner/work/app/app"], {"src/calc.py": {4: 1}}, True, "resolves no file of the tree"),
    ([], {}, False, "names no file"),
    (["src"], {"nothere.py": {1: 1}}, False, "resolves no file of the tree"),
], ids=["unknown-source", "wrong-given-root", "no-file", "relative-source"])
def test_a_side_that_resolves_no_file_of_its_tree_is_refused(tmp_path, monkeypatch, sources, classes, given, words):
    no_processes(monkeypatch)
    path = _xml(tmp_path, sources, classes)
    with pytest.raises(covdiff.CoverageError) as caught:
        _resolve(path, roots=("/x/run",), given=given, side="after")
    text = str(caught.value)
    assert words in text and "after" in text and "\n" not in text, text
    assert ("--after-report-root" in text) == (words != "names no file"), text


def test_a_name_that_one_side_cannot_read_is_not_also_a_lost_file(monkeypatch):
    # The file is listed as not compared; its lines on the other side say nothing about a loss.
    no_processes(monkeypatch)
    before = covdiff.Resolved(lines={"src/calc.py": frozenset({4, 13})}, not_read={})
    after = covdiff.Resolved(lines={}, not_read={"src/calc.py": "two-files"})
    lost, not_compared = covdiff.compare(before, after, {})
    assert lost == [] and not_compared == [{"file": "src/calc.py", "reason": "two-files"}]


# --------------------------------------------------------------------------- covdiff, the command


def _run(world, before: Path, after: Path, *roots: str):
    return invoke("covdiff", "--before", str(before), "--before-commit", world.base_commit, "--after", str(after),
                  "--after-commit", world.after_commit, *roots, "--ledger", str(world.ledger_path))


def test_covdiff_with_no_flag_compares_a_base_file_of_another_checkout(tmp_path, monkeypatch):
    world = coverage_world(tmp_path, monkeypatch)
    before = _rooted(tmp_path, BEFORE_XML, str(tmp_path / "scratch-base"), "b.xml")
    after = _rooted(tmp_path, AFTER_XML, str(world.top), "a.xml")
    result = _run(world, before, after)
    assert result.exit_code == 0, result.stderr
    assert json.loads(world.ledger_path.read_bytes())["coverage"]["lost"] == [{"file": "src/calc.py", "lines": LOST}]


def test_each_side_takes_its_own_report_root(tmp_path, monkeypatch):
    world = coverage_world(tmp_path, monkeypatch)
    before = _rooted(tmp_path, BEFORE_XML, "/ci/base", "b.xml")
    after = _rooted(tmp_path, AFTER_XML, "/ci/final", "a.xml")
    result = _run(world, before, after, "--before-report-root", "/ci/base", "--after-report-root", "/ci/final")
    assert result.exit_code == 0, result.stderr
    assert result.stdout.splitlines() == ["coverage: 4 lost lines in 1 file, 0 files not compared"]


def test_covdiff_refuses_a_side_that_resolves_no_file_and_writes_nothing(tmp_path, monkeypatch):
    world = coverage_world(tmp_path, monkeypatch)
    kept = world.ledger_path.read_bytes()
    before = _rooted(tmp_path, BEFORE_XML, "/ci/base", "b.xml")
    result = _run(world, before, AFTER_XML, "--before-report-root", "/ci/other", "--after-report-root", "/work")
    assert result.exit_code == 1
    assert len(result.stderr.splitlines()) == 1 and "--before-report-root" in result.stderr, result.stderr
    assert "0 lost lines" not in result.stdout and world.ledger_path.read_bytes() == kept


def _real_xml(folder: Path, out: Path, data: Path) -> Path:
    env = {name: value for name, value in os.environ.items() if name not in DROP}
    argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist", "--rootdir", ".", "--cov=.",
            f"--cov-report=xml:{out}", "-q", "tests"]
    proc = subprocess.run(argv, cwd=folder, env={**env, "COVERAGE_FILE": str(data), "PYTHONDONTWRITEBYTECODE": "1"},
                          capture_output=True, check=False)
    assert proc.returncode == 0, proc.stdout.decode() + proc.stderr.decode()
    return out


@pytest.mark.parametrize("where", ["own-worktree", "scratch-worktree"])
def test_real_coverage_runs_give_the_lost_lines_with_no_flag(tmp_path, monkeypatch, where):
    # The live proof of step 9: coverage.py writes the absolute folder where it ran as its source. own-worktree is the
    # sequence of the skill (the run's own worktree, detached at the base commit, then back); scratch-worktree is a
    # second checkout of the base commit.
    world = coverage_world(tmp_path, monkeypatch)
    cov = tmp_path / "coverage"
    cov.mkdir()
    if where == "own-worktree":
        branch = git(world.top, "rev-parse", "--abbrev-ref", "HEAD")
        git(world.top, "checkout", "-q", "--detach", world.base_commit)
        before = _real_xml(world.top, cov / "base.xml", cov / ".base")
        git(world.top, "checkout", "-q", branch)
    else:
        base = tmp_path / "base-checkout"
        git(world.top, "worktree", "add", "-q", "--detach", str(base), world.base_commit)
        before = _real_xml(base, cov / "base.xml", cov / ".base")
    after = _real_xml(world.top, cov / "final.xml", cov / ".final")
    assert git(world.top, "status", "--porcelain") == ""
    result = _run(world, before, after)
    assert result.exit_code == 0, result.stderr
    assert json.loads(world.ledger_path.read_bytes())["coverage"]["lost"] == [{"file": "src/calc.py", "lines": LOST}]
