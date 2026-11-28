# Slow causes and their repairs

A slow test gets a repair (a speed row) or a smaller input. Slow is never a reason to delete. Each repair comes from a measured cause: read the phases of the slow file first (`jacked tests profile`, and the setup, call and teardown time of the runner in `references/runners.md`).

## How to find each cause, and its repair

- **A setup that each test repeats.** The setup phase is larger than the call phase, and it is the same work for each test of the file. Repair: a shared fixture of a wider scope (pytest `scope="module"` or `scope="session"`, a `beforeAll`), or one shared parse of the source tree for each session instead of one for each test. Keep each test isolated from the state that the others change.
- **A subprocess for each call.** The call phase starts a new interpreter or a binary to test a function. Repair: a call in the same process, through the function that the command calls. Keep one end-to-end test of the command itself.
- **A real clock.** A sleep, a timeout or a poll waits for real time. Repair: an injected clock, or a fake timer of the runner. The code takes the clock as an argument or a dependency.
- **A commit to a real database.** Each test writes and cleans up. Repair: a transaction for each test with a rollback, not a commit and a delete.
- **A large input.** The test reads a big file or builds a big structure to check a small rule. Repair: a smaller input that keeps the case that the rule decides. Name the case in the test.

## Each repair needs the planted-defect check

A speed repair changes the test, so it can lose the mistake that the test catches. Plant a defect in the code under test in a scratch worktree: the old form of the test fails, and the new form fails too. The row's proof is `defect` with subject failed and after failed, and its `commits` are the subject commit and the after commit of the chain.

A speed repair can change production code for its measured cause, for example to take an injected clock. The report lists each changed file that holds no test. A repair never deletes production code.

## A repair never weakens a tripwire

A tripwire keeps tests away from the real machine: a guard that refuses the real home folder, the real credentials, the real network or a real binary. A repair that makes a test faster by passing around such a guard is not a repair. Keep the guard, and find another cause.
