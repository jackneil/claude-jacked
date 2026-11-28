"""Make the two coverage files of the coverage sample project from real runs (ruling 11).

Run it from the repository root:

    uv run python tests/fixtures/testdiet/capture.py coverage

The capture uses the Python of this environment, with pytest, pytest-cov and
coverage at the versions of ``uv.lock``. It downloads nothing and installs
nothing. It does not run the other sample runs.

The script:

1. copies ``projects/pytest_coverage`` to a new temporary folder;
2. runs pytest with a Cobertura report (``--cov=. --cov-report=xml``): the
   before run;
3. removes ``tests/test_divide.py``, the only test file of ``divide``, and
   runs pytest again: the after run;
4. changes one value in each output: the absolute root of the temporary
   project becomes ``/work``;
5. stops when an output still holds a private value of this machine;
6. writes ``before.xml``, ``after.xml`` and ``PROVENANCE.json`` into
   ``coverage/``.

The script changes no other byte of a report.
"""

from __future__ import annotations

import datetime
import getpass
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import socket
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PROJECT = HERE / "projects" / "pytest_coverage"
OUT = HERE / "coverage"
#: The test file that the after run does not have: the only test file of ``divide``.
REMOVED = "tests/test_divide.py"

sys.path.insert(0, str(REPO_ROOT))
from tests._testdiet import REPORT_ROOT  # noqa: E402
from tests.fixtures.testdiet.capture import _check_private  # noqa: E402 -- one privacy check for each capture
from tests.fixtures.testdiet.capture_tools import CaptureError, run_command  # noqa: E402

#: The packages of the capture, read from this environment (``uv.lock`` pins them).
PACKAGES = ("pytest", "pytest-cov", "coverage")
DOCS = {"pytest-cov": "https://pytest-cov.readthedocs.io/en/latest/reporting.html",
        "coverage": "https://coverage.readthedocs.io/en/latest/cmd.html#xml-reporting-coverage-xml"}
#: The variables that would change the run: a plugin list, a path, the coverage settings of the parent run.
DROP = ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "COVERAGE_PROCESS_START", "COVERAGE_RCFILE",
        "COV_CORE_SOURCE", "COV_CORE_CONFIG", "COV_CORE_DATAFILE")


def _argv() -> list[str]:
    return [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist", "--rootdir", ".",
            "--cov=.", "--cov-report=xml:coverage.xml", "-q", "tests"]


def project_sha(root: Path) -> str:
    """The SHA-256 of the sample project: each file path from ``root`` and its bytes, in path order. No bytecode."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def run_once(work: Path, env: dict[str, str], roots: list[str]) -> bytes:
    """Run pytest-cov in ``work`` and return its Cobertura file, with each of ``roots`` replaced by the report root."""
    proc = run_command(_argv(), work, env, check=False)
    if proc.returncode != 0:
        raise CaptureError(f"the coverage run exited {proc.returncode}\n{(proc.stdout + proc.stderr).decode()}")
    data = (work / "coverage.xml").read_bytes()
    (work / "coverage.xml").unlink()
    for root in roots:
        data = data.replace(root.encode(), REPORT_ROOT.encode())
    return data


def main() -> int:
    private = {"host": socket.gethostname(), "login": getpass.getuser(), "home": str(Path.home())}
    env = {name: value for name, value in os.environ.items() if name not in DROP}
    with tempfile.TemporaryDirectory(prefix="testdiet-coverage-") as tmp_name:
        tmp = Path(tmp_name)
        work = tmp / "work"
        shutil.copytree(PROJECT, work)
        roots = sorted({str(work), str(work.resolve())}, key=len, reverse=True)
        before = run_once(work, env, roots)
        (work / REMOVED).unlink()
        after = run_once(work, env, roots)
    versions = {name: importlib.metadata.version(name) for name in PACKAGES}
    argv = ["python", *_argv()[1:]]
    provenance = {
        "date": datetime.date.today().isoformat(),
        "script": "tests/fixtures/testdiet/capture.py coverage",
        "system": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "packages": versions,
        "docs": DOCS,
        "project": "projects/pytest_coverage",
        "project_sha256": project_sha(PROJECT),
        "runs": [{"name": "before", "argv": argv, "file": "before.xml"},
                 {"name": "after", "argv": argv, "removed": [REMOVED], "file": "after.xml"}],
        "changes": [f"The absolute root of the temporary project is replaced by {REPORT_ROOT}."],
    }
    text = (json.dumps(provenance, indent=2) + "\n").encode()
    for label, data in (("before.xml", before), ("after.xml", after), ("PROVENANCE.json", text)):
        _check_private(label, data, private)
    OUT.mkdir(exist_ok=True)
    (OUT / "before.xml").write_bytes(before)
    (OUT / "after.xml").write_bytes(after)
    (OUT / "PROVENANCE.json").write_bytes(text)
    print(f"wrote before.xml, after.xml and PROVENANCE.json to {OUT.relative_to(REPO_ROOT)}")
    return 0
