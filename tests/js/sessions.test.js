// Admin Sessions screen helpers (app/static/sessions.js). Run: node --test tests/js/sessions.test.js
const test = require("node:test");
const assert = require("node:assert");
const s = require("../../app/static/sessions.js");

test("how a session ended, in plain words, with the admin who did it", () => {
  assert.strictEqual(s.stateText({ state: "ACTIVE", user: "Ana", ended_by: null }), "Active");
  assert.strictEqual(s.stateText({ state: "TIMED_OUT", user: "Ana", ended_by: null }), "Timed out");
  assert.strictEqual(s.stateText({ state: "LOGOUT", user: "Ana", ended_by: "Ana" }), "Signed out");
  assert.strictEqual(s.stateText({ state: "SIGNED_OUT", user: "Ana", ended_by: "Bo" }), "Signed out by admin (Bo)");
  assert.strictEqual(s.stateText({ state: "NEW_ONE", user: "Ana" }), "NEW_ONE");
});

test("device and way of signing in", () => {
  assert.strictEqual(s.deviceText({ phone: "Phone 1", device: "iPhone · Safari" }), "Phone 1 · iPhone · Safari");
  assert.strictEqual(s.deviceText({ phone: null, device: "Windows PC · Chrome" }), "Windows PC · Chrome");
  assert.strictEqual(s.howText({ kind: "FLOOR", method: "BADGE" }), "Floor · Badge");
  assert.strictEqual(s.howText({ kind: "OFFICE", method: "PASSWORD" }), "Office · Password");
});
