// /stock-scan page helpers (app/static/stock_scan.js). Run: node --test tests/js/stock_scan.test.js
// (pytest runs it too: tests/test_stock_scan.py)
const test = require("node:test");
const assert = require("node:assert");
const ss = require("../../app/static/stock_scan.js");

test("empty lines are dropped, partly filled lines go to the server as typed", () => {
  const blank = { style: " ", color: "", size: "", pcs_per_box: "", quantity: "" };
  const part = { style: "", color: "", size: "", pcs_per_box: "", quantity: "5" };
  const full = { style: " vdx ", color: "red", size: "m", pcs_per_box: "8", quantity: "16" };
  assert.deepStrictEqual(ss.stockLinesFrom([blank, part, full]), [
    { style: "", color: "", size: "", pcs_per_box: "", quantity: "5" },
    { style: "vdx", color: "red", size: "m", pcs_per_box: "8", quantity: "16" },
  ]);
});

test("differences show their sign", () => {
  assert.strictEqual(ss.signedDiff(3), "+3");
  assert.strictEqual(ss.signedDiff(-2), "-2");
  assert.strictEqual(ss.signedDiff(0), "0");
  assert.strictEqual(ss.signedDiff(null), "");
});

test("every server action has a label", () => {
  for (const a of ["ADD_TO_ROW", "NEW_ROW", "SET", "NO_CHANGE", "SET_ZERO_DEACTIVATE", "DEACTIVATE"]) {
    assert.ok(ss.ACTION_TEXT[a], a);
  }
});

test("Map lines carry the Boxes field only when the editor has one", () => {
  const withBoxes = { style: "vdx", color: "", size: "", pcs_per_box: "6", boxes: " 3 ", quantity: "20" };
  assert.deepStrictEqual(ss.stockLinesFrom([withBoxes]), [
    { style: "vdx", color: "", size: "", pcs_per_box: "6", quantity: "20", boxes: "3" }]);
  const onlyBoxes = { style: "", color: "", size: "", pcs_per_box: "", boxes: "2", quantity: "" };
  assert.strictEqual(ss.stockLinesFrom([onlyBoxes]).length, 1);   // partly filled: the server says what is missing
});

test("Qty = Boxes x Pcs/box only when both are whole numbers", () => {
  assert.strictEqual(ss.qtyFromBoxes("3", "6"), "18");
  assert.strictEqual(ss.qtyFromBoxes(" 2 ", "12"), "24");
  for (const [b, p] of [["", "6"], ["3", ""], ["0", "6"], ["2.5", "6"], ["-1", "6"], ["two", "6"]]) {
    assert.strictEqual(ss.qtyFromBoxes(b, p), null, `${b} x ${p}`);
  }
});

test("a scanned box joins the list once; other codes are refused", () => {
  let r = ss.addScannedBox([], "lpn10000001");
  assert.deepStrictEqual(r, { list: ["LPN10000001"], hint: "" });
  const again = ss.addScannedBox(r.list, "LPN10000001");
  assert.strictEqual(again.list, r.list);
  assert.match(again.hint, /already in the list/);
  r = ss.addScannedBox(r.list, "https://x/b/LPN10000002/");
  assert.deepStrictEqual(r.list, ["LPN10000001", "LPN10000002"]);
  for (const bad of ["R3-S5-L2", "LPN123", "LPN100000011", ""]) {
    const x = ss.addScannedBox(["LPN10000001"], bad);
    assert.deepStrictEqual(x.list, ["LPN10000001"]);
    assert.match(x.hint, /not a box label/);
  }
});

test("every box action has a label", () => {
  for (const a of ["ALREADY_HERE", "MOVE", "FOUND", "COUNTED"]) assert.ok(ss.BOX_ACTION_TEXT[a], a);
});
