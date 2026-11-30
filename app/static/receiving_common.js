// Shared helpers for the receiving pages (LPN, receipts, box scan, put-away). Values are shown with textContent only.

function el(tag, cls, txt) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (txt !== undefined && txt !== null) e.textContent = String(txt);
  return e;
}

function showToast(msg, kind) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.className = "fixed bottom-4 right-4 max-w-md px-4 py-3 rounded-xl text-sm font-semibold shadow-xl z-50 " +
    (kind === "error" ? "bg-red-600 text-white" : "bg-emerald-500 text-slate-950");
  t.hidden = false;
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => { t.hidden = true; }, 6000);
}

async function getJson(url) {
  const res = await fetch(url);
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  return { res, data };
}

async function postJson(url, body) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  return { res, data };
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}

// ---------------------------------------------------------------- Scan rules (pure; also tested with node --test)
// Every label carries its code as a QR (a link for locations, the number for LPNs) and as Code 128 (the code only).
// A scan or typed value is reduced to the last path segment, upper case: "https://x/loc/R3-S5-L2" -> "R3-S5-L2".
const LPN_PATTERN = /^LPN[0-9]{8}$/;
const LOCATION_PATTERN = /^(R[0-9]+-S[0-9]+-L[0-9]+|R[0-9]+-G[FB]-L[0-9]+|W-S[FB]-L[0-9]+|R-[A-Z]+)$/;

function normalizeScanText(raw) {
  return String(raw || "").trim().replace(/\/+$/, "").split("/").pop().trim().toUpperCase();
}

function acceptLpn(raw) {
  const code = normalizeScanText(raw);
  return LPN_PATTERN.test(code) ? code : null;
}

function acceptLocation(raw) {
  const code = normalizeScanText(raw);
  return LOCATION_PATTERN.test(code) ? code : null;
}

// ---------------------------------------------------------------- Live camera scanner (html5-qrcode / ZXing)
// Works without BarcodeDetector (iPhone Safari, Android Chrome); back camera; reads QR and Code 128 continuously.
// Reads that are not the expected kind of code (e.g. a location label while an LPN is expected) are ignored.
let liveScanner = null;
let audioCtx = null;

function scanFeedback() {
  try { if (navigator.vibrate) navigator.vibrate(120); } catch (e) { /* not supported (iPhone) */ }
  try {
    if (!audioCtx) return;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.frequency.value = 1046;
    gain.gain.value = 0.15;
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start();
    osc.stop(audioCtx.currentTime + 0.12);
  } catch (e) { /* no sound */ }
}

function scannerOverlay() {
  let ov = document.getElementById("liveScannerOverlay");
  if (ov) return ov;
  ov = el("div", "fixed inset-0 z-50 bg-black/95 flex flex-col items-center justify-start p-4 gap-3");
  ov.id = "liveScannerOverlay";
  ov.hidden = true;
  const title = el("div", "text-white text-lg font-black text-center");
  title.id = "liveScannerTitle";
  const view = el("div", "w-full max-w-md rounded-xl overflow-hidden bg-slate-900");
  view.id = "liveScannerView";
  const hint = el("div", "text-amber-300 text-sm text-center min-h-[1.25rem]");
  hint.id = "liveScannerHint";
  const cancel = el("button", "w-full max-w-md bg-slate-700 hover:bg-slate-600 text-white rounded-xl px-4 py-4 text-lg font-black", "Cancel");
  cancel.type = "button";
  cancel.addEventListener("click", () => closeLiveScanner());
  [title, view, hint, cancel].forEach(x => ov.appendChild(x));
  document.body.appendChild(ov);
  return ov;
}

async function closeLiveScanner() {
  const s = liveScanner;
  liveScanner = null;
  if (s) {
    try { await s.stop(); } catch (e) { /* already stopped */ }
    try { s.clear(); } catch (e) { /* nothing to clear */ }
  }
  const ov = document.getElementById("liveScannerOverlay");
  if (ov) ov.hidden = true;
}

// opts: { title, accept(raw) -> code | null, wrongKindHint, onResult(code) }
async function openLiveScanner(opts) {
  if (typeof Html5Qrcode === "undefined") {
    showToast("The camera scanner could not load. Type the number instead.", "error");
    return;
  }
  try {  // created during the tap, so the beep is allowed later (iPhone)
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") audioCtx.resume();
  } catch (e) { audioCtx = null; }
  await closeLiveScanner();
  const ov = scannerOverlay();
  document.getElementById("liveScannerTitle").textContent = opts.title || "Scan";
  document.getElementById("liveScannerHint").textContent = "";
  ov.hidden = false;
  const formats = [Html5QrcodeSupportedFormats.QR_CODE, Html5QrcodeSupportedFormats.CODE_128];
  const scanner = new Html5Qrcode("liveScannerView", { formatsToSupport: formats, verbose: false });
  liveScanner = scanner;
  let done = false;
  let lastHint = 0;
  const onDecoded = async (text) => {
    if (done) return;
    const code = opts.accept(text);
    if (!code) {
      if (Date.now() - lastHint > 1500) {
        lastHint = Date.now();
        document.getElementById("liveScannerHint").textContent = opts.wrongKindHint || "That is not the right label.";
      }
      return;
    }
    done = true;
    scanFeedback();
    await closeLiveScanner();
    opts.onResult(code);
  };
  const box = (w, h) => {
    const side = Math.floor(Math.min(w, h) * 0.85);
    return { width: side, height: Math.floor(side * 0.75) };
  };
  try {
    await scanner.start({ facingMode: "environment" }, { fps: 12, qrbox: box }, onDecoded, () => {});
  } catch (e) {
    await closeLiveScanner();
    showToast("Camera not available (allow camera access, HTTPS needed). Type the number instead.", "error");
  }
}

// A scan field: Bluetooth scanners / typing put the code + Enter in the input; the camera button opens the live scanner.
function wireScanBox(inputId, cameraButtonId, onCode, accept, title, wrongKindHint) {
  const input = document.getElementById(inputId);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const v = input.value.trim();
      input.value = "";
      if (v) onCode(v);
    }
  });
  if (cameraButtonId) {
    document.getElementById(cameraButtonId).addEventListener("click", () =>
      openLiveScanner({ title, accept, wrongKindHint, onResult: onCode }));
  }
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { normalizeScanText, acceptLpn, acceptLocation, LPN_PATTERN, LOCATION_PATTERN };
}
