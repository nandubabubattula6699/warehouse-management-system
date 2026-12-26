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


def _without_strings(code):
    """Text inside '...' and "..." is not code; of a `template` only the ${...} parts are."""
    code = re.sub(r"`([^`]*)`", lambda m: " " + " ; ".join(re.findall(r"\$\{([^}]*)\}", m.group(1))) + " ", code)
    return re.sub(r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"", '""', code)


def _parameters(code):
    """Names a function receives: (a, b) => / a => / function f(a, b) (callbacks such as resolve, reject)."""
    names = set(re.findall(r"([A-Za-z_$][\w$]*)\s*=>", code))
    for group in re.findall(r"\(([^()]*)\)\s*=>", code) + re.findall(r"function\*?\s*[\w$]*\s*\(([^()]*)\)", code):
        names |= set(re.findall(r"(?:^|,)\s*\.{0,3}([A-Za-z_$][\w$]*)", group))
    return names


def _undefined_calls(code):
    guarded = set(re.findall(r"typeof ([A-Za-z_$][\w$]*) === ['\"]function", code))  # optional: only on some pages
    code = _without_strings(code)
    called = set(re.findall(r"(?<![\w$.\-])([A-Za-z_$][\w$]*)\(", code))
    defined = set(re.findall(r"\b(?:function\*?|const|let|var|class)\s+([A-Za-z_$][\w$]*)", code))
    defined |= set(re.findall(r",\s*([A-Za-z_$][\w$]*)\s*=(?![=>])", code))     # let a = 1, b = 2
    defined |= _parameters(code)
    return called - defined - guarded - KEYWORDS - BROWSER


@pytest.mark.parametrize("page", ["index.html", "manage.html", "floor.html", "sessions.html", "activity.html", "loc.html"])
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


def test_check_finds_a_deleted_floor_helper():
    broken = re.sub(r"function classifyScan\(", "function somethingElse(", _page_code("floor.html"))
    assert _undefined_calls(broken) == {"classifyScan"}


def test_check_ignores_strings_and_callback_parameters():
    code = 'new Promise((resolve, reject) => { resolve(1); reject(2); }); el.style.transform = "translateY(0)"; ' \
           "const t = `${pick(1)} rows(s)`; let a = 1, b = () => 1; b(); gone();"
    assert _undefined_calls(code) == {"pick", "gone"}
