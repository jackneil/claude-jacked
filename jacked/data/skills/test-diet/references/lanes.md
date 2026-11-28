# The lanes: the Tests section and the gate lines

The last batch of a run writes the Tests section into the instruction file of the repository, and the gate lines into its gate script. `jacked tests collect` and `jacked tests ids` check this batch like each batch.

## Where the Tests section goes

Write it into `CLAUDE.md`, `AGENTS.md`, or each one that exists. When neither exists, ask the user which file to make. When a Tests section exists, edit it in place. Keep the rules that the repository already has.

## What the Tests section gives

Give each lane with its command and its measured time (from `jacked tests profile` and the records of the run):

- how to run one file;
- the targeted set: the tests of the code that a change touches, and each real guard of `failing_sets`;
- the full gate with its record step: `jacked tests run --kind full -- <gate with {junit}>`;
- the label of the gate machine, when the repository names one;
- the tier lanes, with their runner and how often they run.

Give the rule for a red full gate:

1. Run the failed tests first.
2. When the recorder says that the same failing set was recorded before, run those tests on the base branch in the same checkout before a repair. A failure there is the state of the checkout or a defect of the base, not a defect of the branch.
3. Repair, then run the full gate one more time.

## The gate lines

When the repository has a gate script, add three things there: the wrapper (`jacked tests run`), the JUnit output, and the loss line (`jacked tests loss`). Use the gate line of the jacked reference: it runs the bare gate when `jacked tests` is not installed. The loss line is a report: it goes inside the same branch, after the gate, and it never changes the exit code of the script.

```sh
if jacked tests run --help >/dev/null 2>&1; then
  jacked tests run --kind full -- <the gate command, with its JUnit option set to {junit}>
  code=$?
  jacked tests loss || echo "jacked tests loss made no report" >&2
  (exit "$code")  # the status of the block is the exit code of the gate
else
  echo "jacked tests is not installed: the gate runs with no record" >&2
  <the gate command>
fi
```

`loss` gives exit 1 when it cannot make a report, for example in a shallow clone with no `origin/HEAD`, so a bare `jacked tests loss` line can stop a script that runs with `set -e`. A gate script that hosted CI runs is a CI change: the pull request proposes it, and the owner approves it.

Keep the typed gate command and the folder of the baseline. The recorder pins the SHA-256 of the typed command and the folder, so a gate through the script then has the command SHA of the ledger. A different spelling is a different gate, and `jacked tests seen` cannot prove its tree.

When the repository has no gate script, write those commands into the Tests section. Make a gate script only when the rules of the repository ask for one.
