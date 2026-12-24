# Floor app (warehouse line workers only, mobile-first)

Status: approved plan (2026-12-22). F1-F5 are built; see docs/CHANGELOG.md. Build order at the end.

## Scope and look
- Separate mobile app at `/floor`, ONLY for warehouse line workers. The office desktop app stays as is.
- Look: mobile-app style, dark, big buttons (min 52px), one task per screen. Installable via "Add to Home Screen".

## HOME (first page)
- Search bar with a scan icon at the top.
- Big black **SCANNER** button in the middle.
- Below it: **Add box**, **Map**, **Take out**, **Recount**, **Move**.

## SCANNER (universal scan, like a Zebra/USPS handheld)
Tap -> camera opens (`scanner.js`, zxing-wasm) -> beep -> identify the barcode type:

| Scanned | Result |
|---|---|
| Spot label | Spot card (boxes, pcs) + actions **Map here / Recount / Take out** |
| Box LPN | Box card (contents, spot) + actions **Move / Take out** |
| Product UPC or style | Where it is (all spots) + how much |
| Unknown | "Not an Alexander label", nothing changes |

- Handheld mode: the camera stays open after each scan, the result card slides up, ready for the next scan.
- Also accepts input from Bluetooth trigger scanners (keyboard-wedge: fast typed text + Enter into the search/scan field).

## Search
Style / color / size / spot / box -> where + how much.

## Add box
Scan a pre-printed blank box label -> enter lines (style, color, size, pcs; "Same as last box"; "+ Another style")
-> Save -> camera ready for the next box. Box state WAITING (filled, not in a spot); it counts in total stock.

## Map
Scan spot (shows if empty) -> scan boxes (list, remove with X) -> "Map N boxes" -> confirm -> done.

## Take out
No limit. Scan boxes, or scan a spot = take all. Reason required (Picked for order / Damaged / Return to vendor /
Correction); order # required for "Picked for order". Confirm.

## Recount
Blind count: scan boxes + loose pcs. Unscanned boxes -> MISSING. Differences > 10 pcs are flagged on the office
Dashboard.

## Move
Scan box -> scan new spot -> confirm.

## Sign-in (F5)
Badge scan, or name + 4-digit PIN. Auto sign-out after 30 min idle. Active sessions listed in Admin.
Decided 2026-12-24:
- Badge / PIN sign-in only on phones an admin set up once (on the phone, at /floor). Floor rights only.
- Badge = Code 128, `W` + 20 random digits, printed 4x2 (default) or Avery 6240 (tight: test-print first). Only its
  hash is stored: printing again makes a new badge and ends the old one.
- PIN: random, shown to the admin once; 5 wrong -> locked 15 min (the badge still works).
- Floor session: 30 min idle, 12 h at most. Office login: 14 days. Several devices per user; Logout = this device.
- Revoking a user ends every session, the badge and the PIN. Sign-in history is never deleted.
- STAFF may still use a password at /login for now. Part 1 / Part 2 leads have no floor actions, badge or PIN.
- Deploy steps: docs/f5-deploy-checklist.md

## Rules (unchanged)
Every stock change is a recorded movement with the user; nothing is deleted; Allbirds (Part 1) untouched;
schema changes only through Alembic.

## Build order
1. **F1** blank box labels (migration)
2. **F2** `/floor` shell + HOME + SCANNER + Search
3. **F3** Add box + Map
4. **F4** Take out + Recount + Move
5. **F5** worker sign-in + sessions (migration)
