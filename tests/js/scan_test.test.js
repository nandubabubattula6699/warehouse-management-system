// /scan-test helpers (app/static/scan_test.js): matching reads to test-sheet codes, timing stats, scan box, CSV.
// Run: node --test tests/js/scan_test.test.js (pytest runs it too: tests/test_scan_test_js.py)
const test = require("node:test");
const assert = require("node:assert");
const st = require("../../app/static/scan_test.js");

const CODES = [
  { format: "QR", text: "QR-R8-S32-L2" }, { format: "Code 128", text: "C128-R8-S32-L2" },
  { format: "UPC-A", text: "012345678905" }, { format: "EAN-13", text: "4006381333931" },
  { format: "Code 39", text: "C39-R8-S32" }, { format: "GS1-128", text: "010950600013435210ABC123" },
  { format: "Code 128 (small)", text: "SMALL-128" },
  { format: "Label QR", text: "R8-S32-L2" }, { format: "Label Code 128", text: "R8-S32-L2" },
];

test("reads match the test codes in every form readers return", () => {
  // exact strings zxing-wasm 3.1.8 returned for the rendered test codes
  assert.strictEqual(st.matchTestCode("QR-R8-S32-L2", CODES, "QRCode"), "QR");
  assert.strictEqual(st.matchTestCode("0012345678905", CODES, "EAN13"), "UPC-A");      // UPC-A read as EAN-13
  assert.strictEqual(st.matchTestCode("012345678905", CODES, "upc_a"), "UPC-A");
  assert.strictEqual(st.matchTestCode("4006381333931", CODES, "ean_13"), "EAN-13");
  assert.strictEqual(st.matchTestCode("(01)09506000134352(10)ABC123", CODES, "Code128"), "GS1-128");  // HRI text
  assert.strictEqual(st.matchTestCode("]C1010950600013435210ABC123", CODES, "code_128"), "GS1-128");
  assert.strictEqual(st.matchTestCode("\u001d010950600013435210ABC123", CODES, "Code128"), "GS1-128");
  assert.strictEqual(st.matchTestCode("C39-R8-S32", CODES, "Code39"), "Code 39");
  // the label QR and label barcode hold the same value: the reader's format decides
  assert.strictEqual(st.matchTestCode("R8-S32-L2", CODES, "QRCode"), "Label QR");
  assert.strictEqual(st.matchTestCode("R8-S32-L2", CODES, "qr_code"), "Label QR");
  assert.strictEqual(st.matchTestCode("R8-S32-L2", CODES, "CODE_128"), "Label Code 128");
  assert.strictEqual(st.matchTestCode("something else", CODES, "QRCode"), null);
});

test("columns, stats and scan box", () => {
  assert.strictEqual(st.columnOf("Code 128 (small)"), "Small 128");
  assert.strictEqual(st.columnOf("Label QR"), "Label");
  assert.strictEqual(st.columnOf("GS1-128"), "GS1-128");
  assert.strictEqual(st.median([300, 100, 200]), 200);
  assert.strictEqual(st.percentile([10, 20, 30, 40, 50, 60, 70, 80, 90, 1000], 90), 90);
  assert.strictEqual(st.median([]), null);
  assert.deepStrictEqual(st.scanBoxRect(1280, 720), { x: 128, y: 180, w: 1024, h: 360 });
});

test("summary row and CSV", () => {
  const row = st.summarize({ when: "2026-12-09T10:00:00Z", reader: "b) zxing-wasm", device: "iPhone Safari",
    resolution: "1280x720", loadMs: 412.4, cameraMs: 900.2, firstReadMs: 350.6, decodeMs: [12, 14, 13],
    reads: [{ format: "QR", ms: 350 }, { format: "UPC-A", ms: 500 }, { format: null, ms: 900 }] });
  assert.strictEqual(row.scans, 3);
  assert.strictEqual(row.unknown, 1);
  assert.strictEqual(row.median_ms, 500);
  assert.strictEqual(row.decode_ms, 13);
  assert.deepStrictEqual([row.load_ms, row.camera_ms, row.first_read_ms], [412, 900, 351]);
  assert.ok(row.formats.QR && row.formats["UPC-A"] && !row.formats["GS1-128"]);
  const csv = st.toCsv([row, { ...row, reader: 'a "quoted", reader' }]).split("\r\n");
  assert.ok(csv[0].startsWith("when,reader,device,resolution,load_ms"));
  assert.ok(csv[0].endsWith("Code 39,GS1-128,Small 128,Label"));
  assert.ok(csv[2].includes('"a ""quoted"", reader"'));
  assert.ok(csv[1].includes(",yes,"));
});

test("device name is short and has no full user agent", () => {
  const ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1";
  assert.strictEqual(st.shortDevice(ua), "iPhone Safari");
  assert.match(st.shortDevice("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36"), /^Android 14 Chrome$/);
});
