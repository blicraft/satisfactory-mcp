"""Foundation slab mode: find flat-ish ground and lay big foundation slabs that hug the terrain.

Built on the mod's own tools: get_ground_z to read the terrain, build with
grid=8 (world-grid snapping) and flat_z (one level for a group of foundations),
and lightweight_list to see foundations already there (the game stores
foundations as lightweight instances that find_buildables doesn't see).

"Terrace" mode (the default) splits the slab into 32 m blocks (4 x 4
foundations) and sets each block's level just above its own highest ground,
so the slab steps with the land instead of towering over low spots. "Flat"
mode uses one level for the whole slab. Cells where the ground falls away more
than max_drop_m (default 10) below the level, a cliff or a lake, are left out.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from .macros import claim

Call = Callable[..., dict[str, Any]]
Wait = Callable[[float], None]

CELL = 8.0  # foundation size
BLOCK_CELLS = 4  # 4 x 4 foundations per terrace block
STEP = 2.0  # level step, the height of one foundation
FOUNDATION_CONCRETE = 5  # approximate cost per foundation
MAX_SIZE = 112.0
BOT_REACH_M = 25.0

SLAB_TOOLS = [
    {"name": "find_flat_area",
     "description": "Find the flattest open spots for a foundation slab near a point: no water, no buildings, no "
                    "existing foundations, no other bot's claim. Returns up to 3 spots with how uneven the ground is. "
                    "Args: near_x, near_y, size_m (default 48), search_m (default 200).",
     "inputSchema": {"type": "object", "properties": {
         "near_x": {"type": "number"}, "near_y": {"type": "number"}, "size_m": {"type": "number"},
         "search_m": {"type": "number"}}, "required": ["near_x", "near_y"]}},
    {"name": "build_foundation_slab",
     "description": "Lay a square foundation slab centered on x,y: size_m per side (8 to 112, default 48). "
                    "mode 'terrace' (default) steps with the terrain in 32 m blocks; 'flat' is one level. "
                    "Skips water and cliffs and cells already covered. Uses about 5 Concrete per foundation.",
     "inputSchema": {"type": "object", "properties": {
         "x": {"type": "number"}, "y": {"type": "number"}, "size_m": {"type": "number"},
         "mode": {"type": "string", "enum": ["terrace", "flat"]}, "max_drop_m": {"type": "number"}},
         "required": ["x", "y"]}},
]
SLAB_NAMES = {t["name"] for t in SLAB_TOOLS}


def _ceil_step(z: float) -> float:
    return math.ceil(z / STEP) * STEP


def _concrete(call: Call, bot: str | None) -> int:
    """Concrete to build with: plenty under No Build Cost; else the bot's (with a body) or the player's."""
    prog = call("get_progress")
    if (prog.get("gameSettings") or {}).get("noBuildCost"):
        return 10 ** 6
    inv = call("bot_state").get("inventory", []) if bot else []
    if not isinstance(inv, list) or not inv or "error" in inv:
        inv = call("get_player_inventory").get("items", [])
        if not inv:  # the real mod reports the player's inventory in get_progress (item: count)
            return int((prog.get("inventory") or {}).get("Concrete", 0))
    return int(sum(i["count"] for i in inv if i.get("item") == "Concrete"))


def find_flat_area(call: Call, args: dict[str, Any], bot: str | None = None) -> dict[str, Any]:
    nx, ny = float(args["near_x"]), float(args["near_y"])
    size = max(CELL * 2, min(float(args.get("size_m", 48)), MAX_SIZE))
    search = max(size, min(float(args.get("search_m", 200)), 1000))
    claims = [c for c in call("list_claims").get("claims", []) if c.get("bot") != bot]
    spots = []
    steps = int(search // size)
    for i in range(-steps, steps + 1):
        for j in range(-steps, steps + 1):
            x, y = nx + i * size, ny + j * size
            d = math.dist((x, y), (nx, ny))
            if d > search:
                continue
            h = size / 2 - 2
            zs = [call("get_ground_z", x=x + dx, y=y + dy).get("groundZ_m", 0.0)
                  for dx in (-h, 0, h) for dy in (-h, 0, h)]
            if max(zs) - min(zs) > 12:  # a cliff or a lake shore runs through it
                continue
            reach = size * 0.75
            if call("lightweight_list", x=x, y=y, radius_m=reach).get("total", 0):
                continue
            if call("find_buildables", near_x=x, near_y=y, near_z=max(zs), radius_m=reach).get("totalMatches", 0):
                continue
            if any(math.dist((c["x"], c["y"]), (x, y)) < c["radius"] + reach for c in claims):
                continue
            spots.append({"x": round(x, 1), "y": round(y, 1), "unevenM": round(max(zs) - min(zs), 1),
                          "distanceM": round(d), "score": round(max(zs) - min(zs) + d / 100, 2)})
    spots.sort(key=lambda s: s["score"])
    return {"sizeM": size, "spots": spots[:3]} if spots else {"error": "no open, even spot found nearby"}


def build_foundation_slab(call: Call, wait: Wait, args: dict[str, Any], bot: str | None = None) -> dict[str, Any]:
    cx, cy = float(args["x"]), float(args["y"])
    size = max(CELL, min(float(args.get("size_m", 48)), MAX_SIZE))
    mode = str(args.get("mode") or "terrace")
    max_drop = float(args.get("max_drop_m", 10))
    n = max(1, round(size / CELL))
    x0 = math.floor((cx - n * CELL / 2) / CELL) * CELL + CELL / 2
    y0 = math.floor((cy - n * CELL / 2) / CELL) * CELL + CELL / 2
    cells = [(i, j, x0 + i * CELL, y0 + j * CELL) for i in range(n) for j in range(n)]

    existing = call("lightweight_list", x=cx, y=cy, radius_m=n * CELL).get("items", [])
    covered = {(round(f["x"]), round(f["y"])) for f in existing}
    ground = {(i, j): call("get_ground_z", x=x, y=y).get("groundZ_m", 0.0) for i, j, x, y in cells}

    # Choose levels: one per 32 m block (terrace) or one for everything (flat).
    def block(i: int, j: int) -> tuple[int, int]:
        return (0, 0) if mode == "flat" else (i // BLOCK_CELLS, j // BLOCK_CELLS)

    groups: dict[tuple[int, int], list[tuple[int, int, float, float]]] = {}
    for c in cells:
        groups.setdefault(block(c[0], c[1]), []).append(c)
    levels: dict[tuple[int, int], float] = {}
    for b, cs in groups.items():
        zs = sorted(ground[(i, j)] for i, j, _, _ in cs)
        median = zs[len(zs) // 2]
        land = [z for z in zs if z >= median - max_drop]  # ignore water and cliff bottoms when picking the level
        levels[b] = _ceil_step(max(land) + 0.5)

    plan, skipped = {}, {"cliffOrWater": 0, "alreadyBuilt": 0, "noConcrete": 0}
    for i, j, x, y in cells:
        lvl = levels[block(i, j)]
        if (round(x), round(y)) in covered:
            skipped["alreadyBuilt"] += 1
        elif ground[(i, j)] < lvl - max_drop:
            skipped["cliffOrWater"] += 1
        else:
            plan.setdefault(block(i, j), []).append((x, y, lvl))

    total = sum(len(v) for v in plan.values())
    afford = _concrete(call, bot) // FOUNDATION_CONCRETE
    if afford < total:
        skipped["noConcrete"] = total - afford
    budget = afford

    claim_id = None
    if bot and total:
        claim_id, taken = claim(call, x=cx, y=cy, radius_m=min(n * CELL * 0.72 + 4, 80), purpose="foundation slab")
        if taken:
            return {"error": f"site is taken: {taken}"}
    pos = list(call("bot_state").get("positionMeters", {"x": cx, "y": cy, "z": 0}).values()) if bot else None

    built, problems = 0, []
    for b, items in sorted(plan.items()):
        if budget <= 0:
            break
        items = items[:budget]
        if bot:
            bx = sum(p[0] for p in items) / len(items)
            by = sum(p[1] for p in items) / len(items)
            if math.dist(pos[:2], (bx, by)) > 4:
                mv = call("bot_move", x=bx, y=by, z=items[0][2])
                wait(float(mv.get("etaSeconds", 0)) + 1)
                pos = [bx, by, items[0][2]]
        r = call("build_many", items=[{"query": "Foundation", "x": x, "y": y, "z": z, "grid": CELL, "flat_z": z}
                                      for x, y, z in items])
        built += int(r.get("built", 0))
        budget -= int(r.get("built", 0))
        for res in r.get("results", []):
            if "built" not in res:
                problems.append(str(res.get("reasons") or res.get("error")))
    if claim_id:
        call("release_area", claim_id=claim_id)
    uniq = sorted(set(problems))
    return {"at": {"x": round(cx, 1), "y": round(cy, 1)}, "sizeM": n * CELL, "mode": mode, "foundations": built,
            "areaM2": int(built * CELL * CELL), "levelsM": sorted({lvl for items in plan.values() for *_, lvl in items}),
            "skipped": {k: v for k, v in skipped.items() if v}, "concreteUsed": built * FOUNDATION_CONCRETE,
            "problems": uniq[:5]}


def slab_mode(call: Call, wait: Wait, near: tuple[float, float], count: int = 3, size_m: float = 48,
              bot: str | None = None, should_stop: Callable[[], bool] = lambda: False,
              report: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """Keep finding open spots near a point and laying slabs until count is reached, concrete runs out, or stopped."""
    done = []
    for k in range(count):
        if should_stop():
            break
        if _concrete(call, bot) < FOUNDATION_CONCRETE * 4:
            report("Out of concrete, stopping slab mode.")
            break
        found = find_flat_area(call, {"near_x": near[0], "near_y": near[1], "size_m": size_m, "search_m": 300}, bot=bot)
        if "error" in found:
            report("No more open, even ground nearby.")
            break
        spot = found["spots"][0]
        r = build_foundation_slab(call, wait, {"x": spot["x"], "y": spot["y"], "size_m": size_m}, bot=bot)
        if "error" in r or not r["foundations"]:
            report(f"Couldn't lay slab {k + 1}: {r.get('error') or '; '.join(r.get('problems', [])) or 'nothing built'}")
            break
        done.append(r)
        levels = ", ".join(f"{z:g}" for z in r["levelsM"])
        report(f"Slab {k + 1} of {count}: {r['foundations']} foundations ({r['areaM2']} m²) at "
               f"{r['at']['x']:.0f},{r['at']['y']:.0f}, level {levels} m.")
    return {"slabs": len(done), "foundations": sum(r["foundations"] for r in done),
            "areaM2": sum(r["areaM2"] for r in done), "details": done}
