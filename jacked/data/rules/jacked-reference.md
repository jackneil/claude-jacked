# Jacked Reference (for Claude Code)

This file gives you deep knowledge about the jacked toolkit installed on this system.
Read this when the user asks about jacked features, installation, logs, or troubleshooting.

## What Jacked Is

- Multi-account manager + skills suite for Claude Code (and Codex): live usage tracking, auto account-switch, smart reviewers, quick commands, web dashboard
- Installed via `uv tool install`, configured via `jacked install`
- Source: https://github.com/jackneil/claude-jacked

## File Locations

| File | Purpose |
|------|---------|
| `~/.claude/settings.json` | Hook configuration (PreToolUse, Stop) |
| `~/.claude/CLAUDE.md` | Behavioral rules (between `# jacked-behaviors-v2` markers) |
| `~/.claude/jacked-reference.md` | This reference doc |
| `~/.claude/agents/*.md` | The review/workflow agents that are on (see Smart Reviewers below) |
| `~/.claude/jacked-agents.json` | Your choices from `jacked agents enable` / `disable` |
| `~/.claude/commands/*.md` | Slash commands (20 total; the 7 quick ones detailed under Quick Commands below: /dc, /pr, /learn, /blindspot, /redo, /techdebt, /audit-rules) |
| `~/.claude/skills/*/SKILL.md` | Skills (34 total; every skill is slash-invocable as /name). Ten used to ship as commands: /dcr, /qa, /ux, /qa-video, /demo-video, /docs-sync, /swarm-research, /whats-next, /release, /lockdown. Their engine is in SKILL.md, plus the `references/` folder beside it for a skill that ships one (/dcr does), so there is no command file for them. /test-diet, /review-animations and /reimagine are skills that only the user starts |
| `~/.claude/jacked-guardrails/*.md` | Guardrails templates (base + 4 languages) |
| `~/.claude/jacked-hooks/*.sh` | Git hook templates (installed extensionless) |
| `~/.claude/jacked-templates/*.html` | HTML scaffolds for human-readable artifacts (plans, specs, research, checkpoints) |
| `~/.claude/jacked-templates/goal-brief.md` | The `/goal` brief template that `/goal-maker`, `/whats-next` and `/bhag` read |
| `<project>/JACKED_GUARDRAILS.md` | Per-project coding standards (created by `jacked guardrails init`) |

## Artifact Format Preference

When you write a file that a **human will open and read** (plans, specs, research summaries, checkpoints, design docs, internal knowledge artifacts), **prefer HTML over Markdown**. Markdown is only a great choice when something else renders it for the human — GitHub's web UI, a wiki engine, a docs site. When the user opens the file directly from disk, HTML wins on every axis:

| Need | Markdown (opened locally) | HTML |
|------|---------------------------|------|
| Headings, sections | Plain text, no styling | Typography, anchored TOC |
| Diagrams | Stays as `mermaid` source code | Renders via Mermaid.js |
| Tables | ASCII pipes | Styled, accessible |
| Code | Backticks | Monospace block with proper background |
| Dark mode | None | `prefers-color-scheme` adapts |
| Print / PDF export | Untyped page breaks | Print stylesheet with `break-inside: avoid` |

### Rule

- **HTML (`.html`)** for: `docs/plans/`, `docs/specs/`, `docs/design/`, `docs/superpowers/plans/`, `docs/superpowers/specs/`, `.claude/checkpoints/`, `.claude/research/`, and any other location holding a human-consumed artifact.
- **Markdown (`.md`)** for: `README.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `LICENSE.md`, `_wiki/*.md` (GitHub-rendered), and `CLAUDE.md`, `AGENTS.md`, `lessons.md`, `MEMORY.md` (Claude reads these as instructions at session start — Markdown is the format Claude Code expects there).

### How to write an HTML artifact

Start from the bundled template. The canonical filename is **`plan-template.html`** — it covers all artifact types (plans, specs, research, checkpoints) via the `<meta name="jacked:type">` tag and adaptive sections:

```bash
cp ~/.claude/jacked-templates/plan-template.html docs/superpowers/plans/$(date +%Y-%m-%d)-{slug}.html
```

The template includes:
- Embedded CSS (no external stylesheet — works offline)
- Mermaid.js via CDN with **automatic fallback** that surfaces diagram source if the CDN is unreachable
- Dark mode via `prefers-color-scheme`
- Print stylesheet with sensible page breaks
- Metadata `<meta>` tags (`jacked:type`, `jacked:status`, `jacked:branch`, `jacked:date`) so artifacts are machine-introspectable
- Status badges, callouts (info/warn/danger/ok), task checklists, file-structure tables, anchored TOC

Replace `{{PLACEHOLDERS}}`, keep the sections you want, delete the rest. Pure HTML — no preprocessor.

### When to break the rule

You may keep Markdown for an internal artifact **only** when a downstream tool *requires* Markdown input — a static-site generator that ingests `.md`, a linter that scans Markdown for issues, a CI step expecting specific frontmatter. That's the only valid reason.

"It feels short," "no diagrams needed," "it's just notes," or "the user will probably never reopen it" are NOT valid overrides. The template's overhead is one `cp` command; the cost of getting it wrong is a file that's harder to read every time anyone opens it.

## CLI Commands

```
jacked install [--sounds] [--force] [--no-packs] [--packs NAME]  # Install suite (refreshes the skill packs you have; --no-packs to skip)
jacked uninstall [--sounds]                         # Remove from Claude Code (also removes enabled skill packs)
jacked agents list                                  # List the shipped agents: core or optional, on or off, installed or not
jacked agents enable NAME / disable NAME            # Turn an agent on or off; later installs keep the choice
jacked packs list                                   # List the optional skill packs + on/off status + install counts
jacked packs enable NAME / disable NAME             # Install / durably remove a pack via the npx skills CLI
jacked packs update [NAME]                          # Refresh the packs you have from their upstream repos
jacked skills listing [--apply|--reset] [--window 200k|1m] [--json]  # Skills Claude sees without a description + fix
jacked permissions audit [--fix] [--yes]            # Audit permission rules for dangerous wildcards
jacked check-version                                # Check for newer PyPI version
jacked webux                                        # Launch the web dashboard
jacked service start                                # Start the tray service (menu-bar pill on macOS)
jacked service restart --host 0.0.0.0               # Expose dashboard beyond loopback (Tailscale/LAN)
jacked awake on [--for 2h] / off / status           # Keep this computer awake while the service runs (Windows, macOS)
jacked init [--repo PATH] [--language LANG]          # Set up guardrails + lint hook in project
jacked guardrails init [--repo PATH] [--force]       # Create JACKED_GUARDRAILS.md from templates
jacked lint-hook init [--repo PATH] [--force]        # Install pre-push lint hook in .git/hooks/
jacked dcr engine [--json]                          # Show the /dcr review engine config + Codex readiness
jacked dcr engine set codex --model M --effort E    # Route /dcr volume reviewers to the Codex CLI
jacked dcr engine clear                             # Back to Claude reviewers (the default)
jacked advisor --from codex --lens ux               # Preview one other subscription without a model call
jacked advisor --from claude --provider grok --lens rebuttal --tier deep --ask  # Read brief from stdin
jacked tests run [--kind full|targeted] -- CMD...   # Run a test gate, record the run, return its exit code
jacked tests seen -- CMD...                         # Exit 0 when this tree passed this gate command here
jacked tests profile / history / loss               # Gate time, run history, tests a change removes
python -m jacked                                    # Alternative invocation
```

### Subscription advisors

Use `/jacked-advisor` in Claude Code or `$jacked-advisor` in Codex for one independent opinion.
Claude Code keeps its own `/advisor` command.
Antigravity gets the shared skill. Grok Build can discover it through Claude
compatibility. The skill requires the Jacked CLI and a recent usage reading for
the signed-in account. It leaves the `/dcr` engine setting alone.

`jacked advisor --from claude` previews a choice without a model call. Set
`--from` to the current harness (`claude`, `codex`, `grok`, `agy` or
`antigravity`). Use `--provider` to restrict the destination. Choose one
`--lens` from `review` (default), `design`, `ux`, `human-factors`, `technical`,
`cto`, `cso`, `ideas` and `rebuttal`. The default `--tier quick` requests a
cheaper model or lower effort. `--tier deep` requests a stronger model or
higher effort. Claude uses the Haiku and Opus aliases respectively. The other
CLIs use their default model with low or high effort. To choose a model for
one tier, set `JACKED_ADVISOR_<PROVIDER>_<TIER>_MODEL` in your environment,
for example `JACKED_ADVISOR_CODEX_QUICK_MODEL`. Use `ANTIGRAVITY` for agy.
Choose a model ID your subscription supports. Preview shows the requested
`model` or `null` for the CLI default.

Jacked checks the live login against the selected account. It skips blocked or
unverifiable subscriptions and readings older than 15 minutes. Each applicable
window at 90% or more must reset within the next hour. A window at 100% always
blocks the call. Jacked prefers the lowest usage band (10 percentage points
wide), then considers the lens. A named provider gets the same checks.

`--ask` checks again and sends at most one authorized, sanitized brief from
standard input (UTF-8, up to 4,000 characters). Read the JSON `status` and
`reasons`. A preview can return `ready`. On `ok`, verify the returned `advice`
before using it. On `skipped` or `error`, stay local without retrying or
switching accounts.

### DCR review engine

`/dcr` (0.91.0+) can run its volume reviewers on the OpenAI
Codex CLI instead of Claude Task subagents, so review fan-out spends the user's
OpenAI subscription instead of their Anthropic plan. Config lives in
`~/.claude/jacked-dcr.json`, written by `jacked dcr engine set` or the dashboard
card (Settings > Features > Review Engine; GET/PUT /api/dcr-engine). At review
time /dcr runs one `jacked dcr engine --json` call; the output carries
engine/model/effort, the `keep_on_claude` lens list, a live Codex preflight
(installed + signed in = `usable`), and the packaged findings-schema path
(`jacked/data/schemas/dcr-review-output.schema.json`) that Codex jobs bind with
`--output-schema`. Judgment never moves: lens selection, finding validation, the
fix phase, and the verdict stay in the parent Claude session; `keep_on_claude`
lenses (default Security + Frontend Design) always spawn as Claude reviewers.
Every failure shape falls back to Claude - codex missing/unauthed, a corrupt
config file, a failed or hung Codex job (that one reviewer re-runs as a Claude
Task) - so a review never blocks on the engine and no lens is ever dropped.
Defaults when enabling: model `gpt-6-astra`, effort `xhigh`. Any Codex model
name is accepted; effort is one of none/minimal/low/medium/high/xhigh/max/ultra.
`gpt-6-astra` needs Codex CLI 0.153.0 or newer; on an older CLI the engine
reports the reason and reviews on `gpt-5.6-sol` until you run `codex update`.
A stored `gpt-5.6-luna` (the default through 0.103.0) migrates to `gpt-6-astra`.

Chain-of-command auto-load (0.76.0+): `jacked install` registers a synchronous
SessionStart hook (`jacked _hook session_start`) that injects a short digest of
the chain-of-command dispatch policy into every new Claude Code session, making
the model-dispatch lanes binding from the first turn with no /chain-of-command
invocation. The digest is fixed text that ships with jacked; it is never the
text of ~/.claude/skills/chain-of-command/SKILL.md. Run /chain-of-command for the
full policy. The hook keeps its whole output (digest, memory brief, open work,
git reality, load budget) under 9,500 characters, because Claude Code shows the
model only a 2,000-character preview of a hook output over 10,000. When a block
does not fit, the last line names it: `[trimmed: open work]`. Disable: toggle the
chain-of-command skill off in the dashboard (the digest goes when the skill
file is absent). `jacked uninstall` removes the hook entry.

Skill packs (0.82.0+): curated collections of third-party skills installed LIVE
from their upstream GitHub repos via the vercel-labs skills CLI (`npx skills`,
Node 18+ required); nothing is vendored. Registry ships in jacked/data/packs.json
(currently `marketing` = 28 curated skills from coreyhaines31/marketingskills,
`design-extras` = improve-animations from emilkowalski/skills, `ui-skills` = 4
skills from ibelick/ui-skills). Packs are OPTIONAL: a new install adds none; add
one with `jacked packs enable NAME`, remove it with `jacked packs disable NAME`.
State in ~/.claude/jacked-packs.json is a v2 three-state model
(`{"version":2,"packs":{name:{"state":"enabled"|"disabled","at":iso}}}`): an
explicit decision wins, and a pack with no entry is on when a skill from it is
already installed (or when the registry marks it `default: true`; none is now).
Disable writes a durable "disabled" (never drops the entry). v1 files migrate on
load. Skills land canonical in ~/.agents/skills/ with symlinks in ~/.claude/skills/
tracked by the skills CLI lockfile (~/.agents/.skill-lock.json). Every
`jacked install` and upgrade refreshes the packs that are on. A pack skill that
the user removed (gone from ~/.claude/skills, lock entry still there) stays
removed, and a pack that is on only because some of its skills are installed
never gains the others: the output says how many were left out, and
`jacked packs enable NAME` adds them. Dashboard toggles: Settings > Features > Skill
Packs (GET/PUT /api/packs; GET exposes enabled/default/explicit per pack). Exit
codes from the skills CLI are untrusted (rc=0 even when nothing installs); jacked
verifies every operation on disk. Removal is lockfile-source-checked and install
refuses to overwrite a skill dir you already own (both from another source or
unmanaged) so a same-named user skill is never clobbered.

Remote dashboard access (0.76.0+): the dashboard binds 127.0.0.1 by default. Any
`--host` beyond loopback is hardened server-side (no CORS wildcard, same-origin
WebSocket gate, cross-site write rejection, Host-header validation against DNS
rebinding); there is still NO auth layer, so reachability must be restricted at
the network layer (Tailscale ACL scoped to the port, firewall). Escape hatches:
`JACKED_ALLOWED_ORIGINS` (extra cross-origin consumers) and `JACKED_ALLOWED_HOSTS`
(custom DNS names) env vars on the service process. Alternative that needs no
rebind: `tailscale serve --bg 8321`. See README "Remote Access (Tailscale)".

Retired in 0.70.0: the security gatekeeper (`jacked gatekeeper *`, superseded by
Claude Code's native auto permission mode) and Qdrant session search
(`jacked search/backfill/status/configure`, the `/jacked` skill, the `[search]`
extra). `jacked install` prunes their hooks from settings.json automatically.

## Gate recorder (jacked tests)

The `jacked tests` group records each run of a test gate. It reads the JUnit XML report of the runner: pytest, vitest, jest, Playwright, Go (gotestsum) or cargo-nextest. Then it tells you if a tree passed a gate command, where the time of a gate goes, and which tests a change removes or weakens.

### The gate line

Put this block in the gate script of a repository. When the installed jacked has no `tests` group, the block runs the bare gate command and prints one line on standard error. The exit code is always the exit code of the gate command.

<!-- gate-line -->
```sh
if jacked tests run --help >/dev/null 2>&1; then
  jacked tests run --kind full -- uv run python -m pytest -n auto --junitxml={junit}
else
  echo "jacked tests is not installed: the gate runs with no record" >&2
  uv run python -m pytest -n auto
fi
```

### Commands

```
jacked tests run [--kind full|targeted] [--junit GLOB] [--input GLOB] [--label TEXT] [--runner NAME] [--strict] [--wait SECONDS] -- CMD...
jacked tests record --junit PATH [--exit-code N] [--wall SECONDS] [--commit SHA] [--machine LABEL] [--report-root PATH] [--started ISO] [--kind full|targeted] [--label TEXT] [--runner NAME]
jacked tests seen [--input GLOB] [--any-machine] [--json] -- CMD...
jacked tests profile [--run ID] [--machine LABEL] [--top N] [--json]
jacked tests history [--machine LABEL] [--days N] [--json]
jacked tests prune --before YYYY-MM-DD [--dry-run]
jacked tests loss [--base REF] [--json]
jacked tests ledger verify|baseline|digest PATH
jacked tests collect --runner NAME -- LISTCMD...
jacked tests ids --before REF --after REF --ledger PATH --batch N
jacked tests covdiff --before XML --before-commit REV --after XML --after-commit REV --ledger PATH [--before-report-root PATH] [--after-report-root PATH]
jacked tests report --ledger PATH [--after RUN_ID] --out PATH
jacked tests load [--since YYYY-MM-DD] [--projects PATH] [--longest N]
jacked tests cap on|off|status [--workers N]
jacked tests governor on|off|status
jacked tests affected [--base REF] [-- CMD...]
```

- `jacked tests run` runs CMD, records the run, and returns the exit code of CMD. A recorder error never changes that code. The one exception is `--strict`: it gives exit 1 when the gate returns 0 and the report holds failures. `--strict` needs a git work tree: outside one, `run` reads no report and records nothing, so the exit code is the code of the gate. When CMD cannot start, the exit code is 127. When signal N stops CMD, the exit code is 128 plus N. A SIGTERM or a SIGHUP to `run` goes on to CMD. Under `nohup`, SIGHUP stays ignored for CMD, as with `nohup CMD`. Put the options before CMD. Put `--` between the options and CMD.
  - Ctrl-C before the gate starts gives exit 130, and jacked records nothing. Ctrl-C while the gate runs goes to the gate too. Then the exit code is the code of the gate, and the record says that the user stopped the run. `seen` does not accept such a run, because the report can be partial, and `profile` does not use it as the newest full run. Ctrl-C after the gate stops makes `run` write the record without the tree after the gate, so that run cannot prove a tree.
  - The placeholder `{junit}`: an argument that holds the text `{junit}` gets the path of a private report file. `run` makes a private temporary folder for it, reads the report after the gate, and then removes the folder. The record holds the SHA-256 of the arguments as you typed them, so the path does not change the identity of the command.
  - A command with no `{junit}` and a run with no `--junit` have no report. Then `run` prints one line before the gate: the run cannot prove a tree.
  - After each record, `run` prints one line: `recorded <run id>, verdict <verdict>, recorder <seconds> s.` The seconds are the time of the recorder itself, without the gate.
  - When a recorder step fails, `run` prints one line that names the step and what the failure costs, for example `The run is not recorded.` The traceback goes to the debug log (`jacked -v`).
  - When `run` cannot write the history store, it prints one line that names the store folder, and it does not record the run. The exit code is still the exit code of the gate. A sandbox that makes the `.git` folder read-only gives this result, for example the default sandbox of Codex.
  - `--junit GLOB`: use it for a runner that writes its report at a fixed path. Before the gate, `run` takes the SHA-256 of each file that matches. After the gate, it reads each match that is new or that has new content. It prints one line for each match that it did not read, so an old report never becomes this run. Two runs at the same time with one fixed `--junit` path can read the report of the other run. When two gates can run at the same time, use `{junit}`: each run gets its own private path.
  - `--kind full|targeted` is a label for `profile` and `history`. `jacked tests ids` accepts only a run of the kind `full` as a ref.
  - One full gate runs at a time on a machine. A `run --kind full` takes the full-gate slot in `~/.claude/jacked-tests/` before CMD starts. When another full gate holds it, `run` gives exit 75 at once, and its line names the process, the folder and the age of that gate. `run --wait SECONDS` waits up to that long for the slot first, and says so when it starts to wait. The slot dies with its process, so a crash never leaves it taken.
  - When other `run` commands are active on the machine, CMD gets `PYTEST_XDIST_AUTO_NUM_WORKERS`: the cores (the performance cores on Apple silicon) divided among the active runs, or the value already set (a cap) when that is lower, so `pytest -n auto` takes its share. A run alone keeps the runner's own worker count. CMD also gets `JACKED_TESTS_GATE=1`, and a `run` inside a gate takes no slot and sets no share.
  - The slot and the share are bookkeeping in `~/.claude/jacked-tests/`. When that folder cannot be used (a sandbox that blocks writes to `~/.claude`), `run` prints one line and runs CMD without a turn.
  - The verdict of a run is one of five values. `passed`: exit code 0, a report with at least one test, and no failed or error test. `failed`: an exit code that is not 0. `conflict`: exit code 0 and a failed or an error test in the report, or a failure that only a suite counts (a `failures` or `errors` count of a suite that is more than its failed test cases, or a failure element of the suite itself). `no-data`: exit code 0 and no test data. `unknown`: no exit code. A pipe can turn a red gate into exit code 0, and then the verdict is `conflict`.
  - Two test cases with one ID in one report are two tests with one name: the ID fails when one of them failed. A test is flaky only through the rerun marks of its runner. The exception is go: when gotestsum runs the failed tests again, it writes each attempt as its own test case, so the last one decides, and a pass after a failure is flaky.
  - A conflict prints one line. Without `--strict`, the line says that `seen` does not accept the run, and that `--strict` gives exit 1.
  - When git cannot read the work tree (for example, a file that you cannot read, or a clean filter that git cannot start), `run` and `seen` print the same line: the git line, then "so jacked tests cannot prove this tree. Run git status to see the cause." A repository with no commit gives a line too.
  - A gate can change a path that git sees, for example a cache file that git does not ignore. Then `run` prints each changed path, and the run cannot prove a tree. Add these paths to `.gitignore`.
  - `run` hashes the `--input` files again after the gate. When the gate changed them, `run` prints one line, and the run cannot prove a tree.
  - A red run whose failing set is in an earlier record prints a notice. The notice gives the number of earlier records, the number of trees, and how many of the records are on the default branch. A count that some records do not hold prints as in `history`: `K (M not recorded)`, or `not recorded (N runs)`. Then it gives the failing test IDs and one line for each earlier record, by machine. Each list shows at most 20 rows, and then one line with the count of the rest. The record keeps each ID. It does not say whose defect it is. The last line points to "A red gate" in this reference.
  - Outside a git repository, the gate runs and jacked records nothing. The line says which git failure it is: no git program, a git call that does not answer, a repository that another user owns (git names `safe.directory`), or a folder outside a work tree. The line holds one line of git, at most 300 characters: the first `error:` line (git names the cause there), else the first `fatal:` line, else the first `warning:` line, else the first line. For a repository that another user owns, the line gives the caution first: trust the repository only when you trust its owner, because git and `jacked tests` then run the repository config of that owner. The other commands print the same line and give exit 1.
  - Each output line of `jacked tests` is one line. A line break or a format character (a bidi control, a zero-width character, U+FEFF or a tag character) in a stored value (a test ID, a file name, the text of an error) prints as an escape, for example `\n`, `\u2028` or `\u200b`.
- `jacked tests record` records the JUnit files of a gate run that `run` did not wrap, for example a run on hosted CI. Without `--exit-code`, the verdict is `unknown`. `--machine LABEL` names the machine that ran the gate. `--report-root PATH` gives the root folder of the machine that wrote the report, so the reader can make the paths relative. `--started ISO` needs a time zone. The command prints `<run id> <verdict>`. With no `--machine`, it also prints one line that says that the record is filed under this machine (`local`).
- `jacked tests seen` looks for a wrapped run on this machine that proves that this tree passed this command. When it finds one, it prints one line that starts with `passed before:` and gives exit 0. When not, it prints one line and gives exit 1. That line names the nearest record and what to do: a run on another machine, a run with other `--input` files, a run of another command or in another folder, or only records of `record`.
  - A run proves it when all of these are true: `run` made it, its verdict is `passed`, and the gate did not change the tree. The tree hash, the command SHA-256 and the `--input` fingerprint must also be equal.
  - The newest run of the same tree, command, folder, inputs and machine decides. When that run did not pass, `seen` gives exit 1, and its line names that run and the cause, then says: Run the gate with jacked tests run. For a run with no test data, the line also says to put `{junit}` in the command, or give `run --junit GLOB`. An older pass never hides a newer failure. With `--json`, a miss prints `null` on standard output and the line on standard error.
  - The command identity holds the folder that the gate ran in, relative to the top of the work tree. A run in `sub` never proves the same command at the top, because the same command can collect a different set of tests in a different folder. Run `seen` in the folder where the gate runs. The hit line names that folder.
  - A record of an older or newer record format never proves a tree. `history` and `profile` still show it.
  - The commit is not compared, so two commits with the same content are one tree. A run of `record` never proves a tree.
  - When this machine has no identity (the file cannot be read or made, or holds no valid identity), `seen` prints one line that names the file and the cause.
  - `--any-machine` also accepts a run of a different machine. The newest run of each machine decides for that machine. When no machine has a newest run that proves the tree, the line names the newest run of each machine (at most 20) and its cause. `seen` never compares the times of two machines. `--json` prints the record, or `null`.
- `jacked tests profile` shows where the time of a run goes, by file and by test.
  - By default, it shows the newest run with the kind full. When no run has the kind full, it shows the newest run. The default machine is the machine of the newest full run.
  - It prints the number of files that hold half of the test seconds. When each file took 0 seconds, it prints `every file took 0 seconds`. When some files have no time and each other file took 0 seconds, it prints `every file with a time took 0 seconds`.
  - A value that the record does not hold prints as text (`no time recorded`, `no time`, `kind not given`), never as 0 or as an empty space. The JSON gives `null`.
  - `--top N` sets the rows of each text table, and `--json` prints all rows. It prints a setup share only when the record holds one, and a JUnit report never holds one.
  - With no run in the history, `profile` gives exit 1, and its line says to run the gate with `jacked tests run` first. An unknown `--run` or `--machine` also gives exit 1. The line for an unknown `--machine` gives the machine labels in the history.
- `jacked tests history` shows the runs of one machine.
  - It shows the verdict counts, the failing sets and the flaky tests. It also shows the trees that passed one command two times or more, and the labels of the other machines.
  - `--days N` shows only the last N days. The last line gives the size of the history in bytes, because jacked deletes nothing automatically.
  - A value that the record does not hold prints as text, never as 0. A count of a failing set that no run holds prints `not recorded (N runs)`. A count that only some runs hold prints `K (M not recorded)`. A size that jacked cannot read prints `the folder cannot be read`.
  - With no run in the history, `history` prints one line and gives exit 0. An unknown `--machine` gives exit 1.
- `jacked tests prune --before YYYY-MM-DD` deletes each run and each ID collection whose UTC date is before that date. It prints `deleted <run id>` for each deleted run, and `deleted the collection <id>` for each deleted collection. Then it prints the number of runs that stay, and the number of collections that stay when the history has collections. It also deletes each temporary file of a write that stopped more than 24 hours before (at any date), and prints the count of those files. With `--dry-run`, it prints `would delete <run id>` and `would delete the collection <id>`, and it deletes nothing. jacked deletes nothing automatically.
- `jacked tests loss` compares the work tree with the merge base of HEAD and `--base REF`. The work tree includes the commits, the changes that are not committed, and the untracked files that git does not ignore. With no `--base`, REF is `refs/remotes/origin/HEAD`. `loss` does no fetch. It is a report: it gives exit 0 when it makes a report, also a report with a loss.
  - The output lines are `base <commit> (<ref>)`, `net <+N|-N|0>` and `added N, removed N`. Then come the lines `removed <test>`, `added <test>`, `moved <old> -> <new>`, `fewer assertions <test>`, `fewer cases <test> <before> -> <after>`, `skip mark added <test>`, `not read <test> (<reason>)` and `not read file <path> (<kind>)`.
  - A renamed file, a test that moves to a different file, and an edited parameter value give no loss. A test that gets a new name inside one file shows as one removed test and one added test. A test that moves into a class or out of one pairs only when its body stays the same: a new indent does not count, but a change inside a string does. Otherwise it shows as one removed test and one added test.
  - `loss` reads a Python file only when its name is `test_*.py` or `*_test.py`, the default names of pytest. A function named `test_x` in another Python file is not a test.
  - `loss` reads a TypeScript or JavaScript file only when its name is `*.test.*` or `*.spec.*`, a bare `test.js` or `spec.ts`, or when it is in a `__tests__` folder. These are the default names of jest, vitest and Playwright.
  - `loss` counts these cases: the literal lists of Python parametrize marks, the rows of a literal `.each` table (TypeScript and JavaScript), and the `t.Run` calls of a Go test.
  - A `t.Run` in a for-range loop over a slice literal counts each element of that literal. The literal must be inline, or assigned in the same function and not assigned again. This Go rule reads gofmt spacing.
  - `loss` does not count a computed case list. It also does not count a `t.Run` in a loop over any other value, or a fixture parameter.
  - When a paired test has a computed case list, or a body that `loss` cannot read, `loss` prints a `not read` line.
  - A TypeScript, JavaScript, Go or Rust file with a comment or a string that does not close gives a `not read file` line with the line number, because `loss` cannot be sure of the rest of that file. A regex literal (for example `/\/*$/`) is not a comment. In a TypeScript or JavaScript file, only a block comment or a template string that does not close gives this line: a quote that does not close on its line is text, for example the apostrophe of JSX text `<p>Don't panic</p>`.
  - When `loss` cannot make a report, it prints one line and gives exit 1. With no `refs/remotes/origin/HEAD`, give `--base`, or run `git remote set-head origin --auto`. In a shallow clone with no merge base, run `git fetch --unshallow`. On a branch with no commit, make a commit first.
- `jacked tests ledger verify PATH` checks the ledger of a /test-diet run (`ledger.json`). The checks find mistakes, not a deliberate edit of an earlier record. A ready ledger gives exit 0. A ledger that is not ready, or that it cannot read, gives exit 1 and one line for each problem. A line starts with the key of the row (for example `R001`) when the problem has a row.
  - The work tree and the repository are those of the current folder. Run it in the work tree of the /test-diet run. A ledger of a run folder needs no history store. A report ledger reads the history store of the current folder.
  - It checks the ledger that HEAD holds at `PATH`, not the file of the work tree. When the file is not that ledger, it gives exit 1 and one line. It does the same when HEAD holds no ledger at `PATH`. Commit the ledger, then run it again. A ledger outside the work tree (the report mode) is in no commit, so its file is the ledger. Such a ledger is not a gate: its line says that it gives no ready verdict for a pull request.
  - It reads each proof patch `proofs/<key>.patch` from HEAD too. A patch in the work tree that is not the patch of HEAD gives one line. A patch that HEAD does not hold gives one line too.
  - A row that cuts a test (`delete` or `consolidate`) needs a kind and the seven evidence fields, each with text. A `speed`, `fix`, `delete` or `consolidate` row needs the baseline: the run `baseline_run` must prove `base_tree` with `gate_command_sha`, as `seen` proves a tree. That run must have a clean tree, and the newest run of its tree and command decides. `ledger verify` reads that baseline from the baseline evidence of HEAD (see `ledger baseline`).
  - The rule for the test of a cut depends on its kind. A dead-target cut needs a test that did not pass in the baseline or in a recorded run of the base tree. A run of an older tree does not count. A skipped test must stay skipped in each such run. A cut of each other kind needs a test that passed in the baseline, and each keeper must pass in it.
  - A proof must belong to the row as it is now. Its patch must be the regular file `proofs/<key>.patch` of the run folder, with the SHA-256 that the proof records. Each blob of a proof must be the body of its file in the tree that ships.
  - The ledger must be in a run folder `docs/test-diet/<name>/` of the work tree. A ledger outside the work tree can have no batch and no applied row. A link in the path below the top of the work tree, or below the git directory, is a problem.
    - Two trees of the chain of batches can differ only in the files of the run: `ledger.json`, `report.html`, `baseline.json` and `proofs/<key>.patch`. Each other path is a problem, also a path in the run folder.
    - The tree of HEAD must be the after tree of the last batch, modulo the same run files. So a commit after the last `ids` that changes a test or any other file is a problem. Check such a change in a batch of its own. The line of the problem names the two trees.
    - A ledger with no batch entry ties HEAD to `base_tree` in the same way. So a ledger cannot pass because it has no entry.
  - A value of the ledger, a proof patch or the baseline evidence must not hold the home path or the host name of this machine. The line of a problem names the field, never the value.
    - `ids` and `ledger baseline` write the ledger and the evidence, so they look for the login of the machine too. They check each row and each file in `proofs/` in that way, also a proposed row and a row of a later batch.
    - `ledger verify` looks for the login too when this machine recorded the ledger. That is, its history store holds `baseline_run` or a ref of a batch. So an edit of an evidence field after the last `ids` gets the full check.
    - On another machine (a CI runner, or a clone with no history store), `ledger verify` looks for the home path and the host name only. A hosted CI runner logs in as `runner`, so a test folder named `runner` is not a problem there.
    - A host name that a file path of `base_tree` holds as a whole word is public: the repository already publishes it, so it is not a problem. A gate machine named after the product (a VM `ppman` for a repository with a unit `ppman.service`) can then record a run. The source is `base_tree`, never HEAD, so a branch cannot make its host name public by adding a file. The login and the home path stay private.
- `jacked tests ledger digest PATH` prints one line for each row of the ledger file at `PATH`: the key of the row and its `row_digest`. It reads the file of the work tree, not HEAD, and it writes nothing. Write the digest into a proof with the result of that proof, never later. `ledger verify` refuses a proof whose `row_digest` is not the digest of the row as it is now.
- `jacked tests ledger baseline PATH` writes the baseline evidence of the ledger at `PATH`. That is the file `baseline.json` of its run folder, and its SHA-256 in the ledger field `baseline_sha`.
  - The evidence holds what the baseline checks read. That is the run with its runner, folder, commit, tree and command, and each case of the run. It also holds each other recorded run of the base tree. It has no size limit.
  - When a row needs the baseline, each `ids` compares the history store with the evidence of HEAD. When they differ, for example after a new run of `base_tree`, `ids` writes the evidence again, and its line names `baseline.json`. So after an `ids`, the store and the evidence agree.
  - Run `ledger baseline` for a ledger with no batch, for example when each cut is `proposed`. Run it again after a change of `baseline_run`.
  - The baseline run must be in the history store of the current folder, and it must prove `base_tree`. Else the command gives exit 1 and one line, and it writes nothing. Evidence that holds a home path, a host name or a login of this machine is not written.
  - First, `ledger baseline` checks the ledger and each file in `proofs/` for the home path, the host name and the login of this machine. A value that it finds gives one line for each field or file, exit 1, and no written file.
  - Commit `baseline.json` with the ledger. `ledger verify` reads it from HEAD and needs no history store, so it gives one result in each clone that holds the history of the branch.
  - `ledger verify` gives one line for each of these problems of the evidence:
    - HEAD does not hold it.
    - The file in the work tree is not the file of HEAD.
    - The file in the work tree does not parse. Restore it from HEAD with `git checkout HEAD -- <path>`.
    - Its SHA-256 is not `baseline_sha`.
    - It is the evidence of another run, tree or command.
- `jacked tests collect --runner NAME -- LISTCMD...` runs the list command of a runner and stores the test IDs of its listing as an ID collection. The collection holds the IDs, the tree, the folder, the runner and the SHA-256 of the command. It holds no command text and no listing text. The last line on standard output is the collection ID. A collection ID has the form of a run ID. /test-diet uses a collection as one side of a batch (`jacked tests ids`).
  - The tree must be clean. A tree with changes that are not committed gives exit 1 and one line: commit the ledger and the edits first.
  - For pytest, `collect` reads the file part of each ID against the tree, because pytest names each file from its rootdir. A config, a `pyproject.toml`, a `setup.py`, `pytest --rootdir` or `pytest -c` can move the rootdir, and a record cannot show the command.
    - The file part of each ID must be in the tree from the gate folder, or else from the top. Else `collect` refuses the listing. The line names the folder where the file is, and the config file of that folder when it has one. Run the gate from that folder.
    - A test file that is not in the tree is refused too, for example a test file in a gitignored folder. `ids` can check only a file that git tracks.
    - An ID with an empty file part is refused too. The cause can be `pytest -c`, `pytest --rootdir`, or a plugin item that has no file.
    - A folder name can start with a dot (for example `.ci/test_a.py`). Such a test file is a path of the tree, not an empty file part.
    - A listing is ambiguous when another folder also holds each of its files. pytest can then take that folder as its rootdir. Such a folder is between the top and the gate folder, or below the gate folder. It holds a pytest config, a `pyproject.toml` or a `setup.py`. `collect` refuses an ambiguous listing. Run the gate from that folder, or give it a selection that names a file outside that folder.
    - A full pytest run of `jacked tests run` gets the same check on the files of its JUnit IDs. The run is recorded as usual, and the line says that `ids` does not accept the run as a ref. `ids` refuses such a run ref with the same line.
  - Give the list command with the selection of the full gate and with no parallel workers, for example `pytest --collect-only -q`, `playwright test --list` or `cargo nextest list --message-format json`.
  - `collect` stores nothing and gives exit 1 for a list command that exits with a code that is not 0. The same applies to a listing with an error line or with no test ID. `collect` reads the listing also when the exit code is not 0. So a collection error names the runner and the line number of the error line, never the text of the listing. Run the list command alone to see the error.
  - A list command that changes the tree also stores nothing. Add the files that it writes to `.gitignore`.
  - The list command has no time-out and no cap on its output, the same as the gate of `jacked tests run`.
  - A SIGTERM or a SIGHUP to `collect` goes on to the list command, as for the gate of `run`. `collect` waits for the list command to stop and stores nothing. The exit code is the code of the list command: 128 plus N when signal N stopped it. An interrupt (Ctrl-C) also stores nothing, and the exit code is 130 when the list command exited with 0.
  - jest and go give exit 1 and one line, because their listings name no ID for each test. For these runners, the ref of a batch is a run of the full gate with `jacked tests run --kind full`, with no parallel workers.
  - `vitest list` omits skipped tests, so a collection cannot show the removal of a skipped test. `collect` gives exit 1 and one line for vitest. For vitest, the refs of each batch are the run IDs of the two gates, from batch 1 on. `ids` refuses a collection of vitest.
  - For nextest, `collect` reads only the JSON listing (`cargo nextest list --message-format json`). The text listing and the JUnit report of a default run omit each `#[ignore]` test, and the JSON listing marks it. `collect` keeps each test that the filter of the command matches, and each ignored test. It refuses a text listing with one line that names the JSON command. `ids` refuses a nextest run ref, from batch 1 on, so the refs of a nextest batch are collections.
- `jacked tests ids --before REF --after REF --ledger PATH --batch N` checks the test IDs of one batch of a /test-diet run against the rows of the ledger. Each REF is a collection ID or a run ID. A run ref must be a run of the kind full (`jacked tests run --kind full`). When the batch passes, `ids` writes the entry of the batch into the ledger and prints one line: `batch N checked; commit the ledger before the next collect.` When `ids` writes the baseline evidence too, the line names `baseline.json`: commit the two files. When it does not pass, `ids` gives exit 1, prints one line for each problem, and writes nothing.
  - `--ledger` is the file `ledger.json` of a run folder `docs/test-diet/<name>/` of the work tree. `--batch` is the next batch number: 1 for the first batch, else the number after the last batch of the ledger.
  - A run ref must prove its tree as `seen` does. `run` made it, its verdict is `passed`, the gate did not change the tree, and the user did not stop it. Its tree must be clean, and the run must have test data. The two refs must have one command SHA-256. At its first pass, `ids` writes that SHA-256 into the ledger as `id_command_sha`, and each later batch must use it.
  - The tree of `--before` must be `base_tree` for batch 1, or the after tree of the batch before. Only the files of the run can differ (`ledger.json`, `report.html`, `baseline.json` and `proofs/<key>.patch`). So the after ref of a batch can be the before ref of the next batch.
  - The before side of batch 1 must hold each test ID of the baseline run, because a narrower selection hides a removal. A listing can omit a skipped test. For example, a module that pytest skips at import is a test of the JUnit report. It has no line in the pytest listing. When such a test is missing, use the run IDs of the two gates as the refs.
  - The rows of `--ledger` must be the rows of the ledger in the tree of `--after`. Commit the rows with the edits of the batch: an edit of a row after that commit is a problem.
  - Each earlier batch is history. The ledger in the after tree of a batch holds the rows that `ids` checked for that batch.
    - A later `ids` compares the applied rows of each earlier batch with the applied rows of that batch in the ledger of its after tree. `ledger verify` compares each batch, the last one too.
    - So a later commit cannot add, edit or remove a row of a checked batch. A row with an earlier batch number cannot explain a removal. An edit of the evidence of an old row is not a problem.
    - The check reads only git: the trees of the batch entries and the ledger in each of those trees. So it gives the same result in each clone that holds the commits of the branch.
    - `ledger verify` refuses a ledger only when it needs an object that the clone does not hold. A shallow clone can lack the trees of the batches, a proof commit, or the history of a dead target. A CI checkout with a depth of 1 is an example. Each such line names the cause and the fix: fetch the full history of the branch (`git fetch --unshallow`, or `fetch-depth: 0` in `actions/checkout`). A rebase or a squash that drops the batch commits has the same cause.
    - A shallow clone that holds each object that the ledger needs passes. For example, the clone is deep enough to hold the chain of the run. Or the ledger is a report ledger whose `base_tree` is the tree of HEAD.
    - The baseline check reads the baseline evidence of HEAD, so it is a part of git too.
    - The one change that the history allows is the restore of a cut test. The old cut row becomes a `retain` row, `applied`, of the batch of the restore, with the reason in `restore_reason`. Its test must be added in that batch.
    - The check finds an honest mistake with the rows of a batch. It does not find a ledger that someone edits on purpose, for example a batch entry that names another tree.
    - Run `ledger verify` on the branch head, after the ledger commit of the last batch. The tree of a CI merge ref also holds the changes of the base branch, so the check of HEAD refuses it.
  - `ids` refuses a run ref of a runner that it does not know. Such a run had no runner option, and its JUnit report names no runner. Record the gate with `jacked tests run --runner NAME`.
  - Only an `applied` row with a batch from 1 to N counts. A `proposed` row counts as no row, so its test must stay. A `planned` row of a later batch is not a problem.
  - A rename of a protected test needs the approval of a cut, unless the new test is the old test apart from its name. Such a row is not a `delete` or `consolidate` row, its test is `protected`, and it names a new ID in `renamed_to`.
    - `ids` reads the two bodies from the before tree and the after tree of the batch. Only the name of the test can differ. The marks of the test itself are a part of its body. For pytest, `ids` compares the function with its decorators and its arguments. For vitest, jest and Playwright, it compares the call from `test` or `it` to the end of its callback, with no title. For Go, it compares the function, and for nextest, the function with its attributes.
    - Then `ids` compares what the runs of the batch show. The new ID must have the same cases as the old ID, with the same state for each case. A mark of a class or a module, a fixture, a `describe.skip` and a runner filter each show as a case. That case is skipped or not run. A test that a run does not show has no case, and no case never matches.
    - The old ID must have a case that passed. A skipped, xfail or failed old test runs no body, so its runs show no context. Then `ids` refuses the row.
    - A test stays protected after a protected row renames it. A later row that cuts or renames the new ID needs `protected` too. Then the gates of a protected row apply to it.
    - A ref that is a collection shows no test states. For such a side, `ids` reads the newest full gate run of its tree, with the gate command of the ledger. That run must pass, and its tree must have no changes. When no such run is in the history store, `ids` refuses the row. Run the gate on that tree with `jacked tests run --kind full`, then run `ids` again.
    - When the bodies or the cases differ, `ids` refuses the row. Give the row the status `proposed` and keep the test as it is. The pull request then proposes the rename.
    - When `ids` cannot read both bodies, it refuses the row too. Examples are a file that does not parse, two tests with the new name in one file, and a Go subtest.
    - The limit: an `xfail` mark of a class over a test that passes. pytest records the test as passed, so the runs show no difference.
    - `protected` is a part of the claim of a row. So a row that gets `protected` after its `ids` is a changed row of its batch, and `ledger verify` refuses it. Do that batch again: remove its entry, commit the ledger, collect the after side, and run `ids` again. `ids` then applies the rename gate.
  - `ids` runs the rules of `ledger verify` that read only the ledger on each row that it counts and on the ledger itself. So a counted row that breaks one, for example a protected cut that is not `proposed` or an empty evidence field, fails the batch. The rows of a later batch and the `proposed` rows are checked by `ledger verify`.
  - `ids` counts exactly, in both directions. Each test that the batch removed or added needs a row of batch N. Each row explains as many tests as it claims. `ids` compares the count of each test ID. Two tests of vitest or jest can have one title, so the removal of one of them needs a row too.
  - A row explains only the removals and the additions of its own batch. So a `delete` row of batch 1 does not explain the removal of a second test with its ID in batch 2. Batch 2 needs its own row.
  - Each test that the batch removed needs a `delete` or `consolidate` row of batch N. A row of batch N that gives it a new ID in `renamed_to` explains it too.
  - Each test that the batch added needs a row of batch N.
    - It is a `renamed_to` ID of a row of batch N, or the test of a restore row. A restore row is a `retain` row of batch N with the reason of the restore in `restore_reason`.
    - Each `renamed_to` ID of a row of batch N must be in the tests after the batch. It can be an ID that was there before the batch: the counts decide. So a rename onto a test that stays, with no gain of its ID, is a problem.
    - A row cannot name its own test in `renamed_to`.
    - A rename keeps the count. When the old ID of a row that is not `consolidate` loses c tests, each of its new IDs must gain exactly c tests. The loss counts the tests that other rows of the batch give to the old ID. A swap of two IDs uses the count before the batch.
    - Two or more such rows that share one old ID split its loss. Each row claims one test at least, each of its new IDs gains its claim, and the claims add up to the loss. So two tests with one title can get two new IDs, with one row for each.
    - The new IDs of a split are its final IDs. A row of the same batch that renames one of them again is a problem, with one line on the split row.
    - The `delete` and `consolidate` rows of such an old ID take the rest of its loss, after the claims of its other rows. Each of them takes one test at least. So one test of two with one title can go, and the other can get a new ID.
    - A `consolidate` row merges: each of its new IDs gains exactly one test. A `delete` row with `renamed_to` keeps the count, as a rename does. Two or more `consolidate` rows that name one new ID share that test.
    - A restore row claims the added tests of its ID that no other row of the batch claims. It needs one at least, so the restored test must be added in batch N.
    - A merge is a cut. Two or more rows of one batch that name one new ID merge tests. Only `consolidate` rows can merge tests, so each cut rule applies to them. A row of another mark in a merge is a problem. Rows of two batches that name one new ID are no merge.
    - Two or more `delete` or `consolidate` rows of one ID are allowed, in one batch or in two. Each one takes one test at least in its own batch.
    - A split (one row, many new IDs) is allowed for each mark.
    - The rows of earlier batches are history. So a later batch can cut a test that an earlier batch renamed. It can also restore a test that an earlier batch deleted.
  - The test of a cut or of a rename of the batch must be a test before the batch. A `delete` or `consolidate` row of the batch whose test is still there, with no test of its ID removed, is a problem. A keeper that is not there after the batch is a problem. When the after ref is a run, a keeper that did not pass is a problem too.
  - A counted dead-target row gets the checks of `ledger verify` for its form. The before tree of the batch is the tree of the link check.
  - A file that the batch deleted must hold a test, because a run never deletes production code. The files of the run are not checked.
    - A file of in-source unit tests holds production code, so a batch edits it and never deletes it. A Rust file of unit tests of a lib or bin target (nextest) is in-source. So is a vitest file with `import.meta.vitest`. A pytest file is in-source when no pattern of the project's pytest config names it, for example a doctest or a test function in a module of production code.
    - `ids` reads `python_files` from the pytest config in the before tree. It searches from the gate folder up to the top, as pytest does. In each folder, the order is `pytest.toml`, `.pytest.toml`, `pytest.ini`, `.pytest.ini`, `pyproject.toml` (`[tool.pytest]` or `[tool.pytest.ini_options]`), `tox.ini` (`[pytest]`), then `setup.cfg` (`[tool:pytest]`).
    - `ids` reads an INI file with the rules of iniconfig, as pytest does. An inline comment stays in the value. A `[DEFAULT]` section is not merged into `[pytest]`.
    - With no config, the patterns are `test_*.py` and `*_test.py`. A config that pytest refuses gives these defaults too, and the line says that the file cannot be read. Examples are a name two times, and a text in TOML mode where pytest needs a list.
    - A pattern that matches a plainly production name names no test file. Examples of such names are `calc.py`, `models.py`, `__init__.py` and `conftest.py`. So `*.py`, `?*.py` and `[!t]*.py` name no test file.
    - A file is a test file only when the config of `base_tree` names it too. So a batch that widens `python_files` deletes nothing more.
    - pytest takes its config from the folder of its arguments, and a record holds no command text. So a file is a test file only when each pytest config on the path from the gate folder down to its folder names it too.
    - A pytest file that is not `.py` is a test file only when a doctest glob names it. The globs are each doctest glob that the `addopts` of the config give to pytest (`pytest --doctest-glob`). With no such glob, the glob is `test*.txt`, as in pytest. A record holds no command text, so a glob of the gate command is not known. A file that only that glob names stays.
    - A doctest glob that matches a plainly production name names no test file, as a `python_files` pattern does. So `*` and `?*` name no test file.
    - The refusal line names the file, the patterns and their config file.
    - An `__init__.py` or a `conftest.py` can go with its folder when three things are true. The folder is not in the after tree. The batch deleted a test file in that folder. Each other deleted file in that folder that holds no test has one of these two names.
  - A gate in a folder below the top names its test files from that folder (pytest, vitest, jest and Playwright). `ids` finds each such file in the tree of its ref: first in the folder of the gate, then from the top. The recorder finds the file of a go or nextest test from the top, so `ids` reads that file as it is. The test IDs stay as the runner prints them.
  - The order of a batch: commit the ledger, run `collect` (the before side), make the edits of the batch and set its rows to `applied`, commit, run `collect` again (the after side), run `ids`, and commit the ledger.
- `jacked tests covdiff --before XML --before-commit REV --after XML --after-commit REV --ledger PATH` compares the coverage of the base tree and of the final tree of a /test-diet run, and writes the coverage block into the ledger. Each XML is a Cobertura file (for example `pytest --cov --cov-report=xml:PATH`). Write each XML file, and the data file of the coverage tool, outside the work tree: an untracked file changes the tree identity. Run it after the last batch, on the final tree. Then commit the ledger.
  - The tree of `--before-commit` must be `base_tree`, and the tree of `--after-commit` must be the after tree of the last batch. Only the files of the run can differ. Else `covdiff` gives exit 1, prints one line that names a path that differs, and writes nothing.
  - `covdiff` compares only a file whose blob is the same in the two trees. A file that the branch changed is "not compared", because a line number of one body means nothing in another body. A test file of the baseline is left out: its lines are test code. A production file with an in-source test (a doctest, a test in the module, a vitest or nextest unit test) is "not compared", with the reason `in-source-test`.
  - A lost line is a line of a production file that a test ran before the batches and that no test runs after them. The last line on standard output gives the count of lost lines, of their files and of the files that are not compared.
  - Each file name of a Cobertura file resolves through each `source` of the file. A name that two sources give as two files of the tree is not compared.
  - Each side has its own root. `--before-report-root PATH` and `--after-report-root PATH` give the root folder of the work tree that wrote each file, for example on a hosted runner. With no flag, the root is the top of this work tree, or the one folder of the path of a source that gives files of the tree (another checkout of the base commit, for example). When two such folders give files, `covdiff` refuses the side and names its flag.
  - `covdiff` refuses a side that resolves no file of its tree. It gives exit 1, prints one line that names the flag of the side, and writes nothing: an empty side finds no lost line and proves nothing.
  - The reader refuses an XML file with an internal DTD subset or an entity declaration. It reads a DOCTYPE with a system ID and never loads that DTD.
  - `ledger verify` checks the fields of the coverage block. `covdiff` and `report` check its two trees against the chain.
- `jacked tests report --ledger PATH [--after RUN_ID] --out PATH` writes the HTML report of a /test-diet run to the file `--out` (or `-o`). The last line on standard output is that path. The report holds test IDs, numbers and evidence text. It holds no failure text, no failure type and no machine identity, and it loads nothing from the network.
  - `--ledger` is the file `ledger.json` of a run folder `docs/test-diet/<name>/`, or of a folder `jacked-test-diet/<name>` of the common git directory (the candidate ledger of `/test-diet report`).
  - The sections, in this order:
    - the facts: the base tree, the baseline run, the final gate and the machine label;
    - the proposed rows, with the protected rows first;
    - the rows that need a proof and have none;
    - each delete, consolidate, speed and fix row, with its evidence and proof;
    - the failing sets that return;
    - the lines of loss against the commit of the baseline;
    - the coverage block;
    - each changed file that holds no test;
    - the numbers;
    - the share of the baseline test time that the done areas cover.
  - `--after RUN_ID` is the run of the final gate. It must prove its tree as `seen` does, its tree must be clean, and it must have the gate command, the folder, the `jacked tests run --input` fingerprint and the machine of the baseline run. Its tree must be the after tree of the last batch: only the files of the run can differ. Else `report` gives exit 1 and one line. With no `--after`, the report says "no final gate: this report compares no times".
  - The numbers: the processor seconds, the sum of the test seconds, the wall time and the load of each run. The control is each test that is in both runs, in no row, and in a file that the branch did not change. The changed files that hold no test of a row are its shared changes, for example a shared fixture.
  - The noise is the widest spread of the test seconds of the repeat runs of one tree: clean, passed runs with the gate command on the machine of the baseline. With no such repeats, the report says "noise not measured".
  - A change of the touched tests is a saving only when two rules hold. Its ratio is below the ratio of the control by more than the noise. The run total (the test seconds of the run) also falls by more than the noise, so a cost that moved to a kept test is not a saving. Else the report says "not measurable", with the reason. With no noise measure, a saving is not measurable.
  - `report` refuses a ledger with a problem of its fields, and a ledger or a report value that holds a private value of this machine. The line names the field. It also refuses a coverage block whose trees are not the trees of the chain: run `covdiff` again.
  - `report` refuses an `--out` in the folder of the ledger other than its `report.html`, because the ledger, `baseline.json` and the files of `proofs/` are the tracked evidence. It also refuses an existing file that `report` did not write. It gives exit 1, prints one line, and writes nothing.
- `jacked tests load [--since YYYY-MM-DD] [--projects PATH] [--longest N]` shows where the test time of the Claude Code sessions on this machine goes, over the last 90 days unless `--since` gives the first day. It reads the session transcripts in `~/.claude/projects` (the sessions and their subagents), not the history store, so it also counts the runs that `jacked tests run` did not wrap.
  - A command counts as a test run only when a runner is the program that one of its segments starts. A command that only names a runner (`grep pytest`, a commit message, `jacked tests seen`) is not a run.
  - It prints the hours by who ran the tests (a session or a subagent) and by size (full or targeted), the full runs by length, the time outside the runner's own clock, how often two runs overlapped, and the projects with the most test time. A run is full when it ran at least half of the largest test count of its project and runner.
  - It prints numbers only. `--longest N` adds the N longest runs with their commands, and a command can hold a path.
- `jacked tests cap on|off|status [--workers N]` caps `pytest -n auto` in every Claude Code session on this machine. `on` sets `PYTEST_XDIST_AUTO_NUM_WORKERS` in the `env` of `~/.claude/settings.json`, which Claude Code passes to every shell command, so the cap reaches the runs that `jacked tests run` does not wrap. The default of `cap --workers` is half the logical cores (half the performance cores on Apple silicon); with psutil installed, `-n auto` already uses the physical cores, so on a machine with two threads per core give a lower `--workers`. `off` removes the value and touches no other `env` key. `jacked uninstall` removes the value that `cap on` wrote, and leaves a value you set yourself. It is off until you turn it on, and new sessions pick up a change.
- `jacked tests governor on|off|status` turns the suite governor on or off, or shows which. It is off until you turn it on. When it is on, a PreToolUse hook refuses a subagent's Bash or PowerShell command that runs a whole test suite, with a fixed reason that points at the tests of the change. The main session is never refused.
  - A run is a whole suite when its scope holds at least half of the test files of the repository, counted on disk for the runner's language. The scope is the folders it names, or with no target the folder it starts in (after cd, or the folder option of uv, bun or vitest), so a bare run in a small sub-package is not refused. A Git Bash path (`/c/x`) is read as `C:/x`. A list of files is never a whole suite. A path on another machine (`\\host\share`) is never read, and a count that passes 20,000 folders or 3 seconds gives up: both runs are allowed. A suite under 10 test files is never refused. A `jacked tests run --kind full` gate around a test runner is always a whole suite. `jacked tests affected -- CMD` is not a runner to the hook: it refuses a whole suite itself. A run that selects tests with a runner option (pytest -k, -m or last-failed, jest -t) is never refused, and neither is a command that only lists or describes tests (collect-only, version).
  - The hook reads a command as a shell does: heredoc bodies and quoted text are not commands, a backslash or a backtick at a line end joins the lines, and a lone `&` (PowerShell's call operator) separates commands. It reads no escapes. A command it cannot read is allowed: a miss costs one suite that the main session's gate runs anyway, and a wrong refusal blocks real work.
  - `on` writes one PreToolUse entry for Bash and one for PowerShell into `~/.claude/settings.json`. Each handler has an `if` condition for one runner word, so Claude Code starts the hook only for a command that names a test runner. Any error in the hook allows the command. `off` removes the entries, `jacked uninstall` removes them too, and `jacked install` updates the entries of an older jacked. `status` says on, off, on for one shell only, or on with old entries. Hooks load when a session starts: a running session keeps the hooks it started with.
- `jacked tests affected [--base REF] [-- CMD...]` prints the test files that the change touches, one path per line, relative to the top of the work tree. The change is the work tree against the merge base of HEAD and `affected --base REF` (default `origin/HEAD`): commits, changes that are not committed, deleted files and untracked files that git does not ignore. With no `origin/HEAD`, the base is `origin/main`, else `origin/master`; with none of them, only the changes since HEAD count, and a line on stderr says so. A line on stderr gives the counts.
  - A test file is a file that the governor counts as one: `test_*.py`, `*_test.py`, `*.test.*` and `*.spec.*` (any of js, jsx, ts, tsx, mjs, cjs, mts, cts), a script in a `__tests__` folder, and `*_test.go`. It is affected when it is a changed file, when a changed `conftest.py` is in its folder or above it, or when it imports or reads a changed file: a Python import or string of the whole dotted module name (`pkg.mod` never matches `pkg.module`), a JavaScript or TypeScript specifier that ends in the file stem, a Go file in the same folder, or the path of a changed file (or a suffix of two segments or more) in its text. It looks one level deep: a test of a module that imports a changed module is not listed.
  - `affected -- CMD` runs CMD in the top folder of the work tree with the affected paths of CMD's language as extra arguments (pytest gets the Python ones), and returns the exit code of CMD. A path that starts with `-` gets `./` before it. When no test file is affected, CMD does not run and the exit code is 0, so `jacked tests affected -- uv run python -m pytest -q` never runs the whole suite by accident.
  - It gives exit 3, says why, and does not run CMD when it cannot choose:
    - CMD names its own test paths (`pytest tests`), which would run with the affected ones: give the runner with no test paths;
    - no base branch;
    - a changed file that configures the tests of CMD's language or their dependencies (`pyproject.toml`, `setup.cfg`, a Python lock file or `requirements*.txt` for pytest; `package.json`, a JavaScript lock file or a vitest, jest or playwright config for a JavaScript runner; `go.mod` for go test), when no test file names the change. When some do, they run, and a line says that the full gate covers the configuration;
    - a test file whose name cmd.exe would read (`&`, `|`), when CMD is a `.cmd` program on Windows;
    - an affected list of half the suite or more.
  - Then run the test files of the change by name, and leave the whole suite to the main session. Without CMD, it lists the files and prints the same line.

### Where the history is

The history is in `<git common dir>/jacked-tests/runs/`. To find the common git directory, run `git rev-parse --git-common-dir`. All linked worktrees of one clone use the same history. The history is inside the git directory, so git never commits it.

Each run has two files: `<id>.tests.json.gz` and `<id>.meta.json`. The files hold test IDs, numbers, states, the class name of a failure, and the SHA-256 of the command. They hold no failure message, no test output and no command text. Each ID collection of `collect` has two files in `<git common dir>/jacked-tests/collections/`: `<id>.ids.json.gz` and `<id>.meta.json`. They hold test IDs, the tree, the folder, the runner and the SHA-256 of the list command.

To delete runs and collections, run `jacked tests prune --before YYYY-MM-DD`. To delete all of the history, delete the `jacked-tests` folder in the common git directory.

A machine has a label: `local` for a run of `run`, or the value of `record --machine`. A machine also has a private random identity in `~/.claude/jacked-tests-machine-id` (under `JACKED_HOME` when it is set). No command prints the identity. When the file holds no valid identity (for example after a power loss), jacked makes a new identity and prints one line. A run of the old identity then does not prove a tree. Two processes that repair the file at one time get one identity: the repair holds the lock file `jacked-tests-machine-id.lock` beside it. Each record in the store holds it, so the identity leaves the machine when a copy of the `.git` folder leaves. It has no meaning on another machine. One label can have two identities, for example a host and a container that open one clone. Then `history` and `profile` say so.

### Limits of seen

- The identity does not hold the environment. A variable that selects tests (for example `PYTEST_ADDOPTS="-k smoke"`, `CI=1`, or a jest or vitest selector) can make the same command run fewer tests. Then a run of fewer tests can prove the tree. Do not set such a variable for a gate whose run `seen` must prove.
- The identity does not hold ignored state that changes what the command runs. `pytest --lf` reads its last failures from the ignored `.pytest_cache`, a cache can skip work, and a second linked worktree can have its own ignored `.venv` (all linked worktrees use one history). Give such paths with `--input`, or do not use `seen` for such a gate.
- The tree identity does not hold a file that git ignores. When the gate reads such a file, give it with `run --input GLOB`. Then give the same globs with `seen --input GLOB`.
- The `--input` fingerprint holds the path, the size and the modification time in nanoseconds of each file. It does not hold the content. A glob that matches a folder adds each regular file below that folder, hidden files too. It does not follow a symbolic link. A glob that matches no regular file gives one line in `run` and in `seen`.
- The tree identity does not hold a change inside the work tree of a submodule.
- An assume-unchanged bit, `core.ignoreStat` and a skip-worktree bit do not hide an edit from the tree identity. jacked clears these bits in its own copy of the index, and never in the real index. In a sparse checkout, the skip-worktree bits stay: a tracked file that the cone leaves out stays as HEAD has it.
- With git-lfs, the clean filter can write a copy of a new large file into `.git/lfs/objects` of the clone. The copy uses disk space, and no commit uses it. To remove such copies, run `git lfs prune`.
- On Windows, an edit that keeps the size and puts back the old modification time is not seen. `git status` does not see it either.
- `run` and `seen` run the clean filters of the repository when they read the work tree, as `git status` does, so the hash is the tree of a commit. `loss` is a report, and it turns the filter drivers off.

### Limits of ids

- `ids` and `ledger verify` compare test IDs, their counts and their states, not the content of a test. An edit of a body or of a helper that weakens a test and keeps its ID and its state passes each ID check. `loss` finds some such edits (fewer assertions, a new skip). The review of the pull request is the check for the others.

### Limits of loss

- `loss` does not read a test file that only a custom `testMatch` or `include` setting adds, or a Python file that only a custom `python_files` setting of pytest adds. A removed test in such a file gives no line.

### A red gate

When the gate is red, read the failing tests. When the same tests fail on the base branch, repair the checkout or the base. Then run the gate again. A failure on the base branch never clears the branch.

### Runner settings

- pytest: give `--junitxml={junit}`. The report of pytest names a test by a class name such as `tests.api.v2.test_x`, with no file. The reader finds the file in the tree. A dot of the class name can be a folder separator or a dot in a folder name, so `tests/api.v2/test_x.py` is found too. When two files have one dotted name (`tests/api.v2/test_x.py` and `tests/api/v2/test_x.py`), the ID keeps the class name, and one line names the two files.
- vitest: give `--reporter=junit --outputFile.junit={junit}`.
- gotestsum: give `--junitfile {junit}`.
- PowerShell: quote the placeholder, for example `--junitfile '{junit}'`. Without quotes, PowerShell reads `{junit}` as a script block, and the command does not get the text `{junit}`.
- Playwright, cargo-nextest and jest write the report at the path that their configuration gives. Give that path with `run --junit GLOB`.
- jest: the reader needs four jest-junit settings. In the environment, set `JEST_JUNIT_ADD_FILE_ATTRIBUTE="true"`, `JEST_JUNIT_CLASSNAME="{classname}"`, `JEST_JUNIT_TITLE="{title}"` and `JEST_JUNIT_ANCESTOR_SEPARATOR=" > "`. In the jest-junit configuration, the same settings are `addFileAttribute: "true"`, `classNameTemplate: "{classname}"`, `titleTemplate: "{title}"` and `ancestorSeparator: " > "`. With the default templates, the test ID holds the describe titles two times.

## Codex Integration

When Codex is present (the `codex` binary is on PATH, or a `~/.codex` home exists),
`jacked install` runs a second pass that deploys jacked into Codex's native formats
alongside the Claude Code install. It is idempotent, tracked by its own manifest,
and fully reversed by `jacked uninstall`.

What ships to Codex:

| jacked artifact | Codex target | Notes |
|------|------|------|
| Skills | `~/.agents/skills/<name>/` | Full directory copy (sidecar files included), the agentskills.io format Codex discovers. |
| Commands | `~/.codex/prompts/<name>.md` AND `~/.agents/skills/<stem>/SKILL.md` | OpenAI deprecated `~/.codex/prompts` on 2026-01-22 in favor of skills, so each non-excluded command also ships as a command-derived skill; the prompts copy stays for back-compat during the deprecation window. This applies to the command files only. The ten migrated names (`dcr`, `qa`, `ux`, `qa-video`, `demo-video`, `docs-sync`, `swarm-research`, `whats-next`, `release`, `lockdown`) are skills now and ship their full content straight across, with their `$name` prompts generated from the skill. |
| Rules | managed block in `~/.codex/AGENTS.md` | The Claude-authored behaviors, adapted for Codex: `CLAUDE.md` references rewritten to `AGENTS.md`, plus a "Codex runtime adapter" section that maps Claude vocabulary to Codex equivalents (slash commands to `$skill` invocations, the Task/Agent tool to native subagents, Claude model lanes ignored, `mcp__chrome-devtools__*` names, plan mode). |
| Review agents | `~/.codex/agents/<name>.toml` | The agents that are on (see Smart Reviewers below), converted to Codex custom-agent TOML (`name`, `description`, `developer_instructions`), with no model pin so Codex picks its own. |
| chrome-devtools MCP | jacked-managed marker block in `~/.codex/config.toml` | Registers the same npx server the Claude side uses, so Codex skills referencing `mcp__chrome-devtools__*` resolve. A user's own chrome-devtools entry is never touched, and a write that would break the TOML is rolled back. |
| QA-suggest hook | `~/.codex/hooks.json` (Stop event) | The runtime-portable `qa_suggest` hook with `--runtime codex`, so the suggestion reads `$qa` (the Codex skill invocation) instead of `/qa`. Codex requires a one-time trust for this hook: run `/hooks` inside Codex to approve it (the installer prints this reminder when the entry is newly added). |

Claude-only artifacts excluded from Codex: the `chain-of-command` and `recover`
skills, and the `swarm`, `goal-maker`, `browser-reset`, and `jacked-setup`
commands (each is wired to Claude Code machinery Codex has no analog for).
Upgrades prune any previously-shipped copies of these.

Codex does not start the `cleanup` and `dc` commands or the `review-animations`,
`test-diet` and `reimagine` skills by itself. Each one sets
`disable-model-invocation: true`, so the install gives its Codex skill an
`agents/openai.yaml` with `allow_implicit_invocation: false`. To start one in
Codex, type `$cleanup`, `$dc`, `$review-animations`, `$test-diet` or `$reimagine`.

Manifest and uninstall: everything above is recorded in
`~/.codex/jacked-codex-manifest.json` (skills, prompts, agents, mcp, hooks), which
keeps the Codex install idempotent and lets `jacked uninstall` remove exactly what
jacked wrote, never a user's own entries. The Claude manifest
(`~/.claude/jacked-manifest.json`) is separate and untouched.

## Antigravity Integration

When Google Antigravity is present (`agy` binary on PATH or `~/.gemini` exists),
`jacked install` also deploys artifacts for Antigravity (skip with `--no-antigravity`):

| jacked artifact | Antigravity target | Notes |
|------|------|------|
| Skills & command skills | `~/.agents/skills/<name>/SKILL.md` | Shared canonical skills directory with Codex (Claude-only helpers excluded). |
| Custom agents | `~/.gemini/config/agents/<name>.md` | The agents that are on. Claude-specific `model:` and `tools:` frontmatter keys stripped cleanly. |
| Behavioral rules | Managed block in `~/.gemini/GEMINI.md` | `JACKED_BEHAVIORS_START..END` block with Antigravity runtime adapter (`CLAUDE.md` -> `GEMINI.md`). |
| chrome-devtools MCP | `mcpServers["chrome-devtools"]` in `~/.gemini/config/mcp_config.json` | Key-safe merge (treats empty 0-byte file as `{}`). Preserves all other servers. |
| QA-suggest hook | `"jacked-qa-suggest"` in `~/.gemini/config/hooks.json` | Flat `PostInvocation` protojson hook (`--runtime antigravity`). Preserves `"passerjack"` and all user keys. |

Account and plugin CLI: `jacked antigravity` (or alias `jacked agy`) provides
`add [--login]`, `list`, `use <id>`, `status`, and `plugins {list|enable|disable|import-claude}`.
`jacked uninstall` removes jacked's Antigravity artifacts while keeping user files,
PasserJack hooks, and any shared `~/.agents/skills` still claimed by Codex.

## Guardrails System

Language-specific coding standards enforced through templates and git hooks.

**Templates** (`~/.claude/jacked-guardrails/`):
- `base.md` — universal rules: size limits, structure, /dcr inline before commits, lint before push
- `python.md`, `node.md`, `rust.md`, `go.md` — language-specific tooling and patterns

**Per-project setup** (`jacked init` or `jacked guardrails init`):
- Auto-detects language from pyproject.toml/package.json/Cargo.toml/go.mod
- Creates `JACKED_GUARDRAILS.md` in project root (base + language template)
- Claude follows these because global CLAUDE.md says "follow JACKED_GUARDRAILS.md or DESIGN_GUARDRAILS.md if they exist"

**Git pre-push hook** (`jacked lint-hook init`):
- Installs to `.git/hooks/pre-push` (extensionless, as git requires)
- Runs language-appropriate linter before allowing push
- Detects existing hook frameworks (husky, pre-commit, lefthook) and warns

**Dashboard warnings**:
- Projects with recorded activity but no JACKED_GUARDRAILS.md show "No Guardrails" badge
- Projects without our pre-push hook show "No Lint Hook" badge
- One-click setup from dashboard creates guardrails and/or installs hooks

## Troubleshooting

| Problem | Solution |
|---------|----------|
| Hook not running your code changes | Check `~/.claude/settings.json` hook path -- may point to stale uv/pip install instead of current env |
| "jacked: command not found" | Run `uv tool update-shell` and restart terminal |
| Dangerous permission wildcards | Run `jacked permissions audit --fix` to find and prune them |
| Service will not start | Run `jacked service status`. It prints the last start failure with its reason. When a start stopped before the CLI could import, it also prints the last line and the time of the newest entry in `~/.claude/jacked-boot-failure.log`, which holds the full traceback. The statusline shows `jacked service down` while the service is not running. Correct the cause, then run `jacked service restart` |
| Upgrade left the service down | Read `~/.claude/jacked-update-failed.txt`. `jacked upgrade` is a transaction: it runs `jacked service preflight` before it replaces the old install, and it reinstalls the previous version if the new one cannot start. The file names both versions and the manual recovery commands |
| A session starts with `Open work (GitHub): the issue queue was not refreshed since <date>.` | The jacked service had no healthy refresh pass in the last 24 hours. The service is not running, it cannot find `gh`, or `gh` is not signed in. Run `jacked service status` and `gh auth status`, then read the WARNING lines of the service log: each different reason has one. The line goes after the next healthy pass (one pass every 10 minutes) |
| Is this build able to start? | Run `jacked service preflight`. Exit code 0 means the build can provision its service contract and boot its runtime. The boot check is one short probe process through the real launcher. Exit code 1 prints `[FAIL] <error type>: <reason>`. A probe failure names the failed step first, and gives the path of a private file with the probe stderr. The command starts no service and changes no supervisor. Add `--json` for one machine-readable object. Its `probe_step` field names a failed probe step |

## Load Budget

At session start, Claude Code loads only the first 200 lines or the first 25 KB of the auto memory index, `~/.claude/projects/<project>/memory/MEMORY.md`. The rest of the file does not load, and Claude Code gives the user no sign of it. Each CLAUDE.md loads in full up to 4 MiB. The Claude Code docs advise under 200 lines for each CLAUDE.md.

jacked measures these files and warns when a file is over 90% of its cap. It never edits a file. The warning shows in three places:

- At session start, after the git reality block. The load budget warning is the last block of the SessionStart output. A session with no warning gets no extra text.
- In `jacked memory status`, after the other output.
- On the dashboard, on the Memory Vault card (Settings > Features). The card shows the warning when the vault is off too.

To groom MEMORY.md, run the memory-librarian skill. To audit a CLAUDE.md, run `/audit-rules`. The caps are constants in `jacked/memory/load_budget.py`.

## Compaction

Claude Code compacts a long conversation into a summary. It compacts automatically near the context limit, and when you run `/compact`. A summary can lose the state of the work in progress. After a compaction, the project-root CLAUDE.md and the auto memory index load again from disk, but instructions that were only in the conversation do not.

To control what the summary keeps, run `/compact <instructions>`. Keep this work state each time:

| Keep | Why |
|------|-----|
| The modified files | The next step must know which files changed and which edits are not tested |
| The test commands and their last results | The next run must use the same commands and compare against the last result |
| The current task and its next step | The session must continue the same task, not start again |
| The punted items and the reason for each | Work that was put off must not disappear in the summary |

Example:

```
/compact Keep the work state: the modified files, the test commands and their last results, the current task and its next step, and each punted item with its reason.
```

For instructions that apply to every compaction, add a "Compact Instructions" section to CLAUDE.md. The jacked behavioral rules contain one line that asks for this work state at each compaction.

## Environment Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `JACKED_HOST` / `JACKED_PORT` | 127.0.0.1 / 8321 | Dashboard/service bind address |

## Quick Commands

| Command | What It Does |
|---------|-------------|
| `/dc` | Shortcut for `/dcr inline`: reviews a small change in the main loop with no agents. `/dc grill` questions you instead. Only the user starts it |
| `/pr` | Pull request workflow -- checks status, creates/updates PRs |
| `/learn` | Distills a lesson from the current session into a CLAUDE.md rule |
| `/blindspot` | Pre-build discovery pass: surfaces unknown-unknowns, teaches you to prompt well, asks must-have questions |
| `/redo` | Scraps current approach, preserves work, re-implements with hindsight |
| `/techdebt` | Scans for TODOs, oversized files, missing tests, dead code |
| `/audit-rules` | Audits CLAUDE.md for duplicates, contradictions, stale rules |

## Smart Reviewers (10 agents: 2 core, 8 optional)

`jacked install` installs the core agents, the ones that a jacked command or skill dispatches. Claude Code sends the description of each installed agent with every request, so the optional agents are off until the user turns one on:

- `jacked agents list` shows each agent and its state.
- `jacked agents enable NAME` installs one now, and later installs keep it.
- `jacked agents disable NAME` removes one, a core agent too, and later installs do not bring it back.

The toggles in the dashboard (Settings > Agents) do the same. Codex and Antigravity get the same set on the next `jacked install`. An agent that is on is rewritten by every install, like any other jacked file. An install never touches an edited copy of an agent that is off. `enable` and `disable` move an edited copy to `~/.claude/jacked-backups/agents/`. If a task needs an agent that is off, tell the user the `enable` command.

| Agent | Kind | Focus |
|-------|------|-------|
| double-check-reviewer | core (`/dcr`, `/dc`) | Security, auth, RBAC, org isolation, architecture |
| pr-workflow-checker | core (`/pr`, `/jack-it-up`) | PR status and lifecycle |
| code-simplicity-reviewer | optional | Over-engineering, unnecessary abstractions |
| defensive-error-handler | optional | Missing error handling, potential crashes |
| test-coverage-engineer | optional | Test gaps, coverage analysis |
| test-coverage-improver | optional | Adds doctests and test files |
| git-pr-workflow-manager | optional | Branch management, PR organization |
| issue-pr-coordinator | optional | Issue grouping, PR-issue linking |
| readme-maintainer | optional | README sync with code changes |
| wiki-documentation-architect | optional | GitHub Wiki maintenance |
