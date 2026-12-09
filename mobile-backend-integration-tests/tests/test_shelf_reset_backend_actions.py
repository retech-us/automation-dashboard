"""Shelf Reset Mobile shows the retailer action list without rewriting it."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import runner_server
from core.backend_shelf_actions import (
    bay_photos_from_scans,
    blocked_summary,
    mobile_display_actions,
    plan_flags,
    present_backend_actions,
    shelf_products_from_scans,
    shelf_slots_from_backend_actions,
    validate_backend_shelf_actions,
)


HOST = "https://harr.rebotics.net"


def _row(action_id, action, current=None, expected=None, **extra):
    row = {
        "id": action_id,
        "state": extra.pop("state", "STATE_IDLE"),
        "reason": extra.pop("reason", "planogram"),
        "product_title": extra.pop("product_title", "Sample product"),
        "upc": extra.pop("upc", "012345678905"),
        "current_position": current,
        "expected_position": expected,
    }
    row.update(extra)
    return row


def _position(action, bay="1", shelf=1, position=1):
    return {
        "action": action,
        "shelf": shelf,
        "position": position,
        "section_info": {"name": bay, "original_name": bay},
    }


class BackendActionPresentationTests(unittest.TestCase):
    def test_keeps_duplicates_and_unknown_actions_in_backend_order(self):
        raw = [
            _row(9, "remove", current=_position("remove", "2", 3, 4)),
            _row(9, "remove", current=_position("remove", "2", 3, 4)),
            _row(4, "custom_future_action", expected=_position("custom_future_action", "1", 1, 2)),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 2, 1)),
        ]
        presented = present_backend_actions(raw)
        self.assertEqual([item["id"] for item in presented], [9, 9, 4, 2])
        self.assertEqual(
            [item["step_role"] for item in presented],
            ["remove", "remove", "other", "restock"],
        )
        self.assertEqual(presented[0]["backend_action"], "remove")
        self.assertEqual(presented[2]["backend_action"], "custom_future_action")
        self.assertNotIn("pull", [item["type"] for item in presented])

    def test_steps_follow_the_order_the_backend_returned(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "02", 1, 1), product_title="Restock"),
            _row(2, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "02", 1, 2),
                 expected=_position("fix_position_fix_in_bay", "02", 1, 3), product_title="Fix"),
            _row(3, "ACTION_MOVE",
                 current=_position("set_aside", "01", 4, 1),
                 expected=_position("place_on_shelf_add_to_bay", "02", 2, 1), product_title="Staged"),
            _row(4, "remove", current=_position("remove", "09", 1, 1), product_title="Gone"),
            _row(5, "identify", current=_position("identify", "08", 1, 1), product_title="Scan"),
            _row(6, "ACTION_MOVE",
                 current=_position(None, "02", 3, 1),
                 expected=_position("fix_position_move_to_bay", "01", 1, 4), product_title="Moved"),
        ]
        presented = present_backend_actions(raw)
        self.assertEqual(
            [(item["index"], item["id"], item["step_role"]) for item in presented],
            [
                (1, 1, "restock"),
                (2, 2, "fix_in_bay"),
                (3, 3, "set_aside"),
                (4, 3, "add_to_shelf"),
                (5, 4, "remove"),
                (6, 5, "identify"),
                (7, 6, "move_to_bay"),
            ],
        )
        self.assertEqual({item["sequence_label"] for item in presented}, {"Backend order"})
        self.assertEqual(presented[2]["backend_action"], "set_aside")
        self.assertEqual(presented[3]["backend_action"], "place_on_shelf_add_to_bay")
        self.assertEqual(presented[6]["backend_action"], "fix_position_move_to_bay")
        self.assertTrue(all(not item["rule_flags"] for item in presented))

    def test_mobile_shows_identify_then_remove_then_each_bay(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "02", 1, 1), product_title="Restock"),
            _row(2, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "02", 1, 2),
                 expected=_position("fix_position_fix_in_bay", "02", 1, 3), product_title="Fix"),
            _row(3, "ACTION_MOVE",
                 current=_position("set_aside", "01", 4, 1),
                 expected=_position("place_on_shelf_add_to_bay", "02", 2, 1), product_title="Staged"),
            _row(4, "remove", current=_position("remove", "09", 1, 1), product_title="Gone"),
            _row(5, "identify", current=_position("identify", "08", 1, 1), product_title="Scan"),
            _row(6, "ACTION_MOVE",
                 current=_position(None, "02", 3, 1),
                 expected=_position("fix_position_move_to_bay", "01", 1, 4), product_title="Moved"),
        ]
        mobile = mobile_display_actions(raw)
        self.assertEqual(
            [(step["id"], step["step_role"], step["sequence_label"]) for step in mobile["steps"]],
            [
                (5, "identify", "All bays · Identify"),
                (4, "remove", "All bays · Remove"),
                # A move to another bay is a set aside card of the bay it goes to; cards in a group go by shelf.
                (6, "move_to_bay", "Bay 01 · Set aside"),
                (3, "set_aside", "Bay 01 · Set aside"),
                (2, "fix_in_bay", "Bay 02 · Fix in bay"),
                (1, "restock", "Bay 02 · Add items"),
                (3, "add_to_shelf", "Bay 02 · Add items"),
            ],
        )
        self.assertEqual(mobile["hidden"], [])
        self.assertEqual([step["id"] for step in present_backend_actions(raw)], [1, 2, 3, 3, 4, 5, 6])

    def test_mobile_order_clears_a_destination_that_the_backend_order_blocks(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="222"),
        ]
        backend = present_backend_actions(raw)
        self.assertEqual(backend[0]["target_occupancy"]["status"], "occupied_cleared_later")
        mobile = mobile_display_actions(raw)["steps"]
        self.assertEqual([step["id"] for step in mobile], [2, 1])
        self.assertEqual(mobile[1]["target_occupancy"]["status"], "vacant")
        self.assertEqual(mobile[1]["target_occupancy"]["cleared_at_step"], 1)

    def test_mobile_hides_finished_repeated_and_unknown_actions_without_dropping_them(self):
        raw = [
            _row(1, "identify", current=_position("identify", "1", 1, 1), state="STATE_ACCEPTED"),
            _row(1, "identify", current=_position("identify", "1", 1, 2)),
            _row(2, "custom_future_action", expected=_position("custom_future_action", "1", 2, 1)),
            _row(3, "remove", current=_position("remove", "1", 3, 1)),
        ]
        mobile = mobile_display_actions(raw)
        self.assertEqual([(step["id"], step["step_role"]) for step in mobile["steps"]], [(1, "identify"), (3, "remove")])
        hidden = {step["id"]: step["mobile_note"] for step in mobile["hidden"]}
        self.assertEqual(len(mobile["hidden"]), 2)
        self.assertIn("Already handled", hidden[1])
        self.assertIn("no card", hidden[2])
        self.assertTrue(all(step["on_mobile"] is False for step in mobile["hidden"]))

    def test_only_backend_actions_become_cards(self):
        raw = [
            _row(1, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 7, 6),
                 expected=_position("fix_position_fix_in_bay", "1", 7, 5), product_title="A", upc="1"),
            _row(2, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 7, 5),
                 expected=_position("fix_position_fix_in_bay", "1", 7, 6), product_title="B", upc="2"),
            _row(3, "ACTION_MOVE",
                 current=_position(None, "1", 2, 1),
                 expected=_position("fix_position_move_to_bay", "3", 4, 2), product_title="C", upc="3"),
            _row(4, "new_backend_action", current=_position("new_backend_action", "2", 1, 1)),
        ]
        presented = present_backend_actions(raw)
        self.assertEqual(len(presented), 4)
        kinds = {item["movement"]["kind"] for item in presented}
        self.assertFalse(kinds & {"swap", "slide_left", "slide_right", "shelf_up", "shelf_down"})
        fixes = [item for item in presented if item["step_role"] == "fix_in_bay"]
        self.assertEqual([item["movement"]["kind"] for item in fixes], ["same_bay", "same_bay"])
        move = next(item for item in presented if item["id"] == 3)
        self.assertEqual(move["step_role"], "move_to_bay")
        self.assertEqual(move["movement"]["kind"], "change_bay")
        self.assertEqual(move["upc"], "3")
        unknown = next(item for item in presented if item["id"] == 4)
        self.assertEqual(unknown["action_label"], "new_backend_action")

    def test_swap_or_slide_shown_only_when_backend_sends_it(self):
        raw = [
            _row(1, "ACTION_SWAP",
                 current=_position(None, "1", 2, 1),
                 expected=_position("swap", "1", 2, 2), upc="11"),
        ]
        step = present_backend_actions(raw)[0]
        self.assertEqual(step["movement"]["kind"], "backend_swap")
        report = validate_backend_shelf_actions(raw)
        self.assertEqual(report["rule_check"]["backend_swap_actions"], 1)
        self.assertEqual(report["rule_check"]["backend_slide_actions"], 0)

    def test_red_flags_same_bay_set_aside_and_same_bay_moves_outside_fix_in_bay(self):
        raw = [
            _row(1, "ACTION_MOVE",
                 current=_position("set_aside", "1", 2, 7),
                 expected=_position("place_on_shelf_add_to_bay", "1", 2, 3),
                 product_title="Same bay staged", upc="038000175930"),
            _row(2, "ACTION_MOVE",
                 current=_position(None, "1", 3, 1),
                 expected=_position("fix_position_move_to_bay", "1", 3, 4),
                 product_title="Wrong action", upc="070501064320"),
            _row(3, "ACTION_MOVE",
                 current=_position(None, "1", 4, 1),
                 expected=_position("fix_position_fix_in_bay", "2", 4, 1),
                 product_title="Fix across bays", upc="038000304965"),
            _row(4, "ACTION_MOVE",
                 current=_position(None, "1", 5, 1),
                 expected=_position("fix_position_fix_in_bay", "1", 5, 2),
                 product_title="Correct fix", upc="070501069707"),
            _row(5, "ACTION_MOVE",
                 current=_position("set_aside", "1", 6, 1),
                 expected=_position("place_on_shelf_add_to_bay", "2", 6, 1),
                 product_title="Correct set aside", upc="012345678905"),
        ]
        presented = present_backend_actions(raw)
        codes = {item["id"]: [flag["code"] for flag in item["rule_flags"]] for item in presented}
        self.assertEqual(codes[1], ["SAME_BAY_SET_ASIDE"])
        self.assertEqual(codes[2], ["SAME_BAY_MOVE_NOT_FIX_IN_BAY"])
        self.assertEqual(codes[3], ["FIX_IN_BAY_ACROSS_BAYS"])
        self.assertEqual(codes[4], [])
        self.assertEqual(codes[5], [])
        flagged = next(item for item in presented if item["id"] == 1)
        self.assertIn("038000175930", flagged["rule_flags"][0]["message"])
        self.assertEqual(sum(1 for item in presented if item["id"] == 1), 2)
        report = validate_backend_shelf_actions(raw)
        self.assertEqual(report["rule_check"]["same_bay_set_aside"], 1)
        self.assertEqual(report["rule_check"]["same_bay_move_not_fix_in_bay"], 1)
        self.assertEqual(report["rule_check"]["fix_in_bay_across_bays"], 1)
        self.assertEqual(report["rule_check"]["rows_breaking_rules"], 3)
        self.assertEqual(report["state"], "blocked")

    def test_restock_onto_the_same_place_is_not_a_rule_break(self):
        raw = [
            _row(1, "place_on_shelf_restock",
                 current=_position("place_on_shelf_restock", "1", 2, 3),
                 expected=_position("place_on_shelf_restock", "1", 2, 3),
                 product_title="Backroom item", upc="111"),
            _row(2, "place_on_shelf_restock",
                 current=_position(None, "1", 2, 1),
                 expected=_position("place_on_shelf_restock", "1", 4, 1),
                 product_title="Same bay restock", upc="222"),
        ]
        presented = present_backend_actions(raw)
        self.assertEqual(presented[0]["rule_flags"], [])
        self.assertEqual(presented[1]["rule_flags"], [])
        findings = validate_backend_shelf_actions(raw)["findings"]
        codes = {item["code"] for item in findings}
        self.assertNotIn("REDUNDANT_SAME_SLOT_MOVE", codes)
        self.assertNotIn("SAME_BAY_MOVE_NOT_FIX_IN_BAY", codes)
        same_place = [item for item in findings if 1 in (item.get("action_ids") or [])]
        self.assertEqual(same_place, [])

    def test_a_move_is_flagged_when_another_product_is_sent_there_first(self):
        raw = [
            _row(1, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 1, 2),
                 expected=_position("fix_position_fix_in_bay", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "fix_position_move_to_bay",
                 current=_position("fix_position_move_to_bay", "1", 1, 1),
                 expected=_position("fix_position_move_to_bay", "2", 1, 1),
                 product_title="Leaves later", upc="222"),
        ]
        presented = present_backend_actions(raw)
        blocked = presented[0]["target_occupancy"]
        self.assertEqual(blocked["status"], "occupied_cleared_later")
        self.assertEqual(blocked["occupant_kind"], "moves_later")
        self.assertIn("needs to move", blocked["occupant_note"])
        self.assertIn("step 2", blocked["occupant_note"])
        self.assertIn("step 1", presented[1]["sequence_flag"])
        self.assertIn("Incoming", presented[1]["sequence_flag"])
        self.assertIn("before", presented[0]["target_occupancy"]["occupant_note"])

    def test_destination_is_blocked_when_its_product_leaves_only_later(self):
        raw = [
            _row(1, "place_on_shelf_add_to_bay",
                 current=_position("place_on_shelf_add_to_bay", "1", 1, 9),
                 expected=_position("place_on_shelf_add_to_bay", "1", 1, 1), product_title="New", upc="10"),
            _row(2, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="20"),
            _row(3, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Restocked", upc="30"),
            _row(4, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 2, 2),
                 product_title="Fresh", upc="40"),
            _row(5, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 9),
                 product_title="Into vacated", upc="50"),
        ]
        presented = present_backend_actions(raw)
        self.assertEqual([item["id"] for item in presented], [1, 2, 3, 4, 5])
        first = presented[0]["target_occupancy"]
        self.assertEqual(first["status"], "occupied_cleared_later")
        self.assertTrue(first["blocking"])
        self.assertEqual(first["cleared_at_step"], 2)
        self.assertEqual(first["occupant_product"], "Old")
        self.assertEqual(first["occupant_upc"], "20")
        self.assertIsNone(presented[1]["target_occupancy"])
        self.assertEqual(presented[2]["target_occupancy"]["status"], "vacant")
        self.assertEqual(presented[2]["target_occupancy"]["cleared_at_step"], 2)
        self.assertEqual(presented[3]["target_occupancy"]["status"], "vacant")
        self.assertEqual(presented[4]["target_occupancy"]["status"], "vacant")
        self.assertEqual(presented[4]["target_occupancy"]["cleared_at_step"], 1)

    def test_destination_is_vacant_when_the_backend_removes_its_product_first(self):
        raw = [
            _row(2, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="20"),
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="New", upc="10"),
        ]
        presented = present_backend_actions(raw)
        self.assertEqual([item["id"] for item in presented], [2, 1])
        occupancy = presented[1]["target_occupancy"]
        self.assertEqual(occupancy["status"], "vacant")
        self.assertEqual(occupancy["cleared_at_step"], 1)
        self.assertNotIn("blocking", occupancy)

    def test_shelf_scan_product_with_no_action_blocks_its_slot(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "01", 3, 2),
                 product_title="Incoming", upc="111"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "01", 3, 4),
                 product_title="Matches shelf", upc="333"),
        ]
        shelf = {
            ("1", "3", "2"): {"product": "Marked OK here", "upc": "222"},
            ("1", "3", "4"): {"product": "Matches shelf", "upc": "333"},
        }
        presented = present_backend_actions(raw, shelf_products=shelf)
        blocked = presented[0]["target_occupancy"]
        self.assertEqual(blocked["status"], "occupied")
        self.assertTrue(blocked["blocking"])
        self.assertEqual(blocked["occupant_product"], "Marked OK here")
        self.assertEqual(blocked["occupant_upc"], "222")
        self.assertEqual(blocked["occupant_source"], "shelf_scan")
        self.assertFalse(blocked["occupant_has_action"])
        self.assertEqual(presented[1]["target_occupancy"]["status"], "vacant")
        self.assertEqual(present_backend_actions(raw)[0]["target_occupancy"]["status"], "vacant")

    def test_blocked_destination_says_whether_the_product_there_is_marked_ok(self):
        def blocked_by(scan_item, extra_rows=()):
            raw = [
                _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 3, 2),
                     product_title="Incoming", upc="111"),
                *extra_rows,
            ]
            shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [scan_item]}])
            return present_backend_actions(raw, shelf_products=shelf)[0]["target_occupancy"]

        ok = blocked_by({"upc": "222", "label": "Shelf product", "on_shelf_position": "3:2", "type": "ok"})
        self.assertEqual(ok["occupant_kind"], "marked_ok")
        self.assertIn("marked OK", ok["occupant_note"])
        self.assertIn("no action", ok["occupant_note"])

        other = blocked_by({"upc": "222", "label": "Shelf product", "on_shelf_position": "3:2", "type": "unknown"})
        self.assertEqual(other["occupant_kind"], "detected_no_action")
        self.assertIn("not marked OK", other["occupant_note"])
        self.assertIn("unknown", other["occupant_note"])

        later = blocked_by(
            {"upc": "222", "label": "Shelf product", "on_shelf_position": "3:2", "type": "ok"},
            extra_rows=[_row(2, "remove", current=_position("remove", "1", 3, 2), product_title="Shelf product", upc="222")],
        )
        self.assertEqual(later["occupant_kind"], "moves_later")
        self.assertEqual(later["status"], "occupied_cleared_later")
        self.assertIn("needs to move", later["occupant_note"])
        self.assertIn("before that move", later["occupant_note"])

        identify_only = blocked_by(
            {"upc": "", "label": "", "on_shelf_position": "3:2", "type": "unknown"},
            extra_rows=[_row(3, "identify", current=_position("identify", "1", 3, 2), product_title="Unidentified", upc="")],
        )
        self.assertEqual(identify_only["status"], "occupied")
        self.assertEqual(identify_only["occupant_kind"], "unidentified")
        self.assertIn("unidentified product", identify_only["occupant_note"])
        self.assertIn("no action removes it", identify_only["occupant_note"])

    def test_blocker_placed_by_an_earlier_step_is_named_as_such(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="First", upc="111"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Second", upc="222"),
        ]
        second = present_backend_actions(raw)[1]["target_occupancy"]
        self.assertEqual(second["occupant_kind"], "placed_earlier")
        self.assertIn("placed here at step 1", second["occupant_note"])

    def test_blocked_summary_counts_blockers_by_what_holds_the_position(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="A", upc="1"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 2, 1),
                 product_title="B", upc="2"),
            _row(3, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 3, 1),
                 product_title="C", upc="3"),
            _row(4, "remove", current=_position("remove", "1", 3, 1), product_title="Leaves", upc="4"),
            _row(5, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 4, 1),
                 product_title="D", upc="5"),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "90", "label": "OK product", "on_shelf_position": "1:1", "type": "ok"},
            {"upc": "91", "label": "Seen only", "on_shelf_position": "2:1", "type": "unknown"},
            {"upc": "4", "label": "Leaves", "on_shelf_position": "3:1", "type": "ok"},
        ]}])
        counts = blocked_summary(present_backend_actions(raw, shelf_products=shelf))
        self.assertEqual(counts, {
            "total": 2, "steps": 2, "no_action": 1, "moves_later": 1, "other": 0, "room_made": 0, "kept_ok": 1,
        })
        self.assertEqual(blocked_summary([]), {
            "total": 0, "steps": 0, "no_action": 0, "moves_later": 0, "other": 0, "room_made": 0, "kept_ok": 0,
        })

    def test_blocked_summary_counts_each_place_once_and_counts_places_made_ready(self):
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "90", "label": "Seen only", "on_shelf_position": "1:1", "type": "unknown"},
            {"upc": "4", "label": "Leaves", "on_shelf_position": "2:1", "type": "ok"},
        ]}])
        raw = [
            # Two facings of one product go to the same blocked place.
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="A", upc="1"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="A", upc="1"),
            # This place is emptied first, so room is made in time.
            _row(3, "remove", current=_position("remove", "1", 2, 1), product_title="Leaves", upc="4"),
            _row(4, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 2, 1),
                 product_title="B", upc="2"),
        ]
        counts = blocked_summary(present_backend_actions(raw, shelf_products=shelf))
        self.assertEqual(counts["total"], 1)
        self.assertEqual(counts["steps"], 2)
        self.assertEqual(counts["no_action"], 1)
        self.assertEqual(counts["room_made"], 1)

    def test_mobile_order_can_include_actions_already_handled_on_the_phone(self):
        raw = [
            _row(1, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="4",
                 state="STATE_ACCEPTED"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="New", upc="5", state="STATE_ACCEPTED"),
        ]
        plain = mobile_display_actions(raw)
        self.assertEqual(len(plain["steps"]), 0)
        self.assertEqual(len(plain["hidden"]), 2)
        full = mobile_display_actions(raw, include_handled=True)
        self.assertEqual(len(full["steps"]), 2)
        self.assertEqual(full["hidden"], [])
        self.assertTrue(all(step["already_handled"] for step in full["steps"]))
        self.assertEqual(full["steps"][1]["target_occupancy"]["status"], "vacant")

    def test_blocked_finding_repeats_the_occupant_note(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 3, 2),
                 product_title="Incoming", upc="111"),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "222", "label": "Shelf product", "on_shelf_position": "3:2", "type": "unknown"},
        ]}])
        found = [item for item in validate_backend_shelf_actions(raw, shelf_products=shelf)["findings"]
                 if item["code"] == "OCCUPIED_DESTINATION"]
        self.assertEqual(found[0]["occupant_kind"], "detected_no_action")
        self.assertIn("not marked OK", found[0]["message"])

    def test_a_place_marked_ok_stays_ok_when_another_product_is_sent_there(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 3, 2),
                 product_title="Incoming", upc="111"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 3, 2),
                 product_title="Second incoming", upc="333"),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "222", "label": "Shelf product", "on_shelf_position": "3:2", "type": "ok"},
        ]}])
        steps = present_backend_actions(raw, shelf_products=shelf)
        self.assertEqual([step["target_occupancy"]["status"] for step in steps], ["kept_ok", "kept_ok"])
        self.assertFalse(any(step["target_occupancy"]["blocking"] for step in steps))
        self.assertEqual(steps[1]["target_occupancy"]["occupant_product"], "Shelf product")
        report = validate_backend_shelf_actions(raw, shelf_products=shelf)
        self.assertEqual(report["sequence_check"]["blocked_destinations"], 0)
        self.assertEqual(report["sequence_check"]["destination_kept_ok"], 2)
        self.assertEqual(blocked_summary(steps)["kept_ok"], 1)

    def test_same_bay_set_aside_is_allowed_as_a_hold_that_makes_room(self):
        # A at 1:1 belongs at 1:2, and B at 1:2 belongs at 1:1. A is held so B can move into its spot.
        raw = [
            _row(1, "ACTION_MOVE",
                 current=_position("set_aside", "1", 1, 1),
                 expected=_position("place_on_shelf_add_to_bay", "1", 1, 2),
                 product_title="A", upc="1"),
            _row(2, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 1, 2),
                 expected=_position("fix_position_fix_in_bay", "1", 1, 1),
                 product_title="B", upc="2"),
        ]
        mobile = mobile_display_actions(raw)["steps"]
        self.assertEqual([(step["id"], step["type"]) for step in mobile],
                         [(1, "set_aside"), (2, "fix_in_bay"), (1, "add_to_shelf")])
        pick, _move, place = mobile
        self.assertEqual(pick["rule_flags"], [])
        self.assertEqual(pick["hold"]["role"], "pick")
        self.assertEqual(pick["hold"]["place_step"], 3)
        self.assertEqual(pick["hold"]["place_at"], "Bay 1, Shelf 1, Position 2")
        self.assertEqual(pick["hold"]["makes_room_step"], 2)
        self.assertEqual(pick["hold"]["makes_room_for"], "B")
        self.assertEqual(pick["hold"]["waits_for"], "B")
        self.assertEqual(place["hold"]["role"], "place")
        self.assertEqual(place["hold"]["pick_step"], 1)
        self.assertEqual(place["target_occupancy"]["status"], "vacant")
        backend = present_backend_actions(raw)
        self.assertEqual(backend[0]["hold"]["place_step"], 2)
        self.assertEqual(backend[0]["hold"]["makes_room_step"], 3)
        report = validate_backend_shelf_actions(raw)
        self.assertEqual(report["rule_check"]["same_bay_set_aside"], 0)
        self.assertEqual(report["rule_check"]["same_bay_hold_for_room"], 1)

    def _target(self, raw, product):
        steps = mobile_display_actions(raw)["steps"]
        step = next(s for s in steps if s["item"] == product and s["type"] in ("fix_in_bay", "add_to_shelf"))
        return step, step["target_occupancy"]

    def test_fix_in_bay_target_is_free_only_when_its_product_left_before(self):
        # A moves 1:1 -> 1:2 inside the bay. B stands at 1:2.
        a_fix = _row(1, "fix_position_fix_in_bay",
                     current=_position("fix_position_fix_in_bay", "1", 1, 1),
                     expected=_position("fix_position_fix_in_bay", "1", 1, 2), product_title="A", upc="1")
        b_removed = _row(2, "remove", current=_position("remove", "1", 1, 2), product_title="B", upc="2")
        b_fix_away = _row(3, "fix_position_fix_in_bay",
                          current=_position("fix_position_fix_in_bay", "1", 1, 2),
                          expected=_position("fix_position_fix_in_bay", "1", 1, 3), product_title="B", upc="2")
        b_shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "2", "label": "B", "on_shelf_position": "1:2", "type": "unknown"},
        ]}])
        # B is removed first (the phone runs removes first): the target is free and says when B left.
        _step, occ = self._target([a_fix, b_removed], "A")
        self.assertEqual(occ["status"], "vacant")
        self.assertEqual(occ["cleared_by_role"], "remove")
        self.assertEqual(occ["cleared_product"], "B")
        # Nothing takes B away: the target stays taken.
        steps = mobile_display_actions([a_fix], shelf_products=b_shelf)["steps"]
        occ = steps[0]["target_occupancy"]
        self.assertEqual(occ["status"], "occupied")
        self.assertTrue(occ["blocking"])
        self.assertEqual(occ["occupant_product"], "B")
        # B only moves away after A needs the place: still a flag, with the step that clears it.
        steps = mobile_display_actions([a_fix, b_fix_away])["steps"]
        occ = next(s for s in steps if s["item"] == "A")["target_occupancy"]
        self.assertIn(occ["status"], ("occupied_cleared_later", "vacant"))

    def test_cross_bay_set_aside_is_fine_when_the_product_there_was_set_aside_first(self):
        # A is set aside in bay 1 and goes to 2:1, where B stands. B has its own set aside in bay 2.
        a = _row(1, "ACTION_MOVE",
                 current=_position("set_aside", "1", 1, 1),
                 expected=_position("place_on_shelf_add_to_bay", "2", 1, 1), product_title="A", upc="1")
        b = _row(2, "ACTION_MOVE",
                 current=_position("set_aside", "2", 1, 1),
                 expected=_position("place_on_shelf_add_to_bay", "3", 1, 1), product_title="B", upc="2")
        _step, occ = self._target([a, b], "A")
        self.assertEqual(occ["status"], "vacant")
        self.assertEqual(occ["cleared_by_role"], "set_aside")
        # Without B's own set aside, the place is taken and the step is flagged.
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "2", "items": [
            {"upc": "2", "label": "B", "on_shelf_position": "1:1", "type": "unknown"},
        ]}])
        steps = mobile_display_actions([a], shelf_products=shelf)["steps"]
        occ = next(s for s in steps if s["type"] == "add_to_shelf")["target_occupancy"]
        self.assertTrue(occ["blocking"])
        self.assertEqual(occ["occupant_product"], "B")

    def test_same_bay_set_aside_that_makes_no_room_is_still_a_rule_break(self):
        raw = [
            # Its expected place is empty, so it can go there directly.
            _row(1, "ACTION_MOVE",
                 current=_position("set_aside", "1", 1, 1),
                 expected=_position("place_on_shelf_add_to_bay", "1", 1, 2),
                 product_title="A", upc="1"),
            # Its expected place is emptied by a Remove, which the phone runs before any set aside.
            _row(2, "ACTION_MOVE",
                 current=_position("set_aside", "1", 2, 1),
                 expected=_position("place_on_shelf_add_to_bay", "1", 2, 2),
                 product_title="C", upc="3"),
            _row(3, "remove", current=_position("remove", "1", 2, 2), product_title="D", upc="4"),
        ]
        steps = mobile_display_actions(raw)["steps"]
        first = next(step for step in steps if step["id"] == 1 and step["type"] == "set_aside")
        second = next(step for step in steps if step["id"] == 2 and step["type"] == "set_aside")
        self.assertIsNone(first["hold"])
        self.assertEqual([flag["code"] for flag in first["rule_flags"]], ["SAME_BAY_SET_ASIDE"])
        self.assertIn("already empty", first["rule_flags"][0]["message"])
        self.assertIn("move it with Fix in bay", first["rule_flags"][0]["why"])
        self.assertIn("already empty", second["rule_flags"][0]["message"])
        report = validate_backend_shelf_actions(raw)
        self.assertEqual(report["rule_check"]["same_bay_set_aside"], 2)
        self.assertEqual(report["rule_check"]["same_bay_hold_for_room"], 0)

    def test_same_bay_set_aside_is_flagged_when_nothing_needs_its_spot(self):
        raw = [
            _row(1, "ACTION_MOVE",
                 current=_position("set_aside", "1", 2, 1),
                 expected=_position("place_on_shelf_add_to_bay", "1", 2, 2),
                 product_title="C", upc="3"),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "9", "label": "Unknown here", "on_shelf_position": "2:2", "type": "unknown"},
        ]}])
        step = mobile_display_actions(raw, shelf_products=shelf)["steps"][0]
        self.assertIsNone(step["hold"])
        self.assertIn("makes no room", step["rule_flags"][0]["message"])

    def test_shelf_scan_product_with_a_later_removal_is_cleared_later(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="222"),
        ]
        shelf = {("1", "1", "1"): {"product": "Old", "upc": "222"}}
        occupancy = present_backend_actions(raw, shelf_products=shelf)[0]["target_occupancy"]
        self.assertEqual(occupancy["status"], "occupied_cleared_later")
        self.assertEqual(occupancy["cleared_at_step"], 2)
        self.assertTrue(occupancy["occupant_has_action"])

    def test_occupied_target_names_blocking_product_and_upc(self):
        raw = [
            _row(1, "place_on_shelf_restock",
                 expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "identify", current=_position("identify", "1", 1, 1),
                 product_title="Blocking product", upc="222"),
        ]
        restock = next(item for item in present_backend_actions(raw) if item["id"] == 1)
        occupancy = restock["target_occupancy"]
        self.assertEqual(occupancy["status"], "occupied")
        self.assertEqual(occupancy["occupant_product"], "Blocking product")
        self.assertEqual(occupancy["occupant_upc"], "222")
        self.assertTrue(occupancy["blocking"])
        self.assertIn("no earlier step moves or removes it", occupancy["text"])

    def test_validation_reports_findings_without_changing_rows(self):
        raw = [
            _row(
                1,
                "fix_position_fix_in_bay",
                current=_position("fix_position_fix_in_bay", "1", 1, 1),
                expected=_position("fix_position_fix_in_bay", "1", 1, 1),
            ),
            _row(1, "identify", current=_position("identify", "1", 1, 2)),
        ]
        original = json.dumps(raw)
        report = validate_backend_shelf_actions(raw)
        self.assertEqual(json.dumps(raw), original)
        self.assertEqual(len(present_backend_actions(raw)), 2)
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("REDUNDANT_SAME_SLOT_MOVE", codes)
        self.assertIn("DUPLICATE_ACTION", codes)
        self.assertEqual(report["state"], "blocked")

    def _findings(self, raw, code, **kwargs):
        return [item for item in validate_backend_shelf_actions(raw, **kwargs)["findings"] if item["code"] == code]

    def test_sequence_check_reports_destinations_cleared_after_they_are_needed(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="222"),
        ]
        report = validate_backend_shelf_actions(raw)
        later = [item for item in report["findings"] if item["code"] == "DESTINATION_CLEARED_LATER"]
        self.assertEqual(len(later), 1)
        self.assertEqual(later[0]["severity"], "critical")
        self.assertEqual(later[0]["action_ids"], [1])
        self.assertEqual(later[0]["index"], 1)
        self.assertEqual(later[0]["cleared_at_step"], 2)
        self.assertIn("Old", later[0]["message"])
        self.assertEqual(report["sequence_check"]["order"], "backend")
        self.assertEqual(report["sequence_check"]["destination_cleared_later"], 1)
        self.assertEqual(report["sequence_check"]["destination_never_cleared"], 0)
        self.assertEqual(report["state"], "blocked")
        flipped = validate_backend_shelf_actions(list(reversed(raw)))
        self.assertEqual(flipped["sequence_check"]["blocked_destinations"], 0)
        self.assertFalse([item for item in flipped["findings"] if item["code"] == "DESTINATION_CLEARED_LATER"])

    def test_sequence_check_reports_destinations_never_cleared(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 2, 2),
                 product_title="Incoming", upc="111"),
        ]
        shelf = {("1", "2", "2"): {"product": "Marked OK here", "upc": "222"}}
        found = self._findings(raw, "OCCUPIED_DESTINATION", shelf_products=shelf)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["action_ids"], [1])
        self.assertEqual(found[0]["occupant_product"], "Marked OK here")
        self.assertIn("Marked OK here", found[0]["message"])
        self.assertFalse(self._findings(raw, "OCCUPIED_DESTINATION"))

    def test_two_direct_moves_into_each_others_slots_wait_on_each_other(self):
        raw = [
            _row(1, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 1, 1),
                 expected=_position("fix_position_fix_in_bay", "1", 1, 2), product_title="A", upc="1"),
            _row(2, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 1, 2),
                 expected=_position("fix_position_fix_in_bay", "1", 1, 1), product_title="B", upc="2"),
            _row(3, "fix_position_fix_in_bay",
                 current=_position("fix_position_fix_in_bay", "1", 2, 1),
                 expected=_position("fix_position_fix_in_bay", "1", 2, 2), product_title="C", upc="3"),
            _row(4, "remove", current=_position("remove", "1", 2, 2), product_title="D", upc="4"),
        ]
        mutual = self._findings(raw, "MUTUAL_BLOCK")
        self.assertEqual(len(mutual), 1)
        self.assertEqual(sorted(mutual[0]["action_ids"]), [1, 2])
        self.assertEqual(mutual[0]["severity"], "critical")
        self.assertIn("each other", mutual[0]["message"].lower())
        # Step numbers differ between the two orders, so the message names actions, not steps.
        self.assertIn("Actions 1, 2", mutual[0]["message"])
        self.assertNotIn("Steps", mutual[0]["message"])

    def test_three_moves_in_a_ring_are_one_cycle_with_the_chain_of_places(self):
        def move(action_id, source, target, title):
            return _row(action_id, "fix_position_fix_in_bay",
                        current=_position("fix_position_fix_in_bay", "1", 1, source),
                        expected=_position("fix_position_fix_in_bay", "1", 1, target),
                        product_title=title, upc=str(action_id))

        flags = plan_flags([move(1, 1, 2, "A"), move(2, 2, 3, "B"), move(3, 3, 1, "C")])
        self.assertEqual(len(flags["cycles"]), 1)
        cycle = flags["cycles"][0]
        self.assertEqual(sorted(cycle["steps"]), [1, 2, 3])
        self.assertEqual(len(cycle["chain"]), 3)
        self.assertEqual({link["product"] for link in cycle["chain"]}, {"A", "B", "C"})
        self.assertIn("Bay 1, Shelf 1, Position 1", cycle["text"])
        self.assertIn("none can go first", cycle["text"])
        # The ring explains these steps, so they are not also listed as places taken away too late.
        self.assertEqual(flags["counts"]["occupied_cleared_late"], 0)
        self.assertEqual(flags["counts"]["occupied_never_cleared"], 0)

    def test_plan_flags_groups_the_three_rules_by_phone_step_number(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 2, 1),
                 product_title="Early", upc="222"),
            _row(3, "place_on_shelf_add_to_bay", current=_position("set_aside", "1", 3, 1),
                 expected=_position("place_on_shelf_add_to_bay", "1", 3, 4), product_title="Same bay", upc="333"),
            # The phone files a move to another bay as a set aside of the bay it goes to, so it comes after bay 1.
            _row(4, "ACTION_MOVE", current=_position(None, "1", 2, 1),
                 expected=_position("fix_position_move_to_bay", "2", 1, 1), product_title="Leaves", upc="444"),
            _row(5, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 4, 1),
                 product_title="Beside OK", upc="555"),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "91", "label": "Seen only", "on_shelf_position": "1:1", "type": "unknown"},
            {"upc": "444", "label": "Leaves", "on_shelf_position": "2:1", "type": "ok"},
            {"upc": "90", "label": "OK product", "on_shelf_position": "4:1", "type": "ok"},
        ]}])
        flags = plan_flags(raw, shelf_products=shelf)
        self.assertEqual(flags["order"], "mobile")
        never = flags["occupied_destination"]["never_cleared"]
        late = flags["occupied_destination"]["cleared_late"]
        marked_ok = flags["occupied_destination"]["marked_ok"]
        # Phone steps: 1 set aside (row 3), 2-5 add items in bay 1 by shelf, 6 the move filed under bay 2.
        self.assertEqual([item["step"] for item in never], [2])
        self.assertIn("Seen only", never[0]["text"])
        self.assertEqual([item["step"] for item in late], [3])
        self.assertEqual(late[0]["cleared_at_step"], 6)
        self.assertEqual([item["id"] for item in marked_ok], [5])
        self.assertIn("OK product", marked_ok[0]["text"])
        self.assertEqual([item["step"] for item in flags["same_bay_set_aside"]], [1])
        same_bay = flags["same_bay_set_aside"][0]
        self.assertEqual(same_bay["also_steps"], [4])
        self.assertIn("Same bay", same_bay["text"])
        self.assertIn("Bay 1, Shelf 3, Position 1", same_bay["text"])
        self.assertIn("Bay 1, Shelf 3, Position 4", same_bay["text"])
        self.assertIn("Fix in bay", same_bay["text"])
        self.assertNotIn("place_on_shelf", same_bay["text"])
        self.assertEqual(flags["cycles"], [])
        self.assertNotIn("out_of_flow", flags)
        self.assertEqual(flags["counts"], {
            "occupied_unidentified": 0, "occupied_never_cleared": 1, "occupied_cleared_late": 1,
            "occupied_marked_ok": 1, "same_bay_set_aside": 1, "cycles": 0,
        })

    def test_bay_photo_carries_the_image_and_a_box_per_product(self):
        photos = bay_photos_from_scans([
            {"id": 11, "stage": "pre_photo", "section": "2", "merged_image": "https://img/2.jpg",
             "merged_image_width": 3000, "merged_image_height": 4000, "items": [
                 {"x_min": 10, "y_min": 20, "x_max": 110, "y_max": 220, "on_shelf_position": "6:1",
                  "label": "Yogurt", "upc": "123", "type": "wandering"},
                 {"x_min": 5, "y_min": 5, "x_max": 50, "y_max": 50, "on_shelf_position": "6:2", "label": "", "type": "unidentified"},
                 {"on_shelf_position": "6:3", "label": "No box"},
             ]},
            {"id": 12, "stage": "post_photo", "section": "3", "merged_image": "https://img/3.jpg", "items": []},
        ])
        self.assertEqual(list(photos), ["2"])
        bay = photos["2"]
        self.assertEqual((bay["image"], bay["width"], bay["height"], bay["scan_id"]), ("https://img/2.jpg", 3000, 4000, 11))
        self.assertEqual(bay["items"][0], {
            "shelf": "6", "position": "1", "box": [10, 20, 110, 220], "label": "Yogurt", "upc": "123", "type": "wandering",
        })
        self.assertEqual(bay["items"][1]["label"], "Unidentified product")
        self.assertEqual(len(bay["items"]), 2)

    def test_a_place_held_by_an_unidentified_product_is_its_own_flag(self):
        raw = [
            _row(1, "identify", current=_position("identify", "1", 1, 1),
                 product_title="Unidentified Product (Action #1 - IDENTIFY)", upc=""),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
        ]
        flags = plan_flags(raw)
        unidentified = flags["occupied_destination"]["unidentified"]
        self.assertEqual([item["step"] for item in unidentified], [2])
        self.assertEqual(unidentified[0]["occupant_kind"], "unidentified")
        self.assertIn("unidentified product", unidentified[0]["text"])
        self.assertEqual(flags["occupied_destination"]["never_cleared"], [])
        self.assertEqual(flags["counts"]["occupied_unidentified"], 1)

        scan_only = plan_flags(raw[1:], shelf_products=shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "", "label": "", "on_shelf_position": "1:1", "type": "unidentified"},
        ]}]))
        self.assertEqual(len(scan_only["occupied_destination"]["unidentified"]), 1)


    def test_every_step_carries_the_upc_of_the_product_it_works_on(self):
        raw = [
            # An identify row is an unidentified product, so it gets no UPC even where the photo read one.
            _row(1, "identify", current=_position("identify", "1", 1, 1), product_title="", upc=""),
            _row(2, "remove", current=_position("remove", "1", 1, 2), product_title="Gone", upc="000000000000"),
            _row(3, "fix_position_fix_in_bay", current=_position("fix_position_fix_in_bay", "1", 2, 1),
                 expected=_position("fix_position_fix_in_bay", "1", 2, 3), product_title="Slid", upc="777"),
            # Nothing names a UPC for this one.
            _row(4, "identify", current=_position("identify", "1", 3, 1), product_title="", upc=""),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "01", "items": [
            {"upc": "111222333444", "label": "Soup", "on_shelf_position": "1:1", "type": "unknown"},
            {"upc": "555666777888", "label": "Beans", "on_shelf_position": "1:2", "type": "ok"},
        ]}])
        steps = {item["id"]: item for item in present_backend_actions(raw, shelf)}
        self.assertEqual((steps[1]["upc"], steps[1]["upc_source"]), ("", ""))
        self.assertEqual((steps[2]["upc"], steps[2]["upc_source"]), ("555666777888", "before_photo"))
        self.assertEqual((steps[3]["upc"], steps[3]["upc_source"]), ("777", "action"))
        self.assertEqual((steps[4]["upc"], steps[4]["upc_source"]), ("", ""))
        mobile = mobile_display_actions(raw, shelf)
        self.assertEqual([item["upc"] for item in mobile["steps"] if item["id"] in (1, 2)], ["", "555666777888"])

    def test_identify_says_whether_the_product_is_removed_moved_or_ok(self):
        raw = [
            _row(1, "identify", current=_position("identify", "1", 1, 1), product_title="A", upc=""),
            _row(2, "identify", current=_position("identify", "1", 1, 2), product_title="B", upc=""),
            _row(3, "identify", current=_position("identify", "1", 1, 3), product_title="C", upc=""),
            _row(4, "remove", current=_position("remove", "1", 1, 1), product_title="A", upc="1"),
            _row(5, "fix_position_move_to_bay", current=_position("set_aside", "1", 1, 2),
                 expected=_position("fix_position_move_to_bay", "2", 3, 4), product_title="B", upc="2"),
        ]
        steps = {item["id"]: item for item in present_backend_actions(raw)}
        self.assertEqual(steps[1]["identify_outcome"]["kind"], "remove")
        self.assertEqual(steps[1]["identify_outcome"]["step"], 4)
        self.assertEqual(steps[2]["identify_outcome"]["kind"], "move")
        self.assertIn("Bay 2, Shelf 3, Position 4", steps[2]["identify_outcome"]["text"])
        self.assertEqual(steps[3]["identify_outcome"]["kind"], "ok")
        self.assertIsNone(steps[4]["identify_outcome"])

    def test_identify_row_that_names_its_own_destination_is_read_too(self):
        raw = [
            _row(1, "identify", current=_position("identify", "1", 1, 1), expected=_position("remove", "1", 1, 1)),
            _row(2, "identify", current=_position("identify", "1", 1, 2),
                 expected=_position("fix_position_move_to_bay", "3", 1, 1)),
            _row(3, "identify", current=_position("identify", "1", 1, 3),
                 expected=_position("place_on_shelf", "1", 1, 3)),
        ]
        kinds = [item["identify_outcome"]["kind"] for item in present_backend_actions(raw)]
        self.assertEqual(kinds, ["remove", "move", "ok"])

    def test_steps_name_the_phase_of_the_associate_flow(self):
        raw = [
            _row(1, "identify", current=_position("identify", "1", 1, 1)),
            _row(2, "remove", current=_position("remove", "2", 1, 1)),
            _row(3, "place_on_shelf_add_to_bay", current=_position("set_aside", "1", 2, 1),
                 expected=_position("place_on_shelf_add_to_bay", "3", 2, 1)),
            _row(4, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "2", 4, 1)),
        ]
        labels = [item["flow_label"] for item in present_backend_actions(raw)]
        self.assertEqual(labels, [
            "① Identify · all bays", "② Remove · all bays", "③ Bay 1 · Set aside",
            "③ Bay 3 · Add items", "③ Bay 2 · Add items",
        ])

    def test_plan_flags_count_a_blocked_place_once(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(2, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
        ]
        shelf = shelf_products_from_scans([{"stage": "pre_photo", "section": "1", "items": [
            {"upc": "91", "label": "Seen only", "on_shelf_position": "1:1", "type": "unknown"},
        ]}])
        flags = plan_flags(raw, shelf_products=shelf)
        self.assertEqual(flags["counts"]["occupied_never_cleared"], 1)
        self.assertEqual(flags["occupied_destination"]["never_cleared"][0]["also_steps"], [2])

    def test_backend_named_swap_is_not_reported_as_a_deadlock(self):
        raw = [
            _row(1, "ACTION_SWAP", current=_position(None, "1", 1, 1),
                 expected=_position("swap", "1", 1, 2), product_title="A", upc="1"),
            _row(2, "ACTION_SWAP", current=_position(None, "1", 1, 2),
                 expected=_position("swap", "1", 1, 1), product_title="B", upc="2"),
        ]
        self.assertFalse(self._findings(raw, "MUTUAL_BLOCK"))

    def test_set_aside_with_no_destination_is_reported(self):
        raw = [_row(7, "ACTION_MOVE", current=_position("set_aside", "1", 1, 1), product_title="Held", upc="9")]
        found = self._findings(raw, "SET_ASIDE_WITHOUT_PLACEMENT")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["action_ids"], [7])
        self.assertEqual(found[0]["severity"], "warning")

    def test_every_blocked_step_has_a_matching_finding(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="One", upc="111"),
            _row(2, "remove", current=_position("remove", "1", 1, 1), product_title="Two", upc="222"),
            _row(3, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 5, 5),
                 product_title="Three", upc="333"),
        ]
        shelf = {("1", "5", "5"): {"product": "Stuck", "upc": "444"}}
        steps = present_backend_actions(raw, shelf_products=shelf)
        report = validate_backend_shelf_actions(raw, shelf_products=shelf)
        blocked_ids = {step["id"] for step in steps if (step["target_occupancy"] or {}).get("blocking")}
        finding_ids = {
            action_id
            for item in report["findings"]
            if item["code"] in ("OCCUPIED_DESTINATION", "DESTINATION_CLEARED_LATER")
            for action_id in item["action_ids"]
        }
        self.assertEqual(blocked_ids, {1, 3})
        self.assertEqual(finding_ids, blocked_ids)
        self.assertEqual(report["sequence_check"]["blocked_destinations"], 2)


class ShelfScanOccupantTests(unittest.TestCase):
    def test_shelf_map_shows_the_before_photo_product_standing_in_a_destination(self):
        raw = [
            _row(1, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "01", 3, 2),
                 product_title="Incoming", upc="111"),
        ]
        shelf = {("1", "3", "2"): {"product": "Marked OK here", "upc": "222"}, ("1", "9", "9"): {"product": "Elsewhere", "upc": "5"}}
        slots = {slot["id"]: slot for slot in shelf_slots_from_backend_actions(raw, shelf_products=shelf)}
        self.assertEqual(slots["Bay01_S3_P2"]["current"], "Marked OK here")
        self.assertEqual(slots["Bay01_S3_P2"]["target"], "Incoming")
        self.assertEqual(len(slots), 1)
        self.assertIsNone(shelf_slots_from_backend_actions(raw)[0]["current"])

    def test_reads_every_detected_product_slot_from_the_before_photo(self):
        scans = [
            {
                "stage": "pre_photo",
                "section": "01",
                "items": [
                    {"upc": "222", "label": "Marked OK here", "on_shelf_position": "3:2", "type": "ok"},
                    {"upc": "222", "label": "Marked OK here", "on_shelf_position": "3:2", "type": "ok"},
                    {"upc": "", "label": "", "on_shelf_position": "3:5", "type": "unknown"},
                    {"upc": "999", "label": "Gone", "on_shelf_position": "3:6", "type": "missing"},
                    {"upc": "888", "label": "No slot", "on_shelf_position": "", "type": "ok"},
                ],
            },
            {
                "stage": "post_photo",
                "section": "01",
                "items": [{"upc": "777", "label": "After", "on_shelf_position": "1:1", "type": "ok"}],
            },
        ]
        found = shelf_products_from_scans(scans)
        self.assertEqual(found[("01", "3", "2")], {"product": "Marked OK here", "upc": "222", "scan_type": "ok"})
        self.assertEqual(found[("01", "3", "5")], {"product": "Unidentified product", "upc": "", "scan_type": "unknown"})
        self.assertNotIn(("01", "3", "6"), found)
        self.assertNotIn(("01", "1", "1"), found)
        self.assertEqual(len(found), 2)


class ShelfResetBackendEndpointTests(unittest.TestCase):
    def setUp(self):
        self._saved_tokens = dict(runner_server.INSTANCE_TOKENS)
        self._saved_token = runner_server.TOKEN
        runner_server.INSTANCE_TOKENS.clear()
        runner_server.TOKEN = None
        persist = patch.object(runner_server, "remember_instance_tokens", lambda: None)
        persist.start()
        self.addCleanup(persist.stop)

    def tearDown(self):
        runner_server.INSTANCE_TOKENS.clear()
        runner_server.INSTANCE_TOKENS.update(self._saved_tokens)
        runner_server.TOKEN = self._saved_token

    def test_credentials_load_live_rows_in_order(self):
        raw = [
            _row(3, "remove", current=_position("remove")),
            _row(8, "place_on_shelf_add_to_bay", expected=_position("place_on_shelf_add_to_bay", "4", 2, 2)),
        ]

        def fake_access(host, base_url, username, password, supplied_token):
            self.assertEqual(username, "associate")
            self.assertEqual(password, "secret")
            self.assertEqual(supplied_token, "")
            return "fresh-token", "credentials"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_live_task_actions", return_value=(raw, "https://harr.rebotics.net/actions")):
            result = runner_server.run_shelf_reset_backend_actions({
                "instance": "harr",
                "task_id": "8648127",
                "username": "associate",
                "password": "secret",
                "token": "stale-token",
            })

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["source"], "live")
        self.assertEqual([step["id"] for step in result["steps"]], [3, 8])
        self.assertEqual(result["action_count"], 2)
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("fresh-token", json.dumps(result))
        self.assertNotIn("stale-token", json.dumps(result))

    def test_missing_sign_in_asks_for_credentials(self):
        result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 1})
        self.assertEqual(result["error_code"], "AUTH_REQUIRED")
        self.assertIn("username", result["message"].lower())

    def test_rejected_token_is_forgotten(self):
        runner_server.INSTANCE_TOKENS[HOST] = "expired-token"
        runner_server.TOKEN = "expired-token"

        def fake_access(*_args):
            return "expired-token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_live_task_actions", side_effect=runner_server.LiveActionsAuthError("rejected")):
            result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 1})

        self.assertEqual(result["error_code"], "AUTH_REQUIRED")
        self.assertNotIn(HOST, runner_server.INSTANCE_TOKENS)

    def test_empty_action_list_stays_empty(self):
        def fake_access(*_args):
            return "token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_live_task_actions", side_effect=ValueError("Task #1 on https://harr.rebotics.net has no actions yet.")), \
             patch.object(runner_server, "_shelf_task_scan_status", return_value="NO_CAPTURE"):
            result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 1})

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["steps"], [])
        self.assertIn("no shelf capture", result["message"])
        self.assertEqual(result["source"], "live")

    def test_auto_convert_same_bay_set_aside_to_fix_in_bay(self):
        raw = [
            _row(1, "ACTION_MOVE",
                 current=_position("set_aside", "2", 2, 7),
                 expected=_position("place_on_shelf_add_to_bay", "2", 2, 1),
                 product_title="Cool Whip Lite", upc="038000175930"),
            _row(2, "ACTION_MOVE",
                 current=_position("set_aside", "2", 6, 2),
                 expected=_position("place_on_shelf_add_to_bay", "3", 6, 2),
                 product_title="Lemon Cream Pie", upc="012345678905"),
        ]
        from core.backend_shelf_actions import convert_same_bay_set_asides_to_fix_in_bay
        converted, count = convert_same_bay_set_asides_to_fix_in_bay(raw)
        self.assertEqual(count, 1)
        self.assertEqual(converted[0]["current_position"]["action"], "fix_position_fix_in_bay")
        self.assertEqual(converted[0]["expected_position"]["action"], "fix_position_fix_in_bay")
        self.assertEqual(converted[1]["current_position"]["action"], "set_aside")

        def fake_access(*_args):
            return "token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_shelf_reset_actions", return_value=(raw, "https://krcs.rebotics.net/actions")):
            res_default = runner_server.run_shelf_reset_backend_actions({"instance": "krcs", "task_id": 44093318})
            self.assertEqual(res_default["converted_same_bay_set_asides"], 0)
            self.assertEqual(res_default["validation"]["rule_check"]["same_bay_set_aside"], 1)
            self.assertEqual(len(res_default["steps"]), 4)  # 2 steps each, rows untouched
            self.assertEqual(raw[0]["current_position"]["action"], "set_aside")

            res_converted = runner_server.run_shelf_reset_backend_actions({
                "instance": "krcs", "task_id": 44093318, "auto_convert_same_bay": True
            })
            self.assertEqual(res_converted["converted_same_bay_set_asides"], 1)
            self.assertEqual(res_converted["validation"]["rule_check"]["same_bay_set_aside"], 0)
            self.assertEqual(len(res_converted["steps"]), 3)  # 1 step for same-bay + 2 steps for cross-bay

    def test_endpoint_keeps_backend_order_and_reports_the_sequence_check(self):
        raw = [
            _row(8, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111"),
            _row(3, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="222"),
        ]

        def fake_access(*_args):
            return "token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_shelf_reset_actions", return_value=(raw, "https://harr.rebotics.net/actions")):
            result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 5})

        self.assertEqual([step["id"] for step in result["steps"]], [8, 3])
        self.assertEqual([step["id"] for step in result["mobile_steps"]], [3, 8])
        self.assertEqual(result["mobile_steps"][0]["sequence_label"], "All bays · Remove")
        self.assertEqual(result["mobile_steps"][1]["sequence_label"], "Bay 1 · Add items")
        self.assertEqual(result["bay_photos"], {})
        self.assertEqual(result["steps"][0]["target_occupancy"]["status"], "occupied_cleared_later")
        self.assertEqual(result["sequence"]["order"], "backend")
        self.assertEqual(result["sequence"]["blocked_destinations"], 1)
        self.assertEqual(result["validation"]["sequence_check"]["destination_cleared_later"], 1)
        self.assertEqual(result["shelf_scan"]["status"], "not_used")
        self.assertIn("order the backend returned", result["message"])
        # The phone order removes the old product first, so only the backend order is blocked here.
        self.assertEqual(result["blocked_summary"]["backend"]["total"], 1)
        self.assertEqual(result["blocked_summary"]["mobile"]["total"], 0)

    def test_endpoint_replays_the_phone_order_for_a_task_that_is_already_done(self):
        raw = [
            _row(8, "place_on_shelf_restock", expected=_position("place_on_shelf_restock", "1", 1, 1),
                 product_title="Incoming", upc="111", state="STATE_ACCEPTED"),
            _row(3, "remove", current=_position("remove", "1", 1, 1), product_title="Old", upc="222",
                 state="STATE_ACCEPTED"),
        ]

        def fake_access(*_args):
            return "token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_shelf_reset_actions", return_value=(raw, "https://harr.rebotics.net/actions")):
            result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 5})

        self.assertEqual([step["id"] for step in result["mobile_steps"]], [3, 8])
        self.assertEqual(result["mobile_hidden"], [])
        self.assertTrue(result["mobile_steps"][0]["already_handled"])
        # Flags follow the phone order, where the remove comes first, so nothing is taken away too late.
        self.assertEqual(result["plan_flags"]["counts"]["occupied_cleared_late"], 0)
        self.assertEqual(result["blocked_summary"]["backend"]["moves_later"], 1)
        self.assertEqual(result["blocked_summary"]["mobile"]["room_made"], 1)
        self.assertEqual(result["blocked_summary"]["mobile"]["total"], 0)

    def test_endpoint_checks_destinations_against_the_before_photo(self):
        raw = [
            _row(1, "place_on_shelf_restock",
                 expected={**_position("place_on_shelf_restock", "01", 3, 2), "scan_id": 555},
                 product_title="Incoming", upc="111"),
        ]
        scan_payload = {
            "id": 555, "stage": "pre_photo", "section": "01",
            "items": [{"upc": "222", "label": "Marked OK here", "on_shelf_position": "3:2", "type": "ok"}],
        }

        def fake_access(*_args):
            return "token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_shelf_reset_actions", return_value=(raw, "https://harr.rebotics.net/actions")), \
             patch.object(runner_server, "fetch_scan_payloads", return_value=[scan_payload]) as fetched:
            result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 5})

        self.assertEqual(fetched.call_args.args[2], [555])
        occupancy = result["steps"][0]["target_occupancy"]
        self.assertEqual(occupancy["status"], "kept_ok")
        self.assertEqual(occupancy["occupant_product"], "Marked OK here")
        self.assertEqual(result["shelf_scan"], {"status": "used", "scans": 1, "positions": 1})
        self.assertEqual(result["validation"]["sequence_check"]["destination_never_cleared"], 0)
        self.assertEqual(result["validation"]["sequence_check"]["destination_kept_ok"], 1)
        self.assertEqual(occupancy["occupant_kind"], "marked_ok")
        self.assertEqual(result["blocked_summary"]["mobile"]["kept_ok"], 1)
        self.assertEqual(result["blocked_summary"]["backend"]["kept_ok"], 1)
        self.assertEqual(result["blocked_summary"]["backend"]["total"], 0)

    def test_endpoint_says_so_when_the_before_photo_cannot_be_read(self):
        raw = [
            _row(1, "place_on_shelf_restock",
                 expected={**_position("place_on_shelf_restock", "01", 3, 2), "scan_id": 555},
                 product_title="Incoming", upc="111"),
        ]

        def fake_access(*_args):
            return "token", "saved"

        with patch.object(runner_server, "investigation_access", fake_access), \
             patch.object(runner_server, "fetch_shelf_reset_actions", return_value=(raw, "https://harr.rebotics.net/actions")), \
             patch.object(runner_server, "fetch_scan_payloads", side_effect=RuntimeError("scan service down")):
            result = runner_server.run_shelf_reset_backend_actions({"instance": "harr", "task_id": 5})

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["shelf_scan"]["status"], "unavailable")
        self.assertIn("scan service down", result["shelf_scan"]["message"])
        self.assertEqual(result["validation"]["sequence_check"]["occupancy_source"], "action_rows")



class ShelfResetMobileContractTests(unittest.TestCase):
    def test_page_loads_live_actions_and_keeps_password_out_of_storage(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        load_start = page.index("async function loadDataset")
        load_end = page.index("function loadLocalFallback")
        load_body = page[load_start:load_end]
        save_start = page.index("function saveSession")
        save_end = page.index("function restoreSession")
        save_body = page[save_start:save_end]

        self.assertIn("/api/runner/shelf_reset/backend_actions", load_body)
        catalog_start = page.index("async function ensureInstanceSignIn")
        catalog_end = page.index("function normalizeBay")
        catalog_body = page[catalog_start:catalog_end]
        history_at = catalog_body.index("/api/runner/ir_history")
        self.assertLess(catalog_body.index("ensureInstanceSignIn"), history_at)
        self.assertLess(history_at, catalog_body.index("data.signed_in"))
        self.assertLess(catalog_body.index("data.signed_in"), catalog_body.index("populateTaskOptions"))
        self.assertIn("auth_status", catalog_body)
        self.assertIn("submitCredentials", page)
        self.assertIn('id="shelf-username"', page)
        self.assertIn('id="shelf-password"', page)
        self.assertNotIn("shelf_reset/sequence", load_body)
        self.assertNotIn("ir_tasks", load_body)
        self.assertNotIn("clientSideSequenceSlots", load_body)
        self.assertNotIn("loadLocalFallback", load_body)
        self.assertNotIn("password", save_body)

    def test_page_keeps_the_task_loaded_in_the_intelligent_reset_tab(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        catalog = page[page.index("async function loadTasksForInstance"):page.index("function normalizeBay")]
        self.assertIn("const chosen = requested || tasks[0].task_id", catalog)
        self.assertNotIn("selectedTask && tasks.some", catalog)
        listener = page[page.index("window.addEventListener('message'"):page.index("const urlParams")]
        self.assertIn('loadTasksForInstance(state.instance, syncedTask || state.dataset, { submitCredentials: true })', listener)
        self.assertIn("syncedTask = String(taskId)", listener)
        self.assertIn("loadTasksForInstance(state.instance, syncedTask);", page)

        flow = (ROOT / "assets/js/ir-flow.js").read_text(encoding="utf-8")
        app = (ROOT / "assets/js/app.v16.js").read_text(encoding="utf-8")
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("function openShelfMobile(frame, baseSrc, forceReload)", flow)
        self.assertIn("task_id=${encodeURIComponent(loadedTask.taskId)}", flow)
        self.assertIn("IrTaskFlow.openShelfMobile(frame, mobileSrc)", app)
        # The frame has no source until the tab opens, so its first load carries the task.
        frame_tag = index[index.index('<iframe id="iframe-shelf-mobile"'):]
        frame_tag = frame_tag[:frame_tag.index(">")]
        self.assertNotIn(" src=", frame_tag)
        # The page runs inside the dashboard, in the layout of the Intelligent Reset tab: a header card,
        # then a frame that grows to its content, so only the dashboard scrolls.
        self.assertIn("'shelf_reset_mobile.html?v=20261209p&embed=1'", app)
        self.assertIn('class="panel ir-control-center shelf-mobile-head"', index)
        self.assertIn('scrolling="no"', frame_tag)
        panel = index[index.index('id="panel-shelf-mobile"'):index.index('<iframe id="iframe-shelf-mobile"')]
        self.assertNotIn("Pop Out", panel)
        self.assertNotIn("Reload", panel)
        self.assertIn("data.type === 'SHELF_MOBILE_HEIGHT'", app)
        self.assertIn("type: 'DASHBOARD_THEME'", app)
        self.assertIn("html.embedded", page)
        self.assertIn("type: 'SHELF_MOBILE_HEIGHT'", page)
        self.assertIn("event.data.type === 'DASHBOARD_THEME' && EMBEDDED", page)
        # A frame as tall as its content has no fixed viewport, so nothing may size itself by vh there.
        self.assertIn("html.embedded { --vh-unit: 8px; }", page)
        self.assertIn("html.embedded .workspace > .dashboard-grid { height: auto; }", page)
        self.assertIn("Did the backend make room before each placement?", page)
        self.assertIn("never emptied", page)

    def test_page_shows_two_panels_and_keeps_the_rest_under_more_details(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        main = page[page.index('<main id="main-dashboard-grid"'):page.index("</main>")]
        for title in ("Mobile Simulator", "Synthetic Realogram"):
            self.assertIn(title, main)
        self.assertNotIn("Rule Flags", main)
        self.assertNotIn("col-flags", main)
        self.assertNotIn("Action Details", main)
        self.assertNotIn("sequence-section", main)
        advanced = page[page.index('<details id="advanced-panel"'):page.index("</details>\n  </div>\n\n  <script>")]
        self.assertIn("col-action-details", advanced)
        self.assertIn("col-flags", advanced)
        self.assertIn("Rule Flags", advanced)
        self.assertIn('id="sequence-section"', advanced)
        self.assertNotIn(" open", advanced.split(">", 1)[0])
        # The simulator shows the list the way the phone displays it, with backend order one click away.
        self.assertIn('state.orderMode = state.mobileSteps.length ? "mobile" : "backend";', page)
        mobile_header = page[page.index('aria-label="Mobile Associate Experience"'):page.index('class="phone-frame"')]
        self.assertIn("setOrderMode('mobile')", mobile_header)
        self.assertIn("setOrderMode('backend')", mobile_header)
        self.assertIn("As the phone shows it", mobile_header)
        # Flags are numbered by the phone's steps and open the step where the simulator shows that action.
        self.assertIn("function stepOnScreen(n)", page)
        self.assertIn("function showFlagStep(n)", page)
        self.assertIn('(state.planFlags || {}).order === "mobile"', page)
        self.assertIn("Already done on the phone", page)
        self.assertIn("state.planFlags = data.plan_flags || null;", page)

    def test_phone_prints_the_upc_the_flow_phase_and_what_identify_leads_to(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        self.assertIn("function upcChipHtml(step)", page)
        self.assertIn('getElementById("product-upc-text").innerHTML = upcChipHtml(step);', page)
        self.assertIn("read from the before photo", page)
        self.assertIn("UPC not known yet. Scan the product", page)
        self.assertIn("step.flow_label || step.sequence_label", page)
        self.assertIn("step.identify_outcome", page)
        self.assertIn("After you identify it:", page)
        self.assertNotIn("Not in the associate flow", page)
        self.assertNotIn("out_of_flow", page)
        self.assertIn('group("Held by an unidentified product", "#ef4444", unidentified)', page)
        self.assertIn('unidentified: { text: "Unidentified · stays"', page)

    def test_realogram_is_compact_follows_played_steps_and_draws_the_move_arrow(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        rack = page[page.index("function renderShelfRack()"):page.index("function inspectSlot(")]
        self.assertIn('class="mini-rack', rack)
        self.assertIn("grid-template-columns:repeat(${columns}, minmax(0, 1fr))", rack)
        self.assertIn("drawGridArrow(activeStep)", rack)
        self.assertIn("function arrowSvg(", page)
        # A jump replays every earlier step, so the map and the photo show the shelf at that step.
        jump = page[page.index("function jumpToStep("):page.index("// Master Render Method")]
        self.assertIn("replayShelfTo(targetIndex);", jump)
        self.assertIn("state.slots = clone(state.initialSlots);", page[page.index("function replayShelfTo("):page.index("function pushHistory(")])
        self.assertIn("state.initialSlots = JSON.parse(JSON.stringify(state.slots));", page)
        photo = page[page.index("function playedChanges()"):page.index("function renderShelfRack()")]
        self.assertIn("done-${change.kind}", photo)
        self.assertIn('class="photo-arrow"', photo)

    def test_synthetic_realogram_builds_the_shelf_from_product_images_and_moves_them(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        self.assertIn('state.realogramView = Object.keys(state.bayPhotos).length ? "synth" : "grid";', page)
        self.assertIn("setRealogramView('synth')", page)
        # Each place gets the product image cut from its bay photo, and the images follow the steps.
        self.assertIn("function attachProductImages()", page)
        self.assertIn("function synthRackHtml(", page)
        synth = page[page.index("function synthRackHtml("):page.index("function setRealogramView(")]
        crop = page[page.index("function cropImageHtml("):page.index("function synthRackHtml(")]
        self.assertIn("background-image:var(--bay-img-${crop.bay})", crop)
        self.assertIn("const tileImage = cropImageHtml;", synth)
        self.assertIn("Object.keys(photos).map((bay) =>", synth)
        step = page[page.index("function applyStepToShelf("):page.index("function undoStep()")]
        for role in ('"remove"', '"set_aside"', '"move_to_bay"', '"restock"', '"swap"', '"identify"'):
            self.assertIn(role, step)
        self.assertIn("heldFacings: clone(state.heldFacings || {}),", page)
        self.assertIn("drawGridArrow(activeStep, \"synth-rack\")", page)
        # A place holds one facing per product box the photo found there, each with its own image.
        attach = page[page.index("function attachProductImages()"):page.index("function cropOfItem(")]
        self.assertIn("slot.facings = here.length", attach)
        self.assertIn("crop: cropOfItem(photoBay, item), box: item.box", attach)
        # A step takes only the facings of its own product; several actions for one product share them.
        self.assertIn("function facingsForStep(step, slot, at = state.stepIndex)", page)
        self.assertIn("match.slice(0, Math.ceil(match.length / Math.max(1, step._leftHere || 1)))", page)
        self.assertIn('if (key === "?identify") return isUnidentifiedFacing(f) && !f.identified && !f.identifyStep;', page)
        self.assertIn("countStepsLeftHere(state.mobileSteps);", page)
        # A facing that leaves stays as a gap with the step that took it; set-aside facings come back with their image.
        self.assertIn('takeFacings(fromS, facingsForStep(step, fromS, at), "removed", by);', step)
        self.assertIn('if (taken.length) state.heldFacings[step.id] = taken;', step)
        self.assertIn("placeFacings(toS, heldFacingsOf(step) || [newFacing(step)]);", step)
        self.assertIn('fc.push("hole", `hole-${f.gap}`);', synth)
        # A product the before photo never showed is drawn as new stock, not as a lost image.
        self.assertIn('<b>New stock</b>', synth)
        # Identify marks only the facing it identifies, once a UPC is known.
        self.assertIn("const upc = (state.identifyUpc || {})[step.id] || step.upc;", step)
        self.assertIn("f.identified = true;", step)
        # The facing the step works on is highlighted, so every Next visibly moves the highlight.
        self.assertIn('if (marks.focusFacings.has(f.id)) fc.push("on");', synth)

    def test_emulator_removes_moves_and_typed_upcs_replay_with_undo(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        # A tap selects one facing; Remove and Move act on that facing only.
        self.assertIn("synthTap('${id}', '${escapeText(f.id)}')", page)
        self.assertIn("function synthTap(id, facingId)", page)
        self.assertIn("function manualRemove()", page)
        self.assertIn("function manualMove(fromId, toId)", page)
        self.assertIn("facingId: state.selectedFacing,", page)
        # The bar opens on the facing of the step on screen after Next, Undo and a jump.
        self.assertIn("function selectStepFacing()", page)
        self.assertEqual(page.count("selectStepFacing();"), 4)
        # A step whose product is already gone from its place says who took it.
        self.assertIn("function alreadyGoneHtml(step)", page)
        self.assertIn("${alreadyGoneHtml(step)}${done}", page)
        # Manual actions are recorded with the step they were made before, so replay and undo keep them.
        commit = page[page.index("function commitManual("):page.index("function setRealogramView(")]
        self.assertIn("state.manual = [...(state.manual || []), m];", commit)
        self.assertIn("pushHistory();", commit)
        self.assertIn("manual: clone(state.manual || []),", page)
        self.assertIn("state.manual = prev.manual || [];", page)
        self.assertIn("if (m.kind === \"remove\")", page)
        # A typed UPC at the identify step is used for that step and then the step runs.
        self.assertIn("id=\"identify-upc-input\"", page)
        self.assertIn("function identifyWithUpc(id)", page)
        self.assertIn("const upc = (state.identifyUpc || {})[step.id] || step.upc;", page)

    def test_realogram_shows_the_bay_photo_with_product_boxes(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        self.assertIn("state.bayPhotos = data.bay_photos || {};", page)
        self.assertIn("setRealogramView('photo')", page)
        self.assertIn("setRealogramView('grid')", page)
        photo = page[page.index("function bayPhotosHtml("):page.index("function renderShelfRack()")]
        self.assertIn("photo.image", photo)
        self.assertIn("item.box", photo)
        # One FROM and one TO highlight per place, and a zoom on the step's area with a large arrow.
        self.assertIn('spot(step.fromLocation, "from", "FROM")', photo)
        self.assertIn('spot(step.toLocation, "to", "TO")', photo)
        self.assertIn('class="bay-zoom"', photo)
        self.assertIn("type-${item.type", photo)

    def test_realogram_shows_only_the_bay_of_the_step_on_screen(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        self.assertIn("function activeStepBays()", page)
        rack = page[page.index("function renderShelfRack()"):page.index("function inspectSlot(")]
        # By default the realogram follows the step on screen. The bay tabs and All bays stay available.
        self.assertIn('state.activeBayFilter = "STEP";', page)
        self.assertIn('const following = state.backendMode && state.activeBayFilter === "STEP";', rack)
        self.assertIn("stepBays.includes(sBay)", rack)
        self.assertIn('bayTab("STEP", "Follow step"', rack)
        self.assertIn('bayTab("ALL", `All bays (', rack)
        self.assertIn("Bay ${b}", rack)
        # A step change must not pin the bay while the realogram is following.
        follow = page[page.index("function followStepBay()"):page.index("function selectStepFacing()")]
        self.assertIn('state.activeBayFilter !== "STEP"', follow)
        self.assertEqual(page.count("followStepBay();"), 3)

    def test_page_marks_every_blocked_destination_and_reports_the_sequence(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        self.assertIn('id="sequence-check"', page)
        self.assertIn('id="order-mode-mobile"', page)
        self.assertIn("function setOrderMode", page)
        self.assertIn("state.mobileSteps", page)
        self.assertIn('data-type="BLOCKED"', page)
        self.assertIn("function renderSequenceCheck", page)
        self.assertIn("blockedDestinations", page)
        self.assertIn('filterType === "BLOCKED"', page)
        self.assertNotIn("identify, remove, then each bay", page)
        self.assertNotIn("Identify and remove cover every bay first", page)
        self.assertIn("const look = { ...occupancyStyle(s.target_occupancy) }", page)

    def test_page_explains_each_block_inside_the_action_sequence(self):
        page = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
        self.assertIn("Where the associate gets blocked", page)
        self.assertIn("Marked OK · kept", page)
        # The phone lists three products in hand, soonest put-back first, and counts the rest.
        self.assertIn("function productsInHand", page)
        self.assertIn("next put-back at step ${nextBack.placeAt + 1}", page)
        self.assertIn("soon.slice(0, 3)", page)
        # A hold that makes room stays allowed: it says who needs the spot and when the product goes back.
        self.assertIn("function holdNoteHtml", page)
        self.assertIn("Hold to make room", page)
        self.assertIn("needs this spot", page)
        self.assertIn("held to make room)", page)
        self.assertIn("same_bay_hold_for_room", page)
        # A step that puts a product down says whether its place is free, and who left it, or is still taken.
        # A set aside is judged by the step that puts its product back.
        self.assertIn("function targetCheck(step)", page)
        self.assertIn("is free: ${occ.cleared_product", page)
        self.assertIn("It only leaves at step ${occ.cleared_at_step}, after this one.", page)
        self.assertIn('Put back at step ${state.steps.indexOf(at) + 1}: ', page)
        self.assertIn("${ruleFlagsHtml(step, false)}${targetCheckHtml(step)}", page)
        # The TO tile on the realogram shows the same verdict.
        self.assertIn('class="synth-chip to ${marks.toCheck ? marks.toCheck.kind : ""}"', page)
        self.assertIn("function blockerSentence", page)
        # A row under each blocked step puts the reason inside the sequence the associate follows.
        self.assertIn("blockerRowHtml(s)", page)
        # The three phases of the associate app are named in the panel.
        self.assertIn("① Identify all bays", page)
        self.assertIn("② Remove all bays", page)
        self.assertIn("③ Bay by bay", page)
        self.assertIn("pick from", page)
        self.assertIn("Needs to move first", page)
        self.assertIn("Pick it up and hold it", page)
        self.assertIn("Slide it to another spot in this bay", page)
        self.assertIn("Put the held item onto the shelf", page)
        self.assertIn("Bring it from the backroom and place it", page)
        self.assertIn("state.blockedSummary", page)
        self.assertIn("hidden", page[page.index('id="view-tab-rules"') - 80:page.index('id="view-tab-rules"') + 120])
