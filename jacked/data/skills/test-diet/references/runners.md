# The commands of each runner

Read each command in the runner's own documentation before you write it into a ledger, a batch or a Tests section. Versions change flags. The commands here were read in the documentation of each runner on 2026-11-28. When the session cannot read the documentation, use the commands here as they are and say so in the report. Use the gate command of the repository as it is typed: the recorder pins the SHA-256 of the typed command, so a different spelling is a different gate.

For each runner:

- the full gate with a JUnit file (the placeholder `{junit}` gets the path of a private report file);
- one file;
- the IDs of the full gate's selection, with no parallel workers (the ref of `jacked tests ids`);
- random order, and two workers;
- the time of setup, call and teardown for one file;
- the collection and import time;
- the related-test feature;
- the coverage command that writes Cobertura XML (for `jacked tests covdiff`).

Each coverage command writes its output into the coverage folder of the run, outside the work tree (step 9 of the skill): `<coverage folder>` below. Give that folder to the tool as an absolute path. `<side>` is `base` for the run on the base commit and `final` for the run on the last commit. Each side writes its own files: vitest and jest write a file with a fixed name, and vitest deletes its output folder before a run (`coverage.clean`), so the two sides never share a folder.

## pytest

- Full gate: `jacked tests run --kind full -- <python -m pytest ...> --junitxml={junit}`. pytest writes `__pycache__/` folders into the work tree, and then the run cannot prove a tree: set `PYTHONDONTWRITEBYTECODE=1` in the environment of `jacked tests run`, not in the typed command.
- One file: `python -m pytest tests/test_x.py`.
- IDs: `jacked tests collect --runner pytest -- python -m pytest --collect-only -q <the selection of the gate>`, with no `-n`. A module that pytest skips at import has no line in the listing. When the before side of batch 1 lacks a test of the baseline for that reason, use the run IDs of the two gates as the refs.
- Random order: pytest has none of its own. Use the plugin that the repository has: pytest-randomly shuffles by default (`-p no:randomly` turns it off), and pytest-random-order needs `--random-order`. Add no plugin to the repository for this.
- Two workers: `-n 2` with pytest-xdist.
- Setup, call and teardown: `--durations=0 --durations-min=0` prints each phase of each test.
- Collection and import time: `python -X importtime -m pytest --collect-only -q`, and the time of `--collect-only` itself.
- Related tests: none built in. pytest-testmon (`--testmon`) when the repository has it.
- Coverage: `COVERAGE_FILE=<coverage folder>/.coverage-<side> python -m pytest --cov=<package> --cov-report=xml:<coverage folder>/<side>.xml` (pytest-cov), or `coverage run -m pytest` then `coverage xml -o <coverage folder>/<side>.xml`, with the same `COVERAGE_FILE`. Without `COVERAGE_FILE`, the data file `.coverage` goes into the work tree.
- The test files are the files that the pytest config names (`python_files`, from the gate folder down), and the doctest files that a doctest glob of the config names. A test in any other file is in-source: a batch edits that file and never deletes it.

## vitest

- Full gate: `jacked tests run --kind full -- npx vitest run --reporter=default --reporter=junit --outputFile.junit={junit}`.
- One file: `npx vitest run src/a.test.ts`.
- IDs: `vitest list` omits skipped tests, so a collection cannot show the removal of a skipped test. The refs of each vitest batch are the run IDs of two full gates, from batch 1 on: `jacked tests run --kind full -- <gate> --no-file-parallelism`. `jacked tests collect` refuses vitest.
- Random order: `--sequence.shuffle.files` and `--sequence.shuffle.tests`.
- Two workers: `--maxWorkers 2`.
- Setup, call and teardown: the duration line of the run gives transform, setup, collect, tests, environment and prepare.
- Collection and import time: the collect and transform parts of that line.
- Related tests: `npx vitest related <source files> --run`, or `npx vitest run --changed`.
- Coverage: `npx vitest run --coverage.enabled --coverage.reporter=cobertura --coverage.reportsDirectory=<coverage folder>/<side>`. It writes `<coverage folder>/<side>/cobertura-coverage.xml`, and it deletes that folder first.

## jest

- Full gate: jest writes its JUnit file at the path of its jest-junit settings. Give that path with `jacked tests run --kind full --junit <path> -- npx jest --ci --reporters=default --reporters=jest-junit`. The reader needs four jest-junit settings: see the "Runner settings" of the jacked reference.
- One file: `npx jest src/a.test.js`.
- IDs: `jest --listTests` lists files, not tests. The refs of each jest batch are the run IDs of two full gates with `--runInBand`.
- Random order: `--randomize` shuffles the tests in a file.
- Two workers: `--maxWorkers=2`.
- Setup, call and teardown: the time of each file in the default reporter, and `--verbose` for each test.
- Collection and import time: none of its own. Time one file with an empty filter.
- Related tests: `npx jest --findRelatedTests <source files>`.
- Coverage: `npx jest --coverage --coverageReporters=cobertura --coverageDirectory=<coverage folder>/<side>`. It writes `<coverage folder>/<side>/cobertura-coverage.xml`.

## Playwright

- Full gate: Playwright writes its JUnit file at the path of `PLAYWRIGHT_JUNIT_OUTPUT_FILE` or of its configuration. Give that path with `jacked tests run --kind full --junit <path> -- npx playwright test --reporter=list,junit`.
- One file: `npx playwright test tests/a.spec.ts`.
- IDs: `jacked tests collect --runner playwright -- npx playwright test --list --workers=1`.
- Random order: `--shuffle`.
- Two workers: `--workers=2`.
- Setup, call and teardown: the list reporter prints the time of each test. A fixture of a worker shows as the time of the first test of that worker.
- Collection and import time: the time of `--list`.
- Related tests: `--only-changed` runs the test files that changed against a ref.
- Coverage: Playwright writes no Cobertura XML by itself. Use the coverage tool that the repository has for its browser code, or skip `covdiff` and say so in the report.

## Go (gotestsum)

- Full gate: `jacked tests run --kind full -- gotestsum --junitfile {junit} -- ./...`.
- One package: `go test ./pkg/x`. One test: `go test ./pkg/x -run '^TestName$'`.
- IDs: `go test -list` names no ID for each subtest. The refs of each Go batch are the run IDs of two full gates with `-p 1`.
- Random order: `-shuffle=on`.
- Two workers: `-p 2` (packages) and `-parallel 2` (tests that call `t.Parallel`).
- Setup, call and teardown: the JUnit file gives the time of each test. A `TestMain` is the setup of its package.
- Collection and import time: the build time. Time `go test -run '^$' ./...`.
- Related tests: none. The tests of a changed file are the tests of its package.
- Coverage: `go test -coverprofile=<coverage folder>/<side>.txt ./...`, then `gocover-cobertura < <coverage folder>/<side>.txt > <coverage folder>/<side>.xml`.

## cargo-nextest

- Full gate: nextest writes its JUnit file at the path of its profile (`[profile.<name>.junit] path` in `.config/nextest.toml`). That path is relative to the store folder of the profile: the file is `<store dir>/<name>/<path>`, by default `target/nextest/<name>/<path>` from the workspace root. Give that full path with `jacked tests run --kind full --junit <full path> -- cargo nextest run --profile <name>`.
- One test binary or test: `cargo nextest run -E 'test(<name>)'`.
- IDs: `jacked tests collect --runner nextest -- cargo nextest list --message-format json`. Only the JSON listing shows each `#[ignore]` test, so the refs of a nextest batch are collections. A text listing is refused.
- Random order: nextest runs each test in its own process, so the order of tests in a process does not apply.
- Two workers: `-j 2` (`--test-threads 2`).
- Setup, call and teardown: the JUnit file gives the time of each test. A setup script of the profile is the setup.
- Collection and import time: the build time. Time `cargo nextest list`.
- Related tests: a filterset such as `-E 'rdeps(<crate>)'` runs the tests of the crates that depend on a crate.
- Coverage: `cargo llvm-cov nextest --cobertura --output-path <coverage folder>/<side>.xml`.
- A Rust unit-test module in `src/` is in-source: a batch edits that file and never deletes it.
