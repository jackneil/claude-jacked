"""Doc-lint tripwires for the human-factors skill.

The clauses pinned here are the ones a future edit must not silently drop: the
isolation gate, the five probes, the acting-confirmation rule, the standards
boundary, and the verified tool limits (a second tab does not hide a page;
localhost needs injected latency; a non-persisted pageshow is "not tested").
The continuity sidecar must parse, install itself, and ship with the skill.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parents[2] / "jacked" / "data" / "skills" / "human-factors"
SKILL = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
WALK = (SKILL_DIR / "references" / "walkthrough.md").read_text(encoding="utf-8")
SIDECAR = SKILL_DIR / "continuity.js"


def test_frontmatter_names_the_skill_and_triggers_on_use():
    head = SKILL.split("---")[1]
    assert "name: human-factors" in head
    assert "description: Use when" in head


def test_repo_dispatch_preamble_and_engine_marker():
    assert ".claude/skills/human-factors/SKILL.md" in SKILL
    assert "<!-- ENGINE -->" in SKILL


def test_isolation_gate_is_present_and_fail_closed():
    assert "Isolate → PROVE it → only THEN drive every flow fully" in SKILL
    for clause in ("(a) **host**", "(b) **DB**", "(c)", "(d) **you started it**"):
        assert clause in SKILL
    assert "ANY doubt →" in SKILL
    assert "Never `pkill -f` a generic pattern" in SKILL


def test_product_brief_step_adapts_probes_to_the_repo():
    assert "## Step 0: Learn what the product is for" in SKILL
    assert "from the repo's own words, not from guesses" in SKILL
    assert "The config is a cache of Step 0, not a replacement for it" in SKILL
    for slot in ("## Personas", "## Critical Tasks", "## Seed Accounts", "## Recheck Window",
                 "## Vendor Handoffs", "## Copy & Intake Rules"):
        assert slot in SKILL, slot


def test_all_five_probes_have_a_section():
    for heading in (
        "### Probe A: Return-path continuity",
        "### Probe A2: First frame",
        "### Probe B: Outcome branches",
        "### Probe C: Handoffs and interruptions",
        "### Probe D: Driven cognitive walkthrough",
        "### Probe E: Decision-point copy and intake",
    ):
        assert heading in SKILL


def test_findings_require_acting_confirmation():
    assert "`confirmed_by_acting`" in SKILL
    assert "HYPOTHESIS" in SKILL
    assert "confirmed_by_acting" in WALK


def test_standards_are_method_only_boundary():
    assert "source of METHOD only" in SKILL
    assert "Never add a warning, a consent step, a disclaimer or a form field" in SKILL


def test_walks_are_formative():
    assert "Agent walks are" in SKILL and "formative" in SKILL
    assert "summative" in SKILL


def test_verified_tool_limits_are_stated():
    assert "does NOT hide the first page" in SKILL
    assert "page.route" in SKILL and "latency" in SKILL
    assert "`bfcacheExercised: false` is \"not tested\", never a pass" in SKILL


def test_green_run_procedure_fixes_are_present():
    # Each clause below came from a fresh agent following the skill and getting stuck.
    assert "Use your own browser context" in SKILL
    assert "--disable-back-forward-cache" in SKILL
    assert "window.__awayP = window.__hf.away(10000)" in SKILL
    assert "keyboard.type('ZZ')" in SKILL
    assert "Soft: click an in-app link" in SKILL
    assert "lsof -nP -a -p <pid> -iTCP -sTCP:ESTABLISHED" in SKILL
    assert "print variable NAMES only" in SKILL
    assert "host, port AND database" in SKILL
    assert "Copy the handler's real status code, body shape and the response headers" in SKILL
    assert "the offered next step cannot succeed" in SKILL
    assert "focusLostOnReturn" in SKILL and "valueLostOnReturn" in SKILL
    # Round-two feedback.
    assert "keysLostAtReturn" in SKILL
    assert "d.type() === 'beforeunload' ? await d.accept()" in SKILL
    assert "ctx.storageState" in SKILL
    assert "pg_stat_activity where client_port" in SKILL
    assert "the route registered LAST runs first" in SKILL
    assert "a region that EXISTS before the message is put in it" in SKILL
    assert "firstFrameTimeline" in SKILL and "firstFrameIndicatorsCleared" in SKILL
    assert "4. **Core value.**" in SKILL


def test_walkthrough_reference_keeps_method_and_credits():
    assert "A step is one decision the person makes, not one screen" in WALK
    assert "Do not fix as you go" in WALK
    assert "glebis" in WALK and "mastepanoski" in WALK and "MIT" in WALK
    for q in ("Will the person try to achieve the right effect?",
              "Will the person notice that the correct action is available?",
              "Will the person associate the correct action with the effect they want?",
              "will the person see that progress is being made?"):
        assert q in WALK


def test_sidecar_verdict_names_match_the_skill():
    js = SIDECAR.read_text(encoding="utf-8")
    for name in ("flashOnReturn", "contentLostOnReturn", "shiftOnReturn", "focusLostOnReturn",
                 "caretMovedOnReturn", "valueLostOnReturn", "keysLostAtReturn", "nodesReplacedOnReturn",
                 "firstFrameReplaced", "firstFrameIncomplete", "bfcacheExercised",
                 "bfcacheStateLost"):
        assert name in js, name
    for name in ("flashOnReturn", "contentLostOnReturn", "shiftOnReturn",
                 "nodesReplacedOnReturn", "firstFrameReplaced", "firstFrameMissing",
                 "bfcacheStateLost"):
        assert name in SKILL, name


def test_sidecar_never_copies_field_values():
    js = SIDECAR.read_text(encoding="utf-8")
    assert "value: val" not in js
    assert "valueHash: secret ? null" in js
    assert "current-password" in js and "one-time-code" in js


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_sidecar_parses():
    proc = subprocess.run([NODE, "--check", str(SIDECAR)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_sidecar_self_installs_once_with_a_null_report_before_any_return():
    # Minimal DOM stand-in: enough for the install path and report() with no hide.
    harness = r"""
const listeners = {};
global.window = { addEventListener(t, f) { listeners[t] = f; }, dispatchEvent() {} };
const el = { nodeType: 1, isConnected: true, innerText: 'Hello there', textContent: 'Hello there', parentElement: null,
  childElementCount: 0, getAttribute() { return null; },
  matches() { return false; }, getBoundingClientRect() { return { width: 10, height: 10 }; } };
global.getComputedStyle = () => ({ opacity: '1' });
global.document = {
  readyState: 'complete', visibilityState: 'visible',
  addEventListener() {}, dispatchEvent() {}, documentElement: {},
  querySelector() { return null; }, querySelectorAll() { return []; },
  body: { innerText: 'Hello there', textContent: 'Hello there', querySelectorAll() { return [el]; } },
};
global.performance = { now: () => 1 };
global.requestAnimationFrame = (f) => 0;
global.PerformanceObserver = class { observe() {} };
global.MutationObserver = class { observe() {} };
require(process.argv[1]);
const first = window.__hf;
delete require.cache[require.resolve(process.argv[1])];
require(process.argv[1]);
const marked = window.__hf.mark();
const r = window.__hf.report();
console.log(JSON.stringify({ marked, same: first === window.__hf, version: first.version,
  hide: r.hide, flash: r.verdicts.flashOnReturn, shift: r.verdicts.shiftOnReturn,
  remount: r.verdicts.nodesReplacedOnReturn, focus: r.verdicts.focusLostOnReturn,
  valueLost: r.verdicts.valueLostOnReturn, note: r.notes[0] || '' }));
"""
    proc = subprocess.run([NODE, "-e", harness, str(SIDECAR)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["marked"] == 1, out
    assert out["same"] is True and out["version"] == 2
    assert out["hide"] == "none"
    # No hide happened, so the return checks did not run: null, never a false "pass".
    assert out["flash"] is None and out["shift"] is None and out["remount"] is None
    assert out["focus"] is None and out["valueLost"] is None
    assert "never went hidden" in out["note"]


def test_claude_install_ships_sidecar_and_reference(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from jacked.cli import main

    monkeypatch.setenv("JACKED_HOME", str(tmp_path))
    result = CliRunner().invoke(
        main, ["install", "--no-tray", "--no-rules", "--no-codex", "--no-packs", "--force"]
    )
    assert result.exit_code == 0, result.output
    installed = tmp_path / ".claude" / "skills" / "human-factors"
    assert (installed / "SKILL.md").exists()
    assert (installed / "continuity.js").exists()
    assert (installed / "references" / "walkthrough.md").exists()
