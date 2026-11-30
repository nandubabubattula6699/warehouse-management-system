"""Live camera scanner on the receipt and put-away pages (html5-qrcode, QR + Code 128, back camera).

The browser part (camera, decoding) can't run here; this checks the pages are wired to it and runs the scan-rule tests
(tests/js/scan_rules.test.js, node --test) when Node is installed."""
import os
import re
import shutil
import subprocess

import pytest

from tests.conftest import ROOT

STATIC = os.path.join(ROOT, "app", "static")
LIB = "https://cdn.jsdelivr.net/npm/html5-qrcode@2.3.8/html5-qrcode.min.js"


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("page,buttons", [("receipt.html", ["lpnScanBtn"]), ("putaway.html", ["lpnScanBtn", "locScanBtn"])])
def test_pages_load_the_pinned_live_scanner(page, buttons):
    html = read(page)
    assert LIB in html and "jsQR" not in html
    for b in buttons:
        assert f'id="{b}"' in html
    # the only camera-photo input left is the box photo ("Upload image"), never for scanning a label
    assert re.findall(r'<input id="(\w+)"[^>]*capture="environment"', html) == (["boxPhoto"] if page == "receipt.html" else [])


def test_scanner_reads_qr_and_code128_with_the_back_camera():
    js = read("receiving_common.js")
    assert "Html5QrcodeSupportedFormats.QR_CODE" in js and "Html5QrcodeSupportedFormats.CODE_128" in js
    assert 'facingMode: "environment"' in js and "decodeQrFromFile" not in js
    assert "navigator.vibrate" in js and "createOscillator" in js          # vibrate + beep on a valid read


def test_scan_fields_accept_only_the_expected_kind_of_label():
    assert 'wireScanBox("lpnInput", "lpnScanBtn", onLpn, acceptLpn' in read("receipt.js")
    put = read("putaway.html")
    assert 'wireScanBox("lpnInput", "lpnScanBtn", onLpn, acceptLpn' in put
    assert 'wireScanBox("locInput", "locScanBtn", onLoc, acceptLocation' in put


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
def test_scan_rules_in_node():
    r = subprocess.run(["node", "--test", os.path.join("tests", "js", "scan_rules.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
