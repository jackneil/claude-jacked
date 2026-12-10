"""/reimagine's jobs file under failure: unknown creates, overlapping runs, crashed writes.

The CLI and the network stay blocked here exactly as in test_reimagine_render.py:
its autouse ``_no_real_cli`` fixture is imported by name, and each test that
runs a create installs that file's fake CLI.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys

import pytest

from tests.unit.skills.test_reimagine_render import (  # noqa: F401 - fixtures
    CREATE,
    SCRIPTS,
    _no_real_cli,
    cli,
    fake_subprocess,
    job,
    jobs_of,
    repo,
    rewrite,
    run,
    uid,
)
from tests.unit.skills.test_show_me_manifest import shot

import hf_cli  # noqa: E402  (on sys.path from test_reimagine_render)
import render  # noqa: E402


def test_a_create_that_times_out_is_recorded_unknown_and_a_rerun_never_pays_for_it_again(
        job, cli, capsys, monkeypatch):  # noqa: F811
    """Defect: a create that timed out raised before the jobs file was written, so a rerun
    created (and paid for) the same render again."""
    answer_so_far = cli.run

    def second_create_times_out(argv, **kwargs):
        if argv[3] == "create" and cli.created == 1:
            cli.created += 1
            cli.calls.append(list(argv[2:]))
            raise subprocess.TimeoutExpired(argv, 300, output=b"half an answer")
        return answer_so_far(argv, **kwargs)

    monkeypatch.setattr(hf_cli, "subprocess", fake_subprocess(second_create_times_out))
    code, text = run(capsys, *CREATE[:1], job, *CREATE[1:])
    assert code == 2 and "took over" in text
    assert jobs_of(job)["settings.b"] == {"screen": "settings", "direction": "b", "ids": [],
                                          "outcome": "unknown", "said": "half an answer"}

    cli.calls.clear()
    code, text = run(capsys, *CREATE[:1], job, *CREATE[1:])
    assert code == 0, text
    assert cli.verbs() == ["cost", "cost", "create", "create"]  # home.a and home.b only
    assert "settings.b: skipped" in text and "Higgsfield history" in text
    assert jobs_of(job)["settings.b"]["outcome"] == "unknown"


def test_a_ctrl_c_during_a_create_is_recorded_unknown(job, cli, monkeypatch):  # noqa: F811
    """Defect: Ctrl-C while a paid create ran left no record, so a rerun paid for it again."""
    answer_so_far = cli.run

    def first_create_interrupted(argv, **kwargs):
        if argv[3] == "create":
            raise KeyboardInterrupt
        return answer_so_far(argv, **kwargs)

    monkeypatch.setattr(hf_cli, "subprocess", fake_subprocess(first_create_interrupted))
    with pytest.raises(KeyboardInterrupt):
        render.main([CREATE[0], str(job), *CREATE[1:]])
    assert jobs_of(job)["settings.a"]["outcome"] == "unknown"
    assert not list(job.parent.glob("*.lock"))


def test_a_create_killed_without_an_exception_still_leaves_its_record(job, cli, capsys, monkeypatch):  # noqa: F811
    """Defect: a run killed mid-create (a harness timeout, a closed terminal) ran no handler,
    so the paid render had no record and the next run created it again."""
    answer_so_far = cli.run
    seen_on_disk = []

    def killed_in_first_create(argv, **kwargs):
        if argv[3] == "create":
            seen_on_disk.append(jobs_of(job).get("settings.a", {}).get("outcome"))
            raise SystemExit(137)  # nothing in create catches it, like a kill
        return answer_so_far(argv, **kwargs)

    monkeypatch.setattr(hf_cli, "subprocess", fake_subprocess(killed_in_first_create))
    with pytest.raises(SystemExit):
        render.main([CREATE[0], str(job), *CREATE[1:]])
    assert seen_on_disk == ["unknown"]
    (job.parent / (job.stem + ".jobs.lock")).unlink(missing_ok=True)  # what the refusal says to do
    monkeypatch.setattr(hf_cli, "subprocess", fake_subprocess(answer_so_far))
    cli.calls.clear()
    code, text = run(capsys, *CREATE[:1], job, *CREATE[1:])
    assert code == 0, text
    creates = [c for c in cli.calls if c[1] == "create"]
    assert len(creates) == 3 and "settings.a: skipped" in text


def test_an_older_temp_file_loses_to_the_newer_jobs_file(job, tmp_path):  # noqa: F811
    """Defect: any leftover temp that parsed beat the jobs file, so an old temp with fewer
    records made a rerun create (and pay for) renders the jobs file already had."""
    main = job.with_name(job.stem + ".jobs.json")
    stale = job.with_name(main.name + ".12345.tmp")
    stale.write_text(json.dumps({"renders": {}}), encoding="utf-8")
    main.write_text(json.dumps({"renders": {"settings.a": {"ids": [uid(1)]}}}), encoding="utf-8")
    os.utime(stale, ns=(1, 1))
    assert "settings.a" in render.load_jobs(main)["renders"]
    planted = job.with_name(main.name + ".x.tmp")
    planted.write_text(json.dumps({"renders": {}}), encoding="utf-8")
    assert "settings.a" in render.load_jobs(main)["renders"]


def test_a_second_run_is_refused_while_the_lock_is_held_and_the_lock_goes_after(
        job, cli, capsys, monkeypatch):  # noqa: F811
    """Defect: two overlapping create runs each priced and created from their own snapshot
    of the jobs file, double-spending and losing a record."""
    lock = job.parent / "job.jobs.lock"
    answer_so_far = cli.run
    inner: list[int] = []

    def overlap_on_first_create(argv, **kwargs):
        if argv[3] == "create" and not inner:
            inner.append(render.main([str(a) for a in (CREATE[0], job, *CREATE[1:])]))
            assert lock.read_text(encoding="ascii") == str(os.getpid())  # the refusal kept it
        return answer_so_far(argv, **kwargs)

    monkeypatch.setattr(hf_cli, "subprocess", fake_subprocess(overlap_on_first_create))
    code, text = run(capsys, *CREATE[:1], job, *CREATE[1:])
    assert code == 0 and inner == [2]
    assert "job.jobs.lock" in text and f"pid {os.getpid()}" in text
    assert cli.verbs() == ["cost"] * 4 + ["create"] * 4  # the refused run priced nothing
    assert not lock.exists()


def test_a_temp_file_that_parses_wins_over_the_stale_main_file(job, cli, capsys):  # noqa: F811
    """Defect: a write that stopped between its temp file and its rename left the newer
    record only in the temp; the main file won the next load, so the render was paid again."""
    main = job.parent / "job.jobs.json"
    main.write_text(json.dumps({"renders": {}}), encoding="utf-8")
    left = job.parent / "job.jobs.json.4242.tmp"
    left.write_text(json.dumps({"renders": {"settings.a": {
        "screen": "settings", "direction": "a", "ids": [uid(9)]}}}), encoding="utf-8")
    broken = job.parent / "job.jobs.json.4343.tmp"
    broken.write_text("{\"renders\": {", encoding="utf-8")
    stamp = main.stat().st_mtime_ns
    os.utime(left, ns=(stamp + 10**9, stamp + 10**9))
    os.utime(broken, ns=(stamp + 2 * 10**9, stamp + 2 * 10**9))  # newest, but does not parse

    code, text = run(capsys, *CREATE[:1], job, *CREATE[1:])
    assert code == 0, text
    assert cli.verbs() == ["cost"] * 3 + ["create"] * 3
    assert jobs_of(job)["settings.a"]["ids"] == [uid(9)]
    assert not list(job.parent.glob("*.tmp"))  # the save cleared what the crash left


def test_the_off_switch_in_the_job_or_image_repo_refuses_from_any_working_folder(
        job, repo, tmp_path, cli, capsys, monkeypatch):  # noqa: F811
    """Defect: the off switch was read from the working folder's repo only, so a run from
    another folder priced and uploaded screens of a repo that turned /reimagine off."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "reimagine.off").write_text("", encoding="utf-8")
    for argv in (("cost", "--approved-upload"), CREATE):
        code, text = run(capsys, argv[0], job, *argv[1:])
        assert code == 2 and "reimagine.off" in text and "the job file" in text

    (repo / ".claude" / "reimagine.off").unlink()
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (other / ".claude").mkdir()
    (other / ".claude" / "reimagine.off").write_text("", encoding="utf-8")
    image = shot(other, "shots/settings.png")
    rewrite(job, screens=[{"id": "settings", "label": "Settings", "image": str(image)}])
    code, text = run(capsys, "cost", job, "--approved-upload", "--image-root", other)
    assert code == 2 and "reimagine.off" in text and "screen settings" in text
    assert cli.calls == []


def test_a_missing_show_me_exits_2_like_every_other_refusal(tmp_path):
    """Defect: render.py exited 1 through sys.exit(message) when /show-me was missing,
    while every other refusal exits 2."""
    copy = tmp_path / "skills" / "reimagine" / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    proc = subprocess.run([sys.executable, "-I", str(copy / "render.py"), "--help"],
                          capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 2
    assert "/reimagine needs /show-me installed" in proc.stderr


def test_a_path_the_console_cannot_encode_prints_escaped_instead_of_failing(
        repo, cli, monkeypatch):  # noqa: F811
    """Defect: under -I on Windows, printing a path with a character outside the console
    code page raised UnicodeEncodeError after the work was done."""
    folder = repo / "rédesign-名"
    shot(folder, "shots/settings.png")
    path = folder / "job.json"
    path.write_text(json.dumps({
        "title": "Settings redesign", "key": "settings-redesign", "private": False,
        "screens": [{"id": "settings", "label": "Settings", "image": "shots/settings.png"}],
        "directions": [{"key": "a", "label": "Direction A", "prompt": "Pack it tighter."}]}),
        encoding="utf-8")
    console = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr(sys, "stdout", console)
    assert render.main(["cost", str(path), "--approved-upload"]) == 0
    console.flush()
    assert b"\\u540d" in console.buffer.getvalue()
