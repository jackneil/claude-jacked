"""Capture the real pytest runs of the scenario tests of jacked.testdiet.

Run it from the repository root, with the names of the families to capture (no name captures each family):

    uv run python tests/fixtures/testdiet/capture_runs.py rename_facts

The scenario tests replay these captures, so they start no pytest of their own. The scenarios of each family are in
its test module (``FAMILIES`` below). For each scenario, the script:

1. makes a new temporary folder, and runs each step there (tests/_testdiet_captures.py, ``run_steps``): it writes
   the files of the step, then runs the pytest of this environment (``sys.executable -m pytest``) with the
   arguments of the step;
2. changes the root of the temporary folder to ``/work``, and each host name, time stamp and duration to a fixed
   value (``scrub``);
3. stops when an output still holds a private value of this machine;
4. writes the output of each step into ``captures/<family>/`` and writes ``captures/<family>/manifest.json``: the
   pytest and Python versions, and the SHA-256, the output files and the exit codes of each scenario.

It removes the old files of each family that it captures. The fast test of each family fails when a scenario or the
pytest version is not the one of the manifest; the live test of each family runs real pytest on some scenarios and
compares the cases with the captures.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib
import json
import platform
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from jacked.testdiet import privacy  # noqa: E402
from tests._testdiet import private_hits  # noqa: E402
from tests._testdiet_captures import CAPTURES, output_name, run_steps, scenario_sha  # noqa: E402

#: family: the test module that holds its scenarios (the mapping ``CAPTURE_SCENARIOS``).
FAMILIES = {
    "clone_verify": "tests.unit.test_testdiet_clone_verify",
    "pytest_configs": "tests.unit.test_testdiet_collect",
    "real_batch": "tests.unit.test_testdiet_real_batch",
    "rename_facts": "tests.unit.test_testdiet_rename_facts",
    "rootdir": "tests.unit.test_testdiet_rootdir",
}


class CaptureError(Exception):
    pass


def capture(family: str) -> int:
    scenarios = importlib.import_module(FAMILIES[family]).CAPTURE_SCENARIOS
    folder = CAPTURES / family
    machine = privacy.machine_values()
    entries, outputs = {}, {}
    with tempfile.TemporaryDirectory(prefix="testdiet-capture-") as tmp:
        for name, steps in sorted(scenarios.items()):
            top = Path(tmp) / name / "repo"
            top.mkdir(parents=True)
            found = run_steps(steps, top)
            if name.startswith("test"):
                raise CaptureError(f"the scenario {name} starts with test: pytest collects test*.txt as a doctest")
            names = [output_name(name, index, step) for index, step in enumerate(steps)]
            for output, (data, _) in zip(names, found):
                if private_hits(data.decode("utf-8", "replace"), machine):
                    raise CaptureError(f"{output} still holds a private value of this machine; nothing written")
                outputs[output] = data
            entries[name] = {"sha256": scenario_sha(steps), "outputs": names, "exit": [code for _, code in found],
                             "output_sha256": [hashlib.sha256(data).hexdigest() for data, _ in found]}
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    for output, data in outputs.items():
        (folder / output).write_bytes(data)
    value = {"date": datetime.date.today().isoformat(), "pytest": pytest.__version__,
             "python": platform.python_version(), "system": f"{platform.system()} {platform.machine()}",
             "script": "tests/fixtures/testdiet/capture_runs.py", "scenarios": entries}
    (folder / "manifest.json").write_text(json.dumps(value, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{family}: {len(entries)} scenarios, {len(outputs)} outputs")
    return 0


def main(argv: list[str]) -> int:
    names = argv or sorted(FAMILIES)
    unknown = [name for name in names if name not in FAMILIES]
    if unknown:
        print(f"no family {', '.join(unknown)}; the families are {', '.join(sorted(FAMILIES))}", file=sys.stderr)
        return 2
    for name in names:
        capture(name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
