"""Whole-job actions built on top of the mod's tools, so small models make fewer, bigger decisions.

These run in the agent (Python), not in the mod, so they work against the real
game and the pretend game alike. Each takes a `call(tool, **args) -> dict`
function that already fills in the acting bot, and a `wait(seconds)` function.

  build_production_line  miner -> (splitter) -> machines -> (merger) -> storage, belted, powered, checked
  summarize_area         a short report of what's built near a point and what's wrong with it
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Callable

from .gamedata import BELT_RATE, MACHINE_NAMES, PURITY_RATE, RAW_RESOURCES, RECIPES

Call = Callable[..., dict[str, Any]]
Wait = Callable[[float], None]

MACRO_TOOLS = [
    {"name": "build_production_line",
     "description": ("Build a complete one-step production line from a resource node: miner, then up to 3 machines "
                     "(fed by a splitter), merged into a storage container, with belts, recipes and power wired from "
                     "the nearest powered connector, then checked. Products: Iron Ingot, Copper Ingot, Concrete, and "
                     "parts that chain back to a node: Iron Rod, Screw, Iron Plate, Wire, Cable (e.g. a Screw line is "
                     "1 smelter -> 2 rod -> 3 screw constructors, 120/min; with Splitter/Merger locked, 1 -> 1 -> 1). "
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
LIFT_QUERY = "Conveyor Lift Mk.1"
HERE_M = 150.0  # "here": the node nearest the player, this close
LIFT_MAX_M = 46.0  # a little under the game's limit for one lift
SHORT = {"Build_MinerMk1_C": "miner", "Build_SmelterMk1_C": "smelter", "Build_ConstructorMk1_C": "constructor",
         "Build_StorageContainerMk1_C": "storage", "Build_ConveyorAttachmentSplitter_C": "splitter",
         "Build_ConveyorAttachmentMerger_C": "merger", "Build_PowerPoleMk1_C": "pole",
         "Build_GeneratorCoal_C": "coal generator"}


def _along(x0: float, y0: float, yaw: float, u: float, v: float = 0.0) -> tuple[float, float]:
    """A spot u metres along a line of machines at this yaw (and v to the side). At yaw 0 items flow +y and
    the side is +x; a yaw turns both like the game does (local +y points to (-sin, cos))."""
    r = math.radians(yaw)
    return x0 + v * math.cos(r) - u * math.sin(r), y0 + v * math.sin(r) + u * math.cos(r)


def _flattest_yaw(call: Call, x0: float, y0: float, us: list[float], vs: list[float],
                  obstacles: list[tuple[float, float]] | None = None) -> float:
    """The direction (0, 90, 180 or 270) that is clear of existing buildings, then flattest: least rise between
    neighbouring spots along it, then least total spread. Without ground heights (an older mod), 0."""
    return _ranked_yaws(call, x0, y0, us, vs, obstacles)[0]


STEEP_MAX = 0.35  # rise per metre between neighbouring spots; short belts fail ("too steep") above about this
PAD_STEEP, PAD_SPREAD = 0.06, 1.5  # above either, the line goes on a flat foundation pad (belts stay level)
PAD_CONCRETE = 5  # about what a 1 m foundation costs
STEEP_GENTLE = 0.25  # below this everywhere, directions are compared by total spread (the ground probe also hits
                     # buildings, so a few bumps are often an old machine, not the land)
PAD_RISE_M = 3.5  # how far a pad may sit above the miner's base
PAD_MAX_SPREAD = 8.0  # metres of ground height along a line that a pad (at most 3.5 m up) can still even out


def pad_cells(points: list[tuple[float, float]], node: tuple[float, float] | None) -> list[tuple[float, float]]:
    """8 m world-grid foundation cells covering the points (the line, its poles), leaving the miner's node clear."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    cells = []
    gx = math.floor((min(xs) - 4) / 8) * 8
    while gx <= max(xs) + 4:
        gy = math.floor((min(ys) - 4) / 8) * 8
        while gy <= max(ys) + 4:
            c = (gx + 4.0, gy + 4.0)
            if node is None or math.dist(c, node) > 14:  # the miner (about 14 m long) stands on the node itself
                cells.append(c)
            gy += 8
        gx += 8
    return cells


MINER_U, MINER_V = (-7.0, 8.0), 4.0  # a Miner Mk.1's footprint along/across its line (node at u=0)
MINER_OUT_U, MINER_OUT_DZ = 8.0, 1.0  # its output: 8 m along, 1 m above its base
PORT_DZ = 1.1  # a machine's belt openings above the floor it stands on
BELT_CLEAR = 0.3  # a belt's underside below its opening's centre


def _in_cell(c: tuple[float, float], p: tuple[float, float], margin: float = 0.0) -> bool:
    return abs(p[0] - c[0]) <= 4 + margin and abs(p[1] - c[1]) <= 4 + margin


def on_pad(cells: list[tuple[float, float]], q: str, x: float, y: float, yaw: float) -> bool:
    """The whole of a piece stands on the pad, not just its centre (Dec 30: a Constructor's back edge hung 3 m over the
    gap left for the Miner, 10 m above the ground: "Surface is too uneven!")."""
    hu, hv = (2.0, 2.0) if q in SPLIT_MERGE else (5.0, 4.0)  # half its length along the line, half its width
    return all(any(_in_cell(c, _along(x, y, yaw, u, v), 0.05) for c in cells)
               for u in (-hu, 0.0, hu) for v in (-hv, 0.0, hv))


def pad_clear(cells: list[tuple[float, float]], at: Callable[[float, float], tuple[float, float]], pad_top: float,
              z_out: float, u_in: float, miner: bool = True) -> list[tuple[float, float]]:
    """Leave out the pad cells a belt would clip (Dec 30, Steve: "belts are clipping through foundations I don't want
    any clipping with belts"): the Miner's own footprint, and the stretch of the Miner's first belt that is still below
    the pad's top. The game lays that belt as an S-curve (flat at both openings), so it stays low near the Miner."""
    if not miner:
        return cells
    pts = [at(u, v) for u in [MINER_U[0] + 0.5 * k for k in range(int((MINER_U[1] - MINER_U[0]) * 2) + 1)]
           for v in (-MINER_V, -MINER_V / 2, 0.0, MINER_V / 2, MINER_V)]
    z_in = pad_top + PORT_DZ
    s = (pad_top + BELT_CLEAR - z_out) / max(z_in - z_out, 0.01)
    if s > 0 and u_in > MINER_OUT_U:
        lo, hi = 0.0, 1.0  # smoothstep 3t^2 - 2t^3 = s
        for _ in range(30):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if 3 * mid * mid - 2 * mid ** 3 < s else (lo, mid)
        u_clip = MINER_OUT_U + min(hi, 1.0) * (u_in - MINER_OUT_U)
        pts += [at(MINER_OUT_U + 0.5 * k, v) for k in range(int((u_clip - MINER_OUT_U) * 2) + 1) for v in (-1.2, 0.0, 1.2)]
    return [c for c in cells if not any(_in_cell(c, p, -0.25) for p in pts)]  # touching an edge is fine


def _rank(key: tuple) -> tuple:
    """Sort key for a direction's (blocked, steep, spread, steep): clear first, then ones a floor can level."""
    return (key[0], key[2] > PAD_MAX_SPREAD, key)


def _ranked_yaws(call: Call, x0: float, y0: float, us: list[float], vs: list[float],
                 obstacles: list[tuple[float, float]] | None = None, keys: list | None = None) -> list[float]:
    """All four directions, best first (clear of buildings, then flattest). keys, if given, gets the sort keys."""
    z_none = -1e4
    keyed = []
    best, best_key = 0.0, None
    for yaw in (0.0, 90.0, 180.0, 270.0):
        spots = [_along(x0, y0, yaw, u, v) for u in us if u > 6 for v in vs]
        blocked = sum(1 for o in obstacles or [] if any(math.dist(o, sp) < 9 for sp in spots))
        rows = []
        for v in vs:
            zs = []
            for u in us:
                g = call("get_ground_z", x=_along(x0, y0, yaw, u, v)[0], y=_along(x0, y0, yaw, u, v)[1])
                if "groundZ_m" not in g and "error" not in g:
                    return [0.0, 90.0, 180.0, 270.0]  # an older mod without ground heights
                gz = g.get("groundZ_m")
                zs.append(float(gz) if gz is not None else z_none)  # no ground (water, a drop): a bad direction
            rows.append(zs)
        steep = max(abs(zs[k + 1] - zs[k]) / max(1.0, us[k + 1] - us[k]) for zs in rows for k in range(len(zs) - 1))
        spread = max(max(zs) for zs in rows) - min(min(zs) for zs in rows)
        # Gentle enough everywhere: the total spread decides (a slightly steeper step on flatter ground beats
        # bumps that add up to metres). Steep anywhere: steepness first.
        key = (blocked, round(steep, 2) if steep > STEEP_GENTLE else 0.0, round(spread, 1), round(steep, 2))
        keyed.append((key, yaw))
        if best_key is None or key < best_key:
            best, best_key = yaw, key
    if keys is not None:
        keys.extend(k for k, _ in sorted(keyed))
    return [y for _, y in sorted(keyed)]


def _lift_plan(call: Call, x0: float, y0: float, z0: float, yaw: float, vs: list[float], need: float,
               obstacles: list[tuple[float, float]]) -> dict[str, Any] | None:
    """A cliff on the way, like a player would handle it (Steve: "I have conveyor belt lifts also that help with
    height differences"): the miner stays on its node, a lift at the foot of the cliff carries the ore up, and the
    rest of the line stands on the flat ground on top. None if this direction has no such cliff and flat top."""
    us = [8.0 + 2.0 * k for k in range(40)]  # up to 86 m out
    zs = []
    for u in us:
        g = call("get_ground_z", x=_along(x0, y0, yaw, u, 0)[0], y=_along(x0, y0, yaw, u, 0)[1]).get("groundZ_m")
        if g is None:
            return None
        zs.append(float(g))
    edge = next((k for k in range(len(zs) - 1) if abs(zs[k + 1] - zs[k]) > 4.0), None)
    if edge is None or edge < 2:
        return None
    low = zs[:edge + 1]
    if max(low) - min(low) > 6.0:
        return None
    # The top starts where the ground has finished rising: a cliff can take a few samples and have ledges
    # (Steve's base cliff has one 6 m up), so the first spot level with the high ground just beyond.
    high = max(zs[edge + 1:edge + 10])
    k = next((j for j in range(edge + 1, len(zs) - 3)
              if zs[j] >= high - 2.0 and max(zs[j:j + 4]) - min(zs[j:j + 4]) <= 1.5), None)
    if k is None:
        return None
    u_top = us[k] + 2.0
    u_lift = us[edge] - 2.0
    z_low = call("get_ground_z", x=_along(x0, y0, yaw, u_lift, 0)[0], y=_along(x0, y0, yaw, u_lift, 0)[1]).get("groundZ_m")
    if z_low is None:
        return None
    side = max([abs(v) for v in vs] + [0.0])
    # The rest of the line on top: straight on, or turned along the top (Steve's base plateau is 126 m wide but
    # only 75 m deep). A turned line keeps its side rows clear of the edge.
    # A turned line may also start a little behind the lift (the belt from the lift's top runs back to it).
    for turn, back in [(0.0, 0.0)] + [(t, b) for t in (-90.0, 90.0) for b in (0.0, 12.0, 24.0, 36.0, 48.0)]:
        t_u = u_top + 4.0 + (side + 6.0 if turn else 0.0)
        line_yaw = (yaw + turn) % 360
        tx, ty = _along(*_along(x0, y0, yaw, t_u, 0), line_yaw, -back, 0)
        js = range(int(need // 4) + 2)
        pts = [_along(tx, ty, line_yaw, 4.0 * j, v) for j in js for v in vs]
        top = [call("get_ground_z", x=px, y=py).get("groundZ_m") for px, py in pts]
        if any(t is None for t in top) or max(top) - min(top) > 4.0:
            continue
        if any(math.dist(o, sp) < 9 for o in obstacles for sp in pts):
            continue
        z_top = sorted(top)[len(top) // 2]
        if not 4.0 <= z_top - z_low <= LIFT_MAX_M or z_top < z0:
            continue
        ox, oy = _along(tx, ty, line_yaw, -4.0, 0)  # the line's own origin: its first row starts just past the top
        return {"yaw": yaw, "u": u_lift, "z_low": float(z_low), "z_top": float(z_top), "line_yaw": line_yaw,
                "ox": ox, "oy": oy, "turned": bool(turn)}
    return None


def _remove_pad(call: Call, pad: list[tuple[float, float]], pad_top: float) -> None:
    """Take up a foundation pad laid for a line that then couldn't be placed (foundations are lightweight
    instances, so they go by position)."""
    for px, py in pad:
        call("lightweight_remove", x=px, y=py, z=pad_top - 0.5, radius_m=1.5)
    # Note: removed foundations keep their collision until the save is reloaded (ground probes still hit them).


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


def unlocked_all(prog: dict[str, Any]) -> set[str]:
    """Unlocked building names; everything counts as unlocked when the save doesn't say (Creative, older mod)."""
    u = set(prog.get("unlockedBuildings") or [])
    return u if u else {"Foundation (1 m)"}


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
    if missing and not (prog.get("gameSettings") or {}).get("noBuildCost"):  # No Build Cost: building is free
        from . import supply  # Dec 31: what the inventory lacks comes from the containers, if they hold all of it
        lack = {m["item"]: m["need"] - m["have"] for m in missing}
        short = supply.missing(call, Counter(), total)
        if not short:
            got = supply.fetch(call, lack, (at[0], at[1]))
            short = {i: n - got.get(i, 0) for i, n in lack.items() if got.get(i, 0) < n}
        if short:
            needs["missing"] = missing
    if not (prog.get("gameSettings") or {}).get("noPower"):
        pw = prog.get("power") or {}
        spare = float(pw.get("availableMW", 0)) - float(pw.get("usedMW", 0))
        if spare >= power_mw:  # Dec 31: idle lines (full boxes) draw nothing now but will again: count them all running
            from . import supply
            spare = min(spare, float(pw.get("availableMW", 0)) - max(supply.full_load(call), float(pw.get("usedMW", 0))))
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


def _side_conn(m: dict[str, Any], direction: str, near: dict[str, Any] | None) -> dict[str, Any] | None:
    """A splitter's output / merger's input on the side facing a machine: the game numbers these openings the
    same way whatever the yaw, so picking by number crossed the two side belts on a line facing 270 (Steve:
    "take a look at the belts, they cross over each other")."""
    cs = [c for c in m.get("connections", []) if c["dir"] == direction and not c.get("connected")]
    if not cs or near is None:
        return None
    return min(cs, key=lambda c: math.dist((c["cx"], c["cy"]), (near["cx"], near["cy"])))


def side_ports(att: dict[str, Any], direction: str, spots: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
    """A splitter's outputs / merger's inputs for a whole row of machines (spots: each machine's port), matched by
    side: the machines' left-to-right order across the line keeps the ports' order, so no two belts cross. Picking
    the nearest port one machine at a time crossed them (Dec 30, Steve: "rusty is still crossing over lines": the
    east machine's belt looped over the middle one into the merger's west input; the distances differed by 0.1 m)."""
    ports = [c for c in att.get("connections", []) if c["dir"] == direction]
    other = [c for c in att.get("connections", []) if c["dir"] != direction]
    if not ports or not other or len(spots) > len(ports):
        return [None] * len(spots)
    mx, my = sum(c["cx"] for c in ports) / len(ports), sum(c["cy"] for c in ports) / len(ports)
    fx, fy = mx - other[0]["cx"], my - other[0]["cy"]  # along the flow (in -> outs, or ins -> out reversed)
    side = lambda p: (p.get("cx", p.get("x", 0.0)) - att["x"]) * -fy + (p.get("cy", p.get("y", 0.0)) - att["y"]) * fx
    from itertools import combinations
    order = sorted(range(len(spots)), key=lambda k: side(spots[k]))
    best = min(combinations(sorted(ports, key=side), len(spots)),
               key=lambda ps: sum(abs(side(p) - side(spots[k])) for p, k in zip(ps, order)))
    out: list[dict[str, Any] | None] = [None] * len(spots)
    for p, k in zip(best, order):
        out[k] = p
    return out


def _belt(call: Call, a: dict[str, Any], b: dict[str, Any], a_out: int = 0, b_in: int = 0,
          o: dict[str, Any] | None = None, i: dict[str, Any] | None = None) -> dict[str, Any]:
    picked_o, picked_i = o is not None, i is not None  # given by side_ports: keep them
    o, i = o or _conn(a, "out", a_out), i or _conn(b, "in", b_in)
    if "Attachment" in a.get("class", "") and i and not picked_o:  # splitter -> machine: nearest opening
        o = _side_conn(a, "out", i) or o
    if "Attachment" in b.get("class", "") and o and not picked_i:  # machine -> merger: nearest opening
        i = _side_conn(b, "in", o) or i
    if not o or not i:
        return _err("missing connector", frm=a.get("class"), to=b.get("class"))
    return call("build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"],
                radius_m=2, query=BELT_QUERY)


def _match(machines: list[dict[str, Any]], cls: str, x: float, y: float) -> dict[str, Any] | None:
    cands = [m for m in machines if m["class"] == cls]
    return min(cands, key=lambda m: math.dist((m["x"], m["y"]), (x, y)), default=None) if cands else None


def _free_node(call: Call, resource: str, near: tuple[float, float],
               grid: tuple[float, float] | None = None, skip: set | None = None) -> dict[str, Any] | None:
    """The best node for its distance (walk, plus the power run when a grid point is known), weighted by purity."""
    # All nodes: the game lists 600+ in no order, and limit=200 once cut off the nearest copper node.
    nodes = [n for n in call("get_resource_nodes", limit=1000).get("nodes", [])
             if n.get("resource") == resource and n.get("kind", "node") == "node"]  # no Miner on a deposit
    # A Portable Miner sits on a node without the game calling it occupied; a Miner can't go there then.
    portables = [(p["x"], p["y"]) for p in call("portable_miner", mode="list").get("portableMiners", [])]

    def far(n: dict[str, Any]) -> float:
        return math.dist(near, (n["x"], n["y"])) + (math.dist(grid, (n["x"], n["y"])) if grid else 0.0)

    best = None
    # Purity and distance together: a Pure node counts as half as far, an Impure one twice as far (purity first
    # sent overnight lines to Pure nodes ~1 km from Steve's base when Normal ones were a few hundred metres away).
    for n in sorted(nodes, key=lambda n: far(n) * 60.0 / PURITY_RATE.get(n.get("purity"), 30.0)):
        if any(math.dist(p, (n["x"], n["y"])) < 6 for p in portables):
            continue
        if skip and (round(n["x"]), round(n["y"])) in skip:
            continue
        taken = call("find_buildables", name="Miner", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=4).get("totalMatches", 0)
        if taken:
            continue
        # The game has the final say: some nodes share their spot with a deposit or a rock and take no
        # Miner ("Invalid placement!"). Ask with a dry run (an older mod without dry runs: take it).
        tryit = call("build", query="Miner Mk.1", x=n["x"], y=n["y"], z=n["z"], dry_run=True)
        reach_only = "walk within" in str(tryit.get("reasons", "")) + str(tryit.get("error", ""))  # a bot walks there first
        if reach_only or (tryit.get("valid", True) and "error" not in tryit):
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


class Walker:
    """Keeps a bot with a body within reach of what it works on (a long line is ~70 m; reach is 30 m).
    A bot without a body (the real mod so far) never walks: the first bot_move error turns this off."""

    def __init__(self, call: Call, wait: Wait, bot: str | None) -> None:
        self.call, self.wait, self.on, self.pos = call, wait, bool(bot), None

    def near(self, x: float, y: float, z: float, within: float = 18.0) -> None:
        if not self.on or (self.pos and math.dist(self.pos, (x, y)) <= within):
            return
        mv = self.call("bot_move", x=x, y=y, z=z)
        if "error" in mv:
            self.on = False
            return
        self.wait(float(mv.get("etaSeconds", 0)) + 0.5)
        self.pos = (x, y)


def pole_caps(n_poles: int) -> list[int]:
    """Free slots per pole in a chain: the first also takes the grid line, and each pole-to-pole link takes a
    slot at both ends (POLE_SLOTS=4: one pole feeds 3 machines, two feed 2+3, three feed 2+2+3)."""
    if n_poles == 1:
        return [POLE_SLOTS - 1]
    return [POLE_SLOTS - 2] + [POLE_SLOTS - 2] * (n_poles - 2) + [POLE_SLOTS - 1]


def local_poles(machines_xy: list[tuple[float, float]], spots: list[tuple[float, float]]) -> list[list[int]]:
    """Which machines hang off which local pole: each to the nearest pole that still has a free slot."""
    if len(spots) == 1:
        return [list(range(len(machines_xy)))]
    caps = pole_caps(len(spots))
    groups: list[list[int]] = [[] for _ in spots]
    for i in sorted(range(len(machines_xy)), key=lambda i: min(math.dist(machines_xy[i], sp) for sp in spots)):
        order = sorted(range(len(spots)), key=lambda k: math.dist(machines_xy[i], spots[k]))
        k = next((k for k in order if len(groups[k]) < caps[k]), order[0])
        groups[k].append(i)
    return groups


def _wire_line(call: Call, targets: list[dict[str, Any]], pole_spots: list[tuple[float, float]], z0: float,
               max_m: float, walker: "Walker | None" = None) -> list[str]:
    """Grid -> first local pole (poles in between if far), pole -> pole, and each machine to its pole."""
    go = walker.near if walker else (lambda x, y, z: None)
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
        go(poles[0]["px"], poles[0]["py"], z0)
        r = connect_power(call, grid, poles[0], max_m)
        if not _wired(r):
            problems.append(f"power to the line's pole: {why(r)}")
    for k in range(1, len(poles)):
        go(poles[k]["px"], poles[k]["py"], z0)
        r = connect_power(call, poles[k - 1], poles[k], max_m)
        if not _wired(r):
            problems.append(f"power pole to pole: {why(r)}")
    groups = local_poles([(t["x"], t["y"]) for t in targets], pole_spots)
    for k, g in enumerate(groups):
        for i in g:
            s = (targets[i].get("powerSockets") or [None])[0]
            if not s:
                problems.append(f"power: no connector on the {SHORT.get(targets[i]['class'], targets[i]['class'])}")
                continue
            go(s["px"], s["py"], z0)
            r = connect_power(call, poles[k], s, max_m)
            if not _wired(r):
                problems.append(f"power to the {SHORT.get(targets[i]['class'], 'machine')}: {why(r)}")
    return problems


# Belt ports, metres from a machine's centre along the line (measured in Steve's save: smelter in -3 / out +2,
# constructor -3 / +3, storage -4 / +4, miner out +8, splitter and merger +-1).
PORT_IN = {"Build_SmelterMk1_C": 3.0, "Build_ConstructorMk1_C": 3.0}
PORT_OUT = {"Build_SmelterMk1_C": 2.0, "Build_ConstructorMk1_C": 3.0}
# Splitters and mergers face 90 degrees off machines: at yaw 0 their items flow +x, a machine's flow +y
# (measured: at the line's yaw a splitter sent its ore sideways and every belt after it was "invalid shape").
ATTACHMENT_YAW = 90.0
ROW_GAP = {"Build_SmelterMk1_C": 10.0, "Build_ConstructorMk1_C": 11.0}  # side by side in a row


def chain_for(product: str) -> list[str] | None:
    """The stages from a node to the product, each made from one input: Screw -> [Iron Ingot, Iron Rod, Screw]."""
    out = []
    p = product
    while p in RECIPES:
        out.insert(0, p)
        (src, _), = RECIPES[p][1].items()
        if src in RAW_RESOURCES:
            return out
        p = src
    return None


def stage_counts(chain: list[str], supply: float, split_ok: bool, first: int | None = None) -> list[int]:
    """Machines per stage: the most first-stage machines the node and belt feed such that no stage needs more
    than one splitter's worth (3). For screws that is 1 smelter -> 2 rod -> 3 screw constructors (120/min,
    the early screw line in Steve's guide video, which the Modeler's rates agree with). No splitters: 1 each."""
    if not split_ok:
        return [1] * len(chain)
    need0 = next(iter(RECIPES[chain[0]][1].values()))
    top = max(1, min(MAX_PER_SPLITTER, int(supply // need0)))
    for n1 in ([first] if first else range(top, 0, -1)):
        counts, flow = [n1], n1 * RECIPES[chain[0]][2][chain[0]]
        for prod in chain[1:]:
            k = max(1, math.ceil(flow / next(iter(RECIPES[prod][1].values())) - 0.01))
            counts.append(k)
            flow = k * RECIPES[prod][2][prod]
        if max(counts) <= MAX_PER_SPLITTER:
            return counts
    return [1] * len(chain)


def build_production_line(call: Call, wait: Wait, args: dict[str, Any], bot: str | None = None) -> dict[str, Any]:
    """A whole line from a node: miner, then each stage (a row of machines, with a splitter and merger around a
    row of 2-3), then storage. Ingots and concrete are one stage; Iron Rod, Screw, Wire, Cable, Iron Plate chain
    back to their ore."""
    product = str(args.get("product", "")).strip().title()
    product = {"Screws": "Screw", "Iron Rods": "Iron Rod", "Iron Plates": "Iron Plate"}.get(product, product)
    chain = chain_for(product) if product in RECIPES else None
    if not chain:
        return _err(f"unknown product {product!r}", supported=[p for p in RECIPES if chain_for(p)])
    (resource, need), = RECIPES[chain[0]][1].items()
    problems: list[str] = []
    prog = call("get_progress")
    no_power = bool((prog.get("gameSettings") or {}).get("noPower")) if "error" not in prog else False

    # 1. Where: the given node, or the best free node near the bot (or player), preferring nodes
    #    close to a powered connection.
    here = where(call, bot)
    grid_hint = None if no_power else _grid(call, here["x"], here["y"])[0]
    # feed: no miner of its own; the line takes its input from an output connector that's already there (a
    # splitter's spare opening), laid out from origin at yaw. Used to add a second line beside a first one when one
    # line can't use all a belt carries (Steve: "load balance the belts so that there are no bottle necks").
    feed = args.get("feed")
    if feed:
        o = args["origin"]
        node = {"resource": resource, "x": float(o["x"]), "y": float(o["y"]), "z": float(o["z"]), "purity": None}
    elif args.get("here"):
        # "build a wire line here": the node nearest the player, even with Portable Miners on it; they're picked
        # up first, like a player would (Steve: "if there's a portable miner on the copper node remove it and build").
        me = call("get_player_state").get("positionMeters") or here  # "here" is where the player stands
        mine = [n for n in call("get_resource_nodes", limit=1000).get("nodes", [])
                if n.get("resource") == resource and n.get("kind", "node") == "node"
                and math.dist((n["x"], n["y"]), (me["x"], me["y"])) <= HERE_M]
        if not mine:
            return _err(f"no {resource} node within {HERE_M:.0f} m of you")
        # The nearest one without a Miner (Portable Miners are picked up below).
        mine.sort(key=lambda n: math.dist((n["x"], n["y"]), (me["x"], me["y"])))
        free = [n for n in mine if not call("find_buildables", name="MinerMk", near_x=n["x"], near_y=n["y"],
                                                 near_z=n["z"], radius_m=4).get("totalMatches")]
        if not free:
            return _err(f"every {resource} node within {HERE_M:.0f} m of you already has a Miner")
        node = free[0]
        pm = [p for p in call("portable_miner", mode="list").get("portableMiners", [])
              if math.dist((p["x"], p["y"]), (node["x"], node["y"])) < 6]
        if pm:
            r = call("portable_miner", mode="pickup", near_x=node["x"], near_y=node["y"])
            if "error" in r:
                return _err(f"couldn't pick up the Portable Miner on the node: {r['error']}")
            got = ", ".join(f"{n} {i}" for i, n in (r.get("collected") or {}).items())
            problems.append(f"picked up {r.get('pickedUp', 0)} Portable Miner(s) from the node" + (f" ({got} to you)" if got else ""))
    elif args.get("node_x") is not None and args.get("node_y") is not None:
        node = {"resource": resource, "x": float(args["node_x"]), "y": float(args["node_y"]),
                "z": float(args.get("node_z", here["z"])), "purity": None}
        # The nearest real node: a hand-mining deposit can share the spot (Steve's base iron node has one 0.8 m
        # off), and snapping to it gave "Must be placed on a Resource Node!" in every direction.
        close = [nd for nd in call("get_resource_nodes", limit=1000).get("nodes", [])
                 if nd.get("kind", "node") == "node" and math.dist((nd["x"], nd["y"]), (node["x"], node["y"])) < 4]
        if close:
            node = min(close, key=lambda nd: math.dist((nd["x"], nd["y"]), (node["x"], node["y"])))
    else:
        node = _free_node(call, resource, (here["x"], here["y"]),
                          grid=(grid_hint["px"], grid_hint["py"]) if grid_hint else None)
        if not node:
            return _err(f"no free {resource} node found")

    # 2. How many machines per stage the node and one Mk.1 belt can feed. Fair play without Splitter or
    #    Merger unlocked: one machine a stage (a simple line) instead of blocking the whole job.
    supply = min(PURITY_RATE.get(node.get("purity"), 60.0), BELT_RATE["Build_ConveyorBeltMk1_C"])
    if feed:
        supply = float(feed.get("rate", 30.0))
    unlocked = set(prog.get("unlockedBuildings") or []) if prog.get("fairPlay") else set()
    lacking = [q for q in SPLIT_MERGE if unlocked and q not in unlocked]
    want_first = int(args["machines"]) if args.get("machines") else None
    counts = stage_counts(chain, supply, True, want_first)
    if want_first and counts[0] != want_first:
        problems.append(f"asked for {want_first} machines; the node, belt and splitters allow {counts[0]}")
    if max(counts) > 1 and lacking:
        problems.append(f"{' and '.join(lacking)} not unlocked yet, so built a simple line with 1 machine a stage "
                        f"instead of {'/'.join(map(str, counts))}")
        counts = [1] * len(chain)
    classes = [RECIPES[p][0] for p in chain]

    # The line runs the way the belt ports face (at yaw 0 items flow north, +y), packed close so belts are
    # short and straight (Steve: the first real line ran east-west with 20 m gaps), and turns to the
    # flattest of four directions (short belts can't climb: "Conveyor Belt is too steep!").
    x0, y0, z0 = node["x"], node["y"], node["z"]
    rows = []  # per stage: (u of splitter or None, u of machines, u of merger or None, side offsets)
    cursor = 8.0  # the miner's output port
    # The last stage makes more than one Mk.1 belt carries (3 screw constructors: 120/min on a 60/min belt): each of
    # its machines gets its own container instead of a merger (Steve: "load balance the belts so that there are no
    # bottle necks"; both screw lines at his base ran at half speed behind their last belt).
    split_end = counts[-1] > 1 and counts[-1] * RECIPES[chain[-1]][2][chain[-1]] > BELT_RATE["Build_ConveyorBeltMk1_C"]
    for n_row, (cls, k) in enumerate(zip(classes, counts)):
        gap = ROW_GAP.get(cls, 10.0)
        vs = [0.0, gap, -gap][:k]
        if split_end and n_row == len(classes) - 1:
            us = cursor + 5
            um = us + 9 + PORT_IN.get(cls, 4.0)
            rows.append((us, um, None, vs))
            cursor = um + PORT_OUT.get(cls, 4.0)
        elif k == 1:
            um = cursor + 5 + PORT_IN.get(cls, 4.0)
            rows.append((None, um, None, vs))
            cursor = um + PORT_OUT.get(cls, 4.0)
        else:
            # Side machines' belts turn 90 degrees into and out of the row: about 6 m was too tight for the
            # merger side ("Invalid Conveyor Belt shape!"), so leave 9 m before the row and 11 m after it.
            us = cursor + 5
            um = us + 9 + PORT_IN.get(cls, 4.0)
            uq = um + PORT_OUT.get(cls, 4.0) + 11
            rows.append((us, um, uq, vs))
            cursor = uq
    uc = cursor + 5 + 4  # storage (input port 4 m behind its centre)
    # From the miner's output port on: the ground at the node itself is the top of the ore rock (55 m where the
    # ground was 39 m), which made the flat direction look the steepest.
    sample_u = sorted({8.0, uc - 4, uc} | {r[1] for r in rows} | {r[1] - 4 for r in rows})
    # Keep clear of what already stands there (Steve's base is next to a free iron node).
    others = [(b["x"], b["y"]) for b in snapshot(call, x0, y0, z0, uc + 15)
              if not any(k in b["cls"] for k in ("PowerLine", "ConveyorBelt")) and math.dist((b["x"], b["y"]), (x0, y0)) > 3]
    # Directions best first; if the placement check fails one way, the next is tried (like a player turning the
    # build around: a sloped node once refused the miner one way and took it another).
    keys: list = []
    if feed:
        yaws = [float(args.get("yaw", 0.0)) % 360]  # laid out where it was asked; no slope or cliff handling
    else:
        yaws = _ranked_yaws(call, x0, y0, sample_u, sorted({v for r in rows for v in r[3]}), others, keys)
        # A stage of two has its second machine on one side; the other side may be the flat one (Dec 29: south of
        # an iron node by Steve's base, the west half ran into a rock wall and the east half was flat).
        if any(len(r[3]) == 2 for r in rows):
            m_rows = [(a_, b_, c_, [-v for v in vs] if len(vs) == 2 else vs) for a_, b_, c_, vs in rows]
            m_keys: list = []
            m_yaws = _ranked_yaws(call, x0, y0, sample_u, sorted({v for r in m_rows for v in r[3]}), others, m_keys)
            if m_keys and keys and _rank(m_keys[0]) < _rank(keys[0]):
                rows, yaws, keys[:] = m_rows, m_yaws, m_keys
        # A direction a floor can level beats one that climbs a cliff, even when both look as steep somewhere.
        order = sorted(range(len(yaws)), key=lambda k: _rank(keys[k]))
        yaws, keys[:] = [yaws[k] for k in order], [keys[k] for k in order]
    # Too steep even the best way: short belts can't climb it. Try the next node (unless this one was asked for).
    if keys and keys[0][3] > STEEP_MAX and (args.get("node_x") is None or args.get("_auto_node")):
        tried = set(args.get("_tried", set())) | {(round(x0), round(y0))}
        if len(tried) < 4:
            nxt = _free_node(call, resource, (here["x"], here["y"]), skip=tried)
            if nxt:
                return build_production_line(call, wait, {**args, "_tried": tried, "node_x": nxt["x"], "node_y": nxt["y"],
                                                         "node_z": nxt["z"], "_auto_node": True}, bot)
    # Still steep after that (a cliff, or every flat way blocked by buildings): a pad can rise only 3.5 m, so
    # don't build (Dec 29: next to Steve's base the one clear way ran up a 33 m cliff; half the line ended on top).
    lift = None
    if keys and keys[0][3] > STEEP_MAX and keys[0][2] > PAD_MAX_SPREAD and (not unlocked or LIFT_QUERY in unlocked):
        all_vs = sorted({v for r in rows for v in r[3]})
        for y_try in yaws:
            lift = _lift_plan(call, x0, y0, z0, y_try, all_vs, uc + 4, others)
            if lift:
                break
    if lift:
        # The miner stays on its node; the rest of the line is laid out from its own origin on the top.
        yaws = [lift["line_yaw"]]
        problems.append(f"carried the ore up a {lift['z_top'] - lift['z_low']:.0f} m cliff with a conveyor lift")
    elif keys and keys[0][3] > STEEP_MAX and keys[0][2] > PAD_MAX_SPREAD:
        return _err(f"no room for the line at this node: the clear way runs into a {keys[0][2]:.0f} m climb "
                    f"and the flat ways are blocked by buildings", direction={"scores": keys})
    n = sum(counts)
    n_belts = 2 + sum((2 * k if k > 1 else 0) + (1 if k == 1 else 2) for k in counts) - 1

    lx0, ly0 = (lift["ox"], lift["oy"]) if lift else (x0, y0)

    def lay_out(yaw: float) -> dict[str, Any]:
        at = lambda u, v=0.0: _along(lx0, ly0, yaw, u, v)
        plan = [] if feed else [("Miner Mk.1", "Build_MinerMk1_C", x0, y0)]
        for (us, um, uq, vs), cls in zip(rows, classes):
            if us is not None:
                plan.append(("Conveyor Splitter", "Build_ConveyorAttachmentSplitter_C", *at(us)))
            plan += [(MACHINE_NAMES[cls], cls, *at(um, v)) for v in vs]
            if uq is not None:
                plan.append(("Conveyor Merger", "Build_ConveyorAttachmentMerger_C", *at(uq)))
        for v in (rows[-1][3] if split_end else [0.0]):
            plan.append(("Storage Container", "Build_StorageContainerMk1_C", *at(uc, v)))
        # Power: a pole beside each row (poles chained), wired to the nearest powered connection with a free slot.
        powered_xy = [(x0, y0)] + [at(r[1], v) for r in rows for v in r[3]]  # miner, then every machine
        pole_spots: list[tuple[float, float]] = []
        grid, max_m, run_poles, cable = None, 100.0, 0, 0
        if not no_power:
            pole_spots = [at(r[1], min(r[3]) - 8) for r in rows]
            if len(powered_xy) > sum(pole_caps(len(pole_spots))):
                pole_spots.append(at(rows[-1][1], max(rows[-1][3]) + 8))
            plan += [(POLE_QUERY, "Build_PowerPoleMk1_C", px, py) for px, py in pole_spots]
            grid, max_m = _grid(call, *pole_spots[0])
            groups = local_poles(powered_xy, pole_spots)
            cable = sum(line_units(math.dist(powered_xy[i], pole_spots[k])) for k, g in enumerate(groups) for i in g)
            cable += sum(line_units(math.dist(pole_spots[k - 1], pole_spots[k])) for k in range(1, len(pole_spots)))
            if grid:
                run_poles, units = run_cost(math.dist((grid["px"], grid["py"]), pole_spots[0]), max_m)
                cable += units
        return {"yaw": yaw, "at": at, "plan": plan, "center": at((rows[0][1] + uc) / 2), "pole_spots": pole_spots,
                "grid": grid, "max_m": max_m, "run_poles": run_poles, "cable": cable}

    L = lay_out(yaws[0])
    yaw, at, plan, (cx, cy), pole_spots = L["yaw"], L["at"], L["plan"], L["center"], L["pole_spots"]
    grid, max_m, run_poles, cable = L["grid"], L["max_m"], L["run_poles"], L["cable"]
    # Sloped or bumpy ground: like a player, put the line on a flat foundation pad whose top is level with the
    # miner's base, so every belt port is at the same height (a foundation's top is its flat_z + 0.5 m).
    pad: list[tuple[float, float]] = []
    pad_top = z0 + 0.1
    # A steady gentle slope more than a pad can level (it rises at most 3.5 m): follow the ground instead; each short
    # belt then climbs a little (Dec 29: a 10 m slope south of Steve's copper node got a pad 3.5 m up, the machines
    # stood on the ground above it and the first and last belts were too steep).
    # The first machine's ground against the miner's height (a miner stands ~1 m above its node): a node on a rock
    # above the ground around it (limestone nodes east of Steve's base, 2 and 10 m up) needs a floor level with the
    # miner (foundations can stand in the air), or its first belt drops metres in 5 m.
    g1 = None if lift or feed else call("get_ground_z", x=at(rows[0][1])[0], y=at(rows[0][1])[1]).get("groundZ_m")
    off_level = g1 is not None and abs(float(g1) - (z0 + 1.0)) > 1.5
    follow = bool(keys) and keys[0][2] > PAD_RISE_M and keys[0][3] <= STEEP_MAX and not off_level
    if follow:
        problems.append(f"followed the slope ({keys[0][2]:.0f} m along the line, too much for a level pad)")
    if not lift and not follow and keys and (keys[0][3] > PAD_STEEP or keys[0][2] > PAD_SPREAD or args.get("floor") or off_level) and "Foundation (1 m)" in unlocked_all(prog):
        def pad_for(at_):
            cells = pad_cells([at_(u, v) for u in (12.0, uc + 5) for v in (min(min(r[3]) for r in rows) - 9,
                                                                            max(max(r[3]) for r in rows) + 9)],
                              (x0, y0) if feed else None)  # with a Miner, pad_clear leaves out just its footprint
            # The pad's top at the highest ground under it (a buried foundation is refused), at most 3.5 m above
            # the miner's base.
            hs = [h for h in (call("get_ground_z", x=cx_, y=cy_).get("groundZ_m") for cx_, cy_ in cells) if h is not None]
            top = min(max(z0 + 0.1, max(hs)), z0 + PAD_RISE_M) if hs else z0 + 0.1
            us0, um0 = rows[0][0], rows[0][1]
            u_in = us0 - 1.0 if us0 is not None else um0 - 3.0  # the first piece's input
            return pad_clear(cells, at_, top, z0 + MINER_OUT_DZ, u_in, miner=not feed), top

        def shift(extra):
            return [(None if a_ is None else a_ + extra, b_ + extra, None if c_ is None else c_ + extra, vs)
                    for a_, b_, c_, vs in rows], uc + extra
        pad, pad_top = pad_for(at)
        # Up onto the pad: the first belt must not climb more than a belt can, so leave it room; and every piece but
        # the Miner must stand on the pad (a splitter left on the ground beside it had both belts cut into the pad).
        need = (pad_top - z0) / STEEP_MAX - 5.0
        moved = 0.0
        for _ in range(7):
            off = [q for q, _c, px, py in plan if q not in ("Miner Mk.1", POLE_QUERY) and not on_pad(pad, q, px, py, yaw)]
            step = min(12.0, need) if need > 0 and not moved else (4.0 if off else 0.0)
            if step <= 0 or moved + step > 28.0:
                if off:
                    problems.append(f"{off[0]} isn't fully on the pad (it may not fit, or its belts may clip the pad's edge)")
                break
            rows, uc = shift(step)
            moved += step
            L = lay_out(yaws[0])
            yaw, at, plan, (cx, cy), pole_spots = L["yaw"], L["at"], L["plan"], L["center"], L["pole_spots"]
            grid, max_m, run_poles, cable = L["grid"], L["max_m"], L["run_poles"], L["cable"]
            pad, pad_top = pad_for(at)

    # 3. A bot claims the site and walks there.
    claim_id = None
    if bot:
        claim_id, taken = claim(call, x=cx, y=cy, radius_m=max(28.0, uc / 2 + 12), purpose=f"{product} line")
        if taken:
            return _err(f"site is taken: {taken}")
    walker = Walker(call, wait, bot)

    # 4. Fair play: unlocks, materials and power for the whole line before placing anything.
    mw = (0 if feed else MACHINE_MW.get("Build_MinerMk1_C", 0)) + sum(k * MACHINE_MW.get(c, 0) for c, k in zip(classes, counts))
    plates = belt_plates(1) * n_belts // 2 if max(counts) == 1 else belt_plates(max(counts)) + belt_plates(1) * (len(chain) - 1)
    extra = {"Iron Plate": plates, **({"Cable": cable} if cable else {})}
    if pad:
        extra["Concrete"] = extra.get("Concrete", 0) + PAD_CONCRETE * len(pad)
    needs = check_can_build(call, [q for q, _, _, _ in plan] + [POLE_QUERY] * run_poles + [LIFT_QUERY] * bool(lift), mw, (x0, y0, z0),
                            also_unlocked=(BELT_QUERY,) + (() if no_power else (POLE_QUERY, LINE_QUERY)),
                            extra_items=extra, prog=prog)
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
    def make_items(yaw: float, plan: list) -> tuple[list[dict[str, Any]], list[list[int]]]:
        def yaw_for(q: str) -> float:
            if q == "Miner Mk.1" and lift:
                return lift["yaw"]  # its output faces the lift
            return (yaw + ATTACHMENT_YAW) % 360 if q in SPLIT_MERGE else yaw
        zq = lambda q: z0 if q == "Miner Mk.1" else lift["z_top"] if lift else pad_top + 0.2 if pad else z0
        items = [{"query": q, "x": x, "y": y, "z": zq(q), **({"yaw": yaw_for(q)} if yaw_for(q) and "Pole" not in q else {})}
                 for q, _, x, y in plan]
        # In reach-sized chunks along the line, so a bot with a body can walk it (one chunk without one).
        chunks: list[list[int]] = []
        for k in sorted(range(len(items)), key=lambda k: math.dist((items[k]["x"], items[k]["y"]), (x0, y0))):
            if chunks and (not walker.on or math.dist((items[chunks[-1][0]]["x"], items[chunks[-1][0]]["y"]),
                                                      (items[k]["x"], items[k]["y"])) <= 30):
                chunks[-1].append(k)
            else:
                chunks.append([k])
        return items, chunks

    items, chunks = make_items(yaw, plan)

    def run_chunks(dry_run: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{}] * len(items)
        for ch in chunks:
            mx = sum(items[k]["x"] for k in ch) / len(ch)
            my = sum(items[k]["y"] for k in ch) / len(ch)
            walker.near(mx, my, z0, within=6)
            r = call("build_many", items=[{**items[k], **({"dry_run": True} if dry_run else {})} for k in ch])
            for k, res in zip(ch, r.get("results", [])):
                out[k] = res
        return out

    if pad:  # the pad goes down first; the line is then placed on it (one direction: the pad is built for it)
        walker.near(cx, cy, z0)
        laid = call("build_many", items=[{"query": "Foundation", "x": px, "y": py, "z": pad_top - 0.5, "grid": 8,
                                          "flat_z": pad_top - 0.5} for px, py in pad])
        n_laid = sum(1 for r in laid.get("results", []) if "built" in r)
        problems.append(f"put the line on a foundation floor ({n_laid} foundations)" if args.get("floor") else
                        f"put the line on a flat foundation pad ({n_laid} foundations; the ground there isn't level)")
        yaws = yaws[:1]
    first_bad: list[str] = []
    for k_yaw, y_try in enumerate(yaws):
        if k_yaw:
            L = lay_out(y_try)
            yaw, at, plan, (cx, cy), pole_spots = L["yaw"], L["at"], L["plan"], L["center"], L["pole_spots"]
            grid, max_m = L["grid"], L["max_m"]
            items, chunks = make_items(yaw, plan)
        dry_results = run_chunks(True)
        bad = [f"{items[k]['query']}: {why(r)}" for k, r in enumerate(dry_results) if not r.get("valid")]
        if not bad:
            if k_yaw:
                problems.append(f"turned the line to face {int(yaw)} degrees (the first way didn't fit: {first_bad[0]})")
            break
        first_bad = first_bad or bad
    else:
        if claim_id:
            call("release_area", claim_id=claim_id)
        _remove_pad(call, pad, pad_top)  # a failed line leaves no pad behind (each retry once stacked another)
        return _err("can't place the line here (tried all four directions)", reasons=first_bad)
    # What stands near the site now, so the line's own pieces can be told apart afterwards (for rebuilds).
    reach = uc / 2 + 30.0 + (min(math.dist((grid["px"], grid["py"]), (cx, cy)), 110.0) if grid else 0.0)
    reach = max(reach, math.dist((x0, y0), (cx, cy)) + 12.0)  # a lifted line's miner stands apart
    zc = (z0 + lift["z_top"]) / 2 if lift else z0  # the middle height (a lifted line spans the cliff)
    if lift:
        reach += abs(lift["z_top"] - z0) / 2
    before = snapshot(call, cx, cy, zc, reach)
    results = run_chunks(False)
    built = {"results": results, "failed": sum(1 for r in results if "built" not in r)}
    if built["failed"]:
        problems += [why(r) for r in results if "built" not in r]
    if prog.get("fairPlay"):
        take_off_todo(call, [items[k]["query"] for k, r in enumerate(results) if "built" in r])
        if cable and not built["failed"]:  # the line's Cable came off the list with it (it's used when wiring)
            call("todo", mode="remove", items=[{"query": "Cable", "amount": cable}])

    # 6. Find what we built and connect it.
    st = call("get_machine_status", near_x=cx, near_y=cy, near_z=zc,
              radius_m=max(uc / 2 + 25, reach), limit=60)
    ms = st.get("machines", [])
    no_power = no_power or bool(st.get("noPower"))
    miner = _match(ms, "Build_MinerMk1_C", x0, y0)
    if feed:  # the line's input comes from this connector instead of a miner
        miner = {"class": "feed", "x": float(feed["x"]), "y": float(feed["y"]), "z": float(feed["z"]),
                 "connections": [{"dir": "out", "cx": float(feed["x"]), "cy": float(feed["y"]), "cz": float(feed["z"])}]}
    boxes = [_match(ms, "Build_StorageContainerMk1_C", *at(uc, v)) for v in (rows[-1][3] if split_end else [0.0])]
    storage = boxes[0]
    stage_ms, splitters, mergers = [], [], []
    for (us, um, uq, vs), cls in zip(rows, classes):
        stage_ms.append([_match(ms, cls, *at(um, v)) for v in vs])
        splitters.append(_match(ms, "Build_ConveyorAttachmentSplitter_C", *at(us)) if us is not None else None)
        mergers.append(_match(ms, "Build_ConveyorAttachmentMerger_C", *at(uq)) if uq is not None else None)
    missing = (not miner or not storage or None in boxes or any(None in row for row in stage_ms)
               or any(us is not None and sp is None for (us, _, _, _), sp in zip(rows, splitters))
               or any(uq is not None and mg is None for (_, _, uq, _), mg in zip(rows, mergers)))
    if missing:
        return _err("built pieces not found afterwards", problems=problems)

    belts = []
    src = miner
    if lift:  # the lift goes up after the line (it needs nothing under it), then the ore rides it
        lx, ly = _along(x0, y0, lift["yaw"], lift["u"], 0)
        # A lift's bottom opening faces its local +x: turned 90 degrees back from the line, it faces the miner
        # (at the line's own yaw it faced away and the belt had to U-turn: "too steep" / "invalid shape").
        lr = call("build", query=LIFT_QUERY, x=lx, y=ly, z=lift["z_low"], yaw=(lift["yaw"] - 90) % 360,
                  top_z=lift["z_top"] + 1.0)
        if "error" in lr:
            problems.append(f"lift: {lr.get('reasons') or lr['error']}")
        else:
            bz = float(lr.get("liftBaseZ", lr["at"]["z"]))
            lx, ly = lr["at"]["x"], lr["at"]["y"]  # the game puts a lift a couple of metres off the asked spot
            lifted = {"class": "Build_ConveyorLiftMk1_C", "x": lx, "y": ly, "z": bz, "connections": [
                {"dir": "in", "cx": lx, "cy": ly, "cz": bz},
                {"dir": "out", "cx": lx, "cy": ly, "cz": bz + float(lr.get("liftHeight", 0))}]}
            src = lifted  # the miner's belt goes on after the top one (see below)

    def belt(a, b, a_out=0, b_in=0, o=None, i=None):  # walk to each belt first (a bot with a body)
        walker.near((a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2, z0)
        return _belt(call, a, b, a_out, b_in, o, i)

    for n_row, (row, sp, mg) in enumerate(zip(stage_ms, splitters, mergers)):
        if len(row) == 1:
            belts.append(belt(src, row[0]))
            src = row[0]
        else:
            belts.append(belt(src, sp))
            last_row = split_end and n_row == len(stage_ms) - 1
            outs = side_ports(sp, "out", [_conn(m, "in") or m for m in row])
            ins = [None] * len(row) if last_row else side_ports(mg, "in", [_conn(m, "out") or m for m in row])
            for k, m in enumerate(row):
                belts.append(belt(sp, m, a_out=k, o=outs[k]))
                if last_row:
                    belts.append(belt(m, boxes[k]))  # its own container
                else:
                    belts.append(belt(m, mg, b_in=k, i=ins[k]))
            src = mg
    if not split_end:
        last = belt(src, storage)
        o = _conn(src, "out") if isinstance(src, dict) else None
        if "built" not in last and "steep" in why(last).lower() and o and storage:
            # On a slope the box can stand metres above what feeds it, 4 m away: put it level with that belt, sunk a
            # little into the ground (Steve's copper wire line, Dec 29).
            call("dismantle", x=storage["x"], y=storage["y"], z=storage["z"], radius_m=2, name="StorageContainer")
            fz = float(o["cz"]) - 1.0
            nb = call("build", query="Storage Container", x=storage["x"], y=storage["y"], z=fz, yaw=yaw, flat_z=fz)
            if "built" in nb:
                again = call("get_machine_status", near_x=storage["x"], near_y=storage["y"], near_z=fz, radius_m=4)
                storage = _match(again.get("machines", []), "Build_StorageContainerMk1_C", storage["x"], storage["y"]) or storage
                boxes[0] = storage
                last = belt(src, storage)
        belts.append(last)
    if src is not miner and lift and "lifted" in locals():
        # Only now: a new lift's two openings are both free, and a belt aimed at the bottom one snapped to the top
        # ("too long", "too steep"); with the top belted, the bottom is the only one left.
        belts.append(belt(miner, lifted))
    problems += [f"belt: {why(b)}" for b in belts if "built" not in b]

    for row, prod in zip(stage_ms, chain):
        for m in row:
            walker.near(m["x"], m["y"], z0)
            r = call("set_recipe", x=m["x"], y=m["y"], z=m["z"], product=prod, radius_m=2)
            if not r.get("recipeSet"):
                problems.append(f"recipe: {r.get('error')}")

    # 7. Power: grid -> first pole (poles in between if far), pole -> pole, each machine to its pole.
    machines = [m for row in stage_ms for m in row]
    if not no_power:
        problems += _wire_line(call, [miner] + machines, pole_spots, z0, max_m, walker)

    # A belt or power line can still run short (its cost grows with length): tell the player once.
    short = [p for p in problems if "not enough materials" in p or " is locked" in p]
    if short:
        call("notify_player", title=f"{bot or 'Bot'} needs something", sender=bot or "Bot",
             message=f"The {product} line is placed but not finished:\n- " + "\n- ".join(short))

    # 8. Let it run, then check: working = making its stage's product with the output belted.
    wait(20 + 10 * (len(chain) - 1))  # later stages start once the first ones have filled the belts
    check = summarize_area(call, {"x": cx, "y": cy, "z": zc, "radius_m": max(uc / 2 + 20, reach)})
    stuck = {p.split(":")[0] for p in check.get("problems", []) if "output not belted" in p}
    kinds = {SHORT[c] for c in classes}
    flowing = sum(1 for m in check.get("machines", []) if m.get("what") in kinds and m.get("making") in chain
                  and f"{m['what']} at {m['at'][0]},{m['at'][1]}" not in stuck)
    box = min((m for m in check.get("machines", []) if m.get("what") == "storage"),
              key=lambda m: math.dist(m["at"], (storage["x"], storage["y"])), default={})
    if bot and claim_id and flowing == n:
        call("release_area", claim_id=claim_id)
        claim_id = None
    return {
        "product": product, "node": {k: node.get(k) for k in ("resource", "purity", "x", "y", "z")},
        "machines": n, "stages": [{"makes": p, "machines": k} for p, k in zip(chain, counts)],
        "expectedPerMin": counts[-1] * RECIPES[product][2][product], "machinesProducing": flowing,
        "storage": {"x": storage["x"], "y": storage["y"], "z": storage["z"], "holds": box.get("holds", {})},
        "claimStillHeld": claim_id, "problems": problems + check.get("problems", []),
        "pieces": new_pieces(before, snapshot(call, cx, cy, zc, reach)),
        "direction": {"yaw": yaw, "ranked": yaws, "scores": [list(k) for k in keys], "pad": len(pad)},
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
