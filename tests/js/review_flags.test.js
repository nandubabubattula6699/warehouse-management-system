// Dashboard "Needs review" (app/static/review_flags.js). Run: node --test tests/js/review_flags.test.js
const test = require("node:test");
const assert = require("node:assert");
const rf = require("../../app/static/review_flags.js");

test("recount flag: expected vs counted, each line, missing boxes", () => {
  const f = { kind: "RECOUNT", spot: "R3-S5-L2", expected: 20, counted: 4, difference: 16,
    lines: [{ style: "VDA", color: "BLACK", size: "M", expected: 20, counted: 4, diff: -16 }, { box: "LPN10000002", missing: true, pieces: 8 }] };
  assert.strictEqual(rf.reviewFlagTitle(f), "Recount R3-S5-L2: expected 20 pcs, counted 4 (differences 16 pcs)");
  assert.deepStrictEqual(rf.reviewFlagLines(f), ["VDA BLACK M: expected 20, counted 4 (-16)", "Box LPN10000002 not seen (now MISSING, 8 pcs)"]);
  assert.strictEqual(rf.reviewFlagLines({ ...f, lines: [{ style: "A", color: "B", size: "C", expected: 1, counted: 9, diff: 8 }] })[0], "A B C: expected 1, counted 9 (+8)");
});

test("take out flag: pcs taken, box, reason, order", () => {
  const f = { kind: "TAKE_OUT", spot: "R3-S5-L2", expected: 40, counted: 24,
    lines: [{ box: "LPN10000001", style: "VDA", color: "BLACK", size: "OS", qty: 16, reason: "Damaged", order: null }] };
  assert.strictEqual(rf.reviewFlagTitle(f), "Take out R3-S5-L2: 16 pcs taken (40 → 24)");
  assert.deepStrictEqual(rf.reviewFlagLines(f), ["LPN10000001: VDA BLACK OS 16 pcs · Damaged"]);
});
