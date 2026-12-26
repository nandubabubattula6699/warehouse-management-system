// Shared camera barcode scanner for any page: zxing-wasm 3.1.8, served by this app from /static/vendor (no CDN).
// Back camera, centre scan box, continuous autofocus where the device allows it, beep + vibrate.
// Formats: QR, Code 128, UPC-A, EAN-13, Code 39 and GS1-128 (a Code 128 with FNC1).
//
//   Scanner.open({ title, accept(text, format) -> { value } | { hint }, onResult(value, format), onCancel(),
//                  continuous })
//
// continuous (handheld mode, the floor app): the camera stays open after a read; onResult runs for every new code and
// the page shows its answer in Scanner.card() (a panel that slides up over the bottom of the camera view). The same
// code is not reported again while it stays in view (until it has been out of view for REPEAT_MS). Close stops it.
//
// A read counts only when the same text is decoded twice within CONFIRM_MS (guards against a one-frame misread).
// accept() decides if the code is the right kind: { hint } keeps the camera open and shows the hint. The overlay also
// has a "type it" box, so a page still works with no camera. Every scanned value is shown with textContent only.
//
// Built-in scanner mode (rugged handhelds whose trigger types the code + Enter, e.g. YK927 "Simulation Keyboard"):
// Scanner.setHardware(true) -> open() starts no camera and shows "Ready - press trigger"; the page sends each trigger
// scan in with Scanner.feed(code) (floor_hardware.js reads the keys). Same accept rules, beep, cards and lists.

const SCANNER_VENDOR = "/static/vendor/zxing-wasm-3.1.8/";
const SCANNER_FORMATS = ["QRCode", "Code128", "UPCA", "EAN13", "Code39"];   // GS1-128 is a Code 128 (symbology ]C1)
const PLAY_TIMEOUT_MS = 3000;
const CONFIRM_MS = 1000;
const REPEAT_MS = 2500;

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/scanner.test.js)
// Same rules as the server (app/location_labels.py): R3-S5-L2, R3-GF-L1, R3-GB-L1, W-SF-L1, W-SB-L1, R-RECEIVING ...
const LOCATION_PATTERN = /^(R[0-9]+-S[0-9]+-L[0-9]+|R[0-9]+-G[FB]-L[0-9]+|W-S[FB]-L[0-9]+|R-[A-Z]+)$/;

// Scanned or typed text -> code: a link ending with the code (old label QRs: https://…/loc/R3-S5-L2) or the code.
function normalizeScanText(raw) {
  return String(raw || "").trim().replace(/\/+$/, "").split("/").pop().trim().toUpperCase();
}

function acceptLocation(text) {
  const code = normalizeScanText(text);
  return LOCATION_PATTERN.test(code) ? { value: code } : { hint: "That is not a location label. Scan the shelf label." };
}

// Box labels (app/boxes.py BOX_CODE_RE): "LPN" + 8 digits, e.g. LPN10000001.
const BOX_PATTERN = /^LPN[0-9]{8}$/;

function acceptBox(text) {
  const code = normalizeScanText(text);
  return BOX_PATTERN.test(code) ? { value: code } : { hint: "That is not a box label. Scan the LPN box label." };
}

// Lookup: a location label or a box label.
function acceptLocationOrBox(text) {
  const code = normalizeScanText(text);
  return LOCATION_PATTERN.test(code) || BOX_PATTERN.test(code)
    ? { value: code } : { hint: "Scan a location label or a box label." };
}

// Worker badges (app/floor_auth.py BADGE_RE): "W" + 20 digits. A badge works like a password: it is only ever sent in a
// POST body by the sign-in screen. hasWorkerBadge also finds one inside other text (scanned onto a half-typed search).
const BADGE_PATTERN = /^W[0-9]{20}$/;

function hasWorkerBadge(text) {
  return /W[0-9]{20}/i.test(String(text || "").replace(/[\s-]+/g, ""));
}

function acceptBadge(text) {
  const code = String(text || "").trim().toUpperCase();
  return BADGE_PATTERN.test(code) ? { value: code } : { hint: "That is not a worker badge." };
}

// Does a URL carry a badge code (plain or %-encoded)?
function urlHasBadge(url) {
  let text = String(url || "");
  try { text = decodeURIComponent(text); } catch (e) { /* not encoded text: check it as it is */ }
  return hasWorkerBadge(text);
}

// zxing-wasm result -> the names used in this app.
function formatName(format, symbologyIdentifier) {
  if (format === "Code128") return symbologyIdentifier === "]C1" ? "GS1-128" : "Code 128";
  return { QRCode: "QR", UPCA: "UPC-A", EAN13: "EAN-13", Code39: "Code 39" }[format] || String(format || "");
}

// Centre scan box in video pixels: 80% wide, 50% high (fits a QR and a long Code 128).
function scanBoxRect(videoW, videoH) {
  const w = Math.round(videoW * 0.8), h = Math.round(videoH * 0.5);
  return { x: Math.round((videoW - w) / 2), y: Math.round((videoH - h) / 2), w, h };
}

// confirm(text, nowMs) -> true on the second sighting of the same text within windowMs. Frames with nothing read
// don't reset it; a different text does.
function makeConfirmer(windowMs = CONFIRM_MS) {
  let last = null, at = 0;
  return (text, now) => {
    if (text === last && now - at <= windowMs) { last = null; return true; }
    last = text; at = now;
    return false;
  };
}

// Handheld mode: report(text, nowMs) -> true for a new code, false while the same code is still being seen (each
// sighting extends the quiet time). A different code always counts.
function makeRepeatGuard(quietMs = REPEAT_MS) {
  let last = null, seen = 0;
  return (text, now) => {
    const again = text === last && now - seen < quietMs;
    last = text; seen = now;
    return !again;
  };
}

function nextCamera(devices, currentId) {
  if (!devices || !devices.length) return null;
  const i = devices.findIndex(d => d.deviceId === currentId);
  return devices[(i + 1) % devices.length];
}

const IN_APP_BROWSER = /FBAN|FBAV|Instagram|Line\/|WhatsApp|Snapchat|MicroMessenger|; wv\)|GSA\//i;

// A plain message for a camera failure. env: { userAgent, isSecureContext }
function describeCameraError(err, env) {
  const name = (err && err.name) || "";
  const message = (err && err.message) || "";
  const inApp = IN_APP_BROWSER.test((env && env.userAgent) || "");
  const inAppText = "This in-app browser blocks the camera. Open this page in Safari (iPhone) or Chrome (Android).";
  if (name === "NoMediaDevices") {
    if (env && env.isSecureContext === false) return "The camera only works on a secure (https) page.";
    return inApp ? inAppText : "This browser gives web pages no camera access. Open this page in Safari or Chrome.";
  }
  if (["NotAllowedError", "PermissionDeniedError", "SecurityError"].includes(name)) {
    return inApp ? inAppText : "Camera permission denied. Allow the camera for this site (iPhone: aA > Website Settings > " +
      "Camera, or Settings > Safari > Camera; Android Chrome: lock icon > Permissions > Camera), then tap Try again.";
  }
  if (["NotFoundError", "DevicesNotFoundError", "OverconstrainedError", "ConstraintNotSatisfiedError"].includes(name)) {
    return "No camera found on this device.";
  }
  if (["NotReadableError", "TrackStartError", "AbortError"].includes(name)) {
    return "The camera is busy or could not start. Close other apps that use the camera, then tap Try again.";
  }
  if (name === "VideoPlayError") return `The camera started but its video could not play (${message}). Tap Try again.`;
  if (name === "NoDecoder") return "The scanner could not load. Type the code instead.";
  return `Camera error: ${name || "unknown"}${message ? ": " + message : ""}`;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { LOCATION_PATTERN, BOX_PATTERN, BADGE_PATTERN, hasWorkerBadge, acceptBadge, urlHasBadge, normalizeScanText, acceptLocation, acceptBox, acceptLocationOrBox,
                     formatName, scanBoxRect, makeConfirmer, makeRepeatGuard, nextCamera, describeCameraError, CONFIRM_MS,
                     REPEAT_MS, SCANNER_VENDOR };
}

// ---------------------------------------------------------------- browser part
if (typeof window !== "undefined" && typeof document !== "undefined") {
  // Last line of defence on every page with the scanner: no request may carry a badge code in its URL (URLs are logged).
  if (typeof window.fetch === "function") {
    const plainFetch = window.fetch.bind(window);
    window.fetch = (input, init) => (urlHasBadge((input && input.url) || input)
      ? Promise.reject(new Error("That is a worker badge. Nothing was looked up."))
      : plainFetch(input, init));
  }

  window.Scanner = (function () {
    let decoderReady = null;   // promise: script + WASM loaded once per page
    let audioCtx = null;
    let run = 0;               // each camera start has its own number; an old one stops itself
    let opts = null, stream = null, deviceId = null, repeat = null;
    let ov = null;
    const $ = id => document.getElementById(id);
    // Show / hide with an inline style, never the `hidden` attribute: a Tailwind display class (the overlay's `flex`)
    // overrides `hidden`, so the overlay stayed on screen after a read and covered the page (the iPhone "freeze").
    const show = (node, on) => { if (node) node.style.display = on ? "" : "none"; };

    function loadDecoder() {
      if (!decoderReady) {
        decoderReady = new Promise((resolve, reject) => {
          const s = document.createElement("script");
          s.src = SCANNER_VENDOR + "zxing_reader.iife.js";
          s.onload = resolve;
          s.onerror = () => reject(Object.assign(new Error("decoder script"), { name: "NoDecoder" }));
          document.head.appendChild(s);
        }).then(() => window.ZXingWASM.prepareZXingModule({
          overrides: { locateFile: (path, prefix) => (path.endsWith(".wasm") ? SCANNER_VENDOR + path : prefix + path) },
          fireImmediately: true,
        })).catch(e => { decoderReady = null; throw Object.assign(e || {}, { name: "NoDecoder" }); });
      }
      return decoderReady;
    }

    function feedback() {
      try { if (navigator.vibrate) navigator.vibrate(80); } catch (e) { /* not on iPhone */ }
      try {
        if (!audioCtx) return;
        const osc = audioCtx.createOscillator(), gain = audioCtx.createGain();
        osc.frequency.value = 1046;
        gain.gain.value = 0.15;
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start();
        osc.stop(audioCtx.currentTime + 0.1);
      } catch (e) { /* no sound */ }
    }

    function el(tag, cls, txt) {
      const e = document.createElement(tag);
      if (cls) e.className = cls;
      if (txt !== undefined) e.textContent = txt;
      return e;
    }

    function overlay() {
      if (ov) return ov;
      ov = el("div", "fixed inset-0 z-50 bg-black flex flex-col");
      ov.id = "scannerOverlay";
      show(ov, false);
      const top = el("div", "flex items-center justify-between gap-2 px-4 py-3 bg-slate-900");
      top.appendChild(el("div", "text-sm font-black uppercase tracking-wider text-white", ""));
      top.firstChild.id = "scannerTitle";
      const btns = el("div", "flex gap-2");
      const sw = el("button", "bg-slate-800 border border-slate-700 text-white px-3 py-2 rounded-lg text-xs font-semibold", "Switch camera");
      sw.type = "button"; sw.id = "scannerSwitch";
      const cancel = el("button", "bg-red-600 text-white px-3 py-2 rounded-lg text-xs font-black", "Cancel");
      cancel.type = "button"; cancel.id = "scannerCancel";
      btns.append(sw, cancel);
      top.appendChild(btns);

      const stage = el("div", "relative flex-1 overflow-hidden");
      const video = el("video", "absolute inset-0 w-full h-full object-cover");
      video.id = "scannerVideo";
      ["playsinline", "webkit-playsinline", "muted", "autoplay"].forEach(a => video.setAttribute(a, ""));
      video.muted = true;
      const box = el("div", "absolute border-2 border-emerald-400 rounded-lg pointer-events-none");
      box.id = "scannerBox";
      Object.assign(box.style, { left: "10%", width: "80%", top: "25%", height: "50%",
                                 boxShadow: "0 0 0 9999px rgba(0,0,0,0.45)" });
      const tap = el("button", "absolute inset-0 m-auto w-64 h-20 bg-sky-600 text-white rounded-2xl text-lg font-black",
                     "▶ Tap to start camera");
      tap.type = "button"; tap.id = "scannerTap"; show(tap, false);
      const err = el("div", "absolute inset-x-4 top-4 bg-red-950/90 border border-red-500 text-red-100 rounded-xl p-3 text-sm");
      err.id = "scannerError"; show(err, false);
      // Built-in scanner mode: no camera, a big "press the trigger" sign instead.
      const ready = el("div", "absolute inset-x-0 top-0 bottom-1/3 flex flex-col items-center justify-center gap-3 px-6 text-center");
      ready.id = "scannerReady"; show(ready, false);
      ready.appendChild(el("div", "text-5xl", "\u25CE"));
      ready.appendChild(el("div", "text-3xl font-black text-orange-400", "Ready - press trigger"));
      ready.appendChild(el("div", "text-sm text-slate-400", "Point the scanner at the label and press the trigger."));
      stage.append(video, box, tap, err, ready);

      // Handheld mode: the page's answer for the last scan, sliding up over the bottom of the camera view.
      const card = el("div", "absolute inset-x-0 bottom-0 max-h-[55%] overflow-y-auto bg-slate-900 border-t-2 " +
                      "border-orange-500 rounded-t-2xl p-4 shadow-2xl");
      card.id = "scannerCard";
      Object.assign(card.style, { transition: "transform 180ms ease-out", transform: "translateY(100%)" });
      show(card, false);
      stage.appendChild(card);

      const bottom = el("div", "px-4 py-3 bg-slate-900 space-y-2");
      const hint = el("div", "text-sm font-semibold text-amber-300 min-h-[1.25rem]");
      hint.id = "scannerHint";
      const status = el("div", "text-[11px] font-mono text-slate-400");
      status.id = "scannerStatus";
      const form = el("form", "flex gap-2");
      form.autocomplete = "off";
      const input = el("input", "flex-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 font-mono uppercase text-white");
      input.id = "scannerTyped"; input.type = "text"; input.placeholder = "Or type it here";
      const use = el("button", "bg-amber-500 text-slate-950 font-black px-4 rounded-lg text-sm", "Use");
      use.type = "submit";
      form.append(input, use);
      bottom.append(hint, status, form);
      ov.append(top, stage, bottom);
      document.body.appendChild(ov);

      cancel.addEventListener("click", () => { const o = opts; close(); if (o && o.onCancel) o.onCancel(); });
      sw.addEventListener("click", () => { if (opts) switchCamera(); });   // never restarts a closed scanner
      tap.addEventListener("click", async () => {
        show(tap, false);
        try { await $("scannerVideo").play(); } catch (e) { showError(Object.assign(e, { name: "VideoPlayError" })); }
      });
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const v = input.value.trim();
        if (v) handle(v, "typed", true);
      });
      return ov;
    }

    const status = t => { $("scannerStatus").textContent = t || ""; };
    const hint = t => { $("scannerHint").textContent = t || ""; };
    function showError(e) {
      const box = $("scannerError");
      box.textContent = describeCameraError(e, { userAgent: navigator.userAgent, isSecureContext: window.isSecureContext });
      show(box, true);
    }

    function stopStream() {
      run++;
      if (stream) stream.getTracks().forEach(t => t.stop());
      stream = null;
      const v = $("scannerVideo");
      if (v) v.srcObject = null;
    }

    function close() {
      stopStream();
      opts = null;
      showCard(false);
      show(ov, false);
    }

    function card() { overlay(); return $("scannerCard"); }

    function showCard(on) {
      const c = $("scannerCard");
      if (!c) return;
      if (!on) { show(c, false); c.style.transform = "translateY(100%)"; return; }
      show(c, true);
      c.scrollTop = 0;
      setTimeout(() => { c.style.transform = "translateY(0)"; }, 20);   // slide up
    }

    // A code from the camera (confirmed), typed, or from the built-in trigger (wedge: every press counts, no repeat
    // guard, so a second scan of the same label reaches the page, which says "already in the list").
    // accept -> result and close; wrong kind -> hint, keep scanning.
    function handle(text, format, typed, wedge) {
      if (!opts) return;
      const verdict = opts.accept ? opts.accept(text, format) : { value: text };
      if (verdict && verdict.hint) { hint(verdict.hint); return; }
      const value = verdict ? verdict.value : text;
      if (opts.continuous) {               // handheld: keep scanning; the same code in view is reported once
        if (!typed && !wedge && !repeat(value, performance.now())) return;
        if (!typed) feedback();
        hint("");
        $("scannerTyped").value = "";
        opts.onResult(value, format);
        return;
      }
      const o = opts;
      if (!typed) feedback();
      close();
      o.onResult(value, format);
    }

    function playWithTimeout(video) {
      return new Promise(resolve => {
        let done = false;
        const finish = r => { if (!done) { done = true; resolve(r); } };
        setTimeout(() => finish(video.readyState >= 2 && !video.paused ? "playing" : "timeout"), PLAY_TIMEOUT_MS);
        let p;
        try { p = video.play(); } catch (e) { finish("blocked"); return; }
        if (p && p.then) p.then(() => finish("playing"), () => finish("blocked")); else finish("playing");
      });
    }

    async function startCamera() {
      stopStream();
      if (!opts) return;   // closed meanwhile (Cancel or a read)
      const mine = run;
      show($("scannerError"), false);
      status("starting camera…");
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        showError({ name: "NoMediaDevices" });
        return;
      }
      let s;
      try {
        const video = deviceId ? { deviceId: { exact: deviceId } } : { facingMode: { ideal: "environment" } };
        s = await navigator.mediaDevices.getUserMedia({ audio: false,
          video: Object.assign(video, { width: { ideal: 1280 }, height: { ideal: 720 } }) });
      } catch (e) { if (mine === run) showError(e); return; }
      if (mine !== run) { s.getTracks().forEach(t => t.stop()); return; }   // cancelled while starting
      stream = s;
      const track = s.getVideoTracks()[0];
      deviceId = (track.getSettings && track.getSettings().deviceId) || deviceId;
      let focus = "auto";
      try {
        const caps = track.getCapabilities ? track.getCapabilities() : {};
        if (caps.focusMode && caps.focusMode.includes("continuous")) {
          await track.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
          focus = "continuous";
        }
      } catch (e) { /* the device keeps its own focus */ }
      const v = $("scannerVideo");
      v.srcObject = s;
      if ((await playWithTimeout(v)) !== "playing" && mine === run) show($("scannerTap"), true);
      try { await loadDecoder(); } catch (e) { if (mine === run) showError(e); return; }
      if (mine === run) loop(mine, focus);
    }

    async function loop(mine, focus) {
      const v = $("scannerVideo"), canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      const confirm = makeConfirmer();
      const opts2 = { formats: SCANNER_FORMATS, tryHarder: true, maxNumberOfSymbols: 1 };
      while (mine === run) {
        if (v.readyState >= 2 && v.videoWidth) {
          const r = scanBoxRect(v.videoWidth, v.videoHeight);
          const scale = Math.min(1, 1280 / r.w);
          canvas.width = Math.round(r.w * scale);
          canvas.height = Math.round(r.h * scale);
          ctx.drawImage(v, r.x, r.y, r.w, r.h, 0, 0, canvas.width, canvas.height);
          let found = null;
          try {
            const res = await window.ZXingWASM.readBarcodes(ctx.getImageData(0, 0, canvas.width, canvas.height), opts2);
            found = res.find(x => x.isValid) || null;
          } catch (e) { found = null; }
          if (mine !== run) return;
          status(`${v.videoWidth}x${v.videoHeight} · focus ${focus}`);
          if (found && confirm(found.text, performance.now())) {
            handle(found.text, formatName(found.format, found.symbologyIdentifier), false);
          }
          await new Promise(res => setTimeout(res, 0));   // let taps (Cancel, Switch) through
        } else {
          await new Promise(res => setTimeout(res, 50));
        }
      }
    }

    async function switchCamera() {
      try {
        const devices = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "videoinput");
        const next = nextCamera(devices, deviceId);
        if (next) deviceId = next.deviceId;
      } catch (e) { /* keep the current camera */ }
      startCamera();
    }

    // Sound needs a tap or a key press first (iPhone, Chrome): called from open() and from every trigger key press.
    function prime() {
      try {
        audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
        if (audioCtx.state === "suspended") audioCtx.resume();
      } catch (e) { audioCtx = null; }
    }

    let hardware = false;      // built-in scanner mode (set by the page, e.g. the floor app's device setting)

    function open(o) {
      prime();                 // created during the tap, so the beep is allowed later (iPhone)
      opts = o;
      repeat = makeRepeatGuard();
      show(overlay(), true);
      showCard(false);
      $("scannerTitle").textContent = o.title || "Scan";
      $("scannerCancel").textContent = o.continuous ? "Close" : "Cancel";
      $("scannerTyped").value = "";
      hint("");
      ["scannerVideo", "scannerBox", "scannerSwitch"].forEach(id => show($(id), !hardware));
      show($("scannerReady"), hardware);
      if (!hardware) { startCamera(); return; }
      stopStream();
      show($("scannerTap"), false);
      show($("scannerError"), false);
      status("built-in scanner");
      // Nothing keeps the focus: the trigger's Enter must not "click" the button that opened this.
      if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    }

    // A code from the built-in trigger while the scanner is open.
    function feed(code) { if (opts) handle(String(code), "scanner", false, true); }

    function setHardware(on) {
      hardware = !!on;
      if (hardware && opts) { const o = opts; close(); open(o); }    // switched while open: drop the camera
    }

    return { open, close, card, showCard, feed, setHardware, prime, feedback,
             isOpen: () => !!opts, hardware: () => hardware, acceptLocation, acceptBox, acceptLocationOrBox };
  })();
}
