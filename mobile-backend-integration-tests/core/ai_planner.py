"""AI planner: builds the set-bay plan from the raw action list, under the same rules as the backend planner.

The backend planner (rebotics-management-django, apps/tasks/services/execution_plan/planner.py, served as
action-list version 2) and this planner read the same actions and follow the same workflow: bay by bay in
route order, and inside each bay set aside, fix in bay, add facings, pick from, add to shelf, restock. They use
the same classification, the same blocking rules, the same groups (single, slide, cycle, swap, fetch trip),
rings of at most 4 moves with one product held in the hand, and a product only goes to a place that is empty.

What this planner decides by searching, instead of a fixed sort:
- the walking direction along the aisle, left to right or right to left,
- the order of the groups inside each phase of a bay: Z, S/C, column and U patterns from every corner, the nearest
  next place, and the backend's own order, then fine-tuned one step at a time,
- which product of a ring is held,
- the order of a fetch trip.

Every decision is judged on counted walking (bays walked, shelf levels changed, positions walked along a shelf),
never on estimated seconds. An order is only taken when it is no longer than the backend's order on any of these
counts, and the backend's order is always one of the candidates, so the AI can match the backend but not do worse.

The plan comes out as action-list rows in the version 2 format, so the phone and the comparison read both
plans the same way.
"""

import copy
import time
from collections import defaultdict
from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import reset_effort_model as effort

Slot = Tuple[int, int, int]  # (bay number, shelf, position)
Walk = Tuple[int, int, int]  # (bays walked, shelf levels changed, positions walked along a shelf)

MAX_CYCLE_LENGTH = 4
ORDER_BUDGET_S = 2.0  # time for the walking search of one plan

_MOVE_ACTIONS = {"ACTION_MOVE", "ACTION_EXTRA_FACING"}
_RESTOCK_ACTIONS = {"ACTION_ADD", "ACTION_LOW_STOCK"}
_FACINGS_ACTIONS = {"ACTION_INCREASE_FACING", "ACTION_INCREASE_FACINGS"}
_ERROR_ACTIONS = {"no_current_or_expected_bay", "no_current_or_expected_shelf", "no_current_or_expected_position"}
_SKIPPED_ACTIONS = {"ACTION_REMOVE", "ACTION_IDENTIFY", "ACTION_IDENTIFIED", "ACTION_UNIDENTIFIED"}

LOCAL, OUTBOUND, INBOUND, ARRIVING = "local", "outbound", "inbound", "arriving"
RESTOCK, FACINGS, BLOCKED = "restock", "facings", "blocked"
CART, HAND = "CART", "HOLD"

# The half and the action each step type writes on its row (backend plan §3.4).
STEP_HALF = {
    "MOVE": ("expected", "fix_position_fix_in_bay"),
    "MERGE": ("expected", "fix_position_fix_in_bay"),
    "HOLD": ("current", "set_aside"),
    "PLACE": ("expected", "place_on_shelf_add_to_bay"),
    "SET_ASIDE": ("current", "set_aside"),
    "PICK": ("expected", "fix_position_move_to_bay"),
    "RESTOCK": ("expected", "place_on_shelf_restock"),
    "FACINGS": ("expected", "increase_facings"),
}
PHASES = ("set_aside", "fix_in_bay", "increase_facings", "pick_from", "add_to_shelf", "restock")

DIRECTION_TEXT = {
    "forward": "left to right (Bay {first} first)",
    "reverse": "right to left (Bay {first} first)",
}


# ---------------------------------------------------------------- reading the raw rows

def _num(value: Any) -> Optional[int]:
    number = effort._num(value)
    return None if number < 0 else number


def _bay_of(half: Optional[Dict[str, Any]]) -> Optional[int]:
    info = (half or {}).get("section_info") or {}
    if not info or not info.get("id"):
        return None
    return _num(info.get("name") if info.get("name") not in (None, "") else info.get("original_name"))


def _slot_of(half: Optional[Dict[str, Any]]) -> Optional[Slot]:
    if not half:
        return None
    bay, shelf, position = _bay_of(half), _num(half.get("shelf")), _num(half.get("position"))
    if bay is None or shelf is None or position is None:
        return None
    return bay, shelf, position


@dataclass
class Report:
    id: int
    action: str
    product: str
    rows: List[Dict[str, Any]]
    span: Tuple[Slot, ...]
    expected: Optional[Slot]
    current_bays: Tuple[int, ...]
    expected_bay: Optional[int]
    legacy: set = field(default_factory=set)
    missing_current: bool = False
    missing_current_bay: bool = False

    @property
    def current_bay(self) -> Optional[int]:
        return self.current_bays[0] if self.current_bays else None


def reports_from_rows(rows: Sequence[Dict[str, Any]]) -> Tuple[List[Report], List[Dict[str, Any]]]:
    """One report per action id, the way the backend builds its planner input; skipped rows come back apart."""
    grouped: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    skipped: List[Dict[str, Any]] = []
    for row in rows:
        action = str(row.get("action") or "")
        if action in _SKIPPED_ACTIONS or row.get("id") is None:
            skipped.append(row)
            continue
        grouped[row["id"]].append(row)
    reports = []
    for report_id in sorted(grouped):
        items = grouped[report_id]
        currents = [_slot_of(item.get("current_position")) for item in items]
        legacy = set()
        for item in items:
            for half in ("current_position", "expected_position"):
                action = ((item.get(half) or {}).get("action"))
                if action:
                    legacy.add(str(action))
        first = items[0]
        reports.append(Report(
            id=report_id,
            action=str(first.get("action") or ""),
            product=str(first.get("product_id") or first.get("upc") or report_id),
            rows=items,
            span=tuple(sorted({slot for slot in currents if slot})),
            expected=_slot_of(first.get("expected_position")),
            current_bays=tuple(sorted({bay for bay in (_bay_of(i.get("current_position")) for i in items) if bay is not None})),
            expected_bay=_bay_of(first.get("expected_position")),
            legacy=legacy,
            missing_current=any(slot is None for slot in currents),
            missing_current_bay=any(_bay_of(item.get("current_position")) is None for item in items),
        ))
    return reports, skipped


# ---------------------------------------------------------------- the plan

@dataclass
class Step:
    report: Report
    type: str
    src: Tuple[Any, ...] = ()
    dst: Any = None
    reason: Optional[str] = None
    why: str = ""
    source_ids: Tuple[Any, ...] = ()


@dataclass
class Unit:
    kind: str           # single, slide, cycle, swap, fetch_trip, transfer
    subhead: str
    bay: int
    steps: List[Step]
    direction: Optional[str] = None
    why: str = ""
    choice: str = ""
    saving: Optional[Tuple[Walk, Walk]] = None


def _key(slots: Sequence[Slot], report_id: Any) -> Tuple:
    return min(s[1] for s in slots), min(s[2] for s in slots), report_id


def _sign(src: Sequence[Slot], target: Slot) -> int:
    positions = [slot[2] for slot in src]
    if target[2] > max(positions):
        return 1
    if target[2] < min(positions):
        return -1
    return 0


def _displacement(src: Sequence[Slot], target: Slot) -> int:
    return min(abs(s[1] - target[1]) * 1000 + abs(s[2] - target[2]) for s in src)


def _points(unit: Unit) -> List[Slot]:
    """Where the associate stands, in order, to work this group. A fetch trip collects first, then places."""
    if unit.kind == "fetch_trip":
        return [min(s.src) for s in unit.steps if s.src] + [s.dst for s in unit.steps if isinstance(s.dst, tuple)]
    out: List[Slot] = []
    for step in unit.steps:
        sources = [slot for slot in step.src if isinstance(slot, tuple)]
        if sources:
            out.append(min(sources))
        if isinstance(step.dst, tuple):
            out.append(step.dst)
    return out


WALK_NAMES = ("bays walked", "shelf changes", "positions walked")


def _vec(points: Sequence[Slot], start: Optional[Slot]) -> Tuple[Walk, Optional[Slot]]:
    bays = shelves = lateral = 0
    here = start
    for point in points:
        b, s, l = effort.leg(here, point)
        bays, shelves, lateral = bays + b, shelves + s, lateral + l
        here = point
    return (bays, shelves, lateral), here


def _units_vec(units: Sequence[Unit], start: Optional[Slot]) -> Tuple[Walk, Optional[Slot]]:
    total, here = (0, 0, 0), start
    for unit in units:
        walk, here = _vec(_points(unit), here)
        total = (total[0] + walk[0], total[1] + walk[1], total[2] + walk[2])
    return total, here


def no_worse(a: Sequence[float], b: Sequence[float]) -> bool:
    return all(x <= y for x, y in zip(a, b))


def better(a: Sequence[float], b: Sequence[float]) -> bool:
    return no_worse(a, b) and tuple(a) != tuple(b)


def gain(vec: Sequence[float], base: Sequence[float]) -> float:
    """The share cut from each count, added up: every count weighs the same, no time constants."""
    return sum((b - v) / b for v, b in zip(vec, base) if b > 0)


def walk_change(before: Walk, after: Walk) -> str:
    return ", ".join(f"{name} {b} → {a}" for name, b, a in zip(WALK_NAMES, before, after) if a != b)


def _walk_score(steps: Sequence[Step], start: Slot) -> Tuple[int, int]:
    """The backend's ring score: shelf changes, then slots walked, over the step locations."""
    locations = [start]
    for step in steps:
        sources = [slot for slot in step.src if isinstance(slot, tuple)]
        locations += [min(sources)] if sources else []
        locations += [step.dst] if isinstance(step.dst, tuple) else []
    pairs = list(zip(locations, locations[1:]))
    return sum(a[1] != b[1] for a, b in pairs), sum(abs(a[2] - b[2]) for a, b in pairs)


# Shelf 1 is the bottom shelf, so "top" means the highest shelf number.
SHAPES = {
    "rows_z": "Z pattern (along every shelf the same way)",
    "rows_s": "S/C pattern (along one shelf, back along the next)",
    "cols_z": "column pattern (every column the same way)",
    "cols_s": "U pattern (down one column, up the next)",
}
CORNERS = {(True, True): "top left", (True, False): "top right", (False, True): "bottom left", (False, False): "bottom right"}
PATTERNS = [(shape, top, left) for shape in SHAPES for (top, left) in CORNERS]


def _arrange(items: list, point_of, shape: str, top_first: bool, left_first: bool) -> list:
    rows = shape.startswith("rows")
    major = (lambda p: p[1]) if rows else (lambda p: p[2])
    minor = (lambda p: p[2]) if rows else (lambda p: p[1])
    major_desc = top_first if rows else not left_first
    minor_desc = (not left_first) if rows else top_first
    points = [point_of(x) for x in items]
    lines = sorted({major(p) for p in points}, reverse=major_desc)
    out: list = []
    for n, line in enumerate(lines):
        flip = shape.endswith("_s") and n % 2 == 1
        row = sorted((i for i, p in enumerate(points) if major(p) == line), key=lambda i: minor(points[i]), reverse=minor_desc != flip)
        out += [items[i] for i in row]
    return out


def pattern_name(shape: str, top: bool, left: bool) -> str:
    return f"{shape}:{CORNERS[(top, left)].replace(' ', '_')}"


def _search(base_order: list, cost, candidates: Dict[str, list], deadline: float) -> Tuple[list, str, Walk, Walk]:
    """The order that cuts the most without adding to any count, against the backend's order; then fine-tuned."""
    base = cost(base_order)
    best_name, best, best_vec, best_gain = "backend", list(base_order), base, 0.0
    for name, order in candidates.items():
        vec = cost(order)
        if better(vec, base) and gain(vec, base) > best_gain + 1e-12:
            best_name, best, best_vec, best_gain = name, order, vec, gain(vec, base)
    refined = False
    for _ in range(4):
        moved = False
        for i in range(len(best)):
            if time.time() > deadline:
                break
            item, rest = best[i], best[:i] + best[i + 1:]
            for j in range(len(best)):
                if j == i:
                    continue
                candidate = rest[:j] + [item] + rest[j:]
                vec = cost(candidate)
                if better(vec, best_vec):
                    best, best_vec, moved, refined = candidate, vec, True, True
                    break
        if not moved:
            break
    if refined:
        best_name = f"{best_name}+refined"
    return best, best_name, base, best_vec


class _Planner:
    def __init__(self, reports: List[Report], direction: str, deadline: float,
                 keep: frozenset = frozenset(), search: bool = True) -> None:
        self.reports = reports
        self.direction = direction
        self.deadline = deadline
        self.keep = keep
        self.search = search
        bays = sorted({b for r in reports for b in (*r.current_bays, r.expected_bay) if b is not None})
        self.route = bays if direction == "forward" else list(reversed(bays))
        self.index = {bay: i for i, bay in enumerate(self.route)}
        self.product = {r.id: r.product for r in reports}
        self.occupants: Dict[Slot, set] = defaultdict(set)
        for r in reports:
            for slot in r.span:
                self.occupants[slot].add(r.id)
        self.freed: set = set()
        self.work: Dict[int, Dict[str, list]] = defaultdict(lambda: defaultdict(list))
        self.classes: Dict[Any, str] = {}
        self.choices: List[Dict[str, Any]] = []

    # ---- classification: the backend's rules (§8.2), with the route in the chosen direction

    def classify(self, r: Report) -> Tuple[str, Optional[str]]:
        if r.legacy & _ERROR_ACTIONS:
            return BLOCKED, "unknown_bay"
        if r.action in _MOVE_ACTIONS and r.missing_current_bay:
            return BLOCKED, "unknown_bay"
        if (r.action in _MOVE_ACTIONS | _RESTOCK_ACTIONS | _FACINGS_ACTIONS) and r.expected_bay is None:
            return BLOCKED, "unknown_bay"
        if len(r.current_bays) > 1:
            return BLOCKED, "split_bays"
        if r.action in _RESTOCK_ACTIONS and r.expected:
            return RESTOCK, None
        if r.action in _FACINGS_ACTIONS and r.expected:
            return FACINGS, None
        if r.action in _MOVE_ACTIONS:
            if r.expected is None or r.missing_current:
                return BLOCKED, "missing_slot"
            here, there = self.index[r.current_bay], self.index[r.expected_bay]
            if here < there:
                return OUTBOUND, None
            if here > there:
                return INBOUND, None
            return LOCAL, None
        return BLOCKED, "unsupported_action"

    def run(self) -> List[Unit]:
        for r in self.reports:
            kind, reason = self.classify(r)
            self.classes[r.id] = kind
            if kind == BLOCKED:
                self.work[r.current_bay or r.expected_bay or 0][BLOCKED].append((r, reason))
            elif kind in (RESTOCK, FACINGS):
                self.work[r.expected_bay][kind].append(r)
            elif kind == OUTBOUND:
                self.work[r.current_bay][OUTBOUND].append(r)
                self.work[r.expected_bay][ARRIVING].append(r)
            elif kind == INBOUND:
                self.work[r.expected_bay][INBOUND].append(r)
            else:
                self.work[r.current_bay][LOCAL].append(r)
            if kind in (OUTBOUND, INBOUND):
                self.freed.add(r.id)
        units: List[Unit] = []
        here: Optional[Slot] = None
        for bay in self.route:
            work = self.work.get(bay)
            if not work:
                continue
            for phase, build in (
                ("set_aside", lambda: self.set_aside(bay, work[OUTBOUND])),
                ("fix_in_bay", lambda: self.fix_in_bay(bay, work[LOCAL], work[BLOCKED])),
                ("increase_facings", lambda: self.singles(bay, work[FACINGS], "FACINGS", "increase_facings")),
                ("pick_from", lambda: self.pick_from(bay, work[INBOUND])),
                ("add_to_shelf", lambda: self.add_to_shelf(bay, work[ARRIVING])),
                ("restock", lambda: self.singles(bay, work[RESTOCK], "RESTOCK", "restock")),
            ):
                built = build()
                if not built:
                    continue
                ordered, name = self.order(built, here, phase, bay)
                units += ordered
                here = _units_vec(ordered, here)[1]
        return units

    # ---- the phases

    def set_aside(self, bay: int, outbound: List[Report]) -> List[Unit]:
        return [
            Unit("single", "set_aside", bay, [Step(r, "SET_ASIDE", r.span, CART)])
            for r in sorted(outbound, key=lambda r: _key(r.span, r.id))
        ]

    def singles(self, bay: int, reports: List[Report], step_type: str, subhead: str) -> List[Unit]:
        return [
            Unit("single", subhead, bay, [Step(r, step_type, (), r.expected)])
            for r in sorted(reports, key=lambda r: (*r.expected[1:], r.id))
        ]

    def add_to_shelf(self, bay: int, arriving: List[Report]) -> List[Unit]:
        return [
            Unit("single", "add_to_shelf", bay, [Step(r, "PLACE", (CART,), r.expected)])
            for r in sorted(arriving, key=lambda r: (*r.expected[1:], r.id))
        ]

    def pick_from(self, bay: int, inbound: List[Report]) -> List[Unit]:
        if not inbound:
            return []
        keyed = sorted(inbound, key=lambda r: (self.index[r.current_bay], *_key(r.span, r.id)))
        return [Unit("fetch_trip", "pick_from", bay, [Step(r, "PICK", r.span, r.expected) for r in keyed])]

    def searching(self, bay: int) -> bool:
        return self.search and bay not in self.keep

    def fix_in_bay(self, bay: int, local: List[Report], blocked: list) -> List[Unit]:
        blocked = list(blocked)
        noops: List[Report] = []
        movers: Dict[Any, Dict[str, Any]] = {}
        for r in local:
            rows_in_place = [row for row in r.rows if _slot_of(row.get("current_position")) == r.expected]
            if r.span and all(slot == r.expected for slot in r.span):
                noops.append(r)
                continue
            src = tuple(slot for slot in r.span if slot != r.expected)
            movers[r.id] = {"r": r, "type": "MERGE" if rows_in_place else "MOVE", "src": src, "anchor": None}

        def block(ids, reason):
            for report_id in sorted(ids):
                blocked.append((movers.pop(report_id)["r"], reason))

        by_source: Dict[Slot, set] = defaultdict(set)
        for m in movers.values():
            for slot in m["src"]:
                by_source[slot].add(m["r"].id)
        for slot in sorted(by_source):
            ids = {i for i in by_source[slot] if i in movers}
            if len(ids) > 1 and len({self.product[i] for i in ids}) > 1:
                block(ids, "duplicate_source")
        by_target: Dict[Slot, list] = defaultdict(list)
        for m in movers.values():
            by_target[m["r"].expected].append(m)
        for target in sorted(by_target):
            candidates = sorted(by_target[target], key=lambda m: (_displacement(m["src"], target), m["r"].id))
            if len(candidates) == 1:
                continue
            winner = candidates[0]
            losers = {m["r"].id for m in candidates if m["r"].product != winner["r"].product}
            block(losers, "duplicate_target")
            for duplicate in candidates[1:]:
                if duplicate["r"].id not in losers:
                    duplicate["type"], duplicate["anchor"] = "MERGE", winner["r"].id

        edges: Dict[Any, Any] = {}
        complex_ids = set()
        for m in movers.values():
            holders = self.occupants[m["r"].expected] - {m["r"].id} - self.freed
            moving = sorted(h for h in holders if h in movers and self.product[h] != m["r"].product)
            if len({self.product[h] for h in moving}) > 1:
                complex_ids.add(m["r"].id)
            elif moving:
                edges[m["r"].id] = moving[0]
        # The backend's order (§8.8): in-place products and groups together, by their lowest shelf and position.
        entries: List[Tuple[Tuple, Any]] = [(_key(r.span, r.id), r) for r in noops]
        for component in _components(movers, edges):
            if complex_ids & component:
                block(component, "complex_component")
                continue
            members = {i: movers[i] for i in sorted(component)}
            slots = [slot for m in members.values() for slot in (*m["src"], m["r"].expected)]
            entries.append((_key(slots, min(members)), members))
        units: List[Unit] = []
        walk_from: Slot = (bay, 1, 1)
        for _, item in sorted(entries, key=lambda entry: entry[0]):
            if isinstance(item, Report):
                units.append(Unit("single", "fix_in_bay", bay, [Step(item, "NOOP")], why="Already in its place."))
                continue
            unit = self.component_unit(bay, item, edges, walk_from, block)
            if unit:
                units.append(unit)
                targets = [s.dst for s in unit.steps if isinstance(s.dst, tuple)]
                walk_from = targets[-1] if targets else walk_from
        for r, reason in sorted(blocked, key=lambda entry: entry[0].id):
            units.append(Unit("single", "fix_in_bay", bay, [Step(r, "BLOCKED", reason=reason)]))
        return units

    def component_unit(self, bay, members, edges, walk_from, block) -> Optional[Unit]:
        cycle = _cycle(members, edges)
        if not cycle:
            order = _topological(members, edges)
            steps = [self.mover_step(members[i]) for i in order]
            return _typed(bay, steps, len(members), is_swap=False)
        if len(cycle) > MAX_CYCLE_LENGTH:
            block(members, "cycle_too_long")
            return None
        candidates = [i for i in cycle if members[i]["r"].action == "ACTION_MOVE"]
        if not candidates:
            block(members, "no_move_pivot")
            return None
        pivot = _wrapping_pivot(cycle, members, candidates)
        if pivot is None:
            pivot = min((*_walk_score(self.cycle_steps(i, members, edges), walk_from), i) for i in candidates)[2]
        why = ""
        if self.searching(bay) and len(candidates) > 1:
            ring = lambda i: _units_vec([Unit("cycle", "fix_in_bay", bay, self.cycle_steps(i, members, edges))], walk_from)[0]
            base = ring(pivot)
            options = [(gain(ring(i), base), i) for i in candidates if i != pivot and better(ring(i), base)]
            if options:
                chosen = max(options, key=lambda option: (option[0], -option[1]))[1]
                self.choices.append({"kind": "pivot", "bay": bay, "rule": pivot, "chosen": chosen,
                                     "change": walk_change(base, ring(chosen))})
                why = (f"Holds {self.name(members[chosen]['r'])} instead of {self.name(members[pivot]['r'])} (the backend's "
                       f"choice): the ring then walks less without adding anything ({walk_change(base, ring(chosen))}).")
                pivot = chosen
        steps = self.cycle_steps(pivot, members, edges)
        unit = _typed(bay, steps, len(members), is_swap=len(cycle) == 2 and len(members) == 2)
        unit.why = why
        return unit

    @staticmethod
    def name(r: Report) -> str:
        row = r.rows[0]
        return str(row.get("product_title") or row.get("upc") or r.id)

    @staticmethod
    def mover_step(m) -> Step:
        r = m["r"]
        return Step(r, m["type"], m["src"], r.expected)

    def cycle_steps(self, pivot, members, edges) -> List[Step]:
        held = members[pivot]
        rest = {i: m for i, m in members.items() if i != pivot}
        steps = [Step(held["r"], "HOLD", held["src"], HAND)]
        steps += [self.mover_step(rest[i]) for i in _topological(rest, edges)]
        steps.append(Step(held["r"], "PLACE", (HAND,), held["r"].expected))
        return steps

    # ---- the order inside a phase: the walking decision

    def order(self, units: List[Unit], here: Optional[Slot], phase: str, bay: int) -> Tuple[List[Unit], str]:
        if not self.searching(bay):
            for unit in units:
                unit.choice = "backend_kept" if self.search else "backend"
            return list(units), units[0].choice if units else "backend"
        if phase == "pick_from":
            trip = units[0]
            trip.steps, trip.choice, base, vec = _best_trip(trip.steps, here, self.index, self.deadline)
            trip.saving = (base, vec)
            return [trip], trip.choice
        movable = [u for u in units if u.steps[0].type not in ("NOOP", "BLOCKED")]
        fixed = [u for u in units if u not in movable]
        ordered, name, base, vec = _best_order(movable, here, self.deadline)
        for unit in units:
            unit.choice, unit.saving = name, (base, vec)
        if name == "backend":
            return list(units), name
        return ordered + fixed, name


def _components(movers, edges) -> List[set]:
    parent = {i: i for i in movers}

    def find(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    links = list(edges.items()) + [(i, m["anchor"]) for i, m in movers.items() if m["anchor"] in movers]
    for left, right in links:
        if left in parent and right in parent:
            parent[find(left)] = find(right)
    out: Dict[Any, set] = defaultdict(set)
    for i in movers:
        out[find(i)].add(i)
    return sorted(out.values(), key=lambda c: min(c))


def _cycle(members, edges) -> List[Any]:
    for start in sorted(members):
        path, node = [], start
        while node in members and node not in path:
            path.append(node)
            node = edges.get(node)
        if node in path:
            return path[path.index(node):]
    return []


def _topological(members, edges) -> List[Any]:
    def key(i):
        m = members[i]
        anchor = members.get(m["anchor"])
        own = _key(list(m["src"]), i)
        return (*_key(list(anchor["src"]), anchor["r"].id), 1, i) if anchor else (*own, 0, i)

    sorter = TopologicalSorter({i: {edges[i]} if edges.get(i) in members else set() for i in members})
    sorter.prepare()
    order: List[Any] = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready(), key=key)
        order += ready
        sorter.done(*ready)
    return order


def _wrapping_pivot(cycle, members, candidates):
    shelves = {slot[1] for i in cycle for slot in (*members[i]["src"], members[i]["r"].expected)}
    if len(cycle) < 3 or len(shelves) != 1:
        return None
    signs = {i: _sign(members[i]["src"], members[i]["r"].expected) for i in cycle}
    for i in cycle:
        others = {signs[o] for o in cycle if o != i}
        if len(others) == 1 and 0 not in others and signs[i] == -next(iter(others)) and i in candidates:
            return i
    return None


def _typed(bay: int, steps: List[Step], movers: int, *, is_swap: bool) -> Unit:
    if movers == 1:
        return Unit("single", "fix_in_bay", bay, steps)
    if is_swap:
        return Unit("swap", "fix_in_bay", bay, steps)
    moving = [s for s in steps if s.type == "MOVE"] or [s for s in steps if s.type == "MERGE"]
    signs = {_sign(s.src, s.dst) for s in moving} - {0}
    shelves = {slot[1] for s in steps for slot in (*s.src, s.dst) if isinstance(slot, tuple)}
    if len(shelves) == 1 and len(signs) == 1:
        if any(s.type == "HOLD" for s in steps):
            return Unit("cycle", "fix_in_bay", bay, steps)
        return Unit("slide", "fix_in_bay", bay, steps, direction="right" if next(iter(signs)) > 0 else "left")
    return Unit("cycle", "fix_in_bay", bay, steps)


# ---------------------------------------------------------------- walking search

def _first(unit: Unit) -> Slot:
    points = _points(unit)
    return points[0] if points else (0, 0, 0)


def _nearest(units: List[Unit], here: Optional[Slot]) -> List[Unit]:
    """Always the nearest next group: fewest bays, then shelf changes, then positions (an order, not a weighting)."""
    left, out = list(units), []
    while left:
        best = min(left, key=lambda u: (_vec(_points(u), here)[0], left.index(u)))
        out.append(best)
        left.remove(best)
        here = _vec(_points(best), here)[1]
    return out


def _best_order(units: List[Unit], here: Optional[Slot], deadline: float) -> Tuple[List[Unit], str, Walk, Walk]:
    cost = lambda order: _units_vec(order, here)[0]
    if len(units) < 2:
        return list(units), "backend", cost(units), cost(units)
    candidates = {"nearest": _nearest(units, here)}
    for shape, top, left in PATTERNS:
        candidates[pattern_name(shape, top, left)] = _arrange(units, _first, shape, top, left)
    return _search(list(units), cost, candidates, deadline)


def _best_trip(steps: List[Step], here: Optional[Slot], index: Dict[int, int],
               deadline: float) -> Tuple[List[Step], str, Walk, Walk]:
    """A fetch trip collects bay by bay in route order, then places in the same order."""
    cost = lambda order: _vec([min(s.src) for s in order] + [s.dst for s in order], here)[0]
    if len(steps) < 2:
        return list(steps), "backend", cost(steps), cost(steps)
    bays = sorted({s.report.current_bay for s in steps}, key=lambda b: index[b])
    candidates = {}
    for shape, top, left in PATTERNS:
        order: List[Step] = []
        for bay in bays:
            order += _arrange([s for s in steps if s.report.current_bay == bay], lambda s: min(s.src), shape, top, left)
        candidates[pattern_name(shape, top, left)] = order
    return _search(list(steps), cost, candidates, deadline)


# ---------------------------------------------------------------- rows in the version 2 format

def _half_state(row: Dict[str, Any]) -> str:
    state = row.get("state")
    return state if state in ("STATE_ACCEPTED", "STATE_REJECTED") else "STATE_IDLE"


def plan_rows(units: List[Unit], explain: Dict[int, str]) -> List[Dict[str, Any]]:
    """One row per (action, step), like the backend's annotate_rows; a swap's hold has no row of its own."""
    out: List[Dict[str, Any]] = []
    for number, unit in enumerate(units, start=1):
        is_card = unit.kind != "single"
        group = {
            "execution_group_id": f"ai-{number}" if is_card else None,
            "sub_type": unit.kind if is_card else None,
            "subhead": unit.subhead,
            "direction": unit.direction,
        }
        steps = list(unit.steps)
        if unit.kind == "swap":
            # The held product's placement row sits where the hold is (annotate.py orders it by the HOLD step).
            hold = next((s for s in steps if s.type == "HOLD"), None)
            place = next((s for s in steps if hold and s.type == "PLACE" and s.report is hold.report), None)
            if hold and place:
                steps.remove(place)
                steps[steps.index(hold)] = place
        for step in steps:
            if unit.kind == "swap" and step.type == "HOLD":
                continue
            row = copy.deepcopy(step.report.rows[0])
            row["ir_action_group"] = dict(group)
            if step.type in STEP_HALF:
                side, action = STEP_HALF[step.type]
                for half_side, key in (("current", "current_position"), ("expected", "expected_position")):
                    half = row.get(key)
                    if half is None:
                        continue
                    active = half_side == side
                    half["action"] = action if active else None
                    half["state"] = _half_state(row) if active else None
            elif step.type == "NOOP":
                for key in ("current_position", "expected_position"):
                    if row.get(key) is not None:
                        row[key]["action"] = None
                        row[key]["state"] = None
            row["ai_step"] = {"type": step.type, "unit": number, "why": explain.get(id(step), ""), "choice": unit.choice}
            if step.reason:
                row["ai_step"]["blocked_reason"] = step.reason
            out.append(row)
    return out


def choice_text(choice: str, trip: bool = False) -> str:
    name = choice.replace("+refined", "")
    if name == "backend_kept":
        return "The backend's order is kept in this bay: every other order tried made this bay longer on at least one count."
    if name == "backend":
        return "The backend's order is kept for this phase: no order tried was shorter without being longer on another count."
    if name == "nearest":
        text = "Ordered by always going to the nearest next place."
    else:
        shape, corner = name.split(":")
        text = (f"The trip collects in each bay in a {SHAPES[shape]}, starting at the {corner.replace('_', ' ')}." if trip
                else f"Ordered in a {SHAPES[shape]}, starting at the {corner.replace('_', ' ')}.")
    if "+refined" in choice:
        text += " Then fine-tuned: a step was moved only when that cut walking without adding any."
    return text


def _explain_units(units: List[Unit], planner: "_Planner") -> Dict[int, str]:
    """A short reason for every step, from the rules and the walking decision that put it there."""
    text: Dict[int, str] = {}
    phase_text = {
        "set_aside": "Products leaving this bay for a bay further along the route go into the cart first, so their places are free.",
        "fix_in_bay": "Moves inside this bay, done while you stand at it, before anything arrives from other bays.",
        "increase_facings": "Extra facings go on right after the moves in the bay.",
        "pick_from": "Products that belong here but stand in a bay further along the route are fetched in one trip.",
        "add_to_shelf": "Products carried in the cart from an earlier bay go on once the bay's own moves are done.",
        "restock": "New stock goes on last, after every move in the bay, so nothing has to be shifted twice.",
    }
    for unit in units:
        base = choice_text(unit.choice, unit.kind == "fetch_trip")
        if unit.saving and unit.saving[0] != unit.saving[1]:
            base += f" Against the backend's order for this phase: {walk_change(*unit.saving)}, nothing else longer."
        group_text = {
            "slide": "A slide: each product moves one place along the shelf, in order, so every place is empty when the next product arrives.",
            "cycle": "A chain or ring of moves: each product goes after the product in its place has left.",
            "swap": "A swap: one product is held in the hand while the other moves into its place.",
        }.get(unit.kind, "")
        for step in unit.steps:
            parts = [phase_text.get(unit.subhead, "")]
            if step.type == "HOLD":
                parts = ["Held in the hand, not the cart, so the ring of moves can go round. Only one product is held at a time."]
            elif step.type == "PLACE" and step.src == (HAND,):
                parts = ["Put down the held product: the moves before it emptied this place."]
            elif step.type == "NOOP":
                parts = ["Already in its place: nothing to do."]
            elif step.type == "BLOCKED":
                parts = [f"The backend rules block this action ({str(step.reason).replace('_', ' ')}), in both plans."]
            if group_text and step.type not in ("NOOP", "BLOCKED"):
                parts.append(group_text)
            if unit.why:
                parts.append(unit.why)
            if base:
                parts.append(base)
            text[id(step)] = " ".join(p for p in parts if p)
    return text


def build(reports: List[Report], direction: str, keep: frozenset = frozenset(), search: bool = True,
          budget_s: float = ORDER_BUDGET_S) -> Dict[str, Any]:
    """One plan walking the aisle in `direction`; bays in `keep` keep the backend's order and ring choices."""
    planner = _Planner(reports, direction, time.time() + budget_s, keep=keep, search=search)
    units = planner.run()
    return {
        "direction": direction,
        "route": planner.route,
        "units": units,
        "rows": plan_rows(units, _explain_units(units, planner)),
        "classes": dict(planner.classes),
        "choices": planner.choices,
        "keep": sorted(keep),
    }


def route_text(direction: str, route: Sequence[int]) -> str:
    return DIRECTION_TEXT[direction].format(first=route[0] if route else "?")


def plan(rows: Sequence[Dict[str, Any]], directions: Sequence[str] = ("forward", "reverse"),
         score=None) -> Dict[str, Any]:
    """Plan every direction asked for, score each with `score(rows)` (lower is better), keep the best."""
    reports, skipped = reports_from_rows(rows)
    results = []
    for direction in directions:
        result = build(reports, direction)
        result["score"] = score(result["rows"]) if score else _units_vec(result["units"], None)[0]
        results.append(result)
    best = min(results, key=lambda r: (r["score"], r["direction"] != "forward"))
    return {
        "rows": best["rows"],
        "direction": best["direction"],
        "route": best["route"],
        "route_text": DIRECTION_TEXT[best["direction"]].format(first=best["route"][0] if best["route"] else "?"),
        "alternatives": [{"direction": r["direction"], "score": r["score"], "route": r["route"]} for r in results],
        "classes": best["classes"],
        "choices": best["choices"],
        "skipped": [{"id": row.get("id"), "action": row.get("action"), "state": row.get("state")} for row in skipped],
        "report_count": len(reports),
        "group_count": len(best["units"]),
    }
