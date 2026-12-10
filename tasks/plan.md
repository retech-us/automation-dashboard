# Implementation Plan: Simpler Shelf Reset Mobile (UI and logic)

## Overview
Make the Shelf Reset Mobile tab feel like doing the reset in the store: the phone on one side, the shelf of the
current bay on the other, and every Next visibly moves the product on the shelf. Steps follow one sequence from
the backend. The screen points out where the associate would be stuck, and set aside follows one clear rule.

## The four rules (as understood)
1. Simple screen: what the associate does on the phone shows up on the synthetic realogram at once, like a real
   reset (pick up, carry, put down).
2. One order: the emulator walks the steps in the sequence the backend gives (see open question 1).
3. Blocked: a step that puts a product on a place is blocked when another product stands there and no earlier
   step moved, removed or set it aside.
4. Set aside: only for products that leave the current bay for another bay. The one exception is a hold inside
   the same bay to make room. Anything else is flagged "should be Fix in bay".

## Architecture decisions
- The server turns every step into one simple move record: kind (identify, remove, fix in bay, set aside,
  put back, restock), product, from place, to place, and its problem if any. The page only plays these records,
  so the shelf on screen and the rules come from the same place.
- The blocked rule and the set-aside rule live in the server only (`backend_shelf_actions.py`) and are tested
  there. The page shows the result; it does not re-decide it.
- Removed from the main screen: the rules text panel, the order toggle (once one order is chosen), the bay
  filter chips and the trace table. They move into one closed "Details" drawer.

## Proposed screen
- Left: the phone, with one status line under it, for example
  "Step 34 of 828 · Bay 2 · Fix in bay · Shelf 3 pos 4 → Shelf 3 pos 1".
- Right: the shelf of the bay the step works on. It follows the step; bay tabs let you look at another bay.
- Under the shelf, three trays: Cart (set-aside products with the bay they go to), Removed, Backroom (restock).
- Every Next plays the move: the tile slides from its place to its new place; set aside slides into the Cart;
  put back slides from the Cart to the shelf; remove goes to Removed; restock comes in from Backroom; identify
  turns the unidentified tile into the product.
- Controls: Back, Next, Play (steps on their own, with a speed), Next problem.
- A problem shows on the shelf: a red outline on the place and one sentence. Play stops on it.
- When a bay's last step is played, the planogram comparison opens (kept from today).

## Task list

### Phase 1: Logic (server, tests first)
- [x] Task 1: One step order. Use the phone order everywhere; drop the raw-row order.
  - Done in Phase 2: the payload sends one `steps` list in phone order, a flat `blocked_summary`, and the
    validation walk uses phone order. The page has no order toggle.
- [x] Task 2: Move record per step (kind, product, from, to, problem).
  - Acceptance: every step of 45780942 has one record; set aside and its put back point at each other.
  - Files: `backend_shelf_actions.py`, `runner_server.py`, tests.
- [x] Task 3: Blocked rule. Walk the steps in order with the shelf state; a placement onto a place that holds a
  different product nobody took away earlier is blocked. The same product (an extra facing) is not blocked.
  - Acceptance: tests for free place, place freed earlier, place freed later (blocked), never freed (blocked),
    same product, marked-OK occupant (blocked), unidentified occupant identified later (blocked).
  - Files: `backend_shelf_actions.py`, tests.
- [x] Task 4: Set-aside rule. Different bay: fine. Same bay: fine only as a hold for room (its own target is still
  taken when picked up, and another product goes into the place it leaves before it is put back). Otherwise
  flag "should be Fix in bay". Also flag a set aside that is never put back, and a product still in the Cart
  when its bay is finished.
  - Acceptance: tests for each case; flag counts for 45780942 shown to the user.
  - Files: `backend_shelf_actions.py`, tests.

### Checkpoint 1
- [x] All tests pass (510, 2 skipped).
- [x] Blocked and set-aside counts for 45780942 reviewed with the user before the UI work.
  Before / after on the same 882 rows (828 phone steps): blocked places 59 → 54, blocked steps 73 → 69;
  unidentified 50 → 40 places; marked OK 5 places, now counted as blocked; never cleared 6; too late 3;
  same-bay set aside 131 → 133; set aside not put back 0; left in cart 0.

### Phase 2: Screen
- [x] Task 5: Two-part layout (phone and shelf), status line, bay tabs; everything else in a closed Details
  drawer. Walk bar above the shelf: "Step N of M · Bay · kind · product · route".
  - Files: `shelf_reset_mobile.html`, page contract tests.
- [x] Task 6: Play the move records: slide animation, Cart / Removed / Backroom trays, identify flip.
  - A blocked placement does not land on the shelf; it waits in the Cart. Animation is skipped at Fast speed
    and when the browser asks for reduced motion. Hand edits on the realogram are removed.
  - Files: `shelf_reset_mobile.html`.
- [x] Task 7: Back, Next, Play with speed, Next problem; Play stops on a problem.
  - Files: `shelf_reset_mobile.html`.
- [x] Task 8: Problem on the shelf: red outline on the place and one sentence, also listed in Details.
  - Rule flags gained "Set aside is never put back" and "Left in the cart".
  - Files: `shelf_reset_mobile.html`.

### Checkpoint 2
- [x] Browser walk-through of one full bay on 45780942 with the user.
  Agent check done: all 828 steps play without errors; Play stops before step 302 (first problem after 300);
  at the end the Cart holds the 69 blocked placements as waiting, 28 removed, 54 of 73 restocked.
  Tests: 511 OK, 2 skipped.

### Phase 3: Clean up
- [x] Task 9: Remove the code the new screen no longer uses (old order toggle, rules text panel, extra filters),
  bump the cache version, full test suite. Commit, push and restart only when asked.
  - Removed: order toggle, hand edits, kept-OK markers, rules viewer and view tabs. Cache version 20261209q.
  - Play stops only before a blocked placement (user choice); Next problem still visits every problem.
  - Fixed a product-image onerror that threw when a re-render had already removed the image.
  - Tests: 511 OK, 2 skipped. Browser: 828 steps play with no errors; Play stops at step 201.

### Follow-up: More details explained
- [x] "Planogram check, place by place" in More details: what right / wrong / empty / unidentified mean, and for
  every place of each finished bay the product and UPC on the shelf, the planogram product and UPC, and why
  (with step links). Opened by "Why? Place by place" on the bay comparison.
- [x] Every problem names the step, product, UPC and the places it leaves and goes to: walk bar, blocked list
  ("Blocked at step N" + why), rule flags, cycles, other findings. The place-taken sentence names the occupant's UPC.
- Tests: 512 OK, 2 skipped.

### Follow-up: planner groups, cart wording, reset complete check
- [x] Put back is checked only when its step comes up in the bay it goes to (a set aside is not a placement).
  "Place still taken when you get there" names the set-aside step and bay; a Move to bay listed before the
  Fix in bay that frees its place says the backend planner would do it after Fix in bay.
- [x] Same-bay moves replay the backend planner's Fix in bay (`planner.py`): single, slide, chain, swap, cycle,
  blocked. Only the held product of a swap or cycle may be set aside; every other same-bay set aside is flagged
  with how the planner moves it. Rows the backend labels (`ir_action_group`) keep the backend's group.
- [x] Cart: "N in cart · X set aside, put back later · Y could not be placed"; each item names the place and who
  stands there, and opens its step.
- [x] "Reset complete check" in More details once every step is played: what is left in the cart and why, and the
  planogram check per bay with what "wrong product" means.
- Tests: 517 OK, 2 skipped.

### Follow-up: plain reset result, facings fix, PDF export
- [x] Simulator: only steps that take a product off its place share that place's facings, and one phone card
  takes every facing of its action id (`facings`). Task 45780942: right 150 → 222, wrong 106 → 11,
  places with two different products 120 → 45.
- [x] Same-bay set aside is flagged only when its put back finds the place taken (not a rule flag any more).
- [x] More details opens with "Reset result": summary, then closable folds "What went wrong and why" (by cause,
  one plain sentence per product with UPC, bay, shelf, position), "Left in the cart", and places not right per bay.
  A place with two different products says only one product may stand there. Technical sections are folded.
- [x] "Export result (PDF)": print report (browser Save as PDF) with what was correct (counts per bay) and
  what was incorrect (bay, shelf, position, product on the shelf, planogram product, UPCs, why).
- Tests: 518 OK, 2 skipped.

### Follow-up: match the latest Android app (dev/SI-2026.03.51-IR-HF-ALBT_KRCS_HARR)
- [x] Phone order per bay is now Set aside, Fix in bay, Pick from other bays (a move to bay), Add items, Restock
  (the latest app has a PickFrom and a Restock card type). The old "Move to bay before Fix in bay" note is gone.
- [x] "Phone order" switch next to Load: latest app (the app sorts) or action plan (the app keeps the backend's
  order after identify and remove; no repeated-id filter, no extra set aside card). Only meaningful for
  action-plan responses (`ir_action_group` rows), not for legacy lists.
- Task 45780942, latest app order: right 224, wrong 11, cart 65, no place freed late.
- Android repo: my earlier edit was reverted; nothing changed there.
- Tests: 520 OK, 2 skipped.

## Decisions (from the user)
- Order: phone order (identify every bay, remove every bay, then bay by bay). The raw-row order is dropped.
- Marked-OK product at the target with no action: blocked.
- Product still in the Cart when its bay is finished: flagged.
- Unidentified product at the target, identified only later: blocked until it is identified and moved.
- Hand edits on the emulator (tap a shelf product, then Remove or Move it yourself): dropped.

## Risks and mitigations
| Risk | Impact | Mitigation |
|------|--------|------------|
| Changing the order changes every step number users are used to | Medium | Show the old step number in Details for a while |
| Stricter blocked rule raises the problem count a lot | Medium | Show counts at Checkpoint 1 before building the screen |
| Animation slows down Play on 800+ steps | Low | Short animation, skipped when Play speed is high |
| Large page file (6,700 lines) makes changes risky | Medium | Remove unused parts in Task 9; page contract tests per task |

## Open questions
None. Phase 1 approved.

## Follow-up: OK products already in place, and OOS tags (task 45794304)
- Places holding a before-photo product marked OK that no step touches are seeded into the synthetic realogram, so they count as right (stgsams 45794304: right 114 -> 130, empty 58 -> 42). Only OK items are seeded.
- The "marked OK" red flag already fires only when the OK product differs from the incoming product (`_same_product`); a test pins it (flag stays at B1 S2 P4).
- Empty places say why: product taken away (named once with its facing count), scan `missing` marker, or nothing detected.
- OOS tag: shown when the planogram product is nowhere in the before photo or any step (36 of 42 on 45794304). It is inferred; the backend rows carry no OOS flag for these places. 6 places with no detection get a "No detection" tag.
- Cache version 20261210d. 523 tests pass.

## Follow-up: differences marked on the finished Synthetic realogram
- Once every step is played (and the planogram is read), the Synthetic realogram marks each place that differs from the planogram: red = wrong product, orange dashed = empty (OOS badge when likely out of stock), amber = unidentified, blue = not on the planogram, thin green = matches. Planogram places with no tile at all are drawn as ghost tiles with the planned product name. A summary line above the rack gives the counts. "Play to the end" now shows all bays.
- 45794304: 130 match, 2 wrong, 42 empty (36 OOS), 8 unidentified. Cache version 20261210e. 524 tests pass.

## Fix: repeated action-id rows with another UPC (task 45794304, Bay 2 Shelf 5 Position 4)
- Action 818608195 (fix in bay, Bay 2 S5 P4 to S4 P3) is listed twice: UPC 011110161178 and UPC 011110844514. The phone keeps the first row, but the card is one action with 2 facings. The simulator only took facings matching the first UPC, so the 844514 facing stayed and was reported as "no action sent by the backend". Wrong.
- Now each card carries `facing_upcs` (the UPCs of its repeated rows) and the facing match uses them. A product that does have a hidden action is described as such, not as "no action".
- 45794304: right 130 -> 131, wrong 2 -> 1 (the other wrong place, B1 S2 P4, is a real OK-marked product). The same split occurs only once in this task. Cache version 20261210f; 526 tests pass.

## Follow-up: OOS picture on the realogram, and an action list drawer
- Finished Synthetic realogram: every empty planogram place shows the planogram product's picture (crop from a bay photo if any, else the planogram image), its name, and an OOS badge when the product is nowhere on the shelf or in any step. A place whose product has no picture in the planogram data shows the name centred instead of blank space (16 of 42 on 45794304).
- Action list: a drawer on the right edge, opened by a floating "Actions · n/total done" button. Every step in phone order, grouped by phase and bay, marked done, now (highlighted, scrolled into view) or left; filters All/Done/Left; click a row to jump there (stops Play). Updates on every step, so it works during Play and manual stepping.
- Cache version 20261210i; 528 tests pass.
