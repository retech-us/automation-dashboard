"""Present retailer actions in the order the backend returned them and check that order.

Nothing is sorted, merged, converted, or invented. Each backend row becomes one
card, or two adjacent cards (set aside, then add to shelf) when the row carries
both halves. The checks only report: a destination that still holds a product no
earlier step removes, steps that wait on each other, and rows that break a reset
rule.
"""

from typing import Any, Dict, List, Optional, Tuple


SlotKey = Tuple[str, str, str]


def _position(value: Any) -> Optional[Dict[str, Any]]:
    return value if isinstance(value, dict) else None


def _location(position: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not position:
        return None
    section = position.get("section_info") or {}
    bay = section.get("name")
    if bay is None:
        bay = section.get("id")
    return {
        "bay": "" if bay is None else str(bay),
        "shelf": position.get("shelf"),
        "position": position.get("position"),
    }


def _slot_key(location: Optional[Dict[str, Any]]) -> Optional[SlotKey]:
    if not location or location.get("bay") in (None, "") or location.get("shelf") is None or location.get("position") is None:
        return None
    return str(location["bay"]), str(location["shelf"]), str(location["position"])


def _slot_id(location: Optional[Dict[str, Any]]) -> Optional[str]:
    key = _slot_key(location)
    if not key:
        return None
    return f"Bay{key[0]}_S{key[1]}_P{key[2]}"


def _slot_text(location: Optional[Dict[str, Any]]) -> str:
    if not location:
        return "no position"
    return f"Bay {location.get('bay') or '?'}, Shelf {location.get('shelf') if location.get('shelf') is not None else '?'}, Position {location.get('position') if location.get('position') is not None else '?'}"


def _action_name(row: Dict[str, Any]) -> str:
    current = _position(row.get("current_position")) or {}
    expected = _position(row.get("expected_position")) or {}
    return str(expected.get("action") or current.get("action") or row.get("action") or "action")


def _product(row: Dict[str, Any]) -> str:
    product = row.get("product")
    nested = product.get("name") if isinstance(product, dict) else ""
    title = str(row.get("product_title") or row.get("product_name") or nested or "").strip()
    if title:
        return title
    act = str(
        (_position(row.get("current_position")) or {}).get("action")
        or (_position(row.get("expected_position")) or {}).get("action")
        or row.get("action")
        or ""
    ).lower()
    row_id = row.get("id")
    if "identify" in act:
        return f"Unidentified Product (Action #{row_id} - IDENTIFY)" if row_id is not None else "Unidentified Product (IDENTIFY)"
    upc = str(row.get("displayed_upc") or row.get("upc") or "").strip()
    if upc:
        return f"Product (UPC {upc})"
    if row_id is not None:
        return f"Product (Action #{row_id})"
    return ""


ACTION_LABELS = {
    "remove": ("Remove from shelf", "Take this product off the shelf."),
    "identify": ("Identify product", "Scan the product at this position to confirm what it is."),
    "place_on_shelf_restock": ("Restock", "Bring this product from the backroom and place it at the expected position."),
    "place_on_shelf_add_to_bay": ("Add to bay", "Place this product at its expected position in this bay."),
    "fix_position_fix_in_bay": ("Fix position in bay", "Move this product to its expected position inside the same bay."),
    "fix_position_move_to_bay": ("Move to another bay", "Take this product to its expected position in a different bay."),
}

def _slot_words(location: Optional[Dict[str, Any]]) -> str:
    key = _slot_key(location)
    if not key:
        return "no position"
    return f"Bay {key[0]}, Shelf {key[1]}, Position {key[2]}"


def _movement(action: str, current: Optional[Dict[str, Any]], expected: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """State the two backend positions. Swap or slide appears only when the backend names it."""
    source, target = _slot_key(current), _slot_key(expected)
    backend_kind = next((kind for kind in ("swap", "slide") if kind in action.lower()), None)
    if source and target:
        if source == target:
            return {"kind": "same_position", "short": "Same spot", "text": f"Already at {_slot_words(expected)}"}
        text = f"{_slot_words(current)} → {_slot_words(expected)}"
        if backend_kind:
            return {"kind": f"backend_{backend_kind}", "short": f"Backend {backend_kind}", "text": text}
        if source[0] != target[0]:
            return {"kind": "change_bay", "short": f"To Bay {target[0]}", "text": text}
        return {"kind": "same_bay", "short": f"Within Bay {source[0]}", "text": text}
    if target:
        return {"kind": "place_only", "short": "Place", "text": f"Place at {_slot_words(expected)}"}
    if source:
        verb = "Scan at" if action == "identify" else "Take from"
        return {"kind": "at_source", "short": "Scan" if action == "identify" else "Take off", "text": f"{verb} {_slot_words(current)}"}
    return {"kind": "no_position", "short": "No position", "text": "The backend sent no position"}


_FILL_ROLES = {"move_to_bay", "fix_in_bay", "backend_shelf_move", "add_to_shelf", "restock"}
_FIX_IN_BAY_ACTIONS = ("fix_position_fix_in_bay", "fix_position_in_bay")
_ROLE_LABELS = {
    "identify": ("Identify product", "Scan the product at this position to confirm what it is."),
    "remove": ("Remove from shelf", "Take this product off the shelf."),
    "set_aside": ("Set aside", "Pick this product off the shelf and hold it until its add-to-shelf step."),
    "move_to_bay": ("Move to another bay", "Take this product to its expected position in a different bay."),
    "fix_in_bay": ("Fix position in bay", "Move this product to its expected position inside the same bay."),
    "add_to_shelf": ("Add to shelf", "Place this product at its expected position."),
    "restock": ("Restock", "Bring this product from the backroom and place it at the expected position."),
}

RULES = {
    "SAME_BAY_SET_ASIDE": (
        "Set aside inside the same bay",
        "Rule: the backend must not send set aside when the product stays in the same bay. It should be fix in bay.",
    ),
    "SAME_BAY_MOVE_NOT_FIX_IN_BAY": (
        "Same-bay move is not fix in bay",
        "Rule: a product that changes position inside its bay must be fix_position_fix_in_bay.",
    ),
    "FIX_IN_BAY_ACROSS_BAYS": (
        "Fix in bay crosses bays",
        "Rule: fix_position_fix_in_bay must keep the product in the same bay.",
    ),
    "SET_ASIDE_NOT_PUT_BACK": (
        "Set aside is never put back",
        "Rule: every product that is set aside must be put back on the shelf by a later step.",
    ),
    "LEFT_IN_CART": (
        "Left in the cart",
        "Rule: a set-aside product must be picked up before the bay it goes to is worked, or it stays in the cart.",
    ),
}


def convert_same_bay_set_asides_to_fix_in_bay(raw_items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """
    Normalizes legacy retailer backend actions to the New API specification:
    Any item whose current position and expected position are in the same bay
    must not generate set_aside (cart staging). It is converted to fix_position_fix_in_bay
    (direct in-bay shelf repositioning with 0 cart touches).
    """
    converted: List[Dict[str, Any]] = []
    converted_count = 0
    for row in raw_items:
        r = dict(row)
        c_raw = r.get("current_position")
        e_raw = r.get("expected_position")
        c_pos = _position(c_raw) or {}
        e_pos = _position(e_raw) or {}
        c_loc = _location(c_pos or None)
        e_loc = _location(e_pos or None)
        c_bay = c_loc.get("bay") if c_loc else None
        e_bay = e_loc.get("bay") if e_loc else None
        c_act = str(c_pos.get("action") or "").lower()
        e_act = str(e_pos.get("action") or "").lower()

        if c_bay is not None and e_bay is not None and str(c_bay) == str(e_bay):
            if c_act == "set_aside" or e_act in ("place_on_shelf_add_to_bay", "add_from_cart_to_bay", "add"):
                if isinstance(c_raw, dict):
                    c_raw_copy = dict(c_raw)
                    c_raw_copy["action"] = "fix_position_fix_in_bay"
                    r["current_position"] = c_raw_copy
                if isinstance(e_raw, dict):
                    e_raw_copy = dict(e_raw)
                    e_raw_copy["action"] = "fix_position_fix_in_bay"
                    r["expected_position"] = e_raw_copy
                r["action"] = "fix_position_fix_in_bay"
                r["_converted_from_same_bay_set_aside"] = True
                converted_count += 1
        converted.append(r)
    return converted, converted_count


def _is_restock(row: Dict[str, Any]) -> bool:
    expected_raw = _position(row.get("expected_position")) or {}
    expected_action = str(expected_raw.get("action") or "").lower()
    root = str(row.get("action") or "").lower()
    return expected_action == "place_on_shelf_restock" or "restock" in root or bool(row.get("is_new_restock_item"))


def _rule_flags(row: Dict[str, Any]) -> List[Dict[str, str]]:
    """Reset-rule breaks on one backend row. A restock, even onto the same place, is not one."""
    if _is_restock(row):
        return []
    current_raw = _position(row.get("current_position")) or {}
    expected_raw = _position(row.get("expected_position")) or {}
    current = _location(current_raw or None)
    expected = _location(expected_raw or None)
    source, target = _slot_key(current), _slot_key(expected)
    if not source or not target:
        return []
    current_action = str(current_raw.get("action") or "").lower()
    expected_action = str(expected_raw.get("action") or "").lower()
    upc = str(row.get("displayed_upc") or row.get("upc") or "")
    who = f"{_product(row) or 'Product'}{f' (UPC {upc})' if upc else ''}"
    where = f"{_slot_words(current)} → {_slot_words(expected)}"
    same_bay = source[0] == target[0]
    code = None
    if same_bay and current_action == "set_aside":
        # Judged by the walk: only a set aside whose put back is blocked is a problem.
        return []
    if same_bay and source != target and expected_action not in _FIX_IN_BAY_ACTIONS:
        code = "SAME_BAY_MOVE_NOT_FIX_IN_BAY"
        detail = f"{who}: backend sent {expected_action or current_action or 'no action'} for {where}."
    elif not same_bay and expected_action in _FIX_IN_BAY_ACTIONS:
        code = "FIX_IN_BAY_ACROSS_BAYS"
        detail = f"{who}: backend sent {expected_action} for {where}."
    if not code:
        return []
    title, rule = RULES[code]
    return [{"code": code, "severity": "critical", "title": title, "rule": rule, "message": f"{detail} {rule}"}]


def _walk_roles(row: Dict[str, Any], current: Optional[Dict[str, Any]], expected: Optional[Dict[str, Any]]) -> List[str]:
    """Physical steps already present on one backend row."""
    current_raw = _position(row.get("current_position")) or {}
    expected_raw = _position(row.get("expected_position")) or {}
    current_action = str(current_raw.get("action") or "").lower()
    expected_action = str(expected_raw.get("action") or "").lower()
    root = str(row.get("action") or "").upper()
    if current_action == "identify" or expected_action == "identify" or "IDENTIFY" in root:
        return ["identify"]
    if current_action == "remove" or expected_action == "remove" or "REMOVE" in root:
        return ["remove"]
    if expected_action == "place_on_shelf_restock" or "RESTOCK" in root or row.get("is_new_restock_item"):
        return ["restock"]
    if "swap" in expected_action or "slide" in expected_action or "SWAP" in root or "SLIDE" in root:
        return ["backend_shelf_move"]
    if expected_action in _FIX_IN_BAY_ACTIONS and current_action != "set_aside":
        return ["fix_in_bay"]
    set_aside = current_action == "set_aside" or "SET_ASIDE" in root or "SETASIDE" in root
    add = expected_action in ("place_on_shelf_add_to_bay", "place_on_shelf", "add_from_cart_to_bay", "add")
    if set_aside and current and expected:
        return ["set_aside", "add_to_shelf"]
    if set_aside:
        return ["set_aside"]
    if expected_action == "fix_position_move_to_bay":
        return ["move_to_bay"]
    if add:
        return ["add_to_shelf"]
    return ["other"]


def _place(role: str, current: Optional[Dict[str, Any]], expected: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The position a step happens at: the destination for placements, else the source."""
    if role in ("add_to_shelf", "restock"):
        return expected or current or {}
    return current or expected or {}


def _walk_units(raw_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One unit per physical step, in the order the backend returned the rows."""
    units = []
    for origin, row in enumerate(raw_items):
        current = _location(_position(row.get("current_position")))
        expected = _location(_position(row.get("expected_position")))
        current_raw = _position(row.get("current_position")) or {}
        expected_raw = _position(row.get("expected_position")) or {}
        current_action = str(current_raw.get("action") or "").lower()
        expected_action = str(expected_raw.get("action") or "").lower()
        root = str(row.get("action") or "")
        roles = _walk_roles(row, current, expected)
        flags = _rule_flags(row)
        for half, role in enumerate(roles):
            place = _place(role, current, expected)
            clears_source = role in ("remove", "set_aside", "move_to_bay", "fix_in_bay", "backend_shelf_move") or (
                role == "add_to_shelf" and roles == ["add_to_shelf"] and current is not None
            )
            if role == "set_aside":
                raw_name = current_action or expected_action or root.lower() or role
            else:
                raw_name = expected_action or current_action or root.lower() or "action"
            units.append({
                "origin": origin,
                "half": half,
                "role": role,
                "raw_name": raw_name,
                "row": row,
                "current": current,
                "expected": expected,
                "source": _slot_key(current),
                "target": _slot_key(expected),
                "clears_source": clears_source,
                "rule_flags": flags,
                "place": place,
                "id": row.get("id"),
                "product": _product(row) or str(row.get("upc") or "") or "a product",
                "upc": str(row.get("displayed_upc") or row.get("upc") or ""),
            })
    for index, unit in enumerate(units, start=1):
        unit["index"] = index
    return units


def _same_product(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    if left.get("id") is not None and right.get("id") is not None and left["id"] == right["id"]:
        return True
    left_upc = str(left.get("displayed_upc") or left.get("upc") or "").strip()
    right_upc = str(right.get("displayed_upc") or right.get("upc") or "").strip()
    if left_upc and right_upc and left_upc == right_upc:
        return True
    left_prod = str(left.get("product_title") or left.get("product_name") or left.get("product") or left.get("item") or "").strip().lower()
    right_prod = str(right.get("product_title") or right.get("product_name") or right.get("product") or right.get("item") or "").strip().lower()
    if left_prod and right_prod and left_prod == right_prod and "unidentified" not in left_prod and "unidentified" not in right_prod:
        return True
    return False


def _is_unidentified(holder: Dict[str, Any]) -> bool:
    if _clean_upc(holder.get("upc")):
        return False
    scan_type = str(holder.get("scan_type") or "").strip().lower()
    return scan_type == "unidentified" or "unidentified" in str(holder.get("product") or "").lower()


def _takes_away(unit: Dict[str, Any], holder: Dict[str, Any]) -> bool:
    """A step that empties a place takes the product standing there.

    An unidentified product has no UPC to match, so the step that removes or moves it
    after it is identified counts as taking it.
    """
    return _same_product(holder, unit) or _is_unidentified(holder)


def shelf_products_from_scans(scans: List[Dict[str, Any]]) -> Dict[SlotKey, Dict[str, str]]:
    """Products the before photo saw, by (section, shelf, product-order position).

    Every detected product counts, with or without an action. After-photo scans
    and items the scan lists as missing are ignored. Several facings of one
    product share one position, so the first one stands for the slot.
    """
    found: Dict[SlotKey, Dict[str, str]] = {}
    for scan in scans or []:
        if "post" in str(scan.get("stage") or "").lower():
            continue
        section = str(scan.get("section") or "").strip()
        if not section:
            continue
        for item in scan.get("items") or []:
            if str(item.get("type") or "").lower() == "missing":
                continue
            parts = str(item.get("on_shelf_position") or item.get("pos") or "").split(":")
            if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
                continue
            key = (section, parts[0].strip(), parts[1].strip())
            if key in found:
                continue
            found[key] = {
                "product": str(item.get("label") or "").strip() or "Unidentified product",
                "upc": str(item.get("upc") or "").strip(),
                "scan_type": str(item.get("type") or "").strip().lower(),
            }
    return found


def bay_photos_from_scans(scans: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The before photo of each bay and the box of every product the scan found on it.

    Boxes are in pixels of the merged image. `shelf` and `position` come from
    `on_shelf_position`, the same numbers the action rows use. The first before-photo
    scan of a bay is used, as in `shelf_products_from_scans`.
    """
    photos: Dict[str, Dict[str, Any]] = {}
    for scan in scans or []:
        if "post" in str(scan.get("stage") or "").lower():
            continue
        section = str(scan.get("section") or "").strip()
        image = scan.get("merged_image") or scan.get("merged_image_jpeg")
        if not section or not image or section in photos:
            continue
        items = []
        for item in scan.get("items") or []:
            box = [item.get("x_min"), item.get("y_min"), item.get("x_max"), item.get("y_max")]
            if any(not isinstance(value, (int, float)) for value in box):
                continue
            parts = str(item.get("on_shelf_position") or "").split(":")
            items.append({
                "shelf": parts[0].strip() if len(parts) == 2 else "",
                "position": parts[1].strip() if len(parts) == 2 else "",
                "box": box,
                "label": str(item.get("label") or "").strip() or "Unidentified product",
                "upc": str(item.get("upc") or "").strip(),
                "type": str(item.get("type") or "").strip().lower(),
            })
        photos[section] = {
            "image": image,
            "width": scan.get("merged_image_width"),
            "height": scan.get("merged_image_height"),
            "scan_id": scan.get("id"),
            "items": items,
        }
    return photos


def _bay_key(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    return str(int(text)) if text.isdigit() else text


def _initial_occupants(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
) -> Dict[SlotKey, Dict[str, Any]]:
    """Who stands in each position before the first step.

    The before photo supplies every detected product. A row that starts at a
    position replaces the photo's entry there because it also carries the action id.
    """
    occupant: Dict[SlotKey, Dict[str, Any]] = {}
    if shelf_products:
        bays: Dict[str, str] = {}
        for row in raw_items:
            for field in ("current_position", "expected_position"):
                location = _location(_position(row.get(field)))
                if location and location["bay"] != "":
                    bays.setdefault(_bay_key(location["bay"]), location["bay"])
        for (section, shelf, position), found in shelf_products.items():
            bay = bays.get(_bay_key(section), str(section))
            occupant[(bay, str(shelf), str(position))] = {
                "index": 0,
                "id": None,
                "action": "on shelf",
                "product": found.get("product") or "Unidentified product",
                "upc": str(found.get("upc") or ""),
                "source": "shelf_scan",
                "scan_type": str(found.get("scan_type") or ""),
            }
    from_rows = set()
    for row in raw_items:
        source = _slot_key(_location(_position(row.get("current_position"))))
        if source and source not in from_rows:
            from_rows.add(source)
            row_prod = _product(row) or str(row.get("displayed_upc") or row.get("upc") or "")
            if not row_prod and row.get("id") is not None:
                row_prod = f"Product (Action #{row.get('id')})"
            occupant[source] = {
                "index": 0,
                "id": row.get("id"),
                "action": "on shelf",
                "product": row_prod or "Existing product",
                "upc": str(row.get("displayed_upc") or row.get("upc") or ""),
                "source": "action_list",
            }
    return occupant


def _occupant_status(
    holder: Dict[str, Any],
    source: str,
    has_action: bool,
    later: Optional[Dict[str, Any]],
    placed_at_step: Optional[int],
    roles: List[str],
) -> Tuple[str, str]:
    """Say what kind of product blocks a position, and in one sentence why it will (not) leave."""
    if source == "earlier_step":
        return "placed_earlier", f"It was placed here at step {placed_at_step or '?'}."
    scan_type = str(holder.get("scan_type") or "").strip().lower()
    if not later and (scan_type == "unidentified" or "unidentified" in str(holder.get("product") or "").lower()):
        return "unidentified", (
            "It is an unidentified product. After it is identified, no action removes it or moves it, so it keeps this place."
        )
    if source == "shelf_scan" and not has_action:
        scan_type = str(holder.get("scan_type") or "").strip().lower()
        if scan_type == "ok":
            return "marked_ok", "It is marked OK in the before photo and has no action, so nothing will move it."
        seen_as = f" (scan type: {scan_type})" if scan_type else ""
        return "detected_no_action", (
            f"It was seen in the before photo{seen_as}, is not marked OK, and has no action, so nothing will move it."
        )
    if later:
        return "moves_later", (
            f"This product needs to move ({later['role']}, step {later['index']}), "
            "but this step puts another product there before that move."
        )
    names = ", ".join(sorted(set(roles))) or "an action"
    return "has_action", f"It has an action ({names}) that does not take it off this position, so nothing will move it."


def blocked_summary(steps: List[Dict[str, Any]]) -> Dict[str, int]:
    """Count blocked places by what is standing in the way.

    A place is counted once, however many facings or steps want it. `steps` counts the
    steps. `room_made` counts places that were occupied at the start and are emptied
    by an earlier step before a product arrives. `marked_ok` counts places held by a
    product marked OK with no action, which never leaves.
    """
    counts = {
        "total": 0, "steps": 0, "no_action": 0, "marked_ok": 0, "moves_later": 0, "other": 0, "room_made": 0,
    }
    blocked_places: set = set()
    ready_places: set = set()
    for step in steps:
        occupancy = step.get("target_occupancy") or {}
        destination = step.get("toLocation") or {}
        place = tuple(str(destination.get(key) or "").strip().lstrip("0") for key in ("bay", "shelf", "position"))
        if occupancy.get("status") == "vacant" and occupancy.get("cleared_at_step"):
            ready_places.add(place)
        if not occupancy.get("blocking"):
            continue
        counts["steps"] += 1
        if place in blocked_places:
            continue
        blocked_places.add(place)
        counts["total"] += 1
        kind = occupancy.get("occupant_kind")
        if kind == "detected_no_action":
            counts["no_action"] += 1
        elif kind == "marked_ok":
            counts["marked_ok"] += 1
        elif occupancy.get("status") == "occupied_cleared_later":
            counts["moves_later"] += 1
        else:
            counts["other"] += 1
    counts["room_made"] = len(ready_places - blocked_places)
    return counts


def _walk_occupancy(
    raw_items: List[Dict[str, Any]],
    units: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
) -> List[Optional[Dict[str, Any]]]:
    """Say whether each placement target is empty when its step comes up in this order.

    A set aside is not a placement: its product waits in the cart, and its place is checked
    only at the put back, when the associate reaches the bay it goes to.
    """
    occupant = _initial_occupants(raw_items, shelf_products)
    vacated_by: Dict[SlotKey, Dict[str, Any]] = {}
    # Products that trade places (two, or a ring) are a swap the associate does by hand, not a block.
    swap_steps = {
        unit.get("index") for group in _mutual_blocks(units, occupant) for unit in group
    }

    def clears_later(slot: SlotKey, holder: Dict[str, Any], after: int) -> Optional[Dict[str, Any]]:
        for later in units[after:]:
            if later["source"] == slot and later.get("clears_source") and _takes_away(later, holder):
                return later
        return None

    results: List[Optional[Dict[str, Any]]] = []
    for position, unit in enumerate(units):
        target = unit["target"] if unit["role"] in _FILL_ROLES else None
        result: Optional[Dict[str, Any]] = None
        if target:
            holder = occupant.get(target)
            if holder is None:
                cleared = vacated_by.get(target)
                if cleared:
                    cleared_upc = cleared.get("upc") or ""
                    result = {
                        "status": "vacant",
                        "title": "Empty now",
                        "text": (
                            f"Emptied at step {cleared['index']} when {cleared['product']}"
                            f"{f' (UPC {cleared_upc})' if cleared_upc else ''} left this position "
                            f"({cleared['role']})."
                        ),
                        "cleared_at_step": cleared["index"],
                        "cleared_product": cleared["product"],
                        "cleared_product_upc": cleared_upc,
                        "cleared_by_role": cleared["role"],
                    }
                else:
                    result = {
                        "status": "vacant",
                        "title": "Empty",
                        "text": "No earlier step lists a product at this position.",
                    }
            elif _same_product(holder, unit):
                if unit.get("source") == target:
                    title = "Same product"
                    text = "This product already holds this position."
                elif holder.get("id") == unit.get("id"):
                    title = "Same action"
                    text = f"Action #{unit['id']} already placed this product here at step {holder.get('index', 0)}."
                else:
                    title = "Same product"
                    text = f"Another facing of {holder['product']} was placed here at step {holder.get('index', 0)}."
                result = {
                    "status": "vacant",
                    "title": title,
                    "text": text,
                    "occupant_product": holder["product"],
                    "occupant_upc": holder.get("upc") or "",
                }
            else:
                later = clears_later(target, holder, position)
                holder_upc = holder.get("upc") or ""
                holder_name = holder.get("product") or "Existing product"
                holder_id = holder.get("id")
                holder_step = holder.get("index") or None

                if holder_step:
                    occ_origin = f"Placed into this position at Step {holder_step} by Action #{holder_id or 'N/A'}."
                else:
                    occ_origin = "Present on shelf from the initial scan."

                holder_act = str(holder.get("action") or "").lower()
                is_unidentified = (
                    "identify" in holder_act
                    or "unidentified" in holder_name.lower()
                    or (not holder_upc and "product" in holder_name.lower())
                )

                id_unit = next(
                    (u for u in units if u.get("role") == "identify" and (
                        (holder_id is not None and u.get("id") == holder_id) or u.get("source") == target
                    )),
                    None,
                )
                if is_unidentified:
                    if id_unit:
                        ident_text = f"Unidentified product. System generated IDENTIFY action #{id_unit.get('id')} at Step {id_unit['index']}."
                    else:
                        ident_text = "Unidentified product. System did NOT generate any IDENTIFY action."
                else:
                    ident_text = f"Identified product (UPC {holder_upc or 'N/A'}). No IDENTIFY action needed or generated."

                holder_actions = [
                    f"Step {u['index']} ({u['role']}, Action #{u.get('id')})"
                    for u in units
                    if (holder_id is not None and u.get("id") == holder_id)
                    or (holder_upc and u.get("upc") == holder_upc and (u.get("source") == target or u.get("target") == target))
                ]
                holder_actions_str = ", ".join(holder_actions) if holder_actions else "No other action in this task."
                # A unit placed by an earlier step carries its own source slot, so only these two names count.
                occupant_source = holder.get("source") if holder.get("source") in ("shelf_scan", "action_list") else "earlier_step"
                occupant_has_action = occupant_source != "shelf_scan" or any(
                    u["source"] == target and _same_product(u, holder) for u in units
                )
                occupant_kind, occupant_note = _occupant_status(
                    holder, occupant_source, occupant_has_action, later, holder_step,
                    [u["role"] for u in units if holder_id is not None and u.get("id") == holder_id],
                )

                if later:
                    later.setdefault("earlier_placements", []).append({
                        "index": unit["index"],
                        "product": unit.get("product") or "another product",
                    })
                    result = {
                        "status": "occupied_cleared_later",
                        "title": "Occupied now",
                        "text": (
                            f"{holder_name}{f' (UPC {holder_upc})' if holder_upc else ''} is still here. "
                            f"It is moved away at step {later['index']} "
                            f"({later['role']}), after this step."
                        ),
                        "blocked_by_step": holder_step,
                        "blocked_by_id": holder_id,
                        "cleared_at_step": later["index"],
                        "occupant_product": holder_name,
                        "occupant_upc": holder_upc,
                        "occupant_id": holder_id,
                        "occupant_origin": occ_origin,
                        "occupant_identification": ident_text,
                        "occupant_actions": holder_actions_str,
                        "occupant_source": occupant_source,
                        "occupant_has_action": occupant_has_action,
                        "occupant_kind": occupant_kind,
                        "occupant_note": occupant_note,
                        "cleared_by_role": later["role"],
                        "blocking": True,
                    }
                else:
                    result = {
                        "status": "occupied",
                        "title": "Occupied",
                        "text": (
                            f"{holder_name}{f' (UPC {holder_upc})' if holder_upc else ''} is here, "
                            "and no earlier step moves or removes it before this product arrives."
                        ),
                        "blocked_by_step": holder_step,
                        "blocked_by_id": holder_id,
                        "occupant_product": holder_name,
                        "occupant_upc": holder_upc,
                        "occupant_id": holder_id,
                        "occupant_origin": occ_origin,
                        "occupant_identification": ident_text,
                        "occupant_actions": holder_actions_str,
                        "occupant_source": occupant_source,
                        "occupant_has_action": occupant_has_action,
                        "occupant_kind": occupant_kind,
                        "occupant_note": occupant_note,
                        "blocking": True,
                    }
        if (
            result and result.get("blocking") and result.get("status") == "occupied_cleared_later"
            and unit.get("index") in swap_steps and result.get("cleared_at_step") in swap_steps
        ):
            partner = next((u for u in units if u.get("index") == result["cleared_at_step"]), None)
            if partner and partner.get("earlier_placements"):
                partner["earlier_placements"].pop()
            result = {
                "status": "vacant",
                "title": "Swap",
                "text": (
                    f"{result['occupant_product']} and this product trade places. "
                    f"{result['occupant_product']} moves at step {result['cleared_at_step']}."
                ),
                "swap": True,
                "occupant_product": result["occupant_product"],
                "occupant_upc": result.get("occupant_upc") or "",
            }
        if unit["source"] and unit.get("clears_source"):
            holder = occupant.get(unit["source"])
            if holder and _takes_away(unit, holder):
                occupant.pop(unit["source"], None)
                vacated_by[unit["source"]] = unit
        # A blocked placement cannot happen yet, so the product standing there stays.
        if target and not (result and result.get("blocking")):
            occupant[target] = unit
            vacated_by.pop(target, None)
        results.append(result)
    return results


_PLANNER_MOVE_ACTIONS = {"ACTION_MOVE", "ACTION_EXTRA_FACING"}
_PLANNER_MOVE_HALVES = {"set_aside", "fix_position_fix_in_bay", "fix_position_in_bay", "place_on_shelf_add_to_bay"}
_PLANNER_MAX_CYCLE = 4
_PLANNER_BLOCKS = {
    "duplicate_source": "another product that also moves is listed at the same place",
    "duplicate_target": "a product standing closer goes to the same place",
    "complex_component": "its place is held by more than one product that also moves",
    "cycle_too_long": f"it is part of a ring of more than {_PLANNER_MAX_CYCLE} products that each need the next one's place",
    "no_move_pivot": "it is part of a ring with no plain move that could be held",
}


def _planner_slots(rows: List[Dict[str, Any]], field: str) -> List[SlotKey]:
    return sorted({key for key in (_slot_key(_location(_position(row.get(field)))) for row in rows) if key})


def _planner_key(slots, report_id: Any) -> Tuple:
    return (min(_sort_num(slot[1]) for slot in slots), min(_sort_num(slot[2]) for slot in slots), str(report_id))


def _planner_sign(sources, target: SlotKey) -> int:
    positions = [_sort_num(slot[2]) for slot in sources]
    spot = _sort_num(target[2])
    return 1 if spot > max(positions) else (-1 if spot < min(positions) else 0)


def _planner_distance(sources, target: SlotKey) -> int:
    return min(abs(_sort_num(s[1]) - _sort_num(target[1])) * 1000 + abs(_sort_num(s[2]) - _sort_num(target[2]))
               for s in sources)


def _planner_groups(raw_items: List[Dict[str, Any]]) -> Dict[Any, Dict[str, Any]]:
    """Fix in bay as the backend planner builds it, keyed by action id.

    Mirrors `fix_in_bay` in rebotics-management-django, apps/tasks/services/execution_plan/planner.py.
    A product that stays in its bay is a mover. It waits for the mover still standing at its
    target; a product going to another bay is already gone, and a product that does not move
    never leaves. Movers linked that way form one group: a single move, a slide (one shelf, one
    direction), a chain (moves in order, no hold), a swap (two trade places, one is held) or a
    cycle (a ring of up to four, one is held). Rows the backend already labels
    (`ir_action_group`) keep the backend's group.
    """
    reports: Dict[Any, List[Dict[str, Any]]] = {}
    for row in raw_items:
        if row.get("id") is not None:
            reports.setdefault(row["id"], []).append(row)
    product_of = {
        rid: str(rows[0].get("product_id") or rows[0].get("displayed_upc") or rows[0].get("upc") or f"#{rid}")
        for rid, rows in reports.items()
    }
    occupants: Dict[SlotKey, set] = {}
    freed: set = set()
    movers: Dict[Any, Dict[str, Any]] = {}
    for rid, rows in reports.items():
        spans = _planner_slots(rows, "current_position")
        for key in spans:
            occupants.setdefault(key, set()).add(rid)
        action = str(rows[0].get("action") or "").upper()
        halves = {str((_position(rows[0].get(f)) or {}).get("action") or "").lower()
                  for f in ("current_position", "expected_position")}
        target = _slot_key(_location(_position(rows[0].get("expected_position"))))
        if not spans or not target or not (action in _PLANNER_MOVE_ACTIONS or halves & _PLANNER_MOVE_HALVES):
            continue
        if any(key[0] != target[0] for key in spans):
            freed.add(rid)
            continue
        sources = tuple(key for key in spans if key != target)
        if sources:
            movers[rid] = {"from": sources, "target": target, "plain_move": action != "ACTION_EXTRA_FACING"}

    result: Dict[Any, Dict[str, Any]] = {}

    def block(ids, reason: str) -> None:
        for rid in sorted(ids, key=str):
            if movers.pop(rid, None) is not None:
                result[rid] = {"group": "blocked", "blocked": reason, "members": [rid], "pivot": None, "source": "replay"}

    by_source: Dict[SlotKey, set] = {}
    for rid, mover in movers.items():
        for slot in mover["from"]:
            by_source.setdefault(slot, set()).add(rid)
    for slot in sorted(by_source):
        ids = {rid for rid in by_source[slot] if rid in movers}
        if len(ids) > 1 and len({product_of[rid] for rid in ids}) > 1:
            block(ids, "duplicate_source")

    anchors: Dict[Any, Any] = {}
    by_target: Dict[SlotKey, List[Any]] = {}
    for rid, mover in movers.items():
        by_target.setdefault(mover["target"], []).append(rid)
    for target in sorted(by_target):
        candidates = sorted(by_target[target], key=lambda rid: (_planner_distance(movers[rid]["from"], target), str(rid)))
        if len(candidates) < 2:
            continue
        winner = candidates[0]
        block([rid for rid in candidates if product_of[rid] != product_of[winner]], "duplicate_target")
        for rid in candidates[1:]:
            if rid in movers:
                anchors[rid] = winner

    edges: Dict[Any, Any] = {}
    complex_ids: set = set()
    for rid, mover in movers.items():
        holders = occupants.get(mover["target"], set()) - {rid} - freed
        moving = sorted((h for h in holders if h in movers and product_of[h] != product_of[rid]), key=str)
        if len({product_of[h] for h in moving}) > 1:
            complex_ids.add(rid)
        elif moving:
            edges[rid] = moving[0]

    parent = {rid: rid for rid in movers}

    def find(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for left, right in [*edges.items(), *anchors.items()]:
        if left in movers and right in movers:
            parent[find(left)] = find(right)
    components: Dict[Any, set] = {}
    for rid in movers:
        components.setdefault(find(rid), set()).add(rid)

    def topological(ids: set) -> List[Any]:
        """Sinks first: a mover comes after the mover standing at its target."""
        waiting = {rid: ({edges.get(rid)} & ids) for rid in ids}
        order: List[Any] = []
        while waiting:
            ready = sorted((rid for rid, deps in waiting.items() if not deps),
                           key=lambda rid: _planner_key(movers[rid]["from"], rid))
            if not ready:
                ready = sorted(waiting, key=str)[:1]
            for rid in ready:
                waiting.pop(rid)
                order.append(rid)
            for deps in waiting.values():
                deps.difference_update(ready)
        return order

    def ring(ids: set) -> List[Any]:
        for start in sorted(ids, key=str):
            path, node = [], start
            while node in ids and node not in path:
                path.append(node)
                node = edges.get(node)
            if node in path:
                return path[path.index(node):]
        return []

    def walk_score(locations: List[Tuple[int, int]]) -> Tuple[int, int]:
        pairs = list(zip(locations, locations[1:]))
        return sum(a[0] != b[0] for a, b in pairs), sum(abs(a[1] - b[1]) for a, b in pairs)

    def spot(slot: SlotKey) -> Tuple[int, int]:
        return _sort_num(slot[1]), _sort_num(slot[2])

    walk_from: Dict[str, Tuple[int, int]] = {}
    ordered = sorted(
        components.values(),
        key=lambda ids: (_sort_num(movers[next(iter(ids))]["target"][0]),
                         _planner_key([s for rid in ids for s in (*movers[rid]["from"], movers[rid]["target"])],
                                      min(ids, key=str))),
    )
    for ids in ordered:
        bay = movers[next(iter(ids))]["target"][0]
        if ids & complex_ids:
            block(ids, "complex_component")
            continue
        cycle = ring(ids)
        pivot = None
        if cycle:
            if len(cycle) > _PLANNER_MAX_CYCLE:
                block(ids, "cycle_too_long")
                continue
            candidates = [rid for rid in cycle if movers[rid]["plain_move"]]
            if not candidates:
                block(ids, "no_move_pivot")
                continue
            shelves = {s[1] for rid in cycle for s in (*movers[rid]["from"], movers[rid]["target"])}
            signs = {rid: _planner_sign(movers[rid]["from"], movers[rid]["target"]) for rid in cycle}
            if len(cycle) >= 3 and len(shelves) == 1:
                pivot = next((rid for rid in cycle if rid in candidates and len({signs[o] for o in cycle if o != rid}) == 1
                              and 0 not in {signs[o] for o in cycle if o != rid}
                              and signs[rid] == -next(iter({signs[o] for o in cycle if o != rid}))), None)
            if pivot is None:
                start = walk_from.get(bay, (1, 1))

                def score(candidate):
                    rest = topological(ids - {candidate})
                    places = [start, spot(min(movers[candidate]["from"]))]
                    for rid in rest:
                        places += [spot(min(movers[rid]["from"])), spot(movers[rid]["target"])]
                    places.append(spot(movers[candidate]["target"]))
                    return (*walk_score(places), str(candidate))

                pivot = min(candidates, key=score)
            order = topological(ids - {pivot}) + [pivot]
            group = "swap" if len(cycle) == 2 and len(ids) == 2 else "cycle"
        else:
            order = topological(ids)
            group = "single"
            if len(ids) > 1:
                shelves = {s[1] for rid in ids for s in (*movers[rid]["from"], movers[rid]["target"])}
                signs = {_planner_sign(movers[rid]["from"], movers[rid]["target"]) for rid in ids} - {0}
                group = "slide" if len(shelves) == 1 and len(signs) == 1 else "chain"
        info = {
            "group": group, "blocked": None, "members": order, "pivot": pivot, "source": "replay",
            "shelf": next(iter({s[1] for rid in ids for s in (*movers[rid]["from"], movers[rid]["target"])}))
            if len({s[1] for rid in ids for s in (*movers[rid]["from"], movers[rid]["target"])}) == 1 else None,
            "direction": None,
            "makes_room": None,
            "waits_for": None,
        }
        if group == "slide":
            sign = next(iter({_planner_sign(movers[rid]["from"], movers[rid]["target"]) for rid in ids} - {0}))
            info["direction"] = "right" if sign > 0 else "left"
        if pivot is not None:
            info["makes_room"] = next((rid for rid in order if movers[rid]["target"] in movers[pivot]["from"]), None)
            info["waits_for"] = edges.get(pivot)
        walk_from[bay] = spot(movers[order[-1]]["target"])
        for rid in ids:
            result[rid] = info

    labelled: Dict[Any, List[Any]] = {}
    for rid, rows in reports.items():
        label = rows[0].get("ir_action_group")
        if isinstance(label, dict) and rid in result:
            labelled.setdefault(label.get("execution_group_id") or f"single-{rid}", []).append(rid)
    for key, ids in labelled.items():
        sub_type = str(reports[ids[0]][0]["ir_action_group"].get("sub_type") or "").lower()
        group = sub_type if sub_type in ("slide", "swap", "cycle") else "single"
        pivot = next((rid for rid in ids if group in ("swap", "cycle") and str(
            (_position(reports[rid][0].get("current_position")) or {}).get("action") or "").lower() == "set_aside"), None)
        direction = str(reports[ids[0]][0]["ir_action_group"].get("direction") or "").lower() or None
        info = {"group": group, "blocked": None, "members": ids, "pivot": pivot, "source": "backend",
                "shelf": None, "direction": direction, "makes_room": None, "waits_for": None}
        for rid in ids:
            result[rid] = info
    return result


def _planner_sentence(info: Dict[str, Any], rid: Any, name: Dict[Any, str], steps: List[int]) -> str:
    """One sentence: how the backend planner does this same-bay move."""
    group = info["group"]
    count = len(info["members"])
    listed = f" (step {', then '.join(str(n) for n in steps)})" if steps else ""
    pivot = name.get(info.get("pivot"), "one product")
    if group == "blocked":
        return f"The backend planner cannot plan this move: {_PLANNER_BLOCKS.get(info.get('blocked'), 'it is blocked')}."
    if group == "single":
        return "The backend planner moves it on its own with Fix in bay. Nothing in its way needs a hold."
    if group == "slide":
        shelf = f" on shelf {info['shelf']}" if info.get("shelf") else ""
        way = f" {info['direction']}" if info.get("direction") else ""
        return (f"The backend planner does this as a slide{way}{shelf}: {count} products move one after another"
                f"{listed}, each into the place the one before left. No hold is needed.")
    if group == "chain":
        return (f"The backend planner does this as a chain of {count} moves in order{listed}, "
                "each into the place the one before left. No hold is needed.")
    held = info.get("pivot") == rid
    if group == "swap":
        other = next((name.get(m, "the other product") for m in info["members"] if m != info.get("pivot")), "the other product")
        if held:
            return f"The backend planner does this as a swap: hold this product, move {other} into its place, then put it back."
        return f"The backend planner does this as a swap: {pivot} is held while this product moves straight into its place."
    if held:
        return (f"The backend planner does this as a cycle of {count}: hold this product, move the others{listed}, "
                "then put it back.")
    return f"The backend planner does this as a cycle of {count}{listed}: only {pivot} is held; this product moves straight in."


def _apply_planner_groups(units: List[Dict[str, Any]], groups: Dict[Any, Dict[str, Any]]) -> None:
    """Name the planner's group on every same-bay step; the held product of a swap or cycle names both halves.

    Step numbers come from `units`, so they match the order on screen.
    """
    land: Dict[Any, Dict[str, Any]] = {}
    pick: Dict[Any, Dict[str, Any]] = {}
    name: Dict[Any, str] = {}
    for unit in units:
        if unit.get("id") is None:
            continue
        name.setdefault(unit["id"], unit["product"])
        if unit["role"] in ("fix_in_bay", "add_to_shelf", "backend_shelf_move", "move_to_bay"):
            land.setdefault(unit["id"], unit)
        elif unit["role"] == "set_aside":
            pick.setdefault(unit["id"], unit)
    for unit in units:
        info = groups.get(unit.get("id"))
        if not info:
            continue
        steps = [land[m]["index"] for m in info["members"] if m in land]
        text = _planner_sentence(info, unit["id"], name, steps)
        held = info.get("pivot") == unit["id"] and info["group"] in ("swap", "cycle")
        unit["planner"] = {"group": info["group"], "text": text, "steps": steps, "held": held, "source": info["source"]}
        if not held or unit["role"] not in ("set_aside", "add_to_shelf"):
            continue
        place = land.get(unit["id"])
        taker = land.get(info.get("makes_room"))
        unit["hold"] = {
            "role": "pick" if unit["role"] == "set_aside" else "place",
            "pick_step": (pick.get(unit["id"]) or {}).get("index"),
            "place_step": place["index"] if place and place["role"] == "add_to_shelf" else None,
            "pick_from": _slot_words(unit["current"]),
            "place_at": _slot_words(unit["expected"]),
            "makes_room_step": taker["index"] if taker else None,
            "makes_room_for": name.get(info.get("makes_room"), ""),
            "waits_for": name.get(info.get("waits_for"), ""),
            "group": info["group"],
        }


def _pair_cart_steps(units: List[Dict[str, Any]], others: Optional[List[Dict[str, Any]]] = None) -> None:
    """Link each set aside with the step that puts the product back, as `pair`.

    The put back is the other half of the same row, else the first later placement of the
    same product. `others` are steps the phone does not list (already handled); a put back
    found there only marks the set aside as `put_back_elsewhere`.
    """
    for unit in units:
        if unit["role"] != "set_aside":
            continue
        same = [other for other in units if other["role"] == "add_to_shelf" and _same_product(other, unit)]
        put = (
            next((other for other in units if other["origin"] == unit["origin"] and other["role"] == "add_to_shelf"), None)
            or next((other for other in same if other["index"] > unit["index"]), None)
            or next(iter(same), None)
        )
        if put:
            unit["pair"] = put
            if not put.get("pair") or unit["origin"] == put["origin"]:
                put["pair"] = unit
        elif any(other["role"] == "add_to_shelf" and (other["origin"] == unit["origin"] or _same_product(other, unit))
                 for other in others or []):
            unit["put_back_elsewhere"] = True


def _rule_flag(code: str, detail: str) -> Dict[str, str]:
    title, rule = RULES[code]
    return {"code": code, "severity": "critical", "title": title, "rule": rule, "message": f"{detail} {rule}", "why": detail}


def _apply_cart_checks(units: List[Dict[str, Any]]) -> None:
    """Nothing may stay in the cart: each set aside is put back, after it is picked up."""
    for unit in units:
        if unit["role"] != "set_aside":
            continue
        put = unit.get("pair")
        if not put and not unit.get("put_back_elsewhere"):
            unit["rule_flags"] = unit["rule_flags"] + [_rule_flag(
                "SET_ASIDE_NOT_PUT_BACK",
                f"{unit['product']} is set aside at step {unit['index']} and no step puts it back on the shelf.",
            )]
        elif put and put["index"] < unit["index"]:
            bay = (put["expected"] or {}).get("bay") or "?"
            unit["rule_flags"] = unit["rule_flags"] + [_rule_flag(
                "LEFT_IN_CART",
                f"{unit['product']} is picked up at step {unit['index']}, after Bay {bay} is done "
                f"(its put back is step {put['index']}), so it stays in the cart.",
            )]
            put["rule_flags"] = put["rule_flags"] + [_rule_flag(
                "LEFT_IN_CART",
                f"Step {put['index']} puts {unit['product']} back in Bay {bay}, "
                f"but it is only picked up at step {unit['index']}, so it is not in the cart yet.",
            )]


def _spot(key: Optional[SlotKey]) -> Optional[Dict[str, str]]:
    return {"bay": key[0], "shelf": key[1], "position": key[2]} if key else None


_MOVE_KIND = {
    "identify": "identify", "remove": "remove", "set_aside": "set_aside", "fix_in_bay": "fix_in_bay",
    "move_to_bay": "move_to_bay", "restock": "restock", "backend_shelf_move": "move",
}


def _move_record(unit: Dict[str, Any], occupancy: Optional[Dict[str, Any]], upc: str) -> Dict[str, Any]:
    """What one step does to the shelf, for the page to play: which product goes from where to where.

    `via` names where a product waits off the shelf: the cart (set aside, put back), the
    removed pile, or the backroom (restock). Each problem is one sentence.
    """
    role = unit["role"]
    source, target = _spot(unit["source"]), _spot(unit["target"])
    move: Dict[str, Any] = {
        "step": unit["index"],
        "kind": _MOVE_KIND.get(role, "other"),
        "product": unit["product"],
        "upc": upc,
        "from": source,
        "to": target,
        "via": None,
        "goes_to": None,
        "pair_step": (unit.get("pair") or {}).get("index"),
        "hold": bool(unit.get("hold")),
        "group": (unit.get("planner") or {}).get("group"),
        "problems": [],
    }
    if role == "identify":
        move["to"] = None
    elif role == "remove":
        move.update(to=None, via="removed")
    elif role == "set_aside":
        move.update(to=None, via="cart", goes_to=target)
    elif role == "restock":
        move.update(**{"from": None, "via": "backroom"})
    elif role == "add_to_shelf":
        if unit.get("pair") or unit["half"] == 1 or not source:
            move.update(kind="put_back", via="cart", **{"from": None})
        else:
            move["kind"] = "move"
    if occupancy and occupancy.get("blocking"):
        who = occupancy.get("occupant_product") or "Another product"
        if occupancy.get("occupant_upc"):
            who = f"{who} (UPC {occupancy['occupant_upc']})"
        place = _place_words(unit["target"])
        if occupancy.get("status") == "occupied_cleared_later":
            why = f"It only leaves at step {occupancy.get('cleared_at_step')}, after this step."
        else:
            why = occupancy.get("occupant_note") or "No step takes it away."
        move["problems"].append({"code": "PLACE_TAKEN", "text": f"{who} is still at {place}. {why}"})
    for flag in unit["rule_flags"]:
        move["problems"].append({"code": flag["code"], "text": flag.get("why") or flag["message"]})
    return move


_NO_UPC = {"", "0", "000000000000", "none", "n/a", "null"}
_CLEARING_ROLES = ("remove", "set_aside", "move_to_bay", "fix_in_bay", "backend_shelf_move")
_PLACING_ROLES = ("add_to_shelf", "restock")


def _clean_upc(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    return "" if text.lower() in _NO_UPC else text


def _photo_upcs(shelf_products: Optional[Dict[SlotKey, Dict[str, str]]]) -> Dict[SlotKey, str]:
    """UPCs the before photo read, by position, with the bay named the way a bay is compared."""
    return {
        (_bay_key(section), str(shelf), str(position)): _clean_upc(found.get("upc"))
        for (section, shelf, position), found in (shelf_products or {}).items()
        if _clean_upc(found.get("upc"))
    }


def _step_upc(unit: Dict[str, Any], photo: Dict[SlotKey, str]) -> Tuple[str, str]:
    """The UPC of the product a step works on, and where it came from.

    The action row's own UPC wins. A step that works on a product standing on the
    shelf (remove, set aside, fix, move) falls back to what the before photo read at
    that position. An identify step never does: the product is unidentified, so it has
    no UPC until the associate scans it.
    """
    own = _clean_upc(unit.get("upc"))
    if own:
        return own, "action"
    source = unit.get("source")
    if source and unit["role"] not in _PLACING_ROLES and unit["role"] != "identify":
        seen = photo.get((_bay_key(source[0]), source[1], source[2]))
        if seen:
            return seen, "before_photo"
    return "", ""


def _identify_outcome(unit: Dict[str, Any], units: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What happens to an identified product: removed, moved somewhere, or left as it is."""
    here = unit.get("source") or unit.get("target")
    if here:
        for other in units:
            if other is unit or other.get("source") != here or other["role"] not in _CLEARING_ROLES:
                continue
            if other["role"] == "remove":
                return {"kind": "remove", "step": other["index"],
                        "text": f"Next it is removed from the shelf (step {other['index']})."}
            where = _slot_words(other["expected"]) if other.get("expected") else "another place"
            return {"kind": "move", "step": other["index"],
                    "text": f"Next it moves to {where} (step {other['index']})."}
    expected_raw = _position(unit["row"].get("expected_position")) or {}
    expected_action = str(expected_raw.get("action") or "").lower()
    source, target = unit.get("source"), unit.get("target")
    if expected_action == "remove":
        return {"kind": "remove", "step": None, "text": "The backend says it is removed from the shelf."}
    if expected_action != "identify" and target and source and target != source:
        return {"kind": "move", "step": None, "text": f"The backend says it moves to {_slot_words(unit['expected'])}."}
    if expected_action != "identify" and target and source and target == source:
        return {"kind": "ok", "step": None, "text": "Its expected position is this same place, so it stays here (OK)."}
    return {"kind": "ok", "step": None, "text": "No other action takes it from this place, so it stays here (OK)."}


def _flow_phase(role: str) -> int:
    """1 identify every bay, 2 remove every bay, 3 the work bay by bay. 0 is an action the phone has no step for."""
    if role == "identify":
        return 1
    if role == "remove":
        return 2
    return 3 if role in _PHONE_TYPE_OF_ROLE else 0


def _flow_label(unit: Dict[str, Any]) -> str:
    phase = _flow_phase(unit["role"])
    if phase == 1:
        return "① Identify · all bays"
    if phase == 2:
        return "② Remove · all bays"
    if phase == 3:
        bay = _mobile_location(unit).get("bay") or "?"
        return f"③ Bay {bay} · {_PHONE_TYPE_NAME[_phone_type(unit)]}"
    return "Other action"


def _present_units(
    units: List[Dict[str, Any]],
    occupancy: List[Optional[Dict[str, Any]]],
    band,
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """One card per physical step. `band` names the group that step belongs to."""
    presented = []
    photo = _photo_upcs(shelf_products)
    for unit, target_occupancy in zip(units, occupancy):
        role = unit["role"]
        upc, upc_source = _step_upc(unit, photo)
        current = unit["current"]
        expected = unit["expected"]
        label, meaning = _ROLE_LABELS.get(role) or ACTION_LABELS.get(
            unit["raw_name"],
            (unit["raw_name"], "The backend sent this action name; it has no plain-language label yet."),
        )
        movement = _movement(unit["raw_name"], current, expected)
        row = unit["row"]
        product = _product(row)
        place = unit["place"] or {}
        grp = row.get("item_group") or row.get("group") or row.get("group_id") or row.get("group_name")
        act_lower = str(unit["raw_name"] or "").lower()
        root_lower = str(row.get("action") or "").lower()
        is_swap = "swap" in act_lower or "swap" in root_lower or (unit.get("movement") or {}).get("kind") == "backend_swap"
        is_slide = "slide" in act_lower or "slide" in root_lower or (unit.get("movement") or {}).get("kind") == "backend_slide"
        seq_lbl = band(unit)
        if grp:
            seq_lbl = f"{seq_lbl} · Group {grp}"
        earlier = unit.get("earlier_placements") or []
        sequence_flag = ""
        if earlier:
            named = ", ".join(f"step {item['index']} ({item['product']})" for item in earlier)
            sequence_flag = (
                f"This product needs to move, but {named} "
                "puts another product on this place first."
            )

        presented.append({
            "index": unit["index"],
            "id": row.get("id"),
            "type": role,
            "step_role": role,
            "backend_action": unit["raw_name"],
            "rule_flags": unit["rule_flags"],
            "hold": unit.get("hold"),
            "planner": unit.get("planner"),
            "facings": unit.get("facings", 1),
            "facing_upcs": unit.get("facing_upcs", []),
            "action_label": label,
            "action_meaning": meaning,
            "sequence_label": seq_lbl,
            "movement": movement,
            "target_occupancy": target_occupancy,
            "state": str(row.get("state") or ""),
            "reason": str(row.get("reason") or ""),
            "description": unit["raw_name"],
            "item": product or unit["upc"] or "Unnamed product",
            "productTitle": product,
            "upc": upc,
            "upc_source": upc_source,
            "flow_phase": _flow_phase(role),
            "flow_label": _flow_label(unit),
            "identify_outcome": _identify_outcome(unit, units) if role == "identify" else None,
            "group": grp,
            "item_group": row.get("item_group"),
            "is_swap": is_swap,
            "is_slide": is_slide,
            "bay": place.get("bay") or "",
            "fromLocation": current,
            "toLocation": expected,
            "slotId": _slot_id(current),
            "toSlotId": _slot_id(expected),
            "image": str(row.get("image") or ""),
            "rationale": str(row.get("reason") or ""),
            "on_mobile": unit.get("on_mobile", True),
            "mobile_note": unit.get("mobile_note") or "",
            "sequence_flag": sequence_flag,
            "already_handled": bool(unit.get("already_handled", _is_handled(unit))),
            "move": _move_record(unit, target_occupancy, upc),
        })
    return presented


def _backend_band(_unit: Dict[str, Any]) -> str:
    return "Backend order"


def present_backend_actions(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Steps in the order the backend returned the rows. Nothing is sorted or dropped."""
    units = _walk_units(raw_items)
    _apply_planner_groups(units, _planner_groups(raw_items))
    occupancy = _walk_occupancy(raw_items, units, shelf_products)
    return _present_units(units, occupancy, _backend_band, shelf_products)


# The order and grouping copy the Android associate app, android-rebotics/features/rebotics_pog_reset:
# ActionListDomainMapper.toDomainModel (sort by action, keep STATE_IDLE, one row per id, a set aside
# card for every place_on_shelf_add_to_bay) and ActionListUiMapper.toUiModel (one remove per bay, shelf
# and UPC; identify and remove for all bays first, then each bay: set aside, fix in bay, pick from other
# bays, add items, restock). It follows the latest branch, dev/SI-2026.03.51-IR-HF-ALBT_KRCS_HARR, where a
# move to bay is its own "Pick from" card (ActionType.SetBay.PickFrom) after Fix in bay, and restock is its
# own card after Add items. With the action plan on (remote config irActionPlanEnabled) the app instead keeps
# the order the backend sent for every card except identify and remove (`plan_order`).
_PHONE_ROW_PRIORITY = {
    "set_aside": 0,
    "fix_position_fix_in_bay": 1,
    "fix_position_move_to_bay": 2,
    "place_on_shelf_add_to_bay": 3,
    "place_on_shelf_restock": 4,
}
# resolveActionType: the card type the phone gives each backend action.
_PHONE_TYPE_OF_ACTION = {
    "identify": "identify",
    "remove": "remove",
    "set_aside": "set_aside",
    "fix_position_move_to_bay": "pick_from",
    "fix_position_fix_in_bay": "fix_in_bay",
    "place_on_shelf_restock": "restock",
    "place_on_shelf_add_to_bay": "add_items",
}
_PHONE_TYPE_ORDER = {
    "identify": 0, "remove": 1, "set_aside": 2, "fix_in_bay": 3, "pick_from": 4, "add_items": 5, "restock": 6,
}
_PHONE_TYPE_NAME = {
    "identify": "Identify", "remove": "Remove", "set_aside": "Set aside", "fix_in_bay": "Fix in bay",
    "pick_from": "Pick from", "add_items": "Add items", "restock": "Restock",
}
# ActionTypeByName in declaration order; the app breaks ties on it.
_PHONE_ENUM_ORDER = [
    "identify", "remove", "set_bay", "move", "add", "set_aside", "fix_position_fix_in_bay",
    "fix_position_move_to_bay", "place_on_shelf_restock", "place_on_shelf_add_to_bay",
]
# getExpectedOrCurrentValue: these actions are filed at the expected position, every other at the current one.
_PHONE_FILED_AT_EXPECTED = {
    "fix_position_fix_in_bay", "fix_position_move_to_bay", "place_on_shelf_add_to_bay", "place_on_shelf_restock",
}
_ROLE_OF_ACTION = {
    "identify": "identify",
    "remove": "remove",
    "set_aside": "set_aside",
    "fix_position_move_to_bay": "move_to_bay",
    "fix_position_fix_in_bay": "fix_in_bay",
    "place_on_shelf_restock": "restock",
    "place_on_shelf_add_to_bay": "add_to_shelf",
}
_PHONE_TYPE_OF_ROLE = {
    "identify": "identify", "remove": "remove", "set_aside": "set_aside", "move_to_bay": "pick_from",
    "fix_in_bay": "fix_in_bay", "add_to_shelf": "add_items", "restock": "restock",
}
_MOBILE_DESTINATION_ROLES = {"move_to_bay", "fix_in_bay", "add_to_shelf", "restock"}


def _sort_num(value: Any, default: int = -1) -> int:
    """Bay, shelf, and position as the mobile app compares them. A missing number sorts first."""
    try:
        return int(value)
    except (TypeError, ValueError):
        digits = "".join(ch for ch in str(value if value is not None else "") if ch.isdigit())
        return int(digits) if digits else default


def _backend_card(row: Dict[str, Any]) -> str:
    """The card the backend already made from this row: set_aside, add_to_shelf, ... ; '' for a raw row.

    The backend lists a set aside and its put back as two rows with the same action id. They are two cards,
    so the id alone must not decide which one the phone keeps.
    """
    return str((row.get("ir_action_group") or {}).get("subhead") or "")


def _phone_action(row: Dict[str, Any]) -> str:
    """`expectedPosition?.action ?: currentPosition?.action`, the action the phone reads from a row."""
    expected = _position(row.get("expected_position")) or {}
    current = _position(row.get("current_position")) or {}
    action = expected.get("action")
    if action is None:
        action = current.get("action")
    return str(action or "").lower()


def _mobile_location(unit: Dict[str, Any]) -> Dict[str, Any]:
    """Where the mobile app files this step: the expected position for moves and placements, else the current one."""
    if unit["role"] in _MOBILE_DESTINATION_ROLES:
        return unit["expected"] or {}
    return unit["current"] or {}


def _phone_type(unit: Dict[str, Any]) -> str:
    return unit.get("phone_type") or _PHONE_TYPE_OF_ROLE.get(unit["role"], "")


def _mobile_band(unit: Dict[str, Any]) -> str:
    kind = _phone_type(unit)
    if kind in ("identify", "remove"):
        return f"All bays · {_PHONE_TYPE_NAME[kind]}"
    if not kind:
        return "Not shown on mobile"
    bay = _mobile_location(unit).get("bay") or "?"
    return f"Bay {bay} · {_PHONE_TYPE_NAME[kind]}"


def _is_handled(unit: Dict[str, Any]) -> bool:
    state = str(unit["row"].get("state") or "")
    return bool(state) and state != "STATE_IDLE"


def _phone_unit(origin: int, half: int, row: Dict[str, Any], role: str, enum: str) -> Dict[str, Any]:
    current = _location(_position(row.get("current_position")))
    expected = _location(_position(row.get("expected_position")))
    filed_raw = _position(row.get("expected_position" if enum in _PHONE_FILED_AT_EXPECTED else "current_position")) or {}
    filed = _location(filed_raw or None) or {}
    section = filed_raw.get("section_info") or {}
    return {
        "origin": origin,
        "half": half,
        "role": role,
        "raw_name": enum,
        "row": row,
        "current": current,
        "expected": expected,
        "source": _slot_key(current),
        "target": _slot_key(expected),
        "clears_source": role in ("remove", "set_aside", "move_to_bay", "fix_in_bay"),
        "rule_flags": _rule_flags(row),
        "place": _place(role, current, expected),
        "id": row.get("id"),
        "product": _product(row) or str(row.get("upc") or "") or "a product",
        "upc": str(row.get("displayed_upc") or row.get("upc") or ""),
        "phone_type": _PHONE_TYPE_OF_ACTION.get(enum) or ("set_aside" if role == "set_aside" else ""),
        "phone_bay": _sort_num(section.get("original_name")) if section.get("original_name") is not None else -1,
        "phone_shelf": _sort_num(filed.get("shelf")),
        "phone_position": _sort_num(filed.get("position")),
        "phone_enum": _PHONE_ENUM_ORDER.index(enum) if enum in _PHONE_ENUM_ORDER else len(_PHONE_ENUM_ORDER),
    }


def _phone_sort_key(unit: Dict[str, Any]) -> Tuple:
    kind = _PHONE_TYPE_ORDER.get(unit["phone_type"], 7)
    rest = (unit["phone_shelf"], unit["phone_position"], unit["phone_enum"], unit["seq"])
    if kind <= 1:
        return (0, kind, unit["phone_bay"]) + rest
    if unit.get("plan_order"):
        # Action plan: the app keeps the order the backend sent for every card after identify and remove.
        return (1, unit["origin"], unit["half"], unit["seq"])
    return (1, unit["phone_bay"], kind) + rest


def _is_fix_group_row(row: Dict[str, Any]) -> bool:
    """A row the backend files under Fix in bay (its group says so), even when it is a hold's set aside."""
    group = row.get("ir_action_group") or {}
    return str(group.get("subhead") or "").lower() == "fix_in_bay"


def _phone_units(
    raw_items: List[Dict[str, Any]],
    include_handled: bool = False,
    plan_order: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Steps in the order the associate app shows them, numbered, and the steps it leaves off.

    `include_handled` keeps finished rows (the app drops them) so a done task can still be replayed.
    `plan_order` is the app with the action plan on: every row after identify and remove is one card in the
    order the backend sent it (no sort, no repeated-id filter, no extra set aside card for an add to bay).
    """
    if plan_order:
        ordered = list(enumerate(raw_items))
    else:
        ordered = sorted(enumerate(raw_items), key=lambda pair: _PHONE_ROW_PRIORITY.get(_phone_action(pair[1]), len(_PHONE_ROW_PRIORITY)))
    copies: List[Dict[str, Any]] = []
    base: List[Dict[str, Any]] = []
    hidden: List[Dict[str, Any]] = []
    seen_ids: Dict[bool, set] = {True: set(), False: set()}
    for origin, row in ordered:
        action = _phone_action(row)
        plan_row = plan_order and action not in ("identify", "remove")
        handled = str(row.get("state") or "STATE_IDLE") != "STATE_IDLE"
        note = ""
        if handled and not include_handled:
            note = f"Already handled ({row.get('state')}). Mobile only lists actions still to do."
        elif not plan_row and row.get("id") is not None and (row.get("id"), _backend_card(row)) in seen_ids[handled]:
            note = "The same action id was already listed. Mobile keeps the first one."
        elif action not in _ROLE_OF_ACTION:
            note = "Mobile has no card for this action, so the associate never sees it."
        if row.get("id") is not None and not (handled and not include_handled):
            seen_ids[handled].add((row.get("id"), _backend_card(row)))
        units = []
        # A raw add-to-bay row is split here into its set aside and its put back. A row the backend already
        # split is one card, so it is not split again.
        if action == "place_on_shelf_add_to_bay" and not plan_row and not _backend_card(row):
            current_action = str((_position(row.get("current_position")) or {}).get("action") or "set_aside").lower()
            units.append(_phone_unit(origin, 0, row, "set_aside", current_action))
            units.append(_phone_unit(origin, 1, row, "add_to_shelf", action))
        else:
            units.append(_phone_unit(origin, 0, row, _ROLE_OF_ACTION.get(action, "other"), action))
        for unit in units:
            unit["on_mobile"] = not note
            unit["mobile_note"] = note
            unit["already_handled"] = handled
            unit["plan_order"] = plan_row
            if plan_row and _is_fix_group_row(row) and unit["role"] == "set_aside":
                unit["phone_type"] = "fix_in_bay"  # a hold's set aside inside a Fix in bay group
            if note:
                hidden.append(unit)
            else:
                (copies if unit["half"] == 0 and action == "place_on_shelf_add_to_bay" and not plan_row else base).append(unit)
    shown: List[Dict[str, Any]] = []
    removes_seen = set()
    for seq, unit in enumerate(copies + base):
        unit["seq"] = seq
        if unit["role"] == "remove":
            key = (
                (unit["current"] or {}).get("bay"), (unit["current"] or {}).get("shelf"),
                str(unit["row"].get("displayed_upc") or ""),
            )
            if key in removes_seen:
                unit["on_mobile"] = False
                unit["mobile_note"] = "Mobile lists one remove per bay, shelf and UPC, and this one repeats it."
                hidden.append(unit)
                continue
            removes_seen.add(key)
        shown.append(unit)
    shown.sort(key=_phone_sort_key)
    for index, unit in enumerate(shown, start=1):
        unit["index"] = index
    hidden.sort(key=lambda unit: (unit["origin"], unit["half"]))
    for index, unit in enumerate(hidden, start=1):
        unit["index"] = index
    return shown, hidden


def mobile_display_actions(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
    include_handled: bool = False,
    plan_order: bool = False,
) -> Dict[str, Any]:
    """Every action, in the order the Android associate app shows, plus the ones it hides.

    The order is applied to the steps. Rows are not rewritten. Occupancy is replayed
    in this order, because that is the order the associate reaches each destination.
    `include_handled` keeps finished actions in the list, flagged `already_handled`, so a
    task that is already done can still be checked against the phone order.
    """
    shown, hidden = _phone_units(raw_items, include_handled, plan_order)
    # The phone shows one card per action; the action's other facings ride on that card.
    repeats: Dict[Tuple[Any, str], int] = {}
    repeat_upcs: Dict[Tuple[Any, str], List[str]] = {}
    photo = _photo_upcs(shelf_products)
    for unit in hidden:
        if unit["mobile_note"].startswith("The same action id"):
            key = (unit["id"], unit["role"])
            repeats[key] = repeats.get(key, 0) + 1
            # A repeated row can carry another UPC. It is another facing of the same action, so the card moves it too.
            upc = _step_upc(unit, photo)[0]
            if upc and upc not in repeat_upcs.setdefault(key, []):
                repeat_upcs[key].append(upc)
    for unit in shown:
        unit["facings"] = 1 + repeats.get((unit["id"], unit["role"]), 0)
        own = _step_upc(unit, photo)[0]
        unit["facing_upcs"] = [upc for upc in repeat_upcs.get((unit["id"], unit["role"]), []) if upc != own]
    groups = _planner_groups(raw_items)
    _apply_planner_groups(shown, groups)
    _apply_planner_groups(hidden, groups)
    _pair_cart_steps(shown, hidden)
    _apply_cart_checks(shown)
    occupancy = _walk_occupancy(raw_items, shown, shelf_products)
    return {
        "order": "mobile",
        "phone_order": "plan" if plan_order else "latest",
        "summary": (
            "In the order the backend sent them: Identify for every bay, then Remove for every bay, "
            "then every other step as the backend listed it (action plan on)."
            if plan_order else
            "As the latest Android app lists them: Identify for every bay, then Remove for every bay, "
            "then each bay: Set aside, Fix in bay, Pick from other bays, Add items, then Restock."
        ),
        "steps": _present_units(shown, occupancy, _mobile_band, shelf_products),
        "hidden": _present_units(hidden, [None] * len(hidden), _mobile_band, shelf_products),
    }


def shelf_slots_from_backend_actions(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Build a read-only shelf map. It is not used to create or reorder actions.

    A position the rows mention that holds no product the rows name takes the
    product the before photo saw there, so a blocked destination shows its occupant.
    """
    slots: Dict[str, Dict[str, Any]] = {}
    for row in raw_items:
        product = _product(row) or str(row.get("displayed_upc") or row.get("upc") or "")
        row_id = row.get("id")
        fallback_name = product or (f"Unidentified Product (Action #{row_id})" if row_id is not None else "Occupied")
        for field, role in (("current_position", "current"), ("expected_position", "target")):
            location = _location(_position(row.get(field)))
            slot_id = _slot_id(location)
            if not slot_id or not location:
                continue
            slot = slots.setdefault(slot_id, {
                "id": slot_id,
                "bay": location["bay"],
                "shelf": location["shelf"],
                "position": str(location["position"]),
                "current": None,
                "target": None,
                "productTitle": product or fallback_name,
                "upc": str(row.get("displayed_upc") or row.get("upc") or ""),
            })
            if role == "current":
                slot["current"] = fallback_name or slot["current"]
            else:
                slot["target"] = fallback_name or slot["target"]
    if shelf_products:
        seen = {
            _slot_id({"bay": bay, "shelf": shelf, "position": position}): found
            for (bay, shelf, position), found in _initial_occupants(raw_items, shelf_products).items()
            if found.get("source") == "shelf_scan"
        }
        for slot_id, slot in slots.items():
            if not slot["current"] and slot_id in seen:
                slot["current"] = seen[slot_id]["product"]
    return list(slots.values())


def _finding(code: str, severity: str, title: str, message: str, row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "title": title,
        "message": message,
        "action_ids": [row.get("id")] if row.get("id") is not None else [],
        "index": row.get("_presentation_index"),
    }


def _mutual_blocks(
    units: List[Dict[str, Any]],
    occupants: Dict[SlotKey, Dict[str, Any]],
) -> List[List[Dict[str, Any]]]:
    """Groups of steps that trade places: each needs the next one's position to be emptied.

    The associate does these by hand as a swap, so they are not a block. A step the backend
    itself calls a swap or slide is left out because the backend names how that move is done.
    """
    waits_on: Dict[int, int] = {}
    for unit in units:
        if unit["role"] not in _FILL_ROLES or unit["role"] == "backend_shelf_move" or not unit["target"]:
            continue
        holder = occupants.get(unit["target"])
        if holder is None or _same_product(holder, unit):
            continue
        blocker = next(
            (
                other for other in units
                if other is not unit
                and other["source"] == unit["target"]
                and other.get("clears_source")
                and _same_product(other, holder)
            ),
            None,
        )
        if blocker:
            waits_on[unit["index"]] = blocker["index"]
    by_index = {unit["index"]: unit for unit in units}
    groups: List[List[Dict[str, Any]]] = []
    done: set = set()
    for start in waits_on:
        path: List[int] = []
        node = start
        while node in waits_on and node not in path and node not in done:
            path.append(node)
            node = waits_on[node]
        if node in path:
            groups.append([by_index[index] for index in path[path.index(node):]])
        done.update(path)
    return groups


def _place_words(key: Optional[SlotKey]) -> str:
    return f"Bay {key[0]}, Shelf {key[1]}, Position {key[2]}" if key else "no position"


def plan_flags(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
    plan_order: bool = False,
) -> Dict[str, Any]:
    """The plain rules, checked in the order the phone shows the steps and numbered by phone step.

    The associate works in the phone's order, so a place counts as taken only if it is still taken
    when the phone reaches the step.
    1. A product goes to a place where another product stands: an unidentified product nothing moves
       after it is identified, a product nothing takes away, one taken away only later, or one marked
       OK in the before photo with no action (it never leaves).
    2. A set aside whose product is put back in the same bay, unless it is a hold that makes room.
    3. A set aside that is never put back, or is picked up only after its bay is done (left in the cart).
    A pair or ring of moves that trade places is a swap, not a flag: it is listed as `swaps` for information.
    """
    steps = mobile_display_actions(raw_items, shelf_products, include_handled=True, plan_order=plan_order)["steps"]
    units = _phone_units(raw_items, include_handled=True, plan_order=plan_order)[0]
    swaps = []
    for group in _mutual_blocks(units, _initial_occupants(raw_items, shelf_products)):
        chain = [
            {
                "step": unit["index"], "id": unit["id"], "product": unit["product"],
                "from": _place_words(unit["source"]), "to": _place_words(unit["target"]),
            }
            for unit in group
        ]
        moves = "; ".join(f"{link['product']} ({link['from']} to {link['to']})" for link in chain)
        swaps.append({
            "steps": [link["step"] for link in chain],
            "chain": chain,
            "text": f"{len(chain)} products trade places, so this is a swap: {moves}.",
        })
    in_a_swap = {n for swap in swaps for n in swap["steps"]}

    never_cleared: List[Dict[str, Any]] = []
    unidentified: List[Dict[str, Any]] = []
    cleared_late: List[Dict[str, Any]] = []
    kept_ok: List[Dict[str, Any]] = []
    by_place: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for step in steps:
        occupancy = step.get("target_occupancy") or {}
        status = occupancy.get("status")
        # A swap is not a block, so its places are never reported as taken.
        if step["index"] in in_a_swap or status not in ("occupied", "occupied_cleared_later"):
            continue
        destination = step.get("toLocation") or {}
        place = f"Bay {destination.get('bay')}, Shelf {destination.get('shelf')}, Position {destination.get('position')}"
        bucket = "late" if status == "occupied_cleared_later" else {
            "unidentified": "unidentified", "marked_ok": "ok",
        }.get(occupancy.get("occupant_kind"), "never")
        key = (place, bucket)
        if key in by_place:
            by_place[key]["also_steps"].append(step["index"])
            continue
        who = occupancy.get("occupant_product") or "Another product"
        if occupancy.get("occupant_upc"):
            who = f"{who} (UPC {occupancy['occupant_upc']})"
        move = step.get("move") or {}
        pair = steps[move["pair_step"] - 1] if move.get("kind") == "put_back" and move.get("pair_step") else None
        if pair:
            picked = pair.get("fromLocation") or {}
            text = (
                f"{step['item']} is set aside at step {pair['index']} from Bay {picked.get('bay')}, "
                f"Shelf {picked.get('shelf')}, Position {picked.get('position')} and waits in the cart. "
                f"When step {step['index']} puts it back at {place}, {who} is still standing there."
            )
        else:
            text = f"{step['item']} goes to {place}, but {who} is standing there."
        planner_note = ""  # The latest app runs Pick from after Fix in bay, so there is no order note to add.
        if bucket == "late":
            text += f" It is only moved away at step {occupancy.get('cleared_at_step')}, after this step."
        else:
            text += f" {occupancy.get('occupant_note') or 'No action takes it away.'}"
        entry = {
            "step": step["index"], "id": step.get("id"), "product": step["item"], "place": place,
            "occupant": who, "occupant_kind": occupancy.get("occupant_kind"), "text": text, "also_steps": [],
        }
        if bucket == "late":
            entry["cleared_at_step"] = occupancy.get("cleared_at_step")
            entry["planner_note"] = planner_note
        if pair:
            entry["set_aside_step"] = pair["index"]
        by_place[key] = entry
        {"late": cleared_late, "ok": kept_ok, "never": never_cleared, "unidentified": unidentified}[bucket].append(entry)

    # A same-bay set aside is fine unless its put back finds the place still taken.
    same_bay: List[Dict[str, Any]] = []
    for step in steps:
        occupancy = step.get("target_occupancy") or {}
        planner = step.get("planner") or {}
        if (step.get("move") or {}).get("kind") != "put_back" or not planner or not occupancy.get("blocking"):
            continue
        earlier = next((e for e in same_bay if e["id"] is not None and e["id"] == step.get("id")), None)
        if earlier:
            earlier["also_steps"].append(step["index"])
            continue
        pick = step.get("fromLocation") or {}
        put = step.get("toLocation") or {}
        who = occupancy.get("occupant_product") or "another product"
        if occupancy.get("occupant_upc"):
            who = f"{who} (UPC {occupancy['occupant_upc']})"
        same_bay.append({
            "step": step["index"], "id": step.get("id"), "product": step["item"],
            "text": (
                f"{step['item']} is taken off Bay {pick.get('bay')}, Shelf {pick.get('shelf')}, Position {pick.get('position')} "
                f"to go back in the same bay at Shelf {put.get('shelf')}, Position {put.get('position')}, but when step "
                f"{step['index']} puts it back, {who} is still there. {planner.get('text') or ''}"
            ).strip(),
            "group": planner.get("group"),
            "group_steps": planner.get("steps") or [],
            "also_steps": [],
        })

    cart: Dict[str, List[Dict[str, Any]]] = {"SET_ASIDE_NOT_PUT_BACK": [], "LEFT_IN_CART": []}
    for step in steps:
        for flag in step.get("rule_flags") or []:
            if flag["code"] not in cart:
                continue
            listed = cart[flag["code"]]
            earlier = next((e for e in listed if e["id"] is not None and e["id"] == step.get("id")), None)
            if earlier:
                earlier["also_steps"].append(step["index"])
                continue
            listed.append({
                "step": step["index"], "id": step.get("id"), "product": step["item"],
                "text": flag.get("why") or flag["message"], "also_steps": [],
            })

    return {
        "order": "mobile",
        "occupied_destination": {
            "unidentified": unidentified, "never_cleared": never_cleared,
            "cleared_late": cleared_late, "marked_ok": kept_ok,
        },
        "same_bay_set_aside": same_bay,
        "set_aside_not_put_back": cart["SET_ASIDE_NOT_PUT_BACK"],
        "left_in_cart": cart["LEFT_IN_CART"],
        "swaps": swaps,
        "counts": {
            "occupied_unidentified": len(unidentified),
            "occupied_never_cleared": len(never_cleared),
            "occupied_cleared_late": len(cleared_late),
            "occupied_marked_ok": len(kept_ok),
            "same_bay_set_aside": len(same_bay),
            "set_aside_not_put_back": len(cart["SET_ASIDE_NOT_PUT_BACK"]),
            "left_in_cart": len(cart["LEFT_IN_CART"]),
            "swaps": len(swaps),
        },
    }


def validate_backend_shelf_actions(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[SlotKey, Dict[str, str]]] = None,
    plan_order: bool = False,
) -> Dict[str, Any]:
    """Report problems in the backend list, in its own order, without changing it."""
    findings: List[Dict[str, Any]] = []
    seen_ids: Dict[Any, int] = {}
    target_claims: Dict[SlotKey, List[Dict[str, Any]]] = {}

    annotated = []
    for index, row in enumerate(raw_items, start=1):
        copy = dict(row)
        copy["_presentation_index"] = index
        annotated.append(copy)

    for row in annotated:
        action = _action_name(row)
        action_id = row.get("id")
        if action_id is not None:
            seen_ids[action_id] = seen_ids.get(action_id, 0) + 1
        current = _location(_position(row.get("current_position")))
        expected = _location(_position(row.get("expected_position")))
        current_key = _slot_key(current)
        expected_key = _slot_key(expected)
        if current and current_key is None:
            findings.append(_finding(
                "MISSING_SOURCE_COORDINATES", "critical", "Source position is incomplete",
                f"{action} is missing a source bay, shelf, or position.", row,
            ))
        if expected and expected_key is None:
            findings.append(_finding(
                "MISSING_TARGET_COORDINATES", "critical", "Expected position is incomplete",
                f"{action} is missing an expected bay, shelf, or position.", row,
            ))
        same_place = bool(current_key and expected_key and current_key == expected_key)
        if same_place and "remove" not in action and "identify" not in action and not _is_restock(row):
            findings.append(_finding(
                "REDUNDANT_SAME_SLOT_MOVE", "critical", "Product already in place",
                f"{_product(row) or 'Product'} is already at {_slot_text(current)}.", row,
            ))
        if expected_key:
            target_claims.setdefault(expected_key, []).append(row)
        if action == "place_on_shelf_restock" and current_key and not same_place:
            findings.append(_finding(
                "INVALID_RESTOCK_SOURCE", "critical", "Restock includes a shelf source",
                "A restock row also names a current shelf position.", row,
            ))

    units = _walk_units(raw_items)
    _apply_planner_groups(units, _planner_groups(raw_items))
    held_count = sum(1 for unit in units if (unit.get("hold") or {}).get("role") == "pick")
    flags_by_row = {}
    for unit in units:
        flags_by_row.setdefault(unit["origin"], unit["rule_flags"])
    rule_counts = {code: 0 for code in RULES}
    backend_names = {"swap": 0, "slide": 0}
    for origin, row in enumerate(annotated):
        for flag in flags_by_row.get(origin, []):
            rule_counts[flag["code"]] += 1
            findings.append(_finding(flag["code"], "critical", flag["title"], flag["message"], row))
        names = " ".join(str((_position(row.get(field)) or {}).get("action") or "") for field in ("current_position", "expected_position"))
        names = f"{names} {row.get('action') or ''}".lower()
        for kind in backend_names:
            if kind in names:
                backend_names[kind] += 1

    for action_id, count in seen_ids.items():
        if count > 1:
            row = next(item for item in annotated if item.get("id") == action_id)
            findings.append(_finding(
                "DUPLICATE_ACTION", "warning", "Backend repeated an action",
                f"Action {action_id} appears {count} times. Each copy is shown.", row,
            ))

    for target, claimants in target_claims.items():
        unique_products = set()
        for crow in claimants:
            u_upc = str(crow.get("displayed_upc") or crow.get("upc") or "").strip()
            u_title = str(crow.get("product_title") or crow.get("product_name") or crow.get("product") or "").strip().lower()
            prod_key = u_upc if u_upc else (u_title if u_title and "unidentified" not in u_title else str(crow.get("id")))
            unique_products.add(prod_key)
        if len(unique_products) > 1:
            claimant_details = []
            for c_idx, crow in enumerate(claimants, start=1):
                c_src = _location(_position(crow.get("current_position")))
                c_id = crow.get("id")
                c_title = _product(crow) or f"Product (Action #{c_id})"
                c_upc = str(crow.get("displayed_upc") or crow.get("upc") or "")
                c_act = _action_name(crow)
                c_src_str = _slot_text(c_src) if c_src else "Backroom / Restock (No source shelf)"
                claimant_details.append({
                    "index": c_idx,
                    "id": c_id,
                    "product": c_title,
                    "upc": c_upc,
                    "action": c_act,
                    "source": c_src_str,
                    "target": f"Bay {target[0]}, Shelf {target[1]}, Position {target[2]}",
                })
            claimant_lines = "\n".join(
                f"• Product #{c['index']} (Action #{c['id']}): '{c['product']}' (UPC {c['upc'] or 'N/A'}) from {c['source']}"
                for c in claimant_details
            )
            target_str = f"Bay {target[0]}, Shelf {target[1]}, Position {target[2]}"
            f_item = _finding(
                "DUPLICATE_TARGET_SLOT", "critical", "Multiple products target one slot",
                f"{len(unique_products)} different products claim {target_str}:\n{claimant_lines}",
                claimants[0],
            )
            f_item["action_ids"] = [row.get("id") for row in claimants if row.get("id") is not None]
            f_item["target"] = target_str
            f_item["claimants"] = claimant_details
            findings.append(f_item)

    # Places are checked in the order the associate works, the phone's, and numbered by phone step.
    units = _phone_units(raw_items, include_handled=True, plan_order=plan_order)[0]
    occupancy = _walk_occupancy(raw_items, units, shelf_products)
    never_cleared = cleared_later = marked_ok = 0
    for unit, result in zip(units, occupancy):
        if not result or result["status"] not in ("occupied", "occupied_cleared_later"):
            continue
        if result.get("occupant_kind") == "marked_ok":
            marked_ok += 1
        flagged = dict(unit["row"])
        flagged["_presentation_index"] = unit["index"]
        target_str = f"Bay {unit['target'][0]}, Shelf {unit['target'][1]}, Position {unit['target'][2]}"
        occupant = result["occupant_product"] + (f" (UPC {result['occupant_upc']})" if result.get("occupant_upc") else "")
        who = f"Step {unit['index']} (Action {unit['id']}, {unit['product']})"
        if result["status"] == "occupied":
            never_cleared += 1
            item = _finding(
                "OCCUPIED_DESTINATION", "critical", "Destination is occupied and nothing clears it",
                f"{who} goes to {target_str}, but {occupant} is there and no step in the backend list moves or removes it. "
                f"{result['occupant_note']}",
                flagged,
            )
        else:
            cleared_later += 1
            item = _finding(
                "DESTINATION_CLEARED_LATER", "critical", "Destination is cleared after it is needed",
                f"{who} goes to {target_str} while {occupant} is still there. "
                f"It is only moved away at step {result['cleared_at_step']}, after this step.",
                flagged,
            )
            item["cleared_at_step"] = result["cleared_at_step"]
        item["target"] = target_str
        item["occupant_product"] = result["occupant_product"]
        item["occupant_upc"] = result.get("occupant_upc") or ""
        item["occupant_kind"] = result["occupant_kind"]
        item["occupant_note"] = result["occupant_note"]
        findings.append(item)

    # Products that trade places are a swap, not a finding.
    groups = _mutual_blocks(units, _initial_occupants(raw_items, shelf_products))

    orphans = [unit for unit in units if unit["role"] == "set_aside" and not unit["expected"]]
    for unit in orphans:
        findings.append(_finding(
            "SET_ASIDE_WITHOUT_PLACEMENT", "critical", "Set aside has no destination",
            f"Action {unit['id']} ({unit['product']}) picks the product up, "
            "and the backend gives no position to put it back. A product that goes nowhere must be a remove.",
            dict(unit["row"], _presentation_index=unit["index"]),
        ))

    critical = sum(1 for item in findings if item["severity"] == "critical")
    warnings = sum(1 for item in findings if item["severity"] == "warning")
    return {
        "state": "blocked" if critical else ("warning" if warnings else "pass"),
        "can_start": critical == 0,
        "critical_count": critical,
        "warning_count": warnings,
        "checks_run": 13,
        "sequence_check": {
            "order": "mobile",
            "blocked_destinations": never_cleared + cleared_later,
            "destination_never_cleared": never_cleared,
            "destination_cleared_later": cleared_later,
            "destination_marked_ok": marked_ok,
            "mutual_swaps": len(groups),
            "set_asides_without_placement": len(orphans),
            "occupancy_source": "action_rows_and_shelf_scan" if shelf_products else "action_rows",
        },
        "findings": findings,
        "rule_check": {
            "same_bay_set_aside": rule_counts["SAME_BAY_SET_ASIDE"],
            "same_bay_hold_for_room": held_count,
            "same_bay_move_not_fix_in_bay": rule_counts["SAME_BAY_MOVE_NOT_FIX_IN_BAY"],
            "fix_in_bay_across_bays": rule_counts["FIX_IN_BAY_ACROSS_BAYS"],
            "backend_swap_actions": backend_names["swap"],
            "backend_slide_actions": backend_names["slide"],
            "rows_breaking_rules": sum(rule_counts.values()),
        },
        "summary": (
            f"{critical} critical and {warnings} warning finding(s). The backend action list was not changed."
        ),
    }
