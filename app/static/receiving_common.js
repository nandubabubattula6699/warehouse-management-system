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
// from the device list, else any camera. Never waits forever: play() has a timeout and, when the phone blocks it (Low
// Power Mode, autoplay rules), a big "Tap to start camera" button starts the video from the tap. Decoding runs on a
// small canvas every PLAY/DECODE interval with a pause between frames, so taps (Cancel, Switch camera) always get
// through. Each start has its own number: a camera that starts after Cancel / Switch is stopped at once.
const PLAY_TIMEOUT_MS = 3000;
const DECODE_EVERY_MS = 200;
const DECODE_MAX_WIDTH = 640;
const scan = { stream: null, video: null, timer: null, devices: [], deviceId: null, opts: null, done: false, reader: null,
               run: 0, frames: 0, lastMs: 0 };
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
  ov = el("div", "fixed inset-0 z-50 bg-black flex flex-col");
  ov.id = "liveScannerOverlay";
  ov.hidden = true;
  // Controls first and on top: always tappable, whatever the video does.
  const bar = el("div", "relative z-20 flex items-center gap-2 p-3 bg-slate-900 border-b border-slate-700");
  bar.id = "liveScannerBar";
  bar.style.pointerEvents = "auto";
  bar.style.paddingTop = "calc(env(safe-area-inset-top, 0px) + 0.75rem)";
  const cancel = el("button", "bg-red-600 hover:bg-red-500 text-white rounded-xl px-4 py-3 font-black", "✕ Cancel");
  cancel.type = "button";
  cancel.id = "liveScannerCancel";
  cancel.addEventListener("click", () => closeLiveScanner());
  const title = el("div", "flex-1 text-white text-base font-black text-center");
  title.id = "liveScannerTitle";
  const sw = el("button", "bg-slate-700 hover:bg-slate-600 text-white rounded-xl px-3 py-3 font-black", "🔄 Switch");
  sw.type = "button";
  sw.id = "liveScannerSwitch";
  sw.hidden = true;
  sw.addEventListener("click", () => switchCamera());
  [cancel, title, sw].forEach(x => bar.appendChild(x));

  const stage = el("div", "relative z-0 flex-1 flex items-center justify-center overflow-hidden bg-black");
  const video = document.createElement("video");
  // iPhone Safari only plays camera video inline when these are set before the stream is attached
  video.setAttribute("playsinline", "");
  video.setAttribute("webkit-playsinline", "");
  video.setAttribute("muted", "");
  video.setAttribute("autoplay", "");
  video.muted = true;
  video.playsInline = true;
  video.autoplay = true;
  video.className = "max-w-full max-h-full";
  video.style.pointerEvents = "none";
  video.id = "liveScannerVideo";
  const tap = el("button", "absolute z-10 bg-sky-600 hover:bg-sky-500 text-white rounded-2xl px-6 py-6 text-xl font-black shadow-xl",
                 "▶ Tap to start camera");
  tap.type = "button";
  tap.id = "liveScannerTap";
  tap.hidden = true;
  tap.addEventListener("click", () => tapToPlay());
  stage.appendChild(video);
  stage.appendChild(tap);

  const foot = el("div", "relative z-20 p-3 space-y-2 bg-slate-900 border-t border-slate-700");
  foot.style.paddingBottom = "calc(env(safe-area-inset-bottom, 0px) + 0.75rem)";
  const hint = el("div", "text-sm text-center min-h-[1.25rem] text-amber-300");
  hint.id = "liveScannerHint";
  const error = el("div", "bg-red-700 text-white text-sm font-semibold rounded-xl p-3");
  error.id = "liveScannerError";
  error.hidden = true;
  const retry = el("button", "w-full bg-sky-600 hover:bg-sky-500 text-white rounded-xl px-4 py-3 font-black", "Try again");
  retry.type = "button";
  retry.id = "liveScannerRetry";
  retry.hidden = true;
  retry.addEventListener("click", () => startCamera());
  const status = el("div", "text-[11px] text-center text-slate-400 font-mono");
  status.id = "liveScannerStatus";
  [hint, error, retry, status].forEach(x => foot.appendChild(x));

  [bar, stage, foot].forEach(x => ov.appendChild(x));
  document.body.appendChild(ov);
  scan.video = video;
  return ov;
}

function scannerStatus(text) { const s = document.getElementById("liveScannerStatus"); if (s) s.textContent = text || ""; }
function scannerHint(text) { const s = document.getElementById("liveScannerHint"); if (s) s.textContent = text || ""; }

function scannerError(err) {
  const box = document.getElementById("liveScannerError");
  box.textContent = describeCameraError(err, { userAgent: navigator.userAgent, isSecureContext: window.isSecureContext });
  box.hidden = false;
  document.getElementById("liveScannerRetry").hidden = (err && err.name) === "NoDecoder";
  document.getElementById("liveScannerTap").hidden = true;
  scannerHint("");
}

function stopStream() {
  clearTimeout(scan.timer);
  scan.timer = null;
  if (scan.stream) scan.stream.getTracks().forEach(t => t.stop());
  scan.stream = null;
  if (scan.video) {
    try { scan.video.pause(); } catch (e) { /* not playing */ }
    scan.video.srcObject = null;
  }
}

function closeLiveScanner() {
  scan.run += 1;      // anything still starting belongs to an old run and stops itself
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

// play() with a timeout: resolves "playing", "blocked" (the phone refused autoplay) or "timeout" (no answer).
function playWithTimeout(video, ms) {
  return new Promise(resolve => {
    let settled = false;
    const finish = (r) => { if (!settled) { settled = true; resolve(r); } };
    setTimeout(() => finish(video.readyState >= 2 && !video.paused ? "playing" : "timeout"), ms);
    let p;
    try { p = video.play(); } catch (e) { finish("blocked"); return; }
    if (p && p.then) p.then(() => finish("playing"), () => finish("blocked"));
    else finish(video.paused ? "blocked" : "playing");
  });
}

function decoder() {
  if (scan.reader) return scan.reader;
  const hints = new Map();
  hints.set(ZXing.DecodeHintType.POSSIBLE_FORMATS, [ZXing.BarcodeFormat.QR_CODE, ZXing.BarcodeFormat.CODE_128]);
  scan.reader = new ZXing.MultiFormatReader();
  scan.reader.setHints(hints);
  return scan.reader;
}

function scanLoop(run) {
  if (run !== scan.run || scan.done || !scan.stream) return;
  const v = scan.video;
  let wait = DECODE_EVERY_MS;
  if (v.readyState >= 2 && v.videoWidth) {
    const t0 = performance.now();
    const scale = Math.min(1, DECODE_MAX_WIDTH / v.videoWidth);
    const canvas = scanLoop.canvas || (scanLoop.canvas = document.createElement("canvas"));
    canvas.width = Math.round(v.videoWidth * scale);
    canvas.height = Math.round(v.videoHeight * scale);
    canvas.getContext("2d", { willReadFrequently: true }).drawImage(v, 0, 0, canvas.width, canvas.height);
    let text = null;
    try {
      const bmp = new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(new ZXing.HTMLCanvasElementLuminanceSource(canvas)));
      text = decoder().decode(bmp).getText();
    } catch (e) { /* nothing readable in this frame */ }
    scan.frames += 1;
    scan.lastMs = Math.round(performance.now() - t0);
    wait = Math.max(DECODE_EVERY_MS, scan.lastMs * 2);   // a slow phone gets more time between frames
    scannerStatus(`video playing ${v.videoWidth}x${v.videoHeight} · decoding: ${scan.frames} frames, last ${scan.lastMs} ms`);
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
      scannerHint(scan.opts.wrongKindHint || "That is not the right label.");
    }
  } else {
    scannerStatus(`camera started · waiting for video frames (readyState ${v.readyState})`);
  }
  scan.timer = setTimeout(() => scanLoop(run), wait);   // yield to the page between frames
}

function startDecoding(run) {
  document.getElementById("liveScannerTap").hidden = true;
  scannerHint("Point the camera at the label");
  scan.frames = 0;
  scanLoop(run);
}

async function tapToPlay() {
  const run = scan.run;
  const result = await playWithTimeout(scan.video, PLAY_TIMEOUT_MS);
  if (run !== scan.run) return;
  if (result === "playing") startDecoding(run);
  else scannerError({ name: "VideoPlayError", message: result === "blocked" ? "the phone blocked the video" : "no video after the tap" });
}

async function startCamera(deviceId) {
  const run = ++scan.run;
  stopStream();
  scan.done = false;
  document.getElementById("liveScannerError").hidden = true;
  document.getElementById("liveScannerRetry").hidden = true;
  document.getElementById("liveScannerTap").hidden = true;
  if (typeof ZXing === "undefined") { scannerError({ name: "NoDecoder" }); return; }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { scannerError({ name: "NoMediaDevices" }); return; }
  scannerHint("Starting the camera…");
  scannerStatus("asking for the camera");
  let stream;
  try {
    stream = await getCameraStream(deviceId || scan.deviceId);
  } catch (e) {
    if (run === scan.run) scannerError(e);
    return;
  }
  if (run !== scan.run) { stream.getTracks().forEach(t => t.stop()); return; }   // cancelled / switched meanwhile
  scan.stream = stream;
  const track = stream.getVideoTracks()[0];
  const settings = (track && track.getSettings && track.getSettings()) || {};
  scan.deviceId = settings.deviceId || scan.deviceId;
  scannerStatus(`camera started${track && track.label ? ": " + track.label : ""}`);
  const v = scan.video;
  v.srcObject = stream;
  const result = await playWithTimeout(v, PLAY_TIMEOUT_MS);
  if (run !== scan.run) return;
  navigator.mediaDevices.enumerateDevices().then(list => {
    scan.devices = list.filter(d => d.kind === "videoinput");
    const sw = document.getElementById("liveScannerSwitch");
    if (sw) sw.hidden = scan.devices.length < 2;
  }).catch(() => { /* no list: no switch button */ });
  if (result === "playing") {
    startDecoding(run);
  } else {
    // Low Power Mode / autoplay rules: the video only starts from a tap
    scannerHint("");
    scannerStatus(`camera started · video ${result === "blocked" ? "blocked by the phone" : "did not start"}: tap the button`);
    document.getElementById("liveScannerTap").hidden = false;
  }
}

function switchCamera() {
  const next = nextCamera(scan.devices, scan.deviceId);
  if (!next) return;
  scan.deviceId = next.deviceId;
  startCamera(next.deviceId);
}

// opts: { title, accept(raw) -> code | null, wrongKindHint, onResult(code) }
function openLiveScanner(opts) {
  try {  // created during the tap, so the beep is allowed later (iPhone)
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") audioCtx.resume();
  } catch (e) { audioCtx = null; }
  const ov = scannerOverlay();
  scan.opts = opts;
  document.getElementById("liveScannerTitle").textContent = opts.title || "Scan";
  ov.hidden = false;
  startCamera();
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
                     pickBackCamera, nextCamera, describeCameraError, playWithTimeout,
                     openLiveScanner, closeLiveScanner, scan, PLAY_TIMEOUT_MS };
}
