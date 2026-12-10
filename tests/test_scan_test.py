"""/scan-test (ADMIN only): reader config (paid SDK keys only when set, never cached) and the printable test sheet."""
import pytest

from app.scan_test import SDK_KEYS, TEST_CODES, gtin_check_digit, reader_config


@pytest.fixture
def no_keys(monkeypatch):
    for var in SDK_KEYS.values():
        monkeypatch.delenv(var, raising=False)


def test_reader_config_without_keys(no_keys):
    assert reader_config() == {"scandit": {"enabled": False, "key": None}, "strich": {"enabled": False, "key": None},
                               "dynamsoft": {"enabled": False, "key": None}}


def test_reader_config_with_a_key(no_keys, monkeypatch):
    monkeypatch.setenv("STRICH_LICENSE_KEY", "  trial-key-123  ")
    cfg = reader_config()
    assert cfg["strich"] == {"enabled": True, "key": "trial-key-123"} and not cfg["scandit"]["enabled"]


def test_config_endpoint_is_admin_only_and_not_cached(admin, manager, staff, anon, no_keys, monkeypatch):
    monkeypatch.setenv("DYNAMSOFT_LICENSE_KEY", "dyn-trial")
    for c in (manager, staff):
        assert c.get("/api/scan-test/config").status_code == 403
    assert anon.get("/api/scan-test/config").status_code == 401
    r = admin.get("/api/scan-test/config")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["readers"]["dynamsoft"] == {"enabled": True, "key": "dyn-trial"}
    assert body["readers"]["scandit"] == {"enabled": False, "key": None}
    assert [c["format"] for c in body["test_codes"]][:6] == ["QR", "Code 128", "UPC-A", "EAN-13", "Code 39", "GS1-128"]


def test_keys_are_not_in_the_static_files():
    import pathlib
    static = pathlib.Path(__file__).resolve().parents[1] / "app" / "static"
    for f in ("scan_test.html", "scan_test.js", "scan_test_sdks.js"):
        text = (static / f).read_text(encoding="utf-8")
        assert "LICENSE_KEY" not in text  # keys come only from /api/scan-test/config


def test_test_values_have_valid_check_digits():
    by = {c["format"]: c for c in TEST_CODES}
    for fmt in ("UPC-A", "EAN-13"):
        v = by[fmt]["value"]
        assert gtin_check_digit(v[:-1]) == int(v[-1])
    assert by["GS1-128"]["text"] == "010950600013435210ABC123"
    assert len({c["text"] for c in TEST_CODES if not c["format"].startswith("Label")}) == 7  # one value per code


def test_sheet_and_page_are_admin_only(admin, manager):
    r = admin.get("/api/scan-test/sheet.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and b"/MediaBox [ 0 0 612 792 ]" in r.content
    assert manager.get("/api/scan-test/sheet.pdf").status_code == 403
    assert admin.get("/scan-test").status_code == 200
    assert manager.get("/scan-test", follow_redirects=False).headers["location"] == "/"
