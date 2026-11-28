"""PR2-A rule 6: each reason of the trust walk falls into one category.

Moved from test_tailscale_cli_trust.py.
"""

from __future__ import annotations



from jacked import findbin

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
