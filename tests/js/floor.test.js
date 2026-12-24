// Floor app helpers (app/static/floor.js). Run: node --test tests/js/floor.test.js
const test = require("node:test");
const assert = require("node:assert");
Object.assign(global, require("../../app/static/scanner.js"));   // the page loads scanner.js first
const fl = require("../../app/static/floor.js");

test("identify: spot labels (plain and old link QR), box labels, products, styles, anything else", () => {
  const k = t => { const r = fl.classifyScan(t); return [r.kind, r.code]; };
  assert.deepStrictEqual(k("R8-S32-L2"), ["spot", "R8-S32-L2"]);
  assert.deepStrictEqual(k(" r3-gf-l1 "), ["spot", "R3-GF-L1"]);
  assert.deepStrictEqual(k("https://wms.example.com/loc/W-SF-L1"), ["spot", "W-SF-L1"]);
  assert.deepStrictEqual(k("R-RECV"), ["spot", "R-RECV"]);
  assert.deepStrictEqual(k("lpn10000001"), ["box", "LPN10000001"]);
  assert.deepStrictEqual(k("012345678905"), ["product", "012345678905"]);
  assert.deepStrictEqual(k("4006381333931"), ["product", "4006381333931"]);
  assert.deepStrictEqual(k("vdaw-045"), ["style", "VDAW-045"]);
  assert.deepStrictEqual(k("A12501"), ["style", "A12501"]);
  assert.deepStrictEqual(k("LPN1000000"), ["style", "LPN1000000"]);              // not 8 digits: searched as a style
  assert.deepStrictEqual(k("https://evil.example.com/?x=<script>"), ["unknown", "https://evil.example.com/?x=<script>"]);
  assert.deepStrictEqual(k("{\"a\":1}"), ["unknown", "{\"a\":1}"]);
  assert.deepStrictEqual(k("   "), ["empty", ""]);
  assert.strictEqual(fl.classifyScan("x".repeat(200)).kind, "unknown");
});

test("a worker badge is caught first and its code is dropped", () => {
  const code = "W12345678901234567890";
  for (const t of [code, code.toLowerCase(), ` ${code} `, "VDA" + code, code + "VDA", "W1234567890 1234567890", "https://x/loc/" + code]) {
    assert.deepStrictEqual(fl.classifyScan(t), { kind: "badge", code: "" }, t);
  }
  assert.strictEqual(fl.classifyScan("W1234567890").kind, "style");             // too short: a normal search
  assert.strictEqual(fl.classifyScan("W-SF-L1").kind, "spot");
});

test("box states in plain words", () => {
  const states = ["IN_STOCK", "MISSING", "BLANK", "WAITING", "EMPTY", "VOID"];
  const labels = states.map(s => fl.boxStateText(s, "R91-S1-L1").label);
  assert.deepStrictEqual(labels, ["In stock", "Missing", "Blank label", "Waiting to be mapped", "Empty", "Voided label"]);
  assert.match(fl.boxStateText("MISSING", "R91-S1-L1").text, /Last seen at R91-S1-L1/);
  assert.match(fl.boxStateText("WAITING").text, /Not in stock until it is mapped/);
  assert.match(fl.boxStateText("BLANK").text, /nothing recorded/);
  assert.strictEqual(fl.boxStateText("IN_STOCK", "R91-S1-L1").tone, "ok");
  assert.strictEqual(fl.boxStateText("SOMETHING_NEW").label, "SOMETHING_NEW");
});

test("style: where it is (all spots) and the total, biggest spot first", () => {
  const s = fl.styleSummary({ style: "VDA", items: [
    { location: "R3-S5-L2", warehouse_part: "PART_2", color: "BLACK", size: "M", quantity: 8 },
    { location: "R3-S5-L2", warehouse_part: "PART_2", color: "BLACK", size: "L", quantity: 4 },
    { location: "R91-S1-L1", warehouse_part: "PART_2", color: "PINK", size: "S", quantity: 20 },
  ] });
  assert.strictEqual(s.total, 32);
  assert.deepStrictEqual(s.spots.map(x => [x.location, x.pcs, x.lines]),
    [["R91-S1-L1", 20, ["PINK S 20"]], ["R3-S5-L2", 12, ["BLACK M 8", "BLACK L 4"]]]);
});

test("spot: pieces, boxes in stock and missing, styles", () => {
  const sum = (style, color, total) => ({ mixed: false, style, color, line_count: 1, total });
  const s = fl.spotSummary({ code: "R91-S1-L1", description: "Row 91", active: true, pieces: 30,
    items: [{ style: "VDA", color: "BLACK", quantity: 24 }, { style: "VDA", color: "BLACK", quantity: 6 }],
    boxes: [{ code: "LPN10000001", state: "IN_STOCK", summary: sum("VDA", "BLACK", 24) },
            { code: "LPN10000002", state: "MISSING", summary: { mixed: true, line_count: 3, total: 9 } }] });
  assert.deepStrictEqual([s.code, s.pcs, s.boxCount, s.missing, s.active], ["R91-S1-L1", 30, 1, 1, true]);
  assert.deepStrictEqual(s.styles, ["VDA · BLACK: 30 pcs"]);
  assert.deepStrictEqual(s.boxes.map(b => b.text), ["VDA · BLACK · 24 pcs", "MIXED · 3 lines · 9 pcs"]);
});

test("Bluetooth (keyboard-wedge) scanners type fast; people don't", () => {
  assert.strictEqual(fl.isFastEntry([0, 8, 16, 25, 33, 41, 50]), true);
  assert.strictEqual(fl.isFastEntry([0, 180, 350, 600, 790]), false);
  assert.strictEqual(fl.isFastEntry([0, 5, 10]), false);          // too short to tell
  assert.strictEqual(fl.isFastEntry([]), false);
});

test("scan card buttons open the floor flows (F3 / F4), not the office screens", () => {
  assert.deepStrictEqual(fl.actionTasks, { mapHere: "startMap", recount: "startRecount", move: "startMove", takeOut: "startTakeOut" });
});

test("F2 is read only: the page only makes GET requests", () => {
  const src = require("fs").readFileSync(require("path").join(__dirname, "..", "..", "app", "static", "floor.js"), "utf8");
  assert.ok(!/method\s*:/.test(src), "no POST / PUT / DELETE from the floor app in F2");
  assert.ok(!/innerHTML/.test(src), "textContent only");
});
