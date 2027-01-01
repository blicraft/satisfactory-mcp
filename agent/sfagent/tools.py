"""Tools Rusty asked for in chat (Dec 30): "I have no tool to place a Constructor", "my tools can't change a
machine's recipe, rewire belts or build assemblers", "give me a tool that can [build Foundry / Steel Beam /
Versatile Framework]". Each is a whole job the model calls in one step, like build_production_line.
"""
from __future__ import annotations

import math
from typing import Any, Callable

from . import supply, belts

Call = Callable[..., dict[str, Any]]

MACHINES = {"assembler": "Assembler", "constructor": "Constructor", "smelter": "Smelter", "foundry": "Foundry",
            "storage container": "Storage Container", "container": "Storage Container", "box": "Storage Container",
            "biomass burner": "Biomass Burner", "splitter": "Conveyor Splitter", "merger": "Conveyor Merger"}

TOOLS = [
    {"name": "place_machine",
     "description": ("Place one machine and set its recipe: Assembler, Constructor, Smelter, Foundry, Storage "
                     "Container, Biomass Burner, Conveyor Splitter/Merger. At x,y (meters; default: 12 m in front of "
                     "the player), facing yaw degrees (items flow along it). product: what it should make (e.g. "
                     "'Versatile Framework', 'Biomass'). Returns the machine with its input/output openings."),
     "inputSchema": {"type": "object", "properties": {
         "machine": {"type": "string"}, "product": {"type": "string"}, "x": {"type": "number"},
         "y": {"type": "number"}, "z": {"type": "number"}, "yaw": {"type": "number"}}, "required": ["machine"]}},
    {"name": "connect",
     "description": ("Belt a machine's free output to another machine's free input (machines, boxes, splitters: "
                     "give each one's x,y,z from place_machine or get_machine_status). Near ones get one belt; far "
                     "ones a planned run with poles and lifts. tier 1 (60/min) or 2 (120/min, default)."),
     "inputSchema": {"type": "object", "properties": {
         "from_x": {"type": "number"}, "from_y": {"type": "number"}, "from_z": {"type": "number"},
         "to_x": {"type": "number"}, "to_y": {"type": "number"}, "to_z": {"type": "number"},
         "tier": {"type": "integer"}}, "required": ["from_x", "from_y", "from_z", "to_x", "to_y", "to_z"]}},
    {"name": "build_factory",
     "description": ("Build a whole multi-floor factory for a product that needs several inputs, on its own clear "
                     "site near its ore, with belts from the miners: 'Versatile Framework' (Pure iron + 2 coal "
                     "nodes -> 3 Foundries -> 2 Steel Beam -> 1 Assembler, 5/min; Modular Frames go into its input "
                     "box), 'Automated Wiring' (the same tower plus Steel Pipe, Stator and Automated Wiring; wire and cable go "
                     "into its boxes), 'Steel Beam' (same without the last floor), 'Reinforced Iron Plate' (a Pure iron node -> "
                     "smelters, rods, screws, plates -> 2 Assemblers, 10/min, into a box), 'Iron Rod' or 'Iron Plate' (a Pure iron node "
                     "at full rate). from_storage true: a tower fed from the storage containers instead of ore ('Modular Frame', 'Rotor', "
                     "'Reinforced Iron Plate', 'Motor', 'Modular Frame From Plates'). near_x/near_y: where to look for the nodes (default: the player)."),
     "inputSchema": {"type": "object", "properties": {
         "product": {"type": "string"}, "near_x": {"type": "number"}, "near_y": {"type": "number"},
         "from_storage": {"type": "boolean"}},
         "required": ["product"]}},
]
NAMES = {t["name"] for t in TOOLS}
# existing mod tools the simple tool set now includes too (Rusty asked to set recipes, move items, craft)
MOD_TOOLS = {"set_recipe", "stash", "hands"}  # place_machine returns openings, so no machine status needed


def _machine_at(call: Call, x: float, y: float, z: float, r: float = 2.5) -> dict[str, Any] | None:
    got = call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=r, limit=5).get("machines", [])
    return min(got, key=lambda m: math.dist((m["x"], m["y"], m["z"]), (x, y, z)), default=None)


def _ports(m: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"dir": c["dir"], "x": round(c["cx"], 1), "y": round(c["cy"], 1), "z": round(c["cz"], 1),
             "free": not c.get("connected")} for c in m.get("connections", [])]


def place_machine(call: Call, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("machine", "")).strip().lower()
    query = MACHINES.get(kind) or next((v for k, v in MACHINES.items() if k in kind), None) or args.get("machine")
    me = call("get_player_state")
    pos, yaw0 = me.get("positionMeters") or {}, float(me.get("yawDegrees") or 0.0)
    x = args.get("x", pos.get("x", 0) + 12 * math.cos(math.radians(yaw0)))
    y = args.get("y", pos.get("y", 0) + 12 * math.sin(math.radians(yaw0)))
    yaw = float(args.get("yaw", yaw0))
    if "z" in args:
        r = call("build", query=query, x=x, y=y, z=args["z"], yaw=yaw, at_z=True)
    else:
        g = call("ground_grid", x0=x - 5, y0=y - 5, x1=x + 5, y1=y + 5, step_m=2.5)
        zs = [v for v in g.get("floor", []) if v is not None]
        r = call("build", query=query, x=x, y=y, z=max(zs) if zs else pos.get("z", 0), yaw=yaw)
    if "built" not in r:
        return {"error": f"couldn't place the {query}: {r.get('reasons') or r.get('error')}"}
    at = r.get("at") or {"x": x, "y": y, "z": args.get("z", 0)}
    out: dict[str, Any] = {"placed": query, "x": round(at["x"], 1), "y": round(at["y"], 1), "z": round(at["z"], 1)}
    if args.get("product"):
        s = call("set_recipe", x=at["x"], y=at["y"], z=at["z"], product=args["product"], radius_m=3)
        if "error" in s:
            out["recipeError"] = s["error"]
        else:
            out["recipe"] = s.get("recipe") or args["product"]
    m = _machine_at(call, at["x"], at["y"], at["z"])
    if m:
        out["openings"] = _ports(m)
    return out


def connect(call: Call, args: dict[str, Any]) -> dict[str, Any]:
    a = _machine_at(call, args["from_x"], args["from_y"], args["from_z"])
    b = _machine_at(call, args["to_x"], args["to_y"], args["to_z"])
    if not a or not b:
        return {"error": "no machine at " + ("the from spot" if not a else "the to spot")}
    outs = [c for c in a.get("connections", []) if c["dir"] == "out" and not c.get("connected")]
    ins = [c for c in b.get("connections", []) if c["dir"] == "in" and not c.get("connected")]
    if not outs or not ins:
        return {"error": f"no free {'output on the first' if not outs else 'input on the second'} machine"}
    o, i = min(((o, i) for o in outs for i in ins), key=lambda p: math.dist((p[0]["cx"], p[0]["cy"]), (p[1]["cx"], p[1]["cy"])))
    tier = int(args.get("tier", 2))
    belts.set_tier(tier)
    try:
        if math.dist((o["cx"], o["cy"], o["cz"]), (i["cx"], i["cy"], i["cz"])) < 30:
            r = call("build_belt", query=belts.BELT_QUERY, from_x=o["cx"], from_y=o["cy"], from_z=o["cz"],
                     to_x=i["cx"], to_y=i["cy"], to_z=i["cz"], radius_m=1.0)
            if "built" in r:
                return {"connected": True, "belts": 1}
        pos = lambda c: {"x": c["cx"], "y": c["cy"], "z": c["cz"]}
        r = belts.run(call, pos(o), pos(i), belts._facing(b, i), belts._facing(a, o))
        return {"connected": "error" not in r, **r}
    finally:
        belts.set_tier(1)


def _spec(product: str) -> list[dict[str, Any]] | None:
    from . import factory
    if "Wiring" in product:
        return factory.steel_spec(factory.VF_AW)
    if product in ("Versatile Framework", "Steel Beam"):
        return factory.steel_spec(product)
    if product.lower().startswith(("reinforced", "rip")):
        return factory.FRESH[factory.RIP]
    return factory.EFFICIENT.get(product)


def build_factory(call: Call, args: dict[str, Any]) -> dict[str, Any]:
    from . import factory
    product = str(args.get("product", "")).strip().title()
    me = (call("get_player_state").get("positionMeters") or {"x": 0, "y": 0})
    near = (float(args.get("near_x", me["x"])), float(args.get("near_y", me["y"])))
    if args.get("from_storage"):  # Dec 31: use up what's in the containers
        from . import boxfed, power
        if product not in boxfed.SPECS:
            return {"error": f"from storage I can build: {', '.join(boxfed.SPECS)}"}
        s = boxfed.SPECS[product]
        k = len(s["stages"])
        # a capped product that one floor makes in time needs only that floor's power and parts
        n = 1 if s.get("max", 10**9) / s["rate"] <= boxfed.HOURS * 60 else boxfed.MAX_FLOORS
        cls = s.get("cls", "Assembler")
        pieces, mw = supply.tower_pieces([{"groups": [{"cls": cls, "n": k}], "boxes": dict.fromkeys(range(k + 2))}] * n,
                                         (8 if k > 1 else 5) * boxfed.NV * n)
        mw = n * sum(power.MW[f"Build_{'AssemblerMk1' if cls == 'Assembler' else 'ConstructorMk1'}_C"] * (c / 100) ** 1.321929 for _, _, c in s["stages"])
        why = supply.check(call, pieces, mw)
        return {"error": why} if why else boxfed.build(call, product, near)
    if spec := _spec(product):
        why = supply.check(call, *supply.tower_pieces(spec, 5 * 7 * len(spec)))
        if why:
            return {"error": why}
    if "Automated Wiring" in product or "Wiring" in product:
        return factory.steel(call, near, factory.VF_AW)
    if product in ("Versatile Framework", "Steel Beam"):
        return factory.steel(call, near, product)
    if product.lower() in ("reinforced iron plate", "reinforced iron plates", "reinforced plate", "reinforced plates", "rip", "rips"):
        return factory.fresh(call, near, factory.RIP)
    if product in factory.EFFICIENT:
        return factory.efficient(call, near, product)
    return {"error": f"I know whole-factory layouts for Versatile Framework, Steel Beam, Reinforced Iron Plate, "
                     f"{', '.join(factory.EFFICIENT)}; for anything else use place_machine and connect"}


def run(call: Call, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"place_machine": place_machine, "connect": connect, "build_factory": build_factory}[name](call, args)
