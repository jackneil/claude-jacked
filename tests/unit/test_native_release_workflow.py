"""Structural and supply-chain tests for the native build & release workflows."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
_SHA_PIN_RE = re.compile(r"^[0-9a-f]{40}$")
_GHA_EXPR_IN_RUN_RE = re.compile(r"\$\{\{")


def _load_workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_native_workflows_have_empty_top_level_permissions():
    for fname in ("build-native.yml", "release-native.yml", "tests.yml"):
        wf = _load_workflow(fname)
        assert wf.get("permissions") == {}, f"{fname} must declare workflow-level permissions: {{}}"


def test_build_native_has_zero_secrets_zero_environments_and_zero_id_token():
    text = (WORKFLOWS / "build-native.yml").read_text(encoding="utf-8")
    assert "secrets." not in text
    wf = _load_workflow("build-native.yml")
    for job_name, job in wf["jobs"].items():
        assert "environment" not in job, f"{job_name} in build-native.yml must not use environment"
        perms = job.get("permissions", {})
        assert perms.get("id-token") != "write", f"{job_name} must not request id-token: write"


def test_native_workflows_pin_all_actions_and_harden_checkouts():
    for fname in ("build-native.yml", "release-native.yml"):
        wf = _load_workflow(fname)
        for job_name, job in wf["jobs"].items():
            for idx, step in enumerate(job.get("steps", [])):
                uses = step.get("uses")
                if uses:
                    assert "@" in uses, f"{fname}:{job_name}[{idx}] missing pin: {uses}"
                    ref = uses.split("@", 1)[1]
                    assert _SHA_PIN_RE.fullmatch(ref), f"{fname}:{job_name}[{idx}] must pin 40-hex SHA: {uses}"
                    if uses.startswith("actions/checkout@"):
                        assert step.get("with", {}).get("persist-credentials") is False, (
                            f"{fname}:{job_name}[{idx}] checkout must set persist-credentials: false"
                        )
                run_script = step.get("run")
                if run_script:
                    assert not _GHA_EXPR_IN_RUN_RE.search(run_script), (
                        f"{fname}:{job_name}[{idx}] must pass GitHub expressions via env:, not raw template expressions in run:"
                    )


def test_signing_jobs_use_release_environment_and_no_python_or_uv():
    wf = _load_workflow("release-native.yml")
    for job_name in ("sign-windows", "sign-mac"):
        job = wf["jobs"][job_name]
        assert job["environment"] == "release"
        for step in job["steps"]:
            uses = step.get("uses", "")
            assert not uses.startswith("actions/setup-python@"), f"{job_name} must not set up Python"
            run_text = (step.get("run") or "").lower()
            assert "pip " not in run_text and "uv " not in run_text and "python" not in run_text, (
                f"{job_name} must run zero Python/pip/uv commands"
            )

    pub = wf["jobs"]["publish-assets"]
    assert pub["permissions"] == {"contents": "write"}
    pub_runs = "\n".join(s.get("run", "") for s in pub["steps"])
    assert "packaging/sums.py" in pub_runs
    assert "gh release upload" in pub_runs


def test_tests_yml_rehearses_native_build_without_uploading():
    wf = _load_workflow("tests.yml")
    rehearsal = wf["jobs"]["native-rehearsal"]
    assert rehearsal["uses"] == "$/.github/workflows/build-native.yml"
    assert rehearsal["permissions"] == {"contents": "read"}
    assert rehearsal["with"] == {"upload": False}
