// The compare page: one screen at a time, today beside the proposed design,
// zoom and pan on both, pinned notes, and the answers of each screen.
// The fields are the state: pins live in pins-<id> as numbered lines, so a
// saved answer or another device's change draws the same page.
(function () {
  const SIDES = ["today", "after"];
  const MAX_ZOOM = 12;
  const PANE_MIN_PX = 160;
  const PANE_MAX_PX = 720;
  const NEEDS_PICK = ["ship", "ship-fix"];
  const PIN_RE = /^\d+ \[([a-z0-9][a-z0-9-]*)\] (\d{1,3})%,(\d{1,3})%: (.*)$/;
  const byId = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const narrow = () => window.matchMedia("(max-width: 699px)").matches;
  const form = Bridge.form;

  const ui = { screen: 0, view: "both", after: {}, sync: true, pinMode: false };
  const views = { today: { z: 1, cx: 0.5, cy: 0.5 }, after: { z: 1, cx: 0.5, cy: 0.5 } };
  const surfaces = { today: byId("surface-today"), after: byId("surface-after") };
  const imgs = { today: null, after: null };
  let pending = null;
  let popText = null;

  const screen = () => DATA.screens[ui.screen];
  const shownAfter = (s) => s.afters.find((a) => a.key === ui.after[s.id]) || s.afters[0];
  const field = (name) => form.elements.namedItem(name);
  const radios = (name) => [...form.elements].filter((f) => f.name === name && f.type === "radio");
  const picked = (name) => (radios(name).find((r) => r.checked) || { value: "" }).value;
  const visible = (side) => ui.view === "both" || ui.view === side;
  const loaded = (side) => imgs[side] && imgs[side].naturalWidth > 0;
  const sideOf = (tag) => (tag === "today" ? "today" : "after");

  // --- pins: "1 [a] 41%,18%: text", one per line -------------------------
  function readPins(s) {
    const pins = [];
    for (const line of field("pins-" + s.id).value.split("\n")) {
      const m = line.trim().match(PIN_RE);
      if (m) pins.push({ tag: m[1], x: Number(m[2]), y: Number(m[3]), text: m[4] });
    }
    return pins;
  }
  function writePins(s, pins) {
    const lines = pins.map((p, i) => `${i + 1} [${p.tag}] ${p.x}%,${p.y}%: ${p.text}`);
    return Bridge.write(field("pins-" + s.id), lines.join("\n"));
  }
  function tagWords(s, tag) {
    if (tag === "today") return UI.today;
    const after = s.afters.find((a) => a.key === tag);
    return after && s.afters.length > 1 ? UI.proposed + ", " + after.label : UI.proposed;
  }

  // --- zoom and pan, kept relative to each image ---------------------------
  function fitScale(side) {
    const img = imgs[side];
    const st = surfaces[side];
    if (!loaded(side) || !st.clientWidth) return 0;
    return Math.min(st.clientWidth / img.naturalWidth, st.clientHeight / img.naturalHeight);
  }
  function clampView(v) {
    v.z = Math.min(MAX_ZOOM, Math.max(1, v.z));
    if (v.z === 1) Object.assign(v, { cx: 0.5, cy: 0.5 });
    v.cx = Math.min(1, Math.max(0, v.cx));
    v.cy = Math.min(1, Math.max(0, v.cy));
  }
  function geom(side) {
    const img = imgs[side];
    const st = surfaces[side];
    const v = views[side];
    const s = fitScale(side) * v.z;
    return { s, w: img.naturalWidth * s, h: img.naturalHeight * s,
             left: st.clientWidth / 2 - v.cx * img.naturalWidth * s, top: st.clientHeight / 2 - v.cy * img.naturalHeight * s };
  }
  function draw(side) {
    if (!fitScale(side)) return;
    clampView(views[side]);
    const g = geom(side);
    imgs[side].style.transform = `translate(${g.left}px, ${g.top}px) scale(${g.s})`;
    for (const pin of surfaces[side].querySelectorAll(".pin")) {
      pin.style.left = g.left + (Number(pin.getAttribute("data-x")) / 100) * g.w + "px";
      pin.style.top = g.top + (Number(pin.getAttribute("data-y")) / 100) * g.h + "px";
    }
    byId("zoom-level").textContent = Math.round(views[visible("after") ? "after" : "today"].z * 100) + "%";
  }
  const drawAll = () => SIDES.forEach(draw);
  const targets = (side) => (ui.sync ? SIDES.filter(visible) : [side]);

  function zoomAt(side, factor, mx, my) {
    if (!fitScale(side)) return;
    const g = geom(side);
    const st = surfaces[side];
    const ux = (mx - g.left) / g.w;
    const uy = (my - g.top) / g.h;
    const z = Math.min(MAX_ZOOM, Math.max(1, views[side].z * factor));
    for (const other of targets(side)) {
      const scale = fitScale(other) * z;
      const box = surfaces[other];
      if (!scale) continue;
      views[other].z = z;
      views[other].cx = ux - ((mx / st.clientWidth) * box.clientWidth - box.clientWidth / 2) / (imgs[other].naturalWidth * scale);
      views[other].cy = uy - ((my / st.clientHeight) * box.clientHeight - box.clientHeight / 2) / (imgs[other].naturalHeight * scale);
      draw(other);
    }
  }
  function zoomCentre(factor) {
    const side = visible("after") ? "after" : "today";
    zoomAt(side, factor, surfaces[side].clientWidth / 2, surfaces[side].clientHeight / 2);
  }
  function fit() {
    for (const side of SIDES) Object.assign(views[side], { z: 1, cx: 0.5, cy: 0.5 });
    drawAll();
  }
  function pan(side, dx, dy) {
    for (const other of targets(side)) {
      const scale = fitScale(other) * views[other].z;
      if (!scale) continue;
      const k = surfaces[other].clientWidth / surfaces[side].clientWidth;
      views[other].cx -= (dx * k) / (imgs[other].naturalWidth * scale);
      views[other].cy -= (dy * k) / (imgs[other].naturalHeight * scale);
      draw(other);
    }
  }

  // Each pane is as tall as its picture at this width, capped in px, so the
  // page has its own height and a self-sizing frame can follow it.
  function sizePanes() {
    const want = {};
    for (const side of SIDES) {
      const st = surfaces[side];
      want[side] = loaded(side) && st.clientWidth
        ? Math.min(PANE_MAX_PX, Math.max(PANE_MIN_PX, st.clientWidth * imgs[side].naturalHeight / imgs[side].naturalWidth))
        : PANE_MIN_PX;
    }
    const both = ui.view === "both" && !narrow() ? Math.max(want.today, want.after) : 0;
    for (const side of SIDES) surfaces[side].style.height = (both || want[side]) + "px";
    drawAll();
  }

  // --- pinning ---------------------------------------------------------------
  function popField() {
    if (popText) return popText;
    // Made on first use, so it is never one of the page's saved fields.
    popText = el("textarea", "pop-text");
    popText.rows = 3;
    popText.setAttribute("aria-labelledby", "pop-where");
    popText.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        savePop();
      } else if (event.key === "Escape") closePop();
    });
    byId("pop-box").appendChild(popText);
    return popText;
  }
  function openPop(x, y, pin) {
    const s = screen();
    pending = pin;
    const pop = byId("pop");
    byId("pop-where").textContent = Bridge.fill(UI.pinWhere, { n: readPins(s).length + 1, where: tagWords(s, pin.tag) });
    pop.hidden = false;
    const widest = document.documentElement.clientWidth || 320;
    pop.style.left = Math.max(8, Math.min(x + 12, widest - 320)) + "px";
    pop.style.top = y + 12 + "px";
    const text = popField();
    text.value = "";
    text.focus();
  }
  function closePop() {
    byId("pop").hidden = true;
    pending = null;
  }
  function savePop() {
    const s = screen();
    // Every line break, U+2028 and U+2029 too, so the pin stays one line.
    const text = popField().value.replace(/[\r\n\u2028\u2029]+/g, " ").trim();
    if (pending && text) writePins(s, [...readPins(s), Object.assign({}, pending, { text })]);
    closePop();
    refresh();
  }
  function pinAt(side, event, mx, my) {
    if (!Bridge.writable() || (narrow() && !ui.pinMode) || !fitScale(side)) return;
    const g = geom(side);
    const x = Math.round(((mx - g.left) / g.w) * 100);
    const y = Math.round(((my - g.top) / g.h) * 100);
    if (x < 0 || x > 100 || y < 0 || y > 100) return;
    const tag = side === "today" ? "today" : shownAfter(screen()).key;
    openPop(event.pageX, event.pageY, { tag, x, y });
  }

  function watchSurface(side) {
    const st = surfaces[side];
    let drag = null;
    let clickTimer = null;
    st.addEventListener("wheel", (event) => {
      if (!loaded(side) || !(views[side].z > 1 || event.ctrlKey)) return;
      event.preventDefault();
      const r = st.getBoundingClientRect();
      zoomAt(side, Math.exp(-event.deltaY * 0.0015), event.clientX - r.left, event.clientY - r.top);
    }, { passive: false });
    st.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || event.target.closest(".pin")) return;
      drag = { x: event.clientX, y: event.clientY, sx: event.clientX, sy: event.clientY, moved: false, touch: event.pointerType === "touch" };
      if (!drag.touch) st.setPointerCapture(event.pointerId);
    });
    st.addEventListener("pointermove", (event) => {
      if (!drag || drag.touch) return;
      if (!drag.moved && Math.hypot(event.clientX - drag.sx, event.clientY - drag.sy) < 5) return;
      drag.moved = true;
      st.classList.add("dragging");
      pan(side, event.clientX - drag.x, event.clientY - drag.y);
      drag.x = event.clientX;
      drag.y = event.clientY;
    });
    const stop = (event) => {
      const click = drag && !drag.moved && event.type === "pointerup";
      drag = null;
      st.classList.remove("dragging");
      if (!click) return;
      const r = st.getBoundingClientRect();
      const mx = event.clientX - r.left;
      const my = event.clientY - r.top;
      clearTimeout(clickTimer);
      // Wait out a double-click before taking the click as a pin.
      clickTimer = setTimeout(() => pinAt(side, event, mx, my), 260);
    };
    st.addEventListener("pointerup", stop);
    st.addEventListener("pointercancel", stop);
    st.addEventListener("dblclick", (event) => {
      clearTimeout(clickTimer);
      const r = st.getBoundingClientRect();
      if (views[side].z > 1.01) fit();
      else zoomAt(side, 2, event.clientX - r.left, event.clientY - r.top);
    });
  }

  // --- drawing ---------------------------------------------------------------
  function setImage(side, src, alt) {
    const st = surfaces[side];
    const img = el("img");
    img.alt = alt;
    img.draggable = false;
    img.addEventListener("load", () => { sizePanes(); drawSurfacePins(); });
    img.addEventListener("error", () => { st.replaceChildren(el("p", "missing", UI.noImage)); imgs[side] = null; });
    st.replaceChildren(img);
    imgs[side] = img;
    img.src = src;
  }
  // A rebuilt group gives keyboard focus back to the button of the same id.
  function seg(box, rows, current, onPick, decorate) {
    const focused = document.activeElement;
    const had = focused && box.contains(focused) ? focused.getAttribute("data-id") : null;
    box.replaceChildren();
    for (const [id, label] of rows) {
      const button = el("button", null, label);
      button.type = "button";
      button.setAttribute("data-id", String(id));
      button.setAttribute("aria-pressed", String(id === current));
      if (decorate) decorate(button, id);
      button.addEventListener("click", () => onPick(id));
      box.appendChild(button);
      if (had === String(id)) button.focus();
    }
  }
  function drawSurfacePins() {
    const s = screen();
    const after = shownAfter(s).key;
    for (const side of SIDES) for (const old of surfaces[side].querySelectorAll(".pin")) old.remove();
    readPins(s).forEach((p, i) => {
      if (p.tag !== "today" && p.tag !== after) return;
      const mark = el("button", "pin", String(i + 1));
      mark.type = "button";
      mark.title = p.text;
      mark.setAttribute("data-x", String(p.x));
      mark.setAttribute("data-y", String(p.y));
      mark.setAttribute("aria-label", Bridge.fill(UI.showPin, { n: i + 1 }));
      mark.addEventListener("click", () => highlight(i));
      surfaces[sideOf(p.tag)].appendChild(mark);
    });
    drawAll();
  }
  function highlight(i) {
    for (const mark of document.querySelectorAll(".pin")) mark.classList.toggle("active", mark.textContent === String(i + 1));
    const box = byId("screen-" + screen().id);
    [...box.querySelectorAll(".pin-list li")].forEach((li, n) => li.classList.toggle("active", n === i));
  }
  function goToPin(i) {
    const s = screen();
    const pin = readPins(s)[i];
    if (!pin) return;
    if (pin.tag !== "today") ui.after[s.id] = pin.tag;
    if (!visible(sideOf(pin.tag))) ui.view = "both";
    for (const side of targets(sideOf(pin.tag))) {
      Object.assign(views[side], { z: Math.max(views[side].z, 2.5), cx: pin.x / 100, cy: pin.y / 100 });
    }
    showScreen(ui.screen);
    highlight(i);
  }
  function pinRow(s, p, i) {
    const row = el("li");
    const number = el("button", "n", String(i + 1));
    number.type = "button";
    number.setAttribute("aria-label", Bridge.fill(UI.showPin, { n: i + 1 }));
    number.addEventListener("click", () => goToPin(i));
    const words = el("div");
    words.append(el("div", null, p.text), el("div", "where", tagWords(s, p.tag)));
    const del = el("button", "del", UI.deleteMark);
    del.type = "button";
    del.setAttribute("aria-label", Bridge.fill(UI.deletePin, { n: i + 1 }));
    del.addEventListener("click", () => {
      if (writePins(s, readPins(s).filter((pin, n) => n !== i))) refresh();
    });
    row.append(number, words, del);
    return row;
  }
  function drawPinList(s) {
    const list = byId("screen-" + s.id).querySelector(".pin-list");
    const pins = readPins(s);
    list.replaceChildren(...pins.map((p, i) => pinRow(s, p, i)));
    if (!pins.length) list.appendChild(el("li", "empty", narrow() ? UI.noPinsPhone : UI.noPins));
  }

  // Ship it waits for a pick when there are several designs: by script, never
  // with a disabled control.
  function gate(s) {
    if (s.afters.length < 2) return;
    const box = byId("screen-" + s.id);
    const open = picked("pick-" + s.id) !== "";
    for (const radio of radios("choice-" + s.id)) {
      if (NEEDS_PICK.includes(radio.value)) radio.closest("label").setAttribute("aria-disabled", String(!open));
    }
    // The hint shows, in muted ink, for as long as Ship it waits.
    box.querySelector(".hint").hidden = open;
  }
  function drawTabs() {
    seg(byId("screens"), DATA.screens.map((s, i) => [i, s.label]), ui.screen, (i) => showScreen(i), (button, i) => {
      const dot = el("span", "dot");
      dot.setAttribute("data-choice", picked("choice-" + DATA.screens[i].id));
      button.appendChild(dot);
    });
    const done = DATA.screens.filter((s) => picked("choice-" + s.id) !== "").length;
    byId("progress").textContent = Bridge.fill(UI.progress, { done, total: DATA.screens.length });
  }
  function drawHeads(s) {
    const after = shownAfter(s);
    byId("after-hint").textContent = s.afters.length > 1 ? after.label + (after.hint ? ", " + after.hint : "") : after.hint;
    byId("afters-group").hidden = s.afters.length < 2;
    seg(byId("afters"), s.afters.map((a) => [a.key, a.label]), after.key, (key) => {
      ui.after[s.id] = key;
      showScreen(ui.screen);
    });
    byId("flags").hidden = !s.flags.length;
    byId("flag-list").replaceChildren(...s.flags.map((flag) => el("li", null, flag)));
    for (const button of byId("views").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.getAttribute("data-view") === ui.view));
    }
    byId("pane-today").hidden = !visible("today");
    byId("pane-after").hidden = !visible("after");
    byId("stage").classList.toggle("one", ui.view !== "both");
  }

  // Everything the answer fields decide; runs on start and on every input
  // this page did not send itself. It writes no field.
  function refresh() {
    for (const s of DATA.screens) gate(s);
    drawPinList(screen());
    drawSurfacePins();
    drawTabs();
  }

  // Move to a screen and keep the zoom.
  function showScreen(i) {
    ui.screen = (i + DATA.screens.length) % DATA.screens.length;
    const s = screen();
    closePop();
    for (const other of DATA.screens) byId("screen-" + other.id).hidden = other !== s;
    drawHeads(s);
    setImage("today", s.before, s.label + ", " + UI.today);
    setImage("after", shownAfter(s).src, s.label + ", " + UI.proposed);
    refresh();
  }
  function setView(view) {
    ui.view = view;
    drawHeads(screen());
    sizePanes();
  }

  function drawStatic() {
    document.title = DATA.title;
    byId("page-title").textContent = DATA.title;
    byId("intro").textContent = DATA.intro;
    byId("intro").hidden = !DATA.intro;
    for (const line of DATA.decided) byId("decided-list").appendChild(el("li", null, line));
    byId("decided").hidden = !DATA.decided.length;
    for (const s of DATA.screens) {
      const box = byId("screen-" + s.id);
      box.querySelector(".screen-title").textContent = s.label;
      box.querySelector(".screen-note").textContent = s.note;
      for (const radio of radios("pick-" + s.id)) {
        radio.closest("label").querySelector(".option-text").textContent = s.afters.find((a) => a.key === radio.value).label;
      }
      box.querySelector(".send-here").addEventListener("click", () => Bridge.submit());
    }
  }

  function toggle(button, key) {
    ui[key] = !ui[key];
    button.setAttribute("aria-pressed", String(ui[key]));
  }
  function wireControls() {
    for (const button of byId("views").querySelectorAll("button")) {
      button.addEventListener("click", () => setView(button.getAttribute("data-view")));
    }
    byId("zoom-in").addEventListener("click", () => zoomCentre(1.5));
    byId("zoom-out").addEventListener("click", () => zoomCentre(1 / 1.5));
    byId("fit").addEventListener("click", fit);
    byId("sync").addEventListener("click", () => {
      toggle(byId("sync"), "sync");
      if (ui.sync) Object.assign(views.today, views.after);
      drawAll();
    });
    byId("pin-mode").addEventListener("click", () => toggle(byId("pin-mode"), "pinMode"));
    byId("pop-cancel").addEventListener("click", closePop);
    byId("pop-save").addEventListener("click", savePop);
    // A choice that needs a pick first does nothing until there is one.
    form.addEventListener("click", (event) => {
      const label = event.target.closest("label.option");
      if (!label || label.getAttribute("aria-disabled") !== "true") return;
      event.preventDefault();
      label.closest(".question").querySelector(".hint").hidden = false;
    });
    form.addEventListener("change", (event) => {
      const target = event.target;
      if (target.type !== "radio" || !target.name.startsWith("pick-")) return;
      ui.after[target.name.slice(5)] = target.value;
      if (target.name === "pick-" + screen().id) showScreen(ui.screen);
    });
    window.addEventListener("resize", sizePanes);
    document.addEventListener("keydown", onKey);
  }

  function onKey(event) {
    const tag = event.target && event.target.tagName;
    if (tag === "TEXTAREA" || tag === "INPUT" || event.ctrlKey || event.metaKey || event.altKey) return;
    if (!byId("pop").hidden) return;
    const keys = {
      ArrowRight: () => showScreen(ui.screen + 1), ArrowLeft: () => showScreen(ui.screen - 1),
      1: () => setView("today"), 2: () => setView("after"), 0: () => setView("both"),
      "+": () => zoomCentre(1.5), "=": () => zoomCentre(1.5), "-": () => zoomCentre(1 / 1.5),
    };
    if (!Object.prototype.hasOwnProperty.call(keys, event.key)) return;
    event.preventDefault();
    keys[event.key]();
  }

  drawStatic();
  wireControls();
  SIDES.forEach(watchSurface);
  Bridge.start(() => showScreen(0), refresh);
})();
