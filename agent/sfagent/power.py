"""Power for the whole base (Steve, Dec 30: "start building enough coal power capacity so that we can turn off
unlimited power"). While No Power was on, lines were built without a single power pole.

wire_area   poles on every floor of a line or tower: each pole feeds up to two machines and the next pole
trunk       a pole line between two areas, planned on the ground heights so no span is too long (cliffs too)
demand      what the machines draw at full load, from the game's own numbers where it gives them
"""
from __future__ import annotations

import heapq
import math
from typing import Any, Callable

Call = Callable[..., dict[str, Any]]

POLE_Q = "Power Pole Mk.1"
SPAN_M = 92.0  # the game allows 100 m a wire
POLE_UP = 7.0  # a pole's connector above its foot, roughly; the real one is read back
MW = {"Build_SmelterMk1_C": 4, "Build_ConstructorMk1_C": 4, "Build_AssemblerMk1_C": 15, "Build_FoundryMk1_C": 16,
      "Build_MinerMk1_C": 5, "Build_MinerMk2_C": 15, "Build_WaterPump_C": 20}


def machines(call: Call, x: float, y: float, r: float) -> list[dict[str, Any]]:
    """Every machine that uses power within r metres, each with its socket and whether that still has a free slot."""
    ms: dict[tuple, dict[str, Any]] = {}
    def scan(x: float, y: float, r: float, z: float) -> None:  # the mod's radius counts height too: look level by level
        got = call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=math.hypot(r, 40), limit=100).get("machines", [])
        if len(got) >= 100 and r > 20:  # the mod returns at most 100: look closer
            for dx in (-r / 2, r / 2):
                for dy in (-r / 2, r / 2):
                    scan(x + dx, y + dy, r * 0.75, z)
            return
        for m in got:
            if m["class"] in MW and m.get("powerSockets"):
                ms[(m["class"], round(m["x"], 1), round(m["y"], 1), round(m["z"], 1))] = m
    for z in range(0, 321, 80):
        scan(x, y, r, float(z))
    socks = [s for c in call("power_check", near_x=x, near_y=y, radius_m=r + 20).get("powerConsumers", []) for s in c.get("sockets", [])]
    for m in ms.values():  # nearest, not by rounded numbers: those disagreed at .x5 and a wired machine looked free
        s = m["powerSockets"][0]
        at = (s["px"], s["py"], s["pz"])
        n = min(socks, key=lambda q: math.dist((q["px"], q["py"], q["pz"]), at), default=None)
        m["free"] = n.get("free", 1) if n and math.dist((n["px"], n["py"], n["pz"]), at) < 0.3 else 1
    return [m for m in ms.values() if math.dist((m["x"], m["y"]), (x, y)) <= r]


def demand(ms: list[dict[str, Any]]) -> float:
    return sum(MW[m["class"]] * (m.get("clockPercent", 100) / 100.0) ** 1.321928 for m in ms)


def pole(call: Call, x: float, y: float, z: float | None = None) -> dict[str, float] | None:
    """A pole at x, y (on the floor at height z, or on the ground); its socket. None when the spot is taken."""
    args = {"query": POLE_Q, "x": x, "y": y, "z": z if z is not None else 0.0, "yaw": 0}
    if z is not None:
        args["at_z"] = True
    dry = call("build", dry_run=True, **args)
    bad = str(dry.get("reasons", "")).lower()
    if not dry.get("valid") or "clearance" in bad or "encroach" in bad:
        return None
    if z is not None and abs(dry["at"]["z"] - z) > 1.5:  # it would stand on another floor, or on a machine
        return None
    r = call("build", **args)
    if "built" not in r:
        return None
    at = r["at"]
    ps = call("power_check", near_x=at["x"], near_y=at["y"], radius_m=2).get("powerPoles", [])
    p = min((p for p in ps if p.get("sockets")), key=lambda p: math.dist((p["x"], p["y"], p["z"]), (at["x"], at["y"], at["z"])), default=None)
    return dict(p["sockets"][0], foot=at["z"], x=at["x"], y=at["y"]) if p else None


def wire(call: Call, a: dict[str, float], b: dict[str, float]) -> str | None:
    """None when a and b are joined, else why not."""
    r = call("wire", x1=a["px"], y1=a["py"], z1=a["pz"], x2=b["px"], y2=b["py"], z2=b["pz"], r1=0.6, r2=0.6)
    return None if r.get("sameCircuit") or r.get("alreadyConnected") else str(r.get("error") or r)[:160]


def pairs(ms: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The machines floor by floor from the bottom, two to a pole, neighbours together."""
    floors: list[list[dict[str, Any]]] = []
    for m in sorted(ms, key=lambda m: m["z"]):
        if floors and m["z"] - floors[-1][0]["z"] < 4.0:
            floors[-1].append(m)
        else:
            floors.append([m])
    out, at = [], None
    for fl in floors:
        left = list(fl)
        while left:
            a = min(left, key=lambda m: math.dist((m["x"], m["y"]), at) if at else m["x"] + m["y"])
            left.remove(a)
            b = min(left, key=lambda m: math.dist((m["x"], m["y"]), (a["x"], a["y"])), default=None)
            if b is not None and math.dist((b["x"], b["y"]), (a["x"], a["y"])) < 60:
                left.remove(b)
                out.append([a, b])
            else:
                out.append([a])
            at = (a["x"], a["y"])
    return out


def _spots(group: list[dict[str, Any]]) -> list[tuple[float, float]]:
    cx = sum(m["x"] for m in group) / len(group)
    cy = sum(m["y"] for m in group) / len(group)
    ring = [(cx + r * math.cos(a * math.pi / 8), cy + r * math.sin(a * math.pi / 8)) for r in (0, 2, 4, 6, 8, 10, 13, 16) for a in range(16 if r else 1)]
    return [s for s in ring if all(_off(s, a, b) >= 1.5 for a, b in _belts(group))]


def _belts(group: list[dict[str, Any]]) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Where the machines' belts run, straight from opening to neighbour (Dec 31: two poles stood in output belts)."""
    return [((c["cx"], c["cy"]), (p["x"], p["y"])) for m in group for c in m.get("connections", []) if (p := c.get("peer")) and p.get("class")]


def _off(s: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    """Metres from s to the line a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((s[0] - a[0]) * dx + (s[1] - a[1]) * dy) / ((dx * dx + dy * dy) or 1.0)))
    return math.dist(s, (a[0] + t * dx, a[1] + t * dy))


def wire_area(call: Call, ms: list[dict[str, Any]]) -> dict[str, Any]:
    """Poles and wires for machines with a free socket. Returns the end poles (each with a slot or more left)."""
    todo = [m for m in ms if m["free"] != 0]
    poles: list[dict[str, float]] = []
    problems: list[str] = []
    wired = 0
    for g in pairs(todo):
        p = next((p for p in (pole(call, x, y, g[0]["z"]) for x, y in _spots(g)) if p), None)
        if not p:
            problems.append(f"no room for a pole by {g[0]['class']} at ({g[0]['x']:.0f}, {g[0]['y']:.0f}, {g[0]['z']:.0f})")
            continue
        for m in g:
            e = wire(call, p, m["powerSockets"][0])
            wired += e is None
            if e:
                problems.append(f"{m['class']} at ({m['x']:.0f}, {m['y']:.0f}, {m['z']:.0f}): {e}")
        if poles:
            e = wire(call, poles[-1], p)
            if e:
                problems.append(f"pole to pole at ({p['x']:.0f}, {p['y']:.0f}, {p['foot']:.0f}): {e}")
        poles.append(p)
    return {"machines": len(todo), "wired": wired, "poles": poles, "problems": problems}


def route(floor: dict[tuple[int, int], float], step: float, a: tuple[float, float, float], b: tuple[float, float, float],
          span: float = SPAN_M) -> list[tuple[float, float, float]] | None:
    """The fewest pole spots from socket a to socket b: every wire (sockets POLE_UP above the ground) at most span
    long. floor: (i, j) -> ground height at (i * step, j * step)."""
    reach = int(span // step)
    near = [(i, j) for i in range(-reach, reach + 1) for j in range(-reach, reach + 1) if (i or j) and math.hypot(i, j) * step <= span]
    def pos(c): return (c[0] * step, c[1] * step, floor[c] + POLE_UP)
    if math.dist(a, b) <= span:
        return []
    best: dict[tuple[int, int], float] = {}
    prev: dict[tuple[int, int], tuple[int, int] | None] = {}
    q: list[tuple[float, float, tuple[int, int], tuple[int, int] | None]] = []
    ca = (round(a[0] / step), round(a[1] / step))
    for d in near + [(0, 0)]:
        c = (ca[0] + d[0], ca[1] + d[1])
        if c in floor and math.dist(a, pos(c)) <= span:
            cost = 100.0 + math.dist(a, pos(c))
            heapq.heappush(q, (cost + math.dist(pos(c), b), cost, c, None))
    while q:
        _, cost, c, p = heapq.heappop(q)
        if c in best:
            continue
        best[c], prev[c] = cost, p
        if math.dist(pos(c), b) <= span:
            out = []
            while c is not None:
                out.append((c[0] * step, c[1] * step, floor[c]))
                c = prev[c]
            return out[::-1]
        for d in near:
            n = (c[0] + d[0], c[1] + d[1])
            if n in floor and n not in best and math.dist(pos(c), pos(n)) <= span:
                k = cost + 100.0 + math.dist(pos(c), pos(n))
                heapq.heappush(q, (k + math.dist(pos(n), b), k, n, c))
    return None


def heights(call: Call, x0: float, y0: float, x1: float, y1: float, step: float = 20.0) -> dict[tuple[int, int], float]:
    """Ground heights on a grid; spots with something standing on them are left out."""
    out = {}
    block = 20
    for i0 in range(math.floor(x0 / step), math.ceil(x1 / step) + 1, block):
        for j0 in range(math.floor(y0 / step), math.ceil(y1 / step) + 1, block):
            g = call("ground_grid", x0=i0 * step, y0=j0 * step, x1=(i0 + block - 1) * step, y1=(j0 + block - 1) * step, step_m=step)
            nx = g.get("nx", 0)
            for k, (f, t) in enumerate(zip(g.get("floor", []), g.get("top", []))):
                if f is not None and t is not None and t - f < 0.5:
                    out[(i0 + k % nx, j0 + k // nx)] = f
    return out


def trunk(call: Call, a: dict[str, float], b: dict[str, float], floor: dict[tuple[int, int], float], step: float = 20.0) -> dict[str, Any]:
    """Poles and wires from socket a to socket b. A spot that takes no pole (too steep) is dropped from floor and the
    rest is planned again from the last pole that stands."""
    last, n = a, 0
    end = (b["px"], b["py"], b["pz"])
    for _ in range(120):
        way = route(floor, step, (last["px"], last["py"], last["pz"]), end)
        if way is None:
            return {"error": "no pole route: a span would be too long", "poles": n, "last": last}
        if not way:
            e = wire(call, last, b)
            return {"poles": n, "error": f"last span: {e}", "last": last} if e else {"poles": n}
        x, y, z = way[0]
        cell = (round(x / step), round(y / step))
        p = None
        for dx, dy in ((0, 0), (3, 0), (-3, 0), (0, 3), (0, -3)):
            p = pole(call, x + dx, y + dy, z)
            if p:
                break
        floor.pop(cell, None)  # taken now, or no good
        if not p:
            continue
        e = wire(call, last, p)
        if e:
            return {"error": f"to the pole at ({x:.0f}, {y:.0f}): {e}", "poles": n, "last": last}
        last, n = p, n + 1
    return {"error": "gave up", "poles": n, "last": last}
