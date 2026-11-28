"""The context of a protected rename, checked by what the runs show: each case through a run of the gate.

The rename gate compares the body of a protected test with its name removed, and then the cases that the runs of the
batch show for the old ID and for the new ID: the count of the cases and the state of each. The context of a test
(marks of a class or a module, fixtures, describe blocks) is not parsed; its effect is what the runs show.

Each pytest case replays the captured real pytest runs of its scenario (``CAPTURE_SCENARIOS``,
tests/fixtures/testdiet/captures/rename_facts) through ``jacked tests run --kind full`` and ``jacked tests
collect``: the before tree and the after tree. It reads the two refs with ``id_set`` as ``ids`` does, and runs
``reconcile``. test_the_captures_are_the_runs_of_these_scenarios fails when a scenario or the pytest version is not
the one of the capture, and the live test runs real pytest on one scenario of each behavior. Each case of the review
rounds of the rename gate is here, in one of three groups:

- the runs show it (a skip, a test that is not collected): the gate line names the other cases;
- the ID accounting shows it (a parametrize case that is gone): the line of the removed ID;
- the runs do not show it (a helper, an import, a harmless base class or fixture, an ``xfail`` mark on a test that
  passes): the gate passes, as the ruling on the observed facts says.

The vitest cases replay reports that real vitest 5.1.0 wrote for each source (captured on 2026-11-28 from the
offline npm cache; the hostname, the timestamp and the times are rewritten). jest and Playwright are not in the
offline cache, so their cases are parser-shape pins: the ``<skipped/>`` element of the captured reports of
tests/fixtures/testdiet/reports (jest.xml, playwright.xml) on the renamed test.
"""

from __future__ import annotations

import itertools
import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import pytest

from jacked.testdiet import history, listing, privacy, record, renamefacts, store, tree
from jacked.testdiet.idset import IdSet, Sides, id_set
from jacked.testdiet.junit import read_junit
from jacked.testdiet.ledger_model import LedgerPlace
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import git, hermetic_git, make_case, make_repo, store_run
from tests._testdiet_captures import PRINT, REPLAY, Step, captured, live_mismatches, stale_scenarios
from tests.unit.test_testdiet_collect import invoke
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, make_ledger, make_row
from tests.unit.test_testdiet_renamegate import PROTECTED, gate_line, missing_run, no_pass, other_cases

PASSED, SKIPPED = "1 case (1 passed)", "1 case (1 skipped)"


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


@pytest.fixture
def top(tmp_path, monkeypatch) -> Path:
    hermetic_git(tmp_path, monkeypatch)
    found = tree.work_tree_top(make_repo(tmp_path / "repo"))
    monkeypatch.chdir(found)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    return found


#: The command SHAs of the gate runs and of the collections that the tests write straight into the store.
RUN_SHA, LIST_SHA = "a7" * 32, "b8" * 32
#: The order of the runs that the tests write: each run is newer than the run before it.
_ORDER = itertools.count()


def _commit(top: Path, files: Mapping[str, bytes]) -> TreeId:
    """Write ``files``, commit every change, and return the tree identity of the new commit (a clean tree)."""
    for name, data in files.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(data)
    git(top, "add", "-A")
    git(top, "commit", "-q", "--allow-empty", "-m", "a side")
    commit, tree_hash = git(top, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    return TreeId(commit=commit, tree=tree_hash, clean=True)


def _run(top: Path, files: Mapping[str, bytes], runner: str, report: bytes, code: int = 0) -> str:
    """Commit ``files``, and write the full gate run of that tree with the cases of ``report`` into the store.

    The cases come from ``read_junit``, as in ``jacked tests run``.
    test_a_direct_record_is_the_record_of_the_command proves that the two records are equal.
    """
    at = _commit(top, files)
    path = top.parent / "report.xml"
    path.write_bytes(report)
    order = next(_ORDER)
    return store_run(tree.store_dir(top), f"20261128T{12 + order // 3600:02d}{order // 60 % 60:02d}{order % 60:02d}",
                     exit_code=code, tests=read_junit([path], root=top, runner=runner).tests, tree=at.tree,
                     commit=at.commit, command_sha=RUN_SHA, runner=runner)


def _collect(top: Path, files: Mapping[str, bytes], runner: str, text: str) -> str:
    """Commit ``files`` (when there are some), and write the collection of ``text`` on HEAD into the store.

    The IDs come from ``listing.ids_from_listing``, as in ``jacked tests collect``.
    """
    if files:
        at = _commit(top, files)
    else:
        commit, tree_hash = git(top, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
        at = TreeId(commit=commit, tree=tree_hash, clean=True)
    found = store.Collection(id=history.new_run_id(), created=record.now_utc(), runner=runner, folder=".",
                             command_sha=LIST_SHA, tree=at,
                             ids=tuple(sorted(listing.ids_from_listing(runner, text, root=top))))
    store.write_collection(tree.store_dir(top), found)
    return found.id


def _lines(top: Path, refs: tuple[str, str], old: str, new: str, gate: str | None = None) -> list[tuple[str | None, str]]:
    """The lines of the ID check for a protected retain row that renames ``old`` to ``new`` between the two refs.

    ``gate`` is the gate_command_sha of the ledger: the command of the gate runs that give the facts of a side whose
    ref is a collection.
    """
    store = tree.store_dir(top)
    sides = Sides(before=id_set(store, refs[0]), after=id_set(store, refs[1]))
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2, renamed_to=[new],
                   protected=PROTECTED)
    place = LedgerPlace(store=store, ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    ledger = make_ledger(None, [row], **({} if gate is None else {"gate_command_sha": gate}))
    return [(p.row, p.text) for p in reconcile(sides, ledger, 2, place)]


def _command_of(top: Path, run_id: str) -> str:
    return store.run_meta(store.read_runs(tree.store_dir(top)), run_id).command_sha


# --------------------------------------------------------------------------- pytest

#: The files of each side beside the test file: a test that always runs (so a side never has no test), a fixture,
#: and a module that sets a skip mark.
BESIDE = {
    "tests/test_keep.py": b"def test_keep():\n    assert True\n",
    "tests/conftest.py": b"import pytest\n\n\n@pytest.fixture\ndef db():\n    return 1\n",
    "tests/marks.py": b"import pytest\n\npytestmark = pytest.mark.skip\n",
}
CHECK = b"def check(x):\n    return True\n\n\n"
LOGIN = b"def test_login():\n    assert check('a') is True\n"
SIGN_IN = b"def test_sign_in():\n    assert check('a') is True\n"
CLASS_LOGIN = b"class TestAuth:\n    def test_login(self):\n        assert check('a') is True\n"
CLASS_SIGN_IN = b"class TestAuth:\n    def test_sign_in(self):\n        assert check('a') is True\n"
MODULE = ("tests/test_auth.py::test_login", "tests/test_auth.py::test_sign_in")
IN_CLASS = ("tests/test_auth.py::TestAuth::test_login", "tests/test_auth.py::TestAuth::test_sign_in")
IMPORT = b"import pytest\n\n"
OTHER_TEST = b"def test_other():\n    assert 2\n\n\n"

#: name: (the source before, the source after, (the old ID, the new ID)). The function is the same on both sides;
#: its context skips it, so the after run shows the new test as skipped.
SKIPPED_BY_CONTEXT = {
    "class-skip": (CHECK + CLASS_LOGIN, IMPORT + CHECK + b"@pytest.mark.skip\n" + CLASS_SIGN_IN, IN_CLASS),
    "module-pytestmark": (CHECK + LOGIN, IMPORT + b"pytestmark = pytest.mark.skip\n\n" + CHECK + SIGN_IN, MODULE),
    "class-pytestmark": (CHECK + CLASS_LOGIN,
                         IMPORT + CHECK + b"class TestAuth:\n    pytestmark = [pytest.mark.skip]\n\n"
                         b"    def test_sign_in(self):\n        assert check('a') is True\n", IN_CLASS),
    "module-pytestmark-added": (CHECK + LOGIN, IMPORT + b"pytestmark = []\npytestmark += [pytest.mark.skip]\n\n"
                                + CHECK + SIGN_IN, MODULE),
    "class-base-with-a-skip-mark": (CHECK + CLASS_LOGIN,
                                    IMPORT + CHECK + b"class Base:\n    pytestmark = [pytest.mark.skip]\n\n\n"
                                    + CLASS_SIGN_IN.replace(b"TestAuth:", b"TestAuth(Base):"), IN_CLASS),
    "if-condition": (IMPORT + b"A = False\nif A:\n    pytestmark = pytest.mark.skip\n\n" + CHECK + LOGIN,
                     IMPORT + b"A = False\nif not A:\n    pytestmark = pytest.mark.skip\n\n" + CHECK + SIGN_IN, MODULE),
    "tuple-target": (CHECK + LOGIN, IMPORT + b"(pytestmark, _) = (pytest.mark.skip, 0)\n\n" + CHECK + SIGN_IN,
                     MODULE),
    "import-alias": (CHECK + LOGIN, b"from marks import pytestmark\n\n" + CHECK + SIGN_IN, MODULE),
    "with-block": (CHECK + LOGIN, b"import contextlib\n\n" + IMPORT + b"with contextlib.nullcontext():\n"
                   b"    pytestmark = pytest.mark.skip\n\n" + CHECK + SIGN_IN, MODULE),
    "globals-key": (CHECK + LOGIN, IMPORT + b"globals()['pytestmark'] = pytest.mark.skip\n\n" + CHECK + SIGN_IN,
                    MODULE),
    "star-import": (CHECK + LOGIN, b"from marks import *\n\n" + CHECK + SIGN_IN, MODULE),
    "built-name": (CHECK + LOGIN, IMPORT + b"exec('pytest' + 'mark = pytest.mark.skip')\n\n" + CHECK + SIGN_IN,
                   MODULE),
    "autouse-fixture": (CHECK + LOGIN, IMPORT + b"\n@pytest.fixture(autouse=True)\ndef _off():\n"
                        b"    pytest.skip('off')\n\n\n" + CHECK + SIGN_IN, MODULE),
}

#: name: (the source before, the source after, (the old ID, the new ID)). The run of the after tree does not show
#: the new test at all.
NOT_RUN_BY_CONTEXT = {
    "if-branch-that-is-false": (CHECK + LOGIN, b"import sys\n\n" + CHECK + b"if sys.version_info >= (99, 0):\n"
                                b"    def test_sign_in():\n        assert check('a') is True\n", MODULE),
    "class-base-that-is-not-a-test": (CHECK + CLASS_LOGIN,
                                      CHECK + b"class Base:\n    __test__ = False\n\n\n"
                                      + CLASS_SIGN_IN.replace(b"TestAuth:", b"TestAuth(Base):"), IN_CLASS),
}

#: name: (the source before, the source after, (the old ID, the new ID)). The runs show the same cases, so the gate
#: passes: a change of an import, a helper, a harmless base class or fixture, or another test is not a change of the
#: renamed test. "class-xfail" is the documented limit: the one mark that the runs cannot show while the test passes.
SAME_CASES = {
    "plain-rename": (CHECK + LOGIN, CHECK + SIGN_IN, MODULE),
    "class-base": (CHECK + CLASS_LOGIN, CHECK + b"class Base:\n    LIMIT = 1\n\n\n"
                   + CLASS_SIGN_IN.replace(b"TestAuth:", b"TestAuth(Base):"), IN_CLASS),
    "module-pytestmark-usefixtures": (CHECK + LOGIN, IMPORT + b"pytestmark = []\npytestmark += "
                                      b"[pytest.mark.usefixtures('db')]\n\n" + CHECK + SIGN_IN, MODULE),
    "class-pytestmark-usefixtures": (CHECK + CLASS_LOGIN,
                                     IMPORT + CHECK + b"class TestAuth:\n    pytestmark = [pytest.mark.usefixtures("
                                     b"'db')]\n\n    def test_sign_in(self):\n        assert check('a') is True\n",
                                     IN_CLASS),
    "new-import": (CHECK + LOGIN, b"import os\n\nLIMIT = 3\n\n" + CHECK + SIGN_IN, MODULE),
    "helper-def": (CHECK + LOGIN, b"def helper():\n    return 3\n\n\n" + CHECK + SIGN_IN, MODULE),
    "helper-class": (CHECK + LOGIN, b"class Helper:\n    LIMIT = 2\n\n\n" + CHECK + SIGN_IN, MODULE),
    "harmless-autouse-fixture": (CHECK + LOGIN, IMPORT + b"\n@pytest.fixture(autouse=True)\ndef _on():\n"
                                 b"    yield\n\n\n" + CHECK + SIGN_IN, MODULE),
    # Another test of the file keeps its ID; only its decorator or its default value changes.
    "another-test-with-a-decorator": (OTHER_TEST + CHECK + LOGIN, b"def patch_everything():\n    return lambda f: f\n\n\n"
                                      b"@patch_everything()\n" + OTHER_TEST + CHECK + SIGN_IN, MODULE),
    "another-test-with-a-default": (OTHER_TEST + CHECK + LOGIN, b"def setup_db():\n    return 1\n\n\n"
                                    + OTHER_TEST.replace(b"()", b"(n=setup_db())") + CHECK + SIGN_IN, MODULE),
    "if-branch-that-is-true": (CHECK + LOGIN, b"import sys\n\n" + CHECK + b"if sys.version_info >= (3, 0):\n"
                               b"    LIMIT = 1\n    def test_sign_in():\n        assert check('a') is True\n",
                               MODULE),
    "class-rename-alone": (CHECK + b"class TestA:\n    def test_x(self):\n        assert check('a') is True\n",
                           CHECK + b"class TestB:\n    def test_x(self):\n        assert check('a') is True\n",
                           ("tests/test_auth.py::TestA::test_x", "tests/test_auth.py::TestB::test_x")),
    # A documented limit (the lead's ruling): an xfail mark on an enclosing class over a test that passes. pytest
    # records the case as passed, so the runs show no difference. An xfail mark on the test itself is a body change.
    "class-xfail": (CHECK + CLASS_LOGIN, IMPORT + CHECK + b"@pytest.mark.xfail\n" + CLASS_SIGN_IN, IN_CLASS),
}


#: F3 of the review: the old test passed in no case, so the runs cannot show its context, and the gate asks for the
#: approval. A conditional skip that becomes an unconditional skip, and an xfail (JUnit: skipped) kept as an xfail.
FAILING_CHECK = b"def check(x):\n    return False\n\n\n"
NO_PASS_BEFORE = {
    "skip-to-skip": (IMPORT + b"pytestmark = pytest.mark.skipif(True, reason='off')\n\n" + CHECK + LOGIN,
                     IMPORT + b"pytestmark = pytest.mark.skip\n\n" + CHECK + SIGN_IN, MODULE),
    "xfail-to-xfail": (IMPORT + b"pytestmark = pytest.mark.xfail\n\n" + FAILING_CHECK + LOGIN,
                       IMPORT + b"pytestmark = [pytest.mark.xfail(strict=False)]\n\n" + FAILING_CHECK + SIGN_IN,
                       MODULE),
}
PARAMETRIZE_HEAD = IMPORT + CHECK + b"@pytest.mark.parametrize('n', [{cases}])\nclass TestAuth:\n"
#: The rename of case [1] keeps its cases; case [2] is gone with no row.
PARAMETRIZE = (PARAMETRIZE_HEAD.replace(b"{cases}", b"1, 2") + b"    def test_login(self, n):\n        assert check('a') is True\n",
               PARAMETRIZE_HEAD.replace(b"{cases}", b"1") + b"    def test_sign_in(self, n):\n        assert check('a') is True\n")
RUN_ARGS = ("-q", "-p", "no:cacheprovider", "-p", "no:randomly", "--junitxml={junit}", "tests")
LIST_ARGS = ("--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", "tests")


def _pair(before: bytes, after: bytes) -> list[Step]:
    return [Step({**BESIDE, "tests/test_auth.py": before}, RUN_ARGS), Step({"tests/test_auth.py": after}, RUN_ARGS)]


def _collection_pair(before: bytes, after: bytes) -> list[Step]:
    """A gate run and a collection of each tree."""
    return [Step({**BESIDE, "tests/test_auth.py": before}, RUN_ARGS), Step({}, LIST_ARGS, "stdout"),
            Step({"tests/test_auth.py": after}, RUN_ARGS), Step({}, LIST_ARGS, "stdout")]


#: name: the steps of its capture (tests/fixtures/testdiet/capture_runs.py).
CAPTURE_SCENARIOS = {
    **{name: _pair(before, after) for name, (before, after, _) in
       {**SKIPPED_BY_CONTEXT, **NOT_RUN_BY_CONTEXT, **SAME_CASES, **NO_PASS_BEFORE}.items()},
    "parametrize-drop": _pair(*PARAMETRIZE),
    "collection-plain-rename": _collection_pair(*SAME_CASES["plain-rename"][:2]),
    "collection-module-pytestmark": _collection_pair(*SKIPPED_BY_CONTEXT["module-pytestmark"][:2]),
    # The after tree has a collection and no gate run.
    "collection-no-gate-run": [Step({**BESIDE, "tests/test_auth.py": SAME_CASES["plain-rename"][0]}, RUN_ARGS),
                               Step({}, LIST_ARGS, "stdout"),
                               Step({"tests/test_auth.py": SAME_CASES["plain-rename"][1]}, LIST_ARGS, "stdout")],
}


def _replay(top: Path, name: str) -> list[str]:
    """Replay each step of the scenario ``name`` from its capture: commit its files, then write the gate run or the
    collection of that tree into the store. Return the ref of each step."""
    refs = []
    for step, (path, code) in zip(CAPTURE_SCENARIOS[name], captured("rename_facts", name)):
        if step.out == "junit":
            refs.append(_run(top, step.files, "pytest", path.read_bytes(), code))
        else:
            refs.append(_collect(top, step.files, "pytest", path.read_text(encoding="utf-8")))
    return refs


def _pytest_lines(top: Path, name: str, ids: tuple[str, str]):
    return _lines(top, tuple(_replay(top, name)), *ids)


def test_the_captures_are_the_runs_of_these_scenarios():
    assert stale_scenarios("rename_facts", CAPTURE_SCENARIOS) == []


@pytest.mark.parametrize("name", ["class-skip", "if-branch-that-is-false", "class-xfail",
                                  "collection-module-pytestmark"])
def test_live_real_pytest_gives_the_captured_cases(tmp_path, name):
    # The live contract test: one scenario of each behavior (a skip from the context, a test that the context does
    # not run, the xfail limit, a collection) runs real pytest, and its cases are the cases of the capture.
    assert live_mismatches("rename_facts", CAPTURE_SCENARIOS, [name], tmp_path) == []


@pytest.mark.parametrize("name", sorted(SKIPPED_BY_CONTEXT))
def test_a_context_that_skips_the_renamed_test_is_a_difference_that_the_runs_show(top, name):
    old, new = SKIPPED_BY_CONTEXT[name][2]
    assert _pytest_lines(top, name, (old, new)) == [("R001", gate_line(old, new, other_cases(PASSED, SKIPPED)))]


@pytest.mark.parametrize("name", sorted(NOT_RUN_BY_CONTEXT))
def test_a_context_that_stops_the_run_of_the_renamed_test_is_a_difference_that_the_runs_show(top, name):
    old, new = NOT_RUN_BY_CONTEXT[name][2]
    found = _pytest_lines(top, name, (old, new))
    assert ("R001", gate_line(old, new, other_cases(PASSED, "no case"))) in found, found


@pytest.mark.parametrize("name", sorted(NO_PASS_BEFORE))
def test_an_old_test_with_no_passing_case_needs_the_approval(top, name):
    old, new = NO_PASS_BEFORE[name][2]
    assert _pytest_lines(top, name, (old, new)) == [("R001", gate_line(old, new, no_pass("1 case (1 skipped)")))]


def test_a_parametrize_case_that_a_class_drops_is_a_removal_of_its_id(top):
    # The rename of case [1] keeps its cases; case [2] is gone with no row, so the ID accounting refuses the batch.
    old, new = "tests/test_auth.py::TestAuth::test_login[1]", "tests/test_auth.py::TestAuth::test_sign_in[1]"
    found = _pytest_lines(top, "parametrize-drop", (old, new))
    assert not any("renames the protected test" in text for _, text in found), found
    assert any("tests/test_auth.py::TestAuth::test_login[2]" in text for _, text in found), found


@pytest.mark.parametrize("name", sorted(SAME_CASES))
def test_a_change_beside_the_renamed_test_that_the_runs_do_not_show_passes(top, name):
    assert _pytest_lines(top, name, SAME_CASES[name][2]) == []


# --------------------------------------------------------------------------- script runners, from their reports

#: The kept file of each script runner: a gate whose only test is skipped has no data, so each side has a test
#: that passes beside the renamed test, as a real gate does.
KEEP = {"vitest": "src/keep.test.js", "jest": "src/keep.test.js", "playwright": "tests/keep.spec.js"}


def _report_lines(top: Path, runner: str, sides: tuple[tuple[bytes, bytes], tuple[bytes, bytes]],
                  path: str, ids: tuple[str, str]):
    """Each side: (the source of ``path``, the report that the runner wrote for it, with the kept file)."""
    runs = [_run(top, {path: source, KEEP[runner]: b"// a kept test\n"}, runner, xml) for source, xml in sides]
    return _lines(top, (runs[0], runs[1]), *ids)


VITEST_HEAD = b'import { test, expect, describe } from "vitest";\nconst check = () => true;\n'
VITEST_AUTH = b'describe{mod}("auth", () => {\n  test("{title}", () => { expect(check("a")).toBe(true); });\n});\n'
VITEST_OTHER = b'describe{mod}("other", () => {\n  test("other", () => { expect(1).toBe(1); });\n});\n'


def _vitest_source(title: bytes, auth: bytes = b"", other: bytes | None = None) -> bytes:
    text = VITEST_HEAD + VITEST_AUTH.replace(b"{mod}", auth).replace(b"{title}", title)
    return text if other is None else text + VITEST_OTHER.replace(b"{mod}", other)


def _vitest_report(cases: list[tuple[str, bool]]) -> bytes:
    """The report of real vitest 5.1.0 for the cases (title path, skipped) and the kept file, with its rewritten fields.

    Real vitest writes one testsuite for each file (captured with src/keep.test.js beside src/auth.test.js).
    """
    skipped = sum(1 for _, skip in cases if skip)
    body = "".join(f'        <testcase classname="src/auth.test.js" name="{name}" time="0">\n'
                   + ("            <skipped/>\n" if skip else "") + "        </testcase>\n" for name, skip in cases)
    suite = ('    <testsuite name="{file}" timestamp="2026-11-28T15:00:00.000Z" hostname="gate.example" tests="{n}" '
             'failures="0" errors="0" skipped="{skipped}" time="0">\n{body}    </testsuite>\n')
    keep = '        <testcase classname="src/keep.test.js" name="keeps" time="0">\n        </testcase>\n'
    return (f'<?xml version="1.0" encoding="UTF-8" ?>\n<testsuites name="vitest tests" tests="{len(cases) + 1}" '
            'failures="0" errors="0" time="0">\n'
            + suite.format(file="src/auth.test.js", n=len(cases), skipped=skipped, body=body)
            + suite.format(file="src/keep.test.js", n=1, skipped=0, body=keep)
            + "</testsuites>\n").encode("utf-8")


VITEST_IDS = ("src/auth.test.js > auth > logs in", "src/auth.test.js > auth > signs in")
#: name: (the after source, the cases of its real report, the reason of the gate line or None). The before side is
#: the test "logs in" in describe "auth", with the describe "other" beside it when the after side has it.
VITEST = {
    "describe-skip": (_vitest_source(b"signs in", b".skip"), [("auth &gt; signs in", True)],
                      other_cases(PASSED, SKIPPED)),
    "describe-todo": (_vitest_source(b"signs in", b".todo"), [("auth &gt; signs in", True)],
                      other_cases(PASSED, SKIPPED)),
    "only-on-another-describe": (_vitest_source(b"signs in", b"", b".only"),
                                 [("auth &gt; signs in", True), ("other &gt; other", False)],
                                 other_cases(PASSED, SKIPPED)),
    # An enclosing .only runs the renamed test and stops the others: the renamed test has the cases of the old one.
    "enclosing-only": (_vitest_source(b"signs in", b".only", b""),
                       [("auth &gt; signs in", False), ("other &gt; other", True)], None),
    "plain-rename": (_vitest_source(b"signs in"), [("auth &gt; signs in", False)], None),
}


@pytest.mark.parametrize("name", sorted(VITEST))
def test_a_vitest_describe_block_is_checked_by_what_the_real_report_shows(top, name):
    after, cases, why = VITEST[name]
    pair = b"other" in after
    before = (_vitest_source(b"logs in", b"", b"" if pair else None),
              _vitest_report([("auth &gt; logs in", False), *([("other &gt; other", False)] if pair else [])]))
    found = _report_lines(top, "vitest", (before, (after, _vitest_report(cases))), "src/auth.test.js", VITEST_IDS)
    old, new = VITEST_IDS
    assert found == ([] if why is None else [("R001", gate_line(old, new, why))]), found


def _jest_report(title: str, skipped: bool) -> bytes:
    """The shape of the captured jest-junit report (jest.xml): classname is empty, the file is an attribute."""
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name="jest tests" tests="2" failures="0" errors="0" '
            f'time="0.1">\n  <testsuite name="undefined" errors="0" failures="0" skipped="{int(skipped)}" '
            f'timestamp="2026-11-26T14:25:55" time="0.1" tests="1">\n    <testcase classname="" name="{title}" '
            f'time="0" file="src/auth.test.js">\n' + ("      <skipped/>\n" if skipped else "")
            + '    </testcase>\n  </testsuite>\n  <testsuite name="undefined" errors="0" failures="0" skipped="0" '
            'timestamp="2026-11-26T14:25:55" time="0.1" tests="1">\n    <testcase classname="" name="keeps" '
            'time="0" file="src/keep.test.js">\n    </testcase>\n  </testsuite>\n</testsuites>\n').encode("utf-8")


def _playwright_report(title: str, skipped: bool) -> bytes:
    """The shape of the captured Playwright report (playwright.xml)."""
    return (f'<testsuites id="" name="" tests="2" failures="0" skipped="{int(skipped)}" errors="0" time="0.1">\n'
            f'<testsuite name="tests/auth.spec.js" timestamp="2026-11-26T14:26:04.758Z" hostname="gate.example" '
            f'tests="1" failures="0" skipped="{int(skipped)}" time="0.01" errors="0">\n<testcase name="{title}" '
            f'classname="tests/auth.spec.js" time="0">\n' + ("<skipped>\n</skipped>\n" if skipped else "")
            + '</testcase>\n</testsuite>\n<testsuite name="tests/keep.spec.js" timestamp="2026-11-26T14:26:04.758Z" '
            'hostname="gate.example" tests="1" failures="0" skipped="0" time="0.01" errors="0">\n<testcase '
            'name="keeps" classname="tests/keep.spec.js" time="0">\n</testcase>\n</testsuite>\n</testsuites>\n'
            ).encode("utf-8")


JEST_SOURCE = b'{block}("auth", () => {\n  test("{title}", () => {\n    expect(check("a")).toBe(true);\n  });\n});\n'
PLAYWRIGHT_SOURCE = (b"const { test, expect } = require('@playwright/test');\n\n{block}('auth', () => {\n"
                     b"  test('{title}', async ({ page }) => {\n    await expect(page).toHaveTitle('a');\n  });\n});\n")


@pytest.mark.parametrize("block", ["xdescribe", "describe.skip"])
def test_a_jest_describe_that_skips_the_renamed_test_is_a_difference_parser_shape(top, block):
    def source(name: bytes, title: bytes) -> bytes:
        return JEST_SOURCE.replace(b"{block}", name).replace(b"{title}", title)
    ids = ("src/auth.test.js > logs in", "src/auth.test.js > signs in")
    found = _report_lines(top, "jest", ((source(b"describe", b"logs in"), _jest_report("logs in", False)),
                                        (source(block.encode(), b"signs in"), _jest_report("signs in", True))),
                          "src/auth.test.js", ids)
    assert found == [("R001", gate_line(*ids, other_cases(PASSED, SKIPPED)))], found


def test_a_playwright_describe_skip_of_the_renamed_test_is_a_difference_parser_shape(top):
    def source(name: bytes, title: bytes) -> bytes:
        return PLAYWRIGHT_SOURCE.replace(b"{block}", name).replace(b"{title}", title)
    ids = ("tests/auth.spec.js › auth › logs in", "tests/auth.spec.js › auth › signs in")
    found = _report_lines(top, "playwright",
                          ((source(b"test.describe", b"logs in"), _playwright_report("auth › logs in", False)),
                           (source(b"test.describe.skip", b"signs in"), _playwright_report("auth › signs in", True))),
                          "tests/auth.spec.js", ids)
    assert found == [("R001", gate_line(*ids, other_cases(PASSED, SKIPPED)))], found


# --------------------------------------------------------------------------- refs that are collections

def _tree(top: Path) -> str:
    return git(top, "rev-parse", "HEAD^{tree}")


@pytest.mark.parametrize("name", ["plain-rename", "module-pytestmark"])
def test_collection_refs_read_the_facts_from_the_gate_runs_of_both_trees(top, name):
    # The refs of the batch are collections, which have no test states. The facts of each side come from the newest
    # full gate run of exactly that tree, with the gate command of the ledger.
    old, new = {**SAME_CASES, **SKIPPED_BY_CONTEXT}[name][2]
    first, before, _, after = _replay(top, f"collection-{name}")
    found = _lines(top, (before, after), old, new, gate=_command_of(top, first))
    expected = [] if name == "plain-rename" else [("R001", gate_line(old, new, other_cases(PASSED, SKIPPED)))]
    assert found == expected, found


def test_collection_refs_with_no_gate_run_of_a_tree_fail_closed_and_name_the_fix(top):
    old, new = SAME_CASES["plain-rename"][2]
    first, before, after = _replay(top, "collection-no-gate-run")
    found = _lines(top, (before, after), old, new, gate=_command_of(top, first))
    assert found == [("R001", gate_line(old, new, missing_run("after", _tree(top))))], found


# --------------------------------------------------------------------------- nextest, parser shape

RS = (b'#[cfg(test)]\nmod tests {\n    fn check() -> bool {\n        true\n    }\n\n{tests}}\n')
RS_TEST = b"    {attrs}#[test]\n    fn {name}() {\n        assert!(check());\n    }\n\n"


def _rust(*tests: tuple[str, str]) -> bytes:
    body = b"".join(RS_TEST.replace(b"{attrs}", attrs.encode()).replace(b"{name}", name.encode())
                    for name, attrs in tests)
    return RS.replace(b"{tests}", body)


def _nextest_listing(tests: list[tuple[str, bool]]) -> bytes:
    """The form of the captured JSON listing (nextest_json.list.txt): each test with ignored and filter-match."""
    cases = {name: {"filter-match": {"reason": "ignored", "status": "mismatch"} if ignored else {"status": "matches"},
                    "ignored": ignored} for name, ignored in tests}
    return json.dumps({"rust-suites": {"sample": {"testcases": cases}}}, indent=1).encode("ascii")


def _nextest_report(names: list[str]) -> bytes:
    """The form of the captured nextest JUnit (nextest.xml): an #[ignore] test has no element at all."""
    body = "".join(f'        <testcase name="{name}" classname="sample" timestamp="2026-11-26T09:26:40.740-05:00" '
                   'time="0.018"/>\n' for name in names)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name="nextest-run" tests="{n}" skipped="0" '
            'failures="0" errors="0" uuid="3ffe13ab-6b71-494e-980d-c2bbfac17a52" timestamp="2026-11-26T09:26:40.739'
            '-05:00" time="0.5">\n    <testsuite name="sample" tests="{n}" skipped="0" errors="0" failures="0">\n'
            .replace("{n}", str(len(names))) + body + "    </testsuite>\n</testsuites>\n").encode("utf-8")


TOML = b'[package]\nname = "sample"\nversion = "0.1.0"\nedition = "2021"\n'
NEXTEST_IDS = ("sample tests::logs_in", "sample tests::signs_in")
#: name: (the tests before, the tests after (name, #[ignore]), what the after run shows, the reason of the line).
NEXTEST = {
    # The #[ignore] moves onto the renamed test: an attribute of the test itself is a part of its print.
    "ignore-moves-onto-the-renamed-test": ([("logs_in", False), ("keeps", True)],
                                           [("signs_in", True), ("keeps", False)], ["tests::keeps"],
                                           "the body of the new test is not the body of the old test apart from its "
                                           "name"),
    # The run does not show the new test (a filter of the nextest config, outside the source): not run.
    "not-run-after": ([("logs_in", False), ("keeps", False)], [("signs_in", False), ("keeps", False)],
                      ["tests::keeps"], other_cases(PASSED, "no case")),
    # The old test was #[ignore] (no case in the before run): it cannot be compared, so it needs the approval.
    "ignored-before": ([("logs_in", True), ("keeps", False)], [("signs_in", True), ("keeps", False)],
                       ["tests::keeps"], other_cases("no case", "no case")),
    "plain-rename": ([("logs_in", False), ("keeps", False)], [("signs_in", False), ("keeps", False)],
                     ["tests::signs_in", "tests::keeps"], None),
}


@pytest.mark.parametrize("name", sorted(NEXTEST))
def test_nextest_reads_the_facts_from_its_gate_runs_parser_shape(top, name):
    # nextest refs are collections (its JUnit omits each #[ignore] test). The facts come from the gate runs; a test
    # that a run does not show is "no case", which never equals a case that passed.
    then, now, shown, why = NEXTEST[name]
    refs = []
    for tests, ran in ((then, [f"tests::{n}" for n, ignored in then if not ignored]), (now, shown)):
        source = _rust(*((n, "#[ignore]\n    " if ignored else "") for n, ignored in tests))
        _run(top, {"Cargo.toml": TOML, "src/lib.rs": source}, "nextest", _nextest_report(ran))
        text = _nextest_listing([(f"tests::{n}", ignored) for n, ignored in tests]).decode("ascii")
        refs.append(_collect(top, {}, "nextest", text))
    found = [line for line in _lines(top, (refs[0], refs[1]), *NEXTEST_IDS, gate=RUN_SHA)
             if "renames the protected test" in line[1]]
    assert found == ([] if why is None else [("R001", gate_line(*NEXTEST_IDS, why))]), found


def _run_fields(top: Path, run_id: str) -> tuple:
    """The fields of a run that ``ids`` reads: its kind, verdict, runner, tree, counts and cases.

    The report time (``seconds_reported``) is not one of them.
    """
    meta = store.run_meta(store.read_runs(tree.store_dir(top)), run_id)
    return (meta.kind, meta.verdict, meta.runner, meta.tree.tree, meta.counts,
            history.load_tests(tree.store_dir(top), run_id).tests)


def _collection_fields(top: Path, collection_id: str) -> tuple:
    found = store.read_collection(tree.store_dir(top), collection_id)
    return found.runner, found.folder, found.tree.tree, found.ids


@pytest.mark.parametrize("runner", ["pytest", "nextest"])
def test_a_direct_record_is_the_record_of_the_command(top, runner):
    # _run and _collect write the records straight into the store. This pins them to the records of jacked tests
    # run and jacked tests collect on the same tree: the same IDs, cases, states and files.
    if runner == "pytest":
        steps = CAPTURE_SCENARIOS["collection-module-pytestmark"]
        (report, code), (listed, _) = [(path.read_bytes(), kept) for path, kept in
                                       captured("rename_facts", "collection-module-pytestmark")[:2]]
        _commit(top, steps[0].files)
    else:
        code = 0
        report, listed = _nextest_report(["tests::logs_in"]), _nextest_listing([("tests::logs_in", False),
                                                                                ("tests::keeps", True)])
        _commit(top, {"Cargo.toml": TOML, "src/lib.rs": _rust(("logs_in", ""), ("keeps", "#[ignore]\n    "))})
    fixed = top.parent / "captured"
    fixed.write_bytes(report)
    ran = invoke("run", "--kind", "full", "--runner", runner, "--", *REPLAY, str(fixed), "{junit}", str(code))
    assert ran.exit_code == 0, ran.stderr
    command_run = next(history.iter_runs(tree.store_dir(top))).id
    first, second = _run_fields(top, command_run), _run_fields(top, _run(top, {}, runner, report, code))
    assert first == second and first[-1], (first, second)
    fixed.write_bytes(listed)
    collected = invoke("collect", "--runner", runner, "--", *PRINT, str(fixed), "0")
    assert collected.exit_code == 0, collected.stderr
    first = _collection_fields(top, collected.stdout.splitlines()[-1])
    second = _collection_fields(top, _collect(top, {}, runner, listed.decode("utf-8")))
    assert first == second and first[-1], (first, second)


# --------------------------------------------------------------------------- the gate run of a collection side

GATE_SHA = "e5" * 32
TREE_A, TREE_B = "a1" * 20, "b2" * 20


def _collection_side(tree_hash: str) -> IdSet:
    return IdSet(ids=Counter({"tests/test_a.py::test_a": 1}), tree=TreeId(commit="c3" * 20, tree=tree_hash, clean=True),
                 command_sha="f0" * 32, states=None, files=frozenset(), runner="pytest")


def _gate_run(store_path: Path, when: str, *, state: str = "passed", **over) -> str:
    over.setdefault("exit_code", 0)
    over.setdefault("tree", TREE_A)
    over.setdefault("command_sha", GATE_SHA)
    return store_run(store_path, when, tests=[make_case("tests/test_a.py::test_a", "tests/test_a.py", 1.0, state)],
                     **over)


#: name: (the runs of the store, oldest first, as store_run options; the facts of TREE_A or None)
SELECTION = {
    "a-passing-run": ([{}], Counter({"passed": 1})),
    "another-tree": ([{"tree": TREE_B}], None),
    "another-command": ([{"command_sha": "f1" * 32}], None),
    "a-targeted-run": ([{"kind": "targeted"}], None),
    "a-tree-with-changes": ([{"clean": False}], None),
    "a-newer-run-that-failed": ([{}, {"exit_code": 1, "state": "failed"}], None),
    "a-newer-run-that-passed": ([{"exit_code": 1, "state": "failed"}, {"state": "skipped", "extra": True}],
                                Counter({"skipped": 1})),
}


@pytest.mark.parametrize("name", sorted(SELECTION))
def test_the_facts_of_a_collection_side_come_from_the_newest_full_gate_run_of_exactly_its_tree(tmp_path, name):
    store_path = tmp_path / "store"
    runs, expected = SELECTION[name]
    for index, over in enumerate(runs):
        over = dict(over)
        if over.pop("extra", False):
            # A run of only skipped tests has no data: a test that passes beside it, as in a real gate.
            store_run(store_path, f"2026112{index}T090000", exit_code=0, tree=TREE_A, command_sha=GATE_SHA,
                      tests=[make_case("tests/test_a.py::test_a", "tests/test_a.py", 1.0, "skipped"),
                             make_case("tests/test_b.py::test_b", "tests/test_b.py", 1.0, "passed")])
            continue
        _gate_run(store_path, f"2026112{index}T090000", **over)
    facts = renamefacts.Facts(store_path, store.read_runs(store_path), GATE_SHA)
    found, why = facts.of(_collection_side(TREE_A), "after")
    if expected is None:
        assert found is None and why.startswith("the ref of the after side is a collection"), why
    else:
        assert why == "" and found["tests/test_a.py::test_a"] == expected, found


def test_a_ledger_with_no_gate_command_has_no_gate_run_for_a_collection_side(tmp_path):
    store_path = tmp_path / "store"
    _gate_run(store_path, "20261120T090000")
    found, why = renamefacts.Facts(store_path, store.read_runs(store_path), None).of(_collection_side(TREE_A),
                                                                                    "before")
    assert found is None and why.startswith("the ref of the before side is a collection"), why
