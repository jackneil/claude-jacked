"""The check of the baseline evidence (``baseline_file.evidence_fields``) on bytes in memory: no git and no process.

``ledger verify`` reads the evidence of HEAD and the copy of the work tree, and gives the two to
``evidence_fields`` with the ledger. These tests give it the bytes directly. The flow of ``ids``, ``ledger
baseline`` and ``ledger verify`` on real repositories is in test_testdiet_baseline_file.py.
"""

from __future__ import annotations

import hashlib

import pytest

from jacked.testdiet import baseline_file, privacy
from jacked.testdiet.privacy import Machine
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_baseline_file import COMMIT, CONTENT, NO_PROOF, REL, WRITE
from tests.unit.test_testdiet_ledger import BASE_TESTS, FAKE_MACHINE, GATE

RUN = "20261126T090000000000Z-0a0b0c0d"
NEWER = "20261126T110000000000Z-0a0b0c0d"
TREE = "be" * 20
LEDGER = {"baseline_run": RUN, "base_tree": TREE, "gate_command_sha": GATE}


@pytest.fixture(autouse=True)
def _data_only(monkeypatch):
    no_processes(monkeypatch)
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def good() -> dict:
    """The evidence that the writer gives for the baseline run ``RUN`` of ``LEDGER``."""
    return {"schema": baseline_file.EVIDENCE_SCHEMA, "run": RUN, "runner": "pytest", "folder": ".",
            "commit": "c0" * 20, "tree": TREE, "command_sha": GATE,
            "tests": [[test_id, state, file] for test_id, file, state in BASE_TESTS], "runs": []}


def check(value: dict, *, here: bytes | None | str = "same", full: bool = False, **ledger) -> tuple[dict | None, str]:
    """``evidence_fields`` of the evidence ``value`` as HEAD holds it, with its SHA-256 in the ledger.

    ``here`` is the copy of the work tree ("same" for the bytes of HEAD); ``ledger`` replaces fields of the ledger.
    """
    data = baseline_file.evidence_bytes(value)
    fields = {**LEDGER, "baseline_sha": hashlib.sha256(data).hexdigest(), **ledger}
    return baseline_file.evidence_fields(baseline_file.EvidenceBytes(data, data if here == "same" else here, REL),
                                         fields, full=full)


def test_the_evidence_of_the_ledger_gives_the_fields_of_its_baseline():
    fields, line = check(good())
    assert line == "" and fields["run_id"] == RUN and fields["commit"] == "c0" * 20
    assert fields["cases"] == tuple((test_id, state, file) for test_id, file, state in BASE_TESTS)


@pytest.mark.parametrize("name", sorted(CONTENT))
def test_committed_evidence_that_is_not_the_evidence_of_the_ledger_gives_its_line(name):
    value = good()
    change, line = CONTENT[name]
    change(value)
    assert check(value) == (None, line)


@pytest.mark.parametrize("data, start", [
    (b"{", "the baseline evidence is not valid JSON ("),
    (b'{"schema": 1, "schema": 1}', "the baseline evidence is not valid JSON (a key is in one object two times)"),
    (b"[]", "the baseline evidence is not a JSON object"),
])
def test_committed_evidence_that_is_not_one_json_object_gives_the_write_line(data, start):
    fields = {**LEDGER, "baseline_sha": hashlib.sha256(data).hexdigest()}
    found, line = baseline_file.evidence_fields(baseline_file.EvidenceBytes(data, data, REL), fields, full=False)
    assert found is None and line.startswith(start) and line.endswith(f": {WRITE}"), line


#: Each change of the ledger or of the work tree after the evidence was committed: the fields of ``check``, the line.
AFTER = {
    "no-sha": ({"baseline_sha": None}, f"the ledger has no baseline_sha, the SHA-256 of the baseline evidence: {WRITE}"),
    "other-sha": ({"baseline_sha": "0" * 64}, f"the SHA-256 of {REL} is not the baseline_sha of the ledger: {WRITE}"),
    "other-run": ({"baseline_run": NEWER}, f"{NO_PROOF}: the baseline evidence is of the run {RUN}, and the ledger "
                                           f"names the run {NEWER}: {WRITE}"),
    "work-tree-differs": ({"here": baseline_file.evidence_bytes({**good(), "tests": []})},
                          f"the baseline evidence {REL} in the work tree is not the one of HEAD: {COMMIT}"),
    "work-tree-missing": ({"here": None}, f"the baseline evidence {REL} is not in the work tree as HEAD holds it: "
                                          f"{COMMIT}"),
    # F5 of the review: a work-tree copy that does not parse gets its own fix, not the write line.
    "work-tree-broken": ({"here": b"{not json"}, f"the baseline evidence {REL} in the work tree does not parse, so "
                                                 f"restore it from HEAD (git checkout HEAD -- {REL}), then run ledger "
                                                 "verify"),
}


@pytest.mark.parametrize("name", sorted(AFTER))
def test_a_change_after_the_evidence_was_written_gives_its_line(name):
    fields, line = AFTER[name]
    assert check(good(), **fields) == (None, line)


def test_a_work_tree_copy_with_other_line_ends_is_the_evidence_of_head():
    data = baseline_file.evidence_bytes(good())
    found, line = check(good(), here=data.replace(b"\n", b"\r\n"))
    assert found is not None and line == ""


@pytest.mark.parametrize("word", [*baseline_file.EVIDENCE_FIELDS, *baseline_file.OTHER_RUN_FIELDS])
def test_a_host_name_that_is_a_field_of_the_evidence_is_not_a_private_value(monkeypatch, word):
    # A machine named "runner" or "tree" (a self-hosted CI box) must not refuse the keys of the evidence: not the
    # writer (the full check) and not verify.
    monkeypatch.setattr(privacy, "machine_values", lambda: Machine(host=f"{word}.example", login="zed9",
                                                                   home="/home/zed9"))
    data = baseline_file.evidence_bytes(good())
    assert baseline_file.private_line(data, full=True) is None
    assert check(good())[0] is not None and check(good(), full=True)[0] is not None


@pytest.mark.parametrize("runs", [
    [{"id": NEWER, "tests": [["tests/test_calc.py::test_adds", "green"]]}],   # a state that is not a state
    [{"id": NEWER, "tests": [["tests/test_calc.py::test_adds"]]}],            # a case with no state
    [{"id": NEWER, "tests": "all"}],                                          # no list of cases
])
def test_an_other_run_whose_cases_are_not_in_the_form_gives_the_runs_line(runs):
    # The cases of each other run of the base tree are [test ID, state] (the dead-target check reads them).
    assert check({**good(), "runs": runs}) == (None, "the baseline evidence is not in the form of jacked tests ledger "
                                                     f"baseline (the field runs): {WRITE}")
