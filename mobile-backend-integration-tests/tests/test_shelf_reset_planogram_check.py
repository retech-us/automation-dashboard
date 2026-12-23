"""Shelf Reset Mobile: planogram check, faster bay loading, and smaller responses."""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import runner_server
from core import scan_issue_investigator as scan_investigator


PAGE = (ROOT / "shelf_reset_mobile.html").read_text(encoding="utf-8")
BASE = "https://stgsams.rebotics.net"


def _planogram_row(section, shelf, position, product_id):
    return {"section": section, "shelf": shelf, "position": position, "product": {"id": product_id}}


class PlanogramPlacesTests(unittest.TestCase):
    def test_each_place_is_keyed_by_section_shelf_and_its_order_on_the_shelf(self):
        rows = [
            _planogram_row("1", 6, 5, 105),
            _planogram_row("1", 6, 1, 101),
            _planogram_row("1", 6, 3, 103),
            _planogram_row("2", 6, 1, 201),
        ]
        upcs = {
            "101": {"upc": "818290019660", "title": "CHOBANI CHRY", "image": "https://img.example/101.png"},
            "103": {"upc": "818290018311", "title": "CHOBANI BLUEBERRY"},
            "105": {"upc": "894700010335", "title": "CHOBANI MANGO"},
            "201": {"upc": "818290014665", "title": "CHOBANI MIXED BERRY"},
        }
        places = runner_server.planogram_places(rows, upcs)
        self.assertEqual(sorted(places), ["1|6|1", "1|6|2", "1|6|3", "2|6|1"])
        self.assertEqual(places["1|6|1"]["upc"], "818290019660")
        self.assertEqual(places["1|6|3"]["upc"], "894700010335")
        self.assertEqual(places["2|6|1"]["name"], "CHOBANI MIXED BERRY")
        self.assertEqual(places["1|6|1"]["image"], "https://img.example/101.png")
        self.assertEqual(places["1|6|3"]["image"], "")

    def test_a_product_without_a_upc_keeps_its_place_with_an_empty_upc(self):
        places = runner_server.planogram_places([_planogram_row("1", 1, 1, 9)], {})
        self.assertEqual(places, {"1|1|1": {"upc": "", "name": "", "image": ""}})


class RunShelfPlanogramTests(unittest.TestCase):
    def setUp(self):
        runner_server._PLANOGRAM_CACHE.clear()
        runner_server._PRODUCT_UPC_CACHE.clear()

    def tearDown(self):
        runner_server._PLANOGRAM_CACHE.clear()
        runner_server._PRODUCT_UPC_CACHE.clear()

    def test_reads_the_planogram_once_and_serves_repeat_calls_from_memory(self):
        rows = [_planogram_row("1", 6, 1, 101), _planogram_row("1", 6, 2, 102)]
        upcs = {
            "101": {"upc": "818290019660", "title": "A"},
            "102": {"upc": "818290018311", "title": "B"},
        }
        with patch.object(runner_server, "investigation_access", return_value=("tok", "saved")), \
             patch.object(scan_investigator, "_planogram_rows", return_value=rows) as read_rows, \
             patch.object(scan_investigator, "_product_upcs", side_effect=lambda o, b, t, ids: {i: upcs[i] for i in ids}):
            first = runner_server.run_shelf_planogram({"base_url": BASE, "planogram_id": 1284589})
            second = runner_server.run_shelf_planogram({"base_url": BASE, "planogram_id": 1284589})

        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["planogram_id"], 1284589)
        self.assertEqual(sorted(first["places"]), ["1|6|1", "1|6|2"])
        self.assertEqual(first["products"], 2)
        self.assertEqual(first["without_upc"], 0)
        self.assertEqual(read_rows.call_count, 1)
        self.assertTrue(second.get("cached"))

    def test_a_product_is_looked_up_once_even_when_several_places_use_it(self):
        rows = [_planogram_row("1", 6, 1, 101), _planogram_row("1", 6, 2, 101)]
        with patch.object(runner_server, "investigation_access", return_value=("tok", "saved")), \
             patch.object(scan_investigator, "_planogram_rows", return_value=rows), \
             patch.object(scan_investigator, "_product_upcs", side_effect=lambda o, b, t, ids: {i: {"upc": "818290019660", "title": "A"} for i in ids}) as lookup:
            result = runner_server.run_shelf_planogram({"base_url": BASE, "planogram_id": 77})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(lookup.call_count, 1)

    def test_a_failed_planogram_read_says_so_instead_of_failing_the_page(self):
        with patch.object(runner_server, "investigation_access", return_value=("tok", "saved")), \
             patch.object(scan_investigator, "_planogram_rows", side_effect=RuntimeError("boom")):
            result = runner_server.run_shelf_planogram({"base_url": BASE, "planogram_id": 77})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("boom", result["message"])

    def test_needs_an_instance_and_a_planogram_id(self):
        self.assertEqual(runner_server.run_shelf_planogram({})["status"], "error")
        result = runner_server.run_shelf_planogram({"base_url": BASE})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("name no planogram", result["message"])


class ParallelBayFetchTests(unittest.TestCase):
    def test_bays_load_at_the_same_time_and_the_first_list_is_handed_on_early(self):
        first_rows = [{"id": 1}]
        lock = threading.Lock()
        state = {"now": 0, "peak": 0}

        def fake_fetch(base_url, task_id, token, timeout=12, section=None):
            if section is None:
                return first_rows, f"{base_url}/full"
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
            time.sleep(0.2)
            with lock:
                state["now"] -= 1
            return [{"id": 100 + int(section)}], f"{base_url}/section/{section}"

        early = []
        with patch.object(runner_server, "fetch_live_task_actions", side_effect=fake_fetch), \
             patch.object(runner_server, "_section_names", return_value=["1", "2", "3", "4"]):
            rows, url = runner_server.fetch_shelf_reset_actions(
                BASE, 45780942, "tok", on_first_rows=lambda rows: early.append(rows)
            )

        self.assertEqual(early, [first_rows])
        self.assertGreaterEqual(state["peak"], 2, "bay requests should overlap, not run one after another")
        self.assertEqual(sorted(row["id"] for row in rows), [1, 101, 102, 103, 104])
        self.assertTrue(url.endswith("/section/4"))

    def test_the_action_request_waits_long_enough_for_a_slow_retailer(self):
        self.assertGreaterEqual(runner_server.SHELF_ACTION_TIMEOUT_S, 30)

    def test_a_list_with_no_bays_returns_the_full_list_only(self):
        with patch.object(runner_server, "fetch_live_task_actions", return_value=([{"id": 1}], "u")) as fetch, \
             patch.object(runner_server, "_section_names", return_value=[]):
            rows, url = runner_server.fetch_shelf_reset_actions(BASE, 1, "tok")
        self.assertEqual(rows, [{"id": 1}])
        self.assertEqual(fetch.call_count, 1)


class ShelfResponseTests(unittest.TestCase):
    def test_the_same_list_is_not_sent_twice(self):
        steps = [{"id": 1}, {"id": 2}]
        result = {"status": "success", "steps": steps, "actions": steps, "timings": {"total_s": 1}}
        slim = runner_server.shelf_response(result)
        self.assertNotIn("actions", slim)
        self.assertIs(slim["steps"], steps)
        self.assertEqual(slim["timings"], {"total_s": 1})

    def test_a_different_actions_list_is_kept(self):
        result = {"steps": [{"id": 2}], "actions": [{"id": 1}]}
        self.assertIs(runner_server.shelf_response(result), result)


class PlanogramCheckPageTests(unittest.TestCase):
    def test_the_planogram_check_sits_in_the_step_box_above_the_realogram(self):
        step_box = PAGE[PAGE.index('<section id="step-panel"'):PAGE.index('<div class="workspace">')]
        self.assertIn('id="compliance-card"', step_box)
        self.assertIn('class="planogram-top-controls"', step_box)
        self.assertLess(PAGE.index('<section id="step-panel"'), PAGE.index('aria-label="Visual Planogram Map"'))
        self.assertLess(PAGE.index('<div class="clean-legend">'), PAGE.index('id="shelf-rack-container"'))

    def test_the_page_reads_the_planogram_through_the_new_endpoint(self):
        self.assertIn("/api/runner/shelf_reset/planogram", PAGE)
        self.assertIn("loadPlanogram(data.planogram);", PAGE)
        self.assertIn("planogram_id: planogramId", PAGE)

    def test_the_comparison_is_by_upc_per_place_and_per_bay(self):
        for name in ("function normUpc(value)", "function facingCheck(f, wantUpc)", "function placeCheck(slot, wantUpc)",
                     "function planogramCheck(bay)", "function bayProgress(bay)", "function renderComplianceCard()"):
            self.assertIn(name, PAGE)
        self.assertIn("A place is right when every product in it is the planogram product", PAGE)

    def test_a_bay_is_finished_only_after_every_action_that_touches_it(self):
        self.assertIn("return { done: state.stepIndex > last, left };", PAGE)
        self.assertIn("const touches = (step) =>", PAGE)

    def test_a_finished_bay_opens_a_side_by_side_comparison_with_the_planogram(self):
        for name in ("function bayCompareHtml(bay)", "function comparePanelHtml(bay)", "function setCompareBay(bay)",
                     "Synthetic realogram <small>after all actions</small>", "Planogram <small>what should be there</small>"):
            self.assertIn(name, PAGE)
        # one grid holds both sides, so a shelf's realogram and planogram rows always line up
        self.assertIn("grid-template-columns: minmax(min-content, 1fr) 38px minmax(min-content, 1fr)", PAGE)
        self.assertIn("repeat(var(--n), minmax(var(--cmp-min, 26px), 70px))", PAGE)

    def test_the_two_sides_are_separate_coloured_panels_with_a_gap_between_them(self):
        # each side has its own coloured header and border, and the shelf label sits in the gap
        for needle in ('class="cmp-h realo"', 'class="cmp-h plano"', 'class="cmp-cell realo"', 'class="cmp-cell plano"',
                       'class="cmp-spine"><b>S${shelf}</b>'):
            self.assertIn(needle, PAGE)
        for css in (".cmp-h.realo {", ".cmp-h.plano {", ".cmp-cell.realo {", ".cmp-cell.plano {", ".cmp-spine {"):
            self.assertIn(css, PAGE)
        self.assertNotIn('class="cmp-shelf"', PAGE)

    def test_a_bay_is_compared_only_after_its_last_action_and_then_opens_by_itself(self):
        self.assertIn("if (state.bayDoneReady && done && !state.bayDone[bay]) state.compareBay = bay;", PAGE)
        self.assertIn("if (state.compareBay && !(progress.get(state.compareBay) || {}).done) state.compareBay = null;", PAGE)
        self.assertIn("A bay is compared with the planogram once its last action is played.", PAGE)
        self.assertIn("Compared with the planogram after this bay's last action", PAGE)

    def test_planogram_products_use_the_bay_photo_crop_first_then_the_retailer_image_then_the_name(self):
        crop = PAGE.index("const crop = cropForUpc(wantUpc);")
        image = PAGE.index('class="cmp-img"')
        self.assertLess(crop, image)
        self.assertIn('onerror="this.remove()"', PAGE)
        self.assertIn("onload=\"this.classList.add('ok')\"", PAGE)
        self.assertIn("function toggleCompareSize()", PAGE)
        self.assertIn("function cropImageHtml(crop, aspect, faded)", PAGE)
        self.assertIn("const tileImage = cropImageHtml;", PAGE)

    def test_each_place_is_marked_right_wrong_empty_unidentified_or_not_on_the_planogram(self):
        self.assertIn('const CMP_MARK = { right: "✓", wrong: "✕", empty: "–", unidentified: "?", extra: "+" };', PAGE)
        for css in (".cmp-tile.right", ".cmp-tile.wrong", ".cmp-tile.unidentified", ".cmp-tile.empty", ".cmp-tile.extra"):
            self.assertIn(css, PAGE)

    def test_places_holding_an_ok_product_no_step_touches_are_seeded_and_count_as_right(self):
        self.assertIn('if (item.type !== "ok") return;', PAGE)
        self.assertIn("state.slots.push({", PAGE)
        self.assertIn("Other items (wandering, invader, missing) are not seeded.", PAGE)

    def test_an_empty_place_says_why_and_is_tagged_oos_only_when_the_product_is_nowhere(self):
        self.assertIn("function emptyReason(bay, shelf, position, slot, want)", PAGE)
        self.assertIn("function knownUpcs()", PAGE)
        self.assertIn('const tag = oos && kind !== "other" ? "OOS"', PAGE)
        self.assertIn("The before photo marks this place as missing", PAGE)
        self.assertIn("The before photo detected nothing at this place.", PAGE)
        self.assertNotIn("Nothing stood here in the before photo.", PAGE)
        self.assertIn('class="oos-tag"', PAGE)
        self.assertIn("likely out of stock", PAGE)

    def test_the_finished_synthetic_realogram_marks_every_place_that_differs_from_the_planogram(self):
        self.assertIn("const finished = !!(state.backendMode && state.steps.length && state.stepIndex >= state.steps.length", PAGE)
        self.assertIn("classes.push(`diff-${diff}`)", PAGE)
        self.assertIn("slot: { id: `ghost|${key}`, ghost: true", PAGE)
        for css in (".synth-tile.diff-wrong::after", ".synth-tile.diff-empty::after", ".synth-tile.diff-unidentified::after", ".diff-badge.empty", ".synth-tile.ghost .synth-in"):
            self.assertIn(css, PAGE)
        self.assertIn("After the reset, compared with the planogram:", PAGE)
        self.assertIn('state.activeBayFilter = "ALL"; // the finished realogram', PAGE)

    def test_a_step_also_takes_the_facings_of_its_repeated_rows_with_other_upcs(self):
        self.assertIn("const wanted = [key.slice(4), ...(step.facing_upcs || [])];", PAGE)
        self.assertIn("const hiddenHere = (state.mobileHidden || [])", PAGE)
        self.assertIn("but the phone hides it", PAGE)

    def test_an_empty_place_shows_the_planogram_product_picture_instead_of_blank_space(self):
        self.assertIn("const showPlanned = finished && diff === \"empty\";", PAGE)
        self.assertIn('class="cmp-img oos-img"', PAGE)
        self.assertIn(".synth-tile .ghost-name", PAGE)

    def test_the_action_list_sits_beside_the_realogram_with_a_backend_and_an_ai_order(self):
        self.assertNotIn('id="action-fab"', PAGE)
        self.assertNotIn(".act-list { position: fixed;", PAGE)
        # The action list sits inside the phone screen and scrolls there.
        self.assertIn('<section id="action-column" class="panel-card col-actions"', PAGE)
        self.assertIn('grid-template-areas: "actions map plan plan2";', PAGE)
        # The action list is the top-left column (grid area), then the realogram, the FROM planogram and the TO planogram.
        self.assertIn("grid-area: actions", PAGE)
        self.assertLess(PAGE.index('aria-label="Visual Planogram Map"'), PAGE.index('aria-label="Planogram"'))
        self.assertLess(PAGE.index('aria-label="Planogram"'), PAGE.index('aria-label="Planogram, bay of the TO place"'))
        self.assertNotIn('id="action-column" class="panel-card col-actions" aria-label="Action lists" hidden', PAGE)
        self.assertIn('<div id="action-list" class="act-list"', PAGE)
        self.assertIn("function renderActionList(forceScroll)", PAGE)
        self.assertIn("renderActionList();", PAGE)
        for word in (
            '"done" : (i === cur ? "now" : "left")', "actionListJump(${i})", "setActionListFilter('${key}')",
        ):
            self.assertIn(word, PAGE)
        # The AI planner is not shown in the action list any more.
        self.assertNotIn("setActionListTab('${key}')", PAGE)
        self.assertNotIn('"AI planner"', PAGE)

    def test_the_ai_planner_is_removed_from_the_page(self):
        for word in ("shelfAi", "planner-select", "phone-order-select", "ai-compare-panel", "combo-label",
                     "afterShelfLoad", "planner_compare", "actionListSource", "actionListSwitch", "ai-cmp-"):
            self.assertNotIn(word, PAGE, word)

    def test_every_inline_handler_calls_a_function_the_page_defines(self):
        # A click on a row or button that names a missing function fails silently for the user.
        import re
        handlers = set(re.findall(r'on(?:click|change|keydown|input)="(?:[^"]*?[^\w$.])?([A-Za-z_$][\w$]*)\(', PAGE))
        defined = set(re.findall(r"function\s+([A-Za-z_$][\w$]*)\s*\(", PAGE)) | set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", PAGE))
        self.assertIn("actionListJump", handlers)
        builtins = {"Number", "String", "Boolean", "alert", "confirm", "setTimeout", "open", "print"}
        self.assertEqual(sorted(handlers - defined - builtins), [])

    def test_the_planogram_check_card_is_capped_so_the_views_stay_on_screen(self):
        # A finished bay's comparison (realogram and planogram tiles) scrolls inside the card instead of pushing the views down.
        self.assertIn(".step-panel-main .compliance-card { max-height: 120px; overflow-y: auto; }", PAGE)

    def test_each_action_is_one_clean_line_and_the_current_one_blinks(self):
        # One line per action: "Bay · Shelf · Pos → Bay · Shelf · Pos", built by clearRoute from the same move data as routeText.
        self.assertIn("function clearSpot(spot)", PAGE)
        self.assertIn("function clearRoute(move)", PAGE)
        self.assertIn('return spot ? `Bay ${spot.bay} · Shelf ${spot.shelf} · Pos ${spot.position}` : "";', PAGE)
        self.assertIn('<span class="route">${escapeText(route || "No place")}</span>', PAGE)
        # The current action is bold, blinks, and the others are grey; reduced motion turns the blink off.
        self.assertIn(".act-row.now { color: #f8fafc; font-weight: 800;", PAGE)
        self.assertIn("animation: now-blink 1s ease-in-out infinite;", PAGE)
        self.assertIn("@media (prefers-reduced-motion: reduce) { .act-row.now { animation: none; } }", PAGE)
        self.assertIn(".act-row.done { color: #64748b; opacity: 0.55; }", PAGE)
        # Light theme keeps the text readable.
        self.assertIn('[data-theme="light"] .act-row { color: #475569; }', PAGE)
        self.assertIn('[data-theme="light"] .act-row.now { color: #0c4a6e;', PAGE)
        # The AI diff tools and the "current position / expected position" boxes are not in the action list.
        self.assertNotIn("Only steps that differ", PAGE[PAGE.index("function renderActionList"):PAGE.index("function renderActionList") + 6000])
        self.assertIn("#action-column .loc-routing-box", PAGE)

    def test_the_whole_task_total_appears_only_after_the_last_step(self):
        self.assertIn("if (finished) {", PAGE)
        self.assertIn("All bays done:", PAGE)

    def test_one_load_serves_repeat_requests_for_the_same_task(self):
        self.assertIn("let datasetLoad = null;", PAGE)
        self.assertIn("async function loadDatasetOnce(datasetName, instance) {", PAGE)
        self.assertIn("if (datasetLoad && datasetLoad.key === key) return datasetLoad.promise;", PAGE)

    def test_the_load_time_is_shown_on_the_card(self):
        self.assertIn("Task loaded in", PAGE)
        self.assertIn("planogram read in", PAGE)
        self.assertIn("state.loadTimings = data.timings || null;", PAGE)


class SimplerScreenTests(unittest.TestCase):
    def test_the_main_screen_is_the_phone_and_the_realogram_with_the_planogram_check(self):
        main = PAGE[PAGE.index('<main id="main-dashboard-grid"'):PAGE.index("</main>")]
        self.assertNotIn('id="compliance-card"', main)
        self.assertIn('id="compliance-card"', PAGE[PAGE.index('<section id="step-panel"'):PAGE.index('<div class="workspace">')])
        self.assertNotIn("rule-flags-body", main)
        self.assertIn('grid-template-areas: "actions map plan plan2";', PAGE)
        self.assertNotIn('"mobile map flags"', PAGE)

    def test_everything_else_sits_behind_one_closed_more_details_link(self):
        self.assertIn("<summary>More details: reset result, what went wrong and why, step list</summary>", PAGE)
        self.assertNotIn("<summary>Advanced details</summary>", PAGE)
        more = PAGE[PAGE.index('<details id="advanced-panel"'):PAGE.index("</details>\n  </div>\n\n  <script>")]
        self.assertIn('id="rule-flags-body"', more)

    def test_the_step_shows_one_short_needs_attention_box(self):
        self.assertIn('<div class="attention-box"><div class="attention-title">🚩 Needs attention</div>', PAGE)
        self.assertIn('split(/(?<=[.!?])\\s/)[0]', PAGE)

    def test_the_trace_filters_are_cut_to_all_needs_attention_and_place_still_taken(self):
        chips = PAGE[PAGE.index('id="trace-filter-chips"'):PAGE.index('id="trace-table-body"')]
        self.assertEqual(chips.count("t-filter-chip"), 3)
        for label in ("All", "⛔ Place still taken", "🚩 Needs attention"):
            self.assertIn(label, chips)
        for gone in ("Pull (Remove)", "Set-Aside (Cart)", "✋ Hold", "Move / Fix-in-Bay", "From Cart", "Restock"):
            self.assertNotIn(gone, chips)


if __name__ == "__main__":
    unittest.main()
