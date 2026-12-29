"""'Rusty, expand this wire line into a cable line' (Steve, Dec 29): after the line's container (which keeps
working as a buffer), add a machine that makes the next product from what the box holds, and a new container for
it. Slopes are handled by trying a few heights so each short belt climbs gently. No model call.
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable

from .gamedata import MACHINE_NAMES, RECIPES
from .advisor import GAME_NAMES

Call = Callable[..., dict[str, Any]]

EXPAND_RE = re.compile(r"\b(?:expand|extend|turn|upgrade|convert|grow)\b.*?\b(?:into|to|with)\b(?: an?| some)? "
                       r"([a-z ]+?)(?: (?:line|setup|production))?(?: please)?[.!?]?$", re.I)
MACHINE_M = 12.0  # box output -> next machine's centre (its input 3 m nearer), and machine -> new box


def _game_item(product: str) -> str:
    return next((g for g, n in GAME_NAMES.items() if n == product), product)


def _status(call: Call, x: float, y: float, z: float, r: float) -> list[dict[str, Any]]:
    return call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=r, limit=40).get("machines", [])


def _place(call: Call, query: str, x: float, y: float, port_z: float, yaw: float) -> dict[str, Any]:
    """Build query at x,y facing yaw, as level with port_z as the ground allows (a little sunk is fine)."""
    for fz in [port_z - 1.0 + d for d in (0.0, 0.8, 1.6, 2.4, 3.2)] + [None]:
        a = {"query": query, "x": x, "y": y, "z": fz if fz is not None else port_z, "yaw": yaw}
        if fz is not None:
            a["flat_z"] = fz
        if call("build", **a, dry_run=True).get("valid"):
            return call("build", **a)
    return {"error": f"no room for a {query} there"}


def extend(call: Call, target: str) -> dict[str, Any]:
    """Returns {"report": text} or {"error": text}."""
    if target not in RECIPES:
        return {"error": f"I don't know how to make {target}"}
    cls, ins, outs = RECIPES[target]
    if len(ins) != 1:
        return {"error": f"{target} takes more than one input"}
    (src_item, need), = ins.items()
    src_game = _game_item(src_item)
    me = call("get_player_state").get("positionMeters")
    if not me:
        return {"error": "I can't see where you are"}
    # The container nearest the player that holds the input and has a free output.
    boxes = [m for m in _status(call, me["x"], me["y"], me["z"], 120)
             if "StorageContainer" in m["class"] and (m.get("storedItems") or {}).get(src_game)
             and any(c["dir"] == "out" and not c["connected"] for c in m["connections"])]
    if not boxes:
        return {"error": f"I don't see a container with {src_game} near you to build onto"}
    box = min(boxes, key=lambda m: math.dist((m["x"], m["y"]), (me["x"], me["y"])))
    o = next(c for c in box["connections"] if c["dir"] == "out")
    i = next(c for c in box["connections"] if c["dir"] == "in")
    dx, dy = o["cx"] - i["cx"], o["cy"] - i["cy"]
    n = math.hypot(dx, dy) or 1.0
    dx, dy = dx / n, dy / n
    yaw = math.degrees(math.atan2(-dx, dy)) % 360  # machines flow along their local +y: (-sin, cos)
    name = MACHINE_NAMES.get(cls, "Constructor")
    mx, my = o["cx"] + dx * MACHINE_M, o["cy"] + dy * MACHINE_M
    m = _place(call, name, mx, my, float(o["cz"]), yaw)
    if "error" in m:
        return {"error": f"{m['error']} (after the box at {round(box['x'])}, {round(box['y'])})"}
    call("set_recipe", x=mx, y=my, z=m["at"]["z"], product=target, radius_m=2)
    mach = min((x for x in _status(call, mx, my, m["at"]["z"], 4) if x["class"] == cls),
               key=lambda x: math.dist((x["x"], x["y"]), (mx, my)))
    mi = next(c for c in mach["connections"] if c["dir"] == "in")
    mo = next(c for c in mach["connections"] if c["dir"] == "out")
    bx, by = mx + dx * MACHINE_M, my + dy * MACHINE_M
    nb = _place(call, "Storage Container", bx, by, float(mo["cz"]), yaw)
    problems = []
    if "error" in nb:
        problems.append(nb["error"])
    b1 = call("build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=mi["cx"], to_y=mi["cy"], to_z=mi["cz"], radius_m=1)
    if "built" not in b1:
        problems.append(f"belt in: {b1.get('reasons') or b1.get('error')}")
    if "built" in nb:
        new_box = min((x for x in _status(call, bx, by, nb["at"]["z"], 4) if "StorageContainer" in x["class"]),
                      key=lambda x: math.dist((x["x"], x["y"]), (bx, by)))
        ni = next(c for c in new_box["connections"] if c["dir"] == "in")
        b2 = call("build_belt", from_x=mo["cx"], from_y=mo["cy"], from_z=mo["cz"], to_x=ni["cx"], to_y=ni["cy"], to_z=ni["cz"], radius_m=1)
        if "built" not in b2:
            problems.append(f"belt out: {b2.get('reasons') or b2.get('error')}")
    (made, rate), = outs.items()
    text = (f"Added a {name} making {made} (up to {rate:g}/min from {need:g} {src_game}/min) after the box at "
            f"({round(box['x'])}, {round(box['y'])}), and a new box for it. The old box keeps working as a buffer"
            + (f" ({box['storedItems'][src_game]} {src_game} in it now)." if box.get("storedItems") else "."))
    if problems:
        text += " Problems: " + "; ".join(problems) + "."
    return {"report": text, "problems": problems}
