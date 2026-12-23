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

function group(style, color, qtys, extra) {
  const g = ft.emptyGroup();
  g.style = style; g.color = color;
  Object.entries(qtys).forEach(([size, qty]) => { g.sizes.find(s => s.size === size).qty = String(qty); });
  (extra || []).forEach(([size, qty]) => g.sizes.push({ size, qty: String(qty), fixed: false }));
  return g;
}

test("size grid: XS S M L XL 2XL 3XL, empty sizes skipped, added sizes, pcs per box", () => {
  assert.deepStrictEqual(ft.emptyGroup().sizes.map(s => s.size), ["XS", "S", "M", "L", "XL", "2XL", "3XL"]);
  const r = ft.checkGrid([group(" vdaw-045 ", "pink", { XS: 1, S: 2, M: 3, L: 2, XL: 1, "2XL": 1, "3XL": 2 }, [["4xl", 1]])]);
  assert.deepStrictEqual(r.errors, []);
  assert.deepStrictEqual(r.lines.map(l => `${l.style} ${l.color} ${l.size} ${l.qty}`), [
    "VDAW-045 PINK XS 1", "VDAW-045 PINK S 2", "VDAW-045 PINK M 3", "VDAW-045 PINK L 2", "VDAW-045 PINK XL 1",
    "VDAW-045 PINK 2XL 1", "VDAW-045 PINK 3XL 2", "VDAW-045 PINK 4XL 1"]);
  assert.strictEqual(r.perBox, 13);
  assert.strictEqual(ft.batchSummary(r.perBox, 10), "13 pcs per box · 10 boxes · total 130 pcs");
  assert.strictEqual(ft.batchSummary(6, 1), "6 pcs per box · 1 box · total 6 pcs");
  assert.strictEqual(ft.savedText({ count: 10, pieces_per_box: 13, total: 130 }), "10 boxes saved · 13 pcs each · 130 total");
  assert.strictEqual(ft.gridPcs([group("A", "B", { S: 2, M: "x" }), group("C", "D", { L: "4" })]), 6);
});

test("size grid: mixed boxes and every error, nothing guessed", () => {
  const mixed = ft.checkGrid([group("VDA", "BLACK", { M: 6 }), group("EHX", "BLUE", { S: 2, L: 2 })]);
  assert.deepStrictEqual([mixed.errors, mixed.perBox, mixed.lines.length], [[], 10, 3]);
  const errs = groups => ft.checkGrid(groups).errors;
  assert.deepStrictEqual(errs([ft.emptyGroup()]), ["Style 1: Style is empty; Color is empty; enter the pcs of at least one size."]);
  assert.deepStrictEqual(errs([group("VDA", "", { M: 2 })]), ["VDA: Color is empty."]);
  assert.deepStrictEqual(errs([group("VDA", "RED", {})]), ["VDA RED: enter the pcs of at least one size."]);
  assert.match(errs([group("VDA", "RED", { M: 0 })])[0], /^VDA RED M: Pcs must be a whole number/);
  assert.match(errs([group("VDA", "RED", { M: "2.5" })])[0], /^VDA RED M: Pcs must be/);
  assert.match(errs([group("VDA", "RED", {}, [["", 3]])])[0], /^VDA RED \(no size\): Size is empty/);
  assert.match(errs([group("VDA", "RED", { M: 2 }), group("vda", "red", { M: 1 })])[0], /VDA RED M is entered twice/);
  assert.deepStrictEqual(errs([group("VDA", "RED", { M: 2 }), ft.emptyGroup()]), []);        // empty extra group ignored
});

test("same as last box: saved lines back into the grid", () => {
  const groups = ft.linesToGroups([{ style: "VDA", color: "RED", size: "M", qty: 3 }, { style: "VDA", color: "RED", size: "4XL", qty: 1 },
                                   { style: "EHX", color: "BLUE", size: "S", qty: 2 }]);
  assert.strictEqual(groups.length, 2);
  assert.strictEqual(groups[0].sizes.find(s => s.size === "M").qty, "3");
  assert.deepStrictEqual(groups[0].sizes.at(-1), { size: "4XL", qty: "1", fixed: false });
  assert.deepStrictEqual(ft.checkGrid(groups).lines.map(l => l.size), ["M", "4XL", "S"]);
  assert.deepStrictEqual(ft.linesToGroups(null).length, 1);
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
