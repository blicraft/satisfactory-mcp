"""Long belts (Steve, Dec 29: "let's work on long belts"): carry an item from the container that holds it to an
Assembler's feed box, so nobody has to refill it. No model call.

A belt can't be longer than about 56 m, so a long run is hops: each belt ends free on a conveyor pole and the next
starts from that end. Where something is in the way the hop goes a little to one side, or shorter. At a cliff a
lift hangs from a belt end (down) or stands at the foot (up). The last belt comes straight at the box's input
from in front of it. If the run can't finish, the pieces it built come down again.
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable

Call = Callable[..., dict[str, Any]]

BELT_RE = re.compile(r"^(?:please |can you |could you )?(?:belt|run a belt (?:of|for|with)?|send|feed|carry|bring)"
                     r" (?:the |some |my )?([a-z][a-z .]*?) (?:in)?to (?:the |my )?(.+?)(?: assembler| box| machine)?"
                     r"(?: please)?[.!?]?$", re.I)
HOP_M = 40.0  # the game allows about 56 m; 40 leaves room for the curve
LIFT_STEP_M = 40.0  # Dec 31: one lift tops out below a 116 m cliff (tower 2); taller climbs stack lifts of at most this
APPROACH_M = 7.0  # the last belt comes straight at the input from this far in front of it
CLIFF_STEP_M = 3.0  # ground changing more than this between samples 2 m apart is a cliff, not a slope
LIFT_QUERY = "Conveyor Lift Mk.1"
BELT_QUERY = "Conveyor Belt Mk.1"


def set_tier(mk: int) -> None:
    """Mk.1 (60/min) or Mk.2 (120/min) belts and lifts for everything built from here on (Dec 30: a Pure node's
    Mk.1 Miner gives 120 ore/min, twice what a Mk.1 belt carries)."""
    global LIFT_QUERY, BELT_QUERY
    LIFT_QUERY, BELT_QUERY = f"Conveyor Lift Mk.{mk}", f"Conveyor Belt Mk.{mk}"
    from . import tower
    tower.LIFT_Q, tower.BELT_Q = LIFT_QUERY, BELT_QUERY
MAX_HOPS = 30
FEED_M = 25.0  # a feed box stands this close to its Assembler
SOURCE_M = 1200.0


def _conns(call: Call, x: float, y: float, z: float, cls: str, r: float = 3.0) -> dict[str, Any] | None:
    ms = [m for m in call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=r, limit=10).get("machines", [])
          if cls in m["class"]]
    return min(ms, key=lambda m: math.dist((m["x"], m["y"], m["z"]), (x, y, z)), default=None)


def _conns_from(ms: list[dict[str, Any]], sp: dict[str, Any]) -> dict[str, Any] | None:
    return min((m for m in ms if m["class"] == sp["class"]), key=lambda m: math.dist((m["x"], m["y"]), (sp["x"], sp["y"])),
               default=None)


def _port(m: dict[str, Any], d: str) -> dict[str, Any] | None:
    return next((c for c in m.get("connections", []) if c["dir"] == d), None)


def _facing(m: dict[str, Any], c: dict[str, Any]) -> tuple[float, float]:
    """Which way a port points out of its machine (from the machine's centre)."""
    dx, dy = c["cx"] - m["x"], c["cy"] - m["y"]
    n = math.hypot(dx, dy) or 1.0
    return dx / n, dy / n


def _ground(call: Call, x: float, y: float, default: float) -> float:
    g = call("get_ground_z", x=x, y=y, skip_machines=True).get("groundZ_m")  # a box's lid is no cliff
    return float(g) if g is not None else default


def _cliff(call: Call, a: tuple[float, float], b: tuple[float, float], z0: float) -> tuple[float, float, float] | None:
    """The first cliff edge from a toward b: (metres from a, ground before, ground after), else None."""
    d = math.dist(a, b)
    n = max(1, int(d // 2))
    prev = None
    for k in range(n + 1):
        t = k / n
        g = _ground(call, a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, z0)
        if prev is not None and abs(g - prev[1]) > CLIFF_STEP_M:
            # how far it keeps going: the ground 8 m on, past the drop
            t2 = min(1.0, t + 8.0 / max(d, 1.0))
            g2 = _ground(call, a[0] + (b[0] - a[0]) * t2, a[1] + (b[1] - a[1]) * t2, g)
            if abs(g2 - prev[1]) > 4.0:  # a step that stays: a cliff or a raised floor, not a bump
                return prev[0], prev[1], g2
        prev = (t * d, g)
    return None


JOINT_QUERY = "Conveyor Merger"


class Run:
    """The pieces of one long belt as it goes up, so a failed try or a failed run can come down again.

    Each hop is a belt straight on from the last, its loose end on a pole: the mod sets the new belt's snapped
    start to the old belt's end so the game's own Construct joins them. If that won't go, the hop ends at a Conveyor
    Merger on the ground instead (Dec 29: pole ends first sat unjoined, and joining them afterwards crashed the game). Belts into and out of a merger join like any machine's,
    and a merger with one input passes everything on."""

    def __init__(self, call: Call) -> None:
        self.call = call
        self.pieces: list[tuple[str, dict[str, float]]] = []  # ("belt", start) / ("merger", at) / ("lift", base) / ("pole", at)
        self.log: list[str] = []

    @property
    def belts(self) -> list[dict[str, float]]:
        return [p for k, p in self.pieces if k == "belt"]

    @property
    def lifts(self) -> list[dict[str, float]]:
        return [p for k, p in self.pieces if k == "lift"]

    def _remove(self, kind: str, p: dict[str, float]) -> None:
        name = {"belt": "ConveyorBelt", "merger": "Merger", "lift": "ConveyorLift", "pole": "ConveyorPole"}[kind]
        r = {"belt": 0.6, "pole": 2.5}.get(kind, 1.5)
        # force: a full inventory refused these "refund" dismantles and left half-runs standing (Dec 30); only
        # belts, poles, mergers and lifts come down here, never a Miner (a forced Miner removal broke its node)
        got = self.call("dismantle", x=p["x"], y=p["y"], z=p["z"], radius_m=r, name=name, force=True)
        if not got.get("dismantled"):
            self.log.append(f"couldn't take the {kind} at ({p['x']:.0f}, {p['y']:.0f}) down again: {got.get('error')}")

    def back_to(self, n: int) -> None:
        """Take pieces off again until n are left."""
        while len(self.pieces) > n:
            self._remove(*self.pieces.pop())

    def undo(self) -> None:
        self.back_to(0)

    def belt(self, s: dict[str, float], to: dict[str, float], radius: float = 1.0) -> bool:
        r = self.call("build_belt", query=BELT_QUERY, from_x=s["x"], from_y=s["y"], from_z=s["z"], to_x=to["x"], to_y=to["y"],
                      to_z=to["z"], radius_m=radius)
        if "built" not in r:
            self.log.append(f"belt: {r.get('reasons') or r.get('error')}")
            return False
        self.pieces.append(("belt", dict(s)))
        if r.get("freeEnd") or not r.get("to"):  # it didn't reach the input it was aimed at
            self.back_to(len(self.pieces) - 1)
            return False
        return True

    def joint(self, s: dict[str, float], x: float, y: float, u: tuple[float, float]) -> dict[str, float] | None:
        """A merger at (x, y) facing along u, belted from s; its output, or None (and nothing left standing)."""
        n = len(self.pieces)
        if not self.spot_clear(x, y):
            return None
        z = _ground(self.call, x, y, s["z"])
        yaw = math.degrees(math.atan2(u[1], u[0])) % 360  # a merger's items flow along its +x
        r = self.call("build", query=JOINT_QUERY, x=x, y=y, z=z, yaw=yaw, snap=False)
        if "built" not in r:
            return None
        at = r.get("at") or {"x": x, "y": y, "z": z}
        self.pieces.append(("merger", {"x": at["x"], "y": at["y"], "z": at["z"]}))
        m = _conns(self.call, at["x"], at["y"], at["z"], "Merger", 3.0)
        ins = [c for c in (m or {}).get("connections", []) if c["dir"] == "in" and not c.get("connected")]
        out = next((c for c in (m or {}).get("connections", []) if c["dir"] == "out"), None)
        if not ins or not out:
            self.back_to(n)
            return None
        back = min(ins, key=lambda c: (c["cx"] - m["x"]) * u[0] + (c["cy"] - m["y"]) * u[1])  # the one facing s
        if not self.belt(s, {"x": back["cx"], "y": back["cy"], "z": back["cz"]}):
            self.back_to(n)
            return None
        return {"x": out["cx"], "y": out["cy"], "z": out["cz"]}

    def spot_clear(self, x: float, y: float) -> bool:
        """Nothing standing within 2 m (a belt, a machine): a merger put down on a belt splices itself into it."""
        g = self.call("ground_grid", x0=x - 2, y0=y - 2, x1=x + 2, y1=y + 2, step_m=1.0)
        if "error" in g:
            return True
        return all(f is not None and t is not None and t - f <= STAND_M for f, t in zip(g["floor"], g["top"]))

    def hop(self, s: dict[str, float], goal: tuple[float, float], length: float) -> dict[str, float] | None:
        """One belt from s toward goal into a merger; to one side or shorter if that spot won't take it."""
        dx, dy = goal[0] - s["x"], goal[1] - s["y"]
        d = math.hypot(dx, dy) or 1.0
        ux, uy = dx / d, dy / d
        spots = [(s["x"] + ux * ln - uy * side, s["y"] + uy * ln + ux * side)
                 for ln in sorted({min(length, d), min(length, d) * 0.75, min(length, d) * 0.5}, reverse=True)
                 for side in (0, 3, -3, 6, -6, 10, -10)]
        for x, y in spots[:7]:  # one belt straight on from the last (Steve: belts can be continuous)
            e = self.free(s, x, y)
            if e:
                return e
        for x, y in spots:
            e = self.joint(s, x, y, (ux, uy))
            if e:
                return e
        return None

    def free(self, s: dict[str, float], x: float, y: float) -> dict[str, float] | None:
        """A belt from s ending loose on a conveyor pole at (x, y); its loose end, or None. When s is itself a
        belt's loose end, the new belt must have joined it (the mod says joinedStart)."""
        if not self.spot_clear(x, y):
            return None
        z = _ground(self.call, x, y, s["z"])  # the game stands the loose end's pole on the ground whatever z says
        r = self.call("build_belt", query=BELT_QUERY, from_x=s["x"], from_y=s["y"], from_z=s["z"], to_x=x, to_y=y, to_z=z, radius_m=1.0)
        if "built" not in r:
            self.log.append(f"belt: {r.get('reasons') or r.get('error')}")
            return None
        self.pieces.append(("pole", {"x": x, "y": y, "z": z}))  # the game stood the loose end on a pole
        self.pieces.append(("belt", dict(s)))
        if not r.get("freeEnd") or r.get("joinedStart") is False:
            self.log.append("belt didn't join on" if r.get("joinedStart") is False else "belt has no loose end")
            self.back_to(len(self.pieces) - 2)
            return None
        return dict(r["freeEnd"])

    def cliff_lift(self, s: dict[str, float], u: tuple[float, float], edge: tuple[float, float], before: float,
                   after: float) -> dict[str, float] | None:
        """A merger at the cliff edge and a lift on its output: down from the ledge, or up from the foot. The game
        puts a lift a couple of metres on from the port, so each try checks the ground where the lift would really
        stand (past the edge going down, still below it going up) and goes on to the next spot if not."""
        down = after < before
        for side in (0.0, 2.5, -2.5, 5.0, -5.0, 8.0, -8.0, 12.0, -12.0, 16.0, -16.0):  # along the edge
            for back in ((2.0, 1.0, 3.0, 0.0, 4.0) if down else (3.0, 4.0, 5.0, 2.0, 6.5)):
                x, y = edge[0] - u[0] * back - u[1] * side, edge[1] - u[1] * back + u[0] * side
                if math.dist((x, y), (s["x"], s["y"])) < 3.0 or math.dist((x, y), (s["x"], s["y"])) > HOP_M + 8:
                    continue
                n = len(self.pieces)
                e = self.joint(s, x, y, u)
                if not e:
                    continue
                top = after + 1.0 if down else after + 1.5
                first = e["z"] + max(-LIFT_STEP_M, min(LIFT_STEP_M, top - e["z"]))  # where the first lift of a stack ends
                dry = self.call("build", query=LIFT_QUERY, x=e["x"], y=e["y"], z=e["z"], top_z=first, dry_run=True)
                g = _ground(self.call, dry["at"]["x"], dry["at"]["y"], before) if dry.get("valid") else None
                if g is None or (down and g > before - 0.6 * (before - after)) or (not down and g > before + 2.0):
                    self.back_to(n)
                    continue
                if down:
                    top = max(top, g + 1.0)
                lifted = self.lift(e, top)
                if lifted:
                    return lifted
                self.back_to(n)
        self.log.append("no spot for a lift at the cliff")
        return None

    def finish(self, s: dict[str, float], dst: dict[str, float]) -> bool:
        return self.belt(s, dst)

    def lift(self, end: dict[str, float], to_z: float) -> dict[str, float] | None:
        """A lift on a free port, its other end at to_z (down from a ledge, up from a cliff's foot). Taller than
        LIFT_STEP_M: lifts stacked one on the last one's free end (Dec 31, the 116 m cliff by tower 2)."""
        n = len(self.pieces)
        while abs(to_z - end["z"]) > LIFT_STEP_M + 0.5:
            step = end["z"] + (LIFT_STEP_M if to_z > end["z"] else -LIFT_STEP_M)
            nxt = self._lift1(end, step)
            if not nxt:
                self.back_to(n)
                return None
            end = nxt
        got = self._lift1(end, to_z)
        if not got:
            self.back_to(n)
        return got

    def _lift1(self, end: dict[str, float], to_z: float) -> dict[str, float] | None:
        dry = self.call("build", query=LIFT_QUERY, x=end["x"], y=end["y"], z=end["z"], top_z=to_z, dry_run=True)
        if not dry.get("valid"):
            self.log.append(f"lift: {dry.get('reasons') or dry.get('error')}")
            return None
        at = dry["at"]
        if to_z < end["z"]:  # its foot must stand clear of the ground where the game puts it
            to_z = max(to_z, _ground(self.call, at["x"], at["y"], to_z) + 1.0)
        r = self.call("build", query=LIFT_QUERY, x=end["x"], y=end["y"], z=end["z"], top_z=to_z)
        if "built" not in r:
            self.log.append(f"lift: {r.get('reasons') or r.get('error')}")
            return None
        base, h = float(r.get("liftBaseZ", end["z"])), float(r.get("liftHeight", 0))
        self.pieces.append(("lift", {"x": r["at"]["x"], "y": r["at"]["y"], "z": base}))
        other = base - h if to_z < base else base + h
        return {"x": r["at"]["x"], "y": r["at"]["y"], "z": other}


def run(call: Call, src: dict[str, float], dst: dict[str, float], dst_facing: tuple[float, float],
        src_facing: tuple[float, float] = (0.0, 0.0)) -> dict[str, Any]:
    """Belt from the free output src to the free input dst (the facings: the way each port points out of its box).
    Plans the route on a height map, then builds it hop by hop. Returns {"report", "hops", "lifts"} or {"error"}."""
    fx, fy = dst_facing
    # Where the last belt may start: in front of the input first, then off to its sides (Steve's screw box had a
    # side constructor's belt running right across its front).
    starts = [(APPROACH_M, 0), (6, 5), (6, -5), (4, 7), (4, -7), (9, 4), (9, -4), (11, 0), (8, 8), (8, -8)]
    starts = [(dst["x"] + fx * f - fy * side, dst["y"] + fy * f + fx * side) for f, side in starts]
    first = (src["x"] + src_facing[0] * 3.0, src["y"] + src_facing[1] * 3.0)
    try:
        grid = Grid(call, (src["x"], src["y"]), (dst["x"], dst["y"]))
    except RuntimeError as e:
        return {"error": f"I couldn't map the ground between them: {e}"}
    grid.free_at(*first)
    cells = grid.path(first, [p for p in starts if grid.ok(*grid.idx(*p))])
    if not cells:
        grid.blocked = list(grid.coarse)
        grid.free_at(*first)
        cells = grid.path(first, [p for p in starts if grid.ok(*grid.idx(*p))])
    if not cells:
        return {"error": "I can't find a way for a belt between them (cliffs too steep for a lift, or machines and "
                         "walls all round)"}
    steps = plan(grid, cells)
    R = Run(call)
    s = dict(src)
    try:
        for kind, what in steps:
            if kind == "hop":
                for _ in range(3):  # a hop that came up short goes on toward the same spot
                    if math.dist((s["x"], s["y"]), what) < 3.0:
                        break
                    e = R.hop(s, what, math.dist((s["x"], s["y"]), what))
                    if not e:
                        raise _Stuck("blocked on the way")
                    s = e
            else:
                a, b, za, zb = what
                d = math.dist(a, b) or 1.0
                u = ((b[0] - a[0]) / d, (b[1] - a[1]) / d)
                edge = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                e = R.cliff_lift(s, u, edge, za, zb)
                if not e:
                    raise _Stuck("no spot for a lift at the cliff")
                s = e
        if not R.finish(s, dst):
            ok = False
            for sp in starts:  # a merger in front of the input (or to its side), then straight in
                if math.dist((s["x"], s["y"]), sp) > HOP_M + 5:
                    continue
                n = len(R.pieces)
                tx, ty = dst["x"] - sp[0], dst["y"] - sp[1]
                tn = math.hypot(tx, ty) or 1.0
                e = R.joint(s, sp[0], sp[1], (tx / tn, ty / tn))
                if e and R.finish(e, dst):
                    ok = True
                    break
                R.back_to(n)
            if not ok:
                raise _Stuck("no way for the last belt into the box")
    except _Stuck as e:
        R.log.append(str(e))
        where = f" (stuck at ({s['x']:.0f}, {s['y']:.0f}))"
        R.undo()
        return {"error": "I couldn't belt it all the way" + where + ": " + "; ".join(R.log[-2:])}
    except Exception:
        R.undo()  # never leave half a run standing
        raise
    return {"report": f"belted it over {len(R.belts)} belts and {len(R.lifts)} lifts", "hops": len(R.belts),
            "lifts": len(R.lifts)}


class _Stuck(Exception):
    pass


# ---- the route, planned on a height map first (the greedy hops ran along a plateau edge into dead ends) ----

STEP_M = 2.0  # 4 m missed belts: a merger then spliced itself into the Rotor's screw belt (Dec 29)
PLAN_HOP_M = 36.0
BELT_SLOPE = 0.5  # rise per metre a hop may take (the game refuses belts much steeper: "too steep")
LIFT_MIN_M = 2.0  # a step bigger than this between neighbouring cells is a cliff: a lift there (4 m left a
# 2-4 m shore step by the Space Elevator with no way across: too steep for a belt, too low for a lift)
LIFT_COST_M = 40.0
FINE_M = 1.0  # sample spacing that can't miss a belt
STAND_M = 0.7  # top this far above the floor: something stands there


class Grid:
    def __init__(self, call: Call, a: tuple[float, float], b: tuple[float, float], margin: float = 40.0) -> None:
        x0, x1 = min(a[0], b[0]) - margin, max(a[0], b[0]) + margin
        y0, y1 = min(a[1], b[1]) - margin, max(a[1], b[1]) + margin
        step = STEP_M
        while ((x1 - x0) / step + 1) * ((y1 - y0) / step + 1) > 40000:
            step += 1.0
        g = call("ground_grid", x0=x0, y0=y0, x1=x1, y1=y1, step_m=step)
        if "error" in g:
            raise RuntimeError(g["error"])
        self.x0, self.y0, self.step, self.nx, self.ny = g["x0"], g["y0"], g["step"], g["nx"], g["ny"]
        self.floor = g["floor"]
        self.blocked = [f is None or t is None or t - f > STAND_M for f, t in zip(g["floor"], g["top"])]
        self.coarse = list(self.blocked)  # what the wide samples alone saw (a fallback when the fine look closes every way)
        self._fine(call, x0, y0, x1, y1)
        # walls are floor-height pieces too (lightweight): mark the cells along each one
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        r = math.dist((x0, y0), (x1, y1)) / 2
        for w in call("lightweight_list", x=cx, y=cy, radius_m=r).get("items", []):
            if "Wall" not in w.get("cls", ""):
                continue
            yaw = math.radians(float(w.get("yaw", 0)))
            along = (-math.sin(yaw), math.cos(yaw))  # a Basic Wall at yaw 0 runs north-south
            for t in range(-5, 6):
                self.block_at(w["x"] + along[0] * t, w["y"] + along[1] * t)

    def _fine(self, call: Call, x0: float, y0: float, x1: float, y1: float) -> None:
        """Mark belts already on the ground: about 1 m wide, they fall between samples 2-3 m apart (Dec 30: the plate
        tower's belt was planned straight through the rod tower's and got stuck there). Strips of 1 m samples."""
        if self.step <= FINE_M:
            return
        rows = max(1, int(30000 / ((x1 - x0) / FINE_M + 1)))
        y = y0
        while y <= y1:
            g = call("ground_grid", x0=x0, y0=y, x1=x1, y1=min(y1, y + (rows - 1) * FINE_M), step_m=FINE_M)
            if "error" in g or not g.get("ny"):
                return
            for k, (f, t) in enumerate(zip(g["floor"], g["top"])):
                if f is not None and t is not None and t - f > STAND_M:
                    self.block_at(g["x0"] + (k % g["nx"]) * g["step"], g["y0"] + (k // g["nx"]) * g["step"])
            y += rows * FINE_M

    def idx(self, x: float, y: float) -> tuple[int, int]:
        return round((x - self.x0) / self.step), round((y - self.y0) / self.step)

    def xy(self, i: int, j: int) -> tuple[float, float]:
        return self.x0 + i * self.step, self.y0 + j * self.step

    def ok(self, i: int, j: int) -> bool:
        return 0 <= i < self.nx and 0 <= j < self.ny and not self.blocked[j * self.nx + i]

    def z(self, i: int, j: int) -> float:
        return self.floor[j * self.nx + i]

    def block_at(self, x: float, y: float) -> None:
        i, j = self.idx(x, y)
        if 0 <= i < self.nx and 0 <= j < self.ny:
            self.blocked[j * self.nx + i] = True

    def free_at(self, x: float, y: float) -> None:
        i, j = self.idx(x, y)
        if 0 <= i < self.nx and 0 <= j < self.ny and self.floor[j * self.nx + i] is not None:
            self.blocked[j * self.nx + i] = False

    def path(self, start: tuple[float, float], goals: list[tuple[float, float]]) -> list[tuple[int, int, bool]] | None:
        """Cells from start to the nearest goal; each (i, j, reached by a lift)."""
        import heapq
        si, sj = self.idx(*start)
        gs = {self.idx(*g) for g in goals}
        gs = {g for g in gs if self.ok(*g)}
        if not gs or not self.ok(si, sj):
            return None
        gx = [self.xy(*g) for g in gs]
        h = lambda i, j: min(math.dist(self.xy(i, j), g) for g in gx)
        best = {(si, sj): 0.0}
        came: dict[tuple[int, int], tuple[tuple[int, int], bool]] = {}
        q = [(h(si, sj), 0.0, si, sj)]
        while q:
            _, c, i, j = heapq.heappop(q)
            if (i, j) in gs:
                out = [(i, j, False)]
                while (i, j) in came:
                    (pi, pj), lifted = came[(i, j)]
                    out[-1] = (out[-1][0], out[-1][1], lifted)
                    out.append((pi, pj, False))
                    i, j = pi, pj
                return out[::-1]
            if c > best.get((i, j), 1e18):
                continue
            for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                ni, nj = i + di, j + dj
                if not self.ok(ni, nj):
                    continue
                d = self.step * (1.4142 if di and dj else 1.0)
                dz = abs(self.z(ni, nj) - self.z(i, j))
                lifted = False
                if dz <= BELT_SLOPE * d:
                    cost = d
                elif dz >= LIFT_MIN_M and not (di and dj):
                    cost, lifted = d + LIFT_COST_M, True
                else:
                    continue
                nc = c + cost
                if nc < best.get((ni, nj), 1e18):
                    best[(ni, nj)] = nc
                    came[(ni, nj)] = ((i, j), lifted)
                    heapq.heappush(q, (nc + h(ni, nj), nc, ni, nj))
        return None

    def clear(self, a: tuple[float, float], b: tuple[float, float]) -> bool:
        """A straight hop from a to b crosses no blocked cell and climbs gently enough."""
        d = math.dist(a, b)
        n = max(1, int(d / (self.step / 2)))
        za = zb = None
        for k in range(n + 1):
            x, y = a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n
            i, j = self.idx(x, y)
            if not self.ok(i, j):
                return False
            zb = self.z(i, j)
            za = zb if za is None else za
        return abs(zb - za) <= BELT_SLOPE * max(d, 1.0)


def plan(grid: Grid, cells: list[tuple[int, int, bool]]) -> list[tuple[str, Any]]:
    """Cells -> [("hop", (x, y)), ("lift", (from_xy, to_xy, z_before, z_after)), ...]."""
    out: list[tuple[str, Any]] = []
    k = 0
    cur = grid.xy(*cells[0][:2])
    while k < len(cells) - 1:
        # the next lift on the path, if any
        nl = next((m for m in range(k + 1, len(cells)) if cells[m][2]), None)
        stop = (nl - 1) if nl is not None else len(cells) - 1
        if nl is not None:  # stop short of the edge: the merger and the lift need the last few metres
            edge = grid.xy(*cells[nl - 1][:2])
            while stop > k and math.dist(grid.xy(*cells[stop][:2]), edge) < 8.0:
                stop -= 1
        while k < stop:
            far = k + 1
            for m in range(stop, k, -1):
                p = grid.xy(*cells[m][:2])
                if math.dist(cur, p) <= PLAN_HOP_M and grid.clear(cur, p):
                    far = m
                    break
            cur = grid.xy(*cells[far][:2])
            out.append(("hop", cur))
            k = far
        if nl is not None:
            a, b = cells[nl - 1], cells[nl]
            out.append(("lift", (grid.xy(*a[:2]), grid.xy(*b[:2]), grid.z(*a[:2]), grid.z(*b[:2]))))
            cur = grid.xy(*b[:2])
            k = nl
    return out


# ---- what to belt from where: "belt screws to the reinforced plate assembler" ----

def feed_box(call: Call, product: str, item: str, near: dict[str, float]) -> dict[str, Any] | None:
    """The container feeding an Assembler making product that carries (or is meant for) item; its input free."""
    # get_machine_status returns at most 100 machines: find the Assemblers first, then look around each one
    spots = [b for b in call("find_buildables", near_x=near["x"], near_y=near["y"], radius_m=SOURCE_M,
                             limit=500).get("items", []) if "Assembler" in b.get("class", "")]
    asm, ms = [], []
    for sp in spots:
        around = call("get_machine_status", near_x=sp["x"], near_y=sp["y"], near_z=sp["z"], radius_m=FEED_M,
                      limit=40).get("machines", [])
        a = _conns_from(around, sp)
        if a and any(product.lower() == str(r.get("item", "")).lower() for r in a.get("recipeProducts") or []):
            asm.append(a)
            ms += around
    best = None
    for a in asm:
        for m in ms:
            if "StorageContainer" not in m["class"] or math.dist((m["x"], m["y"]), (a["x"], a["y"])) > FEED_M:
                continue
            i, o = _port(m, "in"), _port(m, "out")
            if not i or not o or i.get("connected") or not o.get("connected"):
                continue
            stored = m.get("storedItems") or {}
            if stored and item not in stored:
                continue
            d = math.dist((m["x"], m["y"]), (near["x"], near["y"]))
            if best is None or d < best[0]:
                best = (d, m)
    return best[1] if best else None


def source_box(call: Call, item: str, dst: dict[str, Any]) -> dict[str, Any] | None:
    """The nearest container holding item with its output free, a line's end box first (its input fed)."""
    st = call("list_storages", near_x=dst["x"], near_y=dst["y"], near_z=dst["z"], radius_m=SOURCE_M, limit=200)
    cands = []
    for b in st.get("storages", []):
        if "StorageContainer" not in b.get("class", "StorageContainer"):
            continue
        n = sum(int(it["count"]) for it in b.get("items", []) if it["item"] == item)
        if n and math.dist((b["x"], b["y"]), (dst["x"], dst["y"])) > 1:
            cands.append((math.dist((b["x"], b["y"]), (dst["x"], dst["y"])), b))
    picked = None
    for _, b in sorted(cands, key=lambda c: c[0])[:12]:
        m = _conns(call, b["x"], b["y"], b["z"], "StorageContainer", 2.0)
        if not m:
            continue
        i, o = _port(m, "in"), _port(m, "out")
        if not o or o.get("connected"):
            continue
        if i and i.get("connected"):
            return m  # fed by a line: it keeps coming
        picked = picked or m
    return picked


TAP_M = 600.0  # a box this much nearer than any free one gets a splitter on its output belt instead


def tap_box(call: Call, item: str, dst: dict[str, Any]) -> dict[str, Any] | None:
    """The nearest container holding item whose output already feeds something (Dec 29: the Rotor line's rod box,
    290 m from the frame Assembler, where the only free rods were 1 km off)."""
    st = call("list_storages", near_x=dst["x"], near_y=dst["y"], near_z=dst["z"], radius_m=SOURCE_M, limit=200)
    cands = sorted(((math.dist((b["x"], b["y"]), (dst["x"], dst["y"])), b) for b in st.get("storages", [])
                    if sum(int(it["count"]) for it in b.get("items", []) if it["item"] == item) >= 200
                    and math.dist((b["x"], b["y"]), (dst["x"], dst["y"])) > 1), key=lambda c: c[0])
    for _, b in cands[:8]:
        m = _conns(call, b["x"], b["y"], b["z"], "StorageContainer", 2.0)
        o = _port(m, "out") if m else None
        if o and o.get("connected"):
            return m
    return None


def tap(call: Call, box: dict[str, Any], toward: dict[str, float]) -> tuple[dict[str, float], tuple[float, float]] | None:
    """A splitter on the belt out of box; its free side output nearest toward, and the way it faces."""
    o = _port(box, "out")
    fx, fy = _facing(box, o)
    x, y = o["cx"] + fx * 2.5, o["cy"] + fy * 2.5
    r = call("build", query="Conveyor Splitter", x=x, y=y, z=o["cz"], yaw=math.degrees(math.atan2(fy, fx)) % 360)
    if "built" not in r:
        return None
    sp = _conns(call, r["at"]["x"], r["at"]["y"], r["at"]["z"], "Splitter", 3.0)
    if not sp:
        return None
    i = _port(sp, "in")
    if i and not i.get("connected"):
        # The belt from the box was left ending loose at the splitter (Dec 29): a fresh one from the box joins.
        call("dismantle", x=o["cx"], y=o["cy"], z=o["cz"], radius_m=0.4, name="ConveyorBelt")
        call("build_belt", query=BELT_QUERY, from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"],
             radius_m=0.6)
        sp = _conns(call, r["at"]["x"], r["at"]["y"], r["at"]["z"], "Splitter", 3.0) or sp
    # a side output only: the front one carries on to what the box fed before
    outs = [c for c in sp.get("connections", []) if c["dir"] == "out" and not c.get("connected")
            and abs((c["cx"] - sp["x"]) * fx + (c["cy"] - sp["y"]) * fy) < 0.5]
    if not outs:
        return None
    c = min(outs, key=lambda c: math.dist((c["cx"], c["cy"]), (toward["x"], toward["y"])))
    return {"x": c["cx"], "y": c["cy"], "z": c["cz"]}, _facing(sp, c)


def parse_order(text: str) -> tuple[str, str] | None:
    """'belt screws to the reinforced plate assembler' -> ('Screws', 'Reinforced Iron Plate'), else None."""
    from .assembly import ASSEMBLER, product_for
    from .storage import match_item
    m = BELT_RE.match(text.strip())
    if not m:
        return None
    product = product_for("build " + m.group(2).strip())
    if not product:
        return None
    item = match_item(m.group(1), ASSEMBLER[product][0])  # one of that Assembler's own ingredients
    return (item, product) if item else None


def belt_item(call: Call, item: str, product: str) -> dict[str, Any]:
    me = call("get_player_state").get("positionMeters") or {"x": 0.0, "y": 0.0, "z": 0.0}
    box = feed_box(call, product, item, me)
    if not box:
        return {"error": f"I can't find a {item} box with a free input next to a {product} Assembler"}
    src = source_box(call, item, box)
    i = _port(box, "in")
    dst = {"x": i["cx"], "y": i["cy"], "z": i["cz"]}
    near = tap_box(call, item, box)
    far = src is None or math.dist((src["x"], src["y"]), (box["x"], box["y"])) > TAP_M
    if near and (far and math.dist((near["x"], near["y"]), (box["x"], box["y"])) < TAP_M):
        t = tap(call, near, dst)
        if not t:
            return {"error": f"I couldn't put a splitter on the belt out of the {item} box at ({near['x']:.0f}, {near['y']:.0f})"}
        start, facing = t
        src = near
    elif src:
        o = _port(src, "out")
        start, facing = {"x": o["cx"], "y": o["cy"], "z": o["cz"]}, _facing(src, o)
    else:
        return {"error": f"no container with {item} within {SOURCE_M:.0f} m of that Assembler"}
    r = run(call, start, dst, _facing(box, i), facing)
    if "error" in r:
        return r
    d = math.dist((src["x"], src["y"]), (box["x"], box["y"]))
    r["report"] = (f"{item} now run on a belt from the box at ({src['x']:.0f}, {src['y']:.0f}) to the {product} "
                   f"Assembler's box, {d:.0f} m: {r['report']}. A Mk.1 belt carries up to 60 a minute.")
    return r
