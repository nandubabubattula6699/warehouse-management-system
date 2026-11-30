// node --test tests/js/live_scanner.test.js : the live scanner never hangs (Low Power Mode case on iPhone Safari).
// A tiny fake page stands in for the browser: the camera stream starts, but video.play() never answers.
const test = require("node:test");
const assert = require("node:assert/strict");

function fakeElement(tag) {
  const e = {
    tagName: tag, children: [], attrs: {}, handlers: {}, style: {}, hidden: false, className: "", textContent: "",
    readyState: 0, paused: true, videoWidth: 0, videoHeight: 0, srcObject: null,
    setAttribute(k, v) { this.attrs[k] = v; }, appendChild(c) { this.children.push(c); if (c.id) byId[c.id] = c; return c; },
    addEventListener(k, f) { this.handlers[k] = f; }, click() { return this.handlers.click && this.handlers.click(); },
    pause() { this.paused = true; }, play() { return video_play(this); },
  };
  return new Proxy(e, { set(o, k, v) { o[k] = v; if (k === "id") byId[v] = o; return true; } });
}
const byId = {};
let video_play = () => new Promise(() => {});           // Low Power Mode: play() never settles
global.document = { body: fakeElement("body"), createElement: fakeElement, getElementById: (id) => byId[id] || null };
global.window = { isSecureContext: true, AudioContext: function () { return { state: "running", resume() {} }; } };
global.ZXing = {};                                       // decoder present (frames are never decoded in these tests)
const tracks = [];
let pendingCamera = null;
function stream() {
  const t = { label: "Back Camera", stopped: false, stop() { this.stopped = true; }, getSettings: () => ({ deviceId: "back" }) };
  tracks.push(t);
  return { getTracks: () => [t], getVideoTracks: () => [t] };
}
Object.defineProperty(global, "navigator", { configurable: true, value: {
  userAgent: "iPhone Safari",
  mediaDevices: {
    getUserMedia: () => pendingCamera ? pendingCamera.promise : Promise.resolve(stream()),
    enumerateDevices: () => Promise.resolve([{ kind: "videoinput", deviceId: "back", label: "Back Camera" },
                                             { kind: "videoinput", deviceId: "front", label: "Front Camera" }]),
  },
} });

const sc = require("../../app/static/receiving_common.js");
const tick = (ms) => new Promise(r => setTimeout(r, ms));

test("play() with a timeout: playing, blocked, or timeout; never waits forever", async () => {
  const v = (play, extra) => ({ readyState: 0, paused: true, play, ...extra });
  assert.equal(await sc.playWithTimeout(v(() => Promise.resolve()), 50), "playing");
  assert.equal(await sc.playWithTimeout(v(() => Promise.reject(new Error("NotAllowedError"))), 50), "blocked");
  assert.equal(await sc.playWithTimeout(v(() => { throw new Error("x"); }), 50), "blocked");
  assert.equal(await sc.playWithTimeout(v(() => new Promise(() => {})), 50), "timeout");
  assert.equal(await sc.playWithTimeout(v(() => new Promise(() => {}), { readyState: 4, paused: false }), 50), "playing");
});

test("Low Power Mode: video never plays -> 'Tap to start camera' shows, Cancel stops every camera track", async () => {
  sc.openLiveScanner({ title: "Scan the box label (LPN)", accept: (x) => x, onResult: () => {} });
  await tick(10);
  assert.equal(byId.liveScannerTap.hidden, true);                     // still trying to play
  assert.match(byId.liveScannerStatus.textContent, /camera started: Back Camera/);
  await tick(sc.PLAY_TIMEOUT_MS + 100);
  assert.equal(byId.liveScannerTap.hidden, false);                    // not frozen: the tap button is offered
  assert.match(byId.liveScannerStatus.textContent, /did not start: tap the button/);
  assert.equal(byId.liveScannerSwitch.hidden, false);                 // two cameras -> switch button
  byId.liveScannerCancel.click();
  assert.equal(byId.liveScannerOverlay.hidden, true);
  assert.ok(tracks.length >= 1 && tracks.every(t => t.stopped), "every camera track stopped");
  assert.equal(byId.liveScannerVideo.srcObject, null);
});

test("Tap to start: a tap that gets the video playing starts decoding", async () => {
  sc.openLiveScanner({ title: "Scan", accept: (x) => x, onResult: () => {} });
  await tick(sc.PLAY_TIMEOUT_MS + 100);
  assert.equal(byId.liveScannerTap.hidden, false);
  video_play = (vid) => { vid.paused = false; vid.readyState = 4; return Promise.resolve(); };   // the tap works
  await byId.liveScannerTap.click();
  assert.equal(byId.liveScannerTap.hidden, true);
  assert.equal(byId.liveScannerHint.textContent, "Point the camera at the label");
  byId.liveScannerCancel.click();
  assert.ok(tracks.every(t => t.stopped));
  video_play = () => new Promise(() => {});
});

test("Cancel while the camera is still starting: the late camera is stopped at once", async () => {
  let resolve;
  pendingCamera = { promise: new Promise(r => { resolve = r; }) };
  sc.openLiveScanner({ title: "Scan", accept: (x) => x, onResult: () => {} });
  await tick(10);
  byId.liveScannerCancel.click();                                    // Cancel works while waiting for the camera
  const late = stream();
  resolve(late);
  await tick(20);
  assert.equal(late.getTracks()[0].stopped, true);
  assert.equal(sc.scan.stream, null);
  pendingCamera = null;
});

test("controls sit above the video and take taps; the video ignores taps", () => {
  assert.equal(byId.liveScannerVideo.style.pointerEvents, "none");
  assert.equal(byId.liveScannerBar.style.pointerEvents, "auto");
  assert.match(byId.liveScannerBar.className, /z-20/);
  assert.equal(byId.liveScannerBar.children[0], byId.liveScannerCancel);
  assert.equal(byId.liveScannerVideo.attrs.playsinline, "");
  assert.equal(byId.liveScannerVideo.attrs.muted, "");
  assert.equal(byId.liveScannerVideo.muted, true);
});
