"""Floor app, Add box -> "Photo": the server asks Claude (mocked here) for style + color of a carton photo and answers
only those two values, flagged when they are not one of ours. Nothing is saved, the photo is not stored, the key is
never sent back, and a missing key / failure / timeout gives "Photo not available - type style and color"."""
import base64
import logging
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from sqlalchemy import text

from app import photo_ai
from app.models import InventoryItem

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
SECRET = "sk-ant-test-SECRET-never-shown-123"
PHOTO = base64.b64encode(b"\xff\xd8\xff\xe0 fake jpeg bytes of a carton").decode()
URL = "/api/floor/photo-style"
TABLES = ["inventory_items", "stock_movements", "boxes", "box_lines", "box_events", "review_flags"]
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


class FakeClient:
    """Stands in for anthropic.Anthropic: records the request, answers `reply` (a JSON string) or raises `error`."""

    def __init__(self, reply=None, error=None, stop="end_turn"):
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self.reply, self.error, self.stop = reply, error, stop

    def _create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop, content=[SimpleNamespace(type="text", text=self.reply)])


@pytest.fixture
def ours(db):
    db.add(InventoryItem(style="VDAW-045", color="PINK", size="M", warehouse_part="PART_2", row_pos="3", section="5",
                         level="2", location="Row 3 • Sec 5 • Lvl 2", quantity=10))
    db.add(InventoryItem(style="TB1WJBK", color="BLACK", size="OS", warehouse_part="PART_1", line="2", section="1",
                         level="4", location="Line 2 • Sec 1 • Lvl 4", quantity=5))          # Allbirds: not ours here
    db.commit()


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)


def use(monkeypatch, fake):
    monkeypatch.setattr(photo_ai, "_client", lambda: fake)
    return fake


def counts(db):
    return {t: db.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES}


def test_good_result_fills_style_and_color(staff, db, ours, key, monkeypatch):
    fake = use(monkeypatch, FakeClient('{"style": " vdaw-045 ", "color": "pink"}'))
    before = counts(db)
    r = staff.post(URL, json={"image": PHOTO, "media_type": "image/jpeg"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["available"] is True and d["style"] == "VDAW-045" and d["color"] == "PINK"
    assert d["style_known"] is True and d["color_known"] is True
    assert set(d) == {"available", "style", "color", "style_known", "color_known", "warning"}   # no sizes, no qty
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"]["format"]["schema"]["required"] == ["style", "color"]
    image = call["messages"][0]["content"][0]
    assert image["type"] == "image" and image["source"]["data"] == PHOTO
    assert counts(db) == before                                    # nothing saved


def test_unknown_style_and_color_are_flagged(staff, db, ours, key, monkeypatch):
    use(monkeypatch, FakeClient('{"style": "ZZ-999", "color": "PINK"}'))
    d = staff.post(URL, json={"image": PHOTO}).json()
    assert d["style"] == "ZZ-999" and d["style_known"] is False
    assert d["color_known"] is True                                # PINK is one of our colors
    assert d["warning"] == "not one of your styles - check"
    use(monkeypatch, FakeClient('{"style": "VDAW-045", "color": "GREEN"}'))
    d = staff.post(URL, json={"image": PHOTO}).json()
    assert d["style_known"] is True and d["color_known"] is False  # no GREEN for VDAW-045
    use(monkeypatch, FakeClient('{"style": "TB1WJBK", "color": "BLACK"}'))
    d = staff.post(URL, json={"image": PHOTO}).json()
    assert d["style_known"] is False                               # Allbirds Part 1: not boxed on the floor
    use(monkeypatch, FakeClient('{"style": "<script>", "color": ""}'))
    d = staff.post(URL, json={"image": PHOTO}).json()
    assert d["style"] == "" and d["color"] == ""                   # not a style: never invented or passed on


@pytest.mark.parametrize("error", [
    anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
    anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
])
def test_timeout_or_failure_says_not_available(staff, db, ours, key, monkeypatch, error):
    use(monkeypatch, FakeClient(error=error))
    before = counts(db)
    r = staff.post(URL, json={"image": PHOTO})
    assert r.status_code == 200
    assert r.json() == {"available": False, "message": "Photo not available - type style and color"}
    assert counts(db) == before


@pytest.mark.parametrize("reply,stop", [("not json", "end_turn"), ('["x"]', "end_turn"),
                                        ('{"style": "VDAW-045", "color": "PINK"}', "refusal")])
def test_bad_answer_says_not_available(staff, ours, key, monkeypatch, reply, stop):
    use(monkeypatch, FakeClient(reply, stop=stop))
    assert staff.post(URL, json={"image": PHOTO}).json()["available"] is False


def test_client_uses_ten_second_timeout_and_no_retries(key):
    c = photo_ai._client()
    assert c.timeout == 10.0 and c.max_retries == 0


def test_no_key_says_not_available_without_calling(staff, ours, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert photo_ai._client() is None
    r = staff.post(URL, json={"image": PHOTO})
    assert r.json() == {"available": False, "message": "Photo not available - type style and color"}


def test_key_never_in_any_response_or_log(staff, ours, key, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    answers = []
    for fake in (FakeClient('{"style": "VDAW-045", "color": "PINK"}'),
                 FakeClient(error=anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x"))),
                 FakeClient("broken")):
        use(monkeypatch, fake)
        answers.append(staff.post(URL, json={"image": PHOTO}).text)
    answers.append(staff.get("/floor").text)
    answers.append(staff.post(URL, json={"image": "@@not base64@@"}).text)
    for page in answers + [caplog.text]:
        assert SECRET not in page and "ANTHROPIC_API_KEY" not in page
    assert PHOTO not in caplog.text                                # the photo is not logged either
    for js in ("floor_photo.js", "floor_tasks.js", "floor.html"):
        assert "ANTHROPIC" not in (STATIC / js).read_text(encoding="utf-8")


def test_photo_not_stored(staff, db, ours, key, monkeypatch, tmp_path):
    use(monkeypatch, FakeClient('{"style": "VDAW-045", "color": "PINK"}'))
    before = counts(db)
    staff.post(URL, json={"image": PHOTO})
    assert counts(db) == before
    src = (ROOT / "app" / "photo_ai.py").read_text(encoding="utf-8")
    assert not re.search(r"\bopen\(|write_bytes|write_text|INSERT|UPDATE |DELETE|\.add\(|commit", src)


def test_bad_image_and_access(anon, staff, ours, key, monkeypatch):
    fake = use(monkeypatch, FakeClient('{"style": "VDAW-045", "color": "PINK"}'))
    assert anon.post(URL, json={"image": PHOTO}).status_code == 401
    assert staff.post(URL, json={"image": "@@not base64@@"}).json()["available"] is False
    assert staff.post(URL, json={"image": PHOTO, "media_type": "application/pdf"}).json()["available"] is False
    assert staff.post(URL, json={"image": ""}).json()["available"] is False
    assert fake.calls == []                                        # bad input never reaches Claude


def test_photo_button_only_fills_style_and_color():
    """The button sits in the Style / Color block and fills only those two fields; Save is the only write."""
    tasks = (STATIC / "floor_tasks.js").read_text(encoding="utf-8")
    photo = (STATIC / "floor_photo.js").read_text(encoding="utf-8")
    assert "photoButton(gi)" in tasks and "📷 Photo" in tasks
    handler = tasks[tasks.index("function photoButton"):tasks.index("function markPhotoWarning")]
    assert "g.style = r.style" in handler and "g.color = r.color" in handler
    assert "sizes" not in handler and "qty" not in handler and "api(" not in handler and "saveBoxes" not in handler
    assert set(re.findall(r'fetch\("(/api/[^"]+)"', photo)) == {"/api/floor/photo-style"}
    assert 'capture", "environment"' in photo and "innerHTML" not in photo
    html = (STATIC / "floor.html").read_text(encoding="utf-8")
    assert html.index("/static/floor_photo.js?v=1") < html.index("/static/floor_tasks.js?v=6")


@needs_node
def test_photo_node():
    r = subprocess.run(["node", "--test", "tests/js/floor_photo.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
