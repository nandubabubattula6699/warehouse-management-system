"""CORS, the internal service key, the /pick gateway, and the features removed in cleanup/header-receiving-photo-ai
(Add Receiving + Inbound Queue, Photo AI Scan, the QR 4x6 header button, the header title and Records badge)."""
import pathlib

import pytest

import app.main as main_mod
from tests.conftest import ROOT

STATIC = pathlib.Path(ROOT) / "app" / "static"


# ---------------------------------------------------------------- CORS
def test_cors_only_allows_configured_origin(anon):
    ok = anon.options("/api/health", headers={"Origin": "https://allowed.example",
                                               "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "https://allowed.example"
    bad = anon.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


def test_cors_rejects_wildcard(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "*")
    with pytest.raises(RuntimeError):
        main_mod._allowed_origins()


# ---------------------------------------------------------------- internal API key
def test_internal_api_requires_correct_key(anon):
    path = "/api/internal/locations/stock?line=1&section=1"
    assert anon.get(path).status_code == 403
    assert anon.get(path, headers={"X-Internal-Key": "wh-internal-default-key-2026"}).status_code == 403
    assert anon.get(path, headers={"X-Internal-Key": "test-internal-key-0123456789"}).status_code == 200


# ---------------------------------------------------------------- /pick gateway (picking-service stays)
class _Capture:
    """Stand-in for httpx.AsyncClient that records the forwarded request."""
    last = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def request(self, method, url, params=None, headers=None, content=None):
        _Capture.last = {"method": method, "url": url, "headers": headers}

        class R:
            status_code = 200
            content = b"{}"
            headers = {"content-type": "application/json"}
        return R()


@pytest.fixture
def capture(monkeypatch):
    _Capture.last = None
    monkeypatch.setattr(main_mod.httpx, "AsyncClient", _Capture)
    return _Capture


@pytest.mark.parametrize("path", ["/pick/labels", "/pick/labels.pdf", "/pick/s/P1-L1-S1"])
def test_pick_gateway_still_forwards(anon, capture, path):
    assert anon.get(path).status_code == 200
    assert capture.last["url"].endswith(path)


def test_gateway_strips_client_supplied_internal_key(anon, capture):
    anon.post("/pick/api/s/P1-L1-S1/picks", headers={"X-Internal-Key": "client-forged"}, json={})
    forwarded = {k.lower(): v for k, v in capture.last["headers"].items()}
    assert "x-internal-key" not in forwarded


# ---------------------------------------------------------------- removed features
@pytest.mark.parametrize("method,path", [
    ("post", "/api/receiving"),
    ("post", "/api/inbound/parse-docs"),
    ("post", "/api/inbound/shipments"),
    ("get", "/api/inbound/shipments"),
    ("get", "/api/inbound/shipments/1"),
    ("post", "/api/inbound/shipments/1/approve"),
    ("post", "/api/inbound/shipments/1/reject"),
    ("delete", "/api/inbound/shipments/1"),
    ("get", "/scan"),
    ("post", "/scan/api/train"),
    ("get", "/api/internal/catalog"),
    ("get", "/api/internal/styles/lookup?style=A1"),
])
def test_removed_routes_are_gone(admin, capture, method, path):
    kwargs = {"json": {}} if method == "post" else {}
    r = getattr(admin, method)(path, headers={"X-Internal-Key": "test-internal-key-0123456789"}, **kwargs)
    assert r.status_code in (404, 405), (path, r.status_code)
    assert capture.last is None                          # nothing forwarded to any service


def test_removed_files_and_modules():
    root = pathlib.Path(ROOT)
    assert not (STATIC / "inbound_client.js").exists()
    assert not (root / "app" / "llm_parser.py").exists()
    assert not (root / "services" / "vision-llm-service").exists()


def test_dashboard_header_has_no_removed_items():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for gone in ("Alexander Warehouse &bull; Location Lookup", "statTotalRecords", "headerAddReceivingBtn",
                 "openReceivingIntakeModal", "adminInboundPendingBtn", "Inbound Queue", "headerQrLabelBtn",
                 "QR Labels", "headerVisionScanBtn", "Photo AI Scan", 'href="/scan"', "/pick/labels",
                 "receivingModal", "inboundStagingModal", "adminShipmentsModal", "inbound_client.js"):
        assert gone not in html, gone
    for kept in ("headerManageDataBtn", "headerStockScanBtn", "headerSpotsBtn", "headerBoxesBtn", "headerMoveBtn",
                 "movementModal", "triggerPrintPickSheet"):
        assert kept in html, kept


def test_sheet_entry_keeps_only_a_small_pick_label_link():
    html = (STATIC / "manage.html").read_text(encoding="utf-8")
    for gone in ("headerAddReceivingBtn", "openReceivingIntakeModal", "adminInboundPendingBtn", "Inbound Queue",
                 "QR Labels", "Photo AI Scan", 'href="/scan"', "receivingModal", "inbound_client.js"):
        assert gone not in html, gone
    assert html.count('href="/pick/labels"') == 1
    assert "Allbirds pick-station labels (Part 1)</a>" in html


def test_no_script_calls_removed_endpoints():
    for js in STATIC.glob("*.js"):
        text = js.read_text(encoding="utf-8")
        for gone in ("/api/receiving", "/api/inbound", "checkAdminInboundPendingCount", "openReceivingIntakeModal"):
            assert gone not in text, (js.name, gone)
