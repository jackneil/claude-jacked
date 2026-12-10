"""A small DOM for running a built /show-me page in node (tests/_node_page_harness.py).

The pages are plain inline scripts over static markup that build.py wrote,
so the harness parses that markup into a tree with the few DOM parts the
pages use: elements, text, attributes, the form controls and their default
actions (radio, label, submit), events with capture and bubble, a simple
selector engine and window.parent. There is no innerHTML, so a page that
used one would throw here.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests._node_page_harness import node_program, run_node

DOM_JS = r"""
const VOID = new Set(["meta", "link", "input", "br", "img", "hr", "source", "wbr"]);
const RAW = new Set(["script", "style", "textarea", "title"]);
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'", "#x27": "'" };
const decode = (s) => s.replace(/&(amp|lt|gt|quot|#39|#x27);/g, (m, name) => ENTITIES[name]);

class Event {
    constructor(type, init) {
        init = init || {};
        this.type = type; this.bubbles = !!init.bubbles; this.cancelable = !!init.cancelable;
        this.detail = init.detail === undefined ? null : init.detail;
        this.defaultPrevented = false; this._stop = false; this._stopNow = false;
        Object.assign(this, init.extra || {});
    }
    preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
    stopPropagation() { this._stop = true; }
    stopImmediatePropagation() { this._stop = true; this._stopNow = true; }
}
class CustomEvent extends Event {}
class MouseEvent extends Event {
    constructor(type, init) {
        super(type, init);
        init = init || {};
        for (const key of ["clientX", "clientY", "pageX", "pageY", "button", "pointerType", "pointerId", "ctrlKey", "deltaY", "key", "shiftKey", "metaKey", "altKey"]) {
            if (key in init) this[key] = init[key];
        }
        if (this.button === undefined) this.button = 0;
    }
}

class Listeners {
    constructor() { this._listeners = []; }
    addEventListener(type, fn, opts) {
        const capture = opts === true || !!(opts && opts.capture);
        this._listeners.push({ type, fn, capture });
    }
    removeEventListener(type, fn) { this._listeners = this._listeners.filter((l) => l.type !== type || l.fn !== fn); }
    _fire(ev, phase) {
        for (const l of [...this._listeners]) {
            if (l.type !== ev.type || ev._stopNow) continue;
            if (phase === "capture" && !l.capture) continue;
            if (phase === "bubble" && l.capture) continue;
            ev.currentTarget = this;
            try { l.fn.call(this, ev); } catch (e) { noteError(e); }
        }
    }
    dispatchEvent(ev) {
        ev.target = this;
        const path = [];
        for (let n = this.parentNode; n; n = n.parentNode) path.push(n);
        for (const n of [...path].reverse()) { if (ev._stop) break; n._fire(ev, "capture"); }
        if (!ev._stop) this._fire(ev, "target");
        if (ev.bubbles) for (const n of path) { if (ev._stop) break; n._fire(ev, "bubble"); }
        return !ev.defaultPrevented;
    }
}

class Text {
    constructor(data) { this.nodeType = 3; this.data = String(data); this.parentNode = null; }
    get textContent() { return this.data; }
    set textContent(v) { this.data = String(v); }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
}

class Element extends Listeners {
    constructor(tag) {
        super();
        this.nodeType = 1; this.tagName = tag.toUpperCase(); this.attrs = new Map();
        this.childNodes = []; this.parentNode = null; this.style = {}; this.ownerDocument = DOC;
        this._value = null; this._checked = null;
    }
    get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
    getAttribute(n) { return this.attrs.has(n) ? this.attrs.get(n) : null; }
    setAttribute(n, v) { this.attrs.set(n, String(v)); }
    removeAttribute(n) { this.attrs.delete(n); }
    hasAttribute(n) { return this.attrs.has(n); }
    get id() { return this.getAttribute("id") || ""; }
    set id(v) { this.setAttribute("id", v); }
    get className() { return this.getAttribute("class") || ""; }
    set className(v) { this.setAttribute("class", v); }
    get classList() {
        const el = this;
        const list = () => el.className.split(/\s+/).filter(Boolean);
        const put = (items) => el.setAttribute("class", items.join(" "));
        return {
            contains: (c) => list().includes(c),
            add: (...cs) => put([...new Set([...list(), ...cs])]),
            remove: (...cs) => put(list().filter((x) => !cs.includes(x))),
            toggle: (c, force) => {
                const on = force === undefined ? !list().includes(c) : !!force;
                put(on ? [...new Set([...list(), c])] : list().filter((x) => x !== c));
                return on;
            },
        };
    }
    _flag(name, v) { if (v) this.setAttribute(name, ""); else this.removeAttribute(name); }
    get hidden() { return this.hasAttribute("hidden"); }
    set hidden(v) { this._flag("hidden", v); }
    get disabled() { return this.hasAttribute("disabled"); }
    set disabled(v) { this._flag("disabled", v); }
    get readOnly() { return this.hasAttribute("readonly"); }
    set readOnly(v) { this._flag("readonly", v); }
    get name() { return this.getAttribute("name") || ""; }
    get title() { return this.getAttribute("title") || ""; }
    set title(v) { this.setAttribute("title", v); }
    get type() {
        const t = (this.getAttribute("type") || "").toLowerCase();
        if (this.tagName === "INPUT") return t || "text";
        if (this.tagName === "BUTTON") return t || "submit";
        if (this.tagName === "TEXTAREA") return "textarea";
        return t;
    }
    set type(v) { this.setAttribute("type", v); }
    get value() {
        if (this._value !== null) return this._value;
        if (this.tagName === "TEXTAREA") return this.textContent;
        return this.getAttribute("value") || (this.type === "radio" ? "on" : "");
    }
    set value(v) { this._value = String(v); }
    get checked() { return this._checked !== null ? this._checked : this.hasAttribute("checked"); }
    set checked(v) {
        v = !!v;
        if (v && this.type === "radio" && this.name) for (const other of radioGroup(this)) if (other !== this) other._checked = false;
        this._checked = v;
    }
    get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
    set textContent(v) { for (const n of this.childNodes) n.parentNode = null; this.childNodes = []; if (String(v)) this.appendChild(new Text(v)); }
    appendChild(child) {
        if (child.parentNode) child.parentNode.removeChild(child);
        child.parentNode = this; this.childNodes.push(child); return child;
    }
    removeChild(child) { this.childNodes = this.childNodes.filter((n) => n !== child); child.parentNode = null; return child; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === "string" ? new Text(n) : n); }
    replaceChildren(...nodes) { this.textContent = ""; this.append(...nodes); }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
    matches(sel) { return matches(this, sel); }
    closest(sel) { for (let n = this; n && n.nodeType === 1; n = n.parentNode) if (matches(n, sel)) return n; return null; }
    querySelectorAll(sel) { const out = []; walk(this, (n) => { if (n !== this && matches(n, sel)) out.push(n); }); return out; }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    focus() { DOC.activeElement = this; }
    blur() {}
    scrollIntoView() {}
    setPointerCapture() {}
    getBoundingClientRect() { return { left: 0, top: 0, width: this.clientWidth, height: this.clientHeight }; }
    get clientWidth() { return this._w || 0; }
    get clientHeight() { return this._h || 0; }
    get form() { return this.closest("form"); }
    get elements() {
        const list = this.querySelectorAll("input, textarea, button, select");
        list.namedItem = (name) => {
            const hits = list.filter((n) => n.name === name || n.id === name);
            return hits.length > 1 ? hits : hits[0] || null;
        };
        return list;
    }
    requestSubmit(submitter) {
        if (submitter && submitter.type !== "submit") throw new TypeError("not a submit button");
        const ev = new Event("submit", { bubbles: true, cancelable: true });
        ev.submitter = submitter || null;
        submits.push(submitter ? submitter.id : null);
        this.dispatchEvent(ev);
    }
    click() {
        if (this.disabled) return;
        const radio = this.tagName === "INPUT" && this.type === "radio";
        const before = radio ? radioGroup(this).find((r) => r.checked) || null : null;
        if (radio) this.checked = true;
        const ev = new MouseEvent("click", { bubbles: true, cancelable: true });
        this.dispatchEvent(ev);
        if (ev.defaultPrevented) {
            if (radio) { this._checked = false; if (before) before.checked = true; }
            return;
        }
        if (radio && before !== this) {
            this.dispatchEvent(new Event("input", { bubbles: true, extra: { isTrusted: true } }));
            this.dispatchEvent(new Event("change", { bubbles: true, extra: { isTrusted: true } }));
        }
        if (this.tagName === "LABEL") {
            const id = this.getAttribute("for");
            const control = id ? DOC.getElementById(id) : this.querySelector("input, textarea");
            if (control && !control.contains(ev.target)) control.click();
        }
        if (this.tagName === "BUTTON" && this.type === "submit" && this.form) this.form.requestSubmit(this);
    }
}

function walk(node, fn) { for (const child of node.childNodes) if (child.nodeType === 1) { fn(child); walk(child, fn); } }
function radioGroup(el) {
    const scope = el.closest("form") || DOC.documentElement;
    return scope.querySelectorAll("input").filter((n) => n.type === "radio" && n.name === el.name);
}

// Selectors: lists, descendant combinators, tag, #id, .class, [attr], [attr="v"], :checked, :not(x).
const SIMPLE = /^(?:([a-zA-Z][\w-]*|\*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]|(:checked)|:not\(([^)]*)\))/;
function compound(el, text) {
    let rest = text;
    while (rest) {
        const m = rest.match(SIMPLE);
        if (!m) throw new Error("selector not supported by the harness: " + text);
        rest = rest.slice(m[0].length);
        if (m[1] && m[1] !== "*" && el.tagName !== m[1].toUpperCase()) return false;
        if (m[2] && el.id !== m[2]) return false;
        if (m[3] && !el.classList.contains(m[3])) return false;
        if (m[4] && (!el.hasAttribute(m[4]) || (m[5] !== undefined && el.getAttribute(m[4]) !== m[5]))) return false;
        if (m[6] && !el.checked) return false;
        if (m[7] !== undefined && compound(el, m[7].trim())) return false;
    }
    return true;
}
function matches(el, sel) {
    return sel.split(",").some((one) => {
        const steps = one.trim().split(/\s+/);
        if (!compound(el, steps[steps.length - 1])) return false;
        let node = el.parentNode;
        for (let i = steps.length - 2; i >= 0; i--) {
            while (node && node.nodeType === 1 && !compound(node, steps[i])) node = node.parentNode;
            if (!node || node.nodeType !== 1) return false;
            node = node.parentNode;
        }
        return true;
    });
}

function parseTag(html, i) {
    let j = i + 1, quote = null;
    for (; j < html.length; j++) {
        const c = html[j];
        if (quote) { if (c === quote) quote = null; } else if (c === '"' || c === "'") quote = c; else if (c === ">") break;
    }
    const inner = html.slice(i + 1, j).replace(/\/$/, "");
    const name = inner.match(/^[a-zA-Z][\w-]*/)[0].toLowerCase();
    const attrs = [];
    for (const m of inner.slice(name.length).matchAll(/([^\s=\/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
        attrs.push([m[1].toLowerCase(), decode(m[2] ?? m[3] ?? m[4] ?? "")]);
    }
    return { name, attrs, end: j + 1 };
}
function parseInto(root, html) {
    let cur = root, i = 0;
    while (i < html.length) {
        if (html.startsWith("<!--", i)) { i = html.indexOf("-->", i) + 3; continue; }
        if (html.startsWith("<!", i)) { i = html.indexOf(">", i) + 1; continue; }
        if (html.startsWith("</", i)) {
            const end = html.indexOf(">", i);
            const name = html.slice(i + 2, end).trim().toUpperCase();
            for (let n = cur; n !== root; n = n.parentNode) if (n.tagName === name) { cur = n.parentNode; break; }
            i = end + 1;
            continue;
        }
        if (html[i] === "<" && /[a-zA-Z]/.test(html[i + 1] || "")) {
            const tag = parseTag(html, i);
            const el = new Element(tag.name);
            for (const [k, v] of tag.attrs) el.setAttribute(k, v);
            cur.appendChild(el);
            i = tag.end;
            if (VOID.has(tag.name)) continue;
            if (RAW.has(tag.name)) {
                const close = html.toLowerCase().indexOf("</" + tag.name, i);
                const text = html.slice(i, close);
                if (text) el.appendChild(new Text(tag.name === "script" || tag.name === "style" ? text : decode(text)));
                i = html.indexOf(">", close) + 1;
                continue;
            }
            cur = el;
            continue;
        }
        const next = html.indexOf("<", i + 1);
        const stop = next < 0 ? html.length : next;
        cur.appendChild(new Text(decode(html.slice(i, stop))));
        i = stop;
    }
}

class Document extends Listeners {
    constructor() { super(); this.nodeType = 9; this.parentNode = null; this.activeElement = null; }
    getElementById(id) { return this.documentElement.id === id ? this.documentElement : this.documentElement.querySelectorAll("#" + id)[0] || null; }
    querySelectorAll(sel) { const root = this.documentElement; return (matches(root, sel) ? [root] : []).concat(root.querySelectorAll(sel)); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    createElement(tag) { return new Element(tag); }
    createTextNode(text) { return new Text(text); }
    get title() { const t = this.querySelector("title"); return t ? t.textContent : ""; }
    set title(v) { const t = this.querySelector("title"); if (t) t.textContent = v; }
    contains(node) { return this.documentElement.contains(node); }
}

const DOC = new Document();
const submits = [];
const fetches = [];
const inputs = [];
let fetchStatus = 200;

function loadPage(html, opts) {
    const holder = new Element("#holder");
    parseInto(holder, html);
    DOC.documentElement = holder.children.find((n) => n.tagName === "HTML");
    DOC.documentElement.parentNode = DOC;
    const win = new Listeners();
    win.parent = opts.top ? win : {};
    win.matchMedia = () => ({ matches: !!opts.narrow });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 16);
    fetchStatus = opts.fetchStatus || 200;
    DOC.visibilityState = "visible";
    Object.assign(global, { window: win, document: DOC, Event, CustomEvent, MouseEvent, KeyboardEvent: MouseEvent });
    // fetchStatus -1: the fetch rejects, as when the server is gone.
    global.fetch = (url, init) => {
        fetches.push({ url, method: init.method, headers: init.headers, body: init.body ? JSON.parse(init.body) : null });
        if (fetchStatus === -1) return Promise.reject(new TypeError("Failed to fetch"));
        return Promise.resolve({ status: fetchStatus });
    };
    DOC.addEventListener("input", (e) => inputs.push(e.target.name || e.target.id), true);
    if (opts.before) opts.before();
    for (const script of DOC.querySelectorAll("script")) {
        const type = script.getAttribute("type");
        if (type && type !== "text/javascript" && type !== "module") continue;
        (0, eval)(script.textContent);
    }
}
const $ = (sel) => DOC.querySelector(sel);
const $$ = (sel) => DOC.querySelectorAll(sel);
const byName = (name) => DOC.documentElement.querySelectorAll("[name]").filter((n) => n.name === name);
const fire = (type, detail) => DOC.dispatchEvent(new CustomEvent(type, { detail }));
const checkedOf = (name) => (byName(name).find((r) => r.checked) || { value: "" }).value;
const labelFor = (id) => $$("label").find((l) => l.getAttribute("for") === id);
const state = () => DOC.documentElement.getAttribute("data-state");
const status = () => $("#send-status").textContent;
const topNote = () => ($("#top-note").hidden ? "" : $("#top-note").textContent);
// The person typing into a box: a trusted input event, as a browser sends.
const typeInto = (field, text) => {
    field.value = text;
    field.dispatchEvent(new Event("input", { bubbles: true, extra: { isTrusted: true } }));
};
const press = (key, target) => (target || DOC).dispatchEvent(new MouseEvent("keydown", { key, bubbles: true, cancelable: true }));
"""

_LOAD = r"""
const PAGE = __SOURCES__;
loadPage(PAGE, __OPTS__);
"""


def run_page(tmp_path: Path, html: str, snippet: str, *, top: bool = False, narrow: bool = False,
             fetch_status: int = 200, errors: tuple = (), name: str = "page.js") -> dict:
    """Run a built page in the harness, then the snippet; return its out() object."""
    opts = json.dumps({"top": top, "narrow": narrow, "fetchStatus": fetch_status})
    body = DOM_JS + _LOAD.replace("__OPTS__", opts)
    return run_node(tmp_path, node_program(body, snippet, sources=html), name, errors=errors)
