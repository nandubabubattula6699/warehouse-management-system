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
