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

from . import belts
from .tower import CELL, FLOOR_H, HALL, Builder, Frame

Call = Callable[..., dict[str, Any]]

PORT_IN = {"Smelter": 3.0, "Constructor": 3.0, "Assembler": 6.0}
PORT_OUT = {"Smelter": 2.0, "Constructor": 3.0, "Assembler": 5.0}
ROW = {"Smelter": 10.0, "Constructor": 11.0, "Assembler": 14.0}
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
    def __init__(self, call: Call, frame: Frame, z1: float) -> None:
        self.call, self.f, self.z1 = call, frame, z1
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
        mir = (lambda p: p) if k % 2 == 0 else (lambda p: self.L - p)
        du = 1.0 if k % 2 == 0 else -1.0
        B.deck(k, NU, NV)
        v = HALL + 6.0
        made: dict[str, list[dict[str, Any]]] = {}  # stream -> machines (or a pass port) feeding it
        passes: dict[str, dict[str, Any]] = {}
        for g in spec["groups"]:
            cls = g["cls"]
            u_m = 20.0  # mid-tile (a seam let the aim fall through)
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
            for m, name in zip(ms, outs):
                made.setdefault(name, []).append(m)
            v += 2.0
        # Each stream made here leaves through a merger at the hallway edge (its own slot along u).
        leaving: dict[str, dict[str, float]] = {}
        slots = iter(SLOTS)
        for name, srcs in [*made.items(), *((n, [p]) for n, p in passes.items())]:
            u_e = next(slots)
            end = B.put("Conveyor Merger", mir(u_e), 1.5, top, (0.0, -1.0), "machines", attach=True)
            if not end:
                continue
            end = self.fresh(end)
            for src in srcs:
                o = src if "cx" in src and "class" not in src else (_free(self.fresh(src), "out") or [None])[0]
                end = self.fresh(end)
                if o:
                    B.belt(o, _near(_free(end, "in"), o))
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


def find_site(call: Call, near: tuple[float, float], avoid: list[tuple[float, float]] | None = None,
              floors: int = 5) -> dict[str, Any] | None:
    """A clear, fairly level 48 x 56 m patch on the world grid within ~150 m of near: no buildables, no foundations,
    not water. Returns {"ox", "oy", "z1"}."""
    w, h = NU * CELL + 8, NV * CELL + 8
    best = None
    for r in range(0, 160, 16):
        for a in range(0, 360, 30 if r else 360):
            cx = round((near[0] + r * math.cos(math.radians(a))) / CELL) * CELL
            cy = round((near[1] + r * math.sin(math.radians(a))) / CELL) * CELL
            x0, y0 = cx - w / 2, cy - h / 2
            g = call("ground_grid", x0=x0, y0=y0, x1=x0 + w, y1=y0 + h, step_m=4.0)
            zs = sorted(z for z in g.get("floor", []) if z is not None)
            if not zs or zs[0] < -21.0 or zs[-1] - zs[0] > 10.0:  # water, or a cliff
                continue
            items = call("find_buildables", near_x=cx, near_y=cy, near_z=zs[-1], radius_m=math.hypot(w, h) / 2,
                         limit=50).get("items", [])
            items = [i for i in items if x0 <= i["x"] <= x0 + w and y0 <= i["y"] <= y0 + h]
            tiles = [t for t in call("lightweight_list", x=cx, y=cy, radius_m=math.hypot(w, h) / 2).get("items", [])
                     if x0 <= t["x"] <= x0 + w and y0 <= t["y"] <= y0 + h]
            if items or tiles:
                continue
            z1 = math.ceil(zs[int(len(zs) * 0.9)]) + 0.5
            best = {"ox": x0 + 4.0, "oy": y0 + 4.0, "z1": z1}
            return best
    return best


def build(call: Call, spec: list[dict[str, Any]], frame: Frame, z1: float,
          first: dict[str, dict[str, float]]) -> dict[str, Any]:
    """Build every floor; first: stream -> free output already reaching floor 1 (none: belt the ore in later)."""
    T = Tower(call, frame, z1)
    arriving = dict(first)
    leaving: dict[str, dict[str, float]] = {}
    for k, fl in enumerate(spec):
        leaving = T.floor(k, fl, arriving)
        if k + 1 < len(spec):
            arriving = T.up(k, leaving)
    return {"leaving": leaving, **T.B.counts, "problems": T.B.problems, "pieces": T.B.pieces}
