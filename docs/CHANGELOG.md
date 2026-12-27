# Changelog

## Floor app: Add box "Photo" button (branch `feature/photo-button`, not deployed)

No migration, no database change. New environment variable ANTHROPIC_API_KEY (optional; without it the button says
"Photo not available - type style and color"). New package: anthropic.
- Add box -> contents form: a "Photo" button at the top right of each Style / Color block. One photo of the carton
  (phone camera, closes right away) -> POST /api/floor/photo-style -> Claude (claude-haiku-5-5, vision, strict JSON)
  reads style and color only -> those two fields are filled. Sizes and pcs stay as typed; nothing is saved until Save.
- A style or color that is not one of ours (Part 2 stock rows or box lines) shows its field yellow: "not one of your
  styles - check". Values that do not look like a style / color are dropped, never invented.
- The photo is not stored or logged; the key is never sent to the browser or logged. No key, an error, a refusal or
  more than 10 seconds -> "Photo not available - type style and color".

## Office report: Activity (branch `feature/activity-report`, not deployed)

No migration, no database change, no new environment variable. Read only: the report only runs SELECT queries.
- New page /activity (ADMIN and MANAGER, office login; link "Activity" on the dashboard next to Audit). Works on PC
  and phone. Period: Today / Yesterday / Last 7 days / a date range (366 days at most), in California calendar days
  (America/Los_Angeles; PostgreSQL does the summer / winter time). Filters: user, spot or row (R93 = every R93-... spot),
  style (starts with), device.
- Tiles: spots added / switched off / on; blank labels printed; boxes filled and mapped (boxes, pcs); pcs taken out by
  reason; boxes moved; recounts (spot counts, difference pcs, boxes missing / found); review flags opened / reviewed;
  other stock out (office edits, sheets, picks).
- Sections, newest first, paged by the server (50 a page), totals at the bottom: Spots (location_changes), Boxes
  (box_events, with what was in the box, take-out reason and order #), Stock movements (every movement, Part 1
  Allbirds rows included; totals per type, per spot, per style), People (actions, pcs in / out / moved, devices, first
  and last activity).
- Device: nothing records it per action, so it is the sign-in that person had open at that moment (floor phone name,
  else e.g. "iPhone · Safari"); two open sign-ins on different devices = "More than one device"; none = empty.
- Download (.xlsx): Summary, Spots, Boxes, Movements, People, same filters (100,000 rows per sheet at most).
- Box card (floor scanner and office Lookup, /api/boxes/lookup): the box's whole story from box_events, oldest first,
  California time, plain words: printed, filled (lines + pcs), mapped (spot), moved (from -> to), counted / missing /
  found, taken out (reason, Order/PO, from which spot, pcs) and some pcs taken out, voided; who, and the device when
  known. The card shows the newest 3; "Full history" shows all. An EMPTY box says at the top: "Taken out by NAME ·
  DATE TIME · REASON · Order/PO X · from SPOT · N pcs" and "This box number is used up and never used again".
  floor.js v=6, loc.js v=40.
- Tests: tests/test_activity.py, tests/js/activity.test.js; activity.html added to the static-pages check. Box story: tests/test_box_story.py, tests/js/box_story.test.js; loc.html added to the static-pages check.

## Floor app: built-in scanner mode (branch `feature/hardware-scanner-mode`, not deployed)

No migration, no database change, no server change, no new environment variable.
- For rugged handhelds whose trigger types the code + Enter (e.g. YK927, Android 13, Scan Settings: Output Mode =
  Simulation Keyboard). Per device setting (stored on the device): a box in the phone setup, and Settings (gear) on the
  floor Home screen with a trigger test. A trigger scan with the setting never chosen offers to turn it on.
- Mode ON: no camera anywhere. Every screen takes a trigger scan without a tap: sign-in (badge), Home (search card),
  the scanner panel, and Add box / Map / Take out / Recount / Move (the step's scanner reopens with the code). Confirm
  steps (Yes / No) and "Some pcs" don't take scans. A "Ready - press trigger" sign on each step. Same beep, cards, lists;
  a second scan of the same label says "already in the list".
- Fast keys + Enter / Tab = a scan; slow typing in style / color / size / pcs fields is left alone. Fast keys typed into
  a field are taken back out, so a badge never stays in a visible field (and is still never in a URL).
- Mode OFF: exactly as before (camera). New `app/static/floor_hardware.js`; `scanner.js?v=6` on every page (off by default).

## Floor app F5: worker sign-in + sessions (branch `feature/worker-signin`, not deployed)

Migration **0013_worker_signin** (add-only): new tables `floor_devices`, `worker_badges`, `worker_pins`, `user_sessions`,
`sign_in_failures`; no existing row changes. DB guards: never deleted; a session, badge, PIN or phone can only be ended
once. Downgrade refuses once anybody has signed in. No new environment variable.
**Everyone logs in once after the deploy** (the old `warehouse_users.session_token` is not read any more; the column stays).
Steps: `docs/f5-deploy-checklist.md`.
- /floor has its own sign-in screen: scan a badge (camera or Bluetooth), or tap a name + 4-digit PIN. Only on phones an
  admin set up once, on the phone. 5 wrong PINs -> locked 15 min. Signed out after 30 min without a tap, 12 h at most. The
  same worker goes on with the same list; another worker starts clean. "Not you? Sign out" at the top.
- A badge / PIN sign-in has floor rights only, also for managers and admins. The office login works on /floor as before.
- One session per device: a login no longer signs out the user's other devices; Logout ends this device only. Office
  sessions end after 14 days (now checked by the server too). Only token hashes are stored.
- New admin screen **Sessions** (/sessions): active sessions (Sign out / Sign out everywhere), login history, failed
  sign-ins (never what was typed), badges (print, reprint, revoke), PINs (new PIN, shown once), phones.
- Badges print on 4x2 by default; Avery 6240 is an option with a "tight, test-print first" warning. The code is not printed
  as text and exists only on the label (hash stored), so printing again always makes a new badge.
- A badge code scanned or typed into a search is caught in the browser: no request, nothing in a URL.
- Revoke access also ends the user's sessions, badge and PIN. A user with history cannot be deleted (clear message).

## Floor app F4: Take out, Recount, Move + review flags (branch `feature/floor-takeout-recount-move`, not deployed)

Migration **0012_review_flags** (add-only): new table `review_flags`; no existing row changes. DB guard: never
deleted; only "reviewed" (who, when, note) can be set, once. Downgrade refuses while any flag exists. No new
environment variable.
- /floor: Take out, Recount and Move are real floor flows for STAFF, MANAGER and ADMIN (the links to the office
  screens are gone; the scan card buttons Map here / Recount / Move / Take out open the floor flows). Every change is
  a stock movement / box event with the user and time. Allbirds (Part 1) stock refused everywhere.
- Take out (no limit): scan boxes (camera stays open, list with ×, running total) or a spot (= all its boxes in stock;
  loose pieces stay). "Some pcs" per box (never more than the box has). Reason required: Picked for order (order #
  required) / Damaged / Return to vendor / Correction. Confirm "Take out N boxes (X pcs) for ...?" -> STOCK_OUT from
  the spot rows (never below 0; a row left at 0 is hidden with a DEACTIVATE movement), whole boxes EMPTY (EMPTIED),
  some pcs: lines replaced by what is left (CONTENTS_CHANGED). One transaction, all or nothing. Only IN_STOCK boxes.
  More than 10 pcs for Damaged / Return to vendor / Correction -> TAKE_OUT review flag per spot (never blocks).
- Recount (blind): scan the spot, every box seen, the loose pcs of each item ("No loose pieces (all 0)", "+ Item not
  in the list"), "Spot done". The floor never sees expected numbers (`/api/floor/recount/preview` returns only what
  to fix). The worker's count applies (no manager limit on the floor; the office Count keeps managers ±10 per line,
  admins above). Unscanned IN_STOCK boxes -> MISSING; a MISSING box scanned -> found (back in stock here). When the
  line differences add up to more than 10 pcs (either way: +8 and -8 = 16) -> RECOUNT review flag.
- Move: scan boxes, then the new spot -> confirm "Move N boxes (X pcs) to SPOT?" -> same rules as /move.
- Office Dashboard: "Needs review" panel (spot, who, when, expected vs counted, lines) with "Reviewed" + note for
  managers / admins (`GET /api/review-flags`, `POST /api/review-flags/{id}/reviewed`).

## Floor app F3: + Add box and Map (branch `feature/floor-add-map`, not deployed)

No migration (0011 already allows BLANK -> WAITING -> IN_STOCK), no new environment variable.
- Floor workers (STAFF, and ADMIN / MANAGER) may use these two flows; Recount and Move stay supervisor only. Every
  change is recorded with the logged-in user and the time. New endpoints in `app/floor_api.py`: `POST
  /api/floor/add-box`, `GET /api/floor/spot`, `POST /api/floor/map/preview`, `POST /api/floor/map/apply`.
- + Add box: scan 1 or many blank box labels with the camera open (list with ×, no duplicates, any box that is not
  BLANK refused with its state; anything else: "Not an Alexander box label"), then "Enter contents for these N boxes":
  style + color once and a size grid XS S M L XL 2XL 3XL + "add size" (pcs per box), "X pcs per box · N boxes · total
  Y pcs", "+ Another style/color" for mixed boxes, "Same as last box". Save -> every box WAITING with the same lines and
  its own FILLED event (who / when / what), ONE transaction: one bad label = nothing saved, the bad label named. Toast
  "N boxes saved · X pcs each · Y total"; the camera opens again for the next batch. No stock movement yet (decision
  B). Refused, nothing saved: empty style / color / size, pcs not a whole number above 0, an Allbirds style, an item
  entered twice. The box rows are locked while saving (in id order), so two workers can never fill the same label.
- Map: scan a spot (must be an active storage spot; shows "Empty" or "Has X pcs / N boxes"), scan WAITING boxes
  (handheld; list with ×, running total; any other box refused with the reason; no duplicates), "Map N boxes" ->
  "Add N boxes (X pcs) to SPOT?" -> Yes. Each line goes into the spot's stock rows like a typed Map line (same
  style / color / size -> that row, STOCK_IN; else one new row, NEW_ENTRY); boxes IN_STOCK at the spot, lines linked
  to the rows (old lines kept as replaced), MAPPED events. One transaction, all or nothing; a stale preview is refused.
- Dashboard: "Waiting to be mapped: N pcs in M boxes" next to Total Stock (`/api/stats` `waiting_boxes`,
  `waiting_pieces`; not counted in stock). Scanner card of a WAITING box: "Filled by NAME on DATE".
- The office Map / Count / Move still refuse WAITING boxes ("Map it first with the floor app").

## Floor app F2: /floor home, universal scanner, search (branch `feature/floor-app`, not deployed)

No migration, no database change, no new environment variable. Read only: the floor app only makes GET requests to
existing APIs (`/api/locations/lookup`, `/api/boxes/lookup`, `/api/styles/...`, `/api/auth/me`).
- `/floor` (any logged-in user; not logged in -> `/login?next=/floor`): dark mobile app, one column, 52 px+ buttons.
  HOME: search "Search style, box, spot" with a scan icon, big black SCANNER button, + Add box / Map / Take out /
  Recount / Move. Add box and Take out show "Coming next" (F3 / F4). Map, Recount and Move open the existing screens,
  which are ADMIN / MANAGER only: for staff they are greyed out ("Supervisor only for now").
- SCANNER: handheld mode, the camera stays open; a result card slides up after each read (beep + vibrate). Spot ->
  pieces, boxes, styles, "Map here" / "Recount"; box -> state in plain words, contents, spot, "Move"; style -> every spot
  and the total; product barcodes (UPC / EAN) and anything else -> "Not an Alexander label", nothing changes.
- Search: style / box / spot typed -> the same cards (close style matches offered). Bluetooth trigger scanners
  (keyboard wedge: fast text + Enter) count as a scan, also when nothing is focused.
- PWA: `/floor/manifest.webmanifest` (standalone, `#111827`, 192 / 512 / maskable icons, apple-touch-icon): "Add to
  Home Screen" opens it full screen. No service worker (no offline copy of stock data).
- `scanner.js` (`v=4` on every page): `continuous` option (handheld mode, same code reported once while in view),
  `Scanner.card()` / `showCard()`. One-read mode unchanged.
- `/stock-scan?mode=count&code=R3-S5-L2` and `/move?box=LPN10000001` open with the spot / box filled in.
- Tests: `tests/test_floor.py`, `tests/js/floor.test.js`, handheld tests in the scanner tests; the static-pages check
  covers `floor.html` and now ignores text in strings and callback parameters.

## Floor app F1: blank box labels (branch `feature/blank-labels`, not deployed)

**Migration 0011 (add-only, no existing row changes).** Take a production backup before deploying, as for 0010.
- New box states: BLANK (printed, nothing in it, no spot, source PREPRINT), WAITING (filled, no spot, not in stock until
  mapped) and VOID (spoiled / lost blank label, reason required, final). New events BLANK_CREATED, FILLED, VOIDED.
- Database guard: a new box starts BLANK (PREPRINT only) or IN_STOCK; BLANK -> WAITING or VOID; WAITING -> IN_STOCK only;
  nothing goes back to BLANK; VOID and EMPTY are final; lines only on IN_STOCK / MISSING / WAITING boxes; a WAITING box
  must have lines (checked at commit). Downgrade refuses while any blank-label box or event exists.
- `/boxes` "Blank box labels" (ADMIN or MANAGER): create 1-1000 blank labels and print them (Avery 6240 with start
  position, or 4x2): Code 128 + the number only. The exact numbers are listed (gaps possible, never reused). Labels
  created but never printed are listed with "Print them". Reprint (reason) or void (reason) by number or range.
- Fix: Map / Count / Move treated any box state other than IN_STOCK / EMPTY as MISSING. They now refuse BLANK,
  WAITING and VOID boxes with their own message (before 0011 no such box could exist).
- Lookup (`/loc`) says what a blank / waiting / voided box is (`loc.js?v=38`). Box label prints allow up to 1000 labels.
- Test helper `tests/label_pdf_reader.py`: Code 128 set C value 99 is the digits "99" (it was read as a code switch).
- Filling (Add box), mapping waiting boxes and the dashboard "Waiting to be mapped" line come with F3.

## Fix: dashboard style search and QUICK buttons (branch `fix/dashboard-search`, not deployed)

No migration, no database change.
- The cleanup deleted `inbound_client.js`, which also held `jsArg()`, still used by `app.js` for the QUICK buttons, the
  search dropdown, the selected-style chips and the Line / Row map. `jsArg()` now lives in `app.js` (`?v=37.1`).
- `tests/test_static_pages.py`: every function the dashboard and Sheet Entry call must exist in their scripts, and the elements the
  dashboard search needs must be in `index.html`. Runs without node.

## Cleanup: header title / badge, Add Receiving + Inbound Queue, Photo AI Scan, QR header button (branch `cleanup/header-receiving-photo-ai`, not deployed)

No migration, no database change: the `inbound_shipments` / `inbound_shipment_items` tables and their rows stay
(2 shipments on production), and so do their model classes (feature removed, table and history kept). Old
`RECEIVING` stock movements stay in the history.
- Dashboard header: the title "Alexander Warehouse • Location Lookup" and the Records badge are gone.
- Add Receiving removed completely: header, mobile "Receive" and Sheet Entry buttons; the 6 modals on the dashboard
  and on Sheet Entry (intake, document upload / AI, staging, admin approval, document preview, manual receiving);
  `inbound_client.js` and the receiving part of `app.js`; routes `POST /api/receiving` and `/api/inbound/*`
  (parse-docs, shipments, approve, reject, delete); `app/llm_parser.py` (Gemini); the schemas. The Inbound Queue was
  part of it (approval of those shipments) and is gone too. Stock comes in through Sheet Entry, Add Stock, Map.
- Photo AI Scan removed completely: the buttons, the `/scan` gateway, the local auto-start of vision-llm-service,
  `/api/internal/catalog` and `/api/internal/styles/lookup` (only vision used them) and `services/vision-llm-service/`.
- "QR Labels (4x6)" header buttons removed (dashboard and Sheet Entry). These were the Allbirds pick-station QR labels
  (Part 1), not Part 2 location labels: Sheet Entry keeps a small link "Allbirds pick-station labels (Part 1)" to
  `/pick/labels`. picking-service and the `/pick` gateway are unchanged.
- Env vars no longer read: `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GEMINI_MODEL`, `VISION_SERVICE_URL`.
- After deploy (by hand, not in this branch): the Railway services `vision-llm-service` and `receiving-check-dev` are
  no longer used by the app.
- `app.js?v=37.0`, `auth_client.js?v=37.0`.

## Labels: Avery 6240, location labels Code 128 only; spots from /locations (branch `feature/labels-and-spots`, not deployed)

No migration (location changes use the existing `location_changes` actions CREATE / DEACTIVATE / REACTIVATE).

**Labels**
- New size **Avery 6240** (2-5/8 x 1 in, 30 per Letter sheet, 3 across x 10 down, top margin 0.5 in, left 0.1875 in,
  column pitch 2.75 in, no row gap; `app/label_sheets.py`) for box labels and location labels. **Start at position N**
  (1 = top left, across, then down) uses up a partly used sheet. Print at 100 % / actual size. The 4x2 (and 4x6)
  labels are unchanged in size.
  - Box label: line 1 box number (bold 11 pt) + `TOTAL n PCS` right-aligned; line 2 `STYLE · COLOR · SIZE qty` in bold,
    10 pt down to 6.5 pt to fit; several sizes or a mixed box list them on line 2 and end with `+n more` when they don't
    fit (text that is too long ends with `…`, never cut silently); a reprint says `REPRINT` on line 1. Code 128 of the
    box number, bars 0.0135 in, 0.48 in tall, 10-module quiet zones (the sample printed and scanned OK).
  - Location label: the code big on top, Code 128 under it (same bar width).
  - `/boxes` and the Map "Print box labels" button: size 4x2 or Avery 6240 (+ start position).
    `POST /api/boxes/labels.pdf` takes `size` (`4x2` default, `6240`) and `start` (1-30, 6240 only). A bad size or
    start prints nothing and records nothing.
  - `/locations`: size 4x6, 4x2 or Avery 6240 (+ start position) for one spot, a row, all, codes / ranges and ticked
    spots. `GET /api/locations/labels.pdf` and `/labels/test.pdf` take `size=6240` and `start=`.
- **Location labels are Code 128 only (no QR)**, every size: 4x6 = code, description, PART 2, a large barcode with the
  code under it; 4x2 = the code large across the top, description, a wide barcode. Old labels with a QR still scan.
  `LOCATION_LABEL_QR` and `LOCATION_LABEL_BASE_URL` are no longer read; `LOCATION_LABEL_SIZE` takes `4x6`, `4x2` or
  `6240` (anything else = 4x6).
- Tests read every barcode back out of the generated 6240 PDFs (every position, two sheets, from a start position) at
  300 and 600 dpi and decode it as Code 128 in pure Python (start, checksum, stop, quiet zones); with node installed,
  the vendored zxing-wasm reads them too.

**Spots from /locations (ADMIN or MANAGER; dashboard button "Spots")** - `app/location_spots.py`
- The page is open to managers: labels, the layout, add spots, switch off / on, layout download. The workbook import,
  empty-row cleanup, linking and unlinking stay ADMIN only (sections hidden for managers; their APIs still refuse).
  `GET /api/locations/summary` (read only) is now ADMIN or MANAGER.
- **Add (add-only, rectangle rule):** a row is a rectangle (shelf sections x shelf levels, ground front levels, ground
  back levels; the wall has front and back levels). Spots are added by making the row (or wall) bigger, or by giving a
  new row its size; every spot of the bigger rectangle that does not exist yet is created. A smaller number is
  refused (an add never removes). Each new spot: a `CREATE` change, source `added on /locations by <name>: <note>`.
- **Switch off / on:** codes and ranges as in "print many"; storage spots only (special spots stay in the workbook);
  a reason is required. Switching off is refused while the spot has any active stock row (even at 0 pcs) or any
  IN_STOCK / MISSING box: all or nothing. Recorded as `DEACTIVATE` / `REACTIVATE`, source
  `switched off|on on /locations by <name>: <reason>`. Never deleted.
- Preview first; apply re-plans under the import's advisory lock and refuses a stale preview (409). No stock row,
  movement or box is touched.
- **Layout download** `GET /api/locations/layout.xlsx`: the live layout as the row-size workbook (every line OK), with a
  new section **"Switched off spots"** (one code per line + its last change). Importing it unchanged changes nothing.
  `GET /api/locations/layout`: the same as JSON (rows, wall, special spots, switched-off spots, gaps).
- **Import:** reads the "Switched off spots" section: listed spots stay (or are switched) off, and a listed spot that
  does not exist yet is created switched off (`CREATE` + `DEACTIVATE`). Lines need OK; a code outside the table's rows,
  a non-storage code or a duplicate is an error.
- **Import warning** (does not block; also shown in the confirm dialog): a workbook without the "Switched off spots"
  section that would switch spots back on, and any change that undoes an add / switch made on /locations (e.g. an
  older file that would switch off spots added on the page).
- `locations.js?v=37`, `boxes.js?v=2`, `stock_scan.js?v=4`.

## Move boxes, previews as cards, Count "No loose pieces" (branch `feature/move-and-ux`, not deployed)

No migration.
- `/move` Move boxes (ADMIN or MANAGER; dashboard button "Move"): scan a box, then the new spot (the camera asks
  for the spot right after the box); preview shows one card per line, from -> to, with the pieces before / after on
  both rows; apply. Same rules as a box moved by Map (`app/box_stock.py`): each line `MOVE_OUT` from its row,
  `MOVE_IN` to the row at the new spot (same item and pcs per box, or a new row), box lines re-linked, box location
  changes, event `MOVED`; a row left at 0 pcs is hidden with a `DEACTIVATE` movement. All boxes or nothing.
  Refused: special and switched-off spots, MISSING / EMPTY / unknown boxes, boxes already at that spot, non-Part-2
  (Allbirds) rows, an old row with fewer pieces than the box says, a stale preview. The spot stays set after Apply,
  so the next box goes to the same spot. Movement reasons start "Move <spot>". `POST /api/move/preview`, `/apply`.
- `/stock-scan`: the mode is shown big at the top (MAP amber, COUNT blue); Count has a "No loose pieces (all 0)"
  button that puts 0 in every loose-pcs field (only when tapped; the count stays blind); previews are one card per
  line / box (`preview_cards.js`) instead of wide tables. `stock_scan.js?v=3`.

## Boxes (LPN), part 2: Map and Count by box (branch `feature/boxes-map-count`, not deployed)

No migration (uses the 0010 tables). Logic: `app/box_stock.py` (the Map / Count plans moved there from
`app/stock_scan.py`; typed lines without boxes behave exactly as before).
- Map (`/stock-scan`): after the spot, scan boxes (camera keeps scanning until Cancel, or scanner gun / typed).
  - A box IN_STOCK at this spot: "already here", nothing changes.
  - A box IN_STOCK at another spot: moved here. Each line `MOVE_OUT` from its row there and `MOVE_IN` to the row here
    (same style / color / size / pcs per box, or a new row); refused if that row has fewer pieces than the boxes say.
    A row left at 0 pcs is hidden with a `DEACTIVATE` movement (history kept). Box lines re-linked (old lines marked replaced, never
    edited); event `MOVED` from / to.
  - A MISSING box: found; its pieces come back (`STOCK_IN` "box found"); state IN_STOCK; event `FOUND`.
  - EMPTY, unknown or twice-scanned boxes are refused.
  - New "Boxes" field next to Pcs/box: Qty fills in as Boxes x Pcs/box (still editable for loose pieces on top); the
    line makes that many new boxes of Pcs/box each (event `MAPPED`), with "Print n box label(s)" right after Apply.
  - "Here now" shows pieces in boxes per row and the boxes at the spot; the preview shows Boxes per line and every
    scanned box with what happens to it.
- Count (`/stock-scan`): scan every box at the spot and type the loose pieces of every row (blind: no quantities and
  no box list before the preview). Per row: counted = loose + the scanned boxes' pieces.
  - A scanned box recorded at another spot is first moved here (`MOVE_OUT` / `MOVE_IN`); a MISSING box that turns up
    comes back (`STOCK_IN`). Then each changed row is set to the count (`SET_EXACT`); rows counted 0 are hidden
    (history kept). The manager limit (10 pcs per line) applies to that set-to-count difference only.
  - IN_STOCK boxes recorded here but not scanned become MISSING (event `MISSING`); their pieces are not counted, so a
    missing box bigger than 10 pcs needs an admin. Scanned boxes get a `COUNTED` event.
  - "Confirm count": when nothing changes but boxes were scanned, Apply still records a `COUNTED` event on every
    scanned box (no stock movement), so the spot has a "last counted" record. Nothing changed and no box scanned:
    nothing to record (as before).
  - The preview lists before / boxes in / loose / in boxes / counted / difference per row, every scanned box, and the
    boxes that will become MISSING.
- Apply locks the spot, its rows, the scanned boxes, the boxes recorded there and the rows the boxes come from, and
  refuses if anything changed since the preview. Every stock change is a movement with the logged-in user; every box
  change a box event with the user. Nothing is deleted; Allbirds and special / deactivated spots are refused.
- `stock_scan.js?v=2`.

## Boxes (LPN), part 1: Label boxes, 4x2 box labels, Lookup by box (branch `feature/boxes`, not deployed)

- Migration `0010` (after `0004a`), add-only, changes no existing row:
  - `boxes`: one physical carton, number `LPN` + 8 digits from `box_number_seq`, starting at `LPN10000001` (never the
    same as a test label `LPN00000001...` from the parked receiving branch). State `IN_STOCK` / `MISSING` (both at a
    location) or `EMPTY` (final, the number is never reused). Source `SHELF` (`RECEIPT` reserved for receiving later).
    DB guard: never deleted or truncated; code, number, source and creator never change.
  - `box_lines`: style / color / size / qty and the Part 2 stock row (`item_id`) the pieces belong to; mixed boxes
    allowed. Never deleted or edited: a change marks the line replaced (once) and adds a new one.
  - `box_events`: append-only (trigger), every box action with who, when, from / to spot and a note; a reprint must
    have a reason. Downgrade refuses while any box is recorded.
  - Names chosen not to clash with the parked receiving branch (`lpns`, `lpn_*`, `receipt_*`, revisions 0005-0008).
- `/boxes` Label boxes (ADMIN or MANAGER; dashboard button "Label boxes"): scan a Part 2 storage spot, then
  "Whole row = 1 box", "n box(es) of <pcs/box>" (the rest stays loose) or a mixed box from typed pieces; preview, save.
  Labelling moves no stock and writes no stock movement (the pieces are already on the shelf); each box gets a
  `LABELLED` event under the logged-in user. The pieces in boxes can never be more than the row has. Allbirds styles,
  special spots and deactivated spots are refused. Apply recomputes the plan under locks and refuses a stale preview.
- Box labels, 4 x 2 in, Code 128 only (no QR): box number and `TOTAL n PCS` on top, style · color (or
  `MIXED · n lines`), then the sizes with pcs in size order in bold, up to 14 pt, wrapping to 2 lines if needed. Mixed
  boxes show up to 3 lines "STYLE COLOR SIZE qty" and "+n more", with a slightly shorter barcode. The barcode has bars
  of whole 203-dpi dots (4+ dots), quiet zones left and right, is at least 0.4 in tall and sits 0.14 in above the
  bottom edge. Text that does not fit ends with "+n more" or "…" (full contents in Lookup). First print is recorded (`LABEL_PRINTED`); a reprint needs a reason
  (`REPRINTED`, the label says REPRINT). Empty boxes are never relabelled.
- Lookup (`/loc`): accepts a box number (scan or type): contents, spot, state, last 10 events and "check" warnings
  when the stock rows no longer match the box (shown, never fixed automatically). A location also lists its boxes and
  pieces in boxes (`/api/locations/lookup` gains `in_boxes`, `boxes`, `pieces_in_boxes`; older keys unchanged).
- `scanner.js`: `acceptBox`, `acceptLocationOrBox` (`?v=3`).

## Fix: camera scanner "freezes" after a read (branch `fix/scanner-freeze`, not deployed)

- After a successful scan (beep) the scanner overlay stayed on screen: it was hidden with the `hidden` attribute, but
  its Tailwind `flex` class overrides that, so the black overlay covered the page and its buttons did nothing useful
  (the lookup ran underneath). `scanner.js` now shows/hides with an inline `display` style.
- A closed scanner no longer restarts the camera when Switch camera is tapped (it used to start a camera and a decode
  loop that never stopped).
- `scanner.js?v=2` on `/loc` and `/stock-scan` so phones load the fixed file.
- New test `tests/js/scanner_flow.test.js` runs the scanner's real browser code in a fake DOM (fails on the old code).

## Camera scanner, Map location and Count location (merged in PR #8)

- Shared camera scanner `app/static/scanner.js` (zxing-wasm 3.1.8, reader b from `/scan-test`): back camera, centre
  scan box, continuous autofocus where allowed, beep + vibrate; QR, Code 128, UPC-A, EAN-13, Code 39, GS1-128. A read
  counts only when the same text is decoded twice within 1 s. "Type it" box in the overlay for phones without a camera.
  The library is served by the app from `app/static/vendor/zxing-wasm-3.1.8/` (no CDN); tests check its SHA-256
  against the npm release. `.gitattributes` keeps those files byte-for-byte. `.wasm` is served as `application/wasm`.
- `/loc`: new Scan button (camera) that reads a location label (plain code or the old link QR) and opens it.
- `/stock-scan` (ADMIN or MANAGER; dashboard button "Map / Count"), Part 2 storage spots only, no database change:
  - Map location: scan the spot, add stock lines. The same style/color/size/pcs-per-box already active there gets the
    pieces (STOCK_IN); otherwise a new row linked to the spot (NEW_ENTRY). Allbirds styles are refused; a different
    pack size of an item already there is flagged for a person to fix, never guessed.
  - Count location: blind count of every active row (no quantities shown until the preview) plus found lines. Preview
    shows before → counted → difference and flags lines where pieces go down. Apply: SET_EXACT per changed row, rows
    counted 0 set to 0 and deactivated (history kept), found lines NEW_ENTRY; unchanged rows get no movement.
    A MANAGER can apply only if every line differs by at most 10 pcs; bigger differences need an ADMIN.
  - Every change is a stock movement under the logged-in user's name with the reason "Map/Count <spot>: <note>".
    Apply recomputes the plan under row locks and refuses if anything at the spot changed since the preview.
- `GET /api/locations/lookup` uses the same "rows at a spot" rule (`app/stock_scan.py:rows_at`); output unchanged.

## Fast scanner test and location labels (branch `feature/fast-scanner`, not deployed)

- `/scan-test` (ADMIN only, no database change, nothing saved on the server): compares barcode readers on the device in
  hand, back camera at 1280x720 or 1920x1080, continuous autofocus where the device allows it, centre scan box, beep +
  vibrate (Android) on each read.
  - a) the current reader (ZXing JS 0.21.3, the receiving settings), b) zxing-wasm 3.1.8, c) the browser's
    BarcodeDetector (Android Chrome; not on iPhone / iPad), and "a + b + c on the same frames".
  - d) Scandit 8.7.2, e) STRICH 1.18.1, f) Dynamsoft 11.6.5000: each loads only when its key is set
    (`SCANDIT_LICENSE_KEY`, `STRICH_LICENSE_KEY`, `DYNAMSOFT_LICENSE_KEY`); keys are never in code or logs and are sent
    only to admins (`GET /api/scan-test/config`, `Cache-Control: no-store`). Not yet run with a real key.
  - d) uses Scandit SparkScan (the trial licence is for SparkScan): Scandit's own UI and camera, continuous scanning,
    its sound/haptics off (the page gives the same beep for every reader); the resolution choice does not apply to it.
  - Measures load time, camera open, first read, time per scan (median / p90), decode ms per frame and which formats were
    read. Results stay on the device (table + CSV download).
  - Printable test sheet `GET /api/scan-test/sheet.pdf`: QR, Code 128, UPC-A, EAN-13, Code 39, GS1-128, a small Code 128
    and the label QR + barcode. Every code was decoded back to its value with zxing-wasm before release.
- Location labels:
  - QR = the plain address (e.g. `R8-S32-L2`), same as the Code 128. `LOCATION_LABEL_QR={base}/loc/{code}` brings the
    link back. QR codes are always regular QR, never Micro QR (segno picks Micro QR for short text).
  - Size per print on `/locations`: 4x6 or 4x2 (`size=` on `GET /api/locations/labels.pdf`).
  - Print many: codes and ranges (`R8-S30-L1..R8-S32-L4` = sections 30-32, levels 1-4 of row 8; wall and ground ranges
    by level), or ticked from a row. Check first (`GET /api/locations/labels/selection`): missing and deactivated spots
    are listed, not printed; input that is not understood prints nothing; at most 500 labels per print.
  - Test label: `GET /api/locations/labels/test.pdf?size=4x6|4x2` (R8-S32-L2, real layout, reads nothing).
- `scripts/scan_test_tunnel.ps1`: temporary HTTPS access for phones through a Cloudflare quick tunnel, LOCAL database only
  (refuses any non-local `DATABASE_URL`), app on 127.0.0.1, app and tunnel end together when the script ends.

## Allbirds gender (branch `feature/allbirds-gender`, not deployed)

- Migration `0004a` (after `0004`; the receiving migrations `0005`-`0008` join it later through a merge migration): new
  empty, nullable `inventory_items.gender`. DB checks: only `MEN` / `WOMEN` (or empty), and only on Allbirds (Part 1)
  rows. Changes no row. Downgrade refuses while any row has a gender.
- Stored `MEN` / `WOMEN`, shown "Men" / "Women". Typed values Men / Women / M / W (any case) are accepted; anything else
  is refused (400), never guessed (`app/gender.py`).
- Manage, edit a row: Allbirds rows have a Men / Women select. A change is part of the recorded `ROW_EDIT`
  ("...; gender empty -> Women"). Leaving the field out of the request keeps the gender. Gender on a Part 2 row (or moving a
  row with a gender to Part 2) is refused.
- Manage, sheet grid and CSV upload: optional Gender column (CSV header `GENDER`, `MEN_WOMEN` or `MEN/WOMEN`). New
  Allbirds rows get it; an existing row with no gender gets it, noted in that row's movement ("; gender set to Women"); a
  row that already has the OTHER gender is never overwritten: the whole sheet is refused, naming the row. Gender on a
  Part 2 line refuses the sheet.
- Exports: `GENDER` column (Men / Women / empty) after `BOX #`; the audit export has it before `ACTIVE`. Older columns
  keep their positions.
- `/admin/gender` (ADMIN only): upload the recount gender map (`row_id, style, size, line, section, level, men_women`),
  preview (changes nothing), apply exactly that preview. Each line is checked against the row with that id: it must
  exist, be active, be Allbirds and still have the same style, size and line / section / level. Mismatches, and rows
  that already have the other gender, are listed and skipped. Lines with an empty `men_women` are left alone. Apply runs in
  one transaction under a lock, refuses a stale preview (409), and gives each row a recorded 0-pc `GENDER_SET`
  movement with the admin's name ("Gender set to Men (gender map <file> sha256:<hash>)"). API:
  `POST /api/gender-import/preview`, `POST /api/gender-import/apply`.

## Part 2 locations, step B (branch `feature/part2-locations`, not deployed)

- Migration `0004`: new table `locations` (Part 2 location master) and an empty, nullable `inventory_items.location_id`.
  - Codes: shelf `R<row>-S<section>-L<level>`, ground `R<row>-GF-L<level>` / `R<row>-GB-L<level>`, wall `W-SF-L<level>` /
    `W-SB-L<level>` (no section numbers), special `R-RECV` / `R-STAGE` / `R-DAMAGE`. Check constraints keep every code equal to
    its coordinates (`app/location_codes.py`); every storage spot has a level >= 1; codes unique; `created_by` required.
  - `location_id` can only be set on Part 2 rows (DB check), so Allbirds can never be linked. FK is `ON DELETE RESTRICT`.
  - Creates no locations and changes no inventory row. Downgrade refuses while any row is linked.
  - `location_changes`: append-only record (DB trigger refuses UPDATE / DELETE / TRUNCATE) of every create / deactivate /
    reactivate, with who, when and the source file.

## Part 2 locations, steps D0-D3 (same branch, not deployed)

- D0 (`/locations` step 4, admin): deactivate active Part 2 rows at qty 0, preview first. Rows at spots that no longer
  exist are always included; rows at 0 at spots that still exist (e.g. "to be counted") only when ticked. Each row gets a
  recorded `DEACTIVATE` movement. Rows with stock and Allbirds rows are never included.
- D1/D2 (`/locations` step 5, admin): match report (also as CSV) of active Part 2 rows to active locations; apply links
  exactly the report: `location_id` set, a recorded 0-pc `LOCATION_LINK` movement per row. Refused while any row with stock
  has no spot (or is linked elsewhere), or when the report is stale (409). No quantity changes.
- D2 undo (`/locations` step 6, admin): unlink a whole D2 link run (default: the last one) or every row at one location
  code; preview first. Each row gets a recorded 0-pc `LOCATION_UNLINK` movement; quantities never change. A run undo skips
  rows edited or moved since that run (listed). Each D2 run now writes its run id into the `LOCATION_LINK` reasons
  ("Linked to location R4-S21-L1 [link run 3f2a9c1b7d10]"). API: `GET /api/locations/unlink/runs`, `GET .../unlink/preview`,
  `POST .../unlink/apply`.
- D3: Part 2 create, edit, sheet IN/SET, receiving, inbound approval and reactivate resolve the spot and set
  `location_id`. With `PART2_LOCATIONS_ENFORCED=1` a spot that is not an active location is refused with a 409 naming the
  spot (a sheet is not saved at all). Off by default until D2 is done. Allbirds is never checked or linked.
- API (ADMIN only): `GET /api/locations/empty-rows/preview`, `POST .../empty-rows/apply`, `GET /api/locations/link/preview`,
  `GET .../link/report.csv`, `POST .../link/apply`.
- Deploy steps: `docs/DEPLOY_PART2_LOCATIONS.md` (staging sets `LOCATION_LABEL_BASE_URL` to the staging address).

## Part 2 locations, step E (same branch, not deployed)

- Zebra label PDF, one label per page: `GET /api/locations/labels.pdf?code=R3-S5-L2` | `?row=3` (or `WALL`, `SPECIAL`) |
  `?all=true`; active spots only; ADMIN or MANAGER. Print buttons on `/locations`.
- Label (default 4x6 portrait, same roll as Allbirds): the code large on top, the description and "PART 2", a line, a large
  QR (link ending with the code) with "QR: phone camera", and at the bottom a Code 128 barcode of the code only with the
  code and "Barcode: scanner gun" under it. Bars are whole 203-dpi printer dots with quiet zones. `4x2` gives a compact
  landscape layout (QR left, code + barcode right).
- Settings (env): `LOCATION_LABEL_SIZE` (default `4x6`), `LOCATION_LABEL_QR` (default `{base}/loc/{code}`; `{code}` = plain
  code), `LOCATION_LABEL_BASE_URL` (default production, `https://alexander-warehouse.up.railway.app`).
- Scan / lookup: `/loc/<code>` (what the QR opens) and `/loc` with a scan box for scanner guns; any logged-in user, read only.
  Accepts the QR link, the plain code from the barcode, or a typed code. Shows the active Part 2 rows at that spot (matched by the old
  row/section/level values until stock is linked in step D). Not logged in: login, then back to the same spot.

## Part 2 locations, step C (same branch, not deployed)

- Admin page `/locations`: choose the row-size workbook (step A format) → **Preview** (reads only) → **Apply exactly this
  preview**. Choosing the file saves nothing.
- Apply refuses (nothing changed) when: a line is not marked OK; a number is invalid; an unknown special spot is listed; a
  spot that would be deactivated still holds stock; or the locations changed since the preview (plan hash, 409). Imports are
  serialized by an advisory lock and run in one transaction.
- Spots are created, deactivated or reactivated, never deleted; every change is a `location_changes` row with the admin's id.
- Stock that sits at spots outside the table is listed, never guessed. No inventory row or movement is touched; Allbirds is
  not read.
- API (ADMIN only): `POST /api/locations/import/preview`, `POST /api/locations/import/apply`, `GET /api/locations/summary`.
- New dependency: `openpyxl` (reads the .xlsx).

## Phase 1b: foundation (branch `phase-1b-foundation`)

- **Alembic**
  - Added `alembic.ini` and `migrations/`. The DB URL comes from `app.database`, with the same rules as the app.
  - `0001` baseline: built from the local schema and identical to `warehouse_dev` (75 DDL statements). It still has to be checked against the production dump. It refuses to run on existing unstamped tables, and refuses to downgrade without `ALLOW_BASELINE_DOWNGRADE=1`.
  - `0001a`: aligns an existing database with the baseline (drift found on staging, 2026-11-26). Creates the 5 missing `inventory_items` indexes (`IF NOT EXISTS`, so a no-op on a fresh DB) and drops the server defaults on `brand`/`warehouse_part`/`placement_type` (every insert path sets them explicitly). Changes no rows. Its downgrade intentionally changes nothing (0001 = the baseline).
  - `0002`: `stock_movements.item_id` FK changed to `ON DELETE RESTRICT`. Added `inventory_items.is_active` (NOT NULL, default true, indexed). Reversible.
  - `scripts/compare_schema.py` ignores the column order inside `CREATE TABLE` (columns added later by `ALTER TABLE` sit at the end).
- **No schema changes from app code**
  - Removed `init_db()`/`create_all` and the startup `ALTER TABLE ... ADD COLUMN`.
  - Startup refuses to run if the DB isn't at the head migration.
  - Location seeding (reference data, only when the table is empty) is kept.
  - Scripts check the schema instead of creating it.
- **History protection**
  - The ORM relationship no longer cascades deletes to movements (`passive_deletes="all"`).
  - The DB enforces RESTRICT.
  - `scripts/migrate_inventory.py` now fails, changing nothing, if any row has history.
- **Deactivate instead of delete**
  - `POST /api/items/{id}/deactivate|reactivate` (supervisor; deactivating requires qty 0; audited as a 0-pc movement).
  - Deactivated rows are hidden from stats, style lookups, location search (unless `include_inactive=true`), export, the warehouse map, receiving, sheet and inbound matching, and the internal picking and vision APIs.
  - Adjust, set-quantity and edit on a deactivated row return 409.
  - **Inventory rows are never hard-deleted by the app** (staging smoke test 2026-11-26: a row without history, 48 pcs, was deleted with no recorded movement). `DELETE /api/items/{id}`, `POST /api/items/bulk-delete` and the sheet `DELETE` action always return 409 and point to Deactivate (quantity 0 first, via Adj/Save, which records the stock-out).
  - The dashboard 🗑️ and Manage "Del" buttons now ask to Deactivate directly. Manage no longer offers the DELETE sheet mode/action or "Delete Checked". Cache-buster v36.
  - Dashboard and Manage page offer "Deactivate instead?" after a blocked delete.
  - Manage page has "Show deactivated rows" and a Reactivate button.
  - Cache-buster v34.
- **One active row per slot (0003): Part 2 (VD & VO, Rows) only**
  - Partial unique index on row/section/level + style + color + size + pack size (pcs per box), WHERE `is_active AND warehouse_part = 'PART_2'`. Box # is not part of the slot. The definition is in `app/inventory_slots.py`.
  - **Allbirds (Part 1, Lines) is not covered and not changed.** It keeps one row per carton, exactly as before. No migration changes any data (a test checks per-Line row count, total pcs, boxes, every row and its history).
  - The migration refuses, changing nothing, if Part 2 has duplicates. `scripts/report_duplicate_active_rows.py` (read-only) lists them.
  - warehouse_dev has 5 Part 2 duplicate groups (11 rows), so 0003 is blocked there. See DEPLOY_1B.
  - Part 2 constraint violations return 409 with a clear message. Sheet rows for the same new Part 2 slot merge into one row; on Lines they still create one row per carton.
  - `alembic upgrade` now runs all pending migrations in a single transaction.
- **Audit export:** `GET /api/export-csv?include_inactive=true` (ADMIN only) adds deactivated rows and an ACTIVE column. Manage page has an admin-only button for it. Cache-buster v35.
- **Tooling**
  - `ruff.toml` with correctness rules (E4, E7, E9, F); the code now passes it.
  - `requirements-dev.txt`; `alembic` added to `requirements.txt`.
  - `.github/workflows/ci.yml`: ruff, migration up/check/down/up on Postgres 17, and both test suites.
- **Tests**
  - The schema is built by `alembic upgrade head` (no `create_all`).
  - New `tests/test_migrations.py`: model/DB drift, round trip with data, unstamped guard, stamp path, downgrade guard, startup refusal.
  - New `tests/test_deactivate.py`.
  - New `tests/test_active_slots.py`.
  - 65 main-app tests and 9 picking-service tests pass.
- **Docs**
  - `docs/DEPLOY_1B.md` (production baseline check, backup, stamp, deploy, rollback).
  - `docs/schema_baseline_0001.sql`.
  - `scripts/compare_schema.py`.

## Phase 1a: emergency fixes (branch `phase-1a-emergency-fixes`)

See `DEPLOY_1A.md`.
