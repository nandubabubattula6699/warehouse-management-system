// /scan-test (admin only): compare barcode readers on this device. Read only: nothing is sent to the server.
// Readers a-c use this page's own camera pipeline (same video, same scan box); the paid SDKs d-f run their own camera
// view and only load when their key is set (keys come from /api/scan-test/config, never from this file).
// Every value from a scan is shown with textContent (never innerHTML).

// ---------------------------------------------------------------- pinned versions (all published 2+ weeks before use)
const ZXING_JS_URL = "https://cdn.jsdelivr.net/npm/@zxing/library@0.21.3/umd/index.min.js";   // the current reader
const ZXING_WASM_URL = "https://cdn.jsdelivr.net/npm/zxing-wasm@3.1.8/dist/iife/reader/index.js";

const COLUMNS = ["QR", "Code 128", "UPC-A", "EAN-13", "Code 39", "GS1-128", "Small 128", "Label"];
const COOLDOWN_MS = 800;          // after a read: beep, show it, then ready for the next one
const STORE_KEY = "scanTest.results.v1";

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/scan_test.test.js)
// Reader text -> comparable value: GS1 symbology identifier (]C1), GS separators and HRI parentheses removed.
function normalizeRead(text) {
  return String(text || "").replace(/^\]C1/, "").replace(/[\u001d()]/g, "").trim();
}

// Which test-sheet code was read. formatHint (the reader's own format name) only settles codes that share a value
// (the label QR and label barcode both hold R8-S32-L2). A 13-digit read starting with 0 is the UPC-A code.
function matchTestCode(text, testCodes, formatHint) {
  const t = normalizeRead(text);
  const hits = testCodes.filter(c => normalizeRead(c.text) === t ||
    (c.format === "UPC-A" && t.length === 13 && t[0] === "0" && t.slice(1) === c.text));
  if (hits.length <= 1) return hits.length ? hits[0].format : null;
  const isQr = /qr/i.test(String(formatHint || ""));
  const pick = hits.find(c => /QR/.test(c.format) === isQr);
  return (pick || hits[0]).format;
}

function columnOf(format) {
  if (format === "Code 128 (small)") return "Small 128";
  if (format === "Label QR" || format === "Label Code 128") return "Label";
  return COLUMNS.includes(format) ? format : null;
}

function percentile(values, p) {
  const v = values.filter(x => typeof x === "number" && isFinite(x)).sort((a, b) => a - b);
  if (!v.length) return null;
  const idx = Math.min(v.length - 1, Math.max(0, Math.ceil((p / 100) * v.length) - 1));
  return Math.round(v[idx]);
}
const median = values => percentile(values, 50);

// Centre scan box in video pixels: 80% wide, 50% high (fits a QR and a long Code 128).
function scanBoxRect(videoW, videoH) {
  const w = Math.round(videoW * 0.8), h = Math.round(videoH * 0.5);
  return { x: Math.round((videoW - w) / 2), y: Math.round((videoH - h) / 2), w, h };
}

// One summary row per session (what the results table and the CSV show).
function summarize(s) {
  const scanMs = s.reads.map(r => r.ms);
  const formats = {};
  COLUMNS.forEach(c => { formats[c] = false; });
  s.reads.forEach(r => { const c = columnOf(r.format); if (c) formats[c] = true; });
  return {
    when: s.when, reader: s.reader, device: s.device, resolution: s.resolution || "",
    load_ms: s.loadMs == null ? null : Math.round(s.loadMs),
    camera_ms: s.cameraMs == null ? null : Math.round(s.cameraMs),
    first_read_ms: s.firstReadMs == null ? null : Math.round(s.firstReadMs),
    scans: s.reads.length, unknown: s.reads.filter(r => !r.format).length,
    median_ms: median(scanMs), p90_ms: percentile(scanMs, 90),
    decode_ms: median(s.decodeMs || []), frames: (s.decodeMs || []).length, formats,
  };
}

function csvCell(v) {
  const t = v === null || v === undefined ? "" : String(v);
  return /[",\n\r]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
}

function toCsv(rows) {
  const head = ["when", "reader", "device", "resolution", "load_ms", "camera_ms", "first_read_ms", "scans", "unknown",
                "median_ms", "p90_ms", "decode_ms", "frames", ...COLUMNS];
  const lines = [head.map(csvCell).join(",")];
  rows.forEach(r => lines.push([...head.slice(0, 13).map(k => r[k]), ...COLUMNS.map(c => (r.formats[c] ? "yes" : ""))]
    .map(csvCell).join(",")));
  return lines.join("\r\n") + "\r\n";
}

function shortDevice(ua) {
  const s = String(ua || "");
  const m = s.match(/iPad|iPhone|Android [\d.]+|Windows NT [\d.]+|Mac OS X [\d_]+/);
  const b = s.match(/CriOS|EdgiOS|FxiOS|Edg|Chrome|Firefox|Safari/);
  return `${m ? m[0] : "device"} ${b ? b[0] : ""}`.trim();
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { normalizeRead, matchTestCode, columnOf, percentile, median, scanBoxRect, summarize, toCsv,
                     shortDevice, COLUMNS };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("readerSelect")) {
  let config = { readers: {}, test_codes: [] };
  let session = null;
  let audioCtx = null;
  const $ = id => document.getElementById(id);

  const loadScript = (url) => new Promise((resolve, reject) => {
    if (document.querySelector(`script[data-src="${url}"]`)) return resolve();
    const s = document.createElement("script");
    s.src = url;
    s.async = true;
    s.dataset.src = url;
    s.crossOrigin = "anonymous";
    s.onload = () => resolve();
    s.onerror = () => reject(new Error(`could not load ${url} (no internet?)`));
    document.head.appendChild(s);
  });

  // ------------------------------------------------------------ readers on this page's camera pipeline
  // decode(canvas) -> [{ text, format }]; frame policy: box (decode only the centre box), maxWidth, everyMs.
  const FRAME_READERS = {
    zxingjs: {
      label: "a) Current reader: ZXing JS 0.21.3",
      note: "Same settings as receiving today: QR + Code 128 only, whole frame scaled to 640 px, one frame every 200 ms.",
      frame: { box: false, maxWidth: 640, everyMs: 200 },
      async load() {
        await loadScript(ZXING_JS_URL);
        const hints = new Map();
        hints.set(ZXing.DecodeHintType.POSSIBLE_FORMATS, [ZXing.BarcodeFormat.QR_CODE, ZXing.BarcodeFormat.CODE_128]);
        this.reader = new ZXing.MultiFormatReader();
        this.reader.setHints(hints);
      },
      async decode(canvas) {
        try {
          const bmp = new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(new ZXing.HTMLCanvasElementLuminanceSource(canvas)));
          const r = this.reader.decode(bmp);
          return [{ text: r.getText(), format: String(ZXing.BarcodeFormat[r.getBarcodeFormat()]) }];
        } catch (e) { return []; }
      },
    },
    zxingwasm: {
      label: "b) zxing-wasm 3.1.8 (free)",
      note: "WebAssembly ZXing-C++: all six formats, centre box at up to 1280 px, decodes as fast as the device allows.",
      frame: { box: true, maxWidth: 1280, everyMs: 0 },
      async load() {
        await loadScript(ZXING_WASM_URL);
        await ZXingWASM.prepareZXingModule({ fireImmediately: true });   // WASM from jsDelivr (same pinned version)
        this.opts = { formats: ["QRCode", "Code128", "UPCA", "EAN13", "Code39"], tryHarder: true, maxNumberOfSymbols: 1 };
      },
      async decode(canvas) {
        const img = canvas.getContext("2d", { willReadFrequently: true }).getImageData(0, 0, canvas.width, canvas.height);
        const res = await ZXingWASM.readBarcodes(img, this.opts);
        return res.filter(r => r.isValid).map(r => ({ text: r.text, format: r.symbologyIdentifier === "]C1" ? "GS1-128" : r.format }));
      },
    },
    native: {
      label: "c) Built-in BarcodeDetector",
      note: "The browser's own reader (Android Chrome). Not available on iPhone / iPad.",
      frame: { box: true, maxWidth: 1280, everyMs: 0 },
      available: () => typeof window.BarcodeDetector !== "undefined",
      async load() {
        const wanted = ["qr_code", "code_128", "upc_a", "ean_13", "code_39"];
        const have = await window.BarcodeDetector.getSupportedFormats();
        this.formats = wanted.filter(f => have.includes(f));
        this.detector = new window.BarcodeDetector({ formats: this.formats });
      },
      async decode(canvas) {
        const res = await this.detector.detect(canvas);
        return res.map(r => ({ text: r.rawValue, format: r.format }));
      },
    },
  };
  // Paid SDKs: adapters in SDK_READERS (scan_test_sdks.js). Each loads only when its key is set.
  const SDK_LIST = [["scandit", "d) Scandit SparkScan"], ["strich", "e) STRICH"], ["dynamsoft", "f) Dynamsoft Barcode Reader"]];
  const SAME_FRAMES = { id: "same", label: "a + b + c on the same frames",
                        note: "Each frame's centre box (up to 1280 px) goes to every free reader in turn: decode time and hits per reader on identical images.",
                        frame: { box: true, maxWidth: 1280, everyMs: 0 } };

  // ------------------------------------------------------------ feedback, status, results store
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
  const status = t => { $("status").textContent = t || ""; };

  function loadResults() {
    try { return JSON.parse(localStorage.getItem(STORE_KEY) || "[]"); } catch (e) { return []; }
  }
  function saveResults(rows) {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(rows)); } catch (e) { /* private mode: table still shows */ }
  }
  let results = loadResults();

  function table(rows, cols) {
    const t = document.createElement("table");
    t.className = "w-full text-[11px] font-mono";
    const head = t.insertRow();
    cols.forEach(([label]) => { const th = document.createElement("th"); th.className = "text-left pr-2 text-slate-400"; th.textContent = label; head.appendChild(th); });
    rows.forEach(r => {
      const tr = t.insertRow();
      tr.className = "border-t border-slate-800";
      cols.forEach(([, get]) => { const td = tr.insertCell(); td.className = "pr-2 py-0.5 whitespace-nowrap"; td.textContent = get(r); });
    });
    return t;
  }
  const fmtMs = v => (v == null ? "-" : `${v}`);
  const resultCols = [
    ["reader", r => r.reader], ["device", r => r.device], ["camera", r => r.resolution],
    ["load", r => fmtMs(r.load_ms)], ["cam open", r => fmtMs(r.camera_ms)], ["1st read", r => fmtMs(r.first_read_ms)],
    ["scans", r => r.scans], ["median", r => fmtMs(r.median_ms)], ["p90", r => fmtMs(r.p90_ms)],
    ["decode", r => fmtMs(r.decode_ms)],
    ...COLUMNS.map(c => [c, r => (r.formats[c] ? "✓" : "")]),
  ];
  function renderResults() {
    const box = $("results");
    box.textContent = "";
    if (!results.length) { box.textContent = "No results yet."; return; }
    box.appendChild(table(results.slice().reverse(), resultCols));
  }

  // ------------------------------------------------------------ camera (pipeline readers a-c)
  async function openCamera(res) {
    const [w, h] = res.split("x").map(Number);
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: false, video: { facingMode: { ideal: "environment" }, width: { ideal: w }, height: { ideal: h } } });
    const track = stream.getVideoTracks()[0];
    let focus = "not offered";
    try {
      const caps = track.getCapabilities ? track.getCapabilities() : {};
      if (caps.focusMode && caps.focusMode.includes("continuous")) {
        await track.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
        focus = "continuous";
      }
    } catch (e) { focus = "could not set"; }
    return { stream, track, focus };
  }

  function playVideo(video, ms) {
    return new Promise(resolve => {
      let done = false;
      const finish = r => { if (!done) { done = true; resolve(r); } };
      setTimeout(() => finish(video.readyState >= 2 && !video.paused ? "playing" : "timeout"), ms);
      let p;
      try { p = video.play(); } catch (e) { finish("blocked"); return; }
      if (p && p.then) p.then(() => finish("playing"), () => finish("blocked")); else finish("playing");
    });
  }

  function placeBox(on) {
    const box = $("scanBox");
    box.hidden = !on;
    if (!on) return;
    box.style.left = "10%"; box.style.width = "80%"; box.style.top = "25%"; box.style.height = "50%";
  }

  function grab(video, frame, canvas) {
    const vw = video.videoWidth, vh = video.videoHeight;
    const r = frame.box ? scanBoxRect(vw, vh) : { x: 0, y: 0, w: vw, h: vh };
    const scale = Math.min(1, frame.maxWidth / r.w);
    canvas.width = Math.round(r.w * scale);
    canvas.height = Math.round(r.h * scale);
    canvas.getContext("2d", { willReadFrequently: true }).drawImage(video, r.x, r.y, r.w, r.h, 0, 0, canvas.width, canvas.height);
    return canvas;
  }

  // ------------------------------------------------------------ one session
  function onRead(text, readerFormat) {
    const s = session;
    if (!s || !s.armed) return;
    const now = performance.now();
    const format = matchTestCode(text, config.test_codes, readerFormat);
    if (s.firstReadMs == null) s.firstReadMs = now - s.tCamera;
    s.reads.push({ text, format, readerFormat: String(readerFormat || ""), ms: now - s.armedAt });
    feedback();
    const last = $("lastRead");
    last.textContent = `${format || "not a test code"} · ${text} · ${Math.round(now - s.armedAt)} ms`;
    last.className = "text-sm font-mono min-h-[1.5rem] " + (format ? "text-emerald-300" : "text-amber-300");
    s.armed = false;
    setTimeout(() => { if (session === s) { s.armed = true; s.armedAt = performance.now(); } }, COOLDOWN_MS);
    renderLive();
  }

  function sessionRows(s) {
    if (!s.subs) return [summarize(s)];
    return Object.values(s.subs).map(sub => summarize({ ...s, ...sub }));
  }

  function renderLive() {
    const box = $("live");
    box.textContent = "";
    if (session) box.appendChild(table(sessionRows(session), [resultCols[0], ...resultCols.slice(3)]));
  }

  // a + b + c on the same frames: one sub-session per reader; a hit counts per reader (no cooldown between readers).
  async function sameFramesLoop(s, readers) {
    const video = $("video"), canvas = document.createElement("canvas");
    let lastText = {};
    while (session === s) {
      if (video.readyState >= 2 && video.videoWidth) {
        grab(video, SAME_FRAMES.frame, canvas);
        for (const [id, r] of readers) {
          const sub = s.subs[id];
          const t0 = performance.now();
          let found = [];
          try { found = await r.decode(canvas); } catch (e) { found = []; }
          sub.decodeMs.push(performance.now() - t0);
          if (found.length) {
            const now = performance.now();
            const text = found[0].text;
            if (sub.firstReadMs == null) sub.firstReadMs = now - s.tCamera;
            if (lastText[id] !== text) {   // count each new code once per reader
              sub.reads.push({ text, format: matchTestCode(text, config.test_codes, found[0].format), ms: now - s.armedAt });
              lastText[id] = text;
              feedback();
              $("lastRead").textContent = `${r.label}: ${text}`;
            }
          }
        }
        if (Object.values(s.subs)[0].decodeMs.length % 10 === 0) renderLive();
        await new Promise(r => setTimeout(r, 0));
      } else {
        await new Promise(r => setTimeout(r, 50));
      }
    }
  }

  async function frameLoop(s, reader) {
    const video = $("video"), canvas = document.createElement("canvas");
    while (session === s) {
      if (video.readyState >= 2 && video.videoWidth) {
        const t0 = performance.now();
        let found = [];
        try { found = await reader.decode(grab(video, reader.frame, canvas)); } catch (e) { found = []; }
        const ms = performance.now() - t0;
        s.decodeMs.push(ms);
        if (s.decodeMs.length > 2000) s.decodeMs.shift();
        if (found.length) onRead(found[0].text, found[0].format);
        if (s.decodeMs.length % 10 === 0) {
          status(`${video.videoWidth}x${video.videoHeight} · focus ${s.focus} · ${s.decodeMs.length} frames · last decode ${Math.round(ms)} ms`);
        }
        await new Promise(r => setTimeout(r, Math.max(reader.frame.everyMs, 0)));
      } else {
        await new Promise(r => setTimeout(r, 50));
      }
    }
  }

  function newSession(id, label) {
    return { id, reader: label, when: new Date().toISOString(), device: shortDevice(navigator.userAgent),
             resolution: $("resSelect").value, reads: [], decodeMs: [], armed: false, armedAt: 0,
             tStart: performance.now(), tCamera: null, loadMs: null, cameraMs: null, firstReadMs: null, stop: null };
  }

  function arm(s) {
    s.tCamera = performance.now();
    s.cameraMs = s.tCamera - s.tStart;
    s.armed = true;
    s.armedAt = s.tCamera;
  }

  async function start() {
    if (session) return;
    try {  // created during the tap, so the beep is allowed later (iPhone)
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
    } catch (e) { audioCtx = null; }
    const id = $("readerSelect").value;
    const frameReader = id === "same" ? SAME_FRAMES : FRAME_READERS[id];
    const s = newSession(id, frameReader ? frameReader.label : SDK_LIST.find(x => x[0] === id)[1]);
    session = s;
    $("startBtn").disabled = true;
    $("stopBtn").disabled = false;
    $("lastRead").textContent = "";
    try {
      if (frameReader) await startFrameReader(s, frameReader);
      else await startSdkReader(s, id);
    } catch (e) {
      status(`Could not start: ${e && e.message ? e.message : e}`);
      await stop(false);
    }
  }

  async function startFrameReader(s, reader) {
    status("loading reader…");
    let group = null;
    if (reader === SAME_FRAMES) {
      group = Object.entries(FRAME_READERS).filter(([, r]) => !r.available || r.available());
      for (const [, r] of group) await r.load();
      s.subs = {};
      group.forEach(([id, r]) => { s.subs[id] = { reader: `${r.label} [same frames]`, reads: [], decodeMs: [], firstReadMs: null }; });
    } else {
      await reader.load();
    }
    s.loadMs = performance.now() - s.tStart;
    status("starting camera…");
    const cam = await openCamera(s.resolution);
    if (session !== s) { cam.stream.getTracks().forEach(t => t.stop()); return; }
    s.focus = cam.focus;
    const video = $("video");
    video.hidden = false;
    $("sdkView").hidden = true;
    video.srcObject = cam.stream;
    s.stop = () => { cam.stream.getTracks().forEach(t => t.stop()); video.srcObject = null; };
    placeBox(reader.frame.box);
    const played = await playVideo(video, 3000);
    const go = () => { arm(s); if (group) sameFramesLoop(s, group); else frameLoop(s, reader); };
    if (played === "playing") { go(); return; }
    const tap = $("tapBtn");
    tap.hidden = false;
    tap.onclick = async () => { tap.hidden = true; if ((await playVideo(video, 3000)) === "playing") go(); else status("The video did not start."); };
  }

  async function startSdkReader(s, id) {
    const sdk = (window.SDK_READERS || {})[id];
    const cfg = config.readers[id] || {};
    if (!cfg.enabled) throw new Error("no key set");
    if (!sdk) throw new Error("this reader is not set up yet");
    $("video").hidden = true;
    placeBox(false);
    const view = $("sdkView");
    view.hidden = false;
    view.textContent = "";
    status("loading SDK…");
    s.stop = await sdk.start({
      el: view, key: cfg.key, resolution: s.resolution,
      onLoaded: () => { s.loadMs = performance.now() - s.tStart; status("starting camera…"); },
      onCamera: () => { arm(s); status("camera running"); },
      onRead: (text, format) => onRead(text, format),
    });
  }

  async function stop(save = true) {
    const s = session;
    session = null;
    if (s && s.stop) { try { await s.stop(); } catch (e) { /* already stopped */ } }
    $("startBtn").disabled = false;
    $("stopBtn").disabled = true;
    $("tapBtn").hidden = true;
    placeBox(false);
    if (s && save && s.tCamera != null) {
      results.push(...sessionRows(s));
      saveResults(results);
      renderResults();
    }
    renderLive();
  }

  // ------------------------------------------------------------ set-up
  function fillReaders() {
    const sel = $("readerSelect");
    sel.textContent = "";
    Object.entries(FRAME_READERS).forEach(([id, r]) => {
      const o = document.createElement("option");
      o.value = id;
      const ok = !r.available || r.available();
      o.textContent = r.label + (ok ? "" : " (not on this device)");
      o.disabled = !ok;
      sel.appendChild(o);
    });
    const same = document.createElement("option");
    same.value = SAME_FRAMES.id;
    same.textContent = SAME_FRAMES.label;
    sel.appendChild(same);
    SDK_LIST.forEach(([id, label]) => {
      const o = document.createElement("option");
      o.value = id;
      const on = (config.readers[id] || {}).enabled;
      o.textContent = label + (on ? "" : " (no key set)");
      o.disabled = !on;
      sel.appendChild(o);
    });
    showNote();
  }
  function showNote() {
    const v = $("readerSelect").value;
    const r = v === "same" ? SAME_FRAMES : FRAME_READERS[v];
    const sdk = (window.SDK_READERS || {})[v];
    $("readerNote").textContent = r ? r.note
      : (sdk && sdk.note) || "Runs its own camera view. Trial key from the server settings.";
  }

  $("readerSelect").addEventListener("change", showNote);
  $("startBtn").addEventListener("click", start);
  $("stopBtn").addEventListener("click", () => stop(true));
  $("csvBtn").addEventListener("click", () => {
    const blob = new Blob([toCsv(results)], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `scan_test_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
  $("clearBtn").addEventListener("click", () => {
    if (!confirm("Clear all results on this device?")) return;
    results = [];
    saveResults(results);
    renderResults();
  });
  window.addEventListener("pagehide", () => { if (session) stop(true); });

  (async () => {
    try {
      const res = await fetch("/api/scan-test/config", { cache: "no-store" });
      if (res.ok) config = await res.json();
      else status("Could not load the reader settings.");
    } catch (e) { status("Could not load the reader settings."); }
    fillReaders();
    renderResults();
    if (!window.isSecureContext) status("This page needs HTTPS (or localhost) for the camera.");
  })();
}
