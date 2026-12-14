// /move page helpers (app/static/move.js). Run: node --test tests/js/move.test.js (pytest runs it too: tests/test_move.py)
const test = require("node:test");
const assert = require("node:assert");
const mv = require("../../app/static/move.js");

test("a box joins the list once; links and lower case work; other codes are refused", () => {
  let r = mv.addBoxCode([], "https://x/b/lpn10000001/");
  assert.deepStrictEqual(r, { list: ["LPN10000001"], hint: "" });
  const again = mv.addBoxCode(r.list, "LPN10000001");
  assert.strictEqual(again.list, r.list);
  assert.match(again.hint, /already in the list/);
  for (const bad of ["R91-S1-L1", "LPN1", "", "LPN100000012"]) {
    const x = mv.addBoxCode(r.list, bad);
    assert.strictEqual(x.list, r.list);
    assert.match(x.hint, /not a box label/);
  }
});

test("one card per moved line, from → to, hidden and new rows marked", () => {
  const plan = { boxes: [
    { code: "LPN10000001", from: "R91-S1-L1", errors: [], moves: [
      { style: "VDA", color: "BLACK", size: "M", qty: 8, from: "R91-S1-L1", from_before: 8, from_after: 0,
        hides_row: true, to: "R92-S1-L1", to_before: 0, to_after: 8, new_row: true, pcs_per_box: 8 }] },
    { code: "LPN10000002", from: "R93-S1-L1", errors: ["This box is MISSING (last recorded at R93-S1-L1)."], moves: [] },
    { code: "LPN10000003", from: "R91-S2-L1", errors: [], moves: [] },
  ] };
  const [line, bad, only] = mv.moveCards(plan);
  assert.strictEqual(line.title, "LPN10000001 · VDA · BLACK · M");
  assert.strictEqual(line.badge, "8 pcs");
  assert.strictEqual(line.tone, "warn");
  assert.deepStrictEqual(line.fields.slice(0, 2), [
    ["From R91-S1-L1", "8 → 0 (row hidden)"], ["To R92-S1-L1", "0 → 8 (new row)"]]);
  assert.strictEqual(bad.tone, "error");
  assert.match(bad.errors[0], /MISSING/);
  assert.strictEqual(only.badge, "box only");
});
