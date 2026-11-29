"""Helpers of the rule tests of the test diet: the rules get their data in memory, with no git and no process.

A rule test calls the function of its rule (``reconcile.rule_problems``, for example) with ID sets and a ledger that
the test builds. ``no_processes`` makes each process start fail, so a rule test cannot reach git by accident. The
flow of each command (collect, ids, verify, run) keeps a few end-to-end tests on real repositories.
"""

from __future__ import annotations

import subprocess
from collections import Counter
from pathlib import Path

import pytest

from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import Check, Problem, file_of
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import rule_problems

#: The tree of each side of a rule test, and the command of its listing: no git reads them.
DATA_TREE = TreeId(commit="c0" * 20, tree="d0" * 20, clean=True)
DATA_LIST_SHA = "a1" * 32
#: The top of the work tree of a rule test: only the path rules of the static check read it.
DATA_TOP = Path("/work")


def no_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make each process start fail for the rest of the test: a rule test reads no git and runs no tool."""

    def refuse(self, args, *rest, **options):
        raise AssertionError(f"a rule test started a process: {args!r}")

    monkeypatch.setattr(subprocess.Popen, "__init__", refuse)


def data_side(test_ids, *, states=None, folder: str = ".", runner: str = "pytest") -> IdSet:
    """One side with the tests ``test_ids`` (an ID two times is two tests), on ``DATA_TREE``."""
    files = {file_of(runner, test_id) for test_id in test_ids} - {None}
    return IdSet(ids=Counter(test_ids), tree=DATA_TREE, command_sha=DATA_LIST_SHA, states=states,
                 files=frozenset(files), folder=folder, runner=runner)


def rules(ledger: dict, before, after, batch: int = 1) -> list[Problem]:
    """``reconcile.rule_problems`` of ``ledger`` at batch ``batch``, with two collections of ``before`` and ``after``."""
    return rules_of(Sides(data_side(before), data_side(after)), ledger, batch)


def rules_of(sides: Sides, ledger: dict, batch: int = 1) -> list[Problem]:
    """``reconcile.rule_problems`` of ``ledger`` at batch ``batch`` with the two sides ``sides``."""
    return rule_problems(Check(ledger=ledger, place=None, full_privacy=True), sides, batch, DATA_TOP)
