"""The proof of each ledger row: its method, its results, its patch file, its commits and its blobs.

The model runs the proof and writes the result; no command runs it. This
module only checks that the record is complete, that it belongs to the
row as it is now (``row_digest``), and that it ran on the bodies that ship
(the blobs).

The proof that each row needs:

- a cut of kind covered or duplicate: defect; subject failed, keeper failed.
- a cut of kind shape: defect; subject passed.
- a cut of kind test: defect, subject passed; or refactor, subject failed, rest passed.
- a cut of kind dead-target: unskip; subject failed. In each form, a ready
  dead-target cut has a skipped test, because a red baseline proves nothing.
- a cut of kind the-past: none.
- a speed or a fix row: defect; subject failed, after failed.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from jacked.testdiet import privacy, tree, treefiles, treelookup
from jacked.testdiet.ledger_model import (
    BLOB_NAMES,
    CHAIN_PROOF_MARKS,
    CUTS,
    KEY_RE,
    LEDGER_WORDS,
    Check,
    LinkError,
    MissingObject,
    Problem,
    has_text,
    is_hex,
    open_no_link,
    outside_paths,
    row_digest,
)
from jacked.regular_file import NotRegularFileError
from jacked.testdiet.model import error_text, one_line
from jacked.testdiet.public_words import check_machine

#: The proof of each kind of cut: the methods, and the results of each method.
_CUT_PROOFS: dict[str, dict[str, dict[str, str]]] = {
    "covered": {"defect": {"subject": "failed", "keeper": "failed"}},
    "duplicate": {"defect": {"subject": "failed", "keeper": "failed"}},
    "shape": {"defect": {"subject": "passed"}},
    "test": {"defect": {"subject": "passed"}, "refactor": {"subject": "failed", "rest": "passed"}},
    "dead-target": {"unskip": {"subject": "failed"}},
}
_CHANGE_PROOF = {"defect": {"subject": "failed", "after": "failed"}}


#: R5-6: what a line of a proof patch that is not the committed one tells the user to do.
_PATCH_COMMIT = "ledger verify reads the committed proof patch, so commit the patch, then run ledger verify"


def proof_rule(row: Mapping) -> dict[str, dict[str, str]] | None:
    """The methods and results of the proof that ``row`` needs, or None when it needs no proof."""
    if row.get("mark") in CUTS:
        return _CUT_PROOFS.get(row.get("kind"))
    if row.get("mark") in ("speed", "fix"):
        return _CHANGE_PROOF
    return None


def check_proofs(check: Check) -> None:
    """Add a problem for each row whose proof is missing, stale, or not the proof of its kind."""
    tree.prefetch(Path(check.place.top), _fixed_specs(check))
    for label, row in check.rows:
        rule = proof_rule(row)
        if rule is None:
            continue
        proof = row.get("proof")
        methods = " or ".join(rule)
        if proof is None:
            check.add(label, f"the row needs a proof by the method {methods}")
            continue
        method = proof.get("method")
        if method not in rule:
            what = row["kind"] if row["mark"] in CUTS else row["mark"]
            check.add(label, f"a {what} row needs the proof method {methods}")
            continue
        for name, want in rule[method].items():
            if proof.get(name) != want:
                check.add(label, f"the proof needs {name} {want}, and it has {proof.get(name) or 'null'}")
        if proof.get("row_digest") != row_digest(row):
            check.add(label, "the row_digest of the proof is not the digest of the row as it is now (jacked tests "
                             "ledger digest prints it): run the proof again on the row, and write that digest with "
                             "the result")
        head = None if check.folder is None else (Path(check.place.top), check.folder)
        problem = patch_problem(check.place.ledger_dir, row["key"], proof,
                                PatchWhere(head=head, machine=check_machine(check)))
        if problem is not None:
            check.add(label, problem)
        _commits(check, label, row)
        needed = [name for name in rule[method] if name in BLOB_NAMES]
        if method == "refactor" and has_text(row.get("keeper")):
            needed.append("keeper")
        _blobs(check, label, row, needed)


@dataclass(frozen=True)
class PatchWhere:
    """Where ``patch_problem`` reads a proof patch: the top and the run folder of HEAD, and the values to refuse.

    ``head`` is the top and the run folder of a ledger in the work tree
    (R5-6): the patch that counts is then the blob of HEAD, and a work-tree
    copy that is not that blob gives one line. A report ledger (outside the
    work tree) has none. The text of the patch must hold no value of
    ``machine`` (with None, the home path and the host name of this
    machine, ``privacy.verify_values``).
    """

    head: tuple[Path, str] | None = None
    machine: privacy.Machine | None = None


def patch_problem(ledger_dir: Path, key, proof: Mapping, where: PatchWhere = PatchWhere()) -> str | None:
    """None when the patch of ``proof`` is the regular file ``proofs/<key>.patch`` of ``ledger_dir`` with its SHA-256.

    Each part below ``ledger_dir`` must not be a link. ``where`` gives the
    HEAD copy that counts and the private values (``PatchWhere``).
    """
    head, machine = where.head, where.machine
    if not (isinstance(key, str) and KEY_RE.fullmatch(key)):
        return "the proof patch has no name: the key of the row is not valid"
    want = f"proofs/{key}.patch"
    if proof.get("patch") != want:
        return f"the proof patch must be {want}"
    try:
        fd = open_no_link(Path(ledger_dir), ("proofs", f"{key}.patch"))
    except (FileNotFoundError, NotADirectoryError):
        return "the proof patch file is missing"
    except LinkError:
        return "the proof patch file or its folder is a link"
    except NotRegularFileError:
        return "the proof patch is not a regular file"
    except OSError as exc:
        return f"the proof patch file cannot be read ({error_text(exc)})"
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
    if head is not None:
        rel = want if head[1] == "." else f"{head[1]}/{want}"
        committed = treefiles.blob_at(head[0], "HEAD", rel)
        if committed is None:
            return f"HEAD holds no {one_line(rel)}: {_PATCH_COMMIT}"
        # The bytes compare with one line end, as the ledger values do: a core.autocrlf checkout is the same patch.
        if committed.replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
            return f"the proof patch {one_line(rel)} in the work tree is not the one of HEAD: {_PATCH_COMMIT}"
        data = committed
    if hashlib.sha256(data).hexdigest() != proof.get("patch_sha"):
        return "the proof patch file does not match patch_sha"
    found = privacy.verify_values() if machine is None else machine
    if privacy.private_hits(data.decode("utf-8", "replace"), found, allowed=LEDGER_WORDS):
        return "the proof patch file holds a private value of this machine"
    return None


def _fixed_specs(check: Check) -> list[str]:
    """The git specs that the proof checks of each row ask for: each blob in its trees, each commit and its tree.

    ``tree.prefetch`` reads them with one git process. A spec that this
    list misses still works: ``tree.rev`` asks git for it.
    """
    specs = []
    for _, row in check.rows:
        proof = row.get("proof")
        if proof_rule(row) is None or not isinstance(proof, Mapping):
            continue
        commits = proof.get("commits")
        for value in [proof.get("commit"), *(commits.values() if isinstance(commits, Mapping) else ())]:
            if is_hex(value):
                specs += [f"{value}^{{commit}}", f"{value}^{{tree}}"]
        blobs = proof.get("blobs")
        for name in BLOB_NAMES:
            entry = blobs.get(name) if isinstance(blobs, Mapping) else None
            path = entry.get("path") if isinstance(entry, Mapping) else None
            if isinstance(path, str) and treelookup.relative_path(path, root=check.place.top) == path:
                specs += [f"{tree_hash}:{path}" for _, tree_hash in _trees(check, row, name)]
    return specs


def _commits(check: Check, label: str, row: Mapping) -> None:
    """A speed, fix or consolidate proof names two commits of the chain; another proof names one commit."""
    proof, top = row["proof"], check.place.top
    if row["mark"] in CHAIN_PROOF_MARKS and row["status"] != "proposed":
        commits = proof.get("commits")
        if not (isinstance(commits, Mapping) and "subject" in commits and "after" in commits):
            check.add(label, "the proof needs commits with a subject and an after commit")
            return
        entry = check.batches.get(row.get("batch"))
        for name, side in (("subject", "before"), ("after", "after")):
            if not _is_commit(top, commits[name]):
                check.add(label, _no_commit(top, commits[name], f"the proof commit {name}"))
            elif entry is not None:
                _chain_commit(check, label, row, (name, side))
    elif not _is_commit(top, proof.get("commit")):
        check.add(label, _no_commit(top, proof.get("commit"), "the proof commit"))


def _no_commit(top: Path, value, what: str) -> str:
    """The line of a proof commit that git cannot find: in a shallow clone, the cause and the fix.

    A shallow clone (``treefiles.is_shallow``) does not hold each commit of
    the branch, so a commit ID that it lacks names that cause. A full clone
    holds each commit of its branch, so a commit ID that it lacks (a typo,
    or a commit that a squash dropped) is not a commit of the repository.
    """
    if is_hex(value) and treefiles.is_shallow(top):
        return f"{what} {treefiles.NOT_IN_CLONE}"
    return f"{what} is not a commit of the repository"


def _chain_commit(check: Check, label: str, row: Mapping, names: tuple[str, str]) -> None:
    """The tree of the proof commit ``names[0]`` matches the ``names[1]`` tree of the row's batch, modulo the run files."""
    name, side = names
    top, batch = check.place.top, row["batch"]
    try:
        diff = outside_paths(top, check.folder, check.batches[batch][side],
                             tree.rev(top, f"{row['proof']['commits'][name]}^{{tree}}"))
    except MissingObject:
        check.add(label, f"the {side} tree of batch {batch} or the {name} commit of the proof "
                         f"{treefiles.NOT_IN_CLONE}")
        return
    if diff:
        check.add(label, f"the proof commit {name} is not a commit of the chain: its tree differs from the {side} "
                         f"tree of batch {batch} outside the run files")


def patch_privacy_problems(ledger_dir: Path, machine: privacy.Machine) -> list[Problem]:
    """One problem for each file of the folder ``proofs`` of ``ledger_dir`` that holds a value of ``machine``.

    ``ids`` and ``ledger baseline`` call it with each private value of this
    machine (the login too), on the machine that records the run. Each
    file counts: the patch of a proposed row, of a row of a later batch, and
    a file that no row names. The label is the key of ``proofs/<key>.patch``,
    else no row. A file that is not a regular file is left to verify.
    """
    try:
        names = sorted(os.listdir(Path(ledger_dir) / "proofs"))
    except OSError:
        return []
    problems = []
    for name in names:
        try:
            fd = open_no_link(Path(ledger_dir), ("proofs", name))
        except (OSError, LinkError):
            continue
        with os.fdopen(fd, "rb") as handle:
            data = handle.read()
        if privacy.private_hits(data.decode("utf-8", "replace"), machine, allowed=LEDGER_WORDS):
            key = name[:-len(".patch")] if name.endswith(".patch") else ""
            problems.append(Problem(key if KEY_RE.fullmatch(key) else None,
                                    "the proof patch file holds a private value of this machine"))
    return problems


def _is_commit(top: Path, value) -> bool:
    return is_hex(value) and tree.rev(top, f"{value}^{{commit}}") is not None


def _blobs(check: Check, label: str, row: Mapping, needed: list[str]) -> None:
    """Each blob is the body of its file in the trees where the row says that body is: before, after, final."""
    blobs = row["proof"].get("blobs")
    if not isinstance(blobs, Mapping):
        blobs = {}
    for name in needed:
        if name not in blobs:
            check.add(label, f"the proof needs the {name} blob")
    for name in BLOB_NAMES:
        if name in blobs:
            _one_blob(check, label, row, name)


def _one_blob(check: Check, label: str, row: Mapping, name: str) -> None:
    entry = row["proof"]["blobs"][name]
    top = check.place.top
    if not (isinstance(entry, Mapping) and isinstance(entry.get("path"), str) and is_hex(entry.get("blob"))
            and treelookup.relative_path(entry["path"], root=top) == entry["path"]):
        check.add(label, f"the {name} blob is not a relative path and a blob ID")
        return
    path = entry["path"]
    owner = {"subject": row["id"], "keeper": row.get("keeper")}.get(name)
    base = check.baseline
    expected = base.files.get(owner) if base is not None and owner is not None else None
    if expected is not None and path != expected:
        what = "test" if name == "subject" else "keeper"
        check.add(label, f"the {name} blob names a different file than the file of the {what} in the baseline")
    for what, tree_hash in _trees(check, row, name):
        found = tree.rev(top, f"{tree_hash}:{path}")
        if found is None and not treefiles.has_tree(top, tree_hash):
            check.add(label, f"the {what} {treefiles.NOT_IN_CLONE}")  # never "an older body": the tree is not here
        elif found != entry["blob"]:
            check.add(label, f"the {name} blob is not the body of {one_line(path)} in the {what}: the proof ran "
                             "on an older body. Run the proof again.")


def _trees(check: Check, row: Mapping, name: str) -> list[tuple[str, str]]:
    """The trees that hold the body of the blob ``name``: before for a subject; after and final for the rest.

    A row with no batch entry (planned or proposed) compares each blob with
    the final tree: the after of the last batch, or ``base_tree``.
    """
    final = check.final_tree
    entry = check.batches.get(row.get("batch"))
    if entry is None:
        return [("final tree", final)] if is_hex(final) else []
    batch = row["batch"]
    if name == "subject":
        return [(f"before tree of batch {batch}", entry["before"])]
    trees = [(f"after tree of batch {batch}", entry["after"])]
    if is_hex(final) and final != entry["after"]:
        trees.append(("final tree", final))
    return trees
