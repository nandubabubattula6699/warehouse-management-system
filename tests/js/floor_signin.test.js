// Floor sign-in helpers (app/static/floor_signin.js). Run: node --test tests/js/floor_signin.test.js
const test = require("node:test");
const assert = require("node:assert");
const fs = require("../../app/static/floor_signin.js");

test("30 minutes without a tap signs a floor worker out; an office login has no idle limit", () => {
  const min = 60000;
  assert.strictEqual(fs.idleExpired(0, 30 * min - 1, 30), false);
  assert.strictEqual(fs.idleExpired(0, 30 * min, 30), true);
  assert.strictEqual(fs.idleExpired(0, 24 * 60 * min, null), false);
});

test("heartbeat at most once a minute, only for floor sessions", () => {
  assert.strictEqual(fs.heartbeatDue(0, fs.HEARTBEAT_MS - 1, 30), false);
  assert.strictEqual(fs.heartbeatDue(0, fs.HEARTBEAT_MS, 30), true);
  assert.strictEqual(fs.heartbeatDue(0, fs.HEARTBEAT_MS * 100, null), false);
});

test("PIN pad: four digits at most, back and clear", () => {
  assert.strictEqual(["1", "2", "3", "4", "5"].reduce(fs.pinPress, ""), "1234");
  assert.strictEqual(fs.pinPress("123", "back"), "12");
  assert.strictEqual(fs.pinPress("", "back"), "");
  assert.strictEqual(fs.pinPress("123", "clear"), "");
  assert.strictEqual(fs.pinPress("12", "W"), "12");
});

test("a Bluetooth badge scan on the PIN pad is never tried as a PIN", () => {
  let typed = "", pin = "";
  for (const k of "W12345678901234567890") { typed += k; if (fs.pinKeyAllowed(typed)) pin = fs.pinPress(pin, k); }
  assert.strictEqual(pin, "");
  assert.ok(fs.pinKeyAllowed("1") && fs.pinKeyAllowed("1234"));
});

test("same worker keeps the list, another worker starts clean", () => {
  assert.strictEqual(fs.workerChange(null, 7), "first");
  assert.strictEqual(fs.workerChange(7, 7), "same");
  assert.strictEqual(fs.workerChange(7, 8), "other");
});
