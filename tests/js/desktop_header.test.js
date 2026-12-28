// Dashboard header (app/static/desktop_header.js): the user circle letter and when a whole menu is hidden.
const test = require("node:test");
const assert = require("node:assert");
const h = require("../../app/static/desktop_header.js");

test("circle shows the first letter of the name", () => {
  assert.strictEqual(h.headerInitial("Nandu Battula"), "N");
  assert.strictEqual(h.headerInitial("  ana "), "A");
  assert.strictEqual(h.headerInitial(""), "?");
  assert.strictEqual(h.headerInitial(null), "?");
});

test("a menu is hidden only when every item is hidden for this user", () => {
  assert.strictEqual(h.headerMenuEmpty([true, true, true]), true);     // e.g. Admin menu for a manager
  assert.strictEqual(h.headerMenuEmpty([false, true, true, true]), false);
  assert.strictEqual(h.headerMenuEmpty([]), true);
});
