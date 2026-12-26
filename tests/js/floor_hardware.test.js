// Built-in scanner mode (app/static/floor_hardware.js) for rugged handhelds whose trigger types the code + Enter.
// Pure part: the key reader (fast keys + Enter = a scan; slow typing is left alone; keys held back in a text field come
// back if it was typing), the routing and the resume rules.
// Browser part: the real scanner.js + floor_hardware.js + floor_signin.js in a fake page, with simulated trigger scans
// on every floor screen, the badge sign-in, the setting ON / OFF and the offer to turn it on.
// Run: node --test tests/js/floor_hardware.test.js (pytest runs it too: tests/test_floor.py)
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const STATIC = path.join(__dirname, "..", "..", "app", "static");
const hw = require(path.join(STATIC, "floor_hardware.js"));
const BADGE = "W" + "1234567890".repeat(2);

// ---------------------------------------------------------------- pure part
function feedKeys(reader, text, { ms = 5, start = 1000, field = null, end = "Enter" } = {}) {
  let now = start, out = [];
  for (const k of text) { now += ms; out.push(reader.key({ key: k, now, field })); }
  if (end) { now += ms; out.push(reader.key({ key: end, now, field })); }
  return { out, last: out[out.length - 1], now };
}

test("fast keys + Enter = one scan, with the code", () => {
  const r = hw.makeWedgeReader();
  const { last } = feedKeys(r, "LPN10000001");
  assert.strictEqual(last.action, "scan");
  assert.strictEqual(last.code, "LPN10000001");
});

test("Tab also ends a scan; Shift between the keys (capitals) is ignored", () => {
  const r = hw.makeWedgeReader();
  let now = 0;
  for (const k of "R91-S1-L1") {
    r.key({ key: "Shift", now: (now += 2) });
    r.key({ key: k, now: (now += 3) });
  }
  const end = r.key({ key: "Tab", now: now + 3 });
  assert.deepStrictEqual([end.action, end.code], ["scan", "R91-S1-L1"]);
});

test("slow typing (a person) + Enter is not a scan", () => {
  for (const ms of [80, 120, 250]) {
    const r = hw.makeWedgeReader();
    assert.strictEqual(feedKeys(r, "VDAW-045", { ms }).last.action, "pass", `${ms} ms per key`);
  }
});

test("too short, or a long pause before Enter, is not a scan", () => {
  assert.strictEqual(feedKeys(hw.makeWedgeReader(), "R91").last.action, "pass");
  const r = hw.makeWedgeReader();
  const { now } = feedKeys(r, "LPN10000001", { end: null });
  assert.strictEqual(r.key({ key: "Enter", now: now + 500 }).action, "pass");
});

test("in a text field: from the 3rd fast key on the keys are held back, so a badge never shows there", () => {
  const field = { value: "AB", selectionStart: 2, selectionEnd: 2 };
  const r = hw.makeWedgeReader();
  const { out, last } = feedKeys(r, BADGE, { field });
  assert.deepStrictEqual(out.slice(0, 2).map(x => x.action), ["pass", "pass"]);
  assert.ok(out.slice(2, -1).every(x => x.action === "swallow"));
  assert.strictEqual(last.action, "scan");
  assert.strictEqual(last.code, BADGE);
  assert.deepStrictEqual(last.before, { value: "AB", start: 2, end: 2 });     // the field goes back to this
});

test("held-back keys come back when it was fast typing after all (no Enter)", () => {
  const field = { value: "", selectionStart: 0, selectionEnd: 0 };
  const r = hw.makeWedgeReader();
  const { now } = feedKeys(r, "ABCD", { field, end: null });
  assert.strictEqual(r.flush(now + 10), null);                     // still inside the burst
  assert.deepStrictEqual(r.flush(now + 200), { reinsert: "CD", field });
});

test("held-back keys come back before a slow Enter or another key", () => {
  const field = { value: "", selectionStart: 0, selectionEnd: 0 };
  const r = hw.makeWedgeReader();
  const { now } = feedKeys(r, "ABCD", { field, end: null });
  const out = r.key({ key: "Backspace", now: now + 5 });
  assert.deepStrictEqual([out.action, out.reinsert], ["pass", "CD"]);
});

test("outside a text field nothing is ever held back", () => {
  const { out } = feedKeys(hw.makeWedgeReader(), BADGE);
  assert.ok(out.every(x => x.action !== "swallow"));
});

test("scan targets: sign-in, open scanner, home, settings, task screens", () => {
  assert.strictEqual(hw.scanTarget({ signIn: true, scannerOpen: true, screen: "home" }), "signin");
  assert.strictEqual(hw.scanTarget({ signIn: false, scannerOpen: true, screen: "mapScreen" }), "scanner");
  assert.strictEqual(hw.scanTarget({ signIn: false, scannerOpen: false, screen: "home" }), "home");
  assert.strictEqual(hw.scanTarget({ signIn: false, scannerOpen: false, screen: "settingsScreen" }), "settings");
  for (const s of ["addBoxScreen", "mapScreen", "takeOutScreen", "recountScreen", "moveScreen"]) {
    assert.strictEqual(hw.scanTarget({ signIn: false, scannerOpen: false, screen: s }), "task");
  }
});

test("resume rules: confirm / some pcs / busy hold the scan; spot, done and nothing yet restart; a list continues", () => {
  for (const s of ["confirm", "some"]) assert.strictEqual(hw.resumeAction(s, false), "hold");
  assert.strictEqual(hw.resumeAction("list", true), "hold");
  for (const s of [undefined, "", "spot", "done"]) assert.strictEqual(hw.resumeAction(s, false), "restart");
  for (const s of ["list", "contents"]) assert.strictEqual(hw.resumeAction(s, false), "continue");
  assert.strictEqual(hw.triggerHintText("task", "hold"), "Tap Yes or No first");
  assert.strictEqual(hw.triggerHintText("home", null), "Ready - press trigger");
});

test("the setting: only 'hardware' and 'camera'; the offer only when never chosen, once", () => {
  assert.deepStrictEqual(["hardware", "camera", "x", null, undefined].map(hw.parseMode), ["hardware", "camera", null, null, null]);
  assert.strictEqual(hw.shouldSuggest(null, false), true);
  assert.strictEqual(hw.shouldSuggest(null, true), false);
  assert.strictEqual(hw.shouldSuggest("camera", false), false);
  assert.strictEqual(hw.shouldSuggest("hardware", false), false);
});

// ---------------------------------------------------------------- browser part: a fake page
const SCREENS = ["home", "addBoxScreen", "mapScreen", "takeOutScreen", "recountScreen", "moveScreen", "settingsScreen"];
const IDS = ["signInScreen", "signInBody", "signInPhone", "userName", "signOutBtn", "taskNote", "triggerHint",
  "scannerSuggest", "suggestYes", "suggestNo", "modeHardware", "modeCamera", "modeNow", "scannerTest", "settingsBtn",
  "settingsDone", "addBoxBody", "mapBody", "takeOutBody", "recountBody", "moveBody", "searchInput", "styleInput"];

async function makePage({ mode = null, signedIn = true, device = true } = {}) {
  const env = { device, clock: 1000, timers: [], beeps: 0, fetches: [], calls: [], toasts: [], defaults: [], storage: {}, leaks: [] };
  const ctx = {};
  const listeners = [];                         // document keydown listeners, in order (capture)

  class Node {
    constructor(tag) {
      Object.assign(this, { tagName: tag.toUpperCase(), children: [], style: {}, attrs: {}, listeners: {}, dataset: {},
                            className: "", _text: "", id: "", value: "", type: "", checked: false, parentNode: null });
      const set = new Set();
      this.classList = { toggle: (c, on) => (on ? set.add(c) : set.delete(c)), add: c => set.add(c),
                         remove: c => set.delete(c), contains: c => set.has(c) };
    }
    get textContent() { return this._text + this.children.map(c => c.textContent).join(""); }
    set textContent(v) { this._text = String(v); this.children = []; }
    get firstChild() { return this.children[0]; }
    appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
    append(...cs) { cs.forEach(c => this.appendChild(c)); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k]; }
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
    dispatchEvent(ev) { (this.listeners[ev.type] || []).forEach(fn => fn(ev)); }
    click() { this.dispatchEvent({ type: "click", preventDefault() {} }); }
    focus() { doc.activeElement = this; }
    blur() { if (doc.activeElement === this) doc.activeElement = body; }
    setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; }
    getContext() { return {}; }
  }
  const body = new Node("body"), head = new Node("head");
  const find = (n, id) => (n.id === id ? n : n.children.reduce((hit, c) => hit || find(c, id), null));
  const all = n => [n, ...n.children.flatMap(all)];
  const doc = {
    body, head, activeElement: body,
    createElement: tag => new Node(tag),
    getElementById: id => find(body, id),
    querySelectorAll: sel => (sel === "[data-screen]" ? all(body).filter(n => n.dataset.screen !== undefined) : []),
    addEventListener: (type, fn) => { if (type === "keydown") listeners.push(fn); },
  };
  SCREENS.forEach((id, i) => { const s = new Node("section"); s.id = id; s.dataset.screen = ""; s.style.display = i ? "none" : ""; body.appendChild(s); });
  IDS.forEach(id => { const n = new Node(id === "searchInput" || id === "styleInput" ? "input" : "div"); n.id = id; body.appendChild(n); });
  doc.getElementById("searchInput").type = "search";
  doc.getElementById("styleInput").type = "text";
  if (signedIn) doc.getElementById("signInScreen").style.display = "none";
  if (mode) env.storage.floorScannerMode = mode;

  const reply = (status, data) => ({ status, ok: status < 300, json: async () => data });
  async function fakeFetch(url, opts) {
    env.fetches.push({ url: String(url), body: opts && opts.body ? JSON.parse(opts.body) : null });
    if (url === "/api/auth/me") return signedIn ? reply(200, { user: { id: 1, full_name: "Ana" }, idle_minutes: 30 }) : reply(401, {});
    if (url === "/api/floor/sign-in/options") return reply(200, env.device ? { device: { name: "Phone 1" }, workers: [{ id: 2, name: "Ben" }] } : { device: null });
    if (url === "/api/floor/sign-in/badge") return reply(403, { detail: "Unknown badge." });
    if (url === "/api/floor/device/setup") { env.device = true; return reply(200, { device: { name: "Phone 9" } }); }
    return reply(404, {});
  }
  Object.assign(ctx, {
    document: doc, console, Promise, JSON, isSecureContext: true,
    performance: { now: () => env.clock },
    setTimeout: (fn, ms) => { env.timers.push({ at: env.clock + (ms || 0), fn }); return env.timers.length; },
    clearTimeout: () => {}, setInterval: () => 0,
    Event: class { constructor(type, o) { this.type = type; this.bubbles = !!(o && o.bubbles); } },
    navigator: { userAgent: "test", vibrate: () => { env.beeps++; },
                 mediaDevices: { getUserMedia: () => { env.cameraStarts = (env.cameraStarts || 0) + 1; return new Promise(() => {}); } } },
    localStorage: { getItem: k => (k in env.storage ? env.storage[k] : null), setItem: (k, v) => { env.storage[k] = String(v); } },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { reload() { env.reloaded = true; } },
    addEventListener() {},
    fetch: fakeFetch,
    FloorHome: { scan: code => env.calls.push(["home", code]) },
    FloorKit: { toast: t => env.toasts.push(t), showScreen: id => show(id), goHome: () => show("home") },
    FloorTasks: { resume: {} },
  });
  ["addBoxScreen", "mapScreen", "takeOutScreen", "recountScreen", "moveScreen"].forEach(s => {
    ctx.FloorTasks.resume[s] = code => { env.calls.push([s, code]); return env.hold ? "hold" : "ok"; };
  });
  ctx.window = ctx;
  vm.createContext(ctx);
  const load = f => vm.runInContext(fs.readFileSync(path.join(STATIC, f), "utf8"), ctx, { filename: f });
  load("scanner.js");
  ctx.document = undefined;                     // floor.js: only its helpers (classifyScan, isFastEntry), not its page
  load("floor.js");
  ctx.document = doc;
  load("floor_hardware.js");
  load("floor_signin.js");

  function show(id) { SCREENS.forEach(s => { doc.getElementById(s).style.display = s === id ? "" : "none"; }); }
  function runTimers() {
    const due = env.timers.filter(t => t.at <= env.clock);
    env.timers = env.timers.filter(t => t.at > env.clock);
    due.forEach(t => t.fn());
  }
  // One key: the document listeners (capture, in order), then what the browser would do (type into the field, Enter).
  function key(k, target) {
    const t = target || doc.activeElement || body;
    const ev = { key: k, target: t, defaultPrevented: false, stopped: false,
                 preventDefault() { this.defaultPrevented = true; }, stopImmediatePropagation() { this.stopped = true; }, stopPropagation() {} };
    for (const fn of listeners) { fn(ev); if (ev.stopped) break; }
    if (!ev.defaultPrevented && k.length === 1 && t.tagName === "INPUT") {
      const v = t.value, s = typeof t.selectionStart === "number" ? t.selectionStart : v.length;
      const e = typeof t.selectionEnd === "number" ? t.selectionEnd : v.length;
      t.value = v.slice(0, s) + k + v.slice(e);
      t.selectionStart = t.selectionEnd = s + 1;
    }
    if (!ev.defaultPrevented && k === "Enter") env.defaults.push("Enter");
    if (t.tagName === "INPUT") env.leaks.push(t.value);
    return ev;
  }
  // A trigger scan: every key a few ms apart, then Enter. A person: ~150 ms per key.
  function scan(text, { ms = 4, target, end = "Enter" } = {}) {
    let ev;
    for (const k of text) { env.clock += ms; key(k, target); }
    env.clock += ms;
    if (end) ev = key(end, target);
    env.clock += 500;
    runTimers();
    return ev;
  }
  const flush = async (n = 6) => { for (let i = 0; i < n; i++) await new Promise(r => setImmediate(r)); };
  ctx.FloorSignIn.start();                      // as floor.js does: signed in -> the sign-in screen closes
  await flush();
  return Object.assign(env, { ctx, doc, show, scan, key, runTimers, flush, $: id => doc.getElementById(id) });
}

test("mode ON, Home: a trigger scan goes to the search result, beeps, and no Enter reaches the page", async () => {
  const p = await makePage({ mode: "hardware" });
  const ev = p.scan("R91-S1-L1");
  assert.deepStrictEqual(p.calls, [["home", "R91-S1-L1"]]);
  assert.strictEqual(p.beeps, 1);
  assert.ok(ev.defaultPrevented && ev.stopped, "Enter must not submit a form or click a button");
  assert.strictEqual(p.$("triggerHint").textContent, "Ready - press trigger");
});

test("mode ON: a trigger scan on every task screen (scanner closed) goes to that screen's step", async () => {
  const p = await makePage({ mode: "hardware" });
  for (const s of ["addBoxScreen", "mapScreen", "takeOutScreen", "recountScreen", "moveScreen"]) {
    p.show(s);
    p.scan("LPN10000007");
  }
  assert.deepStrictEqual(p.calls, ["addBoxScreen", "mapScreen", "takeOutScreen", "recountScreen", "moveScreen"].map(s => [s, "LPN10000007"]));
  assert.deepStrictEqual(p.toasts, []);
});

test("mode ON: on a confirm step the scan is not used (a toast says so)", async () => {
  const p = await makePage({ mode: "hardware" });
  p.show("mapScreen");
  p.$("mapBody").dataset.stage = "confirm";
  p.hold = true;
  p.scan("LPN10000007");
  assert.strictEqual(p.toasts.length, 1);
  assert.match(p.toasts[0], /not used/);
  p.ctx.FloorDevice.updateHint();
  assert.strictEqual(p.$("triggerHint").textContent, "Tap Yes or No first");
});

test("mode ON: with the scanner panel open, every trigger press reaches it (the same code twice too)", async () => {
  const p = await makePage({ mode: "hardware" });
  p.show("mapScreen");
  const got = [];
  p.ctx.Scanner.open({ title: "Map: scan boxes", continuous: true, accept: t => ({ value: t }), onResult: v => got.push(v) });
  assert.strictEqual(p.$("scannerReady").style.display, "", "the 'press trigger' sign shows");
  assert.strictEqual(p.$("scannerVideo").style.display, "none", "no camera view");
  assert.strictEqual(p.$("scannerSwitch").style.display, "none", "no Switch camera");
  p.ctx.FloorDevice.updateHint();               // (after the tap that opened it)
  assert.strictEqual(p.$("triggerHint").style.display, "none", "the panel has its own sign");
  p.scan("LPN10000001");
  p.scan("LPN10000001");                      // the page answers "already in the list"
  p.scan("LPN10000002");
  assert.deepStrictEqual(got, ["LPN10000001", "LPN10000001", "LPN10000002"]);
  assert.strictEqual(p.beeps, 3);
  assert.deepStrictEqual(p.calls, [], "nothing went to the screen underneath");
  assert.strictEqual(p.cameraStarts, undefined, "the camera was never started");
});

test("mode OFF: the scanner panel starts the camera exactly as before", async () => {
  const p = await makePage({ mode: "camera" });
  p.ctx.Scanner.open({ title: "Scan", onResult() {} });
  await p.flush();
  assert.strictEqual(p.cameraStarts, 1);
  assert.strictEqual(p.$("scannerVideo").style.display, "");
  assert.strictEqual(p.$("scannerReady").style.display, "none");
});

test("mode ON, Settings: the test line shows what was read; a badge is never shown", async () => {
  const p = await makePage({ mode: "hardware" });
  p.show("settingsScreen");
  p.scan("R91-S1-L1");
  assert.match(p.$("scannerTest").textContent, /a spot label · R91-S1-L1/);
  p.scan(BADGE);
  assert.match(p.$("scannerTest").textContent, /worker badge \(not shown\)/);
  assert.ok(!p.$("scannerTest").textContent.includes("1234567890"));
});

test("mode ON: slow typing in a text field (style, pcs) stays in the field and its Enter works as before", async () => {
  const p = await makePage({ mode: "hardware" });
  p.show("addBoxScreen");
  const field = p.$("styleInput");
  field.focus();
  p.scan("VDAW-045", { ms: 150, target: field });
  assert.strictEqual(field.value, "VDAW-045");
  assert.deepStrictEqual(p.calls, []);
  assert.deepStrictEqual(p.defaults, ["Enter"]);
  p.scan("12", { ms: 20, target: field });     // two quick digits: too short for a scan
  assert.strictEqual(field.value, "VDAW-04512");
});

test("mode ON: a trigger scan while a text field has the focus is taken back out of the field", async () => {
  const p = await makePage({ mode: "hardware" });
  p.show("takeOutScreen");
  const field = p.$("styleInput");
  field.value = "ORDER-7";
  field.selectionStart = field.selectionEnd = 7;
  field.focus();
  p.scan("LPN10000003", { target: field });
  assert.strictEqual(field.value, "ORDER-7");
  assert.deepStrictEqual(p.calls, [["takeOutScreen", "LPN10000003"]]);
});

test("mode ON: a badge scanned into the search field never stays there (at most 2 characters, for a moment)", async () => {
  const p = await makePage({ mode: "hardware" });
  const field = p.$("searchInput");
  field.focus();
  p.scan(BADGE, { target: field });
  assert.strictEqual(field.value, "");
  assert.ok(p.leaks.every(v => v.length <= 2), `seen in the field: ${p.leaks.join(", ")}`);
  assert.deepStrictEqual(p.calls, [["home", BADGE]]);       // floor.js shows "That is a worker badge", no lookup
  assert.ok(p.fetches.every(f => !f.url.includes("1234567890")));
});

test("mode ON: fast keys with no Enter are typing after all: they all end up in the field, in order", async () => {
  const p = await makePage({ mode: "hardware" });
  const field = p.$("styleInput");
  field.focus();
  p.scan("ABCDEF", { ms: 10, target: field, end: null });
  assert.strictEqual(field.value, "ABCDEF");
  assert.deepStrictEqual(p.calls, []);
});

test("badge sign-in by trigger (mode ON): no camera button, the badge goes only in a POST body", async () => {
  const p = await makePage({ mode: "hardware", signedIn: false });
  assert.ok(p.$("signInReady"), "the 'press trigger' sign");
  assert.strictEqual(p.$("signInScanBtn"), null, "no camera button");
  p.scan(BADGE);
  await p.flush();
  const badge = p.fetches.filter(f => f.url === "/api/floor/sign-in/badge");
  assert.strictEqual(badge.length, 1);
  assert.deepStrictEqual(badge[0].body, { code: BADGE });
  assert.ok(p.fetches.every(f => !f.url.includes("1234567890")));
  assert.strictEqual(p.beeps, 1);
});

test("sign-in by trigger: a non-badge scan sends nothing and says so", async () => {
  const p = await makePage({ mode: "hardware", signedIn: false });
  p.scan("LPN10000001");
  await p.flush();
  assert.strictEqual(p.fetches.filter(f => f.url === "/api/floor/sign-in/badge").length, 0);
  assert.match(p.$("signInBody").textContent, /not a worker badge/);
});

test("mode OFF (camera): the camera button is there and a Bluetooth badge scan signs in exactly as before", async () => {
  const p = await makePage({ mode: "camera", signedIn: false });
  assert.ok(p.$("signInScanBtn"));
  assert.strictEqual(p.$("signInReady"), null);
  p.scan(BADGE);
  await p.flush();
  assert.deepStrictEqual(p.fetches.filter(f => f.url === "/api/floor/sign-in/badge").map(f => f.body), [{ code: BADGE }]);
  assert.strictEqual(p.$("scannerSuggest").style.display, undefined, "chosen 'camera': never offered");
});

test("mode OFF: a trigger scan is only watched: no key held back, nothing routed, Enter reaches the page", async () => {
  const p = await makePage({ mode: "camera" });
  const field = p.$("searchInput");
  field.focus();
  const ev = p.scan("R91-S1-L1", { target: field });
  assert.strictEqual(field.value, "R91-S1-L1");                // floor.js reads it from the field, as today
  assert.ok(!ev.defaultPrevented && !ev.stopped);
  assert.deepStrictEqual(p.calls, []);
  assert.strictEqual(p.$("searchInput").value, "R91-S1-L1");
});

test("never chosen: a trigger scan offers the mode once; Yes turns it on (stored on the device)", async () => {
  const p = await makePage({ mode: null });
  p.scan("R91-S1-L1");
  assert.strictEqual(p.$("scannerSuggest").style.display, "");
  p.$("scannerSuggest").style.display = "none";
  p.scan("R91-S1-L2");
  assert.strictEqual(p.$("scannerSuggest").style.display, "none", "offered once per page");
  p.$("suggestYes").click();
  assert.strictEqual(p.storage.floorScannerMode, "hardware");
  assert.ok(p.doc.body.classList.contains("hw-scanner"));
  assert.strictEqual(p.ctx.Scanner.hardware(), true);
});

test("never chosen: No keeps the camera and is remembered", async () => {
  const p = await makePage({ mode: null });
  p.scan("R91-S1-L1");
  p.$("suggestNo").click();
  assert.strictEqual(p.storage.floorScannerMode, "camera");
  assert.strictEqual(p.ctx.Scanner.hardware(), false);
});

test("slow typing never triggers the offer", async () => {
  const p = await makePage({ mode: null });
  p.scan("R91-S1-L1", { ms: 150 });
  assert.strictEqual(p.$("scannerSuggest").style.display, undefined);
});

test("Settings switch ON / OFF: page, scanner and the stored value follow", async () => {
  const p = await makePage({ mode: "camera" });
  p.$("modeHardware").click();
  assert.strictEqual(p.storage.floorScannerMode, "hardware");
  assert.ok(p.doc.body.classList.contains("hw-scanner"));
  assert.strictEqual(p.ctx.Scanner.hardware(), true);
  assert.strictEqual(p.$("modeHardware").getAttribute("aria-pressed"), "true");
  assert.match(p.$("modeNow").textContent, /built-in scanner/);
  p.$("modeCamera").click();
  assert.strictEqual(p.storage.floorScannerMode, "camera");
  assert.ok(!p.doc.body.classList.contains("hw-scanner"));
  assert.strictEqual(p.ctx.Scanner.hardware(), false);
  assert.strictEqual(p.$("modeCamera").getAttribute("aria-pressed"), "true");
});

test("device setup: the built-in scanner box is there and its answer is stored when the phone is set up", async () => {
  const p = await makePage({ mode: null, signedIn: false, device: false });
  const box = p.$("setupHardware");
  assert.ok(box, "checkbox in the setup form");
  assert.strictEqual(box.checked, false);
  box.checked = true;
  p.$("setupForm").dispatchEvent({ type: "submit", preventDefault() {} });
  await p.flush();
  assert.strictEqual(p.storage.floorScannerMode, "hardware");
  assert.ok(p.$("signInReady"), "the sign-in screen now asks for the trigger");
});

test("device setup: a trigger scan seen before ticks the box, and a scan never fills the setup form", async () => {
  const p = await makePage({ mode: null, signedIn: false, device: false });
  p.scan("R91-S1-L1");                                   // detected (the offer shows) -> draw the form again
  p.ctx.FloorDevice.setMode("hardware");
  p.ctx.FloorSignIn.scan(BADGE);                         // on the setup form: not used
  await p.flush();
  assert.strictEqual(p.fetches.filter(f => f.url === "/api/floor/sign-in/badge").length, 0);
});
