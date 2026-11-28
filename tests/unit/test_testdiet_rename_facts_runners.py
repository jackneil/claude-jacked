"""Tests moved from test_testdiet_rename_facts.py, as they were.

The sections: script runners, from their reports; refs that are collections; nextest, parser shape; the gate
run of a collection side.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from jacked.testdiet import history, renamefacts, store, tree
from jacked.testdiet.idset import IdSet
from jacked.testdiet.model import TreeId
from tests._testdiet import git, make_case, store_run
from tests._testdiet_captures import PRINT, REPLAY, captured
from tests.unit.test_testdiet_collect import invoke
from tests.unit.test_testdiet_renamegate import gate_line, missing_run, other_cases

from tests.unit import test_testdiet_rename_facts as _base
from tests.unit.test_testdiet_rename_facts import (
    CAPTURE_SCENARIOS,
    PASSED,
    RUN_SHA,
    SAME_CASES,
    SKIPPED,
    SKIPPED_BY_CONTEXT,
    _collect,
    _commit,
    _lines,
    _replay,
    _run,
)

#: The fixtures of test_testdiet_rename_facts.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
top = _base.top


def _command_of(top: Path, run_id: str) -> str:
    return store.run_meta(store.read_runs(tree.store_dir(top)), run_id).command_sha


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


#: The fields of a run that differ between two records of one tree by their nature: the record ID, the start, the
#: measured times and loads, the command (a replay or a direct record), and the identity of the machine.
PER_RUN = ("id", "started", "command_sha", "wall_seconds", "child_cpu_seconds", "load_start", "load_end",
           "seconds_reported", "machine_id")


def _run_fields(top: Path, run_id: str) -> tuple:
    """Each field of a run record except ``PER_RUN``, and its cases. The tree is (tree, clean): each record has its own
    commit of the same tree, and the gate runs of a rename fact are filtered on ``clean``."""
    meta = store.run_meta(store.read_runs(tree.store_dir(top)), run_id)
    fields = {name: value for name, value in vars(meta).items() if name not in PER_RUN}
    fields["tree"] = (meta.tree.tree, meta.tree.clean)
    return fields, history.load_tests(tree.store_dir(top), run_id).tests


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
