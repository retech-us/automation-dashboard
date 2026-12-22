"""Effort model for comparing two shelf-reset step orders.

Every number in this file is a tunable assumption, kept in one place.

Touches follow the KLM-P model in SHELF_RESET_SEQUENCING_RULES.md, section 6: one touch is one pick
up or one put down. A direct shelf move is 2 touches, a cart round trip (set aside, then put back) is 4.
A held pivot (swap or cycle breaker held in the hand, not the cart) is 1 pick + 1 place = 2.

Seconds are an ESTIMATE. No step durations are measured in the action list or the scans, so
`est_seconds` must never be shown as a measured time. Change the constants below to tune it.
"""

from typing import Any, Dict, Optional, Tuple

TIME_IS_ESTIMATE = True
TIME_NOTE = (
    "Estimated seconds from the per-action constants in core/reset_effort_model.py. "
    "Nothing here is measured; tune the constants to your stores."
)

# Physical touches per facing. A card that moves N facings costs N times this.
TOUCHES: Dict[str, int] = {
    "identify": 0,       # scan only, nothing is picked up
    "remove": 2,         # pick off the shelf, drop in the salvage cart
    "set_aside": 2,      # pick off the shelf, drop in the transit cart
    "put_back": 2,       # pick out of the transit cart, place on the shelf
    "hold_pick": 1,      # lift the swap/cycle pivot into the hand (no cart)
    "hold_place": 1,     # place the held pivot on its shelf place
    "fix_in_bay": 2,     # pick and place inside the same bay
    "move_to_bay": 2,    # pick in another bay and place here
    "restock": 2,        # take from the case, place on the shelf
    "other": 0,
}

# Screen taps per card. Identify also needs one scan.
TAPS_PER_CARD = 1
TAPS_EXTRA: Dict[str, int] = {"identify": 1}

# Seconds (ESTIMATE).
SECONDS: Dict[str, float] = {
    "card": 3.0,              # read the card and confirm it
    "touch": 2.5,             # one pick up or put down
    "cart_search": 4.0,       # find a product again in the transit cart
    "scan": 5.0,              # scan an unidentified product
    "shelf_change": 2.0,      # per shelf level climbed or bent down
    "lateral_position": 0.4,  # per position walked along a shelf
    "bay_switch": 8.0,        # walk one bay along the aisle
    "blocked_step": 20.0,     # stuck at a place another product still holds
}


Point = Tuple[int, int, int]

# Where a step starts and ends, by role. Taking a product off starts and ends at its current place;
# a move goes from the current place to the expected one; a placement happens at the expected place.
_STARTS_AT_SOURCE = {"identify", "remove", "set_aside", "fix_in_bay", "move_to_bay", "backend_shelf_move"}
_ENDS_AT_TARGET = {"fix_in_bay", "move_to_bay", "backend_shelf_move", "add_to_shelf", "restock"}


def _num(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        digits = "".join(ch for ch in str(value if value is not None else "") if ch.isdigit())
        return int(digits) if digits else -1


def point(location: Optional[Dict[str, Any]]) -> Optional[Point]:
    if not location or location.get("bay") in (None, ""):
        return None
    return _num(location.get("bay")), _num(location.get("shelf")), _num(location.get("position"))


def endpoints(role: str, current: Optional[Dict[str, Any]], expected: Optional[Dict[str, Any]]) -> Tuple[Optional[Point], Optional[Point]]:
    here, there = point(current), point(expected)
    start = here if role in _STARTS_AT_SOURCE and here else there or here
    end = there if role in _ENDS_AT_TARGET and there else start
    return start, end


def leg(a: Optional[Point], b: Optional[Point]) -> Tuple[int, int, int]:
    """(bays walked, shelf levels changed, positions walked along a shelf) to go from a to b."""
    if a is None or b is None:
        return 0, 0, 0
    if a[0] != b[0]:
        return abs(a[0] - b[0]), abs(a[1] - b[1]), 0
    return 0, abs(a[1] - b[1]), abs(a[2] - b[2])


def leg_seconds(a: Optional[Point], b: Optional[Point]) -> float:
    bays, shelves, lateral = leg(a, b)
    return bays * SECONDS["bay_switch"] + shelves * SECONDS["shelf_change"] + lateral * SECONDS["lateral_position"]


def constants() -> Dict[str, object]:
    """Everything above, for the API response and the UI legend."""
    return {
        "touches_per_facing": dict(TOUCHES),
        "taps_per_card": TAPS_PER_CARD,
        "taps_extra": dict(TAPS_EXTRA),
        "seconds": dict(SECONDS),
        "time_is_estimate": TIME_IS_ESTIMATE,
        "time_note": TIME_NOTE,
        "source": "core/reset_effort_model.py",
    }
