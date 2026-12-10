// The /show-me render check: node render_check.js PAGE.html (or - for stdin).
//
// It runs every inline script of the page in a node vm context with a DOM
// stub, no require and no process, under a 5-second limit, then fires the
// load and ready listeners the script added. Exit 0: it ran. Exit 1: it
// threw or ran too long (the message is on stderr). Exit 2: bad usage.
"use strict";

const fs = require("fs");
const vm = require("vm");

const LIMIT_MS = 5000;
const FIRED = new Set(["DOMContentLoaded", "load", "passerjack:ready"]);

// Inline scripts, skipping data islands such as type="application/json".
// A script ends at "</script" then whitespace, "/" or ">", as the HTML
// tokenizer reads it, so "</script foo>" does not hide a script from the check.
function scriptsOf(html) {
  const out = [];
  for (const m of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script(?=[\s/>])[^>]*>/gi)) {
    const type = (m[1].match(/\btype\s*=\s*["']?([^"'\s>]+)/i) || [])[1];
    if (!type || /^(text|application)\/javascript$|^module$/i.test(type)) out.push(m[2]);
  }
  return out;
}

// Any property of the stub is another stub; calling or constructing one gives
// a stub; it iterates as empty and turns into 0 or "".
function makeStub(listeners) {
  const stub = () => {
    const store = Object.create(null);
    const target = function () {};
    return new Proxy(target, {
      get(t, prop) {
        if (prop in store) return store[prop];
        if (prop === Symbol.iterator) return function* () {};
        if (prop === Symbol.toPrimitive) return (hint) => (hint === "number" ? 0 : "");
        if (typeof prop === "symbol" || prop === "then") return undefined;
        if (prop === "length") return 0;
        if (prop === "addEventListener") return (type, fn) => listeners.push([String(type), fn]);
        store[prop] = stub();
        return store[prop];
      },
      set(t, prop, value) {
        store[prop] = value;
        return true;
      },
      apply() {
        return stub();
      },
      construct() {
        return stub();
      },
    });
  };
  return stub;
}

function sandbox(listeners) {
  const stub = makeStub(listeners);
  const noTimer = () => 0;
  const quiet = { log() {}, warn() {}, info() {}, debug() {}, error() {} };
  const ctx = {
    document: stub(), window: stub(), navigator: stub(), location: stub(),
    Event: stub(), CustomEvent: stub(), MouseEvent: stub(), KeyboardEvent: stub(), Image: stub(),
    fetch: () => new Promise(() => {}), matchMedia: stub(), getComputedStyle: stub(),
    requestAnimationFrame: noTimer, setTimeout: noTimer, setInterval: noTimer,
    clearTimeout: noTimer, clearInterval: noTimer, console: quiet,
  };
  return vm.createContext(ctx);
}

function check(html) {
  const listeners = [];
  const ctx = sandbox(listeners);
  const scripts = scriptsOf(html);
  scripts.forEach((code, i) => vm.runInContext(code, ctx, { filename: `page-script-${i + 1}.js`, timeout: LIMIT_MS }));
  ctx.__fire = () => {
    for (const [type, fn] of listeners) if (FIRED.has(type) && typeof fn === "function") fn({ type, detail: { saves: true } });
  };
  vm.runInContext("__fire()", ctx, { filename: "listeners.js", timeout: LIMIT_MS });
  return scripts.length;
}

function main(argv) {
  if (argv.length !== 1) {
    process.stderr.write("usage: node render_check.js PAGE.html (or - for stdin)\n");
    return 2;
  }
  const html = fs.readFileSync(argv[0] === "-" ? 0 : argv[0], "utf8");
  try {
    const count = check(html);
    process.stdout.write(`render check passed: ${count} script(s) ran\n`);
    return 0;
  } catch (err) {
    const text = err && err.code === "ERR_SCRIPT_EXECUTION_TIMEOUT"
      ? `the page script timed out after ${LIMIT_MS / 1000} seconds`
      : String((err && err.stack) || err).split("\n").slice(0, 3).join("\n");
    process.stderr.write(text + "\n");
    return 1;
  }
}

process.exitCode = main(process.argv.slice(2));
