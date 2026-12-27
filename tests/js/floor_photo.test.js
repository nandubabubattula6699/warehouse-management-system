// Floor app, Add box "Photo" (app/static/floor_photo.js): what goes into the Style / Color fields.
const test = require("node:test");
const assert = require("node:assert");
const p = require("../../app/static/floor_photo.js");

test("good result fills style and color, no warning", () => {
  const r = p.photoFill({ available: true, style: "vdaw-045", color: "PINK", style_known: true, color_known: true });
  assert.deepStrictEqual(r, { ok: true, style: "VDAW-045", color: "PINK", warn: {}, message: "" });
});

test("unknown style is flagged, only while the field still holds it", () => {
  const r = p.photoFill({ available: true, style: "ZZ-9", color: "PINK", style_known: false, color_known: true });
  assert.deepStrictEqual(r.warn, { style: "ZZ-9" });
  assert.strictEqual(p.photoWarned(r.warn, "style", "zz-9 "), true);
  assert.strictEqual(p.photoWarned(r.warn, "style", "VDAW-045"), false);   // worker typed over it
  assert.strictEqual(p.photoWarned(r.warn, "color", "PINK"), false);
  assert.strictEqual(p.PHOTO_NOT_OURS, "not one of your styles - check");
});

test("not available / nothing read -> the message, nothing filled", () => {
  for (const d of [null, { available: false, message: "x" }, { available: true, style: "", color: "" }]) {
    assert.deepStrictEqual(p.photoFill(d), { ok: false, message: "Photo not available - type style and color" });
  }
});

test("photo is shrunk to a long side of 1568 px, never enlarged", () => {
  assert.deepStrictEqual(p.photoSize(4032, 3024), { w: 1568, h: 1176 });
  assert.deepStrictEqual(p.photoSize(3024, 4032), { w: 1176, h: 1568 });
  assert.deepStrictEqual(p.photoSize(800, 600), { w: 800, h: 600 });
});
