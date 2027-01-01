"""Assembler cells (Steve, Dec 29: "build reinforced plates here", then chose "Assembler here, fed now"): an
Assembler next to the player with a container on each input and one on the output, belted in, and the input
containers filled from the player's inventory and storage. Two-input parts work today, before there's a full line
for them; a line can be belted into an input container later. No model call.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

from .storage import FIRST_M

Call = Callable[..., dict[str, Any]]

# Assembler recipes (Satisfactory 1.0 standard recipes): product -> (inputs per minute, outputs per minute).
# Item names as the game writes them.
ASSEMBLER = {
    "Reinforced Iron Plate": ({"Iron Plate": 30, "Screws": 60}, 5),
    "Rotor": ({"Iron Rod": 20, "Screws": 100}, 4),
    "Modular Frame": ({"Reinforced Iron Plate": 3, "Iron Rod": 12}, 2),
    "Smart Plating": ({"Reinforced Iron Plate": 2, "Rotor": 2}, 2),
}
ASSEMBLE_RE = re.compile(r"^(?:please |can you |could you |let'?s )?(?:build|make|set up|put|place|add|start|create)"
                         r"(?: me| us)?(?: an?| some| the)? (.+?)(?: (?:line|setup|assembler|cell))?"
                         r"(?: (?:over )?here| near me| nearby)?(?: please)?[.!?]?$", re.I)
BOX_OUT_M = 9.0  # an input/output container's centre, out from the Assembler's port


def product_for(text: str) -> str | None:
    """'reinforeced plates' (Steve's spelling) -> 'Reinforced Iron Plate'; None if it isn't an Assembler part."""
    m = ASSEMBLE_RE.match(text.strip())
    if not m:
        return None
    said = m.group(1).lower().strip()
    names = {p.lower(): p for p in ASSEMBLER}
    names.update({"reinforced plate": "Reinforced Iron Plate", "reinforced plates": "Reinforced Iron Plate",
                  "rip": "Reinforced Iron Plate", "rips": "Reinforced Iron Plate", "rotors": "Rotor",
                  "modular frames": "Modular Frame", "frames": "Modular Frame", "smart plates": "Smart Plating"})
    hit = difflib.get_close_matches(said, list(names), n=1, cutoff=0.75)
    return names[hit[0]] if hit else None


def _yaw_facing(dx: float, dy: float) -> float:
    """The yaw that points a container's output (its local +y) along (dx, dy): local +y is (-sin, cos)."""
    return math.degrees(math.atan2(-dx, dy)) % 360


def _status(call: Call, x: float, y: float, z: float, r: float = 4.0) -> list[dict[str, Any]]:
    return call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=r, limit=20).get("machines", [])


def build_cell(call: Call, product: str, at: tuple[float, float, float] | None = None) -> dict[str, Any]:
    """Returns {"report": text} or {"error": text}. at: (x, y, facing) to build there instead of by the player."""
    if product not in ASSEMBLER:
        return {"error": f"I don't know an Assembler recipe for {product}"}
    ins, out_rate = ASSEMBLER[product]
    if at:
        me, facing = {"x": at[0] - math.cos(math.radians(at[2])) * (FIRST_M + 6),
                      "y": at[1] - math.sin(math.radians(at[2])) * (FIRST_M + 6)}, at[2]
    else:
        st = call("get_player_state")
        me = st.get("positionMeters")
        if not me:
            return {"error": "I can't see where you are"}
        facing = float(st.get("yawDegrees", 0.0))
    # 1. The Assembler, a little in front of the player (the first spot the game accepts).
    spot = None
    for turn in (0, 45, -45, 90, -90, 135, -135, 180):
        for d in (FIRST_M + 6, FIRST_M + 14):
            x = me["x"] + math.cos(math.radians(facing + turn)) * d
            y = me["y"] + math.sin(math.radians(facing + turn)) * d
            g = call("get_ground_z", x=x, y=y).get("groundZ_m")
            if g is None:
                continue
            r = call("build", query="Assembler", x=x, y=y, z=g, yaw=0, dry_run=True)
            if r.get("valid"):
                spot = (x, y, g)
                break
            if "locked" in str(r.get("error", "")).lower() or r.get("missing"):
                return {"error": f"I can't build an Assembler: {r.get('error')}"}
        if spot:
            break
    if not spot:
        return {"error": "I couldn't find room for an Assembler next to you"}
    built = call("build", query="Assembler", x=spot[0], y=spot[1], z=spot[2], yaw=0)
    if "error" in built:
        return {"error": f"building the Assembler failed: {built.get('reasons') or built['error']}"}
    a = next((m for m in _status(call, *spot, 6) if "Assembler" in m["class"]), None)
    if not a:
        return {"error": "the Assembler isn't there after building it"}
    call("set_recipe", x=a["x"], y=a["y"], z=a["z"], product=product, radius_m=2)
    a = next((m for m in _status(call, a["x"], a["y"], a["z"], 3) if "Assembler" in m["class"]), a)
    ports = [c for c in a.get("connections", [])]
    in_ports = [c for c in ports if c["dir"] == "in"]
    out_port = next((c for c in ports if c["dir"] == "out"), None)
    if len(in_ports) < 2 or not out_port:
        return {"error": "the Assembler's ports aren't where I expected"}

    # 2. A container out from each port, its near end facing the port; belt them in.
    centre = (a["x"], a["y"])
    problems: list[str] = []
    boxes: list[tuple[str, dict[str, Any]]] = []
    for k, c in enumerate(in_ports[:2] + [out_port]):
        # Straight out from the side the port is on (from the centre it came out diagonal for side-by-side inputs:
        # the box stood at an angle and the belt was "Invalid Conveyor Belt shape!").
        dx, dy = c["cx"] - centre[0], c["cy"] - centre[1]
        dx, dy = ((math.copysign(1.0, dx), 0.0) if abs(dx) > abs(dy) else (0.0, math.copysign(1.0, dy)))
        # Side by side input ports share a side of the Assembler: spread their boxes apart sideways.
        across = (c["cx"] - centre[0]) * -dy + (c["cy"] - centre[1]) * dx  # where the port sits along its side
        side = 0.0 if c is out_port else math.copysign(1.0, across or (-1.0 if k == 0 else 1.0))
        # An input box's output points at the Assembler; the output box's input does.
        yaw = _yaw_facing(-dx, -dy) if c is not out_port else _yaw_facing(dx, dy)
        r, bx, by, g = {"error": "no spot"}, 0.0, 0.0, 0.0
        for out_m in (BOX_OUT_M, BOX_OUT_M + 6, BOX_OUT_M + 12, BOX_OUT_M + 18):  # further out if in the way
            bx = c["cx"] + dx * out_m - dy * side
            by = c["cy"] + dy * out_m + dx * side
            g = call("get_ground_z", x=bx, y=by).get("groundZ_m", c["cz"] - 1)
            # A box's port is ~1 m over its floor; a belt 5 m long over a 1.7 m rise was "too steep" (by the
            # Space Elevator): further out until the belt is gentle enough.
            if abs(g + 1.0 - c["cz"]) > 0.2 * (out_m - 4.0) and out_m < BOX_OUT_M + 18:
                continue
            if call("build", query="Storage Container", x=bx, y=by, z=g, yaw=yaw, dry_run=True).get("valid"):
                r = call("build", query="Storage Container", x=bx, y=by, z=g, yaw=yaw)
                break
        if "error" in r:
            problems.append(f"container: {r.get('reasons') or r['error']}")
            continue
        box = next((m for m in _status(call, bx, by, g, 4) if "StorageContainer" in m["class"]), None)
        if not box:
            continue
        if c is out_port:
            o = c
            i = next((p for p in box["connections"] if p["dir"] == "in"), None)
        else:
            o = next((p for p in box["connections"] if p["dir"] == "out"), None)
            i = c
        b = call("build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"],
                 radius_m=1.5) if o and i else {"error": "no port"}
        if "built" not in b:
            problems.append(f"belt: {b.get('reasons') or b.get('error')}")
        boxes.append(("out" if c is out_port else "in", box))

    # 3. Fill the input boxes, one ingredient each (a machine takes any of its ingredients on any input port).
    filled: dict[str, int] = {}
    in_boxes = [b for kind, b in boxes if kind == "in"]
    inv = call("get_progress").get("inventory") or {}
    for (item, per_min), box in zip(ins.items(), in_boxes):
        if not inv.get(item):
            take = call("stash", take=[{"item": item, "count": per_min * 20}], radius_m=300)  # 20 minutes' worth
            inv = call("get_progress").get("inventory") or {}
        if not inv.get(item):
            problems.append(f"no {item} in your inventory or storage")
            continue
        keep = [i for i in inv if i != item]
        r = call("stash", near_x=box["x"], near_y=box["y"], near_z=box["z"], radius_m=2, keep=keep)
        filled[item] = int((r.get("moved") or {}).get(item, 0))
    text = (f"Built an Assembler making {product} ({out_rate:g}/min) with input boxes for "
            + " and ".join(ins) + " and an output box. Filled: "
            + (", ".join(f"{n} {i}" for i, n in filled.items()) or "nothing") + ".")
    if problems:
        text += " Problems: " + "; ".join(problems[:3]) + "."
    return {"report": text, "problems": problems, "filled": filled, "assembler": a,
            "outBox": next((b for kind, b in boxes if kind == "out"), None)}


# Only an order to make it. "transfer the automated wiring to the space elevator" once built this cell (Dec 31).
ELEVATOR_RE = re.compile(r"^(?:please |can you |could you |let'?s )?(?:build|make|produce|set up|start|supply|craft)\b.*"
                         r"(?:\bsmart plat\w*.*\belevator\b|\belevator\b.*\bsmart plat\w*)", re.I)


def elevator_cell(call: Call, product: str) -> dict[str, Any]:
    """'make smart plating for the space elevator': an Assembler cell beside the Space Elevator, its output box
    belted into a free Elevator input, its input boxes filled from the player's storage."""
    costs = (call("get_progress").get("elevator") or {}).get("cost") or []
    if costs and not any(c["item"] == product and c["paid"] < c["need"] for c in costs):
        return {"error": f"the Space Elevator doesn't need any more {product} for this phase, so I built nothing"}
    found = call("find_buildables", name="SpaceElevator", near_x=0, near_y=0, near_z=0, radius_m=100000, limit=1)
    el = (found.get("items") or [None])[0]
    if not el:
        return {"error": "there's no Space Elevator built yet"}
    ms = call("get_machine_status", near_x=el["x"], near_y=el["y"], near_z=el["z"], radius_m=3, limit=2,
              **{"class": "Elevator"}).get("machines", [])
    ins = [c for m in ms for c in m.get("connections", []) if c["dir"] == "in" and not c.get("connected")]
    if not ins:
        return {"error": "the Space Elevator has no free belt input"}
    best = None
    ins.sort(key=lambda c: c["cy"] - el["y"])  # the Assembler's output faces +y: south of the Elevator it faces it
    for port in ins:  # the input face nearest the base first; the cell stands 28 m out from it
        dx, dy = port["cx"] - el["x"], port["cy"] - el["y"]
        n = math.hypot(dx, dy) or 1.0
        spot = (port["cx"] + dx / n * 28.0, port["cy"] + dy / n * 28.0, math.degrees(math.atan2(-dy, -dx)))
        r = build_cell(call, product, at=spot)
        if "error" not in r:
            best = (port, r)
            break
    if not best:
        return {"error": "I couldn't find room for the Assembler beside the Space Elevator"}
    port, r = best
    box = r.get("outBox")
    o = next((c for c in (box or {}).get("connections", []) if c["dir"] == "out"), None)
    b = call("build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=port["cx"], to_y=port["cy"],
             to_z=port["cz"], radius_m=1.5) if o else {"error": "no output box"}
    note = (" Its output box is belted into the Space Elevator." if "built" in b
            else f" The belt into the Space Elevator failed: {b.get('reasons') or b.get('error')}.")
    return {**r, "report": r["report"] + note}


# ---- taking a cell down again (Dec 31, Steve: "remove the last line you built", a Smart Plating cell in the wrong place) ----

LAST = Path.home() / ".sfagent" / "cell_last.json"
REMOVE_RE = re.compile(r"^(?:please |can you |could you )?(?:tear down|take down|dismantle|remove|scrap|demolish|delete) (?:the |that |this |your )?"
                       r"(?:(last) (?:line|thing|assembler|cell|factory)(?: (?:that )?you(?:'ve| have)? (?:just )?(?:built|made))?"
                       r"|(?:([a-z ]+?) )?(?:assembler|cell)(?: (?:by|beside|at|near|next to) .+)?)[.!? ]*$", re.I)


def remember(r: dict[str, Any]) -> dict[str, Any]:
    """Note the cell just built, for "remove the last line you built"."""
    if a := r.get("assembler"):
        LAST.parent.mkdir(exist_ok=True)
        LAST.write_text(json.dumps({"x": a["x"], "y": a["y"], "z": a["z"], "time": time.time()}))
    return r


def last_cell() -> dict[str, float] | None:
    try:
        return json.loads(LAST.read_text())
    except (OSError, ValueError):
        return None


def cell_at(call: Call, x: float, y: float, z: float, radius: float, product: str | None = None) -> dict[str, Any] | None:
    """The nearest Assembler standing alone with its own boxes: every port on a box that nothing else is joined to.
    {"assembler", "product", "boxes", "belts": [their start points]}. An Assembler in a line never counts."""
    ms = call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=radius, limit=100, **{"class": "Assembler"}).get("machines", [])
    for a in sorted(ms, key=lambda m: math.dist((m["x"], m["y"], m["z"]), (x, y, z))):
        made = (a.get("recipeProducts") or [{}])[0].get("item")
        if "Assembler" not in a["class"] or (product and made != product):
            continue
        boxes, belts, alone = [], [], True
        for c in a.get("connections", []):
            p = c.get("peer")
            if not c.get("connected"):
                continue
            box = next((b for b in _status(call, p["x"], p["y"], p["z"], 1.5) if "StorageContainer" in b["class"]), None) if p else None
            far = "out" if c["dir"] == "in" else "in"  # the box's side toward the Assembler
            near = next((q for q in (box or {}).get("connections", []) if q["dir"] == far), None)
            if not near or p.get("belts") != 1 or any(q["dir"] != far and q.get("connected") for q in box["connections"]):
                alone = False
                break
            boxes.append(box)
            s = near if far == "out" else c
            belts.append((s["cx"], s["cy"], s["cz"]))
        if alone and boxes:
            return {"assembler": a, "product": made, "boxes": boxes, "belts": belts}
    return None


def remove_cell(call: Call, x: float, y: float, z: float) -> dict[str, Any]:
    """Take the cell there down piece by piece; what its boxes held and the refunds go into the storage containers,
    and the player keeps exactly what they carried."""
    from . import ask, supply, tidy
    cell = cell_at(call, x, y, z, 2.0)
    if not cell:
        return {"error": "I don't see an Assembler with only its own boxes there, so I left it standing"}
    call("save_game", name="MCP before cell removal")

    bag = tidy.PutBack(call, (x, y), {ask._at(b) for b in cell["boxes"]})
    for b in cell["boxes"]:
        items = supply.Counter()
        for st in call("list_storages", near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=1.5, limit=3).get("storages", []):
            for i in st.get("items", []):
                items[i["item"]] += int(i["count"])
        if items:
            call("stash", take=[{"item": i, "count": n} for i, n in items.items()], near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=1.5)
            bag.store()
    a = cell["assembler"]
    todo = ([(p, "ConveyorBelt") for p in cell["belts"]] + [((b["x"], b["y"], b["z"]), "StorageContainer") for b in cell["boxes"]]
            + [((a["x"], a["y"], a["z"]), "Assembler")])
    done = 0
    for p, name in todo:
        r = call("dismantle", x=p[0], y=p[1], z=p[2], radius_m=1.5, name=name)
        if "error" in r:
            bag.store()
            return {"error": f"took down {done} of {len(todo)} pieces, then the {name} at ({p[0]:.0f}, {p[1]:.0f}) wouldn't go: {r['error']}"}
        done += 1
        bag.store()
    call("save_game", name="MCP cell removed")  # a restart once loaded the save from before and brought the cell back
    return {"report": f"Took down the {cell['product']} Assembler, its {len(cell['boxes'])} boxes and {len(cell['belts'])} belts. " + bag.text()}
