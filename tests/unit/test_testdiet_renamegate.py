"""The rename gate of a protected test (ruling 54): one truth table, each runner, through the real ID check.

A row that is not a cut row and that renames a protected test needs the
approval of a cut (the status proposed), unless the new test is the old test
apart from its name: the same body (the function or the callback with its
name removed), and the same cases in the runs of the batch (the count of the
cases and the state of each one). Each case makes a real git repository with
the before and the after tree of a batch, the two sides of the batch with the
ID shapes of the captured reports of each runner (tests/fixtures/testdiet),
and runs ``reconcile``, the ID check of ``jacked tests ids``. The context of a
test (marks, fixtures, describe blocks) is pinned through real runs in
tests/unit/test_testdiet_rename_facts.py.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from jacked.testdiet import baseline, ledger_rows, loss_braces, loss_scan, privacy, renamegate
from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import LedgerPlace, file_of
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import git, hermetic_git, make_repo, repo_shape, shape_store, shape_top
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_collect import (
    SUBTRACTS,
    apply_batch,
    check_ids,
    collect_id,
    commit_all,
    invoke,
    ledger_file,
    read_ledger,
    start,
    write_ledger,
)
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, make_ledger, make_row, make_world, prove

APPROVAL = ("a rename of a protected test that changes more than its name needs the approval of a cut, so give the "
            "row the status proposed and keep the test as it is")
BODY = "the body of the new test is not the body of the old test apart from its name"
UNREADABLE = "the tool cannot read both bodies, so it cannot show that the body is the same"
#: A side whose ref is a collection with no gate run of its tree (the reason names the tree, so the test makes it).
COLLECTIONS = "collections"


def missing_run(side: str, tree_hash: str) -> str:
    """The reason of the gate line for a side whose ref is a collection with no gate run of its tree."""
    return (f"the ref of the {side} side is a collection, which shows no test states, and the newest full gate run of "
            f"its tree {tree_hash[:12]} with the gate command of the ledger is missing or did not pass: run the gate on "
            "that tree with jacked tests run --kind full, then run ids again")


def no_pass(then: str) -> str:
    """The reason of the gate line for an old test with no case that passed (F3 of the review)."""
    return f"the old test did not pass in the runs of the batch ({then}), so the runs cannot show its context"


def other_cases(then: str, now: str) -> str:
    """The reason of the gate line for runs that show other cases, for example ``1 case (1 passed)``."""
    return f"the runs of the batch show other cases: {then} for the old test and {now} for the new test"


def gate_line(old: str, new: str, why: str) -> str:
    return f"the row renames the protected test {old} to {new}, and {why}: {APPROVAL}"


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


# --------------------------------------------------------------------------- the sources of each runner

PY_OLD = b"def test_login():\n    assert check('a') is True\n"
PY = {
    "same": b"def test_sign_in():\n    assert check('a') is True\n",
    # The change is outside the body and is not a skip: a new argument (a fixture), which the function AST holds.
    "other": b"def test_sign_in(monkeypatch):\n    assert check('a') is True\n",
    "unreadable": b"def test_sign_in(:\n    assert check('a') is True\n",
}

JS_OLD = b'test("logs in", () => {\n  expect(check("a")).toBe(true);\n});\n'
JS = {
    "same": b'test("signs in", () => {\n  expect(check("a")).toBe(true);\n});\n',
    # The change is outside the callback for vitest (a .skip) and inside it for jest.
    "other-vitest": b'test.skip("signs in", () => {\n  expect(check("a")).toBe(true);\n});\n',
    "other-jest": b'test("signs in", () => {\n  expect(check("a")).toBe(false);\n});\n',
    # Two tests with the new title: the tool cannot say which one is the new test.
    "unreadable": (b'describe("a", () => {\n  test("signs in", () => {\n    expect(check("a")).toBe(true);\n  });\n'
                   b'});\ndescribe("b", () => {\n  test("signs in", () => {\n    expect(check("a")).toBe(true);\n'
                   b'  });\n});\n'),
}

PW_OLD = b"test('logs in', async ({ page }) => {\n  await expect(page).toHaveTitle('a');\n});\n"
PW = {
    "same": b"test('signs in', async ({ page }) => {\n  await expect(page).toHaveTitle('a');\n});\n",
    "other": b"test.fixme('signs in', async ({ page }) => {\n  await expect(page).toHaveTitle('a');\n});\n",
    # A block comment that does not close: the scan of the file is not sure.
    "unreadable": b"test('signs in', async ({ page }) => {\n  await expect(page).toHaveTitle('a');\n});\n/* open\n",
}

GO_MOD = b"module example.com/sample\n\ngo 1.22\n"
GO_OLD = (b'package calc\n\nimport "testing"\n\nfunc TestLogin(t *testing.T) {\n\tif !check("a") {\n'
          b'\t\tt.Fatal("no")\n\t}\n}\n')
GO = {
    "same": GO_OLD.replace(b"TestLogin", b"TestSignIn"),
    "other": GO_OLD.replace(b"TestLogin", b"TestSignIn").replace(b'check("a")', b'check("b")'),
}

RS_TOML = b'[package]\nname = "sample"\nversion = "0.1.0"\nedition = "2021"\n'
RS_OLD = b"#[cfg(test)]\nmod tests {\n    #[test]\n    fn logs_in() {\n        assert!(check(\"a\"));\n    }\n}\n"
RS = {
    "same": RS_OLD.replace(b"logs_in", b"signs_in"),
    # The change is outside the body and is not a skip: a #[should_panic] attribute.
    "other": RS_OLD.replace(b"logs_in", b"signs_in").replace(b"#[test]\n", b"#[test]\n    #[should_panic]\n"),
    # Two functions with the new name in two modules: the tool cannot say which one is the new test.
    "unreadable": RS_OLD.replace(b"logs_in", b"signs_in") + (
        b"#[cfg(test)]\nmod more {\n    #[test]\n    fn signs_in() {\n        assert!(check(\"a\"));\n    }\n}\n"),
}

#: runner: (the file, the extra files of the tree, the old ID, the new ID, the source before)
RUNNERS = {
    "pytest": ("tests/test_auth.py", {}, "tests/test_auth.py::test_login", "tests/test_auth.py::test_sign_in", PY_OLD),
    "vitest": ("src/auth.test.js", {}, "src/auth.test.js > logs in", "src/auth.test.js > signs in", JS_OLD),
    "jest": ("src/auth.test.js", {}, "src/auth.test.js > logs in", "src/auth.test.js > signs in", JS_OLD),
    "playwright": ("tests/auth.spec.js", {}, "tests/auth.spec.js › logs in", "tests/auth.spec.js › signs in",
                   PW_OLD),
    "go": ("calc/calc_test.go", {"go.mod": GO_MOD}, "example.com/sample/calc.TestLogin",
           "example.com/sample/calc.TestSignIn", GO_OLD),
    "nextest": ("src/lib.rs", {"Cargo.toml": RS_TOML}, "sample tests::logs_in", "sample tests::signs_in", RS_OLD),
}


def _after(runner: str, case: str) -> bytes:
    sources = {"pytest": PY, "vitest": JS, "jest": JS, "playwright": PW, "go": GO, "nextest": RS}[runner]
    key = case
    if case == "other" and runner in ("vitest", "jest"):
        key = f"other-{runner}"
    return sources[key]


PASSES = "passes"
PASSED = Counter({"passed": 1})
#: How the two sides show the cases of the test: (before, after, the reason of the gate line). A side of None is a
#: collection, which has no states. "same" is a run whose new test has the cases of the old test.
FACTS = {
    "same": (PASSED, PASSED, None),
    "skipped": (PASSED, Counter({"skipped": 1}), other_cases("1 case (1 passed)", "1 case (1 skipped)")),
    "two-cases": (PASSED, Counter({"passed": 2}), other_cases("1 case (1 passed)", "2 cases (2 passed)")),
    # F3 of the review: an old test with no case that passed (skipped, or an xfail, which JUnit shows as skipped)
    # cannot show its context, so the same states on both sides prove nothing.
    "skipped-before": (Counter({"skipped": 1}), Counter({"skipped": 1}), no_pass("1 case (1 skipped)")),
    "failed-before": (Counter({"failed": 1}), Counter({"failed": 1}), no_pass("1 case (1 failed)")),
    "collections": (None, None, COLLECTIONS),
}
#: The refs of each runner: nextest has collections only (its JUnit omits #[ignore] tests), jest and go have runs
#: only (their listings omit skipped tests), and pytest, vitest and Playwright have both.
REFS = {runner: "collections" if runner == "nextest" else "same" for runner in RUNNERS}


def _table() -> list[tuple[str, str, bool, str, str | None]]:
    """(runner, source case, protected, facts, the reason of the gate line or None). Each reason is a new line."""
    rows = []
    for runner in RUNNERS:
        refs = REFS[runner]
        rows += [(runner, "same", True, refs, FACTS[refs][2]), (runner, "other", True, refs, BODY),
                 (runner, "unreadable", True, refs, UNREADABLE), (runner, "other", False, refs, None)]
        if refs == "same":
            rows += [(runner, "same", True, facts, FACTS[facts][2])
                     for facts in ("skipped", "two-cases", "skipped-before", "failed-before")]
        if runner in ("pytest", "vitest", "playwright"):
            rows.append((runner, "same", True, "collections", COLLECTIONS))
    return rows


TABLE = _table()
#: The rows of TABLE that need a git tree or the store: the path of the file of each runner (one row each, with the
#: facts of its refs), a side that is a collection, and a row that is not protected. The rule of each other row runs
#: on the sources in memory (test_the_gate_reason_of_a_protected_rename).
E2E = sorted({(runner, case, protected, facts, why) for runner, case, protected, facts, why in TABLE
              if (case == "same" and facts == REFS[runner]) or why == COLLECTIONS
              or (not protected and runner == "pytest")})


def _sources(runner: str, case: str) -> tuple[str, str, str, bytes, bytes]:
    """The file, the old ID, the new ID, the source before and the source after of ``runner`` and ``case``."""
    path, _, old, new, before = RUNNERS[runner]
    if runner == "go" and case == "unreadable":
        # A Go subtest: the ID names one case of a function, so the tool cannot read its body alone.
        return path, "example.com/sample/calc.TestLogin/one", "example.com/sample/calc.TestLogin/uno", before, \
            GO_OLD.replace(b"\n}\n", b"\n\t_ = 1\n}\n")
    return path, old, new, before, _after(runner, case)


@pytest.mark.parametrize("runner,case,facts,why", [(runner, case, facts, why) for runner, case, protected, facts, why
                                                   in TABLE if protected and why != COLLECTIONS])
def test_the_gate_reason_of_a_protected_rename(monkeypatch, runner, case, facts, why):
    # The rule of the gate on the two sources and the cases of the runs, in memory: no git, no store, no process.
    no_processes(monkeypatch)
    path, old, new, before, after = _sources(runner, case)
    then, now, _ = FACTS[facts]
    found = renamegate.gate_reason(renamegate.body_print(runner, old, path, before),
                                   renamegate.body_print(runner, new, path, after),
                                   lambda: renamegate.case_reason(then, now))
    assert found == why


def _repo(tmp_path, monkeypatch, runner: str, after: bytes):
    """A copy of the repository of (``runner``, ``after``): the before commit and the after commit of the test file.

    Each pair is built one time in a session (``repo_shape``). Returns the top and [c1, t1, c2, t2].
    """
    hermetic_git(tmp_path, monkeypatch)
    key = hashlib.sha256(runner.encode() + b"\0" + after).hexdigest()[:16]
    folder, trees = repo_shape(f"renamegate-{runner}-{key}", lambda dest: _build_pair(dest, runner, after))
    return shape_top(folder, tmp_path / "repo"), list(trees)


def _build_pair(top: Path, runner: str, after: bytes) -> list[str]:
    make_repo(top)
    path, extra, _, _, before = RUNNERS[runner]
    for name, data in {**extra, path: before}.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(data)
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "before")
    trees = [git(top, "rev-parse", "HEAD"), git(top, "rev-parse", "HEAD^{tree}")]
    (top / path).write_bytes(after)
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "after")
    return trees + [git(top, "rev-parse", "HEAD"), git(top, "rev-parse", "HEAD^{tree}")]


def _side(runner: str, test_id: str, commit: str, tree_hash: str, cases: Counter | None = PASSED) -> IdSet:
    """One side with the test ``test_id``: a run whose cases of it are ``cases``, or a collection when it is None."""
    files = frozenset({file_of(runner, test_id)} - {None})
    count = 1 if cases is None else sum(cases.values())
    states = None if cases is None else {test_id: baseline.state_of(tuple(sorted(cases.elements())))}
    return IdSet(ids=Counter({test_id: count}), tree=TreeId(commit=commit, tree=tree_hash, clean=True),
                 command_sha="f0" * 32, states=states, files=files, folder=".", runner=runner,
                 cases=None if cases is None else {test_id: cases})


@pytest.mark.parametrize("runner,case,protected,facts,why", E2E)
def test_the_rename_gate_of_a_protected_test(tmp_path, monkeypatch, runner, case, protected, facts, why):
    # The flow of reconcile on a real tree and the store: the file of each runner, a collection side, and a row that
    # is not protected. test_the_gate_reason_of_a_protected_rename holds the rule of each row of TABLE.
    _, old, new, _, after = _sources(runner, case)
    top, (c1, t1, c2, t2) = _repo(tmp_path, monkeypatch, runner, after)
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2, renamed_to=[new],
                   protected="security and access control" if protected else None)
    then, now, _ = FACTS[facts]
    sides = Sides(before=_side(runner, old, c1, t1, then), after=_side(runner, new, c2, t2, now), runs=())
    store = shape_store(top)
    place = LedgerPlace(store=store, ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    found = [(p.row, p.text) for p in reconcile(sides, make_ledger(None, [row]), 2, place)]
    if why == COLLECTIONS:
        why = missing_run("before", t1)
    if why is None:
        assert found == [], found
    else:
        # Two cases of one ID are also a count that the rename accounting reads; only the gate line is pinned here.
        assert [line for line in found if "renames the protected test" in line[1]] == [
            ("R001", gate_line(old, new, why))], found


def test_a_test_that_a_run_does_not_show_never_has_the_cases_of_the_old_test(tmp_path, monkeypatch):
    # Absent is never equal to absent: an old test that the before run does not show, or a new test that the after
    # run does not show, needs the approval.
    top, (c1, t1, c2, t2) = _repo(tmp_path, monkeypatch, "pytest", PY["same"])
    old, new = RUNNERS["pytest"][2], RUNNERS["pytest"][3]
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2, renamed_to=[new],
                   protected=PROTECTED)
    for then, now, why in ((PASSED, None, other_cases("1 case (1 passed)", "no case")),
                           (None, None, other_cases("no case", "no case"))):
        before = _side("pytest", old, c1, t1)
        after = _side("pytest", new, c2, t2)
        sides = Sides(before=replace(before, cases={} if then is None else before.cases),
                      after=replace(after, cases={} if now is None else after.cases), runs=())
        place = LedgerPlace(store=shape_store(top), ledger_dir=top / "docs" / "test-diet" / "run", top=top)
        found = renamegate.rename_problems(renamegate.GateRun(place, make_ledger(None, [row]), sides, 2),
                                           [("R001", row)])
        assert [(p.row, p.text) for p in found] == [("R001", gate_line(old, new, why))], found


def test_the_gate_builds_one_tree_lookup_for_each_tree(tmp_path, monkeypatch):
    # F5 of the review: _path_of built a new GitTreeLookup (one full git ls-tree) for each ID. A split row of a Go
    # test reads the before tree one time and the after tree for each new ID: one lookup for each tree is enough.
    _, _, old, new, _ = RUNNERS["go"]
    top, (c1, t1, c2, t2) = _repo(tmp_path, monkeypatch, "go", _after("go", "same"))
    built = []
    real = renamegate.GitTreeLookup
    monkeypatch.setattr(renamegate, "GitTreeLookup", lambda where, tree_hash: built.append(tree_hash) or
                        real(where, tree_hash))
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2,
                   renamed_to=[new, f"{new}Too", f"{new}Also"], protected=PROTECTED)
    sides = Sides(before=_side("go", old, c1, t1), after=_side("go", new, c2, t2), runs=())
    place = LedgerPlace(store=shape_store(top), ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    renamegate.rename_problems(renamegate.GateRun(place, make_ledger(None, [row]), sides, 2), [("R001", row)])
    assert sorted(built) == sorted([t1, t2])


#: A mark on the renamed test itself (its own decorator) is a part of its print, so it is a body change.
OWN_MARKS = {
    "xfail": b"import pytest\n\n\n@pytest.mark.xfail\ndef test_sign_in():\n    assert check('a') is True\n",
    "skip": b"import pytest\n\n\n@pytest.mark.skip\ndef test_sign_in():\n    assert check('a') is True\n",
    "parametrize": (b"import pytest\n\n\n@pytest.mark.parametrize('n', [1])\ndef test_sign_in(n):\n"
                    b"    assert check('a') is True\n"),
}


@pytest.mark.parametrize("mark", sorted(OWN_MARKS))
def test_a_mark_on_the_renamed_test_itself_is_a_change_of_its_body(tmp_path, monkeypatch, mark):
    top, (c1, t1, c2, t2) = _repo(tmp_path, monkeypatch, "pytest", OWN_MARKS[mark])
    old, new = RUNNERS["pytest"][2], RUNNERS["pytest"][3]
    if mark == "parametrize":
        new += "[1]"
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2, renamed_to=[new],
                   protected=PROTECTED)
    sides = Sides(before=_side("pytest", old, c1, t1), after=_side("pytest", new, c2, t2), runs=())
    place = LedgerPlace(store=shape_store(top), ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    found = [(p.row, p.text) for p in reconcile(sides, make_ledger(None, [row]), 2, place)]
    assert found == [("R001", gate_line(old, new, BODY))], found


# --------------------------------------------------------------------------- the approval: the status proposed

PROTECTED = "security and access control"


@pytest.mark.parametrize("over,ok", [
    ({"protected": PROTECTED, "renamed_to": ["tests/test_auth.py::test_sign_in"]}, True),
    ({"protected": None, "renamed_to": ["tests/test_auth.py::test_sign_in"]}, False),   # not protected
    ({"protected": PROTECTED, "renamed_to": []}, False),                                # renames nothing
    ({"protected": PROTECTED, "renamed_to": ["tests/test_auth.py::test_login"]}, False),  # names its own test
])
def test_only_a_rename_of_a_protected_test_can_be_proposed_beside_a_cut(over, ok):
    # The gate line says to give the row the status proposed, so the static rules must accept that status for it,
    # as they do for a protected cut. Any other row that is not a cut stays refused.
    row = make_row("R001", "tests/test_auth.py::test_login", mark="retain", kind=None, status="proposed", **over)
    texts = [p.text for p in ledger_rows.static_problems(make_ledger(None, [row]), Path("/x"))]
    refused = "only a delete or a consolidate row, or a row that renames a protected test, can be proposed"
    assert (texts == []) if ok else (refused in texts), texts


def test_a_proposed_protected_rename_keeps_its_test_and_passes_the_id_check(tmp_path, monkeypatch):
    # The approval path: the row is proposed, so it counts as no row, and the batch keeps the test as it is.
    top, (c1, t1, _, _) = _repo(tmp_path, monkeypatch, "pytest", PY["other"])
    old, new = RUNNERS["pytest"][2], RUNNERS["pytest"][3]
    row = make_row("R001", old, mark="retain", kind=None, status="proposed", renamed_to=[new], protected=PROTECTED)
    sides = Sides(before=_side("pytest", old, c1, t1), after=_side("pytest", old, c1, t1), runs=())
    place = LedgerPlace(store=shape_store(top), ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    assert reconcile(sides, make_ledger(None, [row]), 2, place) == []


# --------------------------------------------------------------------------- the print of one test item

def _items(path: str, text: str) -> dict[str, str | None]:
    found, _ = loss_scan.scan_file(path, text)
    return {item.name: item.item for item in found}


def test_the_scanners_compute_the_item_print_only_when_it_is_read(monkeypatch):
    # F5 of the review: the loss report scans each test of each file, and only the rename gate reads the item print.
    # So a scan computes it on the first read, and never before.
    made = []
    for module, name in ((loss_scan, "_nameless"), (loss_braces, "_item")):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *args, real=real: made.append(args) or real(*args))
    python, _ = loss_scan.scan_file("tests/test_a.py", "def test_a():\n    assert 1\n\n\ndef test_b():\n    assert 2\n")
    script, _ = loss_scan.scan_file("src/a.test.js", "test('a', () => {\n  expect(1).toBe(1);\n});\n")
    assert len(python) == 2 and len(script) == 1 and made == []
    assert python[0].item is not None and script[0].item is not None and len(made) == 2
    assert python[0].item == python[0].item and len(made) == 2  # one computation for each declaration


@pytest.mark.parametrize("path,old,same,other", [
    # Rust: an attribute above #[test] is a part of the item.
    ("src/lib.rs", "#[test]\nfn a() {\n    assert!(f());\n}\n", "#[test]\nfn b() {\n    assert!(f());\n}\n",
     "#[should_panic]\n#[test]\nfn b() {\n    assert!(f());\n}\n"),
    # Python: a method of a class, async; a new default of an argument changes the item.
    ("tests/test_a.py", "class TestX:\n    async def test_a(self, n=1):\n        assert n\n",
     "class TestX:\n    async def test_b(self, n=1):\n        assert n\n",
     "class TestX:\n    async def test_b(self, n=2):\n        assert n\n"),
    # JavaScript: the table of .each is a part of the item, and the title is not.
    ("src/a.test.js", "test.each([[1], [2]])('a %i', (n) => {\n  expect(n).toBeTruthy();\n});\n",
     "test.each([[1], [2]])('b %i', (n) => {\n  expect(n).toBeTruthy();\n});\n",
     "test.each([[1]])('b %i', (n) => {\n  expect(n).toBeTruthy();\n});\n"),
    # Go: the parameters are a part of the item; white space is not.
    ("x_test.go", "func TestA(t *testing.T) {\n\tt.Log(1)\n}\n", "func TestB(t   *testing.T) {\n  t.Log(1)\n}\n",
     "func TestB(tt *testing.T) {\n\ttt.Log(1)\n}\n"),
])
def test_the_item_print_holds_the_whole_test_apart_from_its_name(path, old, same, other):
    (first,), (second,), (third,) = (list(_items(path, text).values()) for text in (old, same, other))
    assert first is not None and first == second
    assert third is not None and third != first


# --------------------------------------------------------------------------- the remedy, through the real commands

@pytest.fixture
def run_world(tmp_path, monkeypatch):
    found = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(found.top)
    return found


def _minus(world, body: bytes):
    def edit():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(b"def test_subtracts():\n    assert sub(3, 2) == 1\n",
                                                   b"def test_minus():\n" + body))
    return edit


@pytest.mark.parametrize("mark", ["retain", "speed", "fix", "tier"])
def test_the_remedy_of_the_gate_is_a_proposed_row_and_a_kept_test(run_world, mark):
    # ids refuses a protected rename that changes more than its name. The remedy that its line gives (the status proposed, the test
    # kept) then passes ids, and ledger verify reads the ledger as ready, for each mark that is not a cut.
    world = run_world
    new = "tests/test_calc.py::test_minus"
    tier = {"tier_runner": "nightly job", "tier_cadence": "each night"} if mark == "tier" else {}
    row = make_row("R001", SUBTRACTS, mark=mark, kind=None, batch=1, renamed_to=[new], protected=PROTECTED, **tier)
    before = start(world, [row])
    after = apply_batch(world, 1, _minus(world, b"    assert sub(5, 2) == 3\n"))
    refused = check_ids(before, after, ledger_file(world))
    assert refused.exit_code == 1 and APPROVAL in refused.stderr, refused.stderr
    git(world.top, "checkout", world.base_commit, "--", "tests/test_calc.py")
    value = read_ledger(world)
    value["rows"][0].update(status="proposed", batch=None)
    if mark in ("speed", "fix"):
        prove(world, value["rows"][0], subject="failed", after="failed",
              blobs={"subject": {"path": "tests/test_calc.py",
                                 "blob": git(world.top, "rev-parse", f"{world.base_tree}:tests/test_calc.py")},
                     "after": {"path": "tests/test_calc.py",
                               "blob": git(world.top, "rev-parse", f"{world.base_tree}:tests/test_calc.py")}})
    write_ledger(world, value)
    commit_all(world.repo, "the row is proposed, and the test stays")
    kept = collect_id()
    passed = check_ids(before, kept, ledger_file(world))
    assert passed.exit_code == 0, passed.stderr
    commit_all(world.repo, "the ledger of batch 1")
    verify = invoke("ledger", "verify", str(ledger_file(world)))
    assert verify.exit_code == 0, verify.stderr
    assert verify.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."], verify.stderr


# --------------------------------------------------------------------------- a late protected flag


def test_a_row_that_becomes_protected_after_its_ids_fails_verify_and_a_new_ids_gates_it(run_world):
    # protected is a part of the claim of a row. So a row that gets protected after its ids is a row that changed after
    # the last ids, and verify refuses it. The redo of the batch (its entry removed, the ledger committed, ids again)
    # then applies the rename gate to the protected row.
    world = run_world
    new = "tests/test_calc.py::test_minus"
    before = start(world, [make_row("R001", SUBTRACTS, mark="retain", kind=None, batch=1, renamed_to=[new])])
    after = apply_batch(world, 1, _minus(world, b"    assert sub(5, 2) == 3\n"))
    assert check_ids(before, after, ledger_file(world)).exit_code == 0
    commit_all(world.repo, "the ledger of batch 1")
    value = read_ledger(world)
    value["rows"][0]["protected"] = PROTECTED
    write_ledger(world, value)
    commit_all(world.repo, "R001 is protected after its ids")
    verify = invoke("ledger", "verify", str(ledger_file(world)))
    assert verify.exit_code == 1, verify.stderr
    assert ("jacked tests: batch 1: its applied rows are not the rows of batch 1 in the ledger of its after tree (1 "
            "change, such as the row R001 changed)") in verify.stderr, verify.stderr
    value = read_ledger(world)
    value["batches"] = {}
    value["id_command_sha"] = None
    write_ledger(world, value)
    commit_all(world.repo, "redo batch 1 with the protected row")
    redo = check_ids(before, collect_id(), ledger_file(world))
    assert redo.exit_code == 1 and APPROVAL in redo.stderr, redo.stderr


@pytest.mark.parametrize("over, gated", [
    ({}, True),
    ({"batch": 1}, False),            # a row of an earlier batch is history
    ({"status": "proposed"}, False),  # the approval of a cut
    ({"protected": None}, False),
    ({"mark": "delete"}, False),      # a cut row has the gates of a cut
])
def test_the_gate_checks_only_the_protected_rename_rows_applied_in_its_batch(monkeypatch, over, gated):
    no_processes(monkeypatch)
    fields = {"mark": "retain", "kind": None, "status": "applied", "batch": 2, "renamed_to": [RUNNERS["pytest"][3]],
              "protected": PROTECTED, **over}
    row = make_row("R001", RUNNERS["pytest"][2], **fields)
    assert [label for label, _, _ in renamegate.gated_rows([("R001", row)], 2)] == (["R001"] if gated else [])

