"""Building at real cost (Steve, Dec 31: "I'm turning off unlimited resources and power, make sure that rusty is ready").

stocked     every build call Rusty makes: refused for lack of parts -> fetch them from the storage containers, try again
missing     what a whole job needs beyond the inventory and the containers (asked before a tower starts)
full_load   what every machine draws when it runs: idle lines wake up as soon as their boxes are emptied
Never touched: a box that feeds a machine, and the parts in RESERVE.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any, Callable

from . import power

Call = Callable[..., dict[str, Any]]

TOOLS = {"build", "build_belt", "build_many", "build_pipe", "wire", "wire_chain", "upgrade"}
RESERVE = {"Modular Frame": 900}  # Steve, Dec 31: kept for the next milestones
BATCH = 50  # parts per trip, so a row of belts isn't a trip each
SPARE_MW = 25.0  # left free below the generators' limit: over it, the whole grid trips
_costs: dict[str, dict[str, int]] = {}


def free_builds(call: Call) -> bool:
    return bool((call("get_progress").get("gameSettings") or {}).get("noBuildCost"))


def boxes(call: Call) -> list[dict[str, Any]]:
    """Containers with something in them, anywhere on the map; those feeding a machine left out."""
    out = []
    for b in call("list_storages", near_x=0.0, near_y=0.0, near_z=0.0, radius_m=20000, limit=200).get("storages", []):
        items: Counter = Counter()
        for i in b.get("items", []):
            items[i["item"]] += int(i["count"])
        if items and b.get("x") is not None:
            out.append({"x": b["x"], "y": b["y"], "z": b.get("z", 0.0), "items": items})
    return out


def _feeds(call: Call, b: dict[str, Any]) -> bool:
    ms = call("get_machine_status", near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=1.5, **{"class": "Storage"}).get("machines", [])
    return any(c.get("dir") == "out" and c.get("connected") for m in ms for c in m.get("connections", []))


def fetch(call: Call, want: dict[str, int], at: tuple[float, float], reserve: bool = True) -> dict[str, int]:
    """Up to want of each item from the containers nearest to at into the player's inventory; what arrived."""
    got: dict[str, int] = {}
    bs = sorted(boxes(call), key=lambda b: math.dist((b["x"], b["y"]), at))
    for item, n in want.items():
        room = sum(b["items"].get(item, 0) for b in bs) - (RESERVE.get(item, 0) if reserve else 0)
        n = min(n, room)
        for b in bs:
            k = min(n - got.get(item, 0), b["items"].get(item, 0))
            if k <= 0 or _feeds(call, b):
                continue
            r = call("stash", take=[{"item": item, "count": k}], near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=1.5)
            got[item] = got.get(item, 0) + int((r.get("taken") or {}).get(item, 0))
    return {i: n for i, n in got.items() if n}


def cost(call: Call, name: str) -> dict[str, int]:
    if name not in _costs:
        from .macros import _build_cost
        c = _build_cost(call, name, {})
        if c is None:
            return {}
        _costs[name] = c
    return _costs[name]


def _short(call: Call, r: dict[str, Any], args: dict[str, Any]) -> dict[str, int]:
    """What one refused build lacks. The game says 'Missing materials' without naming them for a long belt."""
    if r.get("error") == "not enough materials":
        return {m["item"]: int(m["need"]) - int(m.get("have", 0)) for m in r.get("missing", [])}
    if "FGCDUnaffordable" in str(r.get("reasons", "")) and args.get("query"):
        pts = [args.get(k) for k in ("from_x", "from_y", "from_z", "to_x", "to_y", "to_z")]
        long = math.dist(pts[:3], pts[3:]) if None not in pts else abs(float(args["top_z"]) - float(args.get("z", 0))) if "top_z" in args else 0
        want = Counter({i: n * max(1, math.ceil(long / 2)) for i, n in cost(call, str(args["query"])).items()})
        if "from_x" in args:  # a belt ending free stands on a pole, and the pole's Concrete is asked for too
            want.update(cost(call, "Conveyor Pole"))
        return dict(want)
    return {}


def stocked(call: Call, tool: str, args: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
    """r, or the result of trying again with the missing parts fetched."""
    if tool not in TOOLS:
        return r
    at = (float(args.get("x", args.get("from_x", args.get("x1", 0.0)))), float(args.get("y", args.get("from_y", args.get("y1", 0.0)))))
    for _ in range(8 if tool == "build_many" else 3):  # a second kind of part may turn up short once the first is there
        if tool == "build_many":
            bad = [(k, x) for k, x in enumerate(r.get("results", [])) if _short(call, x, args["items"][k])]
            if not bad:
                return r
            want: Counter = Counter()
            for k, x in bad:
                one = args["items"][k]
                want.update(cost(call, str(one.get("query"))) or _short(call, x, one))
            at = (float(args["items"][bad[0][0]]["x"]), float(args["items"][bad[0][0]]["y"]))
        else:
            want = Counter(_short(call, r, args))
            if not want:
                return r
        if not fetch(call, {i: max(n, BATCH) for i, n in want.items()}, at):
            return r
        if tool == "build_many":
            again = call(tool, **{**args, "items": [args["items"][k] for k, _ in bad]})
            for (k, _), x in zip(bad, again.get("results", [])):
                r["results"][k] = x
            r["built"] = int(r.get("built", 0)) + int(again.get("built", 0))
            r["failed"] = sum("error" in x or "reasons" in x and "built" not in x for x in r["results"])
        else:
            r = call(tool, **args)
    return r


def missing(call: Call, pieces: Counter, items: dict[str, int] | None = None) -> dict[str, int]:
    """Parts the pieces need beyond the inventory and the containers (nothing when building is free)."""
    prog = call("get_progress")
    if (prog.get("gameSettings") or {}).get("noBuildCost"):
        return {}
    need: Counter = Counter(items or {})
    for name, n in pieces.items():
        for item, k in cost(call, name).items():
            need[item] += n * k
    have: Counter = Counter({k: int(v) for k, v in (prog.get("inventory") or {}).items()})
    for b in boxes(call):
        if any(i in need for i in b["items"]) and not _feeds(call, b):
            have.update(b["items"])
    for i, n in RESERVE.items():
        have[i] = max(0, have[i] - n)
    return {i: n - have[i] for i, n in need.items() if n > have[i]}


def full_load(call: Call) -> float:
    """MW when everything runs at its clock. A machine whose input box is empty and not belted can't run: left out."""
    ms: dict[tuple, dict[str, Any]] = {}
    done: set[tuple[int, int]] = set()
    todo = {(round(i["x"] / 80), round(i["y"] / 80)) for i in call("list_buildables", max=5000).get("items", [])
            if not i.get("hidden") and "x" in i}
    empty: set[tuple] = set()
    while todo:  # that list stops at 1000 pieces, so look round every machine found as well
        c = todo.pop()
        if c in done:
            continue
        done.add(c)
        for z in (0.0, 80.0, 180.0, 260.0):
            for m in call("get_machine_status", near_x=c[0] * 80.0, near_y=c[1] * 80.0, near_z=z, radius_m=80, limit=100).get("machines", []):
                k = (round(m["x"]), round(m["y"]), round(m["z"]))
                if k in ms:
                    continue
                ms[k] = m
                todo.add((round(m["x"] / 80), round(m["y"] / 80)))
                if "Storage" in m["class"] and not m.get("storedItems") and not any(
                        x["dir"] == "in" and x.get("connected") for x in m.get("connections", [])):
                    empty.add(k)
    def starved(m: dict[str, Any]) -> bool:
        return any(x["dir"] == "in" and (p := x.get("peer")) and (round(p["x"]), round(p["y"]), round(p["z"])) in empty
                   for x in m.get("connections", []))
    return power.demand([m for m in ms.values() if m["class"] in power.MW and not m.get("paused") and not starved(m)])


def check(call: Call, pieces: Counter, mw: float) -> str | None:
    """Why a big job can't start at real cost, in one line; None when it can."""
    why = []
    lack = missing(call, pieces)
    if lack:
        why.append("the containers are short " + ", ".join(f"{n} {i}" for i, n in sorted(lack.items())))
    prog = call("get_progress")
    if not (prog.get("gameSettings") or {}).get("noPower"):
        cap, load = float((prog.get("power") or {}).get("availableMW", 0)), full_load(call)
        if load + mw + SPARE_MW > cap:
            why.append(f"this needs {mw:.0f} MW, and with every line running {load:.0f} of the {cap:.0f} MW is already spoken "
                       "for: more generators first")
    return "I didn't start: " + "; ".join(why) if why else None


def tower_pieces(spec: list[dict[str, Any]], tiles: int, tier: int = 2) -> tuple[Counter, float]:
    """(roughly every piece of a tower, its MW). Belts and lifts from the towers built so far: about 30 parts a machine."""
    from . import tower  # its tile name has a narrow space in it, as the game spells it
    n: Counter = Counter()
    for f in spec:
        for g in f["groups"]:
            n[g["cls"]] += int(g["n"])
        n["Storage Container"] += len(f.get("boxes", {}))
    mw = sum(power.MW.get(f"Build_{c}Mk1_C", 0) * k for c, k in n.items())
    k = sum(v for c, v in n.items() if c != "Storage Container")
    n.update({tower.DECK_Q: tiles, f"Conveyor Belt Mk.{tier}": 30 * k, "Conveyor Splitter": k, "Conveyor Merger": k,
              "Power Pole Mk.1": k, "Power Line": 4 * k, "Storage Container": 1})
    return n, float(mw)
