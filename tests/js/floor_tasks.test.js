// Floor app F3 helpers (app/static/floor_tasks.js): Add box line checks, label accept rules, Map totals.
// Run: node --test tests/js/floor_tasks.test.js
const test = require("node:test");
const assert = require("node:assert");
Object.assign(global, require("../../app/static/scanner.js"));   // the page loads scanner.js first
const ft = require("../../app/static/floor_tasks.js");
const fl = require("../../app/static/floor.js");

test("a box line needs style, color, size and whole pcs above 0 (same rules as the server)", () => {
  assert.deepStrictEqual(ft.cleanBoxLine({ style: " vdaw-045 ", color: "pink", size: "m", qty: "6" }),
    { line: { style: "VDAW-045", color: "PINK", size: "M", qty: 6 }, errors: [] });
  assert.deepStrictEqual(ft.cleanBoxLine({ style: "EH  X 1", color: "BLUE", size: "OS", qty: 2 }).line.style, "EH X 1");
  const errs = raw => ft.cleanBoxLine(raw).errors;
  assert.deepStrictEqual(errs({ style: "", color: "", size: "", qty: "" }),
    ["Style is empty", "Color is empty", "Size is empty", "Pcs must be a whole number from 1 to 100000"]);
  for (const qty of ["0", "-1", "2.5", "abc", "", null, undefined, "100001", "1e3"]) {
    assert.strictEqual(ft.cleanBoxLine({ style: "VDA", color: "RED", size: "S", qty }).line, null, String(qty));
  }
  assert.strictEqual(ft.cleanBoxLine({ style: "VDA", color: "RED", size: "S", qty: "100000" }).line.qty, 100000);
});

test("all lines of a box: errors per line, twice-listed items, total", () => {
  const ok = ft.checkBoxLines([{ style: "VDA", color: "RED", size: "S", qty: "3" }, { style: "VDA", color: "RED", size: "M", qty: 4 }]);
  assert.deepStrictEqual([ok.errors, ok.total, ok.lines.length], [[], 7, 2]);
  const bad = ft.checkBoxLines([{ style: "VDA", color: "RED", size: "S", qty: "3" }, { style: "vda", color: "red", size: "s", qty: 1 },
                                { style: "VDB", color: "", size: "M", qty: 0 }]);
  assert.strictEqual(bad.errors.length, 2);
  assert.match(bad.errors[0], /^Line 2: VDA RED S is listed twice/);
  assert.match(bad.errors[1], /^Line 3: Color is empty; Pcs must be/);
  assert.deepStrictEqual([bad.lines, bad.total], [[], 0]);
  assert.deepStrictEqual(ft.checkBoxLines([]).errors, ["Add at least one line (style, color, size, pcs)."]);
});

test("camera accept rules: only Alexander labels of the right kind", () => {
  assert.deepStrictEqual(ft.acceptBlankLabel(" lpn10000001 "), { value: "LPN10000001" });
  for (const t of ["R3-S5-L2", "012345678905", "hello", "LPN1000000"]) {
    assert.match(ft.acceptBlankLabel(t).hint, /Not an Alexander box label/, t);
  }
  assert.deepStrictEqual(ft.acceptSpotLabel("https://x.example/loc/r91-s1-l1"), { value: "R91-S1-L1" });
  assert.match(ft.acceptSpotLabel("LPN10000001").hint, /box label\. Scan the spot/);
  assert.match(ft.acceptSpotLabel("VDA").hint, /Not an Alexander spot label/);
});

test("why a scanned box cannot be filled, in plain words", () => {
  assert.strictEqual(ft.fillRefusal({ code: "LPN10000001", state: "BLANK" }), null);
  assert.match(ft.fillRefusal({ code: "LPN10000001", state: "WAITING" }), /already filled \(waiting to be mapped\)/);
  assert.match(ft.fillRefusal({ code: "LPN10000001", state: "IN_STOCK", location: "R3-S5-L2" }), /already in stock at R3-S5-L2/);
  assert.match(ft.fillRefusal({ code: "LPN10000001", state: "VOID" }), /voided label/);
  assert.match(ft.fillRefusal(null), /not in the system/);
});

test("map totals, confirm text and what the spot has now", () => {
  const t = ft.mapTotals([{ code: "LPN10000001", pieces: 6 }, { code: "LPN10000002", pieces: 12 }]);
  assert.deepStrictEqual(t, { boxes: 2, pcs: 18 });
  assert.strictEqual(ft.confirmText("R91-S1-L1", t), "Add 2 boxes (18 pcs) to R91-S1-L1?");
  assert.strictEqual(ft.confirmText("R91-S1-L1", { boxes: 1, pcs: 6 }), "Add 1 box (6 pcs) to R91-S1-L1?");
  assert.strictEqual(ft.spotNowText({ empty: true }), "Empty: nothing recorded here.");
  assert.strictEqual(ft.spotNowText({ empty: false, pieces: 24, boxes: 2, missing: 1 }), "Has 24 pcs / 2 boxes (1 missing)");
});

test("scanner card for a waiting box says who filled it and when", () => {
  assert.strictEqual(fl.boxStateText("WAITING").label, "Waiting to be mapped");
  assert.match(fl.filledText("Ana Person", "2026-12-23T09:14:00+00:00"), /^Filled by Ana Person on .+/);
  assert.strictEqual(fl.filledText(null, null), "Filled");
});
