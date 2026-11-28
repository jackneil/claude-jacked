"""The rename gate of a protected test (ruling 54): one truth table, each runner, through the real ID check.

A row that is not a cut row and that renames a protected test needs the
approval of a cut (the status proposed), unless the body of the new test is
the body of the old test apart from its name. Each case makes a real git
repository with the before and the after tree of a batch, the two sides of
the batch with the ID shapes of the captured reports of each runner
(tests/fixtures/testdiet), and runs ``reconcile``, the ID check of
``jacked tests ids``.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from jacked.testdiet import ledger_rows, loss_scan, privacy, tree
from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import LedgerPlace, file_of
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import git, hermetic_git, make_repo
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

APPROVAL = ("a rename of a protected test with another body needs the approval of a cut, so give the row the status "
            "proposed and keep the test as it is")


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


NEEDS = "needs approval"
PASSES = "passes"
#: (runner, case, protected, expected). Each NEEDS row is new: with no rename gate it passed with no line.
TABLE = [(runner, case, protected, expected)
         for runner in RUNNERS
         for case, protected, expected in (("same", True, PASSES), ("other", True, NEEDS),
                                           ("unreadable", True, NEEDS), ("other", False, PASSES))]


def _repo(tmp_path, monkeypatch, runner: str, after: bytes):
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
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
    trees += [git(top, "rev-parse", "HEAD"), git(top, "rev-parse", "HEAD^{tree}")]
    return tree.work_tree_top(top), trees


def _side(runner: str, test_id: str, commit: str, tree_hash: str) -> IdSet:
    files = frozenset({file_of(runner, test_id)} - {None})
    return IdSet(ids=Counter([test_id]), tree=TreeId(commit=commit, tree=tree_hash, clean=True),
                 command_sha="f0" * 32, states=None, files=files, folder=".", runner=runner)


@pytest.mark.parametrize("runner,case,protected,expected", TABLE)
def test_the_rename_gate_of_a_protected_test(tmp_path, monkeypatch, runner, case, protected, expected):
    path, _, old, new, _ = RUNNERS[runner]
    if runner == "go" and case == "unreadable":
        # A Go subtest: the ID names one case of a function, so the tool cannot read its body alone.
        old, new = "example.com/sample/calc.TestLogin/one", "example.com/sample/calc.TestLogin/uno"
        after = GO_OLD.replace(b"\n}\n", b"\n\t_ = 1\n}\n")
    else:
        after = _after(runner, case)
    top, (c1, t1, c2, t2) = _repo(tmp_path, monkeypatch, runner, after)
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2, renamed_to=[new],
                   protected="security and access control" if protected else None)
    sides = Sides(before=_side(runner, old, c1, t1), after=_side(runner, new, c2, t2), runs=())
    store = tree.store_dir(top)
    place = LedgerPlace(store=store, ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    found = [(p.row, p.text) for p in reconcile(sides, make_ledger(None, [row]), 2, place)]
    if expected == PASSES:
        assert found == [], found
    else:
        why = ("the tool cannot read both bodies, so it cannot show that the body is the same"
               if case == "unreadable" else "the body of the new test is not the body of the old test apart from its "
                                            "name")
        assert found == [("R001", f"the row renames the protected test {old} to {new}, and {why}: {APPROVAL}")], found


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
    place = LedgerPlace(store=tree.store_dir(top), ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    assert reconcile(sides, make_ledger(None, [row]), 2, place) == []


# --------------------------------------------------------------------------- the print of one test item

def _items(path: str, text: str) -> dict[str, str | None]:
    found, _ = loss_scan.scan_file(path, text)
    return {item.name: item.item for item in found}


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
    # ids refuses a protected rename with another body. The remedy that its line gives (the status proposed, the test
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


# --------------------------------------------------------------------------- the context of the test item

#: (the source after the rename). The function is the same; its context skips it or changes its cases.
CONTEXT = {
    "class-skip": (b"import pytest\n\n\n@pytest.mark.skip\nclass TestAuth:\n    def test_sign_in(self):\n"
                   b"        assert check('a') is True\n", "tests/test_auth.py::TestAuth::test_sign_in"),
    "module-pytestmark": (b"import pytest\n\npytestmark = pytest.mark.skip\n\n\n"
                          b"def test_sign_in():\n    assert check('a') is True\n", "tests/test_auth.py::test_sign_in"),
    "class-cases": (b"import pytest\n\n\n@pytest.mark.parametrize('n', [1])\nclass TestAuth:\n"
                    b"    def test_sign_in(self):\n        assert check('a') is True\n",
                    "tests/test_auth.py::TestAuth::test_sign_in[1]"),
    # The second security review of 0d445c05: marks that are not skips, and pytestmark forms that the skip rule does
    # not read. Each change of the context of the test needs the approval.
    "class-xfail": (b"import pytest\n\n\n@pytest.mark.xfail\nclass TestAuth:\n    def test_sign_in(self):\n"
                    b"        assert check('a') is True\n", "tests/test_auth.py::TestAuth::test_sign_in"),
    "class-base": (b"class TestAuth(Base):\n    def test_sign_in(self):\n        assert check('a') is True\n",
                   "tests/test_auth.py::TestAuth::test_sign_in"),
    "module-pytestmark-added": (b"import pytest\n\npytestmark = []\npytestmark += [pytest.mark.usefixtures('db')]\n\n\n"
                                b"def test_sign_in():\n    assert check('a') is True\n",
                                "tests/test_auth.py::test_sign_in"),
    "class-pytestmark": (b"import pytest\n\n\nclass TestAuth:\n    pytestmark = [pytest.mark.usefixtures('db')]\n\n"
                         b"    def test_sign_in(self):\n        assert check('a') is True\n",
                         "tests/test_auth.py::TestAuth::test_sign_in"),
}
#: The source before the rename: the same function in a class with no mark and two cases.
CONTEXT_OLD = {
    "class-skip": (b"class TestAuth:\n    def test_login(self):\n        assert check('a') is True\n",
                   "tests/test_auth.py::TestAuth::test_login"),
    "module-pytestmark": (PY_OLD, "tests/test_auth.py::test_login"),
    "class-cases": (b"import pytest\n\n\n@pytest.mark.parametrize('n', [1, 2])\nclass TestAuth:\n"
                    b"    def test_login(self):\n        assert check('a') is True\n",
                    "tests/test_auth.py::TestAuth::test_login[1]"),
}
for _name in ("class-xfail", "class-base", "class-pytestmark"):
    CONTEXT_OLD[_name] = CONTEXT_OLD["class-skip"]
CONTEXT_OLD["module-pytestmark-added"] = CONTEXT_OLD["module-pytestmark"]


def test_a_rename_of_the_class_alone_keeps_the_same_context(tmp_path, monkeypatch):
    # The class name is not a part of the context: a rename of the class with its marks and bases kept passes.
    before = b"import pytest\n\n\n@pytest.mark.xfail\nclass TestA(Base):\n    def test_x(self):\n        assert 1\n"
    after = before.replace(b"TestA", b"TestB")
    assert _context_lines(tmp_path, monkeypatch, (before, "tests/test_auth.py::TestA::test_x"),
                          (after, "tests/test_auth.py::TestB::test_x")) == []


@pytest.mark.parametrize("case", sorted(CONTEXT))
def test_a_same_function_whose_context_skips_it_or_changes_its_cases_needs_approval(tmp_path, monkeypatch, case):
    # The security review of 5a8066cb: the function AST alone misses a class skip mark, a module pytestmark and the
    # cases of a class parametrize. The gate compares the effective skip state and case count of the scanner too.
    (before, old), (after, new) = CONTEXT_OLD[case], CONTEXT[case]
    found = _context_lines(tmp_path, monkeypatch, (before, old), (after, new))
    assert found == [("R001", f"the row renames the protected test {old} to {new}, and the body of the new test is "
                              f"not the body of the old test apart from its name: {APPROVAL}")], found


def _context_lines(tmp_path, monkeypatch, then: tuple[bytes, str], now: tuple[bytes, str]):
    """The lines of the ID check for a protected rename of the test ``then`` (source, ID) to ``now``."""
    (before, old), (after, new) = then, now
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    commits = []
    for data in (before, after):
        (top / "tests").mkdir(exist_ok=True)
        (top / "tests" / "test_auth.py").write_bytes(data)
        git(top, "add", "-A")
        git(top, "commit", "-q", "-m", "a side")
        commits.append((git(top, "rev-parse", "HEAD"), git(top, "rev-parse", "HEAD^{tree}")))
    top = tree.work_tree_top(top)
    row = make_row("R001", old, mark="retain", kind=None, status="applied", batch=2, renamed_to=[new],
                   protected=PROTECTED)
    sides = Sides(before=_side("pytest", old, *commits[0]), after=_side("pytest", new, *commits[1]), runs=())
    place = LedgerPlace(store=tree.store_dir(top), ledger_dir=top / "docs" / "test-diet" / "run", top=top)
    return [(p.row, p.text) for p in reconcile(sides, make_ledger(None, [row]), 2, place)]



_TEST_BODY = b"def test_{name}():\n    assert check('a') is True\n"
#: name: (the module head before the rename, the module head after it). The function is the same on both sides.
MARK_FORMS = {
    # The third security review of 7ed4acd9: each form that the assignment rule did not read.
    "if-condition": (b"import pytest\n\nif A:\n    pytestmark = pytest.mark.skip\n\n\n",
                     b"import pytest\n\nif not A:\n    pytestmark = pytest.mark.skip\n\n\n"),
    "tuple-target": (b"import pytest\n\n\n", b"import pytest\n\n(pytestmark, _) = (pytest.mark.skip, 0)\n\n\n"),
    "import-alias": (b"\n", b"from marks import pytestmark\n\n\n"),
    "with-block": (b"import pytest\n\n\n", b"import pytest\n\nwith ctx():\n    pytestmark = pytest.mark.skip\n\n\n"),
    "globals-key": (b"import pytest\n\n\n", b"import pytest\n\nglobals()['pytestmark'] = pytest.mark.skip\n\n\n"),
    # The fourth security review (of 8b9f64c4): a name that no mention rule can see. So the context is the whole head
    # of the module and of each class (each statement but a def), and any change of it needs the approval.
    "star-import": (b"\n", b"from marks import *\n\n\n"),
    "built-name": (b"import pytest\n\n\n", b"import pytest\n\nexec('pytest' + 'mark = pytest.mark.skip')\n\n\n"),
    "new-import": (b"\n", b"import os\n\nLIMIT = 3\n\n\n"),
}


@pytest.mark.parametrize("form", sorted(MARK_FORMS))
def test_each_change_of_the_head_of_the_module_is_a_part_of_the_context(tmp_path, monkeypatch, form):
    head_before, head_after = MARK_FORMS[form]
    found = _context_lines(tmp_path, monkeypatch,
                           (head_before + _TEST_BODY.replace(b"{name}", b"login"), "tests/test_auth.py::test_login"),
                           (head_after + _TEST_BODY.replace(b"{name}", b"sign_in"), "tests/test_auth.py::test_sign_in"))
    assert [text for _, text in found] == [
        "the row renames the protected test tests/test_auth.py::test_login to tests/test_auth.py::test_sign_in, and the "
        f"body of the new test is not the body of the old test apart from its name: {APPROVAL}"], found


def test_another_test_of_the_module_is_not_a_part_of_the_context(tmp_path, monkeypatch):
    # The context is the whole file apart from its test functions: a new test beside the renamed test is no context.
    found = _context_lines(tmp_path, monkeypatch,
                           (_TEST_BODY.replace(b"{name}", b"login"), "tests/test_auth.py::test_login"),
                           (b"def test_other():\n    assert 2\n\n\nclass TestOther:\n    def test_more(self):\n"
                            b"        assert 3\n\n\n" + _TEST_BODY.replace(b"{name}", b"sign_in"),
                            "tests/test_auth.py::test_sign_in"))
    assert found == []


#: The fifth security review (of 991c9a7e): a def that is not a test runs at import time or wraps each test (a
#: fixture), and a branch of an if decides when a test exists. Each one is a part of the context.
OUTSIDE_TESTS = {
    "autouse-fixture": (b"import pytest\n\n\n",
                        b"import pytest\n\n\n@pytest.fixture(autouse=True)\ndef _off():\n    pytest.skip('off')\n\n\n"),
    "helper-def": (b"\n", b"def helper():\n    return 3\n\n\n"),
    "helper-class": (b"\n", b"class Helper:\n    LIMIT = 2\n\n\n"),
    # The sixth security review (of 920d7715): the decorators and default values of another test function run at
    # import time, so they are a part of the context. Only the body of a test function is left out.
    "test-decorator": (b"\n", b"@patch_everything()\ndef test_other():\n    assert 2\n\n\n"),
    "test-default": (b"\n", b"def test_other(n=setup_db()):\n    assert n\n\n\n"),
}


@pytest.mark.parametrize("form", sorted(OUTSIDE_TESTS))
def test_each_def_that_is_not_a_test_is_a_part_of_the_context(tmp_path, monkeypatch, form):
    head_before, head_after = OUTSIDE_TESTS[form]
    found = _context_lines(tmp_path, monkeypatch,
                           (head_before + _TEST_BODY.replace(b"{name}", b"login"), "tests/test_auth.py::test_login"),
                           (head_after + _TEST_BODY.replace(b"{name}", b"sign_in"), "tests/test_auth.py::test_sign_in"))
    assert len(found) == 1 and "is not the body of the old test apart from its name" in found[0][1], found


def test_a_move_of_a_test_into_a_branch_of_an_if_is_a_change_of_its_context(tmp_path, monkeypatch):
    head = b"import sys\n\nif sys.version_info >= (3, 11):\n    LIMIT = 1\n"
    found = _context_lines(tmp_path, monkeypatch,
                           (head + b"\n\n" + _TEST_BODY.replace(b"{name}", b"login"), "tests/test_auth.py::test_login"),
                           (head + b"    def test_sign_in():\n        assert check('a') is True\n",
                            "tests/test_auth.py::test_sign_in"))
    assert len(found) == 1 and "is not the body of the old test apart from its name" in found[0][1], found


def test_a_test_inside_a_module_if_keeps_its_context_when_only_its_name_changes(tmp_path, monkeypatch):
    # The head of an if holds its condition and its statements that are not defs, not the test inside it.
    head = b"import sys\n\nif sys.version_info >= (3, 11):\n    LIMIT = 1\n\n"
    found = _context_lines(tmp_path, monkeypatch,
                           (head + b"    def test_login():\n        assert check('a') is True\n",
                            "tests/test_auth.py::test_login"),
                           (head + b"    def test_sign_in():\n        assert check('a') is True\n",
                            "tests/test_auth.py::test_sign_in"))
    assert found == []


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