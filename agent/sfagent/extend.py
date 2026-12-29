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


FLOOR_Q = "Foundation (1\u202fm)"
WALL_Q = "Basic Wall (4\u202fm)"


def _floor_under(call: Call, x: float, y: float, z: float) -> float | None:
    """The flat_z of the foundation floor a building at x,y,z stands on, if any (foundations are lightweight)."""
    near = [i for i in call("lightweight_list", x=x, y=y, radius_m=12).get("items", [])
            if "Foundation" in i.get("cls", "") and abs(i["z"] + 0.5 - z) < 1.0]
    return near[0]["z"] if near else None


def _extend_floor(call: Call, pts: list[tuple[float, float]], fz: float) -> int:
    """Foundations (8 m grid) under the given spots, level with an existing floor."""
    cells = {(math.floor(px / 8) * 8 + 4, math.floor(py / 8) * 8 + 4) for px, py in pts}
    have = {(i["x"], i["y"]) for px, py in pts
            for i in call("lightweight_list", x=px, y=py, radius_m=10).get("items", []) if "Foundation" in i.get("cls", "")}
    items = [{"query": "Foundation", "x": cx, "y": cy, "z": fz, "grid": 8, "flat_z": fz} for cx, cy in cells - have]
    r = call("build_many", items=items) if items else {"results": []}
    return sum(1 for x in r.get("results", []) if "built" in x)


def _box_at(call: Call, x: float, y: float, z: float) -> dict[str, Any] | None:
    boxes = [m for m in _status(call, x, y, z, 4) if "StorageContainer" in m["class"]]
    return min(boxes, key=lambda m: math.dist((m["x"], m["y"]), (x, y)), default=None)


def _fill(call: Call, box: dict[str, Any], item: str, count: int) -> int:
    """Put up to count of item into box: what the player carries, topped up from their storage (300 m)."""
    moved = 0
    for _ in range(4):
        inv = call("get_progress").get("inventory") or {}
        if inv.get(item, 0) < count - moved:
            call("stash", take=[{"item": item, "count": count - moved - inv.get(item, 0)}], radius_m=300)
            inv = call("get_progress").get("inventory") or {}
        if not inv.get(item):
            break
        r = call("stash", near_x=box["x"], near_y=box["y"], near_z=box["z"], radius_m=2, keep=[i for i in inv if i != item])
        got = int((r.get("moved") or {}).get(item, 0))
        moved += got
        if not got or moved >= count or r.get("left"):
            break
    return moved


def extend_assembler(call: Call, target: str, box: dict[str, Any], dx: float, dy: float, yaw: float) -> dict[str, Any]:
    """An Assembler after a line's box (Steve's plate line -> Reinforced Iron Plate, Dec 29): the box feeds one input,
    a second box beside it (filled from the player's storage) feeds the other, and a box takes the output. The
    floor the line stands on is extended under it."""
    from .assembly import ASSEMBLER
    ins, out_rate = ASSEMBLER[target]
    have = next((i for i in ins if (box.get("storedItems") or {}).get(i)), None)
    other = next((i for i in ins if i != have), None)
    if not have or not other:
        return {"error": f"the box by you doesn't hold any of {', '.join(ins)}"}
    o = next(c for c in box["connections"] if c["dir"] == "out")
    z = float(o["cz"]) - 1.0
    at = lambda u, v=0.0: (o["cx"] + dx * u - dy * v, o["cy"] + dy * u + dx * v)
    fz = _floor_under(call, box["x"], box["y"], box["z"])
    if fz is not None:  # the floor grows under the Assembler and its boxes
        _extend_floor(call, [at(u, v) for u in (4, 12, 20, 28, 34) for v in (-8, 0, 8)], fz)
    ax, ay = at(16.0)
    a = call("build", query="Assembler", x=ax, y=ay, z=z, yaw=yaw, **({"flat_z": z} if fz is not None else {}))
    if "error" in a:
        return {"error": f"no room for an Assembler after the box: {a.get('reasons') or a['error']}"}
    call("set_recipe", x=ax, y=ay, z=z, product=target, radius_m=3)
    asm = next(m for m in _status(call, ax, ay, z, 6) if "Assembler" in m["class"])
    a_in = sorted((c for c in asm["connections"] if c["dir"] == "in"), key=lambda c: math.dist((c["cx"], c["cy"]), (o["cx"], o["cy"])))
    a_out = next(c for c in asm["connections"] if c["dir"] == "out")
    problems = []
    # Second input box beside the first (whichever side is free), its output facing the same way.
    side_box = None
    for v in (8.0, -8.0):
        sx, sy = box["x"] - dy * v, box["y"] + dx * v
        if call("build", query="Storage Container", x=sx, y=sy, z=box["z"], yaw=yaw, flat_z=box["z"], dry_run=True).get("valid"):
            call("build", query="Storage Container", x=sx, y=sy, z=box["z"], yaw=yaw, flat_z=box["z"])
            side_box = _box_at(call, sx, sy, box["z"])
            break
    ox, oy = at(16.0 + 14.0)
    call("build", query="Storage Container", x=ox, y=oy, z=z, yaw=yaw, **({"flat_z": z} if fz is not None else {}))
    out_box = _box_at(call, ox, oy, z)

    def belt(frm, to, what):
        b = call("build_belt", from_x=frm["cx"], from_y=frm["cy"], from_z=frm["cz"], to_x=to["cx"], to_y=to["cy"], to_z=to["cz"], radius_m=1)
        if "built" not in b:
            problems.append(f"{what} belt: {b.get('reasons') or b.get('error')}")
    belt(o, a_in[0], have)
    if side_box:
        so = next(c for c in side_box["connections"] if c["dir"] == "out")
        belt(so, a_in[1], other)
    else:
        problems.append(f"no room for the {other} box")
    if out_box:
        belt(a_out, next(c for c in out_box["connections"] if c["dir"] == "in"), "output")
    filled = _fill(call, side_box, other, 12000) if side_box else 0
    text = (f"Added an Assembler making {target} ({out_rate:g}/min) after the {have} box, with a {other} box beside it "
            f"(filled {filled} from your storage) and an output box.")
    if problems:
        text += " Problems: " + "; ".join(problems) + "."
    return {"report": text, "problems": problems}


def walls(call: Call, x: float, y: float, radius_m: float = 80.0) -> dict[str, Any]:
    """Basic Walls (4 m) along the long sides of the foundation floor nearest x,y; the short ends stay open for the
    belts in and out. At yaw 0 a wall runs north-south (+-y); at 90 east-west."""
    cells = [i for i in call("lightweight_list", x=x, y=y, radius_m=radius_m).get("items", []) if "Foundation" in i.get("cls", "")]
    if not cells:
        return {"error": "there's no foundation floor here"}
    near = min(cells, key=lambda c: math.dist((c["x"], c["y"]), (x, y)))
    level = [c for c in cells if abs(c["z"] - near["z"]) < 0.3]
    xs, ys = {c["x"] for c in level}, {c["y"] for c in level}
    along_y = (max(ys) - min(ys)) >= (max(xs) - min(xs))  # the floor is longer north-south: walls on east and west
    items = []
    lines: dict[float, list[float]] = {}
    for c in level:
        lines.setdefault(c["y"] if along_y else c["x"], []).append(c["x"] if along_y else c["y"])
    top = near["z"] + 0.5
    for k, vals in lines.items():
        for e in (min(vals) - 4.0 + 0.5, max(vals) + 4.0 - 0.5):
            items.append({"query": WALL_Q, "x": e if along_y else k, "y": k if along_y else e, "z": top,
                          "yaw": 0 if along_y else 90, "flat_z": top})
    r = call("build_many", items=items)
    n = sum(1 for i in r.get("results", []) if "built" in i)
    return {"report": f"Built {n} walls along the long sides of the floor ({len(level)} foundations); the ends stay open for the belts."}


def extend(call: Call, target: str, near: tuple[float, float] | None = None) -> dict[str, Any]:
    """Returns {"report": text} or {"error": text}. near: the line to build onto ("... at (x, y)"), else the player."""
    from .assembly import ASSEMBLER
    spot = None
    if near:
        g = call("get_ground_z", x=near[0], y=near[1]).get("groundZ_m", 0.0)
        spot = {"x": near[0], "y": near[1], "z": g}
    if target in ASSEMBLER:
        me = spot or call("get_player_state").get("positionMeters")
        if not me:
            return {"error": "I can't see where you are"}
        ins, _ = ASSEMBLER[target]
        boxes = [m for m in _status(call, me["x"], me["y"], me["z"], 120)
                 if "StorageContainer" in m["class"] and any((m.get("storedItems") or {}).get(i) for i in ins)
                 and any(c["dir"] == "out" and not c["connected"] for c in m["connections"])
                 and any(c["dir"] == "in" and c["connected"] for c in m["connections"])]  # a line's box: fed by a belt
        if not boxes:
            return {"error": f"I don't see a line's box with {' or '.join(ins)} near you to build onto"}
        box = min(boxes, key=lambda m: math.dist((m["x"], m["y"]), (me["x"], me["y"])))
        o = next(c for c in box["connections"] if c["dir"] == "out")
        i = next(c for c in box["connections"] if c["dir"] == "in")
        dx, dy = o["cx"] - i["cx"], o["cy"] - i["cy"]
        n = math.hypot(dx, dy) or 1.0
        return extend_assembler(call, target, box, dx / n, dy / n, math.degrees(math.atan2(-dx / n, dy / n)) % 360)
    if target not in RECIPES:
        return {"error": f"I don't know how to make {target}"}
    cls, ins, outs = RECIPES[target]
    if len(ins) != 1:
        return {"error": f"{target} takes more than one input"}
    (src_item, need), = ins.items()
    src_game = _game_item(src_item)
    me = spot or call("get_player_state").get("positionMeters")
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
