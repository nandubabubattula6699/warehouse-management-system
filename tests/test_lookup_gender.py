"""Location Lookup page (index): gender shown read-only for Allbirds rows (results, filter, pick sheet)."""
import shutil
import subprocess

import pytest

from tests.conftest import ROOT
from tests.test_active_slots import _p1, _p2


def test_styles_batch_returns_gender(staff, db):
    men = _p1(db, style="TR3M")
    men.gender = "MEN"
    _p1(db, style="TR3M", box="2")
    _p2(db, style="TR3M-P2")
    db.commit()
    items = staff.get("/api/styles-batch", params={"styles": "TR3M,TR3M-P2"}).json()["items"]
    assert sorted((i["warehouse_part"], i["gender"] or "") for i in items) == \
        [("PART_1", ""), ("PART_1", "MEN"), ("PART_2", "")]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_lookup_page_gender_js():
    r = subprocess.run(["node", "--test", "tests/js/lookup_gender.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
