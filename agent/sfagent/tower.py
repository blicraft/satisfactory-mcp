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
MACHINES = {"Smelter": "Smelter", "Constructor": "Constructor", "Assembler": "Assembler"}
QUERY = {"Build_SmelterMk1_C": "Smelter", "Build_ConstructorMk1_C": "Constructor", "Build_AssemblerMk1_C": "Assembler"}
PORT_IN = {"Smelter": 3.0, "Constructor": 3.0, "Assembler": 5.0}
PORT_OUT = {"Smelter": 2.0, "Constructor": 3.0, "Assembler": 5.0}
ROW = {"Smelter": 10.0, "Constructor": 11.0, "Assembler": 14.0}
MAX_PER_FLOOR = 3  # one splitter's worth
REBUILD_RE = re.compile(r"\b(?:re)?build\b.*\bvertical|\bvertical\b.*\b(?:base|tower|rebuild|build)|\bstack\b.*\bbase",
                        re.I)


# ---- what is there ----

def survey(call: Call, x: float, y: float, radius: float = 50.0) -> dict[str, Any] | None:
    """The ore line nearest (x, y): its Miner, the machines per stage in chain order, its boxes, belts and
    splitters/mergers. None when there's no Miner with machines around it."""
    ms = call("get_machine_status", near_x=x, near_y=y, near_z=0, radius_m=radius, limit=100).get("machines", [])
    miners = [m for m in ms if "Miner" in m["class"]]
    if not miners:
        return None
    miner = min(miners, key=lambda m: math.dist((m["x"], m["y"]), (x, y)))
    prods: dict[str, list[dict[str, Any]]] = {}
    for m in ms:
        if m["class"] in QUERY and m.get("recipeProducts"):
            prods.setdefault(m["recipeProducts"][0]["item"], []).append(m)
    chain = max((chain_for(p) or [] for p in prods), key=len, default=[])
    if not chain or any(p not in prods for p in chain):
        return None
    boxes = [m for m in ms if "StorageContainer" in m["class"]]
    after: dict[str, dict[str, Any]] = {}
    for b in boxes:
        held = set(b.get("storedItems") or {})  # {item: count}
        for p in chain:
            if p in held:
                after[p] = b
    joints = [m for m in ms if "ConveyorAttachment" in m["class"]]
    # The line's own belts only: each starts at an output of one of its pieces (a belt's location is its start).
    outs = [c for m in [miner, *joints, *boxes, *(m for p in chain for m in prods[p])]
            for c in m.get("connections", []) if c["dir"] == "out"]
    found = call("find_buildables", near_x=x, near_y=y, near_z=0, radius_m=radius + 30, limit=400)
    belt_starts = [i for i in found.get("items", []) if "ConveyorBelt" in i["class"]
                   and any(math.dist((i["x"], i["y"], i["z"]), (c["cx"], c["cy"], c["cz"])) < 1.5 for c in outs)]
    out = next((c for c in miner.get("connections", []) if c["dir"] == "out"), None)
    return {"miner": miner, "minerOut": out, "chain": chain, "stages": [prods[p] for p in chain],
            "boxAfter": {p: after.get(p) for p in chain}, "boxes": boxes, "joints": joints, "belts": belt_starts}


def _held(box: dict[str, Any]) -> int:
    return sum((box.get("storedItems") or {}).values())


def teardown(call: Call, base: dict[str, Any]) -> dict[str, Any]:
    """Take the old line down, each piece by its own spot: belts, splitters/mergers, machines; boxes only if empty.
    The Miner stays on its node."""
    gone, kept, problems = 0, [], []
    for b in base["belts"]:
        r = call("dismantle", x=b["x"], y=b["y"], z=b["z"], radius_m=0.6, name="ConveyorBelt")
        gone += 1 if r.get("dismantled") else 0
        if not r.get("dismantled"):
            problems.append(f"belt at ({b['x']:.0f}, {b['y']:.0f}): {r.get('error')}")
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
    return {"removed": gone, "keptBoxes": kept, "problems": problems}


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

    def deck(self, k: int, nu: int, nv: int) -> None:
        top = self.z1 + k * FLOOR_H
        items = []
        for i in range(nu):
            for j in range(nv):
                x, y = self.f.xy(i * CELL + CELL / 2, j * CELL + CELL / 2)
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
        r = self.call("build_belt", from_x=a["cx"], from_y=a["cy"], from_z=a["cz"], to_x=b["cx"], to_y=b["cy"],
                      to_z=b["cz"], radius_m=1.0)
        if self.note(f"belt to ({b['cx']:.0f}, {b['cy']:.0f})", r):
            self.counts["belts"] += 1
            self.pieces.append(("belt", "ConveyorBelt", {"x": a["cx"], "y": a["cy"], "z": a["cz"]}))
            return True
        return False

    def lift_up(self, port: dict[str, float], to_z: float) -> dict[str, float] | None:
        # top_turn 180: the top opens back over the floor (it faced out, like the bottom, and no belt could turn)
        r = self.call("build", query=LIFT_Q, x=port["cx"], y=port["cy"], z=port["cz"], top_z=to_z, top_turn=180)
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


def build_tower(call: Call, base: dict[str, Any], side: int = 0) -> dict[str, Any]:
    """The new tower beside the Miner (after teardown). side: which way the floors reach across (+1/-1)."""
    miner, out = base["miner"], base["minerOut"]
    ux, uy = out["cx"] - miner["x"], out["cy"] - miner["y"]
    n = math.hypot(ux, uy) or 1.0
    u = (round(ux / n), round(uy / n))  # floors run on from the Miner, on the world grid
    if not side:  # the lower side (Steve's copper line: a 36 m hill on one side)
        side = min((1, -1), key=lambda sd: _top_ground(call, out, u, sd))
    v = (-u[1] * side, u[0] * side)
    # The deck's start edge: the first grid line 2 m past the Miner's output; its hallway edge on the output's line.
    def edge(p: float, d: int) -> float:
        return (math.ceil if d > 0 else math.floor)((p + 2.0 * d) / CELL) * CELL
    ou = edge(out["cx"] if u[0] else out["cy"], u[0] or u[1])
    ov = round((out["cy"] if u[0] else out["cx"]) / CELL) * CELL
    ox, oy = (ou, ov) if u[0] else (ov, ou)
    f = Frame(ox, oy, u, v)
    classes = [QUERY[s[0]["class"]] for s in base["stages"]]
    counts = [min(len(s), MAX_PER_FLOOR) for s in base["stages"]]
    floors = plan_floors(base["chain"], counts, classes, {p: b is not None for p, b in base["boxAfter"].items()})
    nu, nv = deck_size(floors)
    g = call("ground_grid", x0=min(f.xy(0, 0)[0], f.xy(nu * CELL, nv * CELL)[0]),
             y0=min(f.xy(0, 0)[1], f.xy(nu * CELL, nv * CELL)[1]),
             x1=max(f.xy(0, 0)[0], f.xy(nu * CELL, nv * CELL)[0]),
             y1=max(f.xy(0, 0)[1], f.xy(nu * CELL, nv * CELL)[1]), step_m=2.0)
    ground = sorted(z for z in g.get("floor", []) if z is not None)
    # Most of the ground, not its highest point (a 31 m reading once put the first floor 36 m over the Miner),
    # and never far above the Miner's output: its belt must climb onto floor 1.
    z1 = math.ceil(ground[int(len(ground) * 0.9)]) + 0.5 if ground else out["cz"] + 1.0
    z1 = min(z1, math.floor(out["cz"] + 7.0) + 0.5)
    B = Builder(call, f, z1)
    feed = out  # the free output that carries this floor's input
    poles: list[dict[str, Any]] = []
    for k, fl in enumerate(floors):
        top = z1 + k * FLOOR_H
        B.deck(k, nu, nv)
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
        end = B.put(BOX_Q if (fl["box"] or fl["last"]) else "Conveyor Merger", mir(fl["uO"]),
                    4.5 if (fl["box"] or fl["last"]) else 1.5, top, (0.0, -1.0),
                    "boxes" if (fl["box"] or fl["last"]) else "machines", attach=not (fl["box"] or fl["last"]))
        if end and last_out:
            B.belt(last_out, _near(_free(end, "in"), last_out))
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
        SURVEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        SURVEY_FILE.write_text(json.dumps(base))
        call("save_game", name="MCP before tower")
        td = teardown(call, base)
    r = build_tower(call, base)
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
