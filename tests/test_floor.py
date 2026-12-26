"""Floor app F2 (/floor): mobile app for line workers. HOME (search + scan icon, SCANNER, 5 task buttons), universal
scanner in handheld mode, search. Read only. PWA manifest so "Add to Home Screen" opens it full screen."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from tests.conftest import ROOT

STATIC = Path(ROOT) / "app" / "static"
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def test_floor_opens_its_own_sign_in_screen_without_a_login(anon, db):
    """The page holds no data (names come from an API that needs a set-up phone); its sign-in screen covers it."""
    from tests.conftest import make_user
    make_user(db, "ana", full_name="Ana Secretname")
    r = anon.get("/floor", follow_redirects=False)
    assert r.status_code == 200 and "Secretname" not in r.text
    assert re.search(r'<section id="signInScreen" class="fixed inset-0 z-40[^>]*background:#111827"', r.text)
    assert "Not you? Sign out" in r.text and 'id="signOutBtn"' in r.text


@pytest.mark.parametrize("who", ["staff", "manager", "admin"])
def test_floor_page_loads_for_any_logged_in_user(request, who):
    r = request.getfixturevalue(who).get("/floor")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "/static/scanner.js" in r.text and "/static/floor.js" in r.text


def test_home_has_search_scan_icon_scanner_and_five_tasks(staff):
    html = staff.get("/floor").text
    for element_id in ("home", "searchForm", "searchInput", "searchScanBtn", "results", "scannerBtn",
                       "addBoxBtn", "mapBtn", "takeOutBtn", "recountBtn", "moveBtn", "taskNote"):
        assert html.count(f'id="{element_id}"') == 1, element_id
    assert 'placeholder="Search style, box, spot"' in html
    assert ">SCANNER<" in html
    labels = re.findall(r'class="floor-task[^"]*"[^>]*>([^<]+)<', html)
    assert labels == ["+ Add box", "Map", "Take out", "Recount", "Move"]
    # F3 + F4: all five are real floor flows for every floor worker (no links to the office screens any more)
    for b in ("addBoxBtn", "mapBtn", "takeOutBtn", "recountBtn", "moveBtn"):
        assert f'<button id="{b}" type="button"' in html, b
    assert "data-soon=" not in html and "data-supervisor=" not in html and "/stock-scan" not in html
    assert 'href="/move"' not in html
    for screen in ("addBoxScreen", "mapScreen", "takeOutScreen", "recountScreen", "moveScreen"):
        assert f'<section id="{screen}" data-screen' in html, screen
    # Look: dark, orange accent, big touch targets, phone viewport
    assert "#111827" in html and "min-height: 52px" in html and "orange-500" in html
    assert 'name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover"' in html


def test_manifest_makes_it_installable_full_screen(anon, staff):
    html = staff.get("/floor").text
    assert '<link rel="manifest" href="/floor/manifest.webmanifest">' in html
    assert '<meta name="apple-mobile-web-app-capable" content="yes">' in html          # iPhone: full screen
    assert '<link rel="apple-touch-icon" href="/static/floor-apple-touch-icon.png">' in html
    r = anon.get("/floor/manifest.webmanifest")                                        # browsers fetch it without cookies
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = json.loads(r.text)
    assert (m["start_url"], m["display"], m["scope"]) == ("/floor", "standalone", "/")
    assert m["name"] and m["short_name"] and m["background_color"] == m["theme_color"] == "#111827"
    sizes = {i["sizes"]: i for i in m["icons"]}
    assert {"192x192", "512x512"} <= set(sizes) and any(i["purpose"] == "maskable" for i in m["icons"])
    for icon in m["icons"] + [{"src": "/static/floor-apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}]:
        assert anon.get(icon["src"]).status_code == 200, icon["src"]
        w, h = icon["sizes"].split("x")
        with Image.open(STATIC / icon["src"].split("/static/")[1]) as img:
            assert img.size == (int(w), int(h)) and img.format == "PNG", icon["src"]


def test_existing_screens_open_with_the_spot_or_box_filled_in():
    """Map here / Recount / Move from a scan card: /stock-scan?mode=...&code=... and /move?box=..."""
    stock = (STATIC / "stock_scan.js").read_text(encoding="utf-8")
    move = (STATIC / "move.js").read_text(encoding="utf-8")
    assert 'params.get("mode") === "count"' in stock and 'load(params.get("code"))' in stock
    assert 'get("box")' in move and "addBox(startBox)" in move
    for page, script in (("stock_scan.html", "stock_scan.js?v=5"), ("move.html", "move.js?v=2")):
        assert script in (STATIC / page).read_text(encoding="utf-8"), page


def test_every_page_loads_the_new_scanner_version():
    """scanner.js changed (built-in scanner mode): every page that loads it asks for the new version, so phones don't keep the
    old cached file."""
    for page in STATIC.glob("*.html"):
        for v in re.findall(r"/static/scanner\.js\?v=(\d+)", page.read_text(encoding="utf-8")):
            assert v == "6", page.name


def test_floor_is_read_only():
    """The scanner and search (floor.js) only read. The only writes are Add box and Map (floor_tasks.js), and only to
    the floor endpoints."""
    src = (STATIC / "floor.js").read_text(encoding="utf-8")
    assert not re.search(r"method\s*:", src) and "innerHTML" not in src
    for api in ("/api/locations/lookup", "/api/boxes/lookup", "/api/styles/"):
        assert api in src
    tasks = (STATIC / "floor_tasks.js").read_text(encoding="utf-8")
    assert "innerHTML" not in tasks
    posts = set(re.findall(r'api\("(/api/[^"?]+)", \{', tasks))
    assert posts == {"/api/floor/add-box", "/api/floor/map/preview", "/api/floor/map/apply"}, posts
    assert set(re.findall(r"api\(`(/api/[^?`]+)", tasks)) == {"/api/boxes/lookup", "/api/floor/spot"}
    more = (STATIC / "floor_more.js").read_text(encoding="utf-8")       # F4: Take out, Recount, Move
    assert "innerHTML" not in more
    posts = set(re.findall(r'api\("(/api/[^"?]+)", ', more))
    assert posts == {"/api/floor/take-out/preview", "/api/floor/take-out/apply", "/api/floor/recount/preview",
                     "/api/floor/recount/apply", "/api/floor/move/preview", "/api/floor/move/apply"}, posts
    assert set(re.findall(r"api\(`(/api/[^?`]+)", more)) == {"/api/boxes/lookup", "/api/floor/spot",
                                                             "/api/floor/recount/spot"}


def test_sign_in_script_never_puts_a_badge_or_pin_in_a_url():
    src = (STATIC / "floor_signin.js").read_text(encoding="utf-8")
    assert "innerHTML" not in src
    urls = set(re.findall(r'(?:request|send)\("(/api/[^"]+)"', src))
    assert urls == {"/api/floor/sign-in/options", "/api/floor/sign-in/badge", "/api/floor/sign-in/pin",
                    "/api/floor/device/setup", "/api/floor/heartbeat", "/api/auth/logout", "/api/auth/me"}
    assert "request(`" not in src and "send(`" not in src and "?code" not in src
    assert "innerHTML" not in (STATIC / "sessions.js").read_text(encoding="utf-8")


def test_badge_scanned_into_any_search_is_stopped_before_the_request():
    """floor.js classifies it, loc.js checks before touching the address bar, and both fetch wrappers refuse the URL."""
    loc = (STATIC / "loc.js").read_text(encoding="utf-8")
    assert 0 < loc.index("hasWorkerBadge(raw)") < loc.index("history.replaceState")
    scanner = (STATIC / "scanner.js").read_text(encoding="utf-8")
    assert "window.fetch = (input, init) => (urlHasBadge(" in scanner
    client = (STATIC / "auth_client.js").read_text(encoding="utf-8")
    assert 0 < client.index("/W[0-9]{20}/i.test(url)") < client.index("await originalFetch")
    for page in ("index.html", "manage.html"):
        assert "auth_client.js?v=37.1" in (STATIC / page).read_text(encoding="utf-8")
    assert "/static/loc.js?v=39" in (STATIC / "loc.html").read_text(encoding="utf-8")


@needs_node
@pytest.mark.parametrize("name", ["floor", "floor_signin", "sessions", "floor_tasks", "floor_more", "review_flags", "loc_box",
                                  "floor_hardware"])
def test_floor_helpers_js(name):
    r = subprocess.run(["node", "--test", f"tests/js/{name}.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_built_in_scanner_mode_on_the_page(staff):
    """Rugged handhelds (trigger types the code + Enter): a Settings screen, the offer, the ready sign, and the camera
    buttons marked so the mode hides them. floor_hardware.js loads after scanner.js and before everything else."""
    html = staff.get("/floor").text
    for element_id in ("settingsBtn", "settingsScreen", "settingsDone", "modeHardware", "modeCamera", "modeNow",
                       "scannerTest", "triggerHint", "scannerSuggest", "suggestYes", "suggestNo"):
        assert html.count(f'id="{element_id}"') == 1, element_id
    assert '<section id="settingsScreen" data-screen' in html
    assert re.search(r'id="searchScanBtn"[^>]*\n?\s*class="camera-only ', html)
    assert ".hw-scanner .camera-only { display: none !important; }" in html
    order = [html.index(f"/static/{name}") for name in
             ("scanner.js", "floor_hardware.js", "floor_signin.js", "floor.js", "floor_tasks.js", "floor_more.js")]
    assert order == sorted(order)


def test_every_task_screen_takes_a_trigger_scan():
    """Each task screen has a resume function (its scanner closed: reopen the step's scanner with the code); confirm
    steps hold the scan; every list says "already in the list" for a second scan of the same label."""
    tasks = (STATIC / "floor_tasks.js").read_text(encoding="utf-8")
    more = (STATIC / "floor_more.js").read_text(encoding="utf-8")
    assert "addBoxScreen: resumeAddBox, mapScreen: resumeMap" in tasks
    assert "takeOutScreen: resumeTakeOut, recountScreen: resumeRecount, moveScreen: resumeMove" in more
    assert tasks.count('dataset.stage = "confirm"') == 1 and more.count('dataset.stage = "confirm"') == 2
    assert more.count('dataset.stage = "some"') == 1
    assert tasks.count("is already in the list") >= 2 and more.count("is already in the list") >= 3


def test_built_in_scanner_mode_sends_nothing_and_shows_badges_nowhere():
    """floor_hardware.js only reads keys and hands codes to the page: no request of its own; the settings test line
    never shows a badge; the sign-in badge still goes only in a POST body."""
    src = (STATIC / "floor_hardware.js").read_text(encoding="utf-8")
    assert "fetch(" not in src and "innerHTML" not in src and "XMLHttpRequest" not in src
    assert 'badge: "a worker badge (not shown)"' in src
    signin = (STATIC / "floor_signin.js").read_text(encoding="utf-8")
    assert 'send("/api/floor/sign-in/badge", { code }' in signin
