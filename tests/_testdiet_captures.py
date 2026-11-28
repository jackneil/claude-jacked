"""The captured real pytest runs of the scenario tests of jacked.testdiet (tests/fixtures/testdiet/captures).

A scenario is a list of steps. Each step writes its files into one folder and runs the pytest of this environment
(``sys.executable -m pytest``) with its arguments. tests/fixtures/testdiet/capture_runs.py runs each scenario of each
family one time and keeps the output of each step: the JUnit file or the console output, with its exit code. The
tests replay the captures (``REPLAY`` and ``PRINT``), so they start no pytest of their own.

Two kinds of test keep the captures true:

- ``stale_scenarios`` compares the SHA-256 of each scenario, of each of its outputs, and the pytest version with the
  manifest of the family. A changed scenario, a new scenario, an edited output or another pytest fails until you
  capture again. It starts no process.
- The live test of each family (its name starts with ``test_live_``) runs real pytest on some scenarios of the family
  (``live_mismatches``) and compares the cases of each output with the cases of the capture.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests._testdiet import FIXTURES, REPORT_ROOT
from tests.fixtures.testdiet.capture import rewrite_host

CAPTURES = FIXTURES / "captures"
CAPTURE_SCRIPT = "tests/fixtures/testdiet/capture_runs.py"
#: A gate that copies a captured JUnit file to the path of {junit} and exits with the captured exit code.
REPLAY = [sys.executable, "-c", "import shutil, sys; shutil.copyfile(sys.argv[1], sys.argv[2]); sys.exit(int(sys.argv[3]))"]
#: A list command that prints a captured console output and exits with the captured exit code.
PRINT = [sys.executable, "-c", "import sys; sys.stdout.write(open(sys.argv[1], encoding='utf-8').read()); "
         "sys.exit(int(sys.argv[2]))"]
#: The fixed values of the fields that change from run to run.
STAMP = "2026-11-28T12:00:00.000000+00:00"


@dataclass(frozen=True)
class Step:
    """One run of a scenario: write ``files`` and delete ``remove`` (relative to the top), then run pytest with ``args``.

    ``{junit}`` in ``args`` is the path of the JUnit file. ``out`` is the output that the capture keeps:
    "junit" (that file) or "stdout" (the console output). ``folder`` is the folder of the run, relative to the top.
    """

    files: Mapping[str, bytes] = field(default_factory=dict)
    args: tuple[str, ...] = ()
    out: str = "junit"
    folder: str = "."
    remove: tuple[str, ...] = ()


def scenario_sha(steps: Sequence[Step]) -> str:
    """The SHA-256 of the steps of a scenario: each file, each argument, the output and the folder."""
    form = [[sorted((name, data.hex()) for name, data in step.files.items()), list(step.args), step.out, step.folder,
             *([sorted(step.remove)] if step.remove else [])] for step in steps]
    return hashlib.sha256(json.dumps(form, sort_keys=True).encode("utf-8")).hexdigest()


def run_steps(steps: Sequence[Step], top: Path) -> list[tuple[bytes, int]]:
    """Run each step with real pytest in ``top`` (a new folder). Return the output and the exit code of each step.

    The environment has no pytest variable of the calling session, and Python writes no bytecode into the tree.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    found = []
    for index, step in enumerate(steps):
        for name, data in step.files.items():
            (top / name).parent.mkdir(parents=True, exist_ok=True)
            (top / name).write_bytes(data)
        for name in step.remove:
            (top / name).unlink()
        junit = top.parent / f"junit-{index}.xml"
        argv = [sys.executable, "-m", "pytest", *(arg.replace("{junit}", str(junit)) for arg in step.args)]
        proc = subprocess.run(argv, cwd=top / step.folder, env=env, capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=300, check=False)
        found.append((scrub(junit.read_bytes() if step.out == "junit" else proc.stdout, top), proc.returncode))
    return found


def scrub(data: bytes, top: Path) -> bytes:
    """Replace the folders of this machine and each host name, time stamp and duration with a fixed value.

    The root of the run becomes ``/work``, the Python environment ``/venv`` and the Python installation ``/python``
    (a traceback names their files), and the home folder ``/home/user``.
    """
    roots = {str(top): REPORT_ROOT, os.path.realpath(top): REPORT_ROOT, sys.prefix: "/venv",
             os.path.realpath(sys.prefix): "/venv", sys.base_prefix: "/python",
             os.path.realpath(sys.base_prefix): "/python", str(Path.home()): "/home/user",
             os.path.realpath(Path.home()): "/home/user"}
    for root in sorted(roots, key=len, reverse=True):
        data = data.replace(root.encode(), roots[root].encode())
    data = rewrite_host(data)
    data = re.sub(rb'timestamp="[^"]*"', f'timestamp="{STAMP}"'.encode(), data)
    data = re.sub(rb' time="[^"]*"', b' time="0.001"', data)
    return re.sub(rb" in \d+\.\d+s\b", b" in 0.01s", data)


def manifest(family: str) -> dict:
    """The manifest of ``family``: the pytest and Python versions, and the SHA-256 and exit codes of each scenario."""
    path = CAPTURES / family / "manifest.json"
    return json.loads(path.read_bytes()) if path.is_file() else {"scenarios": {}}


def captured(family: str, name: str) -> list[tuple[Path, int]]:
    """The capture file and the exit code of each step of the scenario ``name``."""
    entry = manifest(family)["scenarios"][name]
    return [(CAPTURES / family / output, code) for output, code in zip(entry["outputs"], entry["exit"])]


def output_name(name: str, index: int, step: Step) -> str:
    return f"{name}.{index}.{'xml' if step.out == 'junit' else 'txt'}"


def stale_scenarios(family: str, scenarios: Mapping[str, Sequence[Step]]) -> list[str]:
    """One line for each difference between ``scenarios`` and the manifest of ``family``; empty when they agree."""
    found = manifest(family)
    lines = []
    if found.get("pytest") != pytest.__version__:
        lines.append(f"the captures of {family} are of pytest {found.get('pytest')}, and this is pytest "
                     f"{pytest.__version__}")
    for name, steps in sorted(scenarios.items()):
        entry = found["scenarios"].get(name)
        if entry is None or entry.get("sha256") != scenario_sha(steps):
            lines.append(f"the scenario {name} of {family} is not the scenario of its capture")
            continue
        lines += _stale_outputs(family, entry)
    lines += [f"the capture {name} of {family} has no scenario" for name in sorted(set(found["scenarios"]) - set(scenarios))]
    return lines + ([f"run: uv run python {CAPTURE_SCRIPT} {family}"] if lines else [])


def _stale_outputs(family: str, entry: Mapping) -> list[str]:
    """One line for each output of a scenario whose bytes are not the bytes of its capture (a hand edit, for example)."""
    shas = entry.get("output_sha256")
    if not isinstance(shas, list) or len(shas) != len(entry["outputs"]):
        return [f"the manifest of {family} has no SHA-256 of the outputs of {entry['outputs'][0].split('.')[0]}"]
    lines = []
    for output, sha in zip(entry["outputs"], shas):
        path = CAPTURES / family / output
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            lines.append(f"the output {output} of {family} is not the output of its capture")
    return lines


def cases_of(data: bytes, out: str) -> Counter:
    """The cases of an output: (class name, name, state) for each JUnit test case, or each ID line of a listing."""
    if out == "stdout":
        return Counter(line.strip() for line in data.decode("utf-8", "replace").splitlines() if "::" in line)
    found = Counter()
    # The input is a committed capture or the JUnit file of a pytest run in a temporary folder of this test.
    for case in ET.fromstring(data).iter("testcase"):  # noqa: S314
        state = next((child.tag for child in case if child.tag in ("skipped", "failure", "error")), "passed")
        found[(case.get("classname"), case.get("name"), state)] += 1
    return found


def live_mismatches(family: str, scenarios: Mapping[str, Sequence[Step]], names: Sequence[str],
                    tmp_path: Path) -> list[str]:
    """Run real pytest on the scenarios ``names``. One line for each step whose cases or exit code differ."""
    lines = []
    for name in names:
        top = tmp_path / name / "repo"
        top.mkdir(parents=True)
        steps = scenarios[name]
        for index, ((data, code), (path, kept)) in enumerate(zip(run_steps(steps, top), captured(family, name))):
            out = steps[index].out
            if code != kept or cases_of(data, out) != cases_of(path.read_bytes(), out):
                lines.append(f"{name} step {index}: real pytest gives exit {code} and {sorted(cases_of(data, out))}, "
                             f"the capture gives exit {kept} and {sorted(cases_of(path.read_bytes(), out))}")
    return lines
