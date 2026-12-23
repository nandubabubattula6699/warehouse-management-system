// Label boxes page helpers (app/static/boxes.js). Run: node --test tests/js/boxes.test.js (pytest runs it too).
const test = require("node:test");
const assert = require("node:assert");
const bx = require("../../app/static/boxes.js");

const rows = [
  { id: 1, style: "VDBP-039", color: "CAMO", size: "M", pcs_per_box: 8, quantity: 20, boxed: 0, free: 20 },
  { id: 2, style: "VDBP-039", color: "CAMO", size: "L", pcs_per_box: null, quantity: 10, boxed: 4, free: 6 },
];

test("free pieces subtract the unsaved boxes on the page", () => {
  const free = bx.freeAfterPending(rows, [{ lines: [{ item_id: 1, qty: 8 }] }, { lines: [{ item_id: 1, qty: 2 }, { item_id: 2, qty: 6 }] }]);
  assert.deepStrictEqual(free, { 1: 10, 2: 0 });
});

test("whole row = one box takes every free piece, nothing when none are free", () => {
  assert.deepStrictEqual(bx.wholeRowBox(rows[0], 20), [{ lines: [{ item_id: 1, qty: 20 }] }]);
  assert.deepStrictEqual(bx.wholeRowBox(rows[0], 0), []);
});

test("split by pcs/box: full boxes only, the rest stays loose", () => {
  const s = bx.splitByPack(rows[0], 20);
  assert.strictEqual(s.boxes.length, 2);
  assert.ok(s.boxes.every(b => b.lines[0].qty === 8 && b.lines[0].item_id === 1));
  assert.strictEqual(s.loose, 4);
  assert.deepStrictEqual(bx.splitByPack(rows[1], 6), { boxes: [], loose: 6 });          // no pack size
  assert.deepStrictEqual(bx.splitByPack(rows[0], 5), { boxes: [], loose: 5 });          // less than one pack
});

test("mixed box from typed pieces: whole numbers, never more than free", () => {
  const free = { 1: 20, 2: 6 };
  assert.deepStrictEqual(bx.mixedBox(rows, { 1: "4", 2: " 6 " }, free).box, { lines: [{ item_id: 1, qty: 4 }, { item_id: 2, qty: 6 }] });
  assert.match(bx.mixedBox(rows, { 1: "", 2: "" }, free).error, /Type the pieces/);
  assert.match(bx.mixedBox(rows, { 2: "7" }, free).error, /only 6 pcs/);
  for (const bad of ["0", "-1", "2.5", "abc"]) assert.match(bx.mixedBox(rows, { 1: bad }, free).error, /whole pieces/, bad);
});

test("blank labels by number: single codes, ranges, links refused, duplicates once", () => {
  assert.deepStrictEqual(bx.expandBoxCodes("lpn10000001, LPN10000003..LPN10000005;LPN10000001"),
    { codes: ["LPN10000001", "LPN10000003", "LPN10000004", "LPN10000005"] });
  assert.deepStrictEqual(bx.expandBoxCodes("LPN10000008-LPN10000009").codes, ["LPN10000008", "LPN10000009"]);
  assert.match(bx.expandBoxCodes("LPN10000005..LPN10000001").error, /low to high/);
  assert.match(bx.expandBoxCodes("R91-S1-L1").error, /not a box number/);
  assert.match(bx.expandBoxCodes("LPN1000001").error, /not a box number/);
  assert.match(bx.expandBoxCodes("  ").error, /at least one/);
  assert.match(bx.expandBoxCodes("LPN10000001..LPN10001001").error, /At most 1000/);
  assert.strictEqual(bx.expandBoxCodes("LPN10000001..LPN10001000").codes.length, 1000);
});

test("exact numbers are shown as runs, gaps visible", () => {
  assert.strictEqual(bx.numberRuns(["LPN10000003", "LPN10000001", "LPN10000002", "LPN10000009"]),
    "LPN10000001–LPN10000003, LPN10000009");
  assert.strictEqual(bx.numberRuns(["LPN10000001"]), "LPN10000001");
});
