"""Factory towers with several item streams (Steve, Dec 29 night: "build taller, more efficient lines, ultimately a
Smart Plating line that leads to the Space Elevator").

tower.py builds one ore line, one product per floor. Here a floor has groups of machines, each fed by a named
stream; streams arrive from the floor below up conveyor lifts that stand just off the hallway edge, and each
stream a floor makes leaves through its own merger at the hallway edge and lift. A splitter row can pass what its
machines don't take on up ("pass"), which is how spare ingots and rods reach the floors that need them.

    spec = [{"groups": [{"cls": "Smelter", "product": "Iron Ingot", "n": 2, "in": ["ore"], "out": "ingot"}]}, ...]
"""
from __future__ import annotations

import math
from typing import Any, Callable

from . import belts, tower
from .tower import CELL, FLOOR_H, HALL, Builder, Frame

Call = Callable[..., dict[str, Any]]

PORT_IN = {"Smelter": 3.0, "Constructor": 3.0, "Assembler": 6.0, "Foundry": 3.0}
PORT_OUT = {"Smelter": 2.0, "Constructor": 3.0, "Assembler": 5.0, "Foundry": 2.0}
ROW = {"Smelter": 10.0, "Constructor": 11.0, "Assembler": 14.0, "Foundry": 12.0}  # Foundry: 2 inputs 4 m apart (Dec 30)
SLOTS = [38.0, 33.0, 28.0, 23.0, 18.0]  # where streams leave a floor (along u); lifts stand there off the edge
NU, NV = 5, 6

SMART_PLATING = [
    {"groups": [{"cls": "Smelter", "product": "Iron Ingot", "n": 2, "in": ["ore"], "out": "ingot"}]},
    {"groups": [{"cls": "Constructor", "product": "Iron Rod", "n": 2, "in": ["ingot"], "out": "rod",
                 "pass": "ingot2"}]},
    {"groups": [{"cls": "Constructor", "product": "Screw", "n": 2, "in": ["rod"], "out": ["screwA", "screwB"],
                 "pass": "rod2"},
                {"cls": "Constructor", "product": "Iron Plate", "n": 1, "in": ["ingot2"], "out": "plate"}]},
    {"groups": [{"cls": "Assembler", "product": "Reinforced Iron Plate", "n": 1, "in": ["plate", "screwA"], "out": "rip"},
                {"cls": "Assembler", "product": "Rotor", "n": 1, "in": ["rod2", "screwB"], "out": "rotor"}]},
    {"groups": [{"cls": "Assembler", "product": "Smart Plating", "n": 1, "in": ["rip", "rotor"], "out": "sp"}]},
]


def _free(m: dict[str, Any] | None, d: str) -> list[dict[str, Any]]:
    return [c for c in (m or {}).get("connections", []) if c["dir"] == d and not c.get("connected")]


def _near(cs: list[dict[str, Any]], to: dict[str, Any]) -> dict[str, Any] | None:
    return min(cs, key=lambda c: math.dist((c["cx"], c["cy"]), (to["cx"], to["cy"])), default=None)


class Tower:
    def __init__(self, call: Call, frame: Frame, z1: float, nv: int = NV) -> None:
        self.call, self.f, self.z1, self.nv = call, frame, z1, nv
        self.mirror = True  # odd floors flow the other way (a zigzag); the steel tower keeps every floor the same
        self.slot: dict[int, Any] = {}  # floor -> where its first stream leaves (the steel tower plans its lifts)
        self.edge_xy: dict[int, list[tuple[float, float]]] = {}  # floor -> where its streams leave (merger spots)
        self.last: int | None = None  # the top floor (its product goes down past every floor below)
        self.B = Builder(call, frame, z1)
        self.L = NU * CELL

    def fresh(self, m: dict[str, Any]) -> dict[str, Any]:
        got = self.call("get_machine_status", near_x=m["x"], near_y=m["y"], near_z=m["z"], radius_m=1.5,
                        limit=3).get("machines", [])
        return min(got, key=lambda g: math.dist((g["x"], g["y"], g["z"]), (m["x"], m["y"], m["z"])), default=m)

    def floor(self, k: int, spec: dict[str, Any], arriving: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        """Build floor k; arriving: stream -> its free output on this floor (a lift top). Returns stream -> the free
        output of the merger each made stream leaves through (on this floor)."""
        B, top = self.B, self.z1 + k * FLOOR_H
        flip = self.mirror and k % 2 == 1
        mir = (lambda p: self.L - p) if flip else (lambda p: p)
        du = -1.0 if flip else 1.0
        B.deck(k, NU, self.nv)
        v = HALL + 6.0
        made: dict[str, list[dict[str, Any]]] = {}  # stream -> machines (or a pass port) feeding it
        passes: dict[str, dict[str, Any]] = {}
        for g in spec["groups"]:
            cls = g["cls"]
            u_m = g.get("u", 20.0)  # mid-tile (a seam let the aim fall through)
            u_s = u_m - 4.0 - PORT_IN[cls]
            ms = []
            vs = []
            for _ in range(g["n"]):
                vs.append(v + (ROW[cls] - 11.0) / 2)
                v += ROW[cls]
            for vv in vs:
                m = B.put(cls, mir(u_m), vv, top, (du, 0.0), "machines")
                if m:
                    self.call("set_recipe", x=m["x"], y=m["y"], z=m["z"], product=g["product"], radius_m=2)
                    ms.append(self.fresh(m))
            if len(ms) < g["n"]:
                continue
            ins = [arriving.get(s) for s in g["in"]]
            if len(g["in"]) == 1 and (g["n"] > 1 or g.get("pass")):  # a splitter row along the machines' inputs
                spl = [B.put("Conveyor Splitter", mir(u_s), vv, top, (0.0, 1.0), "machines", attach=True) for vv in vs]
                if all(spl):
                    if ins[0]:  # floor 1's ore comes in later, by a long belt into the first splitter
                        B.belt(ins[0], _near(_free(spl[0], "in"), ins[0]))
                    for i, s in enumerate(spl):
                        s = self.fresh(s)
                        mi = _free(ms[i], "in")[0]
                        B.belt(_near(_free(s, "out"), mi), mi)
                        s = self.fresh(s)
                        if i + 1 < len(spl):
                            nxt = _free(spl[i + 1], "in")[0]
                            B.belt(_near(_free(s, "out"), nxt), nxt)
                        elif g.get("pass"):  # what the row's machines don't take goes on up
                            fwd = max(_free(s, "out"), key=lambda c: (c["cx"] - s["x"]) * self.f.v[0] + (c["cy"] - s["y"]) * self.f.v[1])
                            passes[g["pass"]] = fwd
            else:  # straight in: one stream per input port
                for m in ms:
                    free_in = _free(m, "in")
                    for port in ins:
                        if port and free_in:
                            tgt = _near(free_in, port)
                            if B.belt(port, tgt):
                                free_in = [c for c in free_in if c is not tgt]
            outs = g["out"] if isinstance(g["out"], list) else [g["out"]] * len(ms)
            if len(ms) >= 3 and not isinstance(g["out"], list):
                # Dec 30: 4 smelters into one hallway merger (3 inputs) crashed the build. A merger row along the
                # outputs, chained toward the hallway, gives the group one output.
                u_g = u_m + PORT_OUT[cls] + 4.0
                mer = [B.put("Conveyor Merger", mir(u_g), vv, top, (0.0, -1.0), "machines", attach=True) for vv in vs]
                if all(mer):
                    for i in reversed(range(len(mer))):
                        mo = (_free(self.fresh(ms[i]), "out") or [None])[0]
                        mi = self.fresh(mer[i])
                        if mo:
                            B.belt(mo, _near(_free(mi, "in"), mo))
                        if i + 1 < len(mer):
                            up = (_free(self.fresh(mer[i + 1]), "out") or [None])[0]
                            mi = self.fresh(mer[i])
                            if up:
                                B.belt(up, _near(_free(mi, "in"), up))
                    made.setdefault(g["out"], []).append(mer[0])
                    v += 2.0
                    continue
            for m, name in zip(ms, outs):
                made.setdefault(name, []).append(m)
            v += 2.0
        for name in spec.get("carry", []):  # a stream from below joins what this floor makes of it (rods + rods)
            if arriving.get(name):
                made.setdefault(name, []).append(arriving[name])
        # Each stream made here leaves through a merger at the hallway edge (its own slot along u).
        leaving: dict[str, dict[str, float]] = {}
        sh = (k // 2) % 2 * 2 if self.mirror else k % len(SLOTS)  # lifts of floors facing the same way must not share a spot
        mine = self.slot.get(k, [])
        back = spec.get("back")  # leave off the far edge (the hallway edge is full of lifts)
        v_e = self.nv * CELL - 1.5 if back else 1.5
        # Dec 30 (RIP tower): a stream's merger 1 m from a lift arriving on this floor got no belt ("invalid shape"),
        # and the top floor's lift down stood on floor 1's lift up (same slot): skip those slots when others are free.
        arr_xy = [(p["cx"], p["cy"]) for p in arriving.values() if p]
        below = [xy for kk, l in self.edge_xy.items() if kk < k for xy in l] if k == self.last else []
        def ok(u: float) -> bool:
            x, y = self.f.xy(mir(u), v_e)
            return all(math.dist((x, y), a) >= 5.0 for a in arr_xy) and all(math.dist((x, y), b) >= 3.0 for b in below)
        rest = SLOTS[sh:] + SLOTS[:sh]
        slots = iter((list(mine) if isinstance(mine, (list, tuple)) else [mine]) + [u for u in rest if ok(u)]
                     + [u for u in rest if not ok(u)])
        for name, srcs in [*made.items(), *((n, [p]) for n, p in passes.items())]:
            u_e = next(slots)
            end = B.put("Conveyor Merger", mir(u_e), v_e, top,
                        (0.0, 1.0) if back else (0.0, -1.0), "machines", attach=True)
            if not end:
                continue
            self.edge_xy.setdefault(k, []).append(self.f.xy(mir(u_e), v_e))
            end = self.fresh(end)
            for src in srcs:
                o = src if "cx" in src and "class" not in src else (_free(self.fresh(src), "out") or [None])[0]
                end = self.fresh(end)
                tgt = _near(_free(end, "in"), o) if o else None
                if o and tgt and src is o and math.dist((o["cx"], o["cy"]), (tgt["cx"], tgt["cy"])) > 30.0:
                    # a pass from the far end of a long splitter row: one belt was "too long" (Dec 30), so the
                    # first hop ends on a pole in the lane past the splitters, the second goes into the merger
                    lx, ly = self.f.xy(mir(6.0), (o["cx"] - self.f.ox) * self.f.v[0] + (o["cy"] - self.f.oy) * self.f.v[1] - 18.0)
                    r = self.call("build_belt", query=tower.BELT_Q, from_x=o["cx"], from_y=o["cy"], from_z=o["cz"],
                                  to_x=lx, to_y=ly, to_z=o["cz"], radius_m=1.0)
                    fe = r.get("freeEnd")
                    if fe and B.note("pass hop", r):
                        B.pieces.append(("belt", "ConveyorBelt", {"x": o["cx"], "y": o["cy"], "z": o["cz"]}))
                        o = {"cx": fe["x"], "cy": fe["y"], "cz": fe["z"]}
                if o and tgt:
                    B.belt(o, tgt)
                elif o:
                    B.problems.append(f"{name}: no free input left on the hallway merger")
            out = _free(self.fresh(end), "out")
            if out:
                leaving[name] = out[0]
        # power: a pole in the hallway (No Power is on in Steve's game, but the tower should work without it too)
        return leaving

    def up(self, k: int, leaving: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        """Lift each stream from floor k to floor k+1; stream -> its lift top (a free output on floor k+1)."""
        arriving = {}
        for name, port in leaving.items():
            got = self.B.lift_up(port, self.z1 + (k + 1) * FLOOR_H + 1.0)
            if got:
                arriving[name] = got
        return arriving


CLIMB_COST = 8.0  # find_site: a metre up or down from the Miner counts as this many metres of distance


def find_site(call: Call, near: tuple[float, float], avoid: list[tuple[float, float]] | None = None,
              floors: int = 5, nv: int = NV, max_r: int = 160, z: float | None = None) -> dict[str, Any] | None:
    """A clear, fairly level 48 x 56 m patch on the world grid within ~150 m of near: no buildables, no foundations,
    not water. Returns {"ox", "oy", "z1"}. The nearest one; with z (the Miner's height), nearest counting the climb
    (Dec 30: the first clear patch was on a plateau 33 m above the Miner, a cliff its ore belt had to climb)."""
    w, h = NU * CELL + 8, nv * CELL + 8

    def clear(x0: float, y0: float, top: float) -> bool:
        cx, cy = x0 + w / 2, y0 + h / 2
        items = call("find_buildables", near_x=cx, near_y=cy, near_z=top, radius_m=math.hypot(w, h) / 2,
                     limit=50).get("items", [])
        if any(x0 <= i["x"] <= x0 + w and y0 <= i["y"] <= y0 + h for i in items):
            return False
        return not any(x0 <= t["x"] <= x0 + w and y0 <= t["y"] <= y0 + h
                       for t in call("lightweight_list", x=cx, y=cy, radius_m=math.hypot(w, h) / 2).get("items", []))

    found = []
    seen = set()
    for r in range(0, max_r, 16):
        for a in range(0, 360, 30 if r else 360):
            cx = round((near[0] + r * math.cos(math.radians(a))) / CELL) * CELL
            cy = round((near[1] + r * math.sin(math.radians(a))) / CELL) * CELL
            if (cx, cy) in seen:
                continue
            seen.add((cx, cy))
            x0, y0 = cx - w / 2, cy - h / 2
            g = call("ground_grid", x0=x0, y0=y0, x1=x0 + w, y1=y0 + h, step_m=4.0)
            zs = sorted(v for v in g.get("floor", []) if v is not None)
            if not zs or zs[0] < -21.0 or zs[-1] - zs[0] > 10.0:  # water, or a cliff
                continue
            z1 = math.ceil(zs[int(len(zs) * 0.9)]) + 0.5
            site = {"ox": x0 + 4.0, "oy": y0 + 4.0, "z1": z1}
            if z is None:
                if clear(x0, y0, zs[-1]):
                    return site
            else:
                found.append((r + CLIMB_COST * abs(z1 - z), len(found), site, (x0, y0, zs[-1])))
    for _score, _n, site, where in sorted(found, key=lambda f: f[:2]):
        if clear(*where):
            return site
    return None


def build(call: Call, spec: list[dict[str, Any]], frame: Frame, z1: float,
          first: dict[str, dict[str, float]], nv: int = NV) -> dict[str, Any]:
    """Build every floor; first: stream -> free output already reaching floor 1 (none: belt the ore in later)."""
    T = Tower(call, frame, z1, nv)
    T.last = len(spec) - 1
    arriving = dict(first)
    leaving: dict[str, dict[str, float]] = {}
    for k, fl in enumerate(spec):
        leaving = T.floor(k, fl, arriving)
        if k + 1 < len(spec):
            arriving = T.up(k, leaving)
    return {"leaving": leaving, **T.B.counts, "problems": T.B.problems, "pieces": T.B.pieces, "tower": T}


# ---- Dec 30: "rebuild the factories with the pure iron nodes to be more efficient" ----
# A Pure node with a Mk.1 Miner gives 120 ore/min: 4 Smelters (30/min each), all on Mk.2 belts (120/min).
EFFICIENT = {
    "Iron Rod": [  # 120 ingots -> 8 rod Constructors (15/min each) = 120 rods, over two floors
        {"groups": [{"cls": "Smelter", "product": "Iron Ingot", "n": 4, "in": ["ore"], "out": "ingot"}]},
        {"groups": [{"cls": "Constructor", "product": "Iron Rod", "n": 4, "in": ["ingot"], "out": "rod", "pass": "ingot2"}]},
        {"groups": [{"cls": "Constructor", "product": "Iron Rod", "n": 4, "in": ["ingot2"], "out": "rod"}], "carry": ["rod"]},
    ],
    "Iron Plate": [  # 120 ingots -> 4 plate Constructors (30 ingots -> 20 plates each) = 80 plates
        {"groups": [{"cls": "Smelter", "product": "Iron Ingot", "n": 4, "in": ["ore"], "out": "ingot"}]},
        {"groups": [{"cls": "Constructor", "product": "Iron Plate", "n": 4, "in": ["ingot"], "out": "plate"}]},
    ],
}
NV_EFFICIENT = 7  # 4 machines in a row along v: 14 + 3 x 11 + room for the last one


def faster_first_belt(call: Call, miner: dict[str, Any], splitter: dict[str, Any]) -> str | None:
    """The kept belt from the Miner into the line's first splitter, again as the belt tier set now (Dec 30: it stayed
    Mk.1, 60/min, and held a Pure node's 120 ore/min to half). A problem to report, or None."""
    m = belts._conns(call, miner["x"], miner["y"], miner["z"], "Miner", 3.0)
    out = next((c for c in (m or {}).get("connections", []) if c["dir"] == "out"), None)
    if not out:
        return "couldn't find the Miner's output to give it a faster belt"
    src = {"x": out["cx"], "y": out["cy"], "z": out["cz"]}
    if out.get("connected"):  # by the belt's own start, never the Miner (a forced Miner removal breaks its node)
        got = call("dismantle", **src, radius_m=0.6, name="ConveyorBelt", force=True)
        if not got.get("dismantled"):
            return f"the Miner's first belt is still Mk.1 (60/min): {got.get('error')}"
    sp = belts._conns(call, splitter["x"], splitter["y"], splitter["z"], "Splitter", 3.0)
    into = next((c for c in (sp or {}).get("connections", []) if c["dir"] == "in"), None)
    if into and belts.Run(call).belt(src, {"x": into["cx"], "y": into["cy"], "z": into["cz"]}):
        return None
    return "the Miner's first belt didn't go back in"


def efficient(call: Call, near: tuple[float, float], product: str) -> dict[str, Any]:
    """Take the ore line on the Pure node nearest `near` (up to its product box, which stays with whatever it
    feeds) down and build it again on the nearest clear patch as a full-node tower; belt the Miner in and the
    product back into the kept box."""
    from . import tower
    import json
    from pathlib import Path
    spec = EFFICIENT[product]
    keepf = Path.home() / ".sfagent" / f"efficient_{product.split()[-1].lower()}.json"
    base = tower.survey(call, near[0], near[1], upto=product)
    if not base and keepf.exists():  # resume: the old line is already down
        base = json.loads(keepf.read_text())
        base.update(belts=[], joints=[], boxes=[], lifts=[], stages=[])
    if not base:
        return {"error": f"I found no Miner line near ({near[0]:.0f}, {near[1]:.0f})"}
    if "refuse" in base:
        return {"error": "I left that line as it is: " + base["refuse"]}
    keep = base.get("keep") or (base["boxAfter"].get(product))
    if not keep:
        return {"error": f"the {product} line has no box at its end to feed"}
    miner = base["miner"]
    site = base.get("site") or (find_site(call, (miner["x"], miner["y"]), floors=len(spec), nv=NV_EFFICIENT, max_r=320, z=miner["z"]))
    if not site:
        return {"error": "no clear, level 48 x 64 m patch within 300 m of the Miner"}
    keepf.parent.mkdir(parents=True, exist_ok=True)
    keepf.write_text(json.dumps({k: base[k] for k in ("miner", "minerOut", "chain", "keep", "boxAfter") if k in base}
                                | {"site": base.get("site") or site}))
    site = base.get("site") or site
    if base["stages"]:
        call("save_game", name=f"MCP before efficient {product.split()[-1].lower()}")
    if not base.get("keep"):  # the end box stays even if it's empty: the new tower feeds it
        base["boxes"] = [b for b in base["boxes"] if b is not keep]
    # Dec 30: the plate Miner's output faced a passing belt's merger, so no new belt could leave it: keep the
    # line's first splitter (and the belt into it) and start the long belt from one of its free outputs.
    first = None
    peer = (base.get("minerOut") or {}).get("peer")
    if peer and "Attachment" in peer.get("class", "") and base.get("joints"):
        first = min(base["joints"], key=lambda j: math.dist((j["x"], j["y"], j["z"]), (peer["x"], peer["y"], peer["z"])))
        base["joints"] = [j for j in base["joints"] if j is not first]
        mo0 = base["minerOut"]
        base["belts"] = [b for b in base["belts"] if math.dist((b["x"], b["y"], b["z"]), (mo0["cx"], mo0["cy"], mo0["cz"])) > 1.0]
    td = tower.teardown(call, base)
    tower.salvage_take(call, td.get("salvage", []))
    belts.set_tier(2)
    try:
        frame = Frame(site["ox"], site["oy"], (1.0, 0.0), (0.0, 1.0))
        r = build(call, spec, frame, site["z1"], {}, nv=NV_EFFICIENT)
        T: Tower = r.pop("tower")
        probs = list(td["problems"]) + list(r["problems"])
        slow = faster_first_belt(call, miner, first) if first else None
        if slow:
            probs.append(slow)
        # ore in: the Miner's free output -> floor 1's first splitter (long belt, Mk.2)
        mo = belts._port(T.fresh(miner), "out") if not first else {"cx": 0.0, "cy": 0.0, "cz": 0.0}
        f1 = [m for m in T.B.pieces if m[0] == "machines" and "Splitter" in m[1]]
        spl0 = T.fresh({"x": f1[0][2]["x"], "y": f1[0][2]["y"], "z": f1[0][2]["z"]}) if f1 else None
        si = (_free(spl0, "in") or [None])[0] if spl0 else None
        if mo and si:
            pos = lambda c: {"x": c["cx"], "y": c["cy"], "z": c["cz"]}
            # a landing merger in the hallway in line with the splitter row: the long belt ends on flat deck, then
            # one straight belt goes in (the long belt straight into the splitter was too steep / boxed in)
            lu = (si["cx"] - frame.ox) * frame.u[0] + (si["cy"] - frame.oy) * frame.u[1]
            land = T.B.put("Conveyor Merger", lu, 4.0, site["z1"], (0.0, 1.0), "machines", attach=True)
            if land:
                land = T.fresh(land)
                lo = (belts._port(land, "out"))
                if lo and T.B.belt(lo, si):
                    back = min(_free(T.fresh(land), "in"), key=lambda c: (c["cy"] - land["y"]) * frame.v[1]
                               + (c["cx"] - land["x"]) * frame.v[0])
                    spl0, si = land, back
            srcs = [(mo, miner)] if not first else [(c, first) for c in _free(T.fresh(first), "out")]
            o = {"error": "no free output to start from"}
            for c, owner in srcs:
                o = belts.run(call, pos(c), pos(si), belts._facing(spl0, si), belts._facing(owner, c))
                if "error" not in o:
                    break
            if "error" in o:
                probs.append("ore belt: " + o["error"])
        else:
            probs.append("ore belt: no free Miner output or floor 1 splitter")
        # product out: the top merger -> a lift down -> long belt into the kept box
        out = r["leaving"].get(spec[-1]["groups"][0]["out"])
        kb = T.fresh(keep)
        ki = (_free(kb, "in") or [None])[0]
        if out and ki:
            R = belts.Run(call)
            g = belts._ground(call, out["cx"], out["cy"] - 3.0, site["z1"])
            foot = R.lift({"x": out["cx"], "y": out["cy"], "z": out["cz"]}, g + 1.0)
            if not foot:
                probs.append("lift down: " + "; ".join(R.log[-2:]))
            else:
                o = belts.run(call, foot, {"x": ki["cx"], "y": ki["cy"], "z": ki["cz"]}, belts._facing(kb, ki), (0.0, -1.0))
                if "error" in o:
                    probs.append("belt to the box: " + o["error"])
        else:
            probs.append("no free input on the kept box" if out else "the top floor made nothing to send")
    finally:
        belts.set_tier(1)
    n = sum(g["n"] for fl in spec for g in fl["groups"])
    keepf.unlink(missing_ok=True)
    report = (f"Rebuilt the {product} line on the Pure node at ({miner['x']:.0f}, {miner['y']:.0f}) as a "
              f"{len(spec)}-floor tower at ({site['ox']:.0f}, {site['oy']:.0f}): {n} machines using all 120 ore/min, "
              f"Mk.2 belts, into the box at ({keep['x']:.0f}, {keep['y']:.0f}).")
    if probs:
        report += f" {len(probs)} problems: " + "; ".join(probs[:4])
    return {"report": report, "problems": probs, "pieces": r["pieces"], "removed": td["removed"]}


# ---- Dec 30: Versatile Framework (Steve: "let's rebuild everything to supply 1000 versatile framework") ----
# Pure iron (120 ore/min) + 2 Normal coal (60 each) -> 3 Foundries (one a floor; each has 2 inputs 4 m apart, so
# each floor gets its own ore and coal lift from splitter rows on the ground: no belts cross) -> 120 Steel Ingot
# -> 2 Steel Beam Constructors (30 beams) -> 1 Assembler: 12 beams + 1 Modular Frame -> 2 Versatile Framework,
# 5/min. Modular Frames go into a box on the top floor. Recipes checked in game (list_recipes).
STEEL_SLOTS = {0: 38.0, 1: 34.0, 2: 30.0, 3: 26.0, 4: 20.0}


VF_AW = "Versatile Framework + Automated Wiring"
STEEL_SLOTS_AW = {0: [38.0], 1: [34.0], 2: [30.0], 3: [26.0, 22.0], 4: [18.0, 14.0], 5: [10.0, 6.0], 6: [20.0]}


def steel_spec(product: str) -> list[dict[str, Any]]:
    if product == VF_AW:  # Dec 30, Phase 2: 1000 Versatile Framework and 100 Automated Wiring from one tower
        spec = steel_spec("Steel Ingot")[:3]  # just the Foundries (Dec 30: the 2-Beam floor took all the steel)
        spec.append({"groups": [{"cls": "Constructor", "product": "Steel Beam", "n": 1, "in": ["steel"], "out": "beam",
                                 "pass": "steel2"}]})
        spec.append({"groups": [{"cls": "Assembler", "product": "Versatile Framework", "n": 1, "in": ["beam", "mf"], "out": "vf"},
                                {"cls": "Constructor", "product": "Steel Pipe", "n": 1, "in": ["steel2"], "out": "pipe"}],
                     "boxes": {"mf": (6.0, 24.0)}})
        spec.append({"groups": [{"cls": "Assembler", "product": "Stator", "n": 1, "in": ["pipe", "wire"], "out": "stator"}],
                     "carry": ["vf"], "boxes": {"wire": (6.0, 24.0)}})
        spec.append({"groups": [{"cls": "Assembler", "product": "Automated Wiring", "n": 1, "in": ["stator", "cable"], "out": "vf"}],
                     "carry": ["vf"], "boxes": {"cable": (6.0, 24.0)}, "back": True})  # both products down one belt
        return spec
    spec: list[dict[str, Any]] = []
    for k in range(3):
        spec.append({"groups": [{"cls": "Foundry", "product": "Steel Ingot", "n": 1, "in": [f"ore{k}", f"coal{k}"],
                                 "out": "steel", "u": 28.0}], **({"carry": ["steel"]} if k else {})})
    spec.append({"groups": [{"cls": "Constructor", "product": "Steel Beam", "n": 2, "in": ["steel"], "out": "beam"}],
                 **({"back": True} if product == "Steel Beam" else {})})
    if product == "Versatile Framework":
        spec.append({"groups": [{"cls": "Assembler", "product": "Versatile Framework", "n": 1, "in": ["beam", "mf"],
                                 "out": "vf"}], "back": True})
    return spec


def _miner_on(call: Call, n: dict[str, Any]) -> dict[str, Any] | None:
    """A Miner Mk.1 on node n (any way round the game takes); its status."""
    got = call("get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=4, limit=2).get("machines", [])
    m = next((g for g in got if "Miner" in g["class"]), None)
    if m:
        return m
    for yaw in (0, 90, 180, 270):
        if "built" in call("build", query="Miner Mk.1", x=n["x"], y=n["y"], z=n["z"], yaw=yaw):
            got = call("get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=4, limit=2)
            return next((g for g in got.get("machines", []) if "Miner" in g["class"]), None)
    return None


def steel(call: Call, near: tuple[float, float], product: str = "Versatile Framework") -> dict[str, Any]:
    spec = steel_spec(product)
    nodes = [n for n in call("get_resource_nodes", limit=1000).get("nodes", []) if n.get("kind") != "deposit"]
    iron = sorted((n for n in nodes if "Iron" in str(n["resource"]) and n["purity"] == "Pure"),
                  key=lambda n: math.dist((n["x"], n["y"]), near))
    best = None
    # Dec 30: no Pure iron had coal within 220 m near the HUB; Pure coal 390 m from a Pure iron node is fine with one
    # long Mk.2 belt for the ore (the tower stands by the coal). Nearest pair first.
    pairs = []
    for i in iron[:10]:
        if call("get_machine_status", near_x=i["x"], near_y=i["y"], near_z=i["z"], radius_m=4, limit=1).get("machines"):
            continue
        near_c = sorted((n for n in nodes if "Coal" in str(n["resource"]) and math.dist((n["x"], n["y"]), (i["x"], i["y"])) < 450),
                        key=lambda n: math.dist((n["x"], n["y"]), (i["x"], i["y"])))
        pairs.append((i, near_c))
    pairs.sort(key=lambda p: math.dist((p[0]["x"], p[0]["y"]), (p[1][0]["x"], p[1][0]["y"])) if p[1] else 1e9)
    for i, near_c in pairs:
        coal, rate = [], 0  # 120 coal/min to match the Pure iron: one Pure node, or two Normal ones (a Mk.1 Miner)
        for c in near_c:
            if rate >= 120 or len(coal) == 2:
                break
            if call("get_machine_status", near_x=c["x"], near_y=c["y"], near_z=c["z"], radius_m=4, limit=1).get("machines"):
                continue
            coal.append(c)
            rate += {"Pure": 120, "Normal": 60}.get(c["purity"], 30)
        taken = call("get_machine_status", near_x=i["x"], near_y=i["y"], near_z=i["z"], radius_m=4, limit=1).get("machines")
        if rate >= 120 and not taken:
            best = (i, coal)
            break
    if not best:
        return {"error": "no free Pure iron node with 120 coal/min (one Pure or two Normal coal nodes) within 450 m"}
    iron_n, coal_n = best
    probs: list[str] = []
    mi = _miner_on(call, iron_n)
    mc = [_miner_on(call, c) for c in coal_n]
    if not mi or not all(mc):
        return {"error": "the game wouldn't take a Miner on the iron or coal nodes"}
    cx = sum(c["x"] for c in coal_n) / len(coal_n)  # by the coal: the iron comes on one long belt
    cy = sum(c["y"] for c in coal_n) / len(coal_n)
    site = find_site(call, (cx, cy), floors=len(spec), nv=5) or find_site(call, (cx, cy), floors=len(spec), nv=5, max_r=320)
    if not site:
        return {"error": "no clear, level patch for the tower within 300 m of the nodes"}
    call("save_game", name=f"MCP before {product.lower()}")
    frame = Frame(site["ox"], site["oy"], (1.0, 0.0), (0.0, 1.0))
    T = Tower(call, frame, site["z1"], nv=5)
    T.mirror, T.slot = False, dict(STEEL_SLOTS_AW if product == VF_AW else STEEL_SLOTS)
    B = T.B
    pos = lambda c: {"x": c["cx"], "y": c["cy"], "z": c["cz"]}
    belts.set_tier(2)
    try:
        # Ground: one splitter per stream; its three outputs feed the three Foundry floors (floor 1 by a belt, the
        # others by lifts whose tops face onto the deck). Dec 30 in game: splitter rows 4 m apart needed 2 m belts,
        # which the game calls "too steep", and two ore splitters landed on a coal Miner.
        B.top_turn = 90
        gz = belts._ground(call, *frame.xy(20.0, -7.0), site["z1"])
        rows: dict[str, list[dict[str, Any]]] = {}
        feeds: dict[int, dict[str, dict[str, float]]] = {0: {}, 1: {}, 2: {}}
        for kind, u in (("coal", 8.0), ("ore", 20.0)):
            spl = B.put("Conveyor Splitter", u, -7.0, gz, (1.0, 0.0) if kind == "coal" else (-1.0, 0.0), "machines", attach=True)
            rows[kind] = [spl]
            if not spl:
                probs.append(f"{kind} splitter on the ground")
                continue
            outs = sorted(_free(T.fresh(spl), "out"), key=lambda c: -((c["cx"] - spl["x"]) * frame.v[0] + (c["cy"] - spl["y"]) * frame.v[1]))
            for k, side in enumerate(outs[:3]):  # toward the deck first: floor 1
                top = site["z1"] + k * FLOOR_H + 1.0
                if k == 0 and top - side["cz"] < 2.5:
                    feeds[k][f"{kind}{k}"] = side
                    continue
                got = B.lift_up(side, top)
                if got:
                    feeds[k][f"{kind}{k}"] = got
                else:
                    probs.append(f"{kind} lift to floor {k + 1}")
        # the floors
        arriving: dict[str, dict[str, float]] = {}
        leaving: dict[str, dict[str, float]] = {}
        in_boxes: dict[str, dict[str, Any]] = {}
        for k, fl in enumerate(spec):
            arriving.update(feeds.get(k, {}))
            boxes = fl.get("boxes") or ({"mf": (6.0, 24.0)} if fl["groups"][0]["cls"] == "Assembler" else {})
            if boxes:  # inputs filled by hand (Modular Frames, wire, cable): a box beside the Assembler
                B.deck(k, NU, T.nv)  # first the floor (the box once fell through to the floor below)
            for name, (bu, bv) in boxes.items():
                box = B.put("Storage Container", bu, bv, site["z1"] + k * FLOOR_H, (0.0, 1.0), "boxes")  # out faces +v (east was too tight a turn)
                if box:
                    in_boxes[name] = box
                    o = (_free(T.fresh(box), "out") or [None])[0]
                    if o:
                        arriving[name] = o
            leaving = T.floor(k, fl, arriving)
            if k + 1 < len(spec):
                arriving = T.up(k, leaving)
        # ore and coal in from the Miners
        def into(src_m: dict[str, Any], dst: dict[str, Any] | None, what: str) -> None:
            mo = belts._port(T.fresh(src_m), "out")
            di = (_free(T.fresh(dst), "in") or [None])[0] if dst else None
            if not mo or not di:
                probs.append(f"{what}: no free opening")
                return
            r = belts.run(call, pos(mo), pos(di), belts._facing(dst, di), belts._facing(src_m, mo))
            if "error" in r:
                probs.append(f"{what}: {r['error']}")
        into(mi, (rows.get("ore") or [None])[0], "iron ore belt")
        cm = B.put("Conveyor Merger", -3.0, -7.0, gz, (1.0, 0.0), "machines", attach=True)  # 2 coal Miners join here
        if cm and rows.get("coal") and rows["coal"][0]:
            mo = _free(T.fresh(cm), "out")[0]
            B.belt(mo, _near(_free(T.fresh(rows["coal"][0]), "in"), mo))
            for c in mc:
                into(c, cm, "coal belt")
        else:
            probs.append("coal merger")
        # the product down to a box on the ground behind the tower
        out = leaving.get(spec[-1]["groups"][0]["out"])
        if out:
            R = belts.Run(call)
            g = belts._ground(call, out["cx"], out["cy"] + 3.0, site["z1"])
            foot = R.lift({"x": out["cx"], "y": out["cy"], "z": out["cz"]}, g + 1.0)
            if foot:
                bx, by = foot["x"], foot["y"] + 9.0
                r = call("build", query="Storage Container", x=bx, y=by, z=g, yaw=90)
                if "built" in r:
                    box = T.fresh({"x": bx, "y": by, "z": r["at"]["z"]})
                    i = (_free(box, "in") or [None])[0]
                    if not (i and call("build_belt", query=belts.BELT_QUERY, from_x=foot["x"], from_y=foot["y"],
                                       from_z=foot["z"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"], radius_m=1.0).get("built")):
                        probs.append("belt into the product box")
                else:
                    probs.append("product box: " + str(r.get("reasons") or r.get("error")))
            else:
                probs.append("lift down: " + "; ".join(R.log[-2:]))
    finally:
        belts.set_tier(1)
    probs = B.problems + probs
    report = (f"Built a {len(spec)}-floor {product} tower at ({site['ox']:.0f}, {site['oy']:.0f}) on the Pure iron node "
              f"({iron_n['x']:.0f}, {iron_n['y']:.0f}) and 2 coal nodes: 3 Foundries, 2 Steel Beam Constructors"
              + (", 1 Versatile Framework Assembler (5/min); put Modular Frames in the box on the top floor" if product == "Versatile Framework" else "")
              + ". Output goes to a box on the ground behind it.")
    if probs:
        report += f" {len(probs)} problems: " + "; ".join(probs[:4])
    return {"report": report, "problems": probs, "site": site, "pieces": B.pieces,
            "inputBoxes": {k: {"x": b["x"], "y": b["y"], "z": b["z"]} for k, b in in_boxes.items()}}


# ---- Dec 30: Steve: "I asked rusty to make a reinforced iron plate line and I just got a plate line instead" ----
# A Pure iron node (120 ore/min) -> 4 Smelters -> 2 rod Constructors (30 rods; spare ingots pass on) -> 4 screw
# Constructors (120 screws, two streams) -> 4 plate Constructors (90 ingots -> 60 plates, two streams) -> 2 RIP
# Assemblers (30 plates + 60 screws each -> 5/min) = 10 Reinforced Iron Plate/min. Rates from the game's recipes.
RIP = "Reinforced Iron Plate"
FRESH = {
    RIP: [
        {"groups": [{"cls": "Smelter", "product": "Iron Ingot", "n": 4, "in": ["ore"], "out": "ingot"}]},
        {"groups": [{"cls": "Constructor", "product": "Iron Rod", "n": 2, "in": ["ingot"], "out": "rod", "pass": "ingot2"}]},
        {"groups": [{"cls": "Constructor", "product": "Screw", "n": 4, "in": ["rod"],
                     "out": ["screwA", "screwA", "screwB", "screwB"]}], "carry": ["ingot2"]},
        {"groups": [{"cls": "Constructor", "product": "Iron Plate", "n": 4, "in": ["ingot2"],
                     "out": ["plateA", "plateA", "plateB", "plateB"]}], "carry": ["screwA", "screwB"]},
        {"groups": [{"cls": "Assembler", "product": RIP, "n": 1, "in": ["plateA", "screwA"], "out": "rip"},
                    {"cls": "Assembler", "product": RIP, "n": 1, "in": ["plateB", "screwB"], "out": "rip"}]},
    ],
}
RATE = {RIP: 10}


def fresh(call: Call, near: tuple[float, float], product: str) -> dict[str, Any]:
    """A whole tower for a product made from iron ore alone, on the nearest free iron node (Pure first): Miner, a
    clear site beside it, floors, the ore belted in, the product down a lift into a box on the ground."""
    spec = FRESH[product]
    nodes = [n for n in call("get_resource_nodes", limit=1000).get("nodes", []) if n.get("kind") != "deposit"
             and "Iron" in str(n["resource"])]
    nodes.sort(key=lambda n: (n["purity"] != "Pure", math.dist((n["x"], n["y"]), near)))
    def free(n: dict[str, Any]) -> bool:  # nothing on it, or only an idle Miner (its output not belted anywhere)
        ms = call("get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=4, limit=2).get("machines", [])
        return all("Miner" in m["class"] and not any(c.get("connected") for c in m.get("connections", [])) for m in ms)
    node = next((n for n in nodes[:30] if math.dist((n["x"], n["y"]), near) < 800 and free(n)), None)
    if not node:
        return {"error": "no free iron node within 800 m of you"}
    miner = _miner_on(call, node)
    if not miner:
        return {"error": f"the game wouldn't take a Miner on the iron node at ({node['x']:.0f}, {node['y']:.0f})"}
    site = (find_site(call, (node["x"], node["y"]), floors=len(spec), nv=NV_EFFICIENT, max_r=320, z=node["z"]))
    if not site:
        return {"error": "no clear, level 48 x 64 m patch within 300 m of the node"}
    call("save_game", name=f"MCP before {product.lower()} tower")
    probs: list[str] = []
    belts.set_tier(2)
    try:
        frame = Frame(site["ox"], site["oy"], (1.0, 0.0), (0.0, 1.0))
        r = build(call, spec, frame, site["z1"], {}, nv=NV_EFFICIENT)
        T: Tower = r.pop("tower")
        probs += r["problems"]
        pos = lambda c: {"x": c["cx"], "y": c["cy"], "z": c["cz"]}
        # ore in: Miner -> landing merger in the hallway -> floor 1's first splitter (as in efficient())
        mo = belts._port(T.fresh(miner), "out")
        f1 = [m for m in T.B.pieces if m[0] == "machines" and "Splitter" in m[1]]
        spl0 = T.fresh({"x": f1[0][2]["x"], "y": f1[0][2]["y"], "z": f1[0][2]["z"]}) if f1 else None
        si = (_free(spl0, "in") or [None])[0] if spl0 else None
        if mo and si:
            lu = (si["cx"] - frame.ox) * frame.u[0] + (si["cy"] - frame.oy) * frame.u[1]
            land = T.B.put("Conveyor Merger", lu, 4.0, site["z1"], (0.0, 1.0), "machines", attach=True)
            if land:
                land = T.fresh(land)
                lo = belts._port(land, "out")
                if lo and T.B.belt(lo, si):
                    back = min(_free(T.fresh(land), "in"), key=lambda c: (c["cy"] - land["y"]) * frame.v[1]
                               + (c["cx"] - land["x"]) * frame.v[0])
                    spl0, si = land, back
            o = belts.run(call, pos(mo), pos(si), belts._facing(spl0, si), belts._facing(miner, mo))
            if "error" in o:
                probs.append("ore belt: " + o["error"])
        else:
            probs.append("ore belt: no free Miner output or floor 1 splitter")
        # product out: the top floor's merger -> a lift down -> a box on the ground
        out = r["leaving"].get(spec[-1]["groups"][0]["out"])
        box_at = None
        if out:
            R = belts.Run(call)
            g = belts._ground(call, out["cx"], out["cy"] - 3.0, site["z1"])
            foot = R.lift({"x": out["cx"], "y": out["cy"], "z": out["cz"]}, g + 1.0)
            if not foot:
                probs.append("lift down: " + "; ".join(R.log[-2:]))
            else:
                bx, by = foot["x"], foot["y"] - 9.0
                b = call("build", query="Storage Container", x=bx, y=by, z=g, yaw=180)
                if "built" in b:
                    box = T.fresh({"x": bx, "y": by, "z": b["at"]["z"]})
                    i = (_free(box, "in") or [None])[0]
                    if i and "error" not in belts.run(call, foot, pos(i), belts._facing(box, i), (0.0, -1.0)):
                        box_at = box
                    else:
                        probs.append("belt into the product box")
                else:
                    probs.append("product box: " + str(b.get("reasons") or b.get("error")))
        else:
            probs.append("the top floor made nothing to send")
    finally:
        belts.set_tier(1)
    n = sum(g["n"] for fl in spec for g in fl["groups"])
    rate = RATE.get(product, 0) * (1 if node["purity"] == "Pure" else 0.5)
    report = (f"Built a {len(spec)}-floor {product} tower at ({site['ox']:.0f}, {site['oy']:.0f}) on the {node['purity']} "
              f"iron node at ({node['x']:.0f}, {node['y']:.0f}): {n} machines, about {rate:g}/min")
    report += (f", into the box at ({box_at['x']:.0f}, {box_at['y']:.0f})." if box_at else ".")
    if probs:
        report += f" {len(probs)} problems: " + "; ".join(probs[:4])
    return {"report": report, "problems": probs, "pieces": r["pieces"], "site": site}
