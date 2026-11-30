// node --test tests/js/scan_rules.test.js : the scan rules of app/static/receiving_common.js (what the live scanner accepts).
const test = require("node:test");
const assert = require("node:assert/strict");
const { normalizeScanText, acceptLpn, acceptLocation } = require("../../app/static/receiving_common.js");

test("normalize: last path segment, trimmed, upper case", () => {
  assert.equal(normalizeScanText("  https://alexander-warehouse.up.railway.app/loc/r3-s5-l2/ "), "R3-S5-L2");
  assert.equal(normalizeScanText("lpn00000001"), "LPN00000001");
  assert.equal(normalizeScanText(null), "");
});

test("LPN: QR (number only), Code 128 and typed are accepted; anything else is ignored", () => {
  assert.equal(acceptLpn("LPN00000001"), "LPN00000001");
  assert.equal(acceptLpn(" lpn00000042\n"), "LPN00000042");
  for (const bad of ["LPN0001", "LPN000000011", "R3-S5-L2", "https://x/loc/R3-S5-L2", "", "PO-123"]) {
    assert.equal(acceptLpn(bad), null, bad);
  }
});

test("Location: shelf, ground, wall and special codes, as link (QR) or code (Code 128)", () => {
  for (const [raw, code] of [["https://alexander-warehouse.up.railway.app/loc/R3-S5-L2", "R3-S5-L2"],
                             ["R12-S34-L4", "R12-S34-L4"], ["r15-gf-l1", "R15-GF-L1"], ["R3-GB-L2", "R3-GB-L2"],
                             ["W-SB-L2", "W-SB-L2"], ["W-SF-L1", "W-SF-L1"], ["R-RECV", "R-RECV"]]) {
    assert.equal(acceptLocation(raw), code, raw);
  }
  for (const bad of ["LPN00000001", "R3-S5", "W-S12-L1", "R3-GX-L1", "P2-R3-S5-LV2", ""]) {
    assert.equal(acceptLocation(bad), null, bad);
  }
});
