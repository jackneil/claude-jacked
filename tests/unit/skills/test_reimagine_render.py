"""/reimagine's render.py (AC12): job checks, prompts, spend and privacy refusals.

The Higgsfield CLI is never run here: an autouse fixture swaps the
``subprocess`` module that ``hf_cli`` calls and blocks every download, and
each test installs a fake CLI that answers with the shapes the CLI gave the
seed script (``{"credits": 1.75}`` for a price, ids under ``id``/``job_id``,
image URLs anywhere in a wait answer). The one exception is the Windows test
marked ``real_process``, which runs node against a stub JS entry beside a stub
``higgsfield.cmd`` to prove the ``.cmd`` never runs.
"""

from __future__ import annotations

import doctest
import json
import os
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.skills.test_show_me_manifest import SCRIPTS as SHOW_ME_SCRIPTS
from tests.unit.skills.test_show_me_manifest import shot

SCRIPTS = SHOW_ME_SCRIPTS.parents[1] / "reimagine" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hf_cli  # noqa: E402
import jobspec  # noqa: E402
import manifest  # noqa: E402
import render  # noqa: E402

REAL_RESOLVE = hf_cli.resolve_cli
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
RESULT_PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64


def uid(n: int) -> str:
    """The id of the Nth job the fake CLI creates."""
    return f"0b7c6f43-2d0a-4e3b-9a51-{n:012d}"


@pytest.fixture(autouse=True)
def _no_real_cli(monkeypatch):
    """No test reaches the real CLI or the network unless it says so."""
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached subprocess.run in hf_cli without a fake")

    def no_network(request):
        raise AssertionError("a test reached the network without a fake")

    monkeypatch.setattr(hf_cli, "subprocess", SimpleNamespace(
        run=refuse, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(hf_cli, "_open", no_network)
    monkeypatch.setattr(hf_cli, "resolve_cli", lambda: ["node.exe", "higgsfield.js"])


class FakeCli:
    """The CLI, answering in the recorded shapes; ``fail_create_at`` stops the Nth create."""

    def __init__(self, price: float = 1.75, fail_create_at: int | None = None):
        self.calls: list[list[str]] = []
        self.price = price
        self.fail_create_at = fail_create_at
        self.created = 0

    def run(self, argv, **kwargs):
        args = list(argv[2:])
        self.calls.append(args)
        assert args[-1] == "--json" and kwargs.get("shell") is not True
        verb = args[1]
        if verb == "cost":
            return self._ok({"credits": self.price})
        if verb == "create":
            self.created += 1
            if self.created == self.fail_create_at:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="server said no")
            job_id = uid(self.created)
            return self._ok({"job_set": {"id": job_id, "jobs": [{"job_id": job_id}]}})
        if verb == "wait":
            return self._ok({"status": "completed", "results": [
                {"url": "https://cdn.example.com/thumb.webp"},
                {"url": "https://cdn.example.com/input.png"},
                {"raw": {"url": f"https://cdn.example.com/{args[2]}.png"}}]})
        raise AssertionError(f"unexpected CLI call {args}")

    def verbs(self) -> list[str]:
        return [c[1] for c in self.calls]

    @staticmethod
    def _ok(answer) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(answer), stderr="")


@pytest.fixture
def cli(monkeypatch) -> FakeCli:
    fake = FakeCli()
    monkeypatch.setattr(hf_cli, "subprocess", SimpleNamespace(
        run=fake.run, TimeoutExpired=subprocess.TimeoutExpired))
    return fake


class FakeResponse:
    def __init__(self, data: bytes, url: str, length: str | None = None):
        self._data, self._url = data, url
        self.headers = {} if length is None else {"Content-Length": length}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size: int = -1) -> bytes:
        chunk, self._data = (self._data, b"") if size < 0 else (self._data[:size], self._data[size:])
        return chunk

    def geturl(self) -> str:
        return self._url


@pytest.fixture
def web(monkeypatch) -> list[str]:
    """Every https download answers RESULT_PNG; the list records the URLs."""
    seen: list[str] = []

    def opened(request):
        seen.append(request.full_url)
        return FakeResponse(RESULT_PNG, request.full_url)

    monkeypatch.setattr(hf_cli, "_open", opened)
    return seen


def job_data(**top) -> dict:
    data = {
        "title": "Settings redesign", "key": "settings-redesign", "private": False,
        "context": "A web app people use to manage their team.",
        "screens": [{"id": "settings", "label": "Settings", "note": "Where people change their plan.",
                     "image": "shots/settings.png"},
                    {"id": "home", "label": "Home", "image": "shots/home.png"}],
        "directions": [{"key": "a", "label": "Direction A", "hint": "denser", "prompt": "Pack it tighter."},
                       {"key": "b", "label": "Direction B", "prompt": "Lead with the next action."}],
    }
    data.update(top)
    return data


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A repo folder (with .git) holding the job folder; the cwd is the repo."""
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    monkeypatch.chdir(root)
    return root


def write_job(folder: Path, **top) -> Path:
    shot(folder, "shots/settings.png")
    shot(folder, "shots/home.png", PNG + b"home")
    path = folder / "job.json"
    path.write_text(json.dumps(job_data(**top)), encoding="utf-8")
    return path


@pytest.fixture
def job(repo) -> Path:
    return write_job(repo / "redesign")


def run(capsys, *argv) -> tuple[int, str]:
    code = render.main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


# --- doctests, -I and the sibling skill ---------------------------------------


@pytest.mark.parametrize("module", [hf_cli, jobspec, render], ids=lambda m: m.__name__)
def test_the_doctests_pass(module):
    assert doctest.testmod(module).failed == 0


def test_render_help_runs_under_isolated_python():
    proc = subprocess.run([sys.executable, "-I", str(SCRIPTS / "render.py"), "--help"],
                          capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "cost" in proc.stdout and "manifest" in proc.stdout


def test_render_stops_when_show_me_is_not_installed(tmp_path):
    copy = tmp_path / "skills" / "reimagine" / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    proc = subprocess.run([sys.executable, "-I", str(copy / "render.py"), "--help"],
                          capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode != 0
    assert "/reimagine needs /show-me installed" in proc.stderr


# --- job validation -----------------------------------------------------------


def test_a_good_job_loads_with_resolved_images_and_default_params(job):
    loaded = jobspec.load_job(job)
    assert [s["id"] for s in loaded["screens"]] == ["settings", "home"]
    assert loaded["screens"][0]["image"] == (job.parent / "shots/settings.png").resolve()
    assert loaded["params"] == jobspec.DEFAULT_PARAMS
    assert loaded["fence"] is False


@pytest.mark.parametrize(("change", "field"), [
    ({"private": None}, "private"),
    ({"key": "Bad Key"}, "key"),
    ({"screens": [{"id": "Settings!", "label": "S", "image": "shots/settings.png"}]}, "screens[0].id"),
    ({"screens": [{"id": "s", "label": "S", "image": "shots/nope.png"}]}, "screens[0].image"),
    ({"directions": [{"key": "today", "label": "T", "prompt": "x"}]}, "directions[0].key"),
    ({"directions": [{"key": "a", "label": "A", "prompt": "x"}, {"key": "a", "label": "B", "prompt": "y"}]},
     "directions[1].key"),
    ({"directions": [{"key": "a", "label": "A"}]}, "directions[0].prompt"),
    ({"directions": [{"key": k, "label": k, "prompt": "x"} for k in "abcd"]}, "directions"),
    ({"directions": []}, "directions"),
    ({"fence": "yes"}, "fence"),
    ({"params": {"enable_web_search": True}}, "params.enable_web_search"),
    ({"params": {"image_references": "/etc/passwd"}}, "params.image_references"),
    ({"params": {"output_format": "svg"}}, "params.output_format"),
    ({"screens": "settings"}, "screens"),
])
def test_a_bad_job_is_refused_naming_the_field(job, change, field):
    job.write_text(json.dumps(job_data(**change)), encoding="utf-8")
    with pytest.raises(manifest.ManifestError) as caught:
        jobspec.load_job(job)
    assert caught.value.field == field


def test_job_images_follow_the_show_me_image_rules(job, tmp_path):
    outside = shot(tmp_path, "elsewhere/outside.png")
    shot(job.parent, "shots/fake.png", b"<svg xmlns='x'/>")
    shot(job.parent, "shots/logo.svg", b"<svg xmlns='x'/>")
    for image, words in ((str(outside), "outside"), ("../elsewhere/outside.png", "outside"),
                         ("shots/fake.png", "not a PNG"), ("shots/logo.svg", "SVG")):
        screens = [{"id": "s", "label": "S", "image": image}]
        job.write_text(json.dumps(job_data(screens=screens)), encoding="utf-8")
        with pytest.raises(manifest.ManifestError, match=words) as caught:
            jobspec.load_job(job)
        assert caught.value.field == "screens[0].image"
    job.write_text(json.dumps(job_data(screens=[{"id": "s", "label": "S", "image": str(outside)}])),
                   encoding="utf-8")
    assert jobspec.load_job(job, image_root=outside.parent)["screens"][0]["image"] == outside.resolve()


def test_a_banned_word_in_a_label_refuses_the_job_and_allow_words_lets_it_through(job):
    labelled = [{"key": "a", "label": "Card layout", "prompt": "x"}]
    job.write_text(json.dumps(job_data(directions=labelled)), encoding="utf-8")
    with pytest.raises(manifest.ManifestError, match="Card layout") as caught:
        jobspec.load_job(job)
    assert caught.value.field == "labels"
    job.write_text(json.dumps(job_data(directions=labelled, allowWords=["card"])), encoding="utf-8")
    assert jobspec.load_job(job)["directions"][0]["label"] == "Card layout"


# --- prompts --------------------------------------------------------------------


def test_the_default_prompt_is_the_free_one(job):
    loaded = jobspec.load_job(job)
    text = jobspec.prompt(loaded, loaded["screens"][0], loaded["directions"][0])
    assert "free to rethink the layout" in text
    assert "same pane layout" not in text
    for part in ("A web app people use to manage their team.", "Where people change their plan.",
                 "Pack it tighter.", "not a device mockup"):
        assert part in text


def test_the_layout_only_fence_is_on_request(job):
    job.write_text(json.dumps(job_data(fence=True)), encoding="utf-8")
    loaded = jobspec.load_job(job)
    text = jobspec.prompt(loaded, loaded["screens"][1], loaded["directions"][1])
    assert "same pane layout" in text and "free to rethink" not in text
    assert "Lead with the next action." in text


def test_render_args_carry_the_screenshot_and_the_params(job):
    loaded = jobspec.load_job(job)
    args = jobspec.render_args(loaded, loaded["screens"][0], loaded["directions"][0])
    assert args[:2] == ["nano_banana_3", "--prompt"]
    assert args[args.index("--image-references") + 1] == str(loaded["screens"][0]["image"])
    assert args[args.index("--resolution") + 1] == "2k"
    assert args[args.index("--output_format") + 1] == "png"


# --- privacy and spend refusals ---------------------------------------------------


def test_cost_lints_before_it_prices(job, cli, capsys):
    job.write_text(json.dumps(job_data(title="Pick a card")), encoding="utf-8")
    code, text = run(capsys, "cost", job, "--approved-upload")
    assert code == 2 and "Pick a card" in text
    assert cli.calls == []


def test_a_private_job_never_prices_or_renders(job, cli, capsys):
    job.write_text(json.dumps(job_data(private=True)), encoding="utf-8")
    for argv in (("cost", job, "--approved-upload"),
                 ("create", job, "--yes", "--approved-upload", "--max-credits", "50")):
        code, text = run(capsys, *argv)
        assert code == 2 and "private" in text
    assert cli.calls == []


def test_reimagine_off_in_the_repo_turns_it_off(job, repo, cli, capsys, monkeypatch):
    (repo / ".claude").mkdir()
    (repo / ".claude" / "reimagine.off").write_text("", encoding="utf-8")
    monkeypatch.chdir(job.parent)  # a sub-folder: the walk finds the repo root
    for argv in (("cost", job, "--approved-upload"),
                 ("create", job, "--yes", "--approved-upload", "--max-credits", "50")):
        code, text = run(capsys, *argv)
        assert code == 2 and "reimagine.off" in text
    assert cli.calls == []


@pytest.mark.parametrize("missing", ["--yes", "--approved-upload", "--max-credits"])
def test_create_needs_every_consent_flag(job, cli, capsys, missing):
    flags = ["--yes", "--approved-upload", "--max-credits", "50"]
    drop = flags.index(missing)
    flags[drop:drop + (2 if missing == "--max-credits" else 1)] = []
    code, text = run(capsys, "create", job, *flags)
    assert code == 2 and missing in text
    assert cli.calls == []


def test_cost_needs_the_upload_approval_because_pricing_uploads(job, cli, capsys):
    code, text = run(capsys, "cost", job)
    assert code == 2 and "--approved-upload" in text
    assert cli.calls == []


def test_cost_prices_every_render_and_names_the_uploads(job, cli, capsys):
    code, text = run(capsys, "cost", job, "--approved-upload")
    assert code == 0
    assert cli.verbs() == ["cost"] * 4
    assert "7.00" in text
    assert str((job.parent / "shots/settings.png").resolve()) in text


def test_create_refuses_a_total_over_the_cap_before_any_create(job, cli, capsys):
    code, text = run(capsys, "create", job, "--yes", "--approved-upload", "--max-credits", "6.99")
    assert code == 2 and "7.00" in text and "6.99" in text
    assert "create" not in cli.verbs()


def test_create_refuses_a_price_answer_without_credits(job, cli, capsys):
    cli.price = None
    code, text = run(capsys, "create", job, "--yes", "--approved-upload", "--max-credits", "50")
    assert code == 2 and "credits" in text
    assert "create" not in cli.verbs()


# --- the jobs file ------------------------------------------------------------------


def test_the_jobs_file_is_written_after_each_create_and_a_rerun_skips_done_names(job, cli, capsys):
    cli.fail_create_at = 3
    code, text = run(capsys, "create", job, "--yes", "--approved-upload", "--max-credits", "50")
    assert code == 2 and "server said no" in text
    jobs = json.loads((job.parent / "job.jobs.json").read_text(encoding="utf-8"))
    assert sorted(jobs["renders"]) == ["settings.a", "settings.b"]
    assert jobs["renders"]["settings.a"]["ids"] == [uid(1)]
    assert jobs["renders"]["settings.b"]["ids"] == [uid(2)]

    cli.calls.clear()
    cli.fail_create_at = None
    code, _ = run(capsys, "create", job, "--yes", "--approved-upload", "--max-credits", "3.5")
    assert code == 0
    assert cli.verbs() == ["cost", "cost", "create", "create"]
    jobs = json.loads((job.parent / "job.jobs.json").read_text(encoding="utf-8"))
    assert sorted(jobs["renders"]) == ["home.a", "home.b", "settings.a", "settings.b"]
    assert not list(job.parent.glob("*.tmp"))


def test_create_runs_one_job_at_a_time_in_screen_then_direction_order(job, cli, capsys):
    run(capsys, "create", job, "--yes", "--approved-upload", "--max-credits", "50")
    creates = [c for c in cli.calls if c[1] == "create"]
    prompts = [c[c.index("--prompt") + 1] for c in creates]
    assert len(creates) == 4
    assert "Pack it tighter." in prompts[0] and "Where people change their plan." in prompts[0]
    assert "Lead with the next action." in prompts[3]


# --- wait and downloads -------------------------------------------------------------


def created(job: Path, capsys, cli) -> dict:
    assert run(capsys, "create", job, "--yes", "--approved-upload", "--max-credits", "50")[0] == 0
    return json.loads((job.parent / "job.jobs.json").read_text(encoding="utf-8"))


def test_wait_saves_the_result_image_under_a_name_it_chooses(job, cli, web, capsys):
    created(job, capsys, cli)
    code, text = run(capsys, "wait", job)
    assert code == 0, text
    saved = job.parent / "renders" / "settings" / "a.png"
    assert saved.read_bytes() == RESULT_PNG
    assert web[0] == f"https://cdn.example.com/{uid(1)}.png"  # the result, not the thumb or input
    jobs = json.loads((job.parent / "job.jobs.json").read_text(encoding="utf-8"))
    assert jobs["renders"]["home.b"]["file"] == "renders/home/b.png"
    web.clear()
    assert run(capsys, "wait", job)[0] == 0
    assert web == []  # a rerun downloads nothing it already has


def test_wait_refuses_a_job_id_that_is_not_a_uuid(job, cli, capsys):
    jobs = job.parent / "job.jobs.json"
    jobs.write_text(json.dumps({"renders": {"settings.a": {
        "screen": "settings", "direction": "a", "ids": ["; rm -rf /"]}}}), encoding="utf-8")
    code, text = run(capsys, "wait", job)
    assert code == 2 and "UUID" in text
    assert cli.calls == []


def test_downloads_are_https_only(monkeypatch):
    with pytest.raises(hf_cli.Refused, match="https"):
        hf_cli.fetch_image("http://cdn.example.com/a.png")


def test_a_redirect_off_https_is_refused():
    handler = hf_cli._HttpsOnly()
    request = hf_cli.urllib.request.Request("https://cdn.example.com/a.png")
    with pytest.raises(hf_cli.Refused, match="https"):
        handler.redirect_request(request, None, 302, "Found", {}, "http://cdn.example.com/a.png")


@pytest.mark.parametrize(("body", "length", "words"), [
    (lambda: RESULT_PNG, str(hf_cli.MAX_DOWNLOAD + 1), "over"),
    (lambda: PNG + b"\x00" * hf_cli.MAX_DOWNLOAD, None, "over"),
    (lambda: b"<html>nope</html>", None, "not a PNG"),
], ids=["length-header", "long-body", "bad-magic"])
def test_a_download_is_capped_and_magic_checked(monkeypatch, body, length, words):
    data = body()
    monkeypatch.setattr(hf_cli, "_open", lambda request: FakeResponse(data, request.full_url, length))
    with pytest.raises(hf_cli.Refused, match=words):
        hf_cli.fetch_image("https://cdn.example.com/a.png")


def test_a_download_that_lands_off_https_is_refused(monkeypatch):
    monkeypatch.setattr(hf_cli, "_open", lambda request: FakeResponse(RESULT_PNG, "http://x.example.com/a"))
    with pytest.raises(hf_cli.Refused, match="https"):
        hf_cli.fetch_image("https://cdn.example.com/a.png")


def test_wait_refuses_a_result_that_is_the_screenshot_it_sent(job, cli, monkeypatch, capsys):
    created(job, capsys, cli)
    before = (job.parent / "shots/settings.png").read_bytes()
    monkeypatch.setattr(hf_cli, "_open", lambda request: FakeResponse(before, request.full_url))
    code, text = run(capsys, "wait", job)
    assert code == 2 and "screenshot" in text


# --- manifest mode ------------------------------------------------------------------


def test_manifest_mode_writes_a_compare_manifest_that_show_me_accepts(job, cli, web, capsys):
    created(job, capsys, cli)
    assert run(capsys, "wait", job)[0] == 0
    code, text = run(capsys, "manifest", job, "--round", "2")
    assert code == 0, text
    out = job.parent / "job.manifest.json"
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["shape"] == "compare" and data["private"] is False and data["round"] == 2
    checked = manifest.validate(data, out.parent)
    first = checked["screens"][0]
    assert first["before"] == (job.parent / "shots/settings.png").resolve()
    assert [a["key"] for a in first["afters"]] == ["a", "b"]
    assert first["afters"][1]["src"] == (job.parent / "renders/settings/b.png").resolve()
    assert all(s["flags"] == [] for s in checked["screens"])


def test_manifest_mode_refuses_until_every_render_is_downloaded(job, cli, capsys):
    created(job, capsys, cli)
    code, text = run(capsys, "manifest", job)
    assert code == 2 and "wait" in text
    assert not (job.parent / "job.manifest.json").exists()


# --- finding the CLI ------------------------------------------------------------------


def npm_folder(root: Path, *, entry: bool = True, node: bool = False) -> Path:
    folder = root / "npm"
    folder.mkdir(parents=True)
    (folder / "higgsfield.cmd").write_text("@echo off\r\necho ran> \"%~dp0marker.txt\"\r\n",
                                           encoding="utf-8")
    if entry:
        js = folder.joinpath(*hf_cli.JS_ENTRY)
        js.parent.mkdir(parents=True)
        js.write_text(STUB_JS, encoding="utf-8")
    if node:
        (folder / "node.exe").write_bytes(b"MZ")
    return folder


STUB_JS = ("const fs = require('fs'); const path = require('path');\n"
           "fs.writeFileSync(path.join(__dirname, 'argv.json'), JSON.stringify(process.argv.slice(2)));\n"
           "process.stdout.write('{}');\n")


def test_windows_runs_the_js_entry_with_the_node_beside_the_shim(tmp_path):
    folder = npm_folder(tmp_path, node=True)
    cli = REAL_RESOLVE(windows=True, path_env=str(folder))
    assert cli == [str(folder / "node.exe"), str(folder.joinpath(*hf_cli.JS_ENTRY))]


def test_windows_falls_back_to_node_exe_on_path_and_never_a_cmd(tmp_path):
    folder = npm_folder(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "node.cmd").write_text("@echo off\r\n", encoding="utf-8")
    elsewhere = tmp_path / "nodejs"
    elsewhere.mkdir()
    (elsewhere / "node.exe").write_bytes(b"MZ")
    cli = REAL_RESOLVE(windows=True, path_env=os.pathsep.join([str(folder), str(tools), str(elsewhere)]))
    assert cli[0] == str(elsewhere / "node.exe")
    assert not any(part.lower().endswith(".cmd") for part in cli)


def test_a_missing_js_entry_refuses_with_the_reinstall_message(tmp_path):
    folder = npm_folder(tmp_path, entry=False, node=True)
    with pytest.raises(hf_cli.Refused, match="reinstall the Higgsfield CLI with npm"):
        REAL_RESOLVE(windows=True, path_env=str(folder))


def test_no_cli_on_path_says_how_to_install_it(tmp_path):
    with pytest.raises(hf_cli.Refused, match="npm"):
        REAL_RESOLVE(windows=True, path_env=str(tmp_path))
    with pytest.raises(hf_cli.Refused, match="npm"):
        REAL_RESOLVE(windows=False, path_env=str(tmp_path))


def test_the_current_folder_and_relative_path_entries_are_never_searched(tmp_path, monkeypatch):
    folder = npm_folder(tmp_path, node=True)
    monkeypatch.chdir(folder)
    with pytest.raises(hf_cli.Refused):
        REAL_RESOLVE(windows=True, path_env=os.pathsep.join([str(folder), ".", "npm"]))


@pytest.mark.real_process
@pytest.mark.skipif(os.name != "nt", reason="the npm .cmd shim exists only on Windows")
def test_the_cmd_shim_never_runs_and_arguments_arrive_byte_for_byte(tmp_path, monkeypatch):
    if hf_cli.find_on_path("node.exe", os.environ.get("PATH", "")) is None:
        pytest.skip("node is not installed")
    folder = npm_folder(tmp_path)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(hf_cli, "subprocess", subprocess)
    cli = REAL_RESOLVE()
    assert cli[1] == str(folder.joinpath(*hf_cli.JS_ENTRY))
    tricky = ["Settings & Billing", 'x" & echo HIT & rem "', "100%OS%"]
    assert hf_cli.run_cli(cli, tricky) == {}
    assert not (folder / "marker.txt").exists()
    argv = json.loads(folder.joinpath(*hf_cli.JS_ENTRY).parent.joinpath("argv.json").read_text("utf-8"))
    assert argv == [*tricky, "--json"]


def test_credits_are_decimal_and_never_a_silent_zero():
    assert hf_cli.credits_of({"credits": 1.75}) == Decimal("1.75")
    for bad in ({}, {"credits": None}, {"credits": True}, {"credits": "lots"}, {"credits": -1}, [1]):
        with pytest.raises(hf_cli.Refused):
            hf_cli.credits_of(bad)
