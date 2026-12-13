"""Shared camera scanner (app/static/scanner.js) and its self-hosted zxing-wasm files; /loc Scan button."""
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

import pytest
import segno

from app.location_labels import parse_code
from tests.conftest import ROOT

STATIC = pathlib.Path(ROOT) / "app" / "static"
VENDOR = STATIC / "vendor" / "zxing-wasm-3.1.8"
# Unchanged files from the npm package zxing-wasm@3.1.8 (dist/iife/reader/index.js, dist/reader/zxing_reader.wasm).
VENDOR_SHA256 = {
    "zxing_reader.iife.js": "7eae17ea3809796ea13b63d175a404dcea1e2f737697e90656fb374b16583758",
    "zxing_reader.wasm": "8451d7fe72f3d8e9ced56c7b6805e8bab88a0c218bfcd25c47c0a999e8188f3d",
}
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def test_vendored_files_are_the_published_ones():
    for name, sha in VENDOR_SHA256.items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == sha, name


def test_scanner_uses_no_cdn():
    text = (STATIC / "scanner.js").read_text(encoding="utf-8")
    assert not re.search(r"jsdelivr|unpkg|cdnjs|loadScript\(\s*[\"']http", text)
    assert 'const SCANNER_VENDOR = "/static/vendor/zxing-wasm-3.1.8/"' in text


def test_vendor_files_are_served_with_the_right_types(anon):
    r = anon.get("/static/vendor/zxing-wasm-3.1.8/zxing_reader.wasm")
    assert r.status_code == 200 and r.headers["content-type"] == "application/wasm"   # streaming compile needs it
    assert r.content[:4] == b"\0asm"
    r = anon.get("/static/vendor/zxing-wasm-3.1.8/zxing_reader.iife.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]


def test_location_rule_matches_the_server():
    js = (STATIC / "scanner.js").read_text(encoding="utf-8")
    pattern = re.compile(re.search(r"const LOCATION_PATTERN = /(.+)/;", js).group(1))
    samples = ["R3-S5-L2", "R14-S36-L4", "R3-GF-L1", "R3-GB-L2", "W-SF-L1", "W-SB-L2", "R-RECEIVING", "R-DAMAGE",
               "R3-S5", "R3-GX-L1", "W-SX-L1", "LPN00000001", "012345678905", "R3-S5-L2-X", "R-", "X3-S5-L2"]
    for code in samples:
        assert bool(pattern.match(code)) == (parse_code(code) is not None), code


def test_loc_page_has_the_scan_button(admin):
    html = admin.get("/loc").text
    assert 'id="cameraBtn"' in html and "/static/scanner.js" in html


@needs_node
def test_scanner_helpers_js():
    r = subprocess.run(["node", "--test", "tests/js/scanner.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@needs_node
def test_scanner_flow_closes_after_a_read_js():
    """Browser flow in a fake DOM: after a read the overlay really closes and the camera / decode loop stop."""
    r = subprocess.run(["node", "--test", "--test-timeout=10000", "tests/js/scanner_flow.test.js"], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


@needs_node
def test_vendored_reader_decodes_label_qrs(tmp_path):
    """The vendored WASM reads a new label QR (plain code) and an old one (link) and scanner.js accepts both."""
    files = []
    for i, data in enumerate(["R8-S32-L2", "https://wms.example.com/loc/W-SF-L1"]):
        f = tmp_path / f"{i}.png"
        segno.make_qr(data, error="m").save(str(f), kind="png", scale=6, border=4)
        files.append(str(f))
    r = subprocess.run(["node", "tests/js/decode_png.js", *files], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    reads = [json.loads(line) for line in r.stdout.splitlines()]
    assert reads == [{"text": "R8-S32-L2", "format": "QR"},
                     {"text": "https://wms.example.com/loc/W-SF-L1", "format": "QR"}]
    check = ("const s=require('./app/static/scanner.js');"
             "console.log(JSON.stringify(process.argv.slice(1).map(t=>s.acceptLocation(t).value)))")
    r = subprocess.run(["node", "-e", check, *[x["text"] for x in reads]], cwd=ROOT, capture_output=True, text=True)
    assert json.loads(r.stdout) == ["R8-S32-L2", "W-SF-L1"]
