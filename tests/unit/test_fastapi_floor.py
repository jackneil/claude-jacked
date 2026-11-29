"""The FastAPI floor of pyproject.toml covers what jacked/api/threaded_json.py needs.

- threaded_json imports fastapi.exceptions.EndpointContext and passes
  endpoint_ctx= to ResponseValidationError. Both first appeared in FastAPI
  0.124.0 (release notes: "Improve tracebacks by adding endpoint metadata",
  PR #14306). With a lower floor, a shared or pip env that keeps FastAPI
  0.118 to 0.123 satisfies the declared range, and the dashboard service
  fails at import.
- threaded_json.model_response encodes a route with a response model with
  model_dump_json, as FastAPI does from 0.130.0 on (release notes:
  "Serialize JSON response with Pydantic (in Rust), when there's a Pydantic
  return type or response model", PR #14962). Before 0.130.0 FastAPI
  encoded such a route with json.dumps, so the bytes differ (1e-07 against
  1e-7): test_threaded_json.py fails on FastAPI 0.124 to 0.129.
"""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Each FastAPI behavior that threaded_json needs, with the first release
# that has it.
NEWEST_FASTAPI_API = {
    "fastapi.exceptions.EndpointContext": (0, 124, 0),
    "a route with a response model is encoded in pydantic (Rust)": (0, 130, 0),
}


def _floor(requirement):
    m = re.search(r">=\s*([0-9][0-9.]*)", requirement)
    assert m, requirement
    return tuple(int(p) for p in m.group(1).split("."))


def _fastapi_requirement():
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    found = [d for d in deps if re.match(r"fastapi\b", d)]
    assert len(found) == 1, found
    return found[0]


def _padded(version):
    return version + (0,) * (3 - len(version))


def test_the_fastapi_floor_has_every_name_that_jacked_imports():
    floor = _padded(_floor(_fastapi_requirement()))
    for name, first in NEWEST_FASTAPI_API.items():
        assert floor >= first, f"{name} first appeared in FastAPI {'.'.join(map(str, first))}; the floor is {floor}"


def test_the_import_that_needs_the_floor_is_the_one_that_jacked_has():
    """A new import of a newer name must add a row above, or this map goes stale."""
    text = (ROOT / "jacked" / "api" / "threaded_json.py").read_text(encoding="utf-8")
    assert "from fastapi.exceptions import EndpointContext" in text


def test_the_locked_fastapi_meets_the_floor():
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    m = re.search(r'\[\[package\]\]\nname = "fastapi"\nversion = "([0-9.]+)"', lock)
    assert m, "uv.lock has no fastapi package"
    assert _padded(tuple(int(p) for p in m.group(1).split("."))) >= _padded(_floor(_fastapi_requirement()))
