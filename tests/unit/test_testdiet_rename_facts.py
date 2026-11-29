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
from collections.abc import Mapping
from pathlib import Path

import pytest

from jacked.testdiet import history, listing, privacy, record, store, tree
from jacked.testdiet.idset import Sides, id_set
from jacked.testdiet.junit import read_junit
from jacked.testdiet.ledger_model import LedgerPlace
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import git, hermetic_git, make_repo, store_run
from tests._testdiet_captures import Step, captured, live_mismatches, stale_scenarios
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, make_ledger, make_row
from tests.unit.test_testdiet_renamegate import PROTECTED, gate_line, no_pass, other_cases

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
                     commit=at.commit, command_sha=RUN_SHA, runner=runner, interrupted=False)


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


@pytest.mark.live_tool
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
