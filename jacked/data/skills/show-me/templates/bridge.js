// The half of every /show-me page that the shapes share: the wording, the
// answer fields, where the page lives, the ready gate and Send.
//
// Every visible word of the templates is in UI. build.py reads this object
// (keep it strict JSON), lints it, fills {agent} with the agent's name and
// swaps it for DATA.ui in the built page. Text reaches the page only through
// textContent, attributes and created nodes.
const UI = /*UI*/{
  "send": "Send to {agent}",
  "sendAll": "Send all answers to {agent}",
  "sending": "Sending...",
  "sent": "Sent. {agent} has them.",
  "sentBefore": "Sent. Change anything and press Send again.",
  "changedAfterSend": "You changed an answer. Press Send again so {agent} gets it.",
  "sendFailed": "Not sent: the page could not reach {agent}. Your answers are still here, so press Send again.",
  "sendGone": "Not sent: this page lost its link to {agent}. Copy your notes, then ask {agent} to open the page again.",
  "roundClosed": "This round is closed. Tell {agent} in the terminal if something changed.",
  "noServer": "This copy of the page is not connected to {agent}. Open the link {agent} gave you, then press Send.",
  "opening": "Opening the page...",
  "notConnected": "This page could not connect to PasserJack. Reload the page to try again.",
  "notKept": "Answers are not kept on this link, so this copy is for reading only.",
  "readOnly": "This copy is for reading only. Open it on PasserJack to answer.",
  "passerjackSent": "PasserJack's bar above this page shows where your answers went.",
  "tooLarge": "This box is too long to save: {box}. Shorten it, then press Send again.",
  "decided": "Decided already",
  "else": "Anything else",
  "note": "Your note",
  "why": "Why",
  "source": "Source",
  "suggested": "Suggested",
  "sentAt": "Time sent",
  "optionGood": "Good",
  "optionChange": "Change",
  "optionUnsure": "Not sure",
  "picture": "Picture {n} of {total}",
  "openPicture": "Open picture {n} larger",
  "previous": "Previous",
  "next": "Next",
  "close": "Close",
  "zoomHint": "Click the picture to zoom in or out. The arrow keys move between pictures, and Esc closes.",
  "screens": "Screens",
  "screenLabel": "Screen",
  "viewLabel": "Show",
  "designLabel": "Design",
  "views": "What to show",
  "viewBoth": "Side by side",
  "viewToday": "Today only",
  "viewProposed": "Proposed only",
  "directions": "Proposed design to show",
  "zoomOut": "Zoom out",
  "zoomIn": "Zoom in",
  "minus": "-",
  "plus": "+",
  "fit": "Fit",
  "zoomTogether": "Zoom both together",
  "pinNote": "Pin a note",
  "keysHint": "Arrow keys change the screen. 1 shows today, 2 the proposed design, 0 both. Click a spot on a picture to pin a note.",
  "today": "Today",
  "proposed": "Proposed",
  "flagsHeading": "Made up in this picture, as {agent} found it",
  "whichOne": "Which one?",
  "choiceQuestion": "What should happen to this screen?",
  "choiceShip": "Ship it",
  "choiceShipFix": "Ship it, fix my notes",
  "choiceKeep": "Keep today's",
  "choiceUnsure": "Not sure",
  "pickFirst": "Pick one above first, then Ship it.",
  "screenNote": "Notes on this screen",
  "pinsHeading": "Pinned notes",
  "pins": "Pinned notes",
  "noPins": "None yet. Click a spot on either picture to pin a note.",
  "noPinsPhone": "None yet. Press Pin a note, then tap a spot on either picture.",
  "pinWhere": "Note {n} on {where}",
  "pinIt": "Pin it",
  "cancel": "Cancel",
  "showPin": "Show note {n}",
  "deletePin": "Delete note {n}",
  "deleteMark": "×",
  "progress": "{done} of {total} screens answered",
  "noImage": "This picture did not load."
}/*END-UI*/;

// A second Send within this many milliseconds is ignored.
const RESEND_MS = 5000;
// A PasserJack page that has not heard passerjack:ready by then says so.
const READY_MS = 10000;

const Bridge = (function () {
  const root = document.documentElement;
  const form = document.getElementById("show-me-form");
  const status = document.getElementById("send-status");
  const topNote = document.getElementById("top-note");
  const send = document.getElementById("send");
  // "local": served by serve.py. "passerjack": framed on a PasserJack board.
  const home = root.getAttribute("data-home") === "passerjack" ? "passerjack" : "local";
  // waiting: nothing may be written yet. ready: answers may change. readonly: they may not.
  let state = "waiting";
  // True while this script announces its own write, so it is not drawn again.
  let mine = false;
  // True from a Send (or a load with a stored sent-at) until the next edit.
  let sentLive = false;
  let onStart = null;
  let onChange = null;

  function fill(text, vars) {
    return String(text).replace(/\{(\w+)\}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
  }

  function show(text, tone) {
    status.textContent = text;
    status.className = tone ? "status " + tone : "status";
  }

  // The status line sits under the last Send, so a message is brought into view.
  function say(text, tone) {
    show(text, tone);
    if (text && state !== "waiting" && status.scrollIntoView) status.scrollIntoView({ block: "nearest" });
  }

  // The line at the top of the page: why it cannot be answered, or that it was sent.
  function note(text) {
    topNote.textContent = text;
    topNote.hidden = !text;
  }

  function announce(field) {
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function writable() {
    return state === "ready";
  }

  // Announce a write of this script's own, so the page saves it.
  function own(action) {
    mine = true;
    try {
      action();
    } finally {
      mine = false;
    }
  }

  // The first edit after a Send empties sent-at, so the saved answers read
  // as a draft until the person presses Send again.
  function edited(field) {
    if (!sentLive || state !== "ready" || !field || field.name === "sent-at") return;
    sentLive = false;
    const sentAt = form.elements.namedItem("sent-at");
    sentAt.value = "";
    own(() => announce(sentAt));
    note("");
    // Not say(): scrolling mid-edit moves the box being typed in, and the
    // caret pulls it back, so the line waits beside Send without a jump.
    show(UI.changedAfterSend, "");
  }

  function write(field, value) {
    if (!writable()) return false;
    field.value = value;
    own(() => announce(field));
    edited(field);
    return true;
  }

  // Check a radio from script: set it, then say so, so the change is saved.
  function choose(radio) {
    if (!writable()) return false;
    radio.checked = true;
    own(() => {
      announce(radio);
      radio.dispatchEvent(new Event("change", { bubbles: true }));
    });
    edited(radio);
    return true;
  }

  // Only a submit stamps sent-at, so an answer with no time is a draft.
  // Every checked radio is announced too, so a preselected choice the
  // person never touched is saved.
  function stamp() {
    const sentAt = form.elements.namedItem("sent-at");
    sentAt.value = new Date().toISOString();
    own(() => {
      announce(sentAt);
      for (const field of form.elements) if (field.type === "radio" && field.checked) announce(field);
    });
  }

  // Every answer field by name; a radio group with nothing checked is "".
  function fields() {
    const out = {};
    for (const field of form.elements) {
      if (!field.name || field.tagName === "BUTTON") continue;
      if (field.type !== "radio") out[field.name] = field.value;
      else if (field.checked) out[field.name] = field.value;
      else if (!(field.name in out)) out[field.name] = "";
    }
    return out;
  }

  // The latest answers serve.py put into the page, set through .value and
  // .checked only.
  function applySaved() {
    const island = document.getElementById("show-me-answers");
    if (!island) return;
    let saved = null;
    try {
      saved = JSON.parse(island.textContent);
    } catch (err) {
      return;
    }
    const values = saved && typeof saved.fields === "object" ? saved.fields : null;
    if (!values) return;
    for (const field of form.elements) {
      if (!field.name || !Object.prototype.hasOwnProperty.call(values, field.name)) continue;
      const value = String(values[field.name]);
      if (field.type === "radio") field.checked = field.value === value;
      else if (field.tagName === "TEXTAREA") field.value = value;
    }
  }

  /*LOCAL-SEND*/
  let lastSend = -Infinity;
  // The page server stops after a quiet spell; an open, visible page pings it.
  const ALIVE_MS = 4 * 60 * 1000;

  function serverToken() {
    const meta = document.querySelector('meta[name="show-me-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  }

  // Pings run in a hidden tab too, so a locked screen does not stop the server.
  function ping() {
    // A failed ping stays quiet: a Send says what to do when it matters.
    fetch("alive", { method: "GET", cache: "no-store", credentials: "same-origin" }).catch(() => {});
  }

  function keepAlive() {
    if (!serverToken()) return;
    setInterval(ping, ALIVE_MS);
    document.addEventListener("visibilitychange", ping);
  }

  // The words for a Send's reply: null is a fetch that never got one.
  function reply(res) {
    // A 403 means the session is gone (cookies cleared, browser restarted): pressing Send again never works.
    if (!res || res.status === 403) return UI.sendGone;
    return res.status === 409 ? UI.roundClosed : UI.sendFailed;
  }

  async function sendLocal() {
    const now = Date.now();
    if (now - lastSend < RESEND_MS) return;
    lastSend = now;
    stamp();
    const token = serverToken();
    if (!token) {
      lastSend = -Infinity;
      say(UI.noServer, "err");
      return;
    }
    say(UI.sending, "");
    let res = null;
    try {
      res = await fetch("send", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Show-Me-Token": token },
        body: JSON.stringify({ key: DATA.key, round: DATA.round, fields: fields() }),
      });
    } catch (err) {
      res = null;  // the server is gone: reply() says what to do
    }
    if (res && res.status === 200) {
      sentLive = true;
      say(UI.sent, "ok");
      return;
    }
    lastSend = -Infinity;
    say(reply(res), "err");
  }

  if (home === "local") keepAlive();
  /*END-LOCAL-SEND*/

  // The one submit handler. It never disables the button.
  function onSubmit(event) {
    if (!writable()) {
      event.preventDefault();
      return;
    }
    if (home !== "local") {
      stamp();
      sentLive = true;
      say(UI.passerjackSent, "");
      return;
    }
    event.preventDefault();
    if (typeof sendLocal === "function") sendLocal();
    else stamp();
  }

  // A per-screen Send presses the one submit button, inside the click.
  function submit() {
    if (writable()) form.requestSubmit(send);
  }

  // Which box a too-long answer is in, in the words the person sees.
  function boxName(name) {
    const found = name ? form.elements.namedItem(name) : null;
    const field = found && !found.tagName && found.length ? found[0] : found;
    if (!field || !field.tagName) return name;
    const label = [...document.querySelectorAll("label")].find((node) => node.getAttribute("for") === field.id);
    const words = label && label.textContent ? label.textContent : name;
    const set = field.closest("fieldset");
    const legend = set ? set.querySelector("legend") : null;
    return legend && legend.textContent ? legend.textContent + ": " + words : words;
  }

  // why: the top line of a read-only page.
  function begin(next, why) {
    if (state !== "waiting") return;
    state = next;
    root.setAttribute("data-state", next);
    show("", "");
    if (next === "ready") {
      send.disabled = false;
      sentLive = form.elements.namedItem("sent-at").value !== "";
      note(sentLive ? UI.sentBefore : "");
    } else {
      for (const area of form.querySelectorAll("textarea")) area.readOnly = true;
      note(why || UI.readOnly);
    }
    if (onStart) onStart();
  }

  // On PasserJack the board says when the saved answers are in, and whether it keeps edits.
  function awaitBoard() {
    show(UI.opening, "");
    const late = setTimeout(() => {
      if (state !== "waiting") return;
      show("", "");
      note(UI.notConnected);
    }, READY_MS);
    document.addEventListener("passerjack:ready", (event) => {
      clearTimeout(late);
      const detail = (event && event.detail) || {};
      if (detail.saves === false) begin("readonly", UI.notKept);
      else begin("ready");
    });
  }

  // draw runs once the fields hold their saved answers; redraw on every
  // input this script did not send.
  function start(draw, redraw) {
    onStart = draw;
    onChange = redraw;
    if (state !== "waiting") draw();
  }

  function applyWording() {
    for (const node of document.querySelectorAll("[data-ui]")) node.textContent = UI[node.getAttribute("data-ui")] || "";
    for (const node of document.querySelectorAll("[data-ui-label]")) {
      node.setAttribute("aria-label", UI[node.getAttribute("data-ui-label")] || "");
    }
  }

  // Before ready, a click writes nothing; read only, nothing in the form.
  document.addEventListener("click", (event) => {
    if (state === "ready") return;
    // A read-only copy still opens its pictures: only the answers are locked.
    const pic = event.target.closest && event.target.closest("button.pic");
    if (state === "readonly" && (!form.contains(event.target) || pic)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
  // Only the person's own input (a trusted event) counts as an edit; a write
  // the board brings from another device is drawn, and its sent-at is followed.
  form.addEventListener("input", (event) => {
    if (mine || state === "waiting") return;
    const target = event.target;
    if (target && target.name === "sent-at") sentLive = target.value !== "";
    else if (event.isTrusted) edited(target);
    if (onChange) onChange(target);
  });
  form.addEventListener("submit", onSubmit);
  document.addEventListener("passerjack:too-large", (event) => {
    const detail = event.detail || {};
    say(fill(UI.tooLarge, { box: boxName(String(detail.name || "")) }), "err");
  });
  applyWording();
  if (home === "local") {
    applySaved();
    begin("ready");
  } else if (window.parent === window) {
    begin("readonly");
  } else {
    awaitBoard();
  }
  return { home, form, fill, say, announce, choose, write, fields, start, submit, writable };
})();
