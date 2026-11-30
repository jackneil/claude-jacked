"""update_bootstrap.html under node with a tiny fake DOM, fed real page mirrors.

The tray opens this local page and stops the service a second later. While
no server answers, the page draws the phases from the page mirror that
jacked.service.update_status_files writes. Python cannot see the page's
side of that contract, so these tests run the page's script against the real
mirror text. One node run covers every scenario. Skipped when node is not
on PATH.
"""

import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

import jacked
from jacked.service.update_status_files import page_mirror_text

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

PAGE = Path(jacked.__file__).resolve().parent / "data" / "web" / "update_bootstrap.html"
BASE = "http://127.0.0.1:8321"

HARNESS = r"""
const vm = require("vm");
const fs = require("fs");
const [scriptPath, scenariosPath] = process.argv.slice(2);
const template = fs.readFileSync(scriptPath, "utf8");
const scenarios = JSON.parse(fs.readFileSync(scenariosPath, "utf8"));

function makeNode(tag) {
  const node = {
    tag, children: [], className: "", style: {}, _text: "", attrs: {}, parent: null,
    appendChild(child) {
      child.parent = node; node.children.push(child);
      if (node.onAppend) node.onAppend(child);
      return child;
    },
    removeChild(child) { node.children.splice(node.children.indexOf(child), 1); },
    remove() { if (node.parent) node.parent.removeChild(node); },
    get firstChild() { return node.children[0] || null; },
    set textContent(v) { node._text = String(v); node.children = []; },
    get textContent() { return node._text + node.children.map(c => c.textContent).join(""); },
    setAttribute(k, v) { node.attrs[k] = String(v); },
    getAttribute(k) { return k in node.attrs ? node.attrs[k] : null; },
    addEventListener() {},
  };
  return node;
}

async function run(sc) {
  const ids = {};
  const head = makeNode("head");
  const listeners = {};
  let mirrorText = null;
  let up = false;
  const context = {
    document: {
      head,
      getElementById: id => ids[id] || (ids[id] = makeNode("div")),
      createElement: tag => makeNode(tag),
      createTextNode: text => { const n = makeNode("#text"); n._text = String(text); return n; },
    },
    fetch: async () => { if (!up) throw new Error("connection refused"); return {}; },
    setInterval: () => 1,
    clearInterval: () => {},
    addEventListener: (type, fn) => { listeners[type] = fn; },
    console, Date, Promise, Number, JSON, Array, Boolean, String, Math, Object,
  };
  context.window = context;
  // A loaded mirror script runs in the page and then fires its onload.
  head.onAppend = tag => {
    if (tag.tag === "script" && mirrorText !== null) {
      vm.runInContext(mirrorText, context);
      if (tag.onload) tag.onload();
    }
  };
  // The tray's substitution: every occurrence, like Python's str.replace.
  let script = template.split("__JACKED_PORT__").join("8321");
  if (sc.opened_at !== null) script = script.split("__JACKED_OPENED_AT__").join(String(sc.opened_at));
  vm.createContext(context);
  vm.runInContext(script, context);
  // The page creates no element; the fake makes each on first ask, so read
  // through the same door the page uses.
  const el = id => context.document.getElementById(id);
  const snaps = [];
  for (const step of sc.steps) {
    if (step.do === "ping") { up = step.up; await context.ping(); }
    else if (step.do === "mirror") { mirrorText = step.text; context.loadMirror(); }
    else if (step.do === "message") {
      listeners.message({origin: "http://127.0.0.1:8321", data: {jackedUpdateOverall: step.overall}});
    } else if (step.do === "wait") {
      await new Promise(resolve => setTimeout(resolve, step.ms));
    } else if (step.do === "mark") {
      if (el("failed").children[0]) el("failed").children[0].marked = true;
    } else if (step.do === "snap") {
      snaps.push({
        heading: el("heading").textContent,
        headingShown: el("heading").style.display !== "none",
        status: el("status").textContent,
        statusClass: el("status").className,
        localShown: el("local").style.display === "block",
        failedShown: el("failed").style.display === "block",
        successShown: el("success").style.display === "block",
        failed: el("failed").textContent,
        firstFailedNodeKept: Boolean(el("failed").children[0] && el("failed").children[0].marked),
        phases: el("local-phases").children.map(li => li.className.replace("phase ", "") + "|" + li.textContent),
        iframeShown: el("progress").style.display === "block",
        directLink: el("direct-link").href,
      });
    }
  }
  return snaps;
}

(async () => {
  const out = {};
  for (const [name, sc] of Object.entries(scenarios)) out[name] = await run(sc);
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def _phase(name, status):
    now = datetime.now(timezone.utc).isoformat()
    return {"name": name, "status": status, "started_at": now,
            "finished_at": None if status == "in_progress" else now}


def _record(overall, *phases, **extra):
    return {"started_at": datetime.now(timezone.utc).isoformat(),
            "from_version": "0.112.1", "to_version": "0.112.2", "method": "uv",
            "overall": overall, "phases": list(phases), "error": None,
            "recovery": None, "log_path": "C:/somewhere/jacked-update.log", **extra}


def _written_ms(text):
    payload = json.loads(text[text.index("(") + 1 : text.rindex(")")])
    return int(datetime.fromisoformat(payload["written_at"]).timestamp() * 1000)


FAILED = dict(error="the new build failed its service preflight",
              recovery="jacked service preflight")


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    healthy = page_mirror_text(_record(
        "in_progress", _phase("waiting_for_parent", "ok"),
        _phase("installing_package", "in_progress")))
    rolling = page_mirror_text(_record(
        "failed", _phase("waiting_for_parent", "ok"), _phase("preflight", "failed"),
        _phase("rolling_back", "in_progress"), **FAILED))
    failed = page_mirror_text(_record(
        "failed", _phase("waiting_for_parent", "ok"), _phase("preflight", "failed"),
        _phase("rolling_back", "failed"), **FAILED))
    # The tray's close of a dead update fails the record without ending the
    # phase that was running.
    abandoned = page_mirror_text(_record(
        "failed", _phase("waiting_for_parent", "ok"), _phase("migrating_settings", "in_progress"),
        error="the update stopped", recovery="jacked install --force"))
    down = {"do": "ping", "up": False}
    snap = {"do": "snap"}
    scenarios = {
        # A tray from before __JACKED_OPENED_AT__ substitutes only the port.
        "old_tray": {"opened_at": None, "steps": [down, snap]},
        "stale": {"opened_at": _written_ms(healthy) + 10_000,
                  "steps": [down, {"do": "mirror", "text": healthy}, snap]},
        "healthy": {"opened_at": _written_ms(healthy) - 1_000,
                    "steps": [down, {"do": "mirror", "text": healthy}, snap]},
        "rolling": {"opened_at": _written_ms(rolling) - 1_000,
                    "steps": [down, {"do": "mirror", "text": rolling},
                              {"do": "wait", "ms": 1100}, down, snap]},
        "failed": {"opened_at": _written_ms(failed) - 1_000,
                   "steps": [down, {"do": "mirror", "text": failed}, snap, {"do": "mark"},
                             {"do": "mirror", "text": failed}, down, snap]},
        "abandoned": {"opened_at": _written_ms(abandoned) - 1_000,
                      "steps": [down, {"do": "mirror", "text": abandoned}, snap]},
        "handoff": {"opened_at": _written_ms(healthy) - 1_000,
                    "steps": [down, {"do": "mirror", "text": healthy},
                              {"do": "ping", "up": True}, snap,
                              {"do": "message", "overall": "in_progress"}, snap,
                              {"do": "message", "overall": "succeeded"}, snap, down, snap]},
    }
    html = PAGE.read_text(encoding="utf-8")
    # The page's one inline script, cut out by position (a regex here reads
    # as an HTML filter to CodeQL, and this is no filter: it is our own page).
    start = html.index("<script>") + len("<script>")
    script = html[start : html.index("</script>", start)]
    work = tmp_path_factory.mktemp("bootstrap")
    (work / "page.js").write_text(script, encoding="utf-8")
    (work / "scenarios.json").write_text(json.dumps(scenarios), encoding="utf-8")
    (work / "harness.js").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(work / "harness.js"), str(work / "page.js"), str(work / "scenarios.json")],
        # UTF-8 for the ellipsis on Windows; the timeout is a hang guard only
        # (a cold node start on a loaded Windows runner once took over 30 s).
        capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_a_page_written_by_an_older_tray_still_runs(runs):
    """An older tray with this build on disk leaves __JACKED_OPENED_AT__ in
    the page. A bare leftover name stopped the whole script: no ping, no
    links, no handoff, worse than the page before the mirror."""
    (snap,) = runs["old_tray"]
    assert snap["directLink"] == BASE + "/update.html"
    assert snap["status"].startswith("The service is restarting")


def test_a_mirror_written_before_the_click_is_ignored(runs):
    """The mirror outlives its update; an earlier update's record must not
    be drawn as this one."""
    (snap,) = runs["stale"]
    assert snap["localShown"] is False


def test_a_running_update_draws_its_phases_without_the_rollback_row(runs):
    (snap,) = runs["healthy"]
    assert snap["localShown"] and not snap["iframeShown"]
    assert "update live" in snap["status"]
    states = [row.split("|")[0] for row in snap["phases"]]
    assert states[:2] == ["ok", "in_progress"]
    assert not any("Rolling back" in row for row in snap["phases"])


def test_a_rollback_in_progress_holds_back_the_recovery_command(runs):
    """While the rollback reinstalls the old version, a jacked command runs
    from the tool folder that uv is replacing: no Recovery yet."""
    (snap,) = runs["rolling"]
    assert snap["heading"] == "Jacked update failed"
    assert "Rolling back" in snap["status"] and "failed" in snap["statusClass"]
    assert snap["failedShown"] and "Recovery" not in snap["failed"]
    (row,) = [row for row in snap["phases"] if row.startswith("in_progress|Rolling back")]
    # The update has failed, but the rollback still runs: its clock must tick,
    # not stop at the last write (it sat at 0s in a browser run).
    assert int(re.search(r"(\d+)s$", row).group(1)) >= 1


def test_a_failed_update_shows_its_recovery_and_keeps_a_selection(runs):
    """The failed note is the one place the recovery command shows while no
    server answers; rebuilding it every second dropped any selection in it."""
    first, again = runs["failed"]
    assert "Error: the new build failed its service preflight" in first["failed"]
    assert "Recovery: jacked service preflight" in first["failed"]
    assert "not running" in first["status"]
    assert again["firstFailedNodeKept"], "an unchanged mirror rebuilt the failed note"


def test_a_phase_abandoned_by_the_tray_does_not_hide_the_recovery(runs):
    """Only a rollback runs after a failure. Reading any open phase as running
    told the user to wait for good and hid the one recovery command."""
    (snap,) = runs["abandoned"]
    assert "Recovery: jacked install --force" in snap["failed"]
    assert "not running" in snap["status"]


def test_the_live_page_takes_over_only_once_it_reports(runs):
    """An answering port alone may be a different program or a browser error
    page; the local panel gives way only when the restarted /update.html
    reports in. The success note belongs to that live page: it must not sit
    beside the local panel once the service goes away again."""
    answered, reported, succeeded, died = runs["handoff"]
    assert answered["localShown"] and not answered["iframeShown"]
    assert reported["iframeShown"] and not reported["localShown"]
    assert not reported["headingShown"]
    assert succeeded["successShown"]
    assert died["localShown"] and not died["successShown"]
