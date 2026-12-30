"""Vertical bases (Steve, Dec 29: "rebuild these bases so that they build vertical and have smelters on the first
floor, leave room for a logistics hallway on each level").

A base here is one ore line: Miner -> smelters -> constructor stages, with boxes in between. Rusty takes the old
machines down (the Miner stays on its node; boxes that still hold items stay standing, since dismantling refunds into
the player's inventory and 12,000 Wire won't fit), then builds a tower next to the Miner:

    floor 1 (a foundation deck on the ground): the smelters
    floor 2, 3, ... (decks 12 m apart): one constructor stage each

Every deck has an 8 m logistics hallway along one edge. Items leave a floor through a box or a merger at the hallway
edge and go up a conveyor lift that stands just outside the deck, so no floor needs a hole. Floors flow in turn one
way and back (lifts alternate ends). Each floor has a power pole in the hallway, wired to the floor below.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Callable

from . import belts
from .macros import chain_for

Call = Callable[..., dict[str, Any]]

CELL = 8.0
FLOOR_H = 12.0  # a smelter stands ~9 m tall
HALL = 8.0  # the logistics hallway: one foundation wide
DECK_Q = "Foundation (1 m)"
POLE_Q = "Power Pole Mk.1"
BOX_Q = "Storage Container"
LIFT_Q = "Conveyor Lift Mk.1"
BELT_Q = "Conveyor Belt Mk.1"  # belts.set_tier(2) switches both
MACHINES = {"Smelter": "Smelter", "Constructor": "Constructor", "Assembler": "Assembler"}
QUERY = {"Build_SmelterMk1_C": "Smelter", "Build_ConstructorMk1_C": "Constructor", "Build_AssemblerMk1_C": "Assembler"}
PORT_IN = {"Smelter": 3.0, "Constructor": 3.0, "Assembler": 5.0}
PORT_OUT = {"Smelter": 2.0, "Constructor": 3.0, "Assembler": 5.0}
ROW = {"Smelter": 10.0, "Constructor": 11.0, "Assembler": 14.0}
MAX_PER_FLOOR = 3  # one splitter's worth
REBUILD_RE = re.compile(r"\b(?:re)?build\b.*\bvertical|\bvertical\b.*\b(?:base|tower|rebuild|build)|\bstack\b.*\bbase",
                        re.I)


# ---- what is there ----

def _key(m: dict[str, Any]) -> tuple[int, int, int]:
    return (round(m["x"]), round(m["y"]), round(m["z"]))


def survey(call: Call, x: float, y: float, radius: float = 60.0, upto: str | None = None) -> dict[str, Any] | None:
    """The ore line from the Miner nearest (x, y), found by following its belts (each connection's peer, from the
    mod): the machines per stage, its splitters/mergers, its boxes and its own belts. Nothing else nearby counts
    (Dec 29: "everything within 50 m" took down the Rotor's boxes and the start of the rods belt).
    {"refuse": why} when taking it down would cut something outside the line."""
    ms = call("get_machine_status", near_x=x, near_y=y, near_z=0, radius_m=radius, limit=100).get("machines", [])
    miners = [m for m in ms if "Miner" in m["class"]]
    if not miners:
        return None
    miner = min(miners, key=lambda m: math.dist((m["x"], m["y"]), (x, y)))
    out = next((c for c in miner.get("connections", []) if c["dir"] == "out"), None)
    if out is None or not out.get("connected"):
        return None
    if any("peer" not in c for m in ms for c in m.get("connections", []) if c.get("connected")):
        return {"refuse": "the mod is too old to follow belts (no peer on connections)"}
    by_key: dict[tuple[int, int, int], dict[str, Any]] = {}

    def node(peer: dict[str, Any]) -> dict[str, Any] | None:
        k = _key(peer)
        if k not in by_key:
            got = call("get_machine_status", near_x=peer["x"], near_y=peer["y"], near_z=peer["z"], radius_m=1.0,
                       limit=3).get("machines", [])
            hit = min(got, key=lambda m: math.dist((m["x"], m["y"], m["z"]), (peer["x"], peer["y"], peer["z"])),
                      default=None)
            if hit is None:
                return None
            by_key[k] = hit
        return by_key[k]

    line: dict[tuple[int, int, int], dict[str, Any]] = {}
    keep: dict[str, Any] | None = None
    todo = [c["peer"] for c in miner["connections"] if c["dir"] == "out" and c.get("peer")]
    while todo:
        m = node(todo.pop())
        if m is None or _key(m) in line:
            continue
        cls = m["class"]
        if not (cls in QUERY or "ConveyorAttachment" in cls or "StorageContainer" in cls):
            return {"refuse": f"the line runs into a {cls.replace('Build_', '').replace('_C', '')}, which I won't take down"}
        line[_key(m)] = m
        if "StorageContainer" in cls:  # go on past a box only into the line's next machines
            peers = [c["peer"] for c in m["connections"] if c["dir"] == "out" and c.get("peer")]
            nxt = [node(p) for p in peers]
            allowed = set(chain_for(upto) or [upto]) if upto else None  # "only up to plates": a box feeding later stages is kept
            if any(n is None or n["class"] not in QUERY
                   or (allowed and (n.get("recipeProducts") or [{}])[0].get("item") not in allowed) for n in nxt):
                # Dec 30: it feeds something outside (a long belt to another line): keep this box and what it feeds,
                # and belt the tower's output back into it. Only the line's end box may do this (checked below).
                if keep is not None:
                    return {"refuse": "two of its boxes feed things outside the line"}
                keep = m
                continue
            todo += peers
        else:
            todo += [c["peer"] for c in m["connections"] if c["dir"] == "out" and c.get("peer")]
    # Nothing outside may feed into the line (another line merging in, a box topping it up).
    mk = _key(miner)
    for m in line.values():
        for c in m["connections"]:
            if c["dir"] == "in" and c.get("peer") and _key(c["peer"]) not in line and _key(c["peer"]) != mk:
                return {"refuse": f"something outside the line feeds into it at ({m['x']:.0f}, {m['y']:.0f})"}
    prods: dict[str, list[dict[str, Any]]] = {}
    for m in line.values():
        if m["class"] in QUERY and m.get("recipeProducts"):
            prods.setdefault(m["recipeProducts"][0]["item"], []).append(m)
    chain = max((chain_for(p) or [] for p in prods), key=len, default=[])
    if not chain or any(p not in prods for p in chain) or len(prods) != len(chain):
        return {"refuse": "its machines don't make one chain from the ore (" + ", ".join(prods) + ")"}
    if any(len(prods[p]) > MAX_PER_FLOOR for p in chain):
        return {"refuse": f"a stage has more than {MAX_PER_FLOOR} machines; I can't split a stage over floors yet"}
    boxes = [m for m in line.values() if "StorageContainer" in m["class"]]
    after: dict[str, dict[str, Any]] = {}
    for b in boxes:  # which stage a box sits after: what feeds it
        src = next((c["peer"] for c in b["connections"] if c["dir"] == "in" and c.get("peer")), None)
        seen, feeder = set(), by_key.get(_key(src)) if src else None
        while feeder is not None and feeder["class"] not in QUERY and _key(feeder) not in seen:
            seen.add(_key(feeder))
            up = next((c["peer"] for c in feeder["connections"] if c["dir"] == "in" and c.get("peer")), None)
            feeder = by_key.get(_key(up)) if up else None
        if feeder is not None and feeder.get("recipeProducts"):
            after[feeder["recipeProducts"][0]["item"]] = b
    if keep is not None and after.get(chain[-1]) is not keep:
        return {"refuse": f"its box at ({keep['x']:.0f}, {keep['y']:.0f}) feeds something outside the line, and it "
                          "isn't the line's last box, so a rebuild would cut that off"}
    if keep is not None:
        boxes = [b for b in boxes if b is not keep]
        after[chain[-1]] = None  # the tower ends in a merger belted into the kept box, not a new box
    joints = [m for m in line.values() if "ConveyorAttachment" in m["class"]]
    # Its own belts: each starts at an output of the Miner or of a piece of the line (a belt's location is its start).
    outs = [c for m in [miner, *line.values()] if m is not keep  # Dec 30: the kept box's own belt out (to the RIP
            for c in m.get("connections", []) if c["dir"] == "out" and c.get("connected")]  # Assembler) was taken down
    found = call("find_buildables", name="ConveyorBelt", near_x=miner["x"], near_y=miner["y"], near_z=miner["z"],
                 radius_m=radius + 60, limit=400)
    belt_starts = [i for i in found.get("items", []) if "ConveyorBelt" in i["class"]
                   and any(math.dist((i["x"], i["y"], i["z"]), (c["cx"], c["cy"], c["cz"])) < 1.0 for c in outs)]
    lifts = call("find_buildables", name="ConveyorLift", near_x=miner["x"], near_y=miner["y"], near_z=miner["z"],
                 radius_m=radius + 60, limit=200).get("items", [])
    lifts = [i for i in lifts if any(math.dist((i["x"], i["y"]), (c["cx"], c["cy"])) < 4.0 and abs(i["z"] - c["cz"]) < 2.5
                                     for c in outs)]  # a tower's lifts stand on its floors' outputs (the game moves them ~2 m)
    return {"lifts": lifts, "miner": miner, "minerOut": out, "chain": chain, "stages": [prods[p] for p in chain],
            "boxAfter": {p: after.get(p) for p in chain}, "boxes": boxes, "joints": joints, "belts": belt_starts,
            "keep": keep}


def _held(box: dict[str, Any]) -> int:
    return sum((box.get("storedItems") or {}).values())


def teardown(call: Call, base: dict[str, Any]) -> dict[str, Any]:
    """Take the old line down, each piece by its own spot: belts, splitters/mergers, machines; boxes only if empty.
    The Miner stays on its node."""
    gone, kept, problems = 0, [], []
    # Steve (Dec 30): "when I ask for large rebuilds like this I expect rusty to dismantle everything, put it in
    # containers and rebuild from those resources". A full inventory refused every dismantle ("no room for the
    # refund"); forcing threw the refund away. Now the inventory goes into containers by the old line and the
    # dismantle is tried again; the rebuild takes from those containers (salvage_take).
    call = Salvage(call, base["miner"])
    for b in base["belts"]:
        r = call("dismantle", x=b["x"], y=b["y"], z=b["z"], radius_m=0.6, name="ConveyorBelt")
        gone += 1 if r.get("dismantled") else 0
        if not r.get("dismantled"):
            problems.append(f"belt at ({b['x']:.0f}, {b['y']:.0f}): {r.get('error')}")
    for li in base.get("lifts", []):
        r = call("dismantle", x=li["x"], y=li["y"], z=li["z"], radius_m=1.0, name="ConveyorLift")
        gone += 1 if r.get("dismantled") else 0
    for j in base["joints"]:
        r = call("dismantle", x=j["x"], y=j["y"], z=j["z"], radius_m=1.0, name="ConveyorAttachment")
        gone += 1 if r.get("dismantled") else 0
    for stage in base["stages"]:
        for m in stage:
            r = call("dismantle", x=m["x"], y=m["y"], z=m["z"], radius_m=1.5, name=m["class"].replace("Build_", "")[:-2])
            gone += 1 if r.get("dismantled") else 0
            if not r.get("dismantled"):
                problems.append(f"{QUERY[m['class']]} at ({m['x']:.0f}, {m['y']:.0f}): {r.get('error')}")
    for b in base["boxes"]:
        if _held(b):
            kept.append(b)
            continue
        r = call("dismantle", x=b["x"], y=b["y"], z=b["z"], radius_m=1.5, name="StorageContainer")
        gone += 1 if r.get("dismantled") else 0
    return {"removed": gone, "keptBoxes": kept, "problems": problems, "salvage": call.boxes}


class Salvage:
    """call() that, when a dismantle has no room for its refund, puts the inventory into storage containers by
    `near` and tries again (never forced: a forced Miner removal broke its node)."""

    def __init__(self, call: Call, near: dict[str, Any]) -> None:
        self._call, self.near, self.boxes = call, near, []

    def __call__(self, tool: str, **kw: Any) -> dict[str, Any]:
        r = self._call(tool, **kw)
        if tool == "dismantle" and "no room for the refund" in str(r.get("error", "")):
            from .storage import put_away
            at = {"x": self.near["x"] + 10.0, "y": self.near["y"] + 10.0, "z": self.near["z"], "yaw": 0.0}
            p = put_away(self._call, at=at)
            if "error" not in p:
                self.boxes.append(at)
                r = self._call(tool, **kw)
        return r


def salvage_take(call: Call, boxes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Before the rebuild: back into the inventory from the salvage containers, unless building is free (No Build
    Cost), in which case they stay put for Steve."""
    if not boxes or (call("get_progress").get("gameSettings") or {}).get("noBuildCost"):
        return None
    items: dict[str, int] = {}
    for b in boxes:
        for st in call("list_storages", near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=25, limit=20).get("storages", []):
            for it in st.get("items", []):
                items[it["item"]] = items.get(it["item"], 0) + int(it["count"])
    if not items:
        return None
    b = boxes[0]
    return call("stash", take=[{"item": k, "count": v} for k, v in items.items()], near_x=b["x"], near_y=b["y"],
                near_z=b["z"], radius_m=30)


# ---- the tower ----

class Frame:
    """Deck coordinates: u along the floor (away from the Miner), v across it (the hallway is v in [0, 8])."""

    def __init__(self, ox: float, oy: float, u: tuple[float, float], v: tuple[float, float]) -> None:
        self.ox, self.oy, self.u, self.v = ox, oy, u, v

    def xy(self, u: float, v: float) -> tuple[float, float]:
        return (self.ox + self.u[0] * u + self.v[0] * v, self.oy + self.u[1] * u + self.v[1] * v)

    def yaw(self, d: tuple[float, float]) -> float:
        """World yaw of a direction given in deck terms (du, dv)."""
        wx, wy = self.u[0] * d[0] + self.v[0] * d[1], self.u[1] * d[0] + self.v[1] * d[1]
        return math.degrees(math.atan2(wy, wx)) % 360


def plan_floors(chain: list[str], counts: list[int], classes: list[str], boxes: dict[str, bool]) -> list[dict[str, Any]]:
    """One floor per stage. Floor k flows +u when k is even, -u when odd. Positions are along the floor (0 at the
    start end) and get mirrored for -u floors by the builder."""
    floors = []
    for k, (prod, n, cls) in enumerate(zip(chain, counts, classes)):
        # Machines sit mid-tile: aimed at a seam between two floor tiles, a floor-2 Constructor fell through
        # to floor 1 (u 16 and 24 were seams; 20 isn't).
        u_s = 16.0 - PORT_IN[cls]  # splitter row (machine centre at u 20)
        u_m = u_s + 4.0 + PORT_IN[cls]
        u_g = u_m + PORT_OUT[cls] + 4.0  # merger row
        vs = [HALL + 6.0 + i * ROW[cls] for i in range(n)]
        vs = [v + 1.0 if v % CELL == 0 else v for v in vs]  # Dec 30: Smelter rows (10 m) put the 2nd on a seam (fell through)
        floors.append({"product": prod, "class": cls, "n": n, "uS": u_s, "uM": u_m, "uG": u_g, "uO": u_g if n > 1 else 30.0,  # a merger row ends straight into the box (3 m off was too tight)
                       "vs": vs, "box": boxes.get(prod, False), "last": k == len(chain) - 1})
    return floors


def deck_size(floors: list[dict[str, Any]]) -> tuple[int, int]:
    """Cells along (u) and across (v)."""
    width = max(f["vs"][-1] for f in floors) + 6.0
    return 5, max(2, math.ceil(width / CELL))


class Builder:
    def __init__(self, call: Call, frame: Frame, z1: float) -> None:
        self.call, self.f, self.z1 = call, frame, z1
        self.problems: list[str] = []
        self.pieces: list[tuple[str, str, dict[str, float]]] = []  # (kind, dismantle name, where) to take it down
        self.counts = {"foundations": 0, "machines": 0, "belts": 0, "lifts": 0, "boxes": 0, "poles": 0}

    def note(self, what: str, r: dict[str, Any]) -> bool:
        if "built" in r:
            return True
        self.problems.append(f"{what}: {r.get('reasons') or r.get('error')}")
        return False

    def deck(self, k: int, nu: int, nv: int, pad: list[list[float]] | None = None) -> None:
        top = self.z1 + k * FLOOR_H
        items = []
        c = self.f.xy(nu * CELL / 2, nv * CELL / 2)
        have = [(t["x"], t["y"]) for t in self.call("lightweight_list", x=c[0], y=c[1], radius_m=math.hypot(nu, nv) * CELL / 2 + 4)
                .get("items", []) if abs(t["z"] - (top - 0.5)) < 0.4]  # a resumed build: floor already there
        for i in range(nu):
            for j in range(nv):
                x, y = self.f.xy(i * CELL + CELL / 2, j * CELL + CELL / 2)
                if k == 0 and pad and any(abs(px - x) < 3 and abs(py - y) < 3 for px, py in pad):
                    continue  # the old pad's tile is floor 1 here
                if any(abs(hx - x) < 1 and abs(hy - y) < 1 for hx, hy in have):
                    continue
                items.append({"query": DECK_Q, "x": x, "y": y, "z": top - 0.5, "flat_z": top - 0.5, "at_z": True})
        r = self.call("build_many", items=items)
        self.counts["foundations"] += int(r.get("built", 0))
        for res in r.get("results", []):
            if "built" in res and res.get("at"):
                self.pieces.append(("tile", "", res["at"]))
            if "built" not in res:
                self.problems.append(f"floor {k + 1}: {res.get('reasons') or res.get('error')}")

    def put(self, query: str, u: float, v: float, z: float, face: tuple[float, float], kind: str,
            attach: bool = False) -> dict[str, Any] | None:
        x, y = self.f.xy(u, v)
        yaw = self.f.yaw(face) if attach else (self.f.yaw(face) - 90.0) % 360  # machines flow along their +y
        args = {"query": query, "x": x, "y": y, "z": z, "yaw": yaw, "at_z": True}
        if attach:
            args["snap"] = False
        r = self.call("build", **args)
        if not self.note(f"{query} at ({x:.0f}, {y:.0f})", r):
            return None
        self.counts[kind] += 1
        at = r.get("at") or {"x": x, "y": y, "z": z}
        self.pieces.append((kind, str(r["built"]).replace("Build_", "").replace("_C", ""), at))
        if kind == "poles":
            return at
        ms = self.call("get_machine_status", near_x=at["x"], near_y=at["y"], near_z=at["z"], radius_m=2.5,
                       limit=5).get("machines", [])
        return min(ms, key=lambda m: math.dist((m["x"], m["y"], m["z"]), (at["x"], at["y"], at["z"])), default=None)

    def belt(self, a: dict[str, float], b: dict[str, float]) -> bool:
        r = self.call("build_belt", query=BELT_Q, from_x=a["cx"], from_y=a["cy"], from_z=a["cz"], to_x=b["cx"], to_y=b["cy"],
                      to_z=b["cz"], radius_m=1.0)
        if self.note(f"belt to ({b['cx']:.0f}, {b['cy']:.0f})", r):
            self.counts["belts"] += 1
            self.pieces.append(("belt", "ConveyorBelt", {"x": a["cx"], "y": a["cy"], "z": a["cz"]}))
            return True
        return False

    def lift_up(self, port: dict[str, float], to_z: float) -> dict[str, float] | None:
        # top_turn 180: the top opens back over the floor (it faced out, like the bottom, and no belt could turn)
        r = self.call("build", query=LIFT_Q, x=port["cx"], y=port["cy"], z=port["cz"], top_z=to_z,
                      top_turn=getattr(self, "top_turn", 180))  # the steel tower needs 90: top facing onto the deck
        if not self.note("lift", r):
            return None
        self.counts["lifts"] += 1
        self.pieces.append(("lift", "ConveyorLift", r["at"]))
        top = float(r.get("liftBaseZ", port["cz"])) + float(r.get("liftHeight", 0))
        return {"cx": r["at"]["x"], "cy": r["at"]["y"], "cz": top}  # its top opening (build_belt finds it there)


def _free(m: dict[str, Any] | None, d: str) -> list[dict[str, Any]]:
    return [c for c in (m or {}).get("connections", []) if c["dir"] == d and not c.get("connected")]


def _near(cs: list[dict[str, Any]], to: dict[str, Any]) -> dict[str, Any] | None:
    return min(cs, key=lambda c: math.dist((c["cx"], c["cy"]), (to["cx"], to["cy"])), default=None)


def _frame(base: dict[str, Any], side: int) -> Frame:
    miner, out = base["miner"], base["minerOut"]
    ux, uy = out["cx"] - miner["x"], out["cy"] - miner["y"]
    n = math.hypot(ux, uy) or 1.0
    u = (round(ux / n), round(uy / n))  # floors run on from the Miner, on the world grid
    v = (-u[1] * side, u[0] * side)

    def edge(p: float, d: int) -> float:  # the deck's start: the first grid line 2 m past the Miner's output
        return (math.ceil if d > 0 else math.floor)((p + 2.0 * d) / CELL) * CELL
    ou = edge(out["cx"] if u[0] else out["cy"], u[0] or u[1])
    ov = round((out["cy"] if u[0] else out["cx"]) / CELL) * CELL  # the hallway edge on the output's line
    return Frame(*((ou, ov) if u[0] else (ov, ou)), u, v)


def _floors(base: dict[str, Any]) -> list[dict[str, Any]]:
    classes = [QUERY[s[0]["class"]] for s in base["stages"]]
    counts = [min(len(s), MAX_PER_FLOOR) for s in base["stages"]]
    return plan_floors(base["chain"], counts, classes, {p: b is not None for p, b in base["boxAfter"].items()})


def _clear_box(call: Call, f: "Frame", i: dict[str, Any], base: dict[str, Any]) -> bool:
    """A loose box (nothing belted to it, e.g. one Rusty filled from Steve's inventory, Dec 30) standing well clear
    of every machine, splitter, merger and belt row the tower will have, and of the hallway: it may stay."""
    if "StorageContainer" not in i["class"]:
        return False
    got = call("get_machine_status", near_x=i["x"], near_y=i["y"], near_z=i["z"], radius_m=1.5, limit=1).get("machines", [])
    if not got or any(c.get("connected") for c in got[0].get("connections", [])):
        return False
    du, dv = i["x"] - f.ox, i["y"] - f.oy
    u, v = du * f.u[0] + dv * f.u[1], du * f.v[0] + dv * f.v[1]
    L = deck_size(_floors(base))[0] * CELL
    for k, fl in enumerate(_floors(base)):
        us = [fl["uS"], fl["uM"], fl["uG"], fl["uO"]]
        us += [L - x for x in us] if k % 2 else []
        if any(math.dist((u, v), (uu, vv)) < 7.0 for uu in us for vv in fl["vs"]):
            return False
    o = base["minerOut"]
    vo = (o["cx"] - f.ox) * f.v[0] + (o["cy"] - f.oy) * f.v[1]
    return v > HALL + 2.0 and math.dist((u, v), (0.0, vo)) > 8.0  # not in the hallway or the Miner's belt's way


def site(call: Call, base: dict[str, Any]) -> dict[str, Any]:
    """Where the tower goes, chosen BEFORE anything is taken down: the side of the Miner's output with nothing
    standing in the way (other machines, belts, foundations; the line's own pieces will be gone) and no rock coming
    up through floor 1 (by the HUB a Smelter didn't fit; a rock spire once ran through two floors).
    {"side", "z1", "nu", "nv"} or {"refuse": why}."""
    nu, nv = deck_size(_floors(base))
    own = {_key(m) for m in [*base["boxes"], *base["joints"], *(m for st in base["stages"] for m in st)]}
    own_belts = {(round(b["x"]), round(b["y"])) for b in base["belts"]}
    out = base["minerOut"]
    best = None
    for side in (1, -1):
        f = _frame(base, side)
        (ax, ay), (bx, by) = f.xy(-2, -4), f.xy(nu * CELL + 2, nv * CELL + 2)  # the lifts stand just off the edge
        x0, x1, y0, y1 = min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)
        g = call("ground_grid", x0=x0, y0=y0, x1=x1, y1=y1, step_m=2.0)
        mine = [(m["x"], m["y"]) for m in [*base["boxes"], *base["joints"], *(m for st in base["stages"] for m in st)]]
        nx_, st_ = g.get("nx", 1), g.get("step", 2.0)
        ground = sorted(z for k, z in enumerate(g.get("floor", [])) if z is not None  # not the line's own pieces
                        and not any(math.dist((g["x0"] + (k % nx_) * st_, g["y0"] + (k // nx_) * st_), p) < 3.0 for p in mine))
        if not ground:
            continue
        z1 = math.ceil(ground[int(len(ground) * 0.9)]) + 0.5
        z1 = min(z1, math.floor(out["cz"] + 7.0) + 0.5)  # the Miner's belt must climb onto floor 1
        rock = sum(1 for z in ground if z > z1 + 2.0)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        r = math.hypot(x1 - x0, y1 - y0) / 2
        items = call("find_buildables", near_x=cx, near_y=cy, near_z=z1, radius_m=r + 2, limit=400).get("items", [])
        top = z1 + len(_floors(base)) * FLOOR_H
        blockers = [i for i in items if x0 <= i["x"] <= x1 and y0 <= i["y"] <= y1 and z1 - 6 <= i["z"] <= top
                    and "Miner" not in i["class"] and _key(i) not in own
                    and (round(i["x"]), round(i["y"])) not in own_belts and "PowerLine" not in i["class"]
                    and not _clear_box(call, f, i, base)]
        tiles = [t for t in call("lightweight_list", x=cx, y=cy, radius_m=r + 2).get("items", [])
                 if x0 <= t["x"] <= x1 and y0 <= t["y"] <= y1 and z1 - 6 <= t["z"] <= top
                 and not ("8x4" in t["cls"] and "Foundation" in t["cls"] and t["z"] + 2.0 < z1 - 1.0)]  # below the deck
        pad: list[list[float]] = []
        if tiles:  # a flat foundation pad on the ground (the old line stood on one): it becomes floor 1
            # A tile's top from its own height (8x1: 0.5 m over its centre); a probe hit crates lying on it.
            tops = [t["z"] + {"8x1": 0.5, "8x2": 1.0, "8x4": 2.0}.get(next((k for k in ("8x1", "8x2", "8x4") if k in t["cls"]), "8x1"), 0.5)
                    for t in tiles]
            if tops and max(tops) - min(tops) < 0.6 and max(tops) <= out["cz"] + 8.0:
                z1 = round(max(tops), 2)
                rock = sum(1 for z in ground if z > z1 + 2.0)
                pad = [[t["x"], t["y"]] for t in tiles]
                tiles = []
        score = (len(blockers) + len(tiles), rock)
        if best is None or score < best[0]:
            best = (score, {"side": side, "z1": z1, "nu": nu, "nv": nv, "pad": pad,
                            "blockers": [b["class"].replace("Build_", "").replace("_C", "") for b in blockers][:4]
                                        + (["foundations"] if tiles else [])})
    if best is None:
        return {"refuse": "I couldn't read the ground by the Miner"}
    (busy, rock), s = best
    if busy:
        return {"refuse": "there's no clear spot for the tower by the Miner (in the way: " + ", ".join(s["blockers"]) + ")"}
    if rock > 6:
        return {"refuse": "rock or a hillside comes up where the tower would stand, on both sides of the Miner"}
    return s


def build_tower(call: Call, base: dict[str, Any], where: dict[str, Any]) -> dict[str, Any]:
    """The new tower beside the Miner (after teardown), at the site() picked."""
    out = base["minerOut"]
    f = _frame(base, where["side"])
    u, v, ox, oy = f.u, f.v, f.ox, f.oy
    floors = _floors(base)
    nu, nv, z1 = where["nu"], where["nv"], where["z1"]
    B = Builder(call, f, z1)
    feed = out  # the free output that carries this floor's input
    poles: list[dict[str, Any]] = []
    for k, fl in enumerate(floors):
        top = z1 + k * FLOOR_H
        B.deck(k, nu, nv, where.get("pad"))
        L = nu * CELL
        mir = (lambda p: p) if k % 2 == 0 else (lambda p: L - p)
        du = 1.0 if k % 2 == 0 else -1.0
        machines = []
        for vv in fl["vs"]:
            m = B.put(fl["class"], mir(fl["uM"]), vv, top, (du, 0.0), "machines")
            if m:
                call("set_recipe", x=m["x"], y=m["y"], z=m["z"], product=fl["product"], radius_m=2)
                machines.append(m)
        if not machines:
            break
        # in: straight to one machine, or along a splitter row
        if len(machines) == 1:
            B.belt(feed, _free(machines[0], "in")[0])
        else:
            spl = [B.put("Conveyor Splitter", mir(fl["uS"]), vv, top, (0.0, 1.0), "machines", attach=True)
                   for vv in fl["vs"]]
            if all(spl):
                B.belt(feed, _near(_free(spl[0], "in"), feed))
                for i, s in enumerate(spl):
                    mi = _free(machines[i], "in")[0]
                    side_out = _near([c for c in _free(s, "out")], mi)
                    B.belt(side_out, mi)
                    if i + 1 < len(spl):
                        s = B.call("get_machine_status", near_x=s["x"], near_y=s["y"], near_z=s["z"], radius_m=1.5,
                                   limit=1)["machines"][0]
                        nxt = _free(spl[i + 1], "in")
                        B.belt(_near(_free(s, "out"), nxt[0]), nxt[0])
        # out: one machine straight on, or along a merger row back to the hallway
        if len(machines) == 1:
            last_out = _free(machines[0], "out")[0]
        else:
            mer = [B.put("Conveyor Merger", mir(fl["uG"]), vv, top, (0.0, -1.0), "machines", attach=True)
                   for vv in fl["vs"]]
            last_out = None
            if all(mer):
                for i in reversed(range(len(mer))):
                    m_i = B.call("get_machine_status", near_x=mer[i]["x"], near_y=mer[i]["y"], near_z=mer[i]["z"],
                                 radius_m=1.5, limit=1)["machines"][0]
                    mo = _free(machines[i], "out")[0]
                    B.belt(mo, _near(_free(m_i, "in"), mo))
                    if last_out:
                        B.belt(last_out, _near(_free(m_i, "in"), last_out))
                    last_out = _free(m_i, "out")[0]
        # the hallway end: a box (the old line kept one here, or it's the end product) or a merger, at the edge
        boxed = fl["box"] or (fl["last"] and not base.get("keep"))
        end = B.put(BOX_Q if boxed else "Conveyor Merger", mir(fl["uO"]), 4.5 if boxed else 1.5, top, (0.0, -1.0),
                    "boxes" if boxed else "machines", attach=not boxed)
        if end and last_out:
            B.belt(last_out, _near(_free(end, "in"), last_out))
        if fl["last"] and base.get("keep") and end:  # back into the old line's box, which feeds things outside
            kb = base["keep"]
            kb = (call("get_machine_status", near_x=kb["x"], near_y=kb["y"], near_z=kb["z"], radius_m=1.5,
                       limit=1).get("machines") or [kb])[0]
            src = (_free(B.call("get_machine_status", near_x=end["x"], near_y=end["y"], near_z=end["z"],
                                radius_m=1.5, limit=1)["machines"][0], "out") or [None])[0]
            dst = (_free(kb, "in") or [None])[0]
            if src and dst:
                from . import belts
                pos = lambda c: {"x": c["cx"], "y": c["cy"], "z": c["cz"]}
                r = belts.run(call, pos(src), pos(dst), belts._facing(kb, dst), (-v[0], -v[1]))
                if "error" in r:
                    B.problems.append(f"belt back to the box at ({kb['x']:.0f}, {kb['y']:.0f}): {r['error']}")
            else:
                B.problems.append(f"belt back to the box at ({kb['x']:.0f}, {kb['y']:.0f}): no free opening")
        # power: a pole in the hallway, wired to the floor below (floor 1: to the nearest grid)
        pole = B.put(POLE_Q, mir(20.0), 1.0, top, (1.0, 0.0), "poles", attach=True)
        if pole:
            pc = call("power_check", near_x=pole["x"], near_y=pole["y"], radius_m=4)
            ps = min(pc.get("powerPoles", []), key=lambda q: math.dist((q["x"], q["y"]), (pole["x"], pole["y"])),
                     default=None)
            sock = (ps or {}).get("sockets", [None])[0]
            if sock:
                if poles:
                    B.note("power up a floor", _wire(call, poles[-1], sock))
                else:
                    from .macros import _grid, connect_power
                    grid, max_m = _grid(call, sock["px"], sock["py"])
                    if grid:
                        r = connect_power(call, grid, sock, max_m)
                        if not (r.get("sameCircuit") or r.get("alreadyConnected")):
                            B.problems.append(f"power to the tower: {r.get('error') or r}")
                    else:
                        B.problems.append("power: no powered pole near the tower")
                for m in machines:
                    s = (m.get("powerSockets") or [None])[0]
                    if s:
                        B.note(f"power to the {fl['class']}", _wire(call, sock, s))
                poles.append(sock)
        if fl["last"] or not end:
            break
        nxt_out = _free(end, "out")
        feed = B.lift_up(nxt_out[0], z1 + (k + 1) * FLOOR_H + 1.0) if nxt_out else None
        if not feed:
            break
    PIECES_FILE.parent.mkdir(parents=True, exist_ok=True)
    PIECES_FILE.write_text(json.dumps(B.pieces))
    return {"floors": len(floors), "z1": z1, "deck": [nu, nv], "origin": [ox, oy], "u": u, "v": v, **B.counts,
            "problems": B.problems}


def _top_ground(call: Call, out: dict[str, float], u: tuple[int, int], side: int) -> tuple[int, float]:
    """How bad a side is: (spots where rock or ground would come up through floor 1, the highest ground). Steve's
    copper tower first went up round a rock spire that ran through two floors."""
    v = (-u[1] * side, u[0] * side)
    pts = [(out["cx"] + u[0] * a + v[0] * b, out["cy"] + u[1] * a + v[1] * b) for a in (0, 40) for b in (0, 32)]
    g = call("ground_grid", x0=min(p[0] for p in pts), y0=min(p[1] for p in pts), x1=max(p[0] for p in pts),
             y1=max(p[1] for p in pts), step_m=2.0)
    zs = [z for z in g.get("floor", []) if z is not None]
    if not zs:
        return (10**6, 1e9)
    z1 = min(sorted(zs)[int(len(zs) * 0.9)], out["cz"] + 7.0)
    return (sum(1 for z in zs if z > z1 + 1.0), max(zs))


def _wire(call: Call, a: dict[str, float], b: dict[str, float]) -> dict[str, Any]:
    r = call("wire", x1=a["px"], y1=a["py"], z1=a["pz"], x2=b["px"], y2=b["py"], z2=b["pz"], r1=2, r2=2)
    return {"built": True} if (r.get("sameCircuit") or r.get("alreadyConnected")) else r


SURVEY_FILE = Path.home() / ".sfagent" / "tower_survey.json"
PIECES_FILE = Path.home() / ".sfagent" / "tower_pieces.json"


def take_down(call: Call, pieces: list[list[Any]] | None = None) -> int:
    """Take the last tower down again, each piece by its own spot (belts first, floor tiles last)."""
    if pieces is None:
        pieces = json.loads(PIECES_FILE.read_text()) if PIECES_FILE.exists() else []
    order = {"belt": 0, "lift": 1, "machines": 2, "boxes": 2, "poles": 2, "tile": 3}
    n = 0
    for kind, name, at in sorted(pieces, key=lambda p: order.get(p[0], 2)):
        if kind == "tile":
            r = call("lightweight_remove", x=at["x"], y=at["y"], z=at["z"], radius_m=1.0)
        else:
            r = call("dismantle", x=at["x"], y=at["y"], z=at["z"], radius_m=1.0 if kind == "belt" else 2.0,
                     name=name.replace("Mk1", "") if kind == "lift" else name)
        n += 0 if "error" in r else 1
    return n


def rebuild(call: Call, near: tuple[float, float], resume: bool = False) -> dict[str, Any]:
    """Rusty's job: save, take the old line down, build the tower, report. The survey is kept on disk first, so a
    tower that stopped halfway can be built again after its old line is gone (resume=True)."""
    if resume and SURVEY_FILE.exists():
        base = json.loads(SURVEY_FILE.read_text())
        td = {"removed": 0, "keptBoxes": [], "problems": []}
    else:
        base = survey(call, *near)
        if not base:
            return {"error": "I found no Miner line near you to rebuild (a Miner with smelters and constructors)"}
        if "refuse" in base:
            return {"error": "I left that line as it is: " + base["refuse"]}
        where = site(call, base)
        if "refuse" in where:
            return {"error": "I left that line as it is: " + where["refuse"]}
        base["site"] = where
        SURVEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        SURVEY_FILE.write_text(json.dumps(base))
        call("save_game", name="MCP before tower")
        td = teardown(call, base)
    salvage_take(call, td.get("salvage", []))
    r = build_tower(call, base, base.get("site") or site(call, base))
    names = " -> ".join(base["chain"])
    floors = ", ".join(f"floor {k + 1}: {len(s)} {QUERY[s[0]['class']]}" for k, s in enumerate(base["stages"]))
    kept = "".join(f"; the old box at ({b['x']:.0f}, {b['y']:.0f}) still holds items, so I left it standing"
                   for b in td["keptBoxes"])
    probs = r["problems"] + td["problems"]
    report = (f"Rebuilt the {names} line as a {len(base['stages'])}-floor tower by the Miner ({floors}), "
              f"8 m hallway on each floor, lifts between floors{kept}.")
    if probs:
        report += f" {len(probs)} problems: " + "; ".join(probs[:3])
    return {"report": report, **r, "removed": td["removed"]}
