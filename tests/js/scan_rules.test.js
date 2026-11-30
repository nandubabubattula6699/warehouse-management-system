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

const { pickBackCamera, nextCamera, describeCameraError } = require("../../app/static/receiving_common.js");

test("camera choice: first back-facing by label, else the first camera; switch cycles", () => {
  const cams = [{ deviceId: "f", label: "Front Camera" }, { deviceId: "b1", label: "Back Ultra Wide Camera" },
                { deviceId: "b2", label: "camera2 0, facing back" }];
  assert.equal(pickBackCamera(cams).deviceId, "b1");
  assert.equal(pickBackCamera([{ deviceId: "x", label: "" }, { deviceId: "y", label: "" }]).deviceId, "x");  // no labels
  assert.equal(pickBackCamera([{ deviceId: "r", label: "Rückkamera" }]).deviceId, "r");
  assert.equal(pickBackCamera([]), null);
  assert.equal(nextCamera(cams, "b1").deviceId, "b2");
  assert.equal(nextCamera(cams, "b2").deviceId, "f");
  assert.equal(nextCamera(cams, "unknown").deviceId, "f");
  assert.equal(nextCamera([], "x"), null);
});

test("camera errors are shown as plain reasons, never a black screen", () => {
  const safari = { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Version/18.1 Mobile Safari/604.1", isSecureContext: true };
  const instagram = { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1) Instagram 350.0", isSecureContext: true };
  assert.match(describeCameraError({ name: "NotAllowedError" }, safari), /permission denied/i);
  assert.match(describeCameraError({ name: "NotAllowedError" }, instagram), /in-app browser/i);
  assert.match(describeCameraError({ name: "NoMediaDevices" }, instagram), /in-app browser/i);
  assert.match(describeCameraError({ name: "NoMediaDevices" }, { ...safari, isSecureContext: false }), /https/);
  assert.match(describeCameraError({ name: "NotFoundError" }, safari), /No camera found/);
  assert.match(describeCameraError({ name: "OverconstrainedError" }, safari), /No camera found/);
  assert.match(describeCameraError({ name: "NotReadableError" }, safari), /busy/);
  assert.match(describeCameraError({ name: "VideoPlayError", message: "The request is not allowed" }, safari), /could not play/);
  assert.match(describeCameraError({ name: "NoDecoder" }, safari), /could not load/);
  assert.equal(describeCameraError({ name: "TypeError", message: "boom" }, safari), "Camera error: TypeError: boom");
});
