// Box card story helper, the same on the floor card (floor.js) and office Lookup (loc.js).
// Run: node --test tests/js/box_story.test.js
const test = require("node:test");
const assert = require("node:assert");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

// floor.js needs scanner.js globals; load both in one sandbox without a page.
function floorHelpers() {
  const sandbox = { module: { exports: {} }, console, URLSearchParams, setTimeout, clearTimeout };
  vm.createContext(sandbox);
  for (const f of ["scanner.js", "floor.js"]) {
    sandbox.module = { exports: {} };
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../../app/static", f), "utf8"), sandbox, { filename: f });
  }
  return sandbox.module.exports;
}
const loc = require("../../app/static/loc.js");
const vmFloor = floorHelpers();
// values made inside the sandbox -> plain values of this test (deepStrictEqual compares prototypes)
const floor = { boxStoryView: (d, full) => JSON.parse(JSON.stringify(vmFloor.boxStoryView(d, full))) };

const story = n => Array.from({ length: n }, (_, i) => ({ at: `2026-12-26 10:0${i}`, text: `step ${i + 1}` }));

for (const [name, h] of [["floor", floor], ["loc", loc]]) {
  test(`${name}: the card shows the newest 3, newest last; Full history shows all`, () => {
    const d = { story: story(5), story_shown: 3 };
    assert.deepStrictEqual(h.boxStoryView(d, false).lines, ["2026-12-26 10:02 · step 3", "2026-12-26 10:03 · step 4",
      "2026-12-26 10:04 · step 5"]);
    assert.strictEqual(h.boxStoryView(d, false).hidden, 2);
    assert.strictEqual(h.boxStoryView(d, true).lines.length, 5);
    assert.strictEqual(h.boxStoryView(d, true).hidden, 0);
    assert.deepStrictEqual(h.boxStoryView({}, false), { banner: [], lines: [], total: 0, hidden: 0 });
  });

  test(`${name}: an EMPTY box's banner says who, when, why, from where, and that the number is used up`, () => {
    const d = { story: story(2), used_up: { text: "Taken out by Ana · 2026-12-26 10:01 · Damaged · from R3-S5-L2 · 6 pcs",
      note: "This box number is used up and never used again." } };
    assert.deepStrictEqual(h.boxStoryView(d, false).banner, [
      "Taken out by Ana · 2026-12-26 10:01 · Damaged · from R3-S5-L2 · 6 pcs",
      "This box number is used up and never used again."]);
    assert.deepStrictEqual(h.boxStoryView({ story: [], used_up: { text: null, note: "used up" } }, false).banner,
      ["used up"]);
  });
}
