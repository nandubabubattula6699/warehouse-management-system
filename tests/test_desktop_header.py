"""Dashboard (/) header cleanup: one line, text only, menus Stock tools / Admin / user. Every old link and action is
still there, going to the same place, for the same users (same visibility class) as before."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"

# label, id, where it goes (href or click action), who sees it (class)
OLD_ITEMS = [
    ("Sheet Entry", "headerManageDataBtn", 'href="/manage"', "admin-only-control"),
    ("Map / Count", "headerStockScanBtn", 'href="/stock-scan"', "supervisor-control"),
    ("Spots", "headerSpotsBtn", 'href="/locations"', "supervisor-control"),
    ("Label boxes", "headerBoxesBtn", 'href="/boxes"', "supervisor-control"),
    ("Move", "headerMoveBtn", 'href="/move"', "supervisor-control"),
    ("Give Access", "headerGiveAccessBtn", 'onclick="openUserAccessModal()"', "admin-only-control"),
    ("Sessions", "headerSessionsBtn", 'href="/sessions"', "admin-only-control"),
    ("Audit", "headerAuditBtn", "onclick=\"openModal('movementModal')\"", "admin-only-control"),
    ("Activity", "headerActivityBtn", 'href="/activity"', "supervisor-control"),
    ("Add Stock", "headerAddStockBtn", 'onclick="openAddLocationModal()"', "admin-only-control"),
    ("Logout", "headerLogoutBtn", 'onclick="logoutWarehouseUser()"', None),
]
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")


def header():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    return html[html.index("<header"):html.index("</header>")]


def tag(html, element_id):
    i = html.index(f'id="{element_id}"')
    start = max(html.rfind("<a ", 0, i), html.rfind("<button ", 0, i))
    end = html.index(">", i)
    close = html.index("</", end)
    return html[start:end + 1], html[end + 1:close].strip()


@pytest.mark.parametrize("label,element_id,target,who", OLD_ITEMS, ids=[x[0] for x in OLD_ITEMS])
def test_header_keeps_every_old_link(label, element_id, target, who):
    open_tag, text = tag(header(), element_id)
    assert text == label
    assert target in open_tag
    if who:
        classes = re.search(r'class="([^"]*)"', open_tag).group(1).split()
        assert who in classes and "hidden" in classes          # hidden until auth_client.js shows it, as before
        other = "supervisor-control" if who == "admin-only-control" else "admin-only-control"
        assert other not in classes                             # not shown to more (or fewer) users than before


def test_header_layout_text_only():
    h = header()
    assert not EMOJI.search(h), EMOJI.findall(h)
    order = [h.index(x) for x in ('id="headerSpotsBtn"', 'id="headerBoxesBtn"', 'id="headerActivityBtn"',
                                   'id="headerStockMenu"', 'id="headerAdminMenu"', 'id="headerUserMenu"')]
    assert order == sorted(order)
    assert "Stock tools ▾" in h and "Admin ▾" in h and "Signed in on this PC" in h
    stock = h[h.index('id="headerStockMenu"'):h.index('id="headerAdminMenu"')]
    for item in ("headerStockScanBtn", "headerMoveBtn", "headerAddStockBtn", "headerManageDataBtn"):
        assert item in stock
    admin = h[h.index('id="headerAdminMenu"'):h.index('id="headerUserMenu"')]
    for item in ("headerGiveAccessBtn", "headerSessionsBtn", "headerAuditBtn"):
        assert item in admin
    for trigger in ("headerStockMenuBtn", "headerAdminMenuBtn", "headerUserMenuBtn"):
        assert 'aria-expanded="false"' in tag(h, trigger)[0]
    assert "search" not in h.lower()                             # search stays in the left panel
    assert "bg-[#173456] border-b-2 border-[#0070ba]" in h       # same navy bar and blue line


def test_header_scripts_and_hook():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index("/static/desktop_header.js?v=1") < html.index("/static/auth_client.js?v=37.2")
    client = (STATIC / "auth_client.js").read_text(encoding="utf-8")
    assert "window.DesktopHeader.setUser(user)" in client
    assert "innerHTML" not in (STATIC / "desktop_header.js").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_desktop_header_node():
    r = subprocess.run(["node", "--test", "tests/js/desktop_header.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_brand_card_without_size_line():
    """The blue ALEXANDER WAREHOUSE card keeps logo, name, green dot and Live WMS; the size line is gone."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    card = html[html.index("<!-- Alexander Warehouse Brand Identity Banner -->"):html.index("<!-- 1. Search Box")]
    assert "50,000+" not in card and "Sq Ft" not in card
    for kept in ("/static/favicon.svg", "Alexander Warehouse", "bg-emerald-400", "Live WMS"):
        assert kept in card, kept


def test_header_spacing():
    """About 14px between the header items (gap-3.5) and about 24px before the user menu (14 + ml-2.5 = 10)."""
    h = header()
    assert 'id="headerNav" class="flex items-center gap-3.5 whitespace-nowrap' in h
    assert 'id="headerUserMenu" class="relative ml-2.5"' in h
