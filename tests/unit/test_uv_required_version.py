"""pyproject.toml sets the uv version range that may write uv.lock.

CI installs one hash-locked uv (.github/requirements/ci-uv.txt) and runs
``uv lock --check``. An older uv (Homebrew uv 0.10.2 on a dev machine)
rewrote ``revision = 5`` to 3 and about 15 dependency markers of uv.lock,
so CI then failed the lock check. ``[tool.uv] required-version`` makes an
older uv stop with an error before it writes the lock.
"""

import re
import tomllib
from pathlib import Path

from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parents[2]


def _required():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    value = config.get("tool", {}).get("uv", {}).get("required-version")
    assert value, "pyproject.toml has no [tool.uv] required-version"
    return SpecifierSet(value)


def test_the_ci_uv_is_in_the_required_range():
    ci = re.search(r"^uv==([0-9.]+)", (ROOT / ".github/requirements/ci-uv.txt").read_text(encoding="utf-8"), re.M)
    assert ci, "ci-uv.txt pins no uv"
    assert ci.group(1) in _required()


def test_a_uv_that_rewrites_the_lock_is_out_of_the_range():
    assert "0.10.2" not in _required()
