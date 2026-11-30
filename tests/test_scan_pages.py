"""Live camera scanner on the receipt and put-away pages (own <video> + getUserMedia, ZXing decodes QR + Code 128).

The browser part (camera, decoding) can't run here; this checks the pages are wired to it and runs the Node tests
(tests/js: scan rules, camera choice, error messages, the never-hang / Cancel behaviour) when Node is installed."""
import os
import re
import shutil
import subprocess

import pytest

from tests.conftest import ROOT

STATIC = os.path.join(ROOT, "app", "static")
LIB = "https://cdn.jsdelivr.net/npm/@zxing/library@0.21.3/umd/index.min.js"


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("page,buttons", [("receipt.html", ["lpnScanBtn"]), ("putaway.html", ["lpnScanBtn", "locScanBtn"])])
def test_pages_load_the_pinned_decoder(page, buttons):
    html = read(page)
    assert LIB in html and "jsQR" not in html and "html5-qrcode" not in html
    for b in buttons:
        assert f'id="{b}"' in html
    # the only camera-photo input left is the box photo ("Upload image"), never for scanning a label
    assert re.findall(r'<input id="(\w+)"[^>]*capture="environment"', html) == (["boxPhoto"] if page == "receipt.html" else [])


def test_video_element_plays_inline_on_iphone():
    js = read("receiving_common.js")
    for attr in ('setAttribute("playsinline"', 'setAttribute("muted"', 'setAttribute("autoplay"',
                 "video.muted = true", "video.playsInline = true", "playWithTimeout(v, PLAY_TIMEOUT_MS)"):
        assert attr in js, attr
    # attributes are set when the element is created, before the stream is attached
    assert js.index('setAttribute("playsinline"') < js.index("v.srcObject = stream")


def test_back_camera_soft_constraint_then_device_list_fallback():
    js = read("receiving_common.js")
    assert 'facingMode: { ideal: "environment" }' in js and "exact: \"environment\"" not in js
    assert "enumerateDevices()" in js and "pickBackCamera(cams)" in js
    assert "DecodeHintType.POSSIBLE_FORMATS" in js and "BarcodeFormat.QR_CODE" in js and "BarcodeFormat.CODE_128" in js


def test_errors_are_shown_and_camera_can_be_switched():
    js = read("receiving_common.js")
    assert "describeCameraError(err" in js and 'id = "liveScannerError"' in js
    assert "🔄 Switch" in js and "switchCamera()" in js and "Try again" in js
    assert "navigator.vibrate" in js and "createOscillator" in js          # vibrate + beep on a valid read


def test_scan_fields_accept_only_the_expected_kind_of_label():
    assert 'wireScanBox("lpnInput", "lpnScanBtn", onLpn, acceptLpn' in read("receipt.js")
    put = read("putaway.html")
    assert 'wireScanBox("lpnInput", "lpnScanBtn", onLpn, acceptLpn' in put
    assert 'wireScanBox("locInput", "locScanBtn", onLoc, acceptLocation' in put


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
@pytest.mark.parametrize("js_test", ["scan_rules.test.js", "live_scanner.test.js"])
def test_scanner_in_node(js_test):
    r = subprocess.run(["node", "--test", os.path.join("tests", "js", js_test)], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_never_waits_forever_and_decodes_in_a_throttled_loop():
    js = read("receiving_common.js")
    assert "playWithTimeout(v, PLAY_TIMEOUT_MS)" in js and "Tap to start camera" in js
    assert "setTimeout(() => scanLoop(run), wait)" in js and "DECODE_MAX_WIDTH" in js
    assert "scan.run += 1" in js and "stream.getTracks().forEach(t => t.stop())" in js
