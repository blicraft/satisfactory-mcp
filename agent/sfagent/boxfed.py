"""Towers fed from containers (Steve, Dec 31: "start using resources we have on hand so that the tower of containers is
depleted"). No ore, no nodes: every floor is one straight cell,

    input boxes -> Assembler -> (Assembler, with a box for its other input) -> output box

so nothing needs a splitter, a lift or a crossing. The input boxes are filled from the storage containers near by
through the player's inventory, the way a player would carry them over. Floors stack 12 m apart.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Callable

from . import ask, factory, power, tower
from .factory import _free, _near
from .tower import CELL, FLOOR_H, Frame

Call = Callable[..., dict[str, Any]]

RIP = "Reinforced Iron Plate"
EIB = "Encased Industrial Beam"
MF_RIP = "Modular Frame From Plates"
# stages: (product, its box-fed inputs, clock %). A stage's other input is the stage before it. need: per product.
SPECS: dict[str, dict[str, Any]] = {
    # 5 RIP/min feeds 3.3 MF/min, one MF Assembler makes 2: the RIP one runs at 60% (less power, same output)
    "Modular Frame": {"stages": [(RIP, ["Iron Plate", "Screws"], 60), ("Modular Frame", ["Iron Rod"], 100)],
                      "need": {"Iron Plate": 9, "Screws": 18, "Iron Rod": 6}, "rate": 2.0},
    "Rotor": {"stages": [("Rotor", ["Iron Rod", "Screws"], 100)], "need": {"Iron Rod": 5, "Screws": 25}, "rate": 4.0},
    "Copper Sheet": {"stages": [("Copper Sheet", ["Copper Ingot"], 100)], "cls": "Constructor", "need": {"Copper Ingot": 2}, "rate": 10.0},
    # Dec 31: for Miner Mk.2 (10 each) and the next milestones; max leaves Steel Beams for Mk.3 belts
    EIB: {"stages": [(EIB, ["Steel Beam", "Concrete"], 100)], "need": {"Steel Beam": 3, "Concrete": 6}, "rate": 6.0, "max": 600},
    RIP: {"stages": [(RIP, ["Iron Plate", "Screws"], 100)], "need": {"Iron Plate": 6, "Screws": 12}, "rate": 5.0},
    # Dec 31 (elevator phase 3): 5,771 RIP in stock and both framework towers out of Modular Frames
    MF_RIP: {"stages": [("Modular Frame", [RIP, "Iron Rod"], 100)], "need": {RIP: 1.5, "Iron Rod": 6}, "rate": 2.0, "max": 1500},
    # a Stator Assembler makes 5/min, a Motor one wants 10: it runs at 50%. 350 cover the tier 5-6 milestones on the way to
    # Modular Engines. also: a full box that feeds something but is refilled by its own line: {item: (where, how many stay)}
    "Motor": {"stages": [("Stator", ["Steel Pipe", "Wire"], 100), ("Motor", ["Rotor"], 50)],
              "need": {"Steel Pipe": 6, "Wire": 16, "Rotor": 2}, "rate": 2.5, "max": 350,
              "also": {"Steel Pipe": ((-1085.0, -470.0, 224.0), 1500)}},
}
STACK = {"Wire": 500, "Cable": 200, "Iron Plate": 200, "Screws": 500, "Iron Rod": 200, "Modular Frame": 50, "Copper Ingot": 100, "Copper Sheet": 200, "Steel Beam": 200, "Concrete": 500, RIP: 100, "Rotor": 100, "Steel Pipe": 200}
SLOTS = 24
MAX_FLOORS, HOURS = 3, 5.0
NV = 3  # tiles are 8 m: a floor is 64 x 24 m
# The cell's middle line. Measured in game (Dec 31): a container's middle must be 5 m in from the deck's edge and over
# 6.4 m from the next container's ("surface too uneven", or it sits 2.7 m up on its neighbour); nothing exactly on a multiple of 8 (a tile seam).
V0 = 9.0
BOX_V = (V0 - 3.7, V0 + 3.7)
SIDE_V = V0 + 9.2
PIECES = Path.home() / ".sfagent" / "boxfed_pieces.json"
ORDER_RE = re.compile(r"\b(?:build|make|produce|turn|use)\b.*\b(modular frames?|rotors?|reinforced (?:iron )?plat\w*|rips?|copper sheets?|encased (?:industrial )?beams?)\b.*"
                      r"\b(?:from|using|out of|with)\b.*\b(?:depot|storage|containers?|stock|on hand|stored)\b", re.I)


def product_of(text: str) -> str | None:
    """'build a modular frame tower from the depot' -> 'Modular Frame'."""
    if re.search(r"\b(?:build|make|need|want)\b.*\bcopper sheets?\b.*\b(?:line|tower|production|factory)\b", text, re.I):
        return "Copper Sheet"  # Dec 31: from the node it found no level ground; the depot holds plenty of ingots
    if re.search(r"\b(?:build|make|need|want|produce)\b.*\bencased (?:industrial )?beams?\b", text, re.I) \
            and not re.search(r"\b(?:inventory|pockets?)\b", text, re.I):
        return EIB
    if re.search(r"\b(?:build|make|need|want|produce)\b.*\b(?<!turbo )motors?\b.*\b(?:line|tower|production|factory|depot|storage|containers?|stock)\b", text, re.I) \
            and not re.search(r"\b(?:inventory|pockets?)\b", text, re.I):
        return "Motor"
    if re.search(r"\b(?:build|make|produce)\b.*\bmodular frames?\b.*\b(?:from|using|out of|with)\b.*\b(?:reinforced|rips?|plates?)\b", text, re.I):
        return MF_RIP
    m = ORDER_RE.search(text)
    if not m or re.search(r"\b(?:inventory|pockets?)\b", text, re.I):
        return None
    w = m.group(1).lower()
    return "Modular Frame" if w.startswith("modular") else "Rotor" if w.startswith("rotor") else "Copper Sheet" if w.startswith("copper") else RIP


def stock(call: Call, at: tuple[float, float, float], r: float) -> dict[str, int]:
    """What the containers within r of at hold."""
    out: dict[str, int] = {}
    seen = set()
    for z in range(int(at[2] - r), int(at[2] + r) + 20, 20):  # the whole stack: the depot is 134 m tall
        for m in call("get_machine_status", near_x=at[0], near_y=at[1], near_z=float(z), radius_m=r, limit=100,
                      **{"class": "Storage"}).get("machines", []):
            k = (round(m["x"]), round(m["y"]), round(m["z"]))
            if k in seen or math.dist((m["x"], m["y"], m["z"]), at) > r or any(
                    c["dir"] == "out" and c.get("connected") for c in m.get("connections", [])):
                continue  # a box that feeds a machine isn't stock
            seen.add(k)
            for i, n in (m.get("storedItems") or {}).items():
                out[i] = out.get(i, 0) + int(n)
    return out


def amounts(product: str, have: dict[str, int], floors: int) -> tuple[int, dict[str, int]]:
    """(how many each floor can make, items per floor's boxes): even shares of the stock, at most a box of each."""
    need = SPECS[product]["need"]
    n = min(min(have.get(i, 0) // floors, SLOTS * STACK[i]) // k for i, k in need.items())
    n = min(n, SPECS[product].get("max", n * floors) // floors)
    return int(n), {i: int(n * k) for i, k in need.items()}


def floors_for(product: str, have: dict[str, int]) -> int:
    """The fewest floors (least power) that use up nearly all of the stock within HOURS."""
    best = max(f * amounts(product, have, f)[0] for f in range(1, MAX_FLOORS + 1))
    for f in range(1, MAX_FLOORS + 1):
        n = amounts(product, have, f)[0]
        if n * f >= 0.85 * best and n / SPECS[product]["rate"] <= HOURS * 60:
            return f
    return MAX_FLOORS


def carry(call: Call, item: str, n: int, src: tuple[float, float, float], r: float, box: dict[str, float]) -> int:
    """n of item from the containers within r of src into the box; how many arrived."""
    done = 0
    while done < n:
        got = call("stash", near_x=src[0], near_y=src[1], near_z=src[2], radius_m=r,
                   take=[{"item": item, "count": min(n - done, 8 * STACK[item])}])
        took = int((got.get("taken") or {}).get(item, 0))
        if took <= 0:
            break
        held = {i["item"] for i in call("get_player_inventory").get("items", [])}
        put = call("stash", near_x=box["x"], near_y=box["y"], near_z=box["z"], radius_m=2.5, keep=sorted(held - {item}))
        k = int((put.get("moved") or {}).get(item, 0))
        done += k
        if k < took:
            break
    return done


def cell(T: factory.Tower, k: int, spec: dict[str, Any]) -> dict[str, Any]:
    """Floor k: its input boxes {item: box} and its output box."""
    B, top = T.B, T.z1 + k * FLOOR_H
    along = (1.0, 0.0)
    boxes: dict[str, Any] = {}
    prev = None
    u = 22.0
    for s, (product, items, clock) in enumerate(spec["stages"]):
        m = B.put(spec.get("cls", "Assembler"), u, V0, top, along, "machines")
        if not m:
            return {"boxes": boxes, "out": None}
        r = T.call("set_recipe", x=m["x"], y=m["y"], z=m["z"], product=product, radius_m=2)
        if "error" in r:
            B.problems.append(f"recipe {product}: {r['error']}")
        if clock != 100:
            T.call("set_clock", x=m["x"], y=m["y"], z=m["z"], percent=clock, radius_m=1)
        spots = [(6.0, V0)] if s == 0 and len(items) == 1 else [(6.0, v) for v in BOX_V] if s == 0 else [(u - 23.0, SIDE_V)]
        for item, (bu, bv) in zip(items, spots):
            box = B.put("Storage Container", bu, bv, top, along, "boxes")
            if box and abs(box["z"] - top) > 0.6:
                B.problems.append(f"the {item} box stands {box['z'] - top:.1f} m off the floor")
            elif box:
                boxes[item] = box
        for item in items:  # every box first: a belt already there got in the way of the next box
            if item in boxes:
                o = (_free(T.fresh(boxes[item]), "out") or [None])[0]
                i = _near(_free(T.fresh(m), "in"), o) if o else None
                if i:
                    B.belt(o, i)
        if prev:  # after the box took the opening on its side, the other one is the last stage's
            o, i = (_free(T.fresh(prev), "out") or [None])[0], (_free(T.fresh(m), "in") or [None])[0]
            if o and i:
                B.belt(o, i)
        prev, u = m, u + 23.0
    end = B.put("Storage Container", u - 10.0, V0, top, along, "boxes")
    o, i = (_free(T.fresh(prev), "out") or [None])[0], (_free(T.fresh(end), "in") or [None])[0] if end else None
    if o and i:
        B.belt(o, i)
    return {"boxes": boxes, "out": end}


def _failed(call: Call, product: str) -> dict[str, Any] | None:
    """The site of a tower that didn't come out right last time: its machines come down, its floors are used again."""
    old = json.loads(PIECES.read_text()) if PIECES.exists() else {}
    if not isinstance(old, dict) or old.get("ok", True) or old.get("product") != product:
        return None
    tower.take_down(call, [p for p in old["pieces"] if p[0] != "tile"])
    return old["site"]


def depot(boxes: list[dict[str, Any]], need: dict[str, int]) -> dict[str, Any]:
    """The container whose neighbours together could make the most (Dec 31: Steve had walked off and the boxes near him
    held none of it)."""
    def makes(b: dict[str, Any]) -> tuple[int, int, int]:
        pile = [o for o in boxes if math.dist((b["x"], b["y"]), (o["x"], o["y"])) < 25]
        held = {i: sum(int(e["count"]) for o in pile for e in o.get("items", []) if e["item"] == i) for i in need}
        each = [held[i] // k for i, k in need.items()]
        return min(each), sum(each), len(pile)
    return max(boxes, key=makes)


def build(call: Call, product: str, near: tuple[float, float], src_r: float = 48.0) -> dict[str, Any]:
    """The tower by the containers near `near`, its boxes filled and its power wired."""
    spec = SPECS[product]
    boxes = [m for m in call("list_storages", near_x=near[0], near_y=near[1], near_z=0.0, radius_m=2500, limit=200).get("storages", [])]
    if not boxes:
        return {"error": "I see no storage containers with anything in them within 2.5 km"}
    # Dec 31: it picked the last beam line's own input boxes as the depot and said "0 Steel Beam, 0 Concrete"
    fed = ask.feeding(ask._net(call))
    boxes = [b for b in boxes if ask._at(b) not in fed] or boxes
    d = depot(boxes, spec["need"])
    pile = [b for b in boxes if math.dist((b["x"], b["y"]), (d["x"], d["y"])) < 25]
    zs = [b["z"] for b in pile]  # Dec 31: a fixed 48 m sphere missed the top 12 boxes (685 Modular Frames in one)
    src = (d["x"], d["y"], (min(zs) + max(zs)) / 2)
    src_r = max(src_r, 3 + max(math.dist((b["x"], b["y"], b["z"]), src) for b in pile))
    have = stock(call, src, src_r)
    where = {i: (src, src_r) for i in spec["need"]}
    for i in spec["need"]:  # Dec 31: the Steel Beams lay in one box by tower 1, not in the depot
        for b in sorted(boxes, key=lambda b: -sum(int(e["count"]) for e in b.get("items", []) if e["item"] == i)) if not have.get(i) else []:
            at = (b["x"], b["y"], b["z"])
            if n := stock(call, at, 2.5).get(i, 0):  # not a box that feeds a machine
                have[i], where[i] = n, (at, 2.5)
                break
    for i, (at, stay) in spec.get("also", {}).items():
        full = sum(int(e["count"]) for st in call("list_storages", near_x=at[0], near_y=at[1], near_z=at[2], radius_m=2.5, limit=3).get("storages", [])
                   for e in st.get("items", []) if e["item"] == i) - stay
        if full > have.get(i, 0):
            have[i], where[i] = full, (at, 2.5)
    floors = floors_for(product, have)
    each, fill = amounts(product, have, floors)
    if each < 10:
        return {"error": f"the containers there don't hold enough for {product}: "
                         + ", ".join(f"{have.get(i, 0)} {i}" for i in spec["need"])}
    nu = 8 if len(spec["stages"]) > 1 else 5
    keep, factory.NU = factory.NU, nu  # find_site and Tower size themselves by it
    try:
        site = _failed(call, product) or factory.find_site(call, (src[0], src[1] + src_r + 24), nv=NV, max_r=260, z=min(b["z"] for b in boxes))
        if site:  # the filled boxes must be out of reach of the next "take"
            if any(math.dist((site["ox"] + u, site["oy"] + v), src[:2]) < src_r + 6 for u in (6, 22) for v in (4, 16)):
                site = None
        if not site:
            return {"error": f"no clear, level {nu * CELL + 8:.0f} x {NV * CELL + 8:.0f} m patch near the containers"}
        call("save_game", name=f"MCP before {product.lower()} boxes")
        T = factory.Tower(call, Frame(site["ox"], site["oy"], (1.0, 0.0), (0.0, 1.0)), site["z1"], nv=NV)
        cells = []
        for k in range(floors):
            T.B.deck(k, nu, NV)
            cells.append(cell(T, k, spec))
    finally:
        factory.NU = keep
    probs = T.B.problems
    PIECES.parent.mkdir(exist_ok=True)
    PIECES.write_text(json.dumps({"product": product, "site": site, "ok": not probs, "pieces": T.B.pieces}))
    if probs:  # never pour the stock into a tower that doesn't work
        return {"report": f"Built a {floors}-floor {product} tower at ({site['ox']:.0f}, {site['oy']:.0f}) but left it empty: "
                          f"{len(probs)} problems: " + "; ".join(probs[:4]), "problems": probs, "site": site,
                "pieces": T.B.pieces}
    mine: dict[str, int] = {}
    for i in call("get_player_inventory").get("items", []):
        mine[i["item"]] = mine.get(i["item"], 0) + int(i.get("count", 0))
    for c in cells:
        for item, box in c["boxes"].items():
            got = carry(call, item, fill[item], *where[item], box)
            if got < fill[item]:
                probs.append(f"{item}: {got} of {fill[item]} in the box at z {box['z']:.0f}")
    for item in fill:  # carrying puts the player's own ones in the box too: the same number back
        if n := mine.get(item, 0):
            at, r = where[item]
            call("stash", near_x=at[0], near_y=at[1], near_z=at[2], radius_m=r, take=[{"item": item, "count": n}])
    probs += wire(call, site, nu)
    out = [{"x": c["out"]["x"], "y": c["out"]["y"], "z": c["out"]["z"]} for c in cells if c["out"]]
    text = (f"Built a {floors}-floor {product} tower at ({site['ox']:.0f}, {site['oy']:.0f}), fed from the containers: "
            f"{floors * spec['rate']:g}/min, about {each * floors} in all, into the box at the end of each floor.")
    if probs:
        text += f" {len(probs)} problems: " + "; ".join(probs[:4])
    return {"report": text, "problems": probs, "site": site, "pieces": T.B.pieces, "out": out}


def wire(call: Call, site: dict[str, Any], nu: int) -> list[str]:
    """Power for every machine on the site, joined to the nearest live pole outside it."""
    cx, cy = site["ox"] + nu * CELL / 2, site["oy"] + NV * CELL / 2
    inside = lambda p: abs(p["x"] - cx) < nu * CELL / 2 + 2 and abs(p["y"] - cy) < NV * CELL / 2 + 2
    r = power.wire_area(call, [m for m in power.machines(call, cx, cy, nu * CELL / 2 + 4) if inside(m)])
    if not r["poles"]:
        return r["problems"]
    ends = [p for p in call("power_check", near_x=cx, near_y=cy, radius_m=300).get("powerPoles", [])
            if p.get("powered") and not inside(p) and any(s.get("free") for s in p.get("sockets", []))]
    low = r["poles"][0]
    near = min(ends, key=lambda p: math.dist((p["x"], p["y"], p["z"]), (low["x"], low["y"], low["foot"])), default=None)
    if not near:
        return [*r["problems"], "no live power pole with a free slot within 300 m"]
    s = near["sockets"][0]
    h = power.heights(call, min(low["x"], s["px"]) - 60, min(low["y"], s["py"]) - 60, max(low["x"], s["px"]) + 60, max(low["y"], s["py"]) + 60)
    t = power.trunk(call, low, s, h)
    return [*r["problems"], *([f"power line: {t['error']}"] if t.get("error") else [])]


# Steve's Versatile Framework towers and the box each one takes its Modular Frames from.
FRAME_BOXES = {"tower1": {"x": -1086.0, "y": -1268.0, "z": 33.5}, "tower2": {"x": -1110.0, "y": -476.0, "z": 223.5}}
CLOCKS = Path(__file__).resolve().parents[2] / "devcycle" / "clock_restore.json"
REFILL_RE = re.compile(r"\b(?:refill|top up|restart)\b.*\btowers?\b.*\bmodular frames?\b.*\bkeep(?:ing)? (\d+)\b", re.I)


def refill(call: Call, keep: int) -> dict[str, Any]:
    """Share the Modular Frames beyond `keep` between the Versatile Framework towers. A tower that ran dry was slowed
    down (clock_restore.json): its machines go back to their old speed first, and a tower where that fails gets none."""
    item = "Modular Frame"
    got = call("list_storages", near_x=-1100.0, near_y=-900.0, near_z=50.0, radius_m=3000, limit=500).get("storages", [])
    boxes: dict[tuple, dict[str, Any]] = {}
    for b in got:
        for m in call("get_machine_status", near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=1.5,
                      **{"class": "Storage"}).get("machines", []):
            boxes[(round(m["x"]), round(m["y"]), round(m["z"]))] = m
    stocked = [m for m in boxes.values() if (m.get("storedItems") or {}).get(item)
               and not any(c["dir"] == "out" and c.get("connected") for c in m.get("connections", []))]
    total = sum(int(m["storedItems"][item]) for m in stocked)
    spare = total - keep
    if spare < len(FRAME_BOXES):
        return {"error": f"the containers hold {total} {item}s, so none are spare after keeping {keep}"}
    if any(i["item"] == item for i in call("get_player_inventory").get("items", [])):
        return {"error": f"you're carrying {item}s: put them in a container first, so I don't use yours"}
    call("save_game", name="MCP before frame refill")
    clocks = json.loads(CLOCKS.read_text(encoding="utf-8")) if CLOCKS.exists() else {}
    problems, ready = [], []
    for t in FRAME_BOXES:
        bad = []
        for m in clocks.get(t, []):
            want = m.get("restore", 100)
            r = call("set_clock", x=m["x"], y=m["y"], z=m["z"], percent=want, radius_m=1.5)
            if "error" in r or abs(float(r.get("clockPercent", want)) - want) > 0.6:
                bad.append(f"{t} {m['class']} at ({m['x']}, {m['y']}, {m['z']}): {r.get('error', 'wrong speed')}")
        problems += bad
        if not bad:
            ready.append(t)
    stocked.sort(key=lambda m: -int(m["storedItems"][item]))
    left = {id(m): int(m["storedItems"][item]) for m in stocked}
    put = {}
    for k, t in enumerate(ready):
        want = (spare + k) // len(FRAME_BOXES)
        done = 0
        for m in stocked:
            n = min(want - done, left[id(m)])
            if n > 0:
                c = carry(call, item, n, (m["x"], m["y"], m["z"]), 1.5, FRAME_BOXES[t])
                left[id(m)] -= c
                done += c
                if c < n:
                    break
        put[t] = done
        if done < want:
            problems.append(f"{t}: {done} of {want} {item}s arrived")
    text = "Put " + (", ".join(f"{n} {item}s in {t}" for t, n in put.items()) or "nothing in") + f"; {total - sum(put.values())} kept."
    return {"report": text + (" Problems: " + "; ".join(problems) if problems else ""), "problems": problems, "put": put}
