// Location Lookup page (app.js): gender label, gender filter and pick sheet, Allbirds rows only.
// Run: node --test tests/js/lookup_gender.test.js (pytest runs it too: tests/test_lookup_gender.py)
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadApp() {
  const els = {};
  const el = id => (els[id] = els[id] || { id, value: "ALL", innerHTML: "", textContent: "", classList: { add() {}, remove() {} },
                                           addEventListener() {} });
  const ctx = {
    console,
    document: { readyState: "loading", addEventListener() {}, getElementById: el, querySelectorAll: () => [] },
    window: { print() { ctx.printed = true; }, currentWarehouseUser: { role: "STAFF" } },
    setTimeout, clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "..", "app", "static", "app.js"), "utf8"), ctx);
  return { ctx, els, el, run: code => vm.runInContext(code, ctx) };
}

const P1 = { style: "TR3M", line: "2", section: "1", level: "4", location: "Line 2 • Sec 1 • Lvl 4", color: "STANDARD",
             size: "9", warehouse_part: "PART_1", quantity: 10, pcs_per_box: 10, box_num: "1" };
const ITEMS = [
  { ...P1, id: 1, gender: "MEN" },
  { ...P1, id: 2, gender: "WOMEN" },
  { ...P1, id: 3, gender: null },
  { ...P1, id: 4, gender: "MEN", quantity: 5 },
  { id: 5, style: "VDBP-039", row_pos: "4", section: "21", level: "1", location: "Row 4 • Sec 21 • Lvl 1", color: "CAMO",
    size: "OS", warehouse_part: "PART_2", quantity: 8, gender: "MEN" },  // never shown for Part 2
];

test("label: Men / Women on Allbirds rows only, empty when not set", () => {
  const { ctx } = loadApp();
  assert.deepStrictEqual(ITEMS.map(i => ctx.itemGenderLabel(i)), ["Men", "Women", "", "Men", ""]);
  assert.strictEqual(ctx.itemGenderLabel({ warehouse_part: "PART_1", gender: "men" }), "Men");
  assert.strictEqual(ctx.itemGenderLabel({ warehouse_part: "PART_1", gender: "UNISEX" }), "");
});

test("filter: All keeps everything, Men / Women keep only those Allbirds rows", () => {
  const { ctx } = loadApp();
  const ids = sel => ctx.filterItemsByGender(ITEMS, sel).map(i => i.id);
  assert.deepStrictEqual(ids("ALL"), [1, 2, 3, 4, 5]);
  assert.deepStrictEqual(ids("Men"), [1, 4]);
  assert.deepStrictEqual(ids("Women"), [2]);
});

test("results table, filter and pick sheet use the gender; Men and Women are never merged", () => {
  const { ctx, el, run } = loadApp();
  ctx.__items = ITEMS;
  run("batchData = { found_styles: ['TR3M', 'VDBP-039'], items: __items, total_quantity: 38, total_records: 5, per_style: {} }");
  run("renderFilteredRows()");
  const rows = el("styleLocationTableBody").innerHTML;
  assert.strictEqual((rows.match(/>Men</g) || []).length, 2);
  assert.strictEqual((rows.match(/>Women</g) || []).length, 1);

  // Desktop: 9 cells per row; SIZE holds the size alone (never wraps), GENDER its own centered cell after it
  const trs = rows.split("</tr>").filter(s => s.includes("<td"));
  const cells = tr => tr.split("</td>").slice(0, -1).map(c => c.replace(/<[^>]*>/g, "").trim());
  assert.ok(trs.every(tr => cells(tr).length === 9));
  assert.deepStrictEqual(trs.map(tr => [cells(tr)[3], cells(tr)[4]]).sort(),
                         [["9", ""], ["9", "Men"], ["9", "Men"], ["9", "Women"], ["OS", ""]]);
  assert.ok(trs.every(tr => /<td class="[^"]*text-center[^"]*whitespace-nowrap[^"]*">\s*(9|OS)\s*<\/td>/.test(tr)));
  // Empty / loading rows span all 9 columns
  assert.match(ctx.getAlexanderEmptyStateHtml(true), /colspan="9"/);

  // Phone cards: one line "Size 9 · Women" ("Size OS" for Part 2, "Size 9" when not set)
  const cards = el("styleLocationMobileCards").innerHTML.match(/card-size-line[^>]*>([^<]*)</g)
    .map(s => s.replace(/^[^>]*>/, "").replace(/<$/, ""));
  assert.deepStrictEqual(cards.sort(), ["Size 9", "Size 9 · Men", "Size 9 · Men", "Size 9 · Women", "Size OS"]);

  el("filterGenderSelect").value = "Women";
  run("renderFilteredRows()");
  assert.strictEqual(el("filteredRowCount").textContent, "Showing 1 of 5 locations");

  el("filterGenderSelect").value = "ALL";
  run("triggerPrintPickSheet()");
  assert.ok(ctx.printed);
  const lines = el("printTableBody").innerHTML.split("</tr>").filter(s => s.includes("<td"));
  const cell = l => l.split("</td>")[5].replace(/<[^>]*>/g, "").trim();  // the Men / Women column
  // Same style / location / color / size: Men (10 + 5), Women, not set -> three lines; Part 2 empty
  assert.deepStrictEqual(lines.map(cell).sort(), ["", "", "Men", "Women"]);
  const men = lines.find(l => cell(l) === "Men");
  assert.match(men, />\s*15\s*</);
});
