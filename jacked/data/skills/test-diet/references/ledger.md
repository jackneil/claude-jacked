# The ledger

The ledger is the file `ledger.json` of the run folder `docs/test-diet/<date>-<slug>/`. It holds one row for each decision, the batches that `jacked tests ids` checked, the areas, the failing sets and the coverage block. It holds test IDs, numbers and evidence text: no failure message, no log text and no private value of the machine. `jacked tests ledger verify <ledger>` refuses an unknown field at every level.

## The fields of the ledger

```json
{
  "version": 1,
  "scope": "full",
  "base_tree": "<the tree hash of the baseline commit>",
  "gate_command_sha": "<the command SHA-256 of the baseline run>",
  "baseline_run": "<the run ID of the baseline>",
  "baseline_sha": null,
  "id_command_sha": null,
  "coverage": null,
  "areas": {
    "tests-unit": {"files": ["tests/unit/test_a.py", "tests/unit/test_b.py"], "state": "open"}
  },
  "failing_sets": [
    {"signature": "<the failing signature of the recorder>", "tests": ["tests/unit/test_net.py::test_fetch"],
     "base": "failed", "verdict": "known-failure", "row": null}
  ],
  "batches": {
    "1": {"before": "<tree>", "after": "<tree>", "before_ref": "<collection or run ID>",
          "after_ref": "<collection or run ID>"}
  },
  "rows": []
}
```

- `scope` is `report`, `full`, or the path of `/test-diet <path>`.
- `base_tree`, `gate_command_sha` and `baseline_run` name the baseline. `jacked tests ids` writes `baseline_sha` and `baseline.json` (the baseline evidence) and `id_command_sha` (the command SHA-256 of the first ref). For a ledger with no batch in a run folder `docs/test-diet/<name>/`, `jacked tests ledger baseline <ledger>` writes the evidence. A candidate ledger of the report scope (in `<git common dir>/jacked-test-diet/`) has no baseline evidence: `ledger baseline` refuses it, and `baseline_sha` stays null.
- `jacked tests ids` writes the entry of each batch in `batches`, only for the next number, only when the batch passes.
- `jacked tests covdiff` writes `coverage`.

## One row for each mark

Each row has every row field. A `delete` row of the kind `covered`:

```json
{
  "key": "R001", "id": "tests/test_calc.py::test_adds", "mark": "delete", "kind": "covered",
  "area": "tests-unit", "batch": 1, "status": "applied",
  "detects": "add returns a wrong sum", "callers": "src/report.py::total", "remaining_proof": "test_add_table holds the same cases",
  "history": "added with the first version of add", "dead_code": "none", "risk": "low",
  "validate": "python -m pytest tests/test_math.py",
  "dead_target": null, "keeper": "tests/test_math.py::test_add_table", "renamed_to": [], "protected": null,
  "tier_runner": null, "tier_cadence": null, "restore_reason": null,
  "proof": {
    "method": "defect", "patch": "proofs/R001.patch", "patch_sha": "<SHA-256 of the patch file>",
    "row_digest": "<SHA-256 of the claim of the row>", "commit": "<the commit that holds the subject>",
    "blobs": {"subject": {"path": "tests/test_calc.py", "blob": "<blob ID>"},
              "keeper": {"path": "tests/test_math.py", "blob": "<blob ID>"}},
    "subject": "failed", "keeper": "failed", "after": null, "rest": null, "ran_at": "2026-11-28T10:00:00Z"
  }
}
```

The other marks change these fields (each other field is as above):

- `consolidate`: `"kind"` is a cut kind, and `"renamed_to"` maps the old ID to the new IDs, or `"keeper"` names the kept test. Its proof holds `"commits": {"subject": "<commit>", "after": "<commit>"}` (the chain commits) and no `"commit"`. Only a consolidate row merges tests.
- `speed`: `"kind": null`. Its proof is `"method": "defect"` with `"subject": "failed"` and `"after": "failed"`, and `"commits"` as for consolidate. `"blobs"` has `"subject"` and `"after"`.
- `fix`: as speed.
- `tier`: `"kind": null`, `"tier_runner"` (the runner of the slow lane) and `"tier_cadence"` (how often it runs). It needs no proof. The full gate always runs the slow lane.
- `retain`: `"kind": null` and `"proof": null`. With `"renamed_to"`, it is a pure rename. A restore row is a retain row with `"restore_reason"`.

`"protected"` is null, or a short text that names the protected class of SKILL.md (for example `"security"`, or `"The only test of a public call."`). A number is refused.

## Statuses

- `planned`: written, not in a batch yet. `"batch": null`. No row of a report-scope ledger is `applied`: a candidate there is `planned`, or `proposed` when its test is protected. `jacked tests report` refuses a protected cut that is `planned`. The proof of a proposed row comes in a batch scope, not in the report scope.
- `applied`: in a batch. `"batch"` is its number, and the batch has an entry after `ids`.
- `proposed`: only a delete or a consolidate row that the run does not apply, or a row that renames a protected test. It has no batch, and it needs the full evidence and the proof of its kind. Its test stays in the tree. A delete or a consolidate row with a `"protected"` class must be proposed.

## The proof and the digest

- `"method"` is `defect`, `refactor` or `unskip`. The results `"subject"`, `"keeper"`, `"after"` and `"rest"` are `"failed"`, `"passed"` or null.
- `"patch"` is exactly `proofs/<key>.patch`, and `"patch_sha"` is the SHA-256 of that file. Commit the patch file with the row.
- `"row_digest"` is the SHA-256 of the claim of the row. `jacked tests ledger digest <ledger>` prints the digest of each row of the file. Write the digest into the proof with the result of that proof, never later. An edit of the claim makes the proof stale: run the proof again.
- The byte recipe of the digest: take the seven fields `id`, `mark`, `kind`, `keeper`, `renamed_to`, `dead_target` and `protected`. A missing field is null, and a null `renamed_to` is an empty list. Write them as compact JSON: the keys sorted, the separators `,` and `:` with no space, and ASCII only (`\uXXXX` for each other character). The digest is the SHA-256 of those bytes, in lowercase hex.
- `"blobs"` holds the git blob ID of each file of the proof. Verify compares the subject blob with the before tree of the row's batch, and the keeper and after blobs with the after tree of the batch and with the final tree. A later batch that changes the file of a keeper needs the proof again.

## The legal order

1. Find or record the baseline on the start commit, before a run file exists.
2. Write the ledger with planned rows, and commit it.
3. `jacked tests collect` on that commit: the before side of batch 1.
4. Make the edits of the batch, set its rows to `applied`, and commit.
5. Run the speed, fix and consolidate proofs of the batch on the chain commits. Write their results and patches, and commit. Only run files change, so the link of the chain still holds.
6. `jacked tests collect` again: the after side of batch N.
7. `jacked tests ids --before REF --after REF --ledger <ledger> --batch N`. On a pass, it writes the entry of the batch.
8. Commit the ledger.

The after ref of batch N is the before ref of batch N+1. `collect` refuses a tree with changes that are not committed, so each write of the ledger gets a commit before the next `collect`. A link of the chain compares two trees modulo the run files (`ledger.json`, `report.html`, `baseline.json`, `proofs/<key>.patch`). The before side of batch 1 holds each test ID of the baseline. A row explains only the removals and the arrivals of its own batch.

## Renames and index IDs

`"renamed_to"` is a list of test IDs. A split (one row, many new IDs) is allowed for each mark. A merge (two rows to one new ID, or one new ID that gets more tests than the old ID lost) is a consolidate row. A parametrized case whose ID is an index (`test_x[0]`) moves when a case is cut. So a rename batch first gives the cases stable ids, with retain rows that map each old ID. A later batch cuts by the stable ID. Never cut a case by its index ID.

## Areas and failing sets

- An area is an owner area (from `CODEOWNERS`, else a top folder of the tests). A file is in one area only. Set an area to `"done"` when the run has judged each test of each of its files. The report gives the share of the baseline test seconds that the done areas cover, and each remaining file.
- A failing set is a set of tests that fails gate after gate. `"base"` is its result on the base branch. `"verdict"` is `checkout-state`, `known-failure`, `real-guard` or `brittle`. A brittle verdict names a fix row or a cut row in `"row"`.

## The coverage block

```json
{
  "coverage": {
    "before": {"xml_sha256": "<SHA-256 of the before XML>", "tree": "<base_tree>"},
    "after": {"xml_sha256": "<SHA-256 of the after XML>", "tree": "<the after tree of the last batch>"},
    "lost": [{"file": "src/calc.py", "lines": [13, 14, 15, 16]}],
    "not_compared": [{"file": "src/a.py", "reason": "changed"}]
  }
}
```

A reason is `changed`, `two-files`, `not-in-tree` or `in-source-test` (a production file with an in-source test, such as a doctest). A test file of the baseline is left out with no entry.
