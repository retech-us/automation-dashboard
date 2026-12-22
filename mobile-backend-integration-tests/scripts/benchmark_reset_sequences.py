"""Benchmark the AI minimum-effort order against the latest phone order on every saved snapshot.

    python3 scripts/benchmark_reset_sequences.py              # every raw_backend_actions_task_*.json
    python3 scripts/benchmark_reset_sequences.py --task 8648127  # one snapshot, printed as JSON

Each snapshot runs in its own process with a timeout, so one slow task cannot hang the run.
Offline only: no retailer API is called and no shelf scans are used (they are not in the snapshots).
Writes test-reports/reset_sequence_benchmark.json and .md.
"""

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS_ROOT = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(TESTS_ROOT)
sys.path.insert(0, TESTS_ROOT)

UNAVAILABLE = {
    "45780942": "only digital-shelf flow data is saved, no action-list snapshot",
    "45794304": "no snapshot saved",
}
METRICS = ("cards", "touches", "taps", "est_seconds", "blocked_steps", "cart_trips", "bay_switches", "shelf_changes", "lateral", "cart_peak")


def snapshot_ids():
    ids = set()
    for folder in (REPO_ROOT, os.path.join(TESTS_ROOT, "test-reports")):
        for path in glob.glob(os.path.join(folder, "raw_backend_actions_task_*.json")):
            match = re.search(r"task_(\d+)\.json$", path)
            if match:
                ids.add(match.group(1))
    return sorted(ids, key=int)


def one(task_id):
    from core import reset_compare, reset_optimizer

    raw = reset_optimizer.load_snapshot(task_id)
    started = time.time()
    if not raw:
        return {"task_id": task_id, "status": "empty", "rows": 0}
    optimized, comparison = reset_compare.compare_raw(raw)
    totals = comparison["totals"]
    return {
        "task_id": task_id,
        "status": "ok",
        "rows": len(raw),
        "seconds_to_optimize": round(time.time() - started, 3),
        "fallback": optimized["fallback_triggered"],
        "fallback_reasons": optimized["fallback_reasons"],
        "collapsed": len(optimized["collapsed_rows"]),
        "held": len(optimized["held_rows"]),
        "frozen_bays": optimized["frozen_bays"],
        "winner": comparison["winner"],
        "backend": {m: totals["backend"][m] for m in METRICS},
        "ai": {m: totals["ai"][m] for m in METRICS},
        "bays_ai_better": comparison["bays_ai_better"],
        "bays_backend_better": comparison["bays_backend_better"],
        "bays_tie": comparison["bays_tie"],
        "reason_counts": comparison["reason_counts"],
        "parity_ok": optimized["validation"]["ok"],
    }


def _fmt_s(seconds):
    return f"{seconds / 60:.1f} min"


def markdown(results):
    lines = [
        "# AI minimum-effort vs backend (latest phone) order",
        "",
        "Offline snapshots, no shelf scans. Times are ESTIMATES from core/reset_effort_model.py, not measured.",
        "",
        "| Task | Rows | Steps B→AI | Touches B→AI | Taps B→AI | Est. time B→AI | Blocked B→AI | Cart trips B→AI | Winner | Bays AI / backend / tie | Fallback |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        if r["status"] != "ok":
            lines.append(f"| {r['task_id']} | {r.get('rows', 0)} | {r['status']}: {r.get('message', '')} | | | | | | | | |")
            continue
        b, a = r["backend"], r["ai"]
        lines.append(
            f"| {r['task_id']} | {r['rows']} | {b['cards']}→{a['cards']} | {b['touches']}→{a['touches']} | {b['taps']}→{a['taps']} | "
            f"{_fmt_s(b['est_seconds'])}→{_fmt_s(a['est_seconds'])} | {b['blocked_steps']}→{a['blocked_steps']} | "
            f"{b['cart_trips']}→{a['cart_trips']} | {r['winner']} | {len(r['bays_ai_better'])} / {len(r['bays_backend_better'])} / {len(r['bays_tie'])} | "
            f"{'yes' if r['fallback'] else 'no'} |"
        )
    ok = [r for r in results if r["status"] == "ok"]
    if ok:
        tb = {m: sum(r["backend"][m] for r in ok) for m in ("cards", "touches", "taps", "est_seconds", "blocked_steps", "cart_trips")}
        ta = {m: sum(r["ai"][m] for r in ok) for m in tb}
        lines += [
            f"| **All {len(ok)}** | | {tb['cards']}→{ta['cards']} | {tb['touches']}→{ta['touches']} | {tb['taps']}→{ta['taps']} | "
            f"{_fmt_s(tb['est_seconds'])}→{_fmt_s(ta['est_seconds'])} | {tb['blocked_steps']}→{ta['blocked_steps']} | "
            f"{tb['cart_trips']}→{ta['cart_trips']} | | | |",
        ]
    lines += ["", "Unavailable snapshots:"] + [f"- {task}: {why}" for task, why in UNAVAILABLE.items()]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if args.task:
        print(json.dumps(one(args.task)))
        return
    results = []
    ids = snapshot_ids()
    for number, task_id in enumerate(ids, start=1):
        started = time.time()
        try:
            proc = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--task", task_id],
                capture_output=True, text=True, timeout=args.timeout, cwd=TESTS_ROOT,
            )
            if proc.returncode != 0:
                result = {"task_id": task_id, "status": "error", "message": (proc.stderr.strip().splitlines() or ["?"])[-1]}
            else:
                result = json.loads(proc.stdout.strip().splitlines()[-1])
        except subprocess.TimeoutExpired:
            result = {"task_id": task_id, "status": "timeout", "message": f"over {args.timeout}s"}
        results.append(result)
        summary = (
            f"steps {result['backend']['cards']}->{result['ai']['cards']} touches {result['backend']['touches']}->{result['ai']['touches']} "
            f"winner {result['winner']} fallback {result['fallback']}"
            if result["status"] == "ok" else f"{result['status']} {result.get('message', '')}"
        )
        print(f"[{number}/{len(ids)}] task {task_id}: {summary} ({time.time() - started:.1f}s)", flush=True)
    out_dir = os.path.join(TESTS_ROOT, "test-reports")
    with open(os.path.join(out_dir, "reset_sequence_benchmark.json"), "w") as handle:
        json.dump({"results": results, "unavailable": UNAVAILABLE}, handle, indent=2)
    with open(os.path.join(out_dir, "reset_sequence_benchmark.md"), "w") as handle:
        handle.write(markdown(results))
    print("wrote test-reports/reset_sequence_benchmark.json and .md")


if __name__ == "__main__":
    main()
