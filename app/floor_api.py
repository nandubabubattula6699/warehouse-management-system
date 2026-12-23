"""Floor app (/floor): the mobile app for warehouse line workers. Plan: docs/plans/floor-app.md.

F2 (this file): the page and its web app manifest. READ ONLY: the page only calls existing read-only APIs
(/api/locations/lookup, /api/boxes/lookup, /api/styles/...). Any logged-in user (the normal login for now; worker
sign-in comes with F5).

  GET /floor                        the floor app (not logged in -> /login?next=/floor)
  GET /floor/manifest.webmanifest   "Add to Home Screen": opens /floor full screen (standalone)
"""
import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth import get_optional_user
from app.database import get_db

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
BACKGROUND = "#111827"

MANIFEST = {
    "name": "Alexander Floor",
    "short_name": "Floor",
    "description": "Alexander Warehouse floor app: scan spots, boxes and styles.",
    "id": "/floor",
    "start_url": "/floor",
    "scope": "/",                     # Map / Recount / Move pages open inside the app window too
    "display": "standalone",
    "orientation": "portrait",
    "background_color": BACKGROUND,
    "theme_color": BACKGROUND,
    "icons": [
        {"src": "/static/floor-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/floor-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/floor-icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
}


@router.get("/floor", include_in_schema=False)
def floor_page(request: Request, db: Session = Depends(get_db)):
    if not get_optional_user(request, db):
        return RedirectResponse(url="/login?next=/floor", status_code=302)
    return FileResponse(os.path.join(STATIC_DIR, "floor.html"), headers={"Cache-Control": "no-cache"})


@router.get("/floor/manifest.webmanifest", include_in_schema=False)
def floor_manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")
