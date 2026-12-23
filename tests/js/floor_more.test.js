// Floor app F4 helpers (app/static/floor_more.js): Take out, Recount (blind), Move.
// Run: node --test tests/js/floor_more.test.js
const test = require("node:test");
const assert = require("node:assert");
Object.assign(global, require("../../app/static/scanner.js"));   // the page loads scanner.js first
const fm = require("../../app/static/floor_more.js");

test("take out reasons, and what still blocks the button", () => {
  assert.deepStrictEqual(fm.TAKE_OUT_REASONS.map(r => r.label), ["Picked for order", "Damaged", "Return to vendor", "Correction"]);
  const list = [{ code: "LPN10000001", pieces: 8 }];
  assert.strictEqual(fm.takeOutBlocker([], "DAMAGED", ""), "Scan at least one box.");
  assert.strictEqual(fm.takeOutBlocker(list, null, ""), "Choose a reason.");
  assert.strictEqual(fm.takeOutBlocker(list, "PICKED", "  "), "Enter the order #.");
  assert.strictEqual(fm.takeOutBlocker(list, "PICKED", "SO-1"), null);
  assert.strictEqual(fm.takeOutBlocker(list, "CORRECTION", ""), null);
});

test("take out totals (whole boxes and some pcs) and the confirm text", () => {
  const list = [{ code: "A", pieces: 8, some: null }, { code: "B", pieces: 10, some: [{ line_no: 1, qty: 2 }, { line_no: 2, qty: 1 }] }];
  assert.deepStrictEqual(fm.takeTotals(list), { boxes: 2, pcs: 11 });
  assert.strictEqual(fm.takeConfirmText({ boxes: 2, pcs: 11 }, "PICKED", " SO-123 "), "Take out 2 boxes (11 pcs) for order SO-123?");
  assert.strictEqual(fm.takeConfirmText({ boxes: 1, pcs: 8 }, "RTV", ""), "Take out 1 box (8 pcs) for Return to vendor?");
});

test("some pcs: never more than the box has, whole numbers only", () => {
  const lines = [{ line_no: 3, style: "VDA", color: "BLACK", size: "M", qty: 6 }, { line_no: 4, style: "VDA", color: "BLACK", size: "L", qty: 4 }];
  assert.deepStrictEqual(fm.somePcs(lines, { 3: "2", 4: "" }), { lines: [{ line_no: 3, qty: 2 }], errors: [] });
  assert.match(fm.somePcs(lines, { 3: "7" }).errors[0], /only 6 pcs in this box/);
  assert.match(fm.somePcs(lines, { 3: "1.5" }).errors[0], /whole number/);
  assert.deepStrictEqual(fm.somePcs(lines, { 3: "0" }).errors, ["Enter the pcs to take out of at least one line."]);
});

test("recount: every row needs its loose pcs (0 allowed), whole numbers", () => {
  const rows = [{ id: 1, style: "VDA", color: "BLACK", size: "M" }, { id: 2, style: "VDA", color: "BLACK", size: "L" }];
  assert.deepStrictEqual(fm.looseCounts(rows, { 1: "0", 2: " 5 " }), { counts: [{ item_id: 1, counted: 0 }, { item_id: 2, counted: 5 }], missing: [], errors: [] });
  assert.deepStrictEqual(fm.looseCounts(rows, { 1: "3" }).missing, ["VDA BLACK L"]);
  assert.match(fm.looseCounts(rows, { 1: "-1", 2: "x" }).errors[0], /whole number/);
});

test("box or spot labels only; move confirm text", () => {
  assert.deepStrictEqual(fm.acceptBoxOrSpot("lpn10000001"), { value: "LPN10000001" });
  assert.deepStrictEqual(fm.acceptBoxOrSpot("https://x.example/loc/r3-s5-l2"), { value: "R3-S5-L2" });
  assert.match(fm.acceptBoxOrSpot("VDA").hint, /Not an Alexander label/);
  assert.strictEqual(fm.moveConfirmText({ boxes: 3, pcs: 24 }, "R91-S1-L1"), "Move 3 boxes (24 pcs) to R91-S1-L1?");
});
