"""Tests for the public host words: a host name that a file path of the base tree holds is not a private value.

A gate machine named after the product (a VM ``ppman`` for a repository whose units are ``ppman.service``) used to
refuse every baseline whose test IDs name a unit, a package or a fixture of the product (claude-jacked #434). The
base tree of the ledger is the source, never HEAD, and the rule covers the host words only: the login and the home
path stay private. Each test uses a real git repository and a real history store.
"""

from __future__ import annotations

import pytest

from jacked.testdiet import baseline, ledger, privacy, public_words
from jacked.testdiet.privacy import Machine
from tests._testdiet import make_case
from tests.unit.test_testdiet_ledger import (
    BASE_TESTS,
    FAKE_MACHINE,
    RUN_FOLDER,
    World,
    commit_all,
    covered_row,
    make_ledger,
    make_world,
    record,
)

#: A machine named after a file of the sample project (``src/calc.py`` is in its base tree).
CALC = Machine(host="calc.example", login="zed9", home="/home/zed9")


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    found = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(found.top)
    return found


def _machine(monkeypatch, machine: Machine) -> None:
    monkeypatch.setattr(privacy, "machine_values", lambda: machine)


def _run_naming(world: World, word: str, *, prefix: str = "") -> str:
    """A baseline run of the base tree whose test IDs each carry ``word`` as a parameter, files under ``prefix``."""
    return record(world, "20261126T110000",
                  tests=[make_case(f"{test_id}[{word}.service]", prefix + file, 1.0, state)
                         for test_id, file, state in BASE_TESTS])


def _write(world: World, run_id: str) -> tuple[dict, str | None]:
    value = make_ledger(world, [covered_row(world)], baseline_run=run_id, evidence=False)
    _, line = baseline.write_evidence(baseline.EvidencePlace(world.store, world.top, RUN_FOLDER), value)
    return value, line


def test_a_host_word_that_a_path_of_the_base_tree_holds_is_public_and_nothing_else_is(world):
    assert public_words.public_host_words(world.top, world.base_tree, "calc.example") == {"calc"}
    assert public_words.public_host_words(world.top, world.base_tree, FAKE_MACHINE.host) == frozenset()
    # A tree that is not a full hash, or that git cannot list, makes no word public.
    assert public_words.public_host_words(world.top, "HEAD", "calc.example") == frozenset()
    assert public_words.public_host_words(world.top, "ab" * 20, "calc.example") == frozenset()


def test_a_branch_cannot_make_the_host_name_public_by_adding_a_file(world):
    # The branch under review adds a file named after the host. HEAD holds it; the base tree of the ledger does not.
    (world.repo / "notes").mkdir()
    (world.repo / "notes" / "box7.txt").write_bytes(b"x\n")
    _, head_tree = commit_all(world.repo, "add a file named after the host")
    assert public_words.public_host_words(world.top, head_tree, FAKE_MACHINE.host) == {"box7"}
    assert public_words.public_host_words(world.top, world.base_tree, FAKE_MACHINE.host) == frozenset()


def test_the_writer_writes_evidence_whose_test_ids_name_a_product_word_of_the_base_tree(world, monkeypatch):
    _machine(monkeypatch, CALC)
    value, line = _write(world, _run_naming(world, "calc"))
    assert line is None
    assert (world.ledger_dir / "baseline.json").is_file() and value["baseline_sha"]


def test_the_writer_still_refuses_a_host_name_that_the_base_tree_does_not_publish(world, monkeypatch):
    _machine(monkeypatch, FAKE_MACHINE)
    value, line = _write(world, _run_naming(world, "box7"))
    assert line == "the baseline evidence holds a private value of this machine"
    assert not (world.ledger_dir / "baseline.json").exists() and "baseline_sha" not in value


def test_a_public_host_word_never_lets_the_home_path_or_the_login_through(world, monkeypatch):
    _machine(monkeypatch, CALC)
    value, line = _write(world, _run_naming(world, "calc", prefix="/home/zed9/repo/"))
    assert line == "the baseline evidence holds a private value of this machine"
    assert "baseline_sha" not in value


def test_verify_accepts_a_ledger_whose_row_names_a_product_word_and_refuses_the_login(world, monkeypatch):
    _machine(monkeypatch, CALC)
    row = covered_row(world)
    row["detects"] = "the calc unit starts as root"
    value = make_ledger(world, [row])
    assert ledger.verify_ledger(value, world.place) == []
    row = covered_row(world)
    row["detects"] = "mail zed9@example.com"
    value = make_ledger(world, [row])
    assert any("private value" in problem.text for problem in ledger.verify_ledger(value, world.place))


def test_the_public_word_cache_does_not_carry_one_host_to_another(world):
    assert public_words.public_host_words(world.top, world.base_tree, "calc.example") == {"calc"}
    assert public_words.public_host_words(world.top, world.base_tree, "keep.example") == frozenset()
