"""Watch-me-play patterns: turn a recording of your builds into a layout a bot can rebuild elsewhere.

A recording (from the companion API's start_recording / stop_recording) lists
what was built, where, and how it was belted, wired and set up. A pattern keeps
the same pieces relative to an anchor (the first miner's node, or the first
piece), so it can be rebuilt at another node with one call. Power that came
from outside the recording (your generator) becomes "connect this piece to the
nearest powered connector".

v1 limits: same orientation as recorded (no rotation yet), the anchor
resource must match (an iron pattern goes on iron), and pieces removed during
the recording are dropped.
"""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

from .macros import (claim, where, BELT_QUERY, GRID_NEED, LINE_QUERY, MACHINE_MW, POLE_QUERY, SHORT, _grid, check_can_build,
                     connect_power, line_units, run_cost, summarize_area, tell_player, why)

Call = Callable[..., dict[str, Any]]
Wait = Callable[[float], None]
BOT_REACH_M = 25.0  # stay a little inside the 30 m build reach

PATTERN_TOOLS = [
    {"name": "list_patterns",
     "description": "Saved build patterns learned from watching the player: name, what it makes, pieces, note.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "build_pattern",
     "description": ("Rebuild a saved pattern: same pieces, belts, recipes and power as recorded, placed on the nearest "
                     "free node of the pattern's resource (or at node_x/node_y/node_z), then checked."),
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "node_x": {"type": "number"}, "node_y": {"type": "number"},
         "node_z": {"type": "number"}}, "required": ["name"]}},
]
PATTERN_NAMES = {t["name"] for t in PATTERN_TOOLS}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "pattern"


def pattern_from_recording(rec: dict[str, Any], name: str, note: str = "") -> dict[str, Any]:
    events = rec.get("events", [])
    removed = {e["id"] for e in events if e["type"] == "dismantle"}
    builds = [e for e in events if e["type"] == "build" and e["id"] not in removed]
    if not builds:
        raise ValueError("the recording has no buildings in it")
    index = {e["id"]: i for i, e in enumerate(builds)}
    anchor = next((e for e in builds if e.get("node")), builds[0])
    ax, ay, az = anchor["x"], anchor["y"], anchor["z"]
    pieces = [{"i": i, "query": e["query"], "cls": e["cls"], "dx": round(e["x"] - ax, 2), "dy": round(e["y"] - ay, 2),
               "dz": round(e["z"] - az, 2), "yaw": e.get("yaw", 0)} for i, e in enumerate(builds)]
    belts = [{"from": index[e["frm"]], "out": e["out"], "to": index[e["to"]], "in": e["inp"], "tier": e.get("tier")}
             for e in events if e["type"] == "belt" and e["frm"] in index and e["to"] in index]
    wires = [{"a": index[e["a_id"]], "b": index[e["b_id"]]} for e in events
             if e["type"] == "wire" and e["a_id"] in index and e["b_id"] in index]
    external = []
    for e in events:
        if e["type"] in ("wire", "power_link"):
            inside = [x for x in (e["a_id"], e["b_id"]) if x in index]
            if len(inside) == 1:  # one end is outside the recording: an existing power source
                external.append(index[inside[0]])
    recipes = {}
    for e in events:
        if e["type"] == "recipe" and e["id"] in index:
            recipes[index[e["id"]]] = e["product"]  # the last recipe set wins
    products = sorted(set(recipes.values()))
    return {
        "name": name, "slug": slug(name), "note": note[:200], "created": time.strftime("%Y-%m-%d"),
        "learnedFrom": rec.get("who", "player"), "anchorResource": (anchor.get("node") or {}).get("resource"),
        "makes": products, "pieces": pieces, "belts": belts, "wires": wires,
        "powerFromOutside": sorted(set(external)), "recipes": [{"i": i, "product": p} for i, p in sorted(recipes.items())],
    }


class PatternLibrary:
    def __init__(self, folder: str | Path = "patterns") -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def save(self, pattern: dict[str, Any]) -> Path:
        path = self.folder / f"{pattern['slug']}.json"
        path.write_text(json.dumps(pattern, indent=1), encoding="utf-8")
        return path

    @staticmethod
    def _load(path: Path) -> dict[str, Any] | None:
        """A saved pattern, or None for anything else in the folder (the crew's lines.json lives here too:
        reading it as a pattern crashed every model order with "list indices must be integers")."""
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return d if isinstance(d, dict) and "name" in d and "pieces" in d else None

    def get(self, name: str) -> dict[str, Any] | None:
        path = self.folder / f"{slug(name)}.json"
        return self._load(path) if path.exists() else None

    def list(self) -> list[dict[str, Any]]:
        out = []
        for p in sorted(self.folder.glob("*.json")):
            d = self._load(p)
            if d:
                out.append({"name": d["name"], "makes": d.get("makes", []), "on": d.get("anchorResource"),
                            "pieces": len(d["pieces"]), "note": d.get("note", "")})
        return out


def _free_node_for(call: Call, resource: str, near: tuple[float, float]) -> dict[str, Any] | None:
    nodes = [n for n in call("get_resource_nodes", limit=1000).get("nodes", []) if n.get("resource") == resource]
    for n in sorted(nodes, key=lambda n: math.dist(near, (n["x"], n["y"]))):
        if not call("find_buildables", name="Miner", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=4).get("totalMatches"):
            return n
    return None


def build_pattern(call: Call, wait: Wait, pattern: dict[str, Any], args: dict[str, Any], bot: str | None = None) -> dict[str, Any]:
    problems: list[str] = []
    here = where(call, bot)
    if args.get("node_x") is not None and args.get("node_y") is not None:
        ax, ay = float(args["node_x"]), float(args["node_y"])
        az = float(args.get("node_z", here["z"]))
        for n in call("get_resource_nodes", limit=1000).get("nodes", []):
            if math.dist((n["x"], n["y"]), (ax, ay)) < 4:
                ax, ay, az = n["x"], n["y"], n["z"]
    elif pattern.get("anchorResource"):
        n = _free_node_for(call, pattern["anchorResource"], (here["x"], here["y"]))
        if not n:
            return {"error": f"no free {pattern['anchorResource']} node for pattern {pattern['name']}"}
        ax, ay, az = n["x"], n["y"], n["z"]
    else:
        ax, ay, az = here["x"] + 15, here["y"], here["z"]
    spots = [(ax + p["dx"], ay + p["dy"], az + p["dz"]) for p in pattern["pieces"]]
    cx, cy = sum(s[0] for s in spots) / len(spots), sum(s[1] for s in spots) / len(spots)
    radius = max(math.dist((cx, cy), s[:2]) for s in spots) + 8

    # Fair play: unlocks, materials and power for the whole pattern before placing anything, including the
    # poles and Cable to bring power from the nearest powered connection with a free slot.
    prog = call("get_progress")
    no_power_setting = bool((prog.get("gameSettings") or {}).get("noPower")) if "error" not in prog else False
    queries = [p["query"] for p in pattern["pieces"]]
    mw = sum(MACHINE_MW.get(p["cls"], 0.0) for p in pattern["pieces"])
    cable, run_poles, no_grid = 0, 0, False
    if not no_power_setting:
        for w in pattern["wires"]:
            cable += line_units(math.dist(spots[w["a"]][:2], spots[w["b"]][:2]))
        for i in pattern["powerFromOutside"]:
            src, max_m = _grid(call, spots[i][0], spots[i][1])
            if not src:
                no_grid = True
                continue
            k, units = run_cost(math.dist((src["px"], src["py"]), spots[i][:2]), max_m)
            run_poles, cable = run_poles + k, cable + units
    wired = not no_power_setting and (pattern["wires"] or pattern["powerFromOutside"])
    needs = check_can_build(call, queries + [POLE_QUERY] * run_poles, mw, (ax, ay, az),
                            also_unlocked=((BELT_QUERY,) if pattern["belts"] else ()) + ((LINE_QUERY,) if wired else ())
                            + ((POLE_QUERY,) if run_poles else ()),
                            extra_items={"Cable": cable} if cable else None, prog=prog)
    if no_grid and prog.get("fairPlay"):
        needs["grid"] = GRID_NEED
    if needs:
        msg = tell_player(call, f"pattern {pattern['name']}", needs, bot, pieces=queries + [POLE_QUERY] * run_poles)
        return {"error": "blocked: the player has been told what is needed", "needs": needs, "told": msg}

    pos = [here["x"], here["y"], here["z"]]
    claim_id = None

    def near(x: float, y: float, z: float) -> None:
        """Bots walk until the spot is within reach."""
        if bot and math.dist(pos[:2], (x, y)) > BOT_REACH_M:
            mv = call("bot_move", x=x, y=y, z=z)
            wait(float(mv.get("etaSeconds", 0)) + 1)
            pos[:] = [x, y, z]

    if bot:
        claim_id, taken = claim(call, x=cx, y=cy, radius_m=min(radius, 80), purpose=f"pattern {pattern['name']}")
        if taken:
            return {"error": f"site is taken: {taken}"}

    # Build pieces in recorded order, walking as needed.
    for p, (x, y, z) in zip(pattern["pieces"], spots):
        near(x, y, z)
        extra = {"flat_z": z} if p["cls"].startswith("Build_Foundation") else {}
        r = call("build", query=p["query"], x=x, y=y, z=z, yaw=p.get("yaw", 0), **extra)
        if "built" not in r:
            problems.append(f"{SHORT.get(p['cls'], p['query'])}: {why(r)}")
    st = call("get_machine_status", near_x=cx, near_y=cy, near_z=az, radius_m=radius + 10, limit=60)
    ms = st.get("machines", [])
    no_power = bool(st.get("noPower"))  # No Power game setting: no wiring needed

    def find(i: int) -> dict[str, Any] | None:
        p, (x, y, _) = pattern["pieces"][i], spots[i]
        cands = [m for m in ms if m["class"] == p["cls"] and math.dist((m["x"], m["y"]), (x, y)) < 2]
        return cands[0] if cands else None

    found = {i: find(i) for i, p in enumerate(pattern["pieces"]) if not p["cls"].startswith("Build_Foundation")}
    if any(v is None for v in found.values()):
        missing = [pattern["pieces"][i]["query"] for i, v in found.items() if v is None]
        problems.append(f"not built: {', '.join(missing)}")

    for b in pattern["belts"]:
        a, z_ = found.get(b["from"]), found.get(b["to"])
        if not a or not z_:
            continue
        o = [c for c in a["connections"] if c["dir"] == "out"][b["out"]]
        i = [c for c in z_["connections"] if c["dir"] == "in"][b["in"]]
        near(o["cx"], o["cy"], o["cz"])
        r = call("build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"], radius_m=2,
                 query=BELT_QUERY)
        if "built" not in r:
            problems.append(f"belt: {r.get('reasons') or r.get('error')}")
    for rc in pattern["recipes"]:
        m = found.get(rc["i"])
        if m:
            near(m["x"], m["y"], m["z"])
            r = call("set_recipe", x=m["x"], y=m["y"], z=m["z"], product=rc["product"], radius_m=2)
            if not r.get("recipeSet"):
                problems.append(f"recipe: {r.get('error')}")
    for i in [] if no_power else pattern["powerFromOutside"]:
        m = found.get(i)
        s = (m.get("powerSockets") or [None])[0] if m else None
        src, max_m = _grid(call, spots[i][0], spots[i][1])
        if not s or not src:
            problems.append("no powered connection with a free slot found to wire from")
            continue
        r = connect_power(call, src, s, max_m)
        if not (r.get("sameCircuit") or r.get("alreadyConnected")):
            problems.append(f"power: {why(r)}")
    for w in [] if no_power else pattern["wires"]:
        a, z_ = found.get(w["a"]), found.get(w["b"])
        if a and z_ and a.get("powerSockets") and z_.get("powerSockets"):
            p1, p2 = a["powerSockets"][0], z_["powerSockets"][0]
            r = call("wire", x1=p1["px"], y1=p1["py"], z1=p1["pz"], x2=p2["px"], y2=p2["py"], z2=p2["pz"])
            if not (r.get("sameCircuit") or r.get("alreadyConnected")):
                problems.append(f"wire: {why(r)}")

    wait(20)
    check = summarize_area(call, {"x": cx, "y": cy, "z": az, "radius_m": radius + 5})
    making = sorted({m["making"] for m in check["machines"] if m.get("making") and m["what"] in ("smelter", "constructor")})
    ok = set(pattern["makes"]) <= set(making)
    if bot and claim_id and ok:
        call("release_area", claim_id=claim_id)
        claim_id = None
    return {"pattern": pattern["name"], "at": {"x": ax, "y": ay, "z": az}, "pieces": len(pattern["pieces"]),
            "making": making, "working": ok, "claimStillHeld": claim_id, "problems": problems + check["problems"]}
