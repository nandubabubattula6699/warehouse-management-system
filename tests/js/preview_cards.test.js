// Preview cards (app/static/preview_cards.js) and the /stock-scan card specs (app/static/stock_scan.js).
// Run: node --test tests/js/preview_cards.test.js (pytest runs it too: tests/test_move.py)
const test = require("node:test");
const assert = require("node:assert");
const pc = require("../../app/static/preview_cards.js");
const ss = require("../../app/static/stock_scan.js");

test("empty values are left out of a card, 0 is kept", () => {
  assert.deepStrictEqual(pc.cardFields([["A", ""], ["B", null], ["C", undefined], ["D", 0], ["E", "x"]]),
    [["D", "0"], ["E", "x"]]);
  assert.strictEqual(pc.fromTo(20, 12), "20 → 12");
  assert.strictEqual(pc.fromTo(8, 0, "row hidden"), "8 → 0 (row hidden)");
  for (const t of ["error", "warn", "info", "ok"]) assert.ok(pc.CARD_TONES[t], t);
});

test("count line card: difference with sign, warn when it goes down or needs an admin", () => {
  const x = { style: "VDA", color: "BLACK", size: "M", action: "SET", errors: [], before: 20, boxes_in: 0, loose: 4,
              in_boxes: 8, counted: 12, diff: -8, goes_down: true, big: false };
  const c = ss.lineCard(x, "count");
  assert.strictEqual(c.title, "VDA · BLACK · M");
  assert.strictEqual(c.badge, "set to count");
  assert.strictEqual(c.tone, "warn");
  assert.deepStrictEqual(c.fields.find(f => f[0] === "Difference"), ["Difference", "-8 ▼"]);
  const big = ss.lineCard({ ...x, diff: 24, goes_down: false, big: true }, "count");
  assert.strictEqual(big.tone, "warn");
  assert.deepStrictEqual(big.fields.find(f => f[0] === "Difference"), ["Difference", "+24 (admin)"]);
  const bad = ss.lineCard({ ...x, action: null, errors: ["Enter the count"], diff: null }, "count");
  assert.strictEqual(bad.tone, "error");
  assert.strictEqual(bad.badge, "fix");
});

test("map line card shows the row before → after; box card shows what happens", () => {
  const c = ss.lineCard({ style: "VDX", color: "PINK", size: "S", action: "NEW_ROW", errors: [], pcs_per_box: 6,
                          boxes: 3, quantity: 20, before: 0, after: 20 }, "map");
  assert.deepStrictEqual(c.fields, [["Pcs/box", 6], ["Boxes", 3], ["Qty", 20], ["Row", "0 → 20"]]);
  const b = ss.boxCard({ code: "LPN10000001", action: "MOVE", from: "R91-S1-L1", errors: [], pieces: 8,
                         summary: { mixed: false, style: "VDA", color: "BLACK", size_parts: ["M 8"], line_count: 1 } });
  assert.strictEqual(b.tone, "info");
  assert.strictEqual(b.badge, "move here");
  assert.deepStrictEqual(b.fields[1], ["Contents", "VDA · BLACK · M 8"]);
});

test("No loose pieces fills 0 (the person taps it)", () => {
  assert.strictEqual(ss.NO_LOOSE, "0");
});
