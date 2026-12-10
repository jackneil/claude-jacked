// The half of every /show-me page that the shapes share: the wording, the
// answer fields, where the page lives, and Send.
//
// Every visible word of the templates is in UI. build.py reads this object
// (keep it strict JSON), lints it, fills {agent} with the agent's name and
// swaps it for DATA.ui in the built page. Text reaches the page only through
// textContent, attributes and created nodes.
const UI = /*UI*/{
  "send": "Send to {agent}",
  "sending": "Sending...",
  "sent": "Sent. {agent} has them.",
  "sendFailed": "Not sent: the page could not reach {agent}. Your answers are still here, so press Send again.",
  "noServer": "This copy of the page is not connected to {agent}. Open the link {agent} gave you, then press Send.",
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
  "zoomHint": "Click the picture to zoom in or out. The arrow keys move between pictures, and Esc closes."
}/*END-UI*/;

// A second Send within this many milliseconds is ignored.
const RESEND_MS = 5000;

const Bridge = (function () {
  const form = document.getElementById("show-me-form");
  const status = document.getElementById("send-status");
  // "local": served by serve.py. "passerjack": framed on a PasserJack board.
  const home = document.documentElement.getAttribute("data-home") === "passerjack" ? "passerjack" : "local";

  function fill(text, vars) {
    return String(text).replace(/\{(\w+)\}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
  }

  function say(text, tone) {
    status.textContent = text;
    status.className = tone ? "status " + tone : "status";
  }

  function announce(field) {
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // Check a radio from script: set it, then say so, so the change is saved.
  function choose(radio) {
    radio.checked = true;
    announce(radio);
    radio.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // Only a submit stamps sent-at, so an answer with no time is a draft.
  // Every checked group is announced too, so a preselected choice the
  // person never touched is saved.
  function stamp() {
    const sentAt = form.elements.namedItem("sent-at");
    sentAt.value = new Date().toISOString();
    announce(sentAt);
    for (const radio of form.querySelectorAll('input[type="radio"]:checked')) announce(radio);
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

  /*LOCAL-SEND*/
  let lastSend = -Infinity;

  function serverToken() {
    const meta = document.querySelector('meta[name="show-me-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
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
    try {
      const res = await fetch("send", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Show-Me-Token": token },
        body: JSON.stringify({ key: DATA.key, round: DATA.round, fields: fields() }),
      });
      if (res.status === 200) {
        say(UI.sent, "ok");
        return;
      }
    } catch (err) {
      // The server is gone or refused: the message below says what to do.
    }
    lastSend = -Infinity;
    say(UI.sendFailed, "err");
  }
  /*END-LOCAL-SEND*/

  // The one submit handler. It never disables the button.
  function onSubmit(event) {
    if (home !== "local") {
      stamp();
      return;
    }
    event.preventDefault();
    if (typeof sendLocal === "function") sendLocal();
    else stamp();
  }

  function applyWording() {
    for (const node of document.querySelectorAll("[data-ui]")) node.textContent = UI[node.getAttribute("data-ui")] || "";
    for (const node of document.querySelectorAll("[data-ui-label]")) {
      node.setAttribute("aria-label", UI[node.getAttribute("data-ui-label")] || "");
    }
  }

  applyWording();
  form.addEventListener("submit", onSubmit);
  return { home, form, fill, say, announce, choose, fields };
})();
