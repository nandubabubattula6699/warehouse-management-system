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

// ---------------------------------------------------------------- Camera choice and error messages (pure; node tests)
const BACK_CAMERA = /back|rear|environment|traseira|trasera|arri[eè]re|r[uü]ck/i;
const IN_APP_BROWSER = /FBAN|FBAV|Instagram|Line\/|WhatsApp|Snapchat|MicroMessenger|; wv\)|GSA\//i;

// First back-facing camera by its label, else the first camera. devices: [{deviceId, label}]
function pickBackCamera(devices) {
  if (!devices || !devices.length) return null;
  return devices.find(d => BACK_CAMERA.test(d.label || "")) || devices[0];
}

// The camera after the current one (wraps around); the first one if the current one is unknown.
function nextCamera(devices, currentId) {
  if (!devices || !devices.length) return null;
  const i = devices.findIndex(d => d.deviceId === currentId);
  return devices[(i + 1) % devices.length];
}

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
  if (name === "NoDecoder") return "The scanner could not load (no internet?). Type the number instead.";
  return `Camera error: ${name || "unknown"}${message ? ": " + message : ""}`;
}

// ---------------------------------------------------------------- Live camera scanner
// Own <video playsinline muted autoplay> (needed on iPhone Safari) fed by getUserMedia; ZXing (@zxing/library, pinned)
// decodes QR and Code 128 from video frames. Back camera preferred (soft constraint), else the first back-facing camera
// from the device list, else any camera. Failures show the real reason on screen. Reads that are not the expected kind
// of label (e.g. a location label while an LPN is expected) are ignored.
const scan = { stream: null, video: null, timer: null, devices: [], deviceId: null, opts: null, done: false, reader: null };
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
  ov = el("div", "fixed inset-0 z-50 bg-black flex flex-col items-center justify-start p-4 gap-3 overflow-y-auto");
  ov.id = "liveScannerOverlay";
  ov.hidden = true;
  const title = el("div", "text-white text-lg font-black text-center");
  title.id = "liveScannerTitle";
  const frame = el("div", "relative w-full max-w-md rounded-xl overflow-hidden bg-slate-900 border-2 border-sky-500");
  const video = document.createElement("video");
  // iPhone Safari only plays camera video inline when these are set before the stream is attached
  video.setAttribute("playsinline", "");
  video.setAttribute("webkit-playsinline", "");
  video.setAttribute("muted", "");
  video.setAttribute("autoplay", "");
  video.muted = true;
  video.playsInline = true;
  video.autoplay = true;
  video.className = "w-full h-auto block";
  video.id = "liveScannerVideo";
  frame.appendChild(video);
  const status = el("div", "text-sm text-center min-h-[1.25rem] text-amber-300");
  status.id = "liveScannerStatus";
  const error = el("div", "w-full max-w-md bg-red-700 text-white text-sm font-semibold rounded-xl p-3");
  error.id = "liveScannerError";
  error.hidden = true;
  const buttons = el("div", "w-full max-w-md grid grid-cols-2 gap-3");
  const sw = el("button", "bg-slate-700 hover:bg-slate-600 text-white rounded-xl px-4 py-3 font-black", "🔄 Switch camera");
  sw.type = "button";
  sw.id = "liveScannerSwitch";
  sw.hidden = true;
  sw.addEventListener("click", () => switchCamera());
  const retry = el("button", "bg-sky-600 hover:bg-sky-500 text-white rounded-xl px-4 py-3 font-black", "Try again");
  retry.type = "button";
  retry.id = "liveScannerRetry";
  retry.hidden = true;
  retry.addEventListener("click", () => startCamera());
  buttons.appendChild(sw);
  buttons.appendChild(retry);
  const cancel = el("button", "w-full max-w-md bg-slate-700 hover:bg-slate-600 text-white rounded-xl px-4 py-4 text-lg font-black", "Cancel");
  cancel.type = "button";
  cancel.addEventListener("click", () => closeLiveScanner());
  [title, frame, status, error, buttons, cancel].forEach(x => ov.appendChild(x));
  document.body.appendChild(ov);
  scan.video = video;
  return ov;
}

function scannerStatus(text) { document.getElementById("liveScannerStatus").textContent = text || ""; }

function scannerError(err) {
  const box = document.getElementById("liveScannerError");
  box.textContent = describeCameraError(err, { userAgent: navigator.userAgent, isSecureContext: window.isSecureContext });
  box.hidden = false;
  document.getElementById("liveScannerRetry").hidden = (err && err.name) === "NoDecoder";
  scannerStatus("");
}

function stopStream() {
  clearTimeout(scan.timer);
  scan.timer = null;
  if (scan.stream) scan.stream.getTracks().forEach(t => t.stop());
  scan.stream = null;
  if (scan.video) scan.video.srcObject = null;
}

async function closeLiveScanner() {
  scan.done = true;
  stopStream();
  const ov = document.getElementById("liveScannerOverlay");
  if (ov) ov.hidden = true;
}

async function getCameraStream(deviceId) {
  const md = navigator.mediaDevices;
  if (deviceId) return md.getUserMedia({ audio: false, video: { deviceId: { exact: deviceId } } });
  try {
    return await md.getUserMedia({ audio: false, video: { facingMode: { ideal: "environment" },
                                                          width: { ideal: 1280 }, height: { ideal: 720 } } });
  } catch (e) {
    if (["NotAllowedError", "PermissionDeniedError", "SecurityError"].includes(e.name)) throw e;
    const cams = (await md.enumerateDevices()).filter(d => d.kind === "videoinput");
    const pick = pickBackCamera(cams);
    if (!pick) throw e;
    return md.getUserMedia({ audio: false, video: pick.deviceId ? { deviceId: { exact: pick.deviceId } } : true });
  }
}

function decoder() {
  if (scan.reader) return scan.reader;
  const hints = new Map();
  hints.set(ZXing.DecodeHintType.POSSIBLE_FORMATS, [ZXing.BarcodeFormat.QR_CODE, ZXing.BarcodeFormat.CODE_128]);
  hints.set(ZXing.DecodeHintType.TRY_HARDER, true);
  scan.reader = new ZXing.MultiFormatReader();
  scan.reader.setHints(hints);
  return scan.reader;
}

function scanLoop() {
  if (scan.done || !scan.stream) return;
  const v = scan.video;
  if (v.readyState >= 2 && v.videoWidth) {
    const scale = Math.min(1, 960 / v.videoWidth);
    const canvas = scanLoop.canvas || (scanLoop.canvas = document.createElement("canvas"));
    canvas.width = Math.round(v.videoWidth * scale);
    canvas.height = Math.round(v.videoHeight * scale);
    canvas.getContext("2d", { willReadFrequently: true }).drawImage(v, 0, 0, canvas.width, canvas.height);
    let text = null;
    try {
      const bmp = new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(new ZXing.HTMLCanvasElementLuminanceSource(canvas)));
      text = decoder().decode(bmp).getText();
    } catch (e) { /* nothing readable in this frame */ }
    if (text !== null) {
      const code = scan.opts.accept(text);
      if (code) {
        scan.done = true;
        scanFeedback();
        const onResult = scan.opts.onResult;
        closeLiveScanner();
        onResult(code);
        return;
      }
      scannerStatus(scan.opts.wrongKindHint || "That is not the right label.");
    }
  }
  scan.timer = setTimeout(scanLoop, 120);
}

async function startCamera(deviceId) {
  stopStream();
  scan.done = false;
  document.getElementById("liveScannerError").hidden = true;
  document.getElementById("liveScannerRetry").hidden = true;
  if (typeof ZXing === "undefined") { scannerError({ name: "NoDecoder" }); return; }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { scannerError({ name: "NoMediaDevices" }); return; }
  scannerStatus("Starting the camera…");
  try {
    scan.stream = await getCameraStream(deviceId || scan.deviceId);
  } catch (e) {
    scannerError(e);
    return;
  }
  if (document.getElementById("liveScannerOverlay").hidden) { stopStream(); return; }  // cancelled while asking
  const v = scan.video;
  v.srcObject = scan.stream;
  try {
    await v.play();
  } catch (e) {
    stopStream();
    scannerError({ name: "VideoPlayError", message: (e && (e.message || e.name)) || "unknown" });
    return;
  }
  const track = scan.stream.getVideoTracks()[0];
  scan.deviceId = (track && track.getSettings && track.getSettings().deviceId) || scan.deviceId;
  try {
    scan.devices = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "videoinput");
  } catch (e) { scan.devices = []; }
  document.getElementById("liveScannerSwitch").hidden = scan.devices.length < 2;
  scannerStatus("Point the camera at the label");
  scanLoop();
}

async function switchCamera() {
  const next = nextCamera(scan.devices, scan.deviceId);
  if (!next) return;
  scan.deviceId = next.deviceId;
  await startCamera(next.deviceId);
}

// opts: { title, accept(raw) -> code | null, wrongKindHint, onResult(code) }
async function openLiveScanner(opts) {
  try {  // created during the tap, so the beep is allowed later (iPhone)
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") audioCtx.resume();
  } catch (e) { audioCtx = null; }
  const ov = scannerOverlay();
  scan.opts = opts;
  document.getElementById("liveScannerTitle").textContent = opts.title || "Scan";
  ov.hidden = false;
  await startCamera();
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
  module.exports = { normalizeScanText, acceptLpn, acceptLocation, LPN_PATTERN, LOCATION_PATTERN,
                     pickBackCamera, nextCamera, describeCameraError };
}
