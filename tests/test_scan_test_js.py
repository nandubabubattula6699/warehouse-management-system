"""Runs the /scan-test helper tests (tests/js/scan_test.test.js) with node; skipped where node is not installed."""
import shutil
import subprocess

import pytest

from tests.conftest import ROOT


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_scan_test_page_helpers_js():
    r = subprocess.run(["node", "--test", "tests/js/scan_test.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
