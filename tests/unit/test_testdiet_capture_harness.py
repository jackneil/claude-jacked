"""Tests that keep the captured runs true: a hand edit of an output, and the Cobertura capture of the coverage tests.

``stale_scenarios`` reads the manifest of a family and its output files, and starts no process. The live test of the
Cobertura capture runs real pytest-cov on the coverage sample project, as ``capture.py coverage`` does.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import shutil

from jacked.testdiet import covdiff
from tests import _testdiet_captures
from tests._testdiet_coverage import AFTER_XML, BEFORE_XML, CAPTURES as COVERAGE
from tests.fixtures.testdiet import capture_coverage
from tests.unit.test_testdiet_real_batch import CAPTURE_SCENARIOS


def test_a_hand_edit_of_a_capture_output_is_stale(tmp_path, monkeypatch):
    # The scenario hash sees only the inputs: the SHA-256 of each output keeps an edit of a capture from passing.
    shutil.copytree(_testdiet_captures.CAPTURES / "real_batch", tmp_path / "real_batch")
    monkeypatch.setattr(_testdiet_captures, "CAPTURES", tmp_path)
    assert _testdiet_captures.stale_scenarios("real_batch", CAPTURE_SCENARIOS) == []
    name = sorted(CAPTURE_SCENARIOS)[0]
    output = json.loads((tmp_path / "real_batch" / "manifest.json").read_bytes())["scenarios"][name]["outputs"][0]
    (tmp_path / "real_batch" / output).write_bytes((tmp_path / "real_batch" / output).read_bytes() + b" ")
    lines = _testdiet_captures.stale_scenarios("real_batch", CAPTURE_SCENARIOS)
    assert f"the output {output} of real_batch is not the output of its capture" in lines, lines


def test_the_cobertura_capture_is_of_this_project_and_these_tools():
    # A change of the sample project, or a relock of pytest, pytest-cov or coverage, needs a new capture.
    found = json.loads((COVERAGE / "PROVENANCE.json").read_bytes())
    assert found["project_sha256"] == capture_coverage.project_sha(capture_coverage.PROJECT), \
        "the sample project changed: run uv run python tests/fixtures/testdiet/capture.py coverage"
    assert found["packages"] == {name: importlib.metadata.version(name) for name in capture_coverage.PACKAGES}, \
        "the coverage tools changed: run uv run python tests/fixtures/testdiet/capture.py coverage"


def test_live_cobertura_capture_gives_the_covered_lines_of_the_committed_files(tmp_path):
    # Real pytest-cov on a copy of the sample project: the covered lines of each file are those of the capture.
    work = tmp_path / "work"
    shutil.copytree(capture_coverage.PROJECT, work)
    env = {name: value for name, value in os.environ.items() if name not in capture_coverage.DROP}
    roots = sorted({str(work), str(work.resolve())}, key=len, reverse=True)
    for kept in (BEFORE_XML, AFTER_XML):
        if kept is AFTER_XML:
            (work / capture_coverage.REMOVED).unlink()
        live = tmp_path / kept.name
        live.write_bytes(capture_coverage.run_once(work, env, roots))
        assert covdiff.parse_cobertura(live).covered == covdiff.parse_cobertura(kept).covered, kept.name
