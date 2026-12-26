"""Office report "Activity" (/activity): ADMIN and MANAGER with an office login. READ-ONLY (queries: app/activity.py).

  GET /activity                          the page
  GET /api/activity/summary              tiles for the period + the user / device choices
  GET /api/activity/{section}?page=      spots | boxes | movements | people: one page, newest first, with totals
  GET /api/activity.xlsx                 the download: Summary, Spots, Boxes, Movements, People (same filters)

Filters on every call: preset (today | yesterday | 7d | range), from / to (YYYY-MM-DD, California days, for range),
user (id), spot (a spot code or a row such as R93), style (starts with), device.
"""
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session

from app import activity
from app.auth import SUPERVISOR_ROLES, get_office_user, require_supervisor
from app.database import get_db

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
NO_STORE = {"Cache-Control": "no-store"}


class FilterArgs:
    def __init__(self, preset: Optional[str] = Query("today", max_length=10),
                 date_from: Optional[str] = Query(None, alias="from", max_length=10),
                 date_to: Optional[str] = Query(None, alias="to", max_length=10),
                 user: Optional[str] = Query(None, max_length=12), spot: Optional[str] = Query(None, max_length=40),
                 style: Optional[str] = Query(None, max_length=120), device: Optional[str] = Query(None, max_length=140)):
        self.values = {"preset": preset, "date_from": date_from, "date_to": date_to, "user": user, "spot": spot,
                       "style": style, "device": device}

    def parse(self, db: Session) -> activity.Filters:
        return activity.parse_filters(db, **self.values)


@router.get("/activity", include_in_schema=False)
def activity_page(request: Request, db: Session = Depends(get_db)):
    user = get_office_user(request, db)
    if not user:
        return RedirectResponse(url="/login?next=/activity", status_code=302)
    if (user.role or "").upper() not in SUPERVISOR_ROLES:
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(os.path.join(STATIC_DIR, "activity.html"), headers={"Cache-Control": "no-cache"})


@router.get("/api/activity/summary", dependencies=[Depends(require_supervisor)])
def activity_summary(response: Response, args: FilterArgs = Depends(), db: Session = Depends(get_db)):
    f = args.parse(db)
    response.headers.update(NO_STORE)
    return {"filters": f.describe(), "tiles": activity.summary(db, f), "options": activity.options(db, f)}


@router.get("/api/activity.xlsx", dependencies=[Depends(require_supervisor)])
def activity_download(args: FilterArgs = Depends(), db: Session = Depends(get_db)):
    f = args.parse(db)
    name = f"activity_{f.date_from.isoformat()}" + (f"_to_{f.date_to.isoformat()}" if f.date_to != f.date_from else "")
    return Response(content=activity.xlsx(db, f),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"', **NO_STORE})


@router.get("/api/activity/{section}", dependencies=[Depends(require_supervisor)])
def activity_section(section: str, response: Response, args: FilterArgs = Depends(),
                     page: int = Query(1, ge=1, le=100_000), size: int = Query(activity.PAGE_SIZE, ge=1,
                                                                                 le=activity.MAX_PAGE_SIZE),
                     db: Session = Depends(get_db)):
    if section not in activity.SECTIONS:
        raise HTTPException(status_code=404, detail="Unknown section.")
    f = args.parse(db)
    response.headers.update(NO_STORE)
    return activity.SECTION_FUNCS[section](db, f, page, size)
