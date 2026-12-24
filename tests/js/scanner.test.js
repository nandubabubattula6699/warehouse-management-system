// Shared scanner helpers (app/static/scanner.js): code normalising, location rule, format names, 2-read confirm.
// Run: node --test tests/js/scanner.test.js (pytest runs it too: tests/test_scanner.py)
const test = require("node:test");
const assert = require("node:assert");
const sc = require("../../app/static/scanner.js");

test("worker badges: accepted only as a whole code; found inside other text and inside URLs", () => {
  const code = "W00000000000000000042";
  assert.deepStrictEqual(sc.acceptBadge(` ${code.toLowerCase()} `), { value: code });
  for (const bad of ["", "LPN10000001", "R3-S5-L2", code + "1", code.slice(0, 20), "X" + code]) {
    const v = sc.acceptBadge(bad);
    assert.ok(!v.value && v.hint && !v.hint.includes("0000"), bad);
  }
  assert.ok(sc.urlHasBadge(`/api/styles/${code}`));
  assert.ok(sc.urlHasBadge(`/api/styles?q=vda%20${code.toLowerCase()}&limit=20`));
  assert.ok(sc.urlHasBadge("/api/styles?q=W0000000000%200000000042"));
  for (const ok of ["/api/boxes/lookup?q=LPN10000001", "/api/locations/lookup?q=W-SF-L1", "/api/styles/VDAW-045", "/x?q=%E0%A4%A", "", null]) {
    assert.ok(!sc.urlHasBadge(ok), String(ok));
  }
});

test("plain codes and old link QRs both give the location code", () => {
  assert.strictEqual(sc.normalizeScanText("R8-S32-L2"), "R8-S32-L2");
  assert.strictEqual(sc.normalizeScanText(" r8-s32-l2 "), "R8-S32-L2");
  assert.strictEqual(sc.normalizeScanText("https://wms.example.com/loc/R8-S32-L2"), "R8-S32-L2");
  assert.strictEqual(sc.normalizeScanText("https://wms.example.com/loc/R8-S32-L2/"), "R8-S32-L2");
});

test("only location labels are accepted; anything else gives a hint", () => {
  for (const ok of ["R3-S5-L2", "R14-GF-L1", "R2-GB-L3", "W-SF-L1", "W-SB-L2", "R-RECEIVING", "https://x/loc/W-SF-L1"]) {
    assert.ok(sc.acceptLocation(ok).value, ok);
  }
  for (const bad of ["012345678905", "LPN00000001", "R3-S5", "C128-R8-S32-L2", "", "R3-S5-L2-X"]) {
    const v = sc.acceptLocation(bad);
    assert.ok(!v.value && v.hint, bad);
  }
});

test("box labels: LPN + 8 digits only; Lookup takes a location or a box", () => {
  for (const ok of ["LPN10000001", " lpn10000001 ", "https://x/loc/LPN99999999"]) {
    assert.ok(sc.acceptBox(ok).value, ok);
    assert.ok(sc.acceptLocationOrBox(ok).value, ok);
  }
  for (const bad of ["LPN1000001", "LPN100000011", "R3-S5-L2", "012345678905", ""]) {
    const v = sc.acceptBox(bad);
    assert.ok(!v.value && v.hint, bad);
  }
  assert.strictEqual(sc.acceptLocationOrBox("R3-S5-L2").value, "R3-S5-L2");
  assert.ok(sc.acceptLocationOrBox("012345678905").hint);
  assert.ok(!sc.acceptLocation("LPN10000001").value);
});

test("format names", () => {
  assert.strictEqual(sc.formatName("QRCode"), "QR");
  assert.strictEqual(sc.formatName("Code128", "]C0"), "Code 128");
  assert.strictEqual(sc.formatName("Code128", "]C1"), "GS1-128");
  assert.strictEqual(sc.formatName("UPCA"), "UPC-A");
  assert.strictEqual(sc.formatName("EAN13"), "EAN-13");
  assert.strictEqual(sc.formatName("Code39"), "Code 39");
});

test("a read counts on the second sighting of the same text within the window", () => {
  const confirm = sc.makeConfirmer(1000);
  assert.strictEqual(confirm("R3-S5-L2", 0), false);
  assert.strictEqual(confirm("R3-S5-L2", 400), true);
  assert.strictEqual(confirm("R3-S5-L2", 500), false);     // starts again after a confirmed read
  assert.strictEqual(confirm("R3-S5-L3", 600), false);     // a different text starts again
  assert.strictEqual(confirm("R3-S5-L2", 700), false);
  assert.strictEqual(confirm("R3-S5-L2", 1800), false);    // too late: 1100 ms after the first
  assert.strictEqual(confirm("R3-S5-L2", 2500), true);
});

test("scan box is the centre 80% x 50%", () => {
  assert.deepStrictEqual(sc.scanBoxRect(1280, 720), { x: 128, y: 180, w: 1024, h: 360 });
});

test("the scanner loads only from this app's vendor folder", () => {
  assert.strictEqual(sc.SCANNER_VENDOR, "/static/vendor/zxing-wasm-3.1.8/");
});

test("handheld repeat guard: same code in view reported once, again after it was out of view, others at once", () => {
  const sc = require("../../app/static/scanner.js");
  const seen = sc.makeRepeatGuard(2500);
  assert.strictEqual(seen("A", 0), true);
  assert.strictEqual(seen("A", 1000), false);
  assert.strictEqual(seen("A", 3000), false);       // still in view: each sighting extends the quiet time
  assert.strictEqual(seen("B", 3100), true);
  assert.strictEqual(seen("A", 3200), true);        // a different code came in between
  assert.strictEqual(seen("A", 9000), true);        // out of view for longer than 2.5 s
});
