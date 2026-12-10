"""Render redesign directions of real screens through the Higgsfield CLI, for /reimagine.

Usage (Python 3.10+, standard library only; run it with -I):
  render.py cost     JOB --approved-upload [--image-root DIR]
  render.py create   JOB --yes --approved-upload --max-credits N [--image-root DIR]
  render.py wait     JOB [--image-root DIR]
  render.py manifest JOB [--image-root DIR] [--round N]

JOB is the job file (its schema is in jobspec.py and SKILL.md). Every mode
checks the job and lints the labels of the compare manifest it will become.

- cost prices each render that has no job yet. Pricing uploads the
  screenshots, so it needs --approved-upload.
- create prices again, refuses when the total is over --max-credits, then
  creates one job at a time. After each create it writes JOB_STEM.jobs.json,
  and a rerun skips every render that already has a record.
- wait waits for each job and downloads its render (https only, capped,
  magic-checked) to renders/SCREEN/DIRECTION.EXT beside the job file.
- manifest writes JOB_STEM.manifest.json, a /show-me compare manifest with
  empty flags for the main loop to fill.

cost and create refuse a private job, and refuse while .claude/reimagine.off
exists in the repo (the nearest folder holding .git, from the current folder
up). render.py needs /show-me installed beside it: it imports
show-me/scripts/manifest.py from the same skills folder.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _show_me_scripts() -> Path | None:
    """The sibling /show-me scripts folder, or None when /show-me is not installed."""
    for here in (Path(__file__).resolve(), Path(__file__).absolute()):
        scripts = here.parents[2] / "show-me" / "scripts"
        if (scripts / "manifest.py").is_file():
            return scripts
    return None


_SHOW_ME = _show_me_scripts()
if _SHOW_ME is None:
    sys.exit("/reimagine needs /show-me installed: install both skills into the same skills folder")
sys.path.insert(1, str(_SHOW_ME))

import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
from decimal import Decimal, InvalidOperation  # noqa: E402

import hf_cli  # noqa: E402
import jobspec  # noqa: E402
import manifest  # noqa: E402
from hf_cli import Refused  # noqa: E402
from manifest import ManifestError  # noqa: E402

OFF_SWITCH = Path(".claude") / "reimagine.off"


def switched_off(start: Path) -> bool:
    """True when ``.claude/reimagine.off`` exists in the repo that holds ``start``."""
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return (folder / OFF_SWITCH).is_file()
    return (start / OFF_SWITCH).is_file()


def _credits_arg(text: str) -> Decimal:
    """``--max-credits``: a positive number of credits.

    >>> _credits_arg("4")
    Decimal('4')
    """
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {text}") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError(f"not a positive number: {text}")
    return value


def _jobs_path(job_path: Path) -> Path:
    return job_path.with_name(job_path.stem + ".jobs.json")


def load_jobs(path: Path) -> dict:
    """The jobs file; a write that stopped between its unlink and its rename left the temp file."""
    temp = path.with_name(path.name + ".tmp")
    source = path if path.is_file() else temp if temp.is_file() else None
    if source is None:
        return {"renders": {}}
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("renders"), dict):
        raise Refused(f"{path.name} is not a jobs file")
    return data


def save_jobs(path: Path, data: dict) -> None:
    """Write the jobs file whole: a temp file, then a rename over the old one."""
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if path.exists():
        path.unlink()  # os.rename refuses an existing target on Windows
    os.rename(temp, path)


def _renders(job: dict) -> list[tuple[str, dict, dict]]:
    """Every render of the job, screen by screen, direction by direction."""
    return [(jobspec.render_name(s["id"], d["key"]), s, d)
            for s in job["screens"] for d in job["directions"]]


def _gate(job: dict, approved_upload: bool) -> None:
    """The privacy gate that cost and create share."""
    if job["private"]:
        raise Refused("the job is private: its screens never go to an image model")
    if switched_off(Path.cwd().resolve()):
        raise Refused(f"{OFF_SWITCH.as_posix()} exists in this repo: /reimagine is turned off here")
    if not approved_upload:
        raise Refused("pass --approved-upload once the person said yes to uploading these "
                      "screenshots (pricing uploads them too)")


def price(job: dict, jobs: dict, cli: list[str]) -> Decimal:
    """Price every render without a record, print each, and return the total."""
    pending = [(name, s, d) for name, s, d in _renders(job) if name not in jobs["renders"]]
    for image in dict.fromkeys(str(s["image"]) for _, s, _ in pending):
        print(f"uploads: {image}")
    total = Decimal(0)
    for name, screen, direction in pending:
        answer = hf_cli.run_cli(cli, ["generate", "cost", *jobspec.render_args(job, screen, direction)])
        cost = hf_cli.credits_of(answer)
        print(f"{name}: {cost} credits", flush=True)
        total += cost
    print(f"total: {total} credits for {len(pending)} renders")
    return total


def create(job: dict, jobs_path: Path, cli: list[str], max_credits: Decimal) -> None:
    """Create each render's job, one at a time, recording each before the next."""
    jobs = load_jobs(jobs_path)
    total = price(job, jobs, cli)
    if total > max_credits:
        raise Refused(f"the renders cost {total} credits, over --max-credits {max_credits}")
    for name, screen, direction in _renders(job):
        if name in jobs["renders"]:
            continue
        answer = hf_cli.run_cli(cli, ["generate", "create", *jobspec.render_args(job, screen, direction)])
        ids = hf_cli.find_ids(answer)
        record = {"screen": screen["id"], "direction": direction["key"], "ids": ids}
        if not ids:
            record["answer"] = answer
        jobs["renders"][name] = record
        save_jobs(jobs_path, jobs)
        if not ids:
            raise Refused(f"the create answer for {name} has no job id: it is kept in {jobs_path.name}")
        print(f"{name}: job {ids[0]}", flush=True)


def _download(job_dir: Path, ids: list, pair: tuple[dict, dict], cli: list[str]) -> str:
    """Wait for one render's jobs and save its image; returns the path from ``job_dir``.

    The file name comes from the checked job (ids that match the id pattern),
    never from the jobs file.
    """
    screen, direction = pair
    for job_id in ids:
        if not isinstance(job_id, str) or not hf_cli.UUID_RE.fullmatch(job_id):
            raise Refused(f"job ids must be UUIDs, not {job_id!r}")
    urls: list[str] = []
    for job_id in ids:
        answer = hf_cli.run_cli(cli, ["generate", "wait", job_id, "--timeout", "15m"], timeout=960)
        urls += hf_cli.find_urls(answer)
    name = jobspec.render_name(screen["id"], direction["key"])
    url = hf_cli.pick_render(urls)
    if url is None:
        raise Refused(f"the wait answer for {name} has no image URL")
    data, extension = hf_cli.fetch_image(url)
    if data == Path(screen["image"]).read_bytes():
        raise Refused(f"the image the CLI answered for {name} is the screenshot it was sent")
    target = job_dir / "renders" / screen["id"] / f"{direction['key']}{extension}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target.relative_to(job_dir).as_posix()


def wait(job: dict, jobs_path: Path, cli: list[str]) -> None:
    """Download every render of the job that has a job id and no file yet."""
    jobs = load_jobs(jobs_path)
    for name, screen, direction in _renders(job):
        record = jobs["renders"].get(name)
        if not isinstance(record, dict) or record.get("file"):
            continue
        ids = record.get("ids")
        if not isinstance(ids, list) or not ids:
            print(f"{name}: no job id, skipped")
            continue
        record["file"] = _download(jobs_path.parent, ids, (screen, direction), cli)
        save_jobs(jobs_path, jobs)
        print(f"{name}: saved {record['file']}", flush=True)


def _relative(path: Path, base: Path) -> str:
    """A manifest image path: from the manifest's folder when it is under it."""
    return path.relative_to(base).as_posix() if path.is_relative_to(base) else str(path)


def write_manifest(job: dict, job_path: Path, round_: int, image_root: Path | None) -> Path:
    """Write the compare manifest of a fully downloaded job and check it."""
    base = job_path.resolve().parent
    renders = load_jobs(_jobs_path(job_path))["renders"]
    missing = [name for name, _, _ in _renders(job) if not (renders.get(name) or {}).get("file")]
    if missing:
        raise Refused("run wait first: no render saved for " + ", ".join(missing))
    afters = {name: renders[name]["file"] for name, _, _ in _renders(job)}
    screens = [{**s, "image": _relative(s["image"], base)} for s in job["screens"]]
    data = jobspec.compare_manifest({**job, "screens": screens}, afters, round_)
    manifest.validate(data, base, image_root)
    out = job_path.with_name(job_path.stem + ".manifest.json")
    out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return out


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="render.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", choices=("cost", "create", "wait", "manifest"))
    parser.add_argument("job", type=Path, help="the job file")
    parser.add_argument("--image-root", type=Path, help="a second folder images may come from")
    parser.add_argument("--yes", action="store_true", help="create: the person said yes to the spend")
    parser.add_argument("--approved-upload", action="store_true",
                        help="cost, create: the person said yes to uploading the screenshots")
    parser.add_argument("--max-credits", type=_credits_arg, help="create: the most it may spend")
    parser.add_argument("--round", type=int, default=1, help="manifest: the /show-me round number")
    return parser


def _run(args: argparse.Namespace) -> None:
    if args.mode == "create":
        for flag, given in (("--yes", args.yes), ("--approved-upload", args.approved_upload),
                            ("--max-credits", args.max_credits is not None)):
            if not given:
                raise Refused(f"create needs {flag}")
    job = jobspec.load_job(args.job, args.image_root)
    if args.mode == "manifest":
        print(write_manifest(job, args.job, args.round, args.image_root))
        return
    if args.mode in ("cost", "create"):
        _gate(job, args.approved_upload)
    cli = hf_cli.resolve_cli()
    jobs_path = _jobs_path(args.job)
    if args.mode == "cost":
        price(job, load_jobs(jobs_path), cli)
    elif args.mode == "create":
        create(job, jobs_path, cli, args.max_credits)
    else:
        wait(job, jobs_path, cli)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        _run(args)
    except (ManifestError, Refused, OSError, ValueError) as error:
        print(f"render.py: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
