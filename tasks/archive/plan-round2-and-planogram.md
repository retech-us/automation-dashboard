# Implementation Plan: Shelf Reset Mobile, round 2 feedback

## Overview
Fix the synthetic realogram so it follows the phone step by step, make it reflect every product stacked at a
place, apply the user's set-aside / fix-in-bay rules, speed up task loading, and add planogram compliance
summaries per bay and for the whole task.

## What the data shows (task 45780942, stgsams)
- A shelf position often holds several products stacked: 155 positions hold 2, 50 hold 3, and 76 hold 4 or more.
  The synthetic realogram draws one tile per position with the biggest image only.
  - Bay 6 S5 P10 holds 1 unidentified + 2 OUI. Step 93 identifies the unidentified one, the tile shows OUI.
  - Bay 2 S6 P8 holds 2 unidentified + 2 CHBN LSGAR MANGO. Steps 20 and 21 identify the unidentified ones; a hand
    Remove there empties the whole tile, so step 142 (remove MANGO) lands on an empty place.
  - 91 consecutive phone steps work on the same position, so Next changes nothing visible on the realogram.
- 73 of 332 placements are restock of products that are in no bay photo (for example CHOBANI 20G STWBKIWI),
  so there is no image to show. They are not lost images.
- 183 of 259 set asides return the product to the same bay; 44 of them are shown as "Hold to make room".
- The task payload is about 12 MB: `actions` and `steps` are the same 3.9 MB list sent twice, `mobile_hidden` is
  1.5 MB. Bays are fetched one after another (one request per section).
- The backend has a planogram API (`/api/v1/planograms/{id}/items/`), already used by the scan investigator.

## Rules agreed with the user
- Set aside: take a product out of the current bay because it goes to a later bay.
- Fix in bay: move a product inside the same bay.
- Same-bay set aside: red flag, it should be Fix in bay.
- Fix in bay target: before the product is put down, whatever stood there must already be moved, removed or set
  aside. If not, red flag, shown on the target place.
- Cross-bay set aside: the target in the later bay may be occupied now; that is fine if the occupant has its own
  set aside / remove / move in that bay before the add to shelf. Otherwise red flag.

## Tasks

### Phase 1: Realogram follows the phone (highest risk first)
- [x] Task 1: Stacked positions. One tile per position becomes a stack of facings, one per photo box, each with its
  own image, unidentified / identified state and gap. Steps act on the matching facing (identify on an
  unidentified facing, remove / move / set aside on the facings of that UPC). Hand Remove / Move act on one facing.
- [x] Task 2: Highlight per facing, so every Next visibly moves the highlight. Follow-step view switches bay on
  Next as it already does on jump.
- [x] Task 3: Auto-select the step's place: the Remove / Move / Close bar shows the facing the phone step works on
  after every Next, Undo and jump, without tapping the realogram.
- [x] Task 4: A Remove (or any pick) on a facing already emptied says so on the phone: "Already removed at step N
  (by hand / by action #...)".

### Checkpoint 1
- [x] Unit tests pass; browser check on 45780942 steps 20, 21, 93, 142.

### Phase 2: Rules and clear step cards
- [x] Task 5: Same-bay set aside always flagged as "should be Fix in bay"; the "Hold to make room" exception and its
  card go away. Server rule and page text change together.
- [x] Task 6: Fix in bay target check with the red mark on the target place, saying what stood there and whether it
  was moved / removed / set aside before.
- [x] Task 7: Cross-bay set aside target check as in the rules above.
- [x] Task 8: Rewrite the "picked up / held" banner and the set-aside card into short lines: product, from, to,
  when it goes back, and one flag line.
- [x] Task 9: Products with no photo (new stock) get a clear "New stock" tile, or a catalog image (see questions).

### Checkpoint 2
- [x] Unit tests pass; rule flag counts reviewed with the user on 45780942.

### Phase 3: Compliance and speed
- [x] Task 10: Per-bay summary when the bay's last step is played: places matching the planogram out of the
  planogram's places, wrong product, empty, unidentified left. (Card shows "So far" until a bay's last action is played, then "Bay finished".)
- [x] Task 11: Whole-task summary after the last step: total correct out of total, plus unidentified count.
- [x] Task 12: Load speed: time each load phase, fetch bay sections in parallel, stop sending `steps` twice and
  avoid loading the same task twice on open. (`mobile_hidden` not trimmed; it is not sent twice and is left for a later pass.)

### Checkpoint 3
- [x] Unit tests pass (468); load time before / after reported (task 45780942, 8 bays: about 86 s before, 29.4 s after; response 14.6 MB -> 8.3 MB).
- [ ] Browser walk-through of a full bay on the restarted server (the planogram endpoint needs the restart; see notes).

### Phase 4: Side-by-side planogram comparison and a simpler screen (approved 8 Dec)
- [x] Planogram call returns each place's product image (retailer link; all 40 sampled links return 404 on stgsams).
- [x] Per-bay side-by-side comparison (synthetic realogram | planogram) with images; opens when the bay's last action is played.
- [x] Whole-task summary after the last step.
- [x] Rule Flags panel moved under "More details"; trace filters cut to three; one short "Needs attention" box per step.
- [ ] Walk-through with the user on the restarted server.

## Files likely touched
- `shelf_reset_mobile.html`
- `mobile-backend-integration-tests/core/backend_shelf_actions.py`
- `runner_server.py`
- `mobile-backend-integration-tests/tests/test_shelf_reset_backend_actions.py`

## Risks
| Risk | Impact | Mitigation |
|------|--------|------------|
| Facing-to-action matching is ambiguous when counts differ | High | Match by UPC, then by unidentified type, then by box order; show unmatched facings |
| Planogram API not reachable for some instances | Medium | Fall back to the action list's expected positions and say so |
| Removing the hold exception raises flag counts sharply (183) | Medium | Show the count change to the user at checkpoint 2 |
