"""Dashboard and Sheet Entry: every function they call exists in the scripts they load; the dashboard has the elements its
search needs. Plain text checks, no node, so they always run."""
import re
from pathlib import Path

import pytest

from tests.conftest import ROOT

STATIC = Path(ROOT) / "app" / "static"

# Bare names followed by "(" that are not page functions.
KEYWORDS = set("async await catch for function if return super switch typeof while".split())
BROWSER = set("""
    AbortController Array Blob Boolean Date Error Event File FileReader FormData Image Map Number Object Promise RegExp Set String
    URL URLSearchParams Uint8Array Uint8ClampedArray alert cancelAnimationFrame clearInterval clearTimeout confirm
    decodeURIComponent encodeURIComponent fetch isFinite isNaN parseFloat parseInt prompt requestAnimationFrame
    setInterval setTimeout
""".split())


def _read(name):
    return (STATIC / name).read_text(encoding="utf-8")


def _strip_comments(text):
    text = re.sub(r"<!--.*?-->|/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _page_code(page):
    """Inline scripts and on...= handlers of the page + the local scripts it loads."""
    html = _strip_comments(_read(page))
    parts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S)
    parts += [m[1] for m in re.findall(r"""\son[a-z]+=(["'])(.*?)\1""", html, flags=re.S)]
    parts += [_strip_comments(_read(src)) for src in re.findall(r'<script[^>]*\bsrc="/static/([^"?]+)', html)]
    return "\n".join(parts)


def _undefined_calls(code):
    called = set(re.findall(r"(?<![\w$.\-])([A-Za-z_$][\w$]*)\(", code))
    defined = set(re.findall(r"\b(?:function\*?|const|let|var|class)\s+([A-Za-z_$][\w$]*)", code))
    guarded = set(re.findall(r"typeof ([A-Za-z_$][\w$]*) === ['\"]function", code))  # optional: only on some pages
    return called - defined - guarded - KEYWORDS - BROWSER


@pytest.mark.parametrize("page", ["index.html", "manage.html"])
def test_page_calls_only_functions_it_loads(page):
    assert sorted(_undefined_calls(_page_code(page))) == []


def test_check_finds_a_deleted_helper():
    """The production bug: jsArg() was deleted with inbound_client.js while app.js still called it."""
    broken = re.sub(r"function jsArg\(", "function somethingElse(", _page_code("index.html"))
    assert _undefined_calls(broken) == {"jsArg"}


@pytest.mark.parametrize("element_id", [
    "styleSearchInput", "styleDropdown", "addStyleBtn", "quickStyleChips", "selectedStylesContainer",
    "currentStyleTitle", "currentStyleTotalQty", "styleCountBadge", "styleSummarySubtitle",
    "filterStyleSelect", "filterColorSelect", "filterSizeSelect", "filterGenderSelect", "filteredRowCount",
    "styleLocationTableBody", "styleLocationMobileCards", "panelSearchAndZones", "styleDetailContainer",
    "part1LinesGrid", "part2RowsGrid", "toastContainer",
])
def test_dashboard_has_search_elements(element_id):
    assert _read("index.html").count(f'id="{element_id}"') == 1
    assert f'"{element_id}"' in _read("app.js"), "app.js no longer uses this element: remove it from this list"
