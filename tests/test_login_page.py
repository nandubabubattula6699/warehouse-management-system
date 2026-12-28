"""Desktop login page (/login): the size / zone line and the "Protected Warehouse Portal" pill are gone; the logo,
title, login form, sign-up "Warehouse Zone" field and messages are unchanged."""
from pathlib import Path

LOGIN = Path(__file__).resolve().parent.parent / "app" / "static" / "login.html"


def test_login_page_texts_removed_rest_kept():
    html = LOGIN.read_text(encoding="utf-8")
    for gone in ("50,000+", "sq ft", "Multi-Zone", "Protected Warehouse Portal", "Authorized Staff Only"):
        assert gone not in html, gone
    for kept in ('src="/static/favicon.svg', "Alexander Warehouse OS", 'id="loginForm"', 'id="loginUsername"',
                 'id="loginPassword"', 'id="loginSubmitBtn"', "Sign In to Warehouse OS", "handleLoginSubmit(event)",
                 "Warehouse Zone", 'id="signupZone"', 'id="authAlertBox"'):
        assert kept in html, kept


def test_login_page_served(anon):
    r = anon.get("/login")
    assert r.status_code == 200 and "Protected Warehouse Portal" not in r.text and 'id="loginForm"' in r.text
