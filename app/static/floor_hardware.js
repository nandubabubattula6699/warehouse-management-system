// Floor app (/floor): built-in scanner mode for rugged handhelds (e.g. YK927, Android 13, Scan Settings: Output Mode =
// Simulation Keyboard). The trigger "types" the code very fast and ends it with Enter (or Tab).
//
// The setting is per device (localStorage): "hardware" = built-in scanner, "camera" = phone camera, not set = never
// chosen (a trigger scan then offers to turn the mode on). Device setup (floor_signin.js) and Settings on /floor set it.
//
// Mode ON: no camera anywhere. Every screen takes a trigger scan without a tap: the open scanner panel, the sign-in
// screen (badge), Home (search), and each task screen (Add box, Map, Take out, Recount, Move) through its resume
// function (floor_tasks.js, floor_more.js), which reopens that step's scanner and hands it the code. A confirm step
// ("Yes / No") keeps the scan out. Fast keys typed into a text field are taken back out of it, so a code (a badge
// above all) never stays in a visible field; slow typing (style, color, size, pcs) is left alone.
// Mode OFF: this file only watches, so a trigger can offer the mode; everything else works exactly as before.
// Uses scanner.js (loaded first). Values are shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/floor_hardware.test.js)
const SCANNER_MODE_KEY = "floorScannerMode";
const WEDGE_MAX_AVG_MS = 35;     // a scanner types a key every few ms; a person needs 80+ ms
const WEDGE_MIN_LEN = 4;
const WEDGE_GAP_MS = 100;        // a pause this long ends a burst
const WEDGE_SWALLOW_AFTER = 2;   // in a text field: from the 3rd fast key on, the keys are held back
const MODIFIER_KEYS = ["Shift", "Control", "Alt", "AltGraph", "Meta", "CapsLock"];

function parseMode(v) { return v === "hardware" || v === "camera" ? v : null; }

// Offer the built-in scanner mode? Only when it was never chosen, once per page.
function shouldSuggest(mode, alreadyAsked) { return mode === null && !alreadyAsked; }

// Reads trigger scans from key presses. key({ key, now, field }) -> { action: "scan", code, field, before } |
// { action: "swallow" } | { action: "pass" }, plus reinsert: "text" when held-back keys turned out to be typing.
// field = the text field the key goes to ({ value, selectionStart, selectionEnd }) or null.
// flush(now) -> { reinsert, field } | null: a burst that ended without Enter gives its held-back keys back.
function makeWedgeReader(o) {
  const opt = Object.assign({ maxAvgMs: WEDGE_MAX_AVG_MS, minLen: WEDGE_MIN_LEN, gapMs: WEDGE_GAP_MS, swallowAfter: WEDGE_SWALLOW_AFTER }, o || {});
  let buf = "", times = [], field = null, before = null, held = "", holding = false;

  function reset() { buf = ""; times = []; field = null; before = null; held = ""; holding = false; }
  const last = () => times[times.length - 1];
  const avgOk = () => times.length >= 2 && (last() - times[0]) / (times.length - 1) <= opt.maxAvgMs;
  const allFast = () => times.every((t, i) => i === 0 || t - times[i - 1] <= opt.maxAvgMs);
  function giveBack(out) {
    if (held) { out.reinsert = held; out.field = field; }
    return out;
  }

  return {
    key: ev => {
      const k = ev.key;
      if (k === "Enter" || k === "Tab") {
        const scan = buf.length >= opt.minLen && avgOk() && ev.now - last() <= opt.gapMs;
        const out = scan ? { action: "scan", code: buf, field, before } : giveBack({ action: "pass" });
        reset();
        return out;
      }
      if (MODIFIER_KEYS.includes(k)) return { action: "pass" };            // Shift for capitals, between the keys
      if (!k || k.length !== 1) { const out = giveBack({ action: "pass" }); reset(); return out; }
      let out = { action: "pass" };
      if (times.length && ev.now - last() > opt.gapMs) { out = giveBack(out); reset(); }
      if (!buf) {
        field = ev.field || null;
        before = field ? { value: String(field.value || ""), start: field.selectionStart, end: field.selectionEnd } : null;
      }
      buf += k;
      times.push(ev.now);
      if (field && !holding && buf.length > opt.swallowAfter && allFast()) holding = true;
      if (holding) { held += k; return Object.assign(out, { action: "swallow" }); }
      return out;
    },
    flush: now => {
      if (!times.length || now - last() <= opt.gapMs) return null;
      const out = held ? { reinsert: held, field } : null;
      reset();
      return out;
    },
  };
}

// Where a trigger scan goes. s: { signIn, scannerOpen, screen } (screen = id of the visible floor screen).
function scanTarget(s) {
  if (s.signIn) return "signin";
  if (s.scannerOpen) return "scanner";
  if (s.screen === "home") return "home";
  if (s.screen === "settingsScreen") return "settings";
  return "task";
}

// A task screen with its scanner closed: what a trigger scan does there. stage = data-stage of the screen's body.
// "hold": a confirm step (Yes / No), "some pcs" being typed, or a save on its way: the scan is not used.
// "restart": nothing started yet, the spot step, or a finished task: start the task again with this scan.
// "continue": reopen this step's scanner (the list stays) with this scan.
function resumeAction(stage, busy) {
  if (busy || stage === "confirm" || stage === "some") return "hold";
  if (!stage || stage === "spot" || stage === "done") return "restart";
  return "continue";
}

// The small sign at the bottom of a screen in built-in scanner mode.
function triggerHintText(target, action) {
  if (target === "task" && action === "hold") return "Tap Yes or No first";
  return "Ready - press trigger";
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { SCANNER_MODE_KEY, parseMode, shouldSuggest, makeWedgeReader, scanTarget, resumeAction, triggerHintText,
    WEDGE_MAX_AVG_MS, WEDGE_GAP_MS };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("home")) {
  window.FloorDevice = (function () {
    const $ = id => document.getElementById(id);
    let asked = false;                // the "turn it on?" offer: once per page
    let detected = false;             // a trigger scan was seen on this page
    let memory = null;                // the setting when localStorage is blocked (private mode): this page only

    function mode() {
      try { return parseMode(localStorage.getItem(SCANNER_MODE_KEY)); } catch (e) { return null; }
    }
    function hardware() { return mode() === "hardware"; }

    function setMode(m) {
      try { localStorage.setItem(SCANNER_MODE_KEY, parseMode(m) || "camera"); } catch (e) { /* private mode: this page only */ }
      memory = parseMode(m) || "camera";
      apply();
    }
    function current() { return mode() || memory; }

    function visibleScreen() {
      const s = [...document.querySelectorAll("[data-screen]")].find(n => n.style.display !== "none");
      return s ? s.id : "home";
    }

    function bodyStage(screen) {
      const body = { addBoxScreen: "addBoxBody", mapScreen: "mapBody", takeOutScreen: "takeOutBody",
                     recountScreen: "recountBody", moveScreen: "moveBody" }[screen];
      return body && $(body) ? $(body).dataset.stage : undefined;
    }

    // ------------------------------------------------ apply the setting to the page
    function apply() {
      const on = current() === "hardware";
      document.body.classList.toggle("hw-scanner", on);
      if (window.Scanner) window.Scanner.setHardware(on);
      renderSettings();
      updateHint();
      if (window.FloorSignIn && window.FloorSignIn.refresh) window.FloorSignIn.refresh();
    }

    function updateHint() {
      const pill = $("triggerHint");
      if (!pill) return;
      const signIn = window.FloorSignIn && window.FloorSignIn.visible();
      const scannerOpen = window.Scanner && window.Scanner.isOpen();
      if (current() !== "hardware" || signIn || scannerOpen) { pill.style.display = "none"; return; }
      const screen = visibleScreen();
      const target = scanTarget({ signIn, scannerOpen, screen });
      pill.textContent = triggerHintText(target, target === "task" ? resumeAction(bodyStage(screen), false) : null);
      pill.style.display = "";
    }

    // ------------------------------------------------ the offer, after a trigger scan with the mode never chosen
    function suggest() {
      detected = true;
      if (!shouldSuggest(mode(), asked) || memory) return;
      asked = true;
      const bar = $("scannerSuggest");
      if (bar) bar.style.display = "";
    }

    // ------------------------------------------------ Settings screen
    function renderSettings() {
      const on = current() === "hardware";
      [["modeHardware", on], ["modeCamera", !on]].forEach(([id, pressed]) => {
        const b = $(id);
        if (!b) return;
        b.setAttribute("aria-pressed", pressed ? "true" : "false");
        b.className = "tap w-full rounded-2xl font-black text-lg px-4 text-left " +
          (pressed ? "bg-orange-500 text-slate-950" : "bg-slate-800 border border-slate-700 text-slate-100");
      });
      const now = $("modeNow");
      if (now) now.textContent = on ? "Now: built-in scanner (no camera)." : "Now: camera.";
    }

    function showTest(code) {
      const out = $("scannerTest");
      if (!out) return;
      const c = classifyScan(code);                // floor.js (loaded on this page)
      const words = { spot: "a spot label", box: "a box label", style: "a style", product: "a product barcode (UPC / EAN)",
                      badge: "a worker badge (not shown)", unknown: "not an Alexander label" }[c.kind] || c.kind;
      out.textContent = `The trigger works. Read: ${words}` + (c.kind === "badge" || !c.code ? "" : ` · ${c.code}`);
    }

    // ------------------------------------------------ trigger scans
    const reader = makeWedgeReader();
    let flushTimer = null;

    function textField(t) {
      if (!t || !t.tagName) return null;
      if (t.tagName === "TEXTAREA") return t;
      if (t.tagName !== "INPUT") return null;
      return ["checkbox", "radio", "button", "submit", "reset", "file", "range", "color"].includes(t.type) ? null : t;
    }

    function changed(field) {
      try { field.dispatchEvent(new Event("input", { bubbles: true })); } catch (e) { /* old browser */ }
    }

    function insertText(field, text) {
      if (!field || !text) return;
      const v = String(field.value || "");
      const start = typeof field.selectionStart === "number" ? field.selectionStart : v.length;
      const end = typeof field.selectionEnd === "number" ? field.selectionEnd : v.length;
      field.value = v.slice(0, start) + text + v.slice(end);
      try { field.setSelectionRange(start + text.length, start + text.length); } catch (e) { /* not a text field */ }
      changed(field);
    }

    function restore(field, before) {
      if (!field || !before) return;
      field.value = before.value;
      try { if (typeof before.start === "number") field.setSelectionRange(before.start, before.end); } catch (e) { /* no caret */ }
      changed(field);
    }

    function armFlush() {
      clearTimeout(flushTimer);
      flushTimer = setTimeout(() => {
        const f = reader.flush(performance.now());
        if (f && f.reinsert) insertText(f.field, f.reinsert);
      }, WEDGE_GAP_MS + 20);
    }

    function route(code) {
      const signIn = window.FloorSignIn && window.FloorSignIn.visible();
      const scannerOpen = window.Scanner && window.Scanner.isOpen();
      const screen = visibleScreen();
      const target = scanTarget({ signIn, scannerOpen, screen });
      if (target === "scanner") { window.Scanner.feed(code); return target; }
      if (target === "signin") { if (window.FloorSignIn.scan(code)) window.Scanner.feedback(); return target; }
      if (target === "home") { window.Scanner.feedback(); window.FloorHome.scan(code); return target; }
      if (target === "settings") { window.Scanner.feedback(); showTest(code); return target; }
      const resume = window.FloorTasks && window.FloorTasks.resume && window.FloorTasks.resume[screen];
      if (!resume || resume(code) === "hold") {
        if (window.FloorKit) window.FloorKit.toast("Finish this step first (Yes / No). That scan was not used.");
        return "hold";
      }
      return target;
    }

    document.addEventListener("keydown", ev => {
      const on = current() === "hardware";
      if (on && window.Scanner) window.Scanner.prime();          // a key press allows the beep
      const field = on ? textField(ev.target) : null;            // mode off: only watch, never hold keys back
      const r = reader.key({ key: ev.key, now: performance.now(), field });
      if (r.reinsert) insertText(r.field, r.reinsert);
      if (r.action === "swallow") { ev.preventDefault(); armFlush(); return; }
      if (r.action === "pass") { if (ev.key && ev.key.length === 1) armFlush(); return; }
      if (!on) { suggest(); return; }                            // today's code handles the scan; offer the mode
      ev.preventDefault();                                       // no form submit, no "click" on a focused button
      ev.stopImmediatePropagation();                             // the camera-mode listeners never see it
      restore(r.field, r.before);
      route(r.code);
      updateHint();
    }, true);

    // ------------------------------------------------ wiring
    function wire(id, fn) { const n = $(id); if (n) n.addEventListener("click", fn); }
    wire("suggestYes", () => { $("scannerSuggest").style.display = "none"; setMode("hardware"); });
    wire("suggestNo", () => { $("scannerSuggest").style.display = "none"; setMode("camera"); });
    wire("modeHardware", () => setMode("hardware"));
    wire("modeCamera", () => setMode("camera"));
    wire("settingsBtn", () => { window.FloorKit.showScreen("settingsScreen"); updateHint(); });
    wire("settingsDone", () => { window.FloorKit.goHome(); updateHint(); });
    document.addEventListener("click", () => setTimeout(updateHint, 0), true);
    setInterval(updateHint, 1000);
    apply();

    return { mode: current, hardware: () => current() === "hardware", setMode, detected: () => detected, route, updateHint };
  })();
}
