"""Who may change stock in which Part of the warehouse (server-side; hidden buttons are not security),
and the brand rule: Von Dutch / Valentino Orlandi / Ed Hardy (VD / VO / ED) styles are always Part 2, so they are
refused on a Line (Part 1) for EVERYONE, admins included.

A user's `assigned_zone` limits every stock WRITE to one Part:
    ALL_ZONES            -> every Part (as before)
    PART_1_ALLBIRDS      -> Part 1 only (Allbirds, Lines)
    PART_2_VD_VALENTINO  -> Part 2 only (VD / VO / ED, Rows)
ADMIN is never limited. Reading (lookups, maps, exports) is not limited by the zone.
An unknown zone value refuses every write (fail closed) until an admin sets a valid one.
"""
from typing import Optional

from fastapi import HTTPException

ROLES = ("ADMIN", "MANAGER", "PART_1_LEAD", "PART_2_LEAD", "STAFF")
ZONES = ("ALL_ZONES", "PART_1_ALLBIRDS", "PART_2_VD_VALENTINO")
ZONE_PART = {"PART_1_ALLBIRDS": "PART_1", "PART_2_VD_VALENTINO": "PART_2"}
PART_LABEL = {"PART_1": "Part 1 (Allbirds)", "PART_2": "Part 2 (VD/VO/ED)"}

# user_access_changes keeps only valid new values (old values are recorded as they were).
ACCESS_CHANGE_CHECKS = {
    "ck_user_access_changes_new_role": "new_role IN (" + ", ".join(f"'{r}'" for r in ROLES) + ")",
    "ck_user_access_changes_new_zone": "new_zone IN (" + ", ".join(f"'{z}'" for z in ZONES) + ")",
}
ACCESS_CHANGES_APPEND_ONLY_FUNCTION = (
    "CREATE FUNCTION user_access_changes_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN RAISE EXCEPTION 'user_access_changes is append-only (% refused)', TG_OP; END $$"
)

PART2_BRANDS = ("VON DUTCH", "VALENTINO", "ED HARDY")  # as app/location_engine.py names them

_UNLIMITED = None
_NO_PART = "NONE"


def require_part2_brand_off_lines(loc_meta: dict, what: str = "") -> None:
    """400 if a VD / VO / ED style (brand taken from the style code by build_location_info) would be placed on a
    Line. Applies to every user. Call it with the build_location_info() result BEFORE anything is changed."""
    if loc_meta.get("brand") in PART2_BRANDS and loc_meta.get("line"):
        prefix = f"{what}: " if what else ""
        raise HTTPException(status_code=400, detail=(
            f"{prefix}{loc_meta['brand'].title()} styles (VD/VO/ED) belong in Part 2 (Rows) and cannot be placed on "
            f"Line {loc_meta['line']}. Use a Row location. Nothing was saved."))


def allowed_part(user) -> Optional[str]:
    """None = may write to every Part; otherwise the one Part this user may write to."""
    if (user.role or "").strip().upper() == "ADMIN":
        return _UNLIMITED
    zone = (user.assigned_zone or "").strip().upper()
    if zone == "ALL_ZONES":
        return _UNLIMITED
    return ZONE_PART.get(zone, _NO_PART)


def require_part_write(user, *parts: Optional[str], what: str = "") -> None:
    """403 unless the user may write to every Part given (e.g. the row's Part before AND after an edit).
    Call it BEFORE anything is changed; a sheet calls it inside its transaction, which then rolls back."""
    allowed = allowed_part(user)
    if allowed is _UNLIMITED:
        return
    prefix = f"{what}: " if what else ""
    if allowed == _NO_PART:
        raise HTTPException(status_code=403, detail=(
            f"{prefix}your assigned zone '{user.assigned_zone}' is not recognised, so you cannot change stock. "
            "Ask an admin to set your zone on the Give Access page. Nothing was saved."))
    for part in parts:
        if part != allowed:
            raise HTTPException(status_code=403, detail=(
                f"{prefix}your access is limited to {PART_LABEL[allowed]}; this is "
                f"{PART_LABEL.get(part, 'outside your zone')}. Nothing was saved."))
