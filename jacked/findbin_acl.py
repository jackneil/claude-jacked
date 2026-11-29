"""The ACL verdict of the trust walk of ``jacked.findbin`` (moved from ``findbin``).

``jacked.findbin`` imports :func:`_acl_or` from here, and its walk calls it.
"""


def _acl_or(exc: BaseException, fallback: str) -> str:
    """The ACL verdict in ``exc`` (macOS or Linux) as a refusal reason, else
    ``fallback``.

    >>> _acl_or(ValueError("runtime_path has a mutating extended ACL"), "x")
    'a path component has a mutating ACL'
    >>> _acl_or(ValueError("runtime_path has a mutating POSIX ACL"), "x")
    'a path component has a mutating ACL'
    >>> _acl_or(ValueError("runtime_path ACL could not be inspected"), "x")
    "a path component's ACL cannot be inspected"
    >>> _acl_or(OSError("boom"), "x")
    'x'
    """
    text = str(exc)
    if "ACL" in text and "mutating" in text:
        return "a path component has a mutating ACL"
    if "ACL" in text and "could not be inspected" in text:
        return "a path component's ACL cannot be inspected"
    return fallback
