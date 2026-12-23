// Lookup (/loc) box helpers (app/static/loc.js). Run: node --test tests/js/loc_box.test.js
const test = require("node:test");
const assert = require("node:assert");
const loc = require("../../app/static/loc.js");

const empty = { mixed: false, style: null, color: null, line_count: 0, size_parts: [], total: 0 };

test("blank, waiting and voided boxes say what they are, never 'empty box'", () => {
  assert.match(loc.boxWhereText({ state: "BLANK", location: null }), /^Blank label: nothing is recorded/);
  assert.match(loc.boxWhereText({ state: "WAITING", location: null }), /^Waiting to be mapped.*Not in stock/);
  assert.match(loc.boxWhereText({ state: "VOID", location: null }), /^Voided label/);
  assert.strictEqual(loc.boxWhereText({ state: "EMPTY", location: null }), "No location (empty box).");
  assert.strictEqual(loc.boxWhereText({ state: "MISSING", location: "R91-S1-L1", location_description: "Row 91" }),
    "Last seen at R91-S1-L1 · Row 91");
  assert.strictEqual(loc.boxHead(empty), "Nothing recorded in this box");
  assert.strictEqual(loc.boxHead({ ...empty, line_count: 1, style: "VDA", color: "BLACK" }), "VDA · BLACK");
});
