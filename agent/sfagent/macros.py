"""Whole-job actions built on top of the mod's tools, so small models make fewer, bigger decisions.

These run in the agent (Python), not in the mod, so they work against the real
game and the pretend game alike. Each takes a `call(tool, **args) -> dict`
function that already fills in the acting bot, and a `wait(seconds)` function.

  build_production_line  miner -> (splitter) -> machines -> (merger) -> storage, belted, powered, checked
  summarize_area         a short report of what's built near a point and what's wrong with it
"""

from __future__ import annotations

import math
from typing import Any, Callable

from .gamedata import BELT_RATE, MACHINE_NAMES, PURITY_RATE, RAW_RESOURCES, RECIPES

Call = Callable[..., dict[str, Any]]
Wait = Callable[[float], None]

MACRO_TOOLS = [
    {"name": "build_production_line",
     "description": ("Build a complete one-step production line from a resource node: miner, then up to 3 machines "
                     "(fed by a splitter), merged into a storage container, with belts, recipes and power wired from "
                     "the nearest powered connector, then checked. Products: Iron Ingot, Copper Ingot, Concrete. "
                     "Picks the nearest free node of the right resource unless you give node_x/node_y/node_z. "
                     "machines defaults to as many as the node and a Mk.1 belt can feed."),
     "inputSchema": {"type": "object", "properties": {
         "product": {"type": "string"}, "machines": {"type": "integer"},
         "node_x": {"type": "number"}, "node_y": {"type": "number"}, "node_z": {"type": "number"}},
         "required": ["product"]}},
    {"name": "summarize_area",
     "description": "Short report of the factory near a point: machine counts, what's flowing, and problems "
                    "(no recipe, unconnected belts, no power, idle). Args: x, y, z, radius_m (default 50).",
     "inputSchema": {"type": "object", "properties": {
         "x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"}, "radius_m": {"type": "number"}},
         "required": ["x", "y"]}},
]
MACRO_NAMES = {t["name"] for t in MACRO_TOOLS}

MAX_PER_SPLITTER = 3
# The real game's display name; mod builds before the fix default to "Conveyor Belt Mk1", which matches nothing.
BELT_QUERY = "Conveyor Belt Mk.1"
SHORT = {"Build_MinerMk1_C": "miner", "Build_SmelterMk1_C": "smelter", "Build_ConstructorMk1_C": "constructor",
         "Build_StorageContainerMk1_C": "storage", "Build_ConveyorAttachmentSplitter_C": "splitter",
         "Build_ConveyorAttachmentMerger_C": "merger", "Build_PowerPoleMk1_C": "pole",
         "Build_GeneratorCoal_C": "coal generator"}


def _along(x0: float, y0: float, yaw: float, u: float, v: float = 0.0) -> tuple[float, float]:
    """A spot u metres along a line of machines at this yaw (and v to the side). At yaw 0 items flow +y and
    the side is +x; a yaw turns both like the game does (local +y points to (-sin, cos))."""
    r = math.radians(yaw)
    return x0 + v * math.cos(r) - u * math.sin(r), y0 + v * math.sin(r) + u * math.cos(r)


def _flattest_yaw(call: Call, x0: float, y0: float, us: list[float], vs: list[float]) -> float:
    """The direction (0, 90, 180 or 270) where the line's ground is flattest: least rise between neighbouring
    spots along it, then least total spread. Without ground heights (an older mod), 0."""
    best, best_key = 0.0, None
    for yaw in (0.0, 90.0, 180.0, 270.0):
        rows = []
        for v in vs:
            zs = []
            for u in us:
                g = call("get_ground_z", x=_along(x0, y0, yaw, u, v)[0], y=_along(x0, y0, yaw, u, v)[1])
                if "groundZ_m" not in g:
                    return 0.0
                zs.append(float(g["groundZ_m"]))
            rows.append(zs)
        steep = max(abs(zs[k + 1] - zs[k]) / max(1.0, us[k + 1] - us[k]) for zs in rows for k in range(len(zs) - 1))
        spread = max(max(zs) for zs in rows) - min(min(zs) for zs in rows)
        key = (round(steep, 2), spread)
        if best_key is None or key < best_key:
            best, best_key = yaw, key
    return best


def belt_plates(n: int) -> int:
    """Iron Plate for the line's Mk.1 belts, priced up front (a belt's cost grows with its length; refunds in
    Steve's save came to about 1 plate per 1.4 m of belt). Lengths follow the line layout below."""
    runs = [5.0, 5.0] if n == 1 else [3.0] + [5.0 + abs(dx) for dx in [0, 10, -10][:n]] * 2 + [4.0]
    return sum(math.ceil(m / 1.4) + 2 for m in runs)  # +2 a belt: the playtest came up 1 plate short with +1


def snapshot(call: Call, x: float, y: float, z: float, radius: float) -> list[dict[str, Any]]:
    """Every buildable near a spot (class and position), to tell afterwards what a job placed."""
    r = call("find_buildables", near_x=x, near_y=y, near_z=z, radius_m=radius, limit=500)
    return [{"cls": b["class"], "x": round(b["x"], 2), "y": round(b["y"], 2), "z": round(b["z"], 2)}
            for b in r.get("items", [])]


def new_pieces(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = {(b["cls"], round(b["x"]), round(b["y"])) for b in before}
    return [b for b in after if (b["cls"], round(b["x"]), round(b["y"])) not in seen]


def where(call: Call, bot: str | None) -> dict[str, float]:
    """Where a job starts: the bot's body, or the player when there is no bot or no body (the real mod
    has no bot bodies yet: bot_state is an unknown tool there, and (0, 0) is far from anyone's base)."""
    if bot:
        pos = call("bot_state").get("positionMeters")
        if pos:
            return pos
    return call("get_player_state").get("positionMeters", {"x": 0, "y": 0, "z": 0})


def claim(call: Call, **args) -> tuple[str | None, str | None]:
    """Claim a job site: (claim id, None), or (None, error) if someone else holds it.
    The real mod has no bot bodies or area claims yet ("unknown tool"): then there's nothing to claim."""
    c = call("claim_area", **args)
    if "error" in c:
        return (None, None) if "unknown tool" in str(c["error"]) else (None, str(c["error"]))
    return c["claimed"]["id"], None


def _err(msg: str, **extra) -> dict[str, Any]:
    return {"error": msg, **extra}


# Power each machine draws at 100% (MW), for the fair play power check.
MACHINE_MW = {"Build_MinerMk1_C": 5.0, "Build_SmelterMk1_C": 4.0, "Build_ConstructorMk1_C": 4.0}


def why(r: dict[str, Any]) -> str:
    """One line from a tool result, including the mod's fair play details."""
    if r.get("error") == "locked":
        return f"{r.get('what', '?')} is locked" + (f" (unlocked by {r['unlockedBy']})" if r.get("unlockedBy") else "")
    if r.get("missing"):
        lack = ", ".join(f"{m['need'] - m['have']} {m['item']}" for m in r["missing"])
        return f"{r.get('what', '?')}: not enough materials, short {lack}"
    return str(r.get("reasons") or r.get("error") or r.get("reason") or r)


def _build_cost(call: Call, name: str, cache: dict[str, dict[str, int] | None]) -> dict[str, int] | None:
    if name not in cache:
        cache[name] = None
        for it in call("list_recipes", item=name, limit=40).get("items", []):
            if it.get("hologram") and any(p["item"].lower() == name.lower() for p in it.get("products", [])):
                cache[name] = {i["item"]: int(i["count"]) for i in it.get("ingredients", [])}
                break
    return cache[name]


def check_can_build(call: Call, pieces: list[str], power_mw: float, at: tuple[float, float, float],
                    also_unlocked: tuple[str, ...] = (), extra_items: dict[str, int] | None = None,
                    prog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fair play pre-flight: are all pieces unlocked, is the inventory enough for all of them together
    (plus extra_items, such as Cable for power lines), and is there spare power? Returns what is needed
    (empty when nothing is). No-op when fair play is off."""
    prog = prog if prog is not None else call("get_progress")
    if "error" in prog or not prog.get("fairPlay"):
        return {}
    needs: dict[str, Any] = {}
    unlocked = set(prog.get("unlockedBuildings") or [])
    if unlocked:
        locked = []
        for name in dict.fromkeys(list(pieces) + list(also_unlocked)):
            if name in unlocked:
                continue
            # A dry run makes the mod say what unlocks it.
            r = call("build", query=name, x=at[0], y=at[1], z=at[2], dry_run=True)
            locked.append({"what": name, "unlockedBy": r.get("unlockedBy")})
        if locked:
            needs["locked"] = locked
    inv = prog.get("inventory") or {}
    total: dict[str, int] = {}
    cache: dict[str, dict[str, int] | None] = {}
    for name in pieces:
        for item, n in (_build_cost(call, name, cache) or {}).items():
            total[item] = total.get(item, 0) + n
    for item, n in (extra_items or {}).items():
        total[item] = total.get(item, 0) + n
    missing = [{"item": i, "need": n, "have": int(inv.get(i, 0))} for i, n in total.items() if inv.get(i, 0) < n]
    if missing:
        needs["missing"] = missing
    if not (prog.get("gameSettings") or {}).get("noPower"):
        pw = prog.get("power") or {}
        spare = float(pw.get("availableMW", 0)) - float(pw.get("usedMW", 0))
        if spare < power_mw:
            needs["power"] = {"needMW": power_mw, "spareMW": round(max(0.0, spare), 1),
                              "running": pw.get("running", 0), "generators": pw.get("generators", 0)}
    return needs


def needs_message(job: str, needs: dict[str, Any]) -> str:
    lines = [f"I can't build {job} yet. Needed:"]
    for lk in needs.get("locked", []):
        lines.append(f"- Unlock {lk['what']}" + (f" ({lk['unlockedBy']})" if lk.get("unlockedBy") else ""))
    for m in needs.get("missing", []):
        lines.append(f"- {m['need'] - m['have']} more {m['item']} (have {m['have']}, need {m['need']})")
    if g := needs.get("grid"):
        lines.append(f"- {g}")
    if p := needs.get("power"):
        lines.append(f"- {p['needMW'] - p['spareMW']:.0f} MW more power (spare {p['spareMW']:.0f} MW, this needs "
                     f"{p['needMW']:.0f} MW): fuel a generator or build one")
    return "\n".join(lines)


def needs_short(needs: dict[str, Any]) -> str:
    """One chat line: 'short 8 Iron Plate, 11 Concrete; 9 MW more power; unlock Conveyor Splitter'."""
    parts = []
    if needs.get("missing"):
        parts.append("short " + ", ".join(f"{m['need'] - m['have']} {m['item']}" for m in needs["missing"]))
    if needs.get("locked"):
        parts.append("unlock " + ", ".join(lk["what"] for lk in needs["locked"]))
    if p := needs.get("power"):
        parts.append(f"{p['needMW'] - p['spareMW']:.0f} MW more power")
    if needs.get("grid"):
        parts.append("a powered pole with a free slot nearby")
    return "; ".join(parts)


def _todo_items(pieces: list[str], skip: set[str]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for q in pieces:
        if q not in skip:
            counts[q] = counts.get(q, 0) + 1
    return [{"query": q, "amount": n} for q, n in counts.items()]


def add_to_todo(call: Call, pieces: list[str], needs: dict[str, Any]) -> list[str]:
    """Put the job's buildings on the game's To Do list, so the game shows the materials and counts them
    down as the player gathers them. Only when materials are short; locked buildings can't go on it.
    'ensure' keeps a repeated request from piling up."""
    if not needs.get("missing"):
        return []
    items = _todo_items(pieces, {lk["what"] for lk in needs.get("locked", [])})
    r = call("todo", mode="ensure", items=items) if items else call("todo", mode="list")
    changed = list(r.get("changed", []))
    # Parts the buildings don't cover (the Cable for power lines) go on as their own recipes.
    covered = {c["item"]: int(c["count"]) for c in r.get("totalCost", [])}
    extra = [{"query": m["item"], "amount": m["need"] - covered.get(m["item"], 0)} for m in needs["missing"]
             if m["need"] > covered.get(m["item"], 0)]
    if extra:
        changed += call("todo", mode="ensure", items=extra).get("changed", [])
    return [f"{c['now']} {c['item']}" for c in changed if "error" not in c and c.get("now")]


def take_off_todo(call: Call, pieces: list[str]) -> None:
    """Once built, take the job's buildings back off the To Do list (never below zero)."""
    items = _todo_items(pieces, set())
    if items:
        call("todo", mode="remove", items=items)


def tell_player(call: Call, job: str, needs: dict[str, Any], bot: str | None = None,
                pieces: list[str] | None = None) -> str:
    """One in-game pop-up (and chat line) listing what the player needs to provide. With pieces, the job's
    buildings also go on the game's To Do list."""
    msg = needs_message(job, needs)
    listed = add_to_todo(call, pieces or [], needs)
    if listed:
        msg += "\nOn your To Do list now (it shows the materials): " + ", ".join(listed)
    call("notify_player", title=f"{bot or 'Bot'} needs something", message=msg, sender=bot or "Bot")
    return msg


def _conn(m: dict[str, Any], direction: str, index: int = 0) -> dict[str, Any] | None:
    cs = [c for c in m.get("connections", []) if c["dir"] == direction]
    return cs[index] if index < len(cs) else None


def _belt(call: Call, a: dict[str, Any], b: dict[str, Any], a_out: int = 0, b_in: int = 0) -> dict[str, Any]:
    o, i = _conn(a, "out", a_out), _conn(b, "in", b_in)
    if not o or not i:
        return _err("missing connector", frm=a.get("class"), to=b.get("class"))
    return call("build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"],
                radius_m=2, query=BELT_QUERY)


def _match(machines: list[dict[str, Any]], cls: str, x: float, y: float) -> dict[str, Any] | None:
    cands = [m for m in machines if m["class"] == cls]
    return min(cands, key=lambda m: math.dist((m["x"], m["y"]), (x, y)), default=None) if cands else None


def _free_node(call: Call, resource: str, near: tuple[float, float],
               grid: tuple[float, float] | None = None) -> dict[str, Any] | None:
    """Best purity first; then the shortest walk, plus the shortest power run when a grid point is known."""
    nodes = [n for n in call("get_resource_nodes", limit=200).get("nodes", []) if n.get("resource") == resource]

    def far(n: dict[str, Any]) -> float:
        return math.dist(near, (n["x"], n["y"])) + (math.dist(grid, (n["x"], n["y"])) if grid else 0.0)

    best = None
    for n in sorted(nodes, key=lambda n: (-PURITY_RATE.get(n.get("purity"), 0), far(n))):
        taken = call("find_buildables", name="Miner", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=4).get("totalMatches", 0)
        if not taken:
            best = n
            break
    return best


SPLIT_MERGE = ("Conveyor Splitter", "Conveyor Merger")
POLE_QUERY = "Power Pole Mk.1"
LINE_QUERY = "Power Line"
POLE_SLOTS = 4  # wires a Power Pole Mk.1 takes
LINE_UNIT_M = 25.0  # the mod charges Cable per started 25 m of power line (an approximation)
GRID_NEED = ("no powered connection with a free slot within 1 km: run power poles from your generators "
             "toward the site, or build and fuel a generator nearby")


def _grid(call: Call, x: float, y: float) -> tuple[dict[str, float] | None, float]:
    """The nearest connector on a working grid that still has a free wire slot (a running generator,
    a machine drawing power, or a powered pole), and the longest power line the game allows."""
    pc = call("power_check", near_x=x, near_y=y, radius_m=1000)
    cands = []
    for g in pc.get("generators", []):
        if g.get("canStart"):
            cands += g.get("sockets", [])
    for c in pc.get("powerConsumers", []):
        if c.get("actual", 0) > 0:
            cands += c.get("sockets", [])
    for pole in pc.get("powerPoles", []):
        if pole.get("powered"):
            cands += pole.get("sockets", [])
    cands = [s for s in cands if s.get("free", -1) != 0]  # -1: an older mod that doesn't say
    best = min(cands, key=lambda s: math.dist((s["px"], s["py"]), (x, y)), default=None)
    return best, float(pc.get("wireMaxM") or 100.0)


def line_units(d: float) -> int:
    return max(1, math.ceil(d / LINE_UNIT_M))


def run_cost(d: float, max_m: float) -> tuple[int, int]:
    """Poles and Cable for a power run of d metres: no span longer than 90% of the game's limit."""
    step = max(6.0, 0.9 * max_m)
    return max(0, math.ceil(d / step) - 1), line_units(d)


def connect_power(call: Call, src: dict[str, float], dst: dict[str, float], max_m: float) -> dict[str, Any]:
    """Wire src to dst, with poles in between when it is too far for one line."""
    d = math.dist((src["px"], src["py"], src["pz"]), (dst["px"], dst["py"], dst["pz"]))
    ends = dict(x1=src["px"], y1=src["py"], z1=src["pz"], x2=dst["px"], y2=dst["py"], z2=dst["pz"], r1=3, r2=3)
    if d > 0.9 * max_m:
        return call("wire_chain", spacing_m=round(0.9 * max_m, 1), **ends)
    return call("wire", **ends)


def _wired(r: dict[str, Any]) -> bool:
    return bool(r.get("sameCircuit") or r.get("alreadyConnected"))


def _sock(xy: tuple[float, float], z: float) -> dict[str, float]:
    return {"px": xy[0], "py": xy[1], "pz": z}


def local_poles(machines_xy: list[tuple[float, float]], spots: list[tuple[float, float]]) -> list[list[int]]:
    """Which machines hang off which local pole. The first pole also takes the grid line (and the link
    to the second pole), so with POLE_SLOTS=4 one pole feeds 3 machines and two poles feed 5."""
    if len(spots) == 1 or len(machines_xy) <= POLE_SLOTS - 1:
        return [list(range(len(machines_xy)))] + [[] for _ in spots[1:]]
    caps = [POLE_SLOTS - 2, POLE_SLOTS - 1]
    groups: list[list[int]] = [[], []]
    for i in sorted(range(len(machines_xy)), key=lambda i: math.dist(machines_xy[i], spots[0])):
        k = 0 if len(groups[0]) < caps[0] and math.dist(machines_xy[i], spots[0]) <= math.dist(machines_xy[i], spots[1]) \
            else 1 if len(groups[1]) < caps[1] else 0
        groups[k].append(i)
    return groups


def _wire_line(call: Call, targets: list[dict[str, Any]], pole_spots: list[tuple[float, float]], z0: float,
               max_m: float) -> list[str]:
    """Grid -> first local pole (poles in between if far), pole -> pole, and each machine to its pole."""
    pc = call("power_check", near_x=pole_spots[0][0], near_y=pole_spots[0][1], radius_m=60)
    poles = []
    for spot in pole_spots:
        p = min(pc.get("powerPoles", []), key=lambda q: math.dist((q["x"], q["y"]), spot), default=None)
        if p and p.get("sockets") and math.dist((p["x"], p["y"]), spot) < 4:
            poles.append(p["sockets"][0])
        elif "powerPoles" not in pc:  # an older mod: aim at the top of the pole
            poles.append(_sock(spot, z0 + 5))
        else:
            return [f"power: the pole planned at ({spot[0]:.0f}, {spot[1]:.0f}) was not built"]
    problems = []
    grid, _ = _grid(call, *pole_spots[0])
    if not grid:
        problems.append("power: " + GRID_NEED)
    else:
        r = connect_power(call, grid, poles[0], max_m)
        if not _wired(r):
            problems.append(f"power to the line's pole: {why(r)}")
    if len(poles) > 1:
        r = connect_power(call, poles[0], poles[1], max_m)
        if not _wired(r):
            problems.append(f"power pole to pole: {why(r)}")
    groups = local_poles([(t["x"], t["y"]) for t in targets], pole_spots)
    for k, g in enumerate(groups):
        for i in g:
            s = (targets[i].get("powerSockets") or [None])[0]
            if not s:
                problems.append(f"power: no connector on the {SHORT.get(targets[i]['class'], targets[i]['class'])}")
                continue
            r = connect_power(call, poles[k], s, max_m)
            if not _wired(r):
                problems.append(f"power to the {SHORT.get(targets[i]['class'], 'machine')}: {why(r)}")
    return problems


def build_production_line(call: Call, wait: Wait, args: dict[str, Any], bot: str | None = None) -> dict[str, Any]:
    product = str(args.get("product", "")).strip().title()
    if product not in RECIPES:
        return _err(f"unknown product {product!r}", supported=[p for p, r in RECIPES.items() if set(r[1]) <= RAW_RESOURCES])
    machine_cls, rin, rout = RECIPES[product]
    (resource, need), = rin.items()
    if resource not in RAW_RESOURCES:
        return _err(f"{product} is made from {resource}, not straight from a node. Build a {resource} line first, "
                    f"then use the build tools for the {MACHINE_NAMES.get(machine_cls, machine_cls)}s.")
    problems: list[str] = []
    prog = call("get_progress")
    no_power = bool((prog.get("gameSettings") or {}).get("noPower")) if "error" not in prog else False

    # 1. Where: the given node, or the best free node near the bot (or player), preferring nodes
    #    close to a powered connection.
    here = where(call, bot)
    grid_hint = None if no_power else _grid(call, here["x"], here["y"])[0]
    if args.get("node_x") is not None and args.get("node_y") is not None:
        node = {"resource": resource, "x": float(args["node_x"]), "y": float(args["node_y"]),
                "z": float(args.get("node_z", here["z"])), "purity": None}
        for n in call("get_resource_nodes", limit=200).get("nodes", []):
            if math.dist((n["x"], n["y"]), (node["x"], node["y"])) < 4:
                node = n
    else:
        node = _free_node(call, resource, (here["x"], here["y"]),
                          grid=(grid_hint["px"], grid_hint["py"]) if grid_hint else None)
        if not node:
            return _err(f"no free {resource} node found")

    # 2. How many machines the node and one Mk.1 belt can feed.
    supply = min(PURITY_RATE.get(node.get("purity"), 60.0), BELT_RATE["Build_ConveyorBeltMk1_C"])
    most = max(1, min(MAX_PER_SPLITTER, int(supply // need)))
    n = max(1, min(int(args.get("machines") or most), most))
    if args.get("machines") and int(args["machines"]) > most:
        problems.append(f"asked for {args['machines']} machines; the node and belt feed {most}, so built {most}")
    # Fair play without Splitter or Merger unlocked: fall back to the simple line (miner, one machine,
    # storage) instead of blocking the whole job.
    unlocked = set(prog.get("unlockedBuildings") or []) if prog.get("fairPlay") else set()
    lacking = [q for q in SPLIT_MERGE if unlocked and q not in unlocked]
    if n > 1 and lacking:
        problems.append(f"{' and '.join(lacking)} not unlocked yet, so built a simple line with 1 "
                        f"{MACHINE_NAMES[machine_cls]} instead of {n}")
        n = 1

    # The line runs the way the belt ports face (at yaw 0 in the real game items flow north, +y: outputs
    # on the +y side, inputs on the -y side), packed close so belts are short and straight
    # (Steve: the first real line ran east-west with 20 m gaps, so every belt looped round a machine).
    # Short belts can't climb much (the playtest hit "Conveyor Belt is too steep!" on a slope), so the line
    # turns to whichever of the four directions has the flattest ground; every piece gets that yaw.
    x0, y0, z0 = node["x"], node["y"], node["z"]
    um, uc = (22, 38) if n > 1 else (16, 27)  # machines and storage, metres along the line from the miner
    offsets = [0, 10, -10][:n]
    yaw = _flattest_yaw(call, x0, y0, [0, 8, um - 4, um, uc - 4, uc], offsets)
    at = lambda u, v=0.0: _along(x0, y0, yaw, u, v)
    machine_query = MACHINE_NAMES[machine_cls]
    plan = [("Miner Mk.1", "Build_MinerMk1_C", *at(0))]
    if n > 1:
        plan.append(("Conveyor Splitter", "Build_ConveyorAttachmentSplitter_C", *at(13)))
    plan += [(machine_query, machine_cls, *at(um, dx)) for dx in offsets]
    if n > 1:
        plan.append(("Conveyor Merger", "Build_ConveyorAttachmentMerger_C", *at(30)))
    plan.append(("Storage Container", "Build_StorageContainerMk1_C", *at(uc)))
    cx, cy = at(um)

    # Power: a local pole beside the machines (a second one when one pole runs out of slots), wired to
    # the nearest powered connection with a free slot, with poles in between when it is far.
    powered_xy = [(x0, y0)] + [at(um, dx) for dx in offsets]  # miner, then the machines
    pole_spots: list[tuple[float, float]] = []
    grid, max_m, run_poles, cable = None, 100.0, 0, 0
    if not no_power:
        pole_spots = [at(um, min(offsets) - 8)]
        if len(powered_xy) > POLE_SLOTS - 1:
            pole_spots.append(at(um, max(offsets) + 8))
        plan += [(POLE_QUERY, "Build_PowerPoleMk1_C", px, py) for px, py in pole_spots]
        grid, max_m = _grid(call, *pole_spots[0])
        groups = local_poles(powered_xy, pole_spots)
        cable = sum(line_units(math.dist(powered_xy[i], pole_spots[k])) for k, g in enumerate(groups) for i in g)
        if len(pole_spots) > 1:
            cable += line_units(math.dist(pole_spots[0], pole_spots[1]))
        if grid:
            run_poles, units = run_cost(math.dist((grid["px"], grid["py"]), pole_spots[0]), max_m)
            cable += units

    # 3. A bot claims the site and walks there.
    claim_id = None
    if bot:
        claim_id, taken = claim(call, x=cx, y=cy, radius_m=28, purpose=f"{product} line")
        if taken:
            return _err(f"site is taken: {taken}")
        mv = call("bot_move", x=cx, y=cy, z=z0)
        wait(float(mv.get("etaSeconds", 0)) + 1)

    # 4. Fair play: unlocks, materials and power for the whole line before placing anything.
    needs = check_can_build(call, [q for q, _, _, _ in plan] + [POLE_QUERY] * run_poles,
                            MACHINE_MW.get("Build_MinerMk1_C", 0) + n * MACHINE_MW.get(machine_cls, 0), (x0, y0, z0),
                            also_unlocked=(BELT_QUERY,) + (() if no_power else (POLE_QUERY, LINE_QUERY)),
                            extra_items={"Iron Plate": belt_plates(n), **({"Cable": cable} if cable else {})}, prog=prog)
    if not grid and not no_power and prog.get("fairPlay"):
        needs["grid"] = GRID_NEED
    if needs:
        if claim_id:
            call("release_area", claim_id=claim_id)
        msg = tell_player(call, f"the {product} line", needs, bot,
                          pieces=[q for q, _, _, _ in plan] + [POLE_QUERY] * run_poles)
        return _err("blocked: the player has been told what is needed", needs=needs, told=msg)

    # 5. Check placement, then build everything in one batch.
    #    (Under fair play a piece can still fail here for placement reasons, not cost.)
    items = [{"query": q, "x": x, "y": y, "z": z0, **({"yaw": yaw} if yaw and "Pole" not in q else {})} for q, _, x, y in plan]
    dry = call("build_many", items=[{**i, "dry_run": True} for i in items])
    bad = [f"{items[k]['query']}: {why(r)}" for k, r in enumerate(dry.get("results", []))
           if not r.get("valid")]
    if bad:
        if claim_id:
            call("release_area", claim_id=claim_id)
        return _err("can't place the line here", reasons=bad)
    # What stands near the site now, so the line's own pieces can be told apart afterwards (for rebuilds).
    reach = 45.0 + (min(math.dist((grid["px"], grid["py"]), (cx, cy)), 110.0) if grid else 0.0)
    before = snapshot(call, cx, cy, z0, reach)
    built = call("build_many", items=items)
    if built.get("failed"):
        problems += [why(r) for r in built.get("results", []) if "built" not in r]
    if prog.get("fairPlay"):
        take_off_todo(call, [items[k]["query"] for k, r in enumerate(built.get("results", [])) if "built" in r])
        if cable and not built.get("failed"):  # the line's Cable came off the list with it (it's used when wiring)
            call("todo", mode="remove", items=[{"query": "Cable", "amount": cable}])

    # 6. Find what we built and connect it.
    st = call("get_machine_status", near_x=cx, near_y=cy, near_z=z0, radius_m=35, limit=30)
    ms = st.get("machines", [])
    no_power = no_power or bool(st.get("noPower"))
    miner = _match(ms, "Build_MinerMk1_C", x0, y0)
    machines = [_match(ms, machine_cls, *at(um, dx)) for dx in offsets]
    storage = _match(ms, "Build_StorageContainerMk1_C", *at(uc))
    splitter = _match(ms, "Build_ConveyorAttachmentSplitter_C", *at(13)) if n > 1 else None
    merger = _match(ms, "Build_ConveyorAttachmentMerger_C", *at(30)) if n > 1 else None
    if not miner or not storage or None in machines or (n > 1 and (not splitter or not merger)):
        return _err("built pieces not found afterwards", problems=problems)

    belts = []
    if n == 1:
        belts += [_belt(call, miner, machines[0]), _belt(call, machines[0], storage)]
    else:
        belts.append(_belt(call, miner, splitter))
        for k, m in enumerate(machines):
            belts.append(_belt(call, splitter, m, a_out=k))
            belts.append(_belt(call, m, merger, b_in=k))
        belts.append(_belt(call, merger, storage))
    problems += [f"belt: {why(b)}" for b in belts if "built" not in b]

    for m in machines:
        r = call("set_recipe", x=m["x"], y=m["y"], z=m["z"], product=product, radius_m=2)
        if not r.get("recipeSet"):
            problems.append(f"recipe: {r.get('error')}")

    # 7. Power: grid -> local pole -> each machine (and pole -> second pole). Not needed with No Power.
    if not no_power:
        problems += _wire_line(call, [miner] + machines, pole_spots, z0, max_m)

    # A belt or power line can still run short (its cost grows with length): tell the player once.
    short = [p for p in problems if "not enough materials" in p or " is locked" in p]
    if short:
        call("notify_player", title=f"{bot or 'Bot'} needs something", sender=bot or "Bot",
             message=f"The {product} line is placed but not finished:\n- " + "\n- ".join(short))

    # 8. Let it run, then check.
    wait(20)
    check = summarize_area(call, {"x": cx, "y": cy, "z": z0, "radius_m": 30})
    kind = SHORT[machine_cls]
    # Working = making the product with its output belted (a machine with nowhere to send it soon stops).
    stuck = {p.split(":")[0] for p in check.get("problems", []) if "output not belted" in p}
    flowing = sum(1 for m in check.get("machines", []) if m.get("what") == kind and m.get("making") == product
                  and f"{kind} at {m['at'][0]},{m['at'][1]}" not in stuck)
    box = min((m for m in check.get("machines", []) if m.get("what") == "storage"),
              key=lambda m: math.dist(m["at"], (storage["x"], storage["y"])), default={})
    if bot and claim_id and flowing == n:
        call("release_area", claim_id=claim_id)
        claim_id = None
    return {
        "product": product, "node": {k: node.get(k) for k in ("resource", "purity", "x", "y", "z")},
        "machines": n, "expectedPerMin": n * rout[product], "machinesProducing": flowing,
        "storage": {"x": storage["x"], "y": storage["y"], "z": storage["z"], "holds": box.get("holds", {})},
        "claimStillHeld": claim_id, "problems": problems + check.get("problems", []),
        "pieces": new_pieces(before, snapshot(call, cx, cy, z0, reach)),
    }


def summarize_area(call: Call, args: dict[str, Any]) -> dict[str, Any]:
    x, y = float(args["x"]), float(args["y"])
    z = float(args.get("z", 0))
    radius = float(args.get("radius_m", 50))
    st = call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=radius, limit=40)
    ms = st.get("machines", [])
    no_power = bool(st.get("noPower"))
    # Mod builds that report hasPower per machine need no separate power query.
    need_pc = not no_power and any("hasPower" not in m for m in ms)
    pc = call("power_check", near_x=x, near_y=y, radius_m=radius) if need_pc else {}
    power = {(round(c["x"]), round(c["y"])): c for c in pc.get("powerConsumers", [])}
    counts: dict[str, int] = {}
    out, problems = [], []
    for m in ms:
        name = SHORT.get(m["class"], m["class"])
        counts[name] = counts.get(name, 0) + 1
        prods = m.get("recipeProducts")
        product = prods[0]["item"] if isinstance(prods, list) and prods else None
        o = [c for c in m.get("connections", []) if c["dir"] == "out"]
        i = [c for c in m.get("connections", []) if c["dir"] == "in"]
        making = next((c["carries"] for c in o if c.get("carries")), None)
        if "producing" in m and name != "storage":
            # The game's own flag beats guessing from what sits on the output.
            making = (product or making) if m["producing"] else None
        entry = {"what": name, "at": [round(m["x"]), round(m["y"])], "making": making}
        if m.get("storedItems"):
            entry["holds"] = m["storedItems"]
        out.append(entry)
        where = f"{name} at {round(m['x'])},{round(m['y'])}"
        if name in ("smelter", "constructor") and not product:
            problems.append(f"{where}: no recipe")
        if name in ("miner", "smelter", "constructor"):
            if o and not any(c["connected"] for c in o):
                problems.append(f"{where}: output not belted")
            if name != "miner" and i and not any(c["connected"] for c in i):
                problems.append(f"{where}: input not belted")
            if no_power:
                continue
            if "hasPower" in m:
                if not m["hasPower"]:
                    problems.append(f"{where}: no power")
                continue
            p = power.get((round(m["x"]), round(m["y"])))
            if p is not None and p.get("actual", 0) <= 0:
                problems.append(f"{where}: {'idle' if p.get('net') else 'no power'}")
    return {"counts": counts, "machines": out, "problems": problems, "noPower": no_power}
