"""Floor app, Add box: "Photo" reads the STYLE and COLOR printed on a carton (Claude vision). Display help only.

POST /api/floor/photo-style (floor workers) takes one photo, asks Claude (claude-haiku-5-5) for style and color as
strict JSON and answers {"available": true, "style", "color", "style_known", "color_known"}. The page puts the two
values into the Style and Color fields; the worker checks them, types the sizes and pcs and taps Save as before.

Rules (CLAUDE.md 5: AI-read data is validated and never invented; unclear = flag):
- Nothing is saved here and nothing in the database changes. The photo is never stored or logged: it lives in memory
  for this one request only.
- The key comes from env ANTHROPIC_API_KEY. It is never sent to the browser and never logged.
- A value that is not one of ours (Part 2 stock rows or box lines) comes back with style_known / color_known false;
  the page shows that field yellow: "not one of your styles - check". Values Claude could not read come back empty.
- No key, an API error, a refusal, a bad answer or more than 10 seconds: {"available": false, "message": UNAVAILABLE}.
"""
import base64
import binascii
import json
import logging
import os
import re

from sqlalchemy import text
from sqlalchemy.orm import Session

MODEL = "claude-haiku-5-5"
TIMEOUT_SECONDS = 10.0
MAX_IMAGE_BYTES = 5 * 1024 * 1024          # after the page shrinks it (about 1600 px JPEG) it is far smaller
MEDIA_TYPES = {"image/jpeg", "image/png", "image/webp"}
UNAVAILABLE = "Photo not available - type style and color"
NOT_OURS = "not one of your styles - check"
VALUE_RE = re.compile(r"^[A-Z0-9][A-Z0-9 ./&'#()-]{0,59}$")

log = logging.getLogger(__name__)

PROMPT = (
    "This is a photo of a carton in our clothing warehouse. Read the product STYLE number and the COLOR printed on "
    "the carton label or on the carton. Copy them exactly as printed; do not guess, translate or invent. "
    "If you cannot read one of them clearly, return an empty string for it. Do not return sizes or quantities."
)
SCHEMA = {
    "type": "object",
    "properties": {"style": {"type": "string"}, "color": {"type": "string"}},
    "required": ["style", "color"],
    "additionalProperties": False,
}


class PhotoUnavailable(Exception):
    """Any reason the photo cannot be read; the page shows UNAVAILABLE. The reason is logged, never the key/photo."""


def _clean(value) -> str:
    """A value from Claude -> upper case, single spaces; "" when it does not look like a style or color."""
    v = re.sub(r"\s+", " ", str(value or "")).strip().upper()
    return v if VALUE_RE.match(v) else ""


def decode_image(data: str, media_type: str) -> bytes:
    if media_type not in MEDIA_TYPES:
        raise PhotoUnavailable("unsupported image type")
    if not data or len(data) > MAX_IMAGE_BYTES * 4 // 3 + 4:
        raise PhotoUnavailable("image empty or too large")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise PhotoUnavailable("image is not base64")
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise PhotoUnavailable("image empty or too large")
    return raw


def _client():
    """The Anthropic client with the key from the env. Tests replace this. None = no key set."""
    key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not key:
        return None
    import anthropic                                   # here, so the app starts without the package on old deploys
    return anthropic.Anthropic(api_key=key, timeout=TIMEOUT_SECONDS, max_retries=0)


def ask_claude(raw: bytes, media_type: str) -> dict:
    """One photo -> {"style", "color"} as Claude read them (cleaned, maybe ""). Raises PhotoUnavailable."""
    client = _client()
    if client is None:
        raise PhotoUnavailable("ANTHROPIC_API_KEY is not set")
    import anthropic
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                             "data": base64.standard_b64encode(raw).decode("ascii")}},
                {"type": "text", "text": PROMPT},
            ]}],
        )
    except anthropic.APITimeoutError:
        raise PhotoUnavailable("Claude API took more than 10 seconds")
    except anthropic.APIStatusError as e:
        raise PhotoUnavailable(f"Claude API error HTTP {e.status_code}")
    except anthropic.APIConnectionError:
        raise PhotoUnavailable("Claude API not reachable")
    except anthropic.AnthropicError:
        raise PhotoUnavailable("Claude API failed")
    if getattr(response, "stop_reason", None) != "end_turn":
        raise PhotoUnavailable(f"Claude stopped: {getattr(response, 'stop_reason', None)}")
    text_out = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "")
    try:
        data = json.loads(text_out)
    except (TypeError, ValueError):
        raise PhotoUnavailable("Claude answer is not JSON")
    if not isinstance(data, dict):
        raise PhotoUnavailable("Claude answer is not an object")
    return {"style": _clean(data.get("style")), "color": _clean(data.get("color"))}


def known(db: Session, style: str, color: str) -> dict:
    """Is the style one of ours (Part 2 stock rows, any time, or box lines)? Is the color one of ours for that style
    (or, for a style we do not have, any of our colors)? Read only."""
    sources = ("SELECT upper(style) AS style, upper(color) AS color FROM inventory_items WHERE warehouse_part = 'PART_2'"
               " UNION ALL SELECT upper(style), upper(color) FROM box_lines")
    style_known = bool(style) and db.execute(
        text(f"SELECT EXISTS (SELECT 1 FROM ({sources}) s WHERE s.style = :st)"), {"st": style}).scalar()
    if not color:
        color_known = False
    elif style_known:
        color_known = db.execute(text(f"SELECT EXISTS (SELECT 1 FROM ({sources}) s WHERE s.style = :st AND s.color = :c)"),
                                 {"st": style, "c": color}).scalar()
    else:
        color_known = db.execute(text(f"SELECT EXISTS (SELECT 1 FROM ({sources}) s WHERE s.color = :c)"),
                                 {"c": color}).scalar()
    return {"style_known": bool(style_known), "color_known": bool(color_known)}


def read_style_color(db: Session, data: str, media_type: str) -> dict:
    """The endpoint's answer. Never raises: any problem -> available false with UNAVAILABLE."""
    try:
        raw = decode_image(data, media_type)
        found = ask_claude(raw, media_type)
    except PhotoUnavailable as e:
        log.warning("Photo style/color not available: %s", e)
        return {"available": False, "message": UNAVAILABLE}
    return {"available": True, **found, **known(db, found["style"], found["color"]), "warning": NOT_OURS}
