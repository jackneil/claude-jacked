# Slow causes and their repairs

A slow test gets a repair (a speed row) or a smaller input. Slow is never a reason to delete. Each repair comes from a measured cause: read the phases of the slow file first (`jacked tests profile`, and the setup, call and teardown time of the runner in `references/runners.md`).

## How to find each cause, and its repair

- **A setup that each test repeats.** The setup phase is larger than the call phase, and it is the same work for each test of the file. Repair: a shared fixture of a wider scope (pytest `scope="module"` or `scope="session"`, a `beforeAll`), or one shared parse of the source tree for each session instead of one for each test. Keep each test isolated from the state that the others change.
- **A subprocess for each call.** The call phase starts a new interpreter or a binary to test a function. Repair: a call in the same process, through the function that the command calls. Keep one end-to-end test of the command itself.
- **A real clock.** A sleep, a timeout or a poll waits for real time. Repair: an injected clock, or a fake timer of the runner. The code takes the clock as an argument or a dependency.
- **A real git repository for each test.** Each test runs `git init` and several commits through new git processes, and the setup phase holds that time. Repair: build the repository once for each session (or for each xdist worker), and give each test a copy of its folder. A copy is a file copy, not a git process. Keep one test that builds its repository from nothing, for the code that does that.
- **A large input.** The test reads a big file or builds a big structure to check a small rule. Repair: a smaller input that keeps the case that the rule decides. Name the case in the test.

## Database tests

A test database costs time in four places. Read the fixtures of the database first (the conftest, and each fixture that a database test takes), then time one database test alone and one with its neighbors.

- **A schema built for each test.** A fixture creates the tables (or runs the migrations) and drops them in each test. Repair: build the schema once for each session, or once for each xdist worker. For Postgres, migrate one template database once, and make each worker's database with `CREATE DATABASE <name> TEMPLATE <template>`, which copies files instead of running the migrations again. For SQLite, build the file once and copy it for each test.
- **A `TRUNCATE` or a delete for each test.** Each test empties every table before it, after it, or both. With `RESTART IDENTITY CASCADE` on many tables, that is a lock on each table, every test. Repair: a transaction for each test that the fixture rolls back. When the code under test commits, open a connection, begin a transaction on it, and bind the session to that connection with savepoints (SQLAlchemy 2: `Session(bind=connection, join_transaction_mode="create_savepoint")`). Then the commit of the code ends a savepoint, and the rollback of the fixture undoes all of it. Sequences are not transactional: a test that asserts an ID value must read the ID it got, not expect 1.
- **One shared database for every runner.** Every xdist worker, and every agent that runs tests at the same time, uses the same test database. The runs then collide, or a guard refuses the second run, so the runs go one at a time. Repair: one database for each worker and each run, named from the worker ID (`PYTEST_XDIST_WORKER`, `gw0`, `gw1` and so on) and a run ID, each made from the template above. Drop each one at the end of the session.
- **A new connection for each use.** A test engine with no pool (`NullPool`, or a new client for each call) opens a connection, and for a network database a login, every time the code asks for one. Repair: a pooled engine for each session or worker, and a dispose at the end of the session. Keep `NullPool` only where a test checks the connection handling itself.

Each database repair is a speed row and needs the planted-defect check below. Also check isolation: run the touched tests twice in a row, and once in a shuffled order when the project has a plugin for it (pytest-randomly or pytest-random-order). A rollback that does not cover a write leaves data for the next test.

## Each repair needs the planted-defect check

A speed repair changes the test, so it can lose the mistake that the test catches. Plant a defect in the code under test in a scratch worktree: the old form of the test fails, and the new form fails too. The row's proof is `defect` with subject failed and after failed, and its `commits` are the subject commit and the after commit of the chain.

A speed repair can change production code for its measured cause, for example to take an injected clock. The report lists each changed file that holds no test. A repair never deletes production code.

## A repair never weakens a tripwire

A tripwire keeps tests away from the real machine: a guard that refuses the real home folder, the real credentials, the real network or a real binary. A repair that makes a test faster by passing around such a guard is not a repair. Keep the guard, and find another cause.
