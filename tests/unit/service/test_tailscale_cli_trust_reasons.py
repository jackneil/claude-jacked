"""PR2-A rule 6: each reason of the trust walk falls into one category.

Moved from test_tailscale_cli_trust.py.
"""

from __future__ import annotations

import logging
import os

import pytest

from jacked import findbin
from jacked.service import tailscale_cli
from tests.unit.service.test_tailscale_cli_trust import posix, rig  # noqa: F401 - fixture

# --- Rule 6: each reason of the walk has one category ------------------------------

# The reasons that say that a file on the way is not there, or that jacked could
# not read it. tailscale_locate.CHANGEABLE_REASONS holds the others.
_NOT_READ_REASONS = frozenset({
    "candidate path is not normalized",
    "the root directory cannot be inspected",
    "a path component cannot be inspected",
    "a symlink cannot be read",
    "a path component's ACL cannot be inspected",
    "a symlink has an empty target",
    "too many symlink hops",
    "a path component is not a regular file or directory",
    "a path component is not a directory",
    "a path component cannot be opened without following links",
    "a path component changed while it was being checked",
    "binary is not a regular file",
    "candidate is a directory",
})


def _returned_texts(function) -> set[str]:
    """Each string constant that ``function`` returns."""
    import ast
    import inspect

    return {node.value.value for node in ast.walk(ast.parse(inspect.getsource(function)))
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)}


def _walk_reasons() -> set[str]:
    """Every reason that ``findbin._resolve_trusted`` can give, read from its source."""
    import ast
    import inspect

    reasons = _returned_texts(findbin._acl_or)
    for node in ast.walk(ast.parse(inspect.getsource(findbin._resolve_trusted))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_acl_or":
            reasons.add(node.args[1].value)  # the fallback reason of an ACL read
        if not (isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple)):
            continue
        reason = node.value.elts[1]
        if isinstance(reason, ast.Constant) and isinstance(reason.value, str):
            reasons.add(reason.value)
        elif isinstance(reason, ast.JoinedStr):  # f"a directory is {reason}": each reason of the owner rule
            head = "".join(part.value for part in reason.values if isinstance(part, ast.Constant))
            reasons |= {head + why for why in _returned_texts(findbin._untrusted_reason)}
    return reasons


def test_each_reason_of_the_walk_has_one_category():
    """A new reason with no category fails here, so the card never guesses its words."""
    from jacked.service.tailscale_locate import CHANGEABLE_REASONS

    reasons = _walk_reasons()

    assert len(reasons) >= 20, reasons
    assert reasons - CHANGEABLE_REASONS - _NOT_READ_REASONS == set()
    assert CHANGEABLE_REASONS & _NOT_READ_REASONS == set()
    assert CHANGEABLE_REASONS <= reasons  # no stale entry


# --- V4 of the PR-2 review: the refusal reason reaches the log -----------------------


@posix
def test_a_refused_candidate_logs_its_reason_once_per_stretch(rig, caplog, monkeypatch):  # noqa: F811
    """A refusal keeps the reason of the walk (values-free), and one WARNING
    names the shown form of the candidate and that reason, also when a later
    candidate runs. The next search with the same refusal logs nothing new,
    and a refusal that returns after a clean search logs again."""
    from tests.unit.service.test_tailscale_cli_trust import c3

    monkeypatch.setattr(tailscale_cli, "_logged_refusals", frozenset())
    runs, _refused, _words = c3(rig)
    rig.install()
    caplog.set_level(logging.WARNING, logger="jacked.service.tailscale_cli")

    located = tailscale_cli.locate_cli()
    assert located.program == os.path.realpath(runs)
    assert located.reasons == ("a directory is world-writable",)
    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.service.tailscale_cli"]
    assert lines == [
        "jacked does not run the tailscale CLI tailscale in a folder of the PATH of jacked: a directory is world-writable."
    ]
    assert str(rig.tmp) not in lines[0]

    tailscale_cli.locate_cli()
    assert len([r for r in caplog.records if r.name == "jacked.service.tailscale_cli"]) == 1
    real_first_trusted = tailscale_cli.first_trusted
    monkeypatch.setattr(tailscale_cli, "first_trusted", lambda candidates: tailscale_cli.Located())
    tailscale_cli.locate_cli()  # a search with no refusal ends the stretch
    monkeypatch.setattr(tailscale_cli, "first_trusted", real_first_trusted)
    tailscale_cli.locate_cli()
    assert len([r for r in caplog.records if r.name == "jacked.service.tailscale_cli"]) == 2


@posix
def test_no_cli_that_runs_raises_a_text_that_counts_the_refusals(rig):  # noqa: F811
    from tests.unit.service.test_tailscale_cli_trust import c2

    c2(rig)
    rig.install()
    with pytest.raises(FileNotFoundError) as error:
        tailscale_cli.run_tailscale(["version"], 1)
    assert "jacked refused 1 tailscale CLI" in str(error.value)


# --- V5: argv[0] is the path as found, through the real locator ---------------------


@posix
@pytest.mark.parametrize("row", ["c5", "c6", "c15"])
def test_argv0_is_the_path_as_found_and_the_program_is_the_checked_real_path(rig, row):  # noqa: F811
    """PR2-A rule 2: snap and the multicall tailscaled pick the program by
    argv[0], so it stays the link as found on PATH. The program that runs is
    the checked real path."""
    from tests.unit.service import test_tailscale_cli_trust as rows

    result = getattr(rows, row)(rig)
    runs = result[0] if isinstance(result, tuple) else result
    rig.install()

    located = tailscale_cli.locate_cli()
    assert located.name == os.path.join(rig.path_dirs[0], "tailscale")
    assert located.name != located.program
    assert located.program == os.path.realpath(runs)
