// The scanner's browser flow (app/static/scanner.js) in a fake DOM: open -> read -> the overlay really closes, the
// camera stops, the decode loop stops, onResult runs once; a closed scanner never restarts the camera.
// Regression test for the iPhone "freeze" after a read: the overlay was hidden with the `hidden` attribute, which the
// overlay's Tailwind `flex` class overrides, so it stayed on screen (black, every button seemingly dead).
// Run: node --test tests/js/scanner_flow.test.js (pytest runs it too: tests/test_scanner.py)
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "app", "static", "scanner.js"), "utf8");
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function waitFor(cond, ms = 2000) {
  const end = Date.now() + ms;
  while (!cond()) {
    if (Date.now() > end) throw new Error("timed out");
    await sleep(5);
  }
}

function makeEnv(fetch) {
  const env = { reads: 0, cameraStarts: 0, tracks: [], text: "R8-S32-L2" };
  const ctx = {};
  class Node {
    constructor(tag) {
      Object.assign(this, { tagName: tag.toUpperCase(), children: [], style: {}, attrs: {}, listeners: {},
                            className: "", textContent: "", id: "", value: "" });
      if (tag === "video") Object.assign(this, { readyState: 4, videoWidth: 1280, videoHeight: 720, paused: false,
                                                 play: () => Promise.resolve() });
    }
    appendChild(c) {
      c.parentNode = this;
      this.children.push(c);
      if (c.tagName === "SCRIPT") setTimeout(() => { ctx.ZXingWASM = fakeDecoder; c.onload(); }, 0);
      return c;
    }
    append(...cs) { cs.forEach(c => this.appendChild(c)); }
    get firstChild() { return this.children[0]; }
    setAttribute(k, v) { this.attrs[k] = v; }
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
    fire(type) { (this.listeners[type] || []).forEach(fn => fn({ preventDefault() {} })); }
    getContext() { return { drawImage() {}, getImageData() { return {}; } }; }
  }
  const body = new Node("body"), head = new Node("head");
  const find = (n, id) => (n.id === id ? n : n.children.reduce((hit, c) => hit || find(c, id), null));
  const fakeDecoder = {
    prepareZXingModule: () => Promise.resolve(),
    readBarcodes: async () => {
      env.reads++;
      return [{ isValid: true, text: env.text, format: "QRCode", symbologyIdentifier: "]Q1" }];
    },
  };
  function fakeStream() {
    const track = { stopped: false, stop() { this.stopped = true; }, getSettings: () => ({ deviceId: "back" }),
                    getCapabilities: () => ({ focusMode: ["continuous"] }), applyConstraints: async () => {} };
    env.tracks.push(track);
    return { getTracks: () => [track], getVideoTracks: () => [track] };
  }
  Object.assign(ctx, {
    document: { body, head, createElement: tag => new Node(tag), getElementById: id => find(body, id) },
    navigator: { userAgent: "test", vibrate() {}, mediaDevices: {
      getUserMedia: async () => { env.cameraStarts++; return fakeStream(); },
      enumerateDevices: async () => [{ kind: "videoinput", deviceId: "back" }, { kind: "videoinput", deviceId: "front" }],
    } },
    performance, setTimeout, Promise, isSecureContext: true, console,
  });
  if (fetch) ctx.fetch = fetch;
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(SRC, ctx);
  env.Scanner = ctx.Scanner;
  env.fetch = ctx.fetch;
  env.$ = id => find(body, id);
  env.overlayShown = () => env.$("scannerOverlay").style.display !== "none";
  return env;
}

function openScanner(env) {
  const out = { results: [], cancelled: 0 };
  env.Scanner.open({ title: "Scan", accept: env.Scanner.acceptLocation,
                     onResult: (v, f) => out.results.push([v, f]), onCancel: () => out.cancelled++ });
  return out;
}

test("after a read the overlay closes, the camera and the decode loop stop, onResult runs once", async () => {
  const env = makeEnv();
  const out = openScanner(env);
  assert.strictEqual(env.overlayShown(), true);
  await waitFor(() => out.results.length === 1);
  assert.deepStrictEqual(out.results, [["R8-S32-L2", "QR"]]);
  assert.strictEqual(env.overlayShown(), false, "overlay must be hidden by inline style, not the hidden attribute");
  assert.ok(env.tracks.every(t => t.stopped), "camera stopped");
  const reads = env.reads;
  await sleep(40);
  assert.strictEqual(env.reads, reads, "decode loop stopped");
  assert.strictEqual(out.results.length, 1);
});

test("no page with the scanner can send a badge code in a URL", async () => {
  const sent = [];
  const env = makeEnv(url => { sent.push(url); return Promise.resolve("answer"); });
  await assert.rejects(env.fetch("/api/styles/W12345678901234567890"), /worker badge/);
  await assert.rejects(env.fetch({ url: "/api/styles?q=w12345678901234567890" }), /worker badge/);
  assert.strictEqual(await env.fetch("/api/styles/VDA"), "answer");
  assert.deepStrictEqual(sent, ["/api/styles/VDA"]);
});

test("a closed scanner ignores Switch camera, Type it and Cancel", async () => {
  const env = makeEnv();
  const out = openScanner(env);
  await waitFor(() => out.results.length === 1);
  const starts = env.cameraStarts, reads = env.reads;
  env.$("scannerSwitch").fire("click");
  env.$("scannerTyped").value = "R3-S5-L2";
  env.$("scannerTyped").parentNode.fire("submit");
  env.$("scannerCancel").fire("click");
  await sleep(40);
  assert.strictEqual(env.cameraStarts, starts, "camera not restarted");
  assert.strictEqual(env.reads, reads, "no decoding");
  assert.strictEqual(out.results.length, 1);
  assert.strictEqual(env.overlayShown(), false);
});

test("a wrong kind of code keeps the scanner open with a hint; Cancel closes it", async () => {
  const env = makeEnv();
  env.text = "012345678905";
  const out = openScanner(env);
  await waitFor(() => env.$("scannerHint").textContent !== "");
  assert.match(env.$("scannerHint").textContent, /not a location label/);
  assert.strictEqual(env.overlayShown(), true);
  assert.strictEqual(out.results.length, 0);
  env.$("scannerCancel").fire("click");
  assert.strictEqual(env.overlayShown(), false);
  assert.strictEqual(out.cancelled, 1);
  assert.ok(env.tracks.every(t => t.stopped));
});

test("the scanner opens again after a read (same overlay) and reads the next label", async () => {
  const env = makeEnv();
  const first = openScanner(env);
  await waitFor(() => first.results.length === 1);
  env.text = "https://wms.example.com/loc/W-SF-L1";            // old link QR
  const second = openScanner(env);
  assert.strictEqual(env.overlayShown(), true);
  await waitFor(() => second.results.length === 1);
  assert.deepStrictEqual(second.results, [["W-SF-L1", "QR"]]);
  assert.strictEqual(env.overlayShown(), false);
});

test("typing a code in the overlay works the same as a scan", async () => {
  const env = makeEnv();
  env.text = "not-a-label";                                   // the camera sees nothing useful
  const out = openScanner(env);
  env.$("scannerTyped").value = "r3-s5-l2";
  env.$("scannerTyped").parentNode.fire("submit");
  assert.deepStrictEqual(out.results, [["R3-S5-L2", "typed"]]);
  assert.strictEqual(env.overlayShown(), false);
});

test("scanner.js never shows or hides with the hidden attribute", () => {
  assert.ok(!/\.hidden\s*=/.test(SRC), "use show(node, on) (inline display) instead of .hidden");
});

test("handheld mode (floor app): the camera stays open, each new code is reported once, Close stops it", async (t) => {
  const env = makeEnv();
  const out = { results: [] };
  env.Scanner.open({ title: "Scanner", continuous: true, onResult: (v, f) => out.results.push([v, f]) });
  t.after(() => env.Scanner.close());                          // never leave the fake camera running
  assert.strictEqual(env.$("scannerCancel").textContent, "Close");
  await waitFor(() => out.results.length === 1);
  const reads = env.reads;
  await waitFor(() => env.reads > reads + 6);                 // still decoding the same label: no second report
  assert.deepStrictEqual(out.results, [["R8-S32-L2", "QR"]]);
  assert.strictEqual(env.overlayShown(), true);
  assert.ok(env.tracks.every(t => !t.stopped), "camera keeps running");

  const card = env.Scanner.card();
  card.textContent = "R8-S32-L2: 24 pcs";
  env.Scanner.showCard(true);
  assert.notStrictEqual(card.style.display, "none");

  env.text = "LPN10000001";                                    // the next label: reported right away
  await waitFor(() => out.results.length === 2);
  assert.deepStrictEqual(out.results[1], ["LPN10000001", "QR"]);
  env.$("scannerTyped").value = "LPN10000001";                 // typing always counts, even the same code
  env.$("scannerTyped").parentNode.fire("submit");
  assert.deepStrictEqual(out.results[2], ["LPN10000001", "typed"]);
  assert.strictEqual(env.overlayShown(), true);

  env.$("scannerCancel").fire("click");                        // Close
  assert.strictEqual(env.overlayShown(), false);
  assert.strictEqual(card.style.display, "none", "the card is hidden with the overlay");
  assert.ok(env.tracks.every(t => t.stopped), "camera stopped");
  const after = env.reads;
  await sleep(40);
  assert.strictEqual(env.reads, after, "decode loop stopped");
});

test("a normal scanner after handheld mode closes after one read again (and says Cancel)", async (t) => {
  const env = makeEnv();
  t.after(() => env.Scanner.close());
  env.Scanner.open({ title: "Scanner", continuous: true, onResult: () => {} });
  env.$("scannerCancel").fire("click");
  const out = openScanner(env);
  assert.strictEqual(env.$("scannerCancel").textContent, "Cancel");
  await waitFor(() => out.results.length === 1);
  assert.strictEqual(env.overlayShown(), false);
});
