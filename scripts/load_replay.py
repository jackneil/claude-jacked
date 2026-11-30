"""Where the test time of Claude Code sessions goes on this machine, from a checkout.

The same report as ``jacked tests load`` (``jacked/testdiet/load.py``), for a
machine whose installed jacked does not have that command yet. It needs only
the standard library and Python 3.10 or newer, so it runs from a plain clone.

Usage::

    python3 scripts/load_replay.py [projects dir] [--since YYYY-MM-DD] [--longest N]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jacked.testdiet import load  # noqa: E402  (the checkout goes on the path first)


def _since(value: str) -> str:
    try:
        return load.check_since(value)
    except ValueError as exc:  # argparse drops the message of a plain ValueError
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=str(load.default_projects_dir()))
    parser.add_argument("--since", type=_since, default=load.default_since(), metavar="YYYY-MM-DD",
                        help=f"default: {load.DEFAULT_DAYS} days ago")
    parser.add_argument("--longest", type=int, default=0, help="also list the N longest runs (commands can hold paths)")
    args = parser.parse_args()
    for line in load.report_lines(load.collect(Path(args.root), args.since), args.longest):
        print(line)


if __name__ == "__main__":
    main()
