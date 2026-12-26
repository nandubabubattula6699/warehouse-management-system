// Activity report helpers (app/static/activity.js). Run: node --test tests/js/activity.test.js
const test = require("node:test");
const assert = require("node:assert");
const a = require("../../app/static/activity.js");

test("the query keeps only filled-in filters; dates only for a date range", () => {
  assert.strictEqual(a.buildQuery({ preset: "today", from: "2026-01-01", to: "2026-01-02" }), "preset=today");
  assert.strictEqual(a.buildQuery({}), "preset=today");
  assert.strictEqual(a.buildQuery({ preset: "range", from: "2026-01-01", to: "2026-01-31", user: "3", spot: " R93 ",
    style: "", device: "line1-zebra" }), "preset=range&from=2026-01-01&to=2026-01-31&user=3&spot=R93&device=line1-zebra");
  assert.strictEqual(a.buildQuery({ preset: "7d", style: "VDAW 045" }, { page: 2, size: 50 }),
    "preset=7d&style=VDAW+045&page=2&size=50");
  assert.strictEqual(a.buildQuery({ preset: "yesterday", user: null, spot: undefined }), "preset=yesterday");
});

test("period, pager and signed quantities", () => {
  assert.strictEqual(a.periodText({ preset: "today", from: "2026-12-26", to: "2026-12-26" }), "Today: 2026-12-26 (California time)");
  assert.strictEqual(a.periodText({ preset: "7d", from: "2026-12-20", to: "2026-12-26" }),
    "Last 7 days: 2026-12-20 to 2026-12-26 (California time)");
  assert.strictEqual(a.pagerText(1, 50, 0), "No rows");
  assert.strictEqual(a.pagerText(1, 50, 120), "Rows 1-50 of 120");
  assert.strictEqual(a.pagerText(3, 50, 120), "Rows 101-120 of 120");
  assert.strictEqual(a.pageCount(50, 120), 3);
  assert.strictEqual(a.pageCount(50, 0), 1);
  assert.deepStrictEqual([a.signed(5), a.signed(-3), a.signed(0)], ["+5", "-3", "0"]);
});

test("tiles show every summary number", () => {
  const tiles = a.tileList({
    spots: { added: 9, switched_off: 1, switched_on: 2 }, blank_labels: { printed: 30, reprinted: 1 },
    filled: { events: 3, boxes: 3, pcs: 28 }, mapped: { events: 3, boxes: 3, pcs: 28 },
    moved: { events: 2, boxes: 1, pcs: 12 },
    taken_out: { by_reason: { "Picked for order": 10, Damaged: 6, "Return to vendor": 0, Correction: 0 }, pcs: 16,
      boxes_emptied: 2, other_stock_out: 3 },
    recounts: { count: 1, difference_pcs: 12, boxes_missing: 1, boxes_found: 0 },
    review_flags: { opened: 1, reviewed: 0 },
  });
  const by = Object.fromEntries(tiles.map(t => [t.label, t]));
  assert.strictEqual(by["Spots added"].value, 9);
  assert.strictEqual(by["Spots added"].sub, "switched off 1 · on 2");
  assert.strictEqual(by["Blank labels printed"].sub, "reprinted 1");
  assert.deepStrictEqual([by["Boxes filled"].value, by["Boxes filled"].sub], [3, "28 pcs"]);
  assert.deepStrictEqual([by["Pcs taken out"].value, by["Pcs taken out"].sub], [16, "Picked for order 10 · Damaged 6"]);
  assert.strictEqual(by["Boxes moved"].value, 1);
  assert.strictEqual(by["Recounts"].sub, "difference 12 pcs · missing 1 · found 0");
  assert.strictEqual(by["Review flags opened"].sub, "reviewed 0");
  assert.strictEqual(by["Other stock out"].value, 3);
});
