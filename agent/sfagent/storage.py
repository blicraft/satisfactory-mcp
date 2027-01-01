"""'Rusty, put everything in storage': build enough Storage Containers in a row next to the player and move the
player's inventory into them (the mod's stash tool, like moving stacks across by hand). No model call."""
from __future__ import annotations

import math
import re
from typing import Any, Callable

Call = Callable[..., dict[str, Any]]

STASH_RE = re.compile(r"\b(?:stash|store|put (?:it |them |everything |my stuff |my (?:inventory|items) )?(?:away|in(?:to)? "
                      r"(?:the |some )?(?:storage|containers?|boxes))|storage containers?|empty my (?:inventory|backpack|pockets)|"
                      r"move everything|clear (?:out )?my (?:inventory|backpack))\b", re.I)
CONTAINER = "Storage Container"
SLOTS = 24        # a Storage Container holds 24 stacks
SPACING_M = 7.0   # containers are about 5 m x 4 m; 7 m apart leaves a walkway
FIRST_M = 10.0    # the row starts this far from the player


def containers_needed(used_slots: int) -> int:
    return max(1, math.ceil(used_slots / SLOTS))


def _row(call: Call, me: dict[str, float], yaw: float, n: int) -> list[tuple[float, float, float]] | None:
    """n spots in a row going away from the player at yaw where a container passes the game's checks."""
    spots = []
    dx, dy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    for k in range(n + 4):  # a blocked spot (a wall, a machine) is skipped, like a player stepping past it
        if len(spots) == n:
            break
        d = FIRST_M + k * SPACING_M
        x, y = me["x"] + dx * d, me["y"] + dy * d
        g = call("get_ground_z", x=x, y=y).get("groundZ_m")
        if g is None:
            continue
        r = call("build", query=CONTAINER, x=x, y=y, z=g, yaw=yaw + 90, dry_run=True)
        if "error" in r or r.get("valid") is False:
            continue
        spots.append((x, y, g))
    return spots if len(spots) == n else None


def put_away(call: Call, keep: list[str] | None = None, at: dict[str, float] | None = None) -> dict[str, Any]:
    """Returns {"report": text} or {"error": text}. at: {x, y, z, yaw} to put the containers there instead of by
    the player (Dec 30: a teardown's refunds go into containers by the old line, and the rebuild takes them)."""
    inv = call("get_player_inventory")
    if "error" in inv:
        return {"error": inv["error"]}
    used = int(inv.get("usedSlots", len(inv.get("items", []))))
    if used == 0:
        return {"report": "Your inventory is already empty."}
    n = containers_needed(used)
    st = call("get_player_state") if at is None else {"positionMeters": at, "yawDegrees": at.get("yaw", 0.0)}
    me = st.get("positionMeters")
    if not me:
        return {"error": "I can't see where you are"}
    facing = float(st.get("yawDegrees", 0.0))
    # Empty containers already near the player are used first (a player wouldn't build new ones next to them).
    near = call("list_storages", near_x=me["x"], near_y=me["y"], near_z=me["z"], radius_m=60, include_empty=True, limit=50)
    # ...but never one whose output feeds something: an emptied Assembler input box once got 213 Limestone.
    fed = {(round(m["x"]), round(m["y"])) for m in call("get_machine_status", near_x=me["x"], near_y=me["y"], near_z=me["z"],
                                                          radius_m=60, limit=80).get("machines", [])
           if "StorageContainer" in m["class"] and any(c["dir"] == "out" and c["connected"] for c in m.get("connections", []))}
    empty = [(b["x"], b["y"], b["z"]) for b in near.get("storages", [])
             if "StorageContainer" in b.get("class", "") and not b.get("items")
             and (round(b["x"]), round(b["y"])) not in fed][:n]
    n -= len(empty)
    if n == 0:
        return _fill(call, empty, [], keep)
    spots = None
    for turn in (0, 30, -30, 60, -60, 90, -90, 120, -120, 150, -150, 180):  # in front of the player first
        spots = _row(call, me, facing + turn, n)
        if spots:
            yaw = facing + turn
            break
    if not spots:
        return {"error": f"I couldn't find room for {n} storage container{'s' * (n > 1)} in a row next to you "
                         "(try a flatter spot or a foundation)"}
    # Build one at a time, so the game checks each against the last; a rejected spot moves on down the row.
    built: list[tuple[float, float, float]] = []
    dx, dy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    k, why = 0, ""
    while len(built) < n and k < n + 6:
        d = FIRST_M + k * SPACING_M
        k += 1
        x, y = me["x"] + dx * d, me["y"] + dy * d
        z = call("get_ground_z", x=x, y=y).get("groundZ_m")
        if z is None:
            continue
        r = call("build", query=CONTAINER, x=x, y=y, z=z, yaw=yaw + 90)
        if "error" in r:
            why = r.get("reasons") or r["error"]
            continue
        built.append((x, y, z))
    if not built and not empty:
        return {"error": f"building a storage container failed: {why}"}
    return _fill(call, empty, built, keep)


def _fill(call: Call, empty: list[tuple[float, float, float]], built: list[tuple[float, float, float]],
          keep: list[str] | None) -> dict[str, Any]:
    moved: dict[str, int] = {}
    left: dict[str, int] = {}
    for x, y, z in empty + built:  # one container at a time, so nothing lands in the player's other boxes
        r = call("stash", near_x=x, near_y=y, near_z=z, radius_m=4, keep=keep or [])
        if "error" in r:
            continue
        for i, k in (r.get("moved") or {}).items():
            moved[i] = moved.get(i, 0) + int(k)
        left = {i: int(k) for i, k in (r.get("left") or {}).items()}
    if not moved:
        return {"error": "I built the containers but couldn't move anything into them"}
    top = sorted(moved.items(), key=lambda kv: -kv[1])
    where = (empty + built)[0]
    text = ((f"Built {len(built)} storage container{'s' * (len(built) > 1)}" if built else "Used")
            + (f"{' and used' if built else ''} {len(empty)} empty one{'s' * (len(empty) > 1)} already there" if empty else "")
            + f" at ({round(where[0])}, {round(where[1])}) and moved {sum(moved.values())} items "
            f"({len(moved)} kinds: " + ", ".join(f"{k} {i}" for i, k in top[:6]) + (", ..." if len(top) > 6 else "") + ").")
    if left:
        text += " Still with you (didn't fit): " + ", ".join(f"{k} {i}" for i, k in left.items()) + "."
    return {"report": text, "built": len(built), "moved": moved, "left": left}


TAKE_RE = re.compile(r"^(?:please |can you |could you )?(?:(?:collect|get|grab|bring|fetch|take|give)(?: me| out)?|i need|i want|we need|(?:can|could) i (?:have|get)) "
                     r"(?:(\d+) (?:of )?(?:the |those |that )?|all (?:of )?(?:the |my |that |those |these |our )?|some (?:of )?(?:the |that |those )?|the |my |that |those |these )?([a-z][a-z .]*?)"
                     r"(?: (?:from|out of) (?:the |my )?(?:storage|containers?|boxes|box))?(?: (?:in|into|to) my (?:inventory|pockets?|hands|bag))?[.!?]?$", re.I)


def take_want(call: Call, text: str) -> dict[str, int] | None:
    """'collect wire' / 'get me 50 screws': {item: count} if it names something in the containers near the player
    (all of it when no count is given), else None so other orders ('collect from the miners') still work."""
    m = TAKE_RE.match(text.strip())
    if not m:
        return None
    from .advisor import STORE_M
    me = call("get_player_state").get("positionMeters")
    if not me:
        return None
    stored: dict[str, int] = {}
    for b in call("list_storages", near_x=me["x"], near_y=me["y"], near_z=me["z"], radius_m=STORE_M, limit=200).get("storages", []):
        if "StorageContainer" in b.get("class", ""):
            for it in b.get("items", []):
                stored[it["item"]] = stored.get(it["item"], 0) + int(it["count"])
    item = match_item(m.group(2), stored)
    if not item:
        return None
    return {item: min(int(m.group(1)), stored[item]) if m.group(1) else stored[item]}


def match_item(said: str, items) -> str | None:
    """'plates' -> 'Iron Plate' (Steve, Dec 29: "collect 200 plates" fetched nothing and collected ore instead).
    The full name first, then a name ending in what was said, the shortest one (Iron Plate before Reinforced Iron
    Plate: say "reinforced plates" for those)."""
    def norm(t: str) -> list[str]:
        return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in t.lower().replace(".", " ").split()]
    words = norm(said)
    if not words:
        return None
    named = {item: norm(item) for item in items}
    for item, ws in named.items():
        if ws == words:
            return item
    ends = [item for item, ws in named.items() if ws[-len(words):] == words]
    if not ends:  # 'reinforced plates': every word said is in the name, in order, the last one last
        ends = [item for item, ws in named.items() if ws[-1] == words[-1] and all(w in ws for w in words)]
    return min(ends, key=len) if ends else None
