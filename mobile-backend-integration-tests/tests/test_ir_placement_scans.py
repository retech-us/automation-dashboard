"""Scan comparison on the Intelligent Reset tab: how it finds the scans of a task."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parents[1]))
sys.path.insert(0, str(TESTS_DIR.parents[0]))
import runner_server  # noqa: E402

HOST = "https://harr.rebotics.net"


def action(scan_id=None, processing_action=None, positions=True):
    item = {"id": 1, "action": "ACTION_MOVE"}
    if processing_action is not None:
        item["processing_action"] = processing_action
    if scan_id is not None:
        if positions:
            item["current_position"] = {"scan_id": scan_id, "shelf": 1}
            item["expected_position"] = {"scan_id": scan_id, "shelf": 1}
        else:
            item["scan_id"] = scan_id
    return item


def fake_lists(by_stage):
    """Answer fetch_task_action_list from {stage: items}; the key None is the unfiltered list."""
    calls = []

    def fetch(base_url, token, task_id, stage=None):
        calls.append(stage)
        value = by_stage.get(stage, [])
        if isinstance(value, str):
            return [], value, None, "url"
        return list(value), None, 200, "url"

    fetch.calls = calls
    return fetch


class IrPlacementScanDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self._cache = dict(runner_server.TASK_SCAN_CACHE)
        runner_server.TASK_SCAN_CACHE.clear()
        patcher = patch.object(runner_server, "TOKEN", "token")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: (runner_server.TASK_SCAN_CACHE.clear(), runner_server.TASK_SCAN_CACHE.update(self._cache)))

    def run_handler(self, by_stage):
        fetch = fake_lists(by_stage)
        report = {"status": "ready", "by_stage": {}}
        with patch.object(runner_server, "fetch_task_action_list", side_effect=fetch), \
             patch.object(runner_server, "placement_for_task_scans", return_value=report) as compared:
            result = runner_server.ReboticsRunnerHandler._handle_ir_placement(None, {"task_id": ["77"], "instance": ["harr"]})
        return result, compared, fetch

    def test_scan_ids_are_read_from_every_field_the_task_list_reads(self):
        ids = runner_server.scan_ids_from_action_items([
            action(scan_id=11),
            action(scan_id=12, positions=False),
            action(processing_action=13),
            action(scan_id=11),
        ])
        self.assertEqual(ids, [11, 12, 13])

    def test_a_scan_named_only_by_processing_action_is_compared(self):
        result, compared, _ = self.run_handler({"pre_photo": [action(processing_action=501)], "post_photo": []})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["scan_ids"], [501])
        self.assertEqual([row["id"] for row in compared.call_args.args[2]], [501])

    def test_the_unfiltered_list_is_used_when_the_stage_lists_are_empty(self):
        result, _, fetch = self.run_handler({"pre_photo": [], "post_photo": [], None: [action(scan_id=601), action(scan_id=602)]})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["scan_ids"], [601, 602])
        self.assertEqual(fetch.calls, ["pre_photo", "post_photo", None])

    def test_the_unfiltered_list_is_not_fetched_when_a_stage_already_found_scans(self):
        _, _, fetch = self.run_handler({"pre_photo": [action(scan_id=701)]})
        self.assertNotIn(None, fetch.calls)

    def test_scans_the_task_list_already_found_are_the_last_resort(self):
        runner_server.TASK_SCAN_CACHE[(HOST, 77)] = {"all_scan_ids": [801, 802]}
        result, _, _ = self.run_handler({})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["scan_ids"], [801, 802])

    def test_a_task_with_no_actions_says_so(self):
        result, compared, _ = self.run_handler({})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("no generated actions yet", result["error"])
        compared.assert_not_called()

    def test_actions_that_name_no_scan_say_how_many_there_are(self):
        result, _, _ = self.run_handler({"pre_photo": [action(), action()], "post_photo": [action()]})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("3 actions", result["error"])
        self.assertIn("none of them name a scan", result["error"])

    def test_an_expired_sign_in_still_asks_to_sign_in_again(self):
        result, _, _ = self.run_handler({"pre_photo": "HTTP 401 from action-list", "post_photo": "HTTP 401 from action-list", None: "HTTP 401 from action-list"})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("session has expired", result["error"])

    def test_a_failed_request_is_reported_instead_of_hidden(self):
        result, _, _ = self.run_handler({"pre_photo": "The read operation timed out", "post_photo": [], None: []})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("pre_photo: The read operation timed out", result["error"])


if __name__ == "__main__":
    unittest.main()
