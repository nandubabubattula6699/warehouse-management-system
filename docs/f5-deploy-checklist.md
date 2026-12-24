# F5 deploy day checklist (worker sign-in, migration 0013)

## Before
- [ ] Rehearse on staging: migrate, log in, set up one phone, print one badge, sign in. Check that the IP column on
      Sessions shows real addresses (it is for display only).
- [ ] Test-print ONE badge on the label you will use and scan it with a phone. 4x2 is the default. Avery 6240 is tight:
      print at 100 % / actual size and do not print a full sheet before the test scan works.
- [ ] Every floor worker has an approved user with role Warehouse Staff (or Manager / Admin). Part 1 / Part 2 leads get no
      badge or PIN.
- [ ] Every admin knows their password: everyone is logged out once.

## Deploy (outside a shift)
- [ ] Back up the production database right before.
- [ ] Run the migrations up to 0013 (this includes 0011 and 0012 if they are not in production yet), then the new code.
- [ ] Going back is hard: the old code does not start on 0013, and the downgrade refuses once anybody has signed in. Plan
      on fixing forward, or on restoring the backup.

## Set up (one admin)
1. Log in at /login, open **Sessions**.
2. On each phone: open /floor, add it to the Home Screen, then open it **from the Home Screen icon** (an iPhone keeps
   separate sign-ins for the icon and for Safari). Enter a phone name, your admin username and password. Once per phone.
3. Sessions > Badges and PINs: tick the workers, print the badges, hand each one over in person.
4. "Make a PIN" for each worker: it is shown once. Tell the worker in private.
5. Each worker signs in once with the badge and once with the PIN.

## Who logs in how
| Who | Where | How |
|---|---|---|
| Floor workers | /floor on a set-up phone | Badge, or name + PIN |
| Managers, admins (office work) | /login | Username + password, 14 days per device |
| Managers, admins on a shared phone | /floor | Their badge, not the office login (that stays 14 days) |
| Staff without a badge yet | /login | Username + password, as before |
| Part 1 / Part 2 leads | /login | Username + password; no floor actions |

## When something goes wrong
- Lost badge: Sessions > Badges and PINs > Revoke badge (or print a new one: the old one stops at once).
- PIN locked: wait 15 minutes, use the badge, or make a new PIN.
- Lost phone: Sessions > Phones > Remove. It signs everybody out on that phone.
- Somebody leaves: Dashboard > Give Access > Revoke. It ends every session, the badge and the PIN.
