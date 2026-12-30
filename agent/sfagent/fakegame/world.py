"""A small pretend Satisfactory world that answers tool calls the way the mod does.

It exists so the agent loop can be built and tested without the game. Tool
names, input schemas and result JSON shapes follow the mod's McpTools.cpp.
The simulation is deliberately simple: steady-state rates, no item buffers,
straight-line belts. Recipe rates are the standard early-game ones; build
costs are approximate. It is a test double, not a game model.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..gamedata import BELT_RATE, PURITY_RATE, RECIPES

TOOLS_FILE = Path(__file__).with_name("mod_tools.json")
COMPANION_FILE = Path(__file__).with_name("companion_tools.json")

# Tools the pretend game implements. Everything else in mod_tools.json returns an error.
IMPLEMENTED = {
    "get_game_info", "get_player_state", "list_buildables", "get_buildables_summary",
    "find_buildables", "get_player_inventory", "list_storages", "set_recipe", "get_ground_z",
    "get_resource_nodes", "list_recipes", "teleport_player", "give_item", "build",
    "build_many", "build_belt", "wire", "wire_chain", "get_machine_status", "power_check", "dismantle",
    # companion API (proposed for the mod, see docs/COMPANIONS.md)
    "spawn_bot", "list_bots", "bot_state", "bot_move", "bot_set_task", "claim_area", "release_area",
    "list_claims", "get_chat_messages", "send_chat_message",
    "start_recording", "stop_recording", "get_recording",
    "lightweight_list", "lightweight_remove",
    # fair play (the mod's default): what the player can do, and in-game notices
    "get_progress", "notify_player", "todo", "save_game", "load_game", "hands", "portable_miner", "stash",
}
# Tools the mod turns off in fair play.
CHEAT_TOOLS = {"give_item", "spawn_buildable", "teleport_player", "set_phase", "move_buildable", "construct_test"}
# A power line costs Cable per started 25 m in fair play (the mod's approximation).
LINE_COST = {"Cable": 1}
LINE_UNIT_M = 25.0
FOUNDATION_CLS = "Build_Foundation_8x2_01_C"
FOUNDATION_PRODUCT = "Foundation 8m x 2m"
FOUNDATION_COST = {"Concrete": 5}  # approximate
FOUNDATION_HEIGHT_M = 2.0


def terrain_z(x: float, y: float) -> float:
    """Pretend terrain: rolling ground near z=10, a hill to the north-east and a lake to the west."""
    if (x + 350) ** 2 + (y - 50) ** 2 < 80 ** 2:
        return -15.0  # lake bed
    hill = 14.0 * math.exp(-((x - 200) ** 2 + (y - 250) ** 2) / (2 * 60 ** 2))
    return round(10.0 + 3.0 * math.sin(x / 70.0) + 2.5 * math.cos(y / 55.0) + hill, 2)
BOT_REACH_M = 30.0
BOT_SPEED_MPS = 8.0
MAX_CLAIM_M = 80.0

WIRE_MAX_M = 100.0
# Wire slots per power connector in fair play: a Power Pole Mk.1 takes 4; machines and generators are
# pretended to take 1 here (the real game reports its own numbers in power_check).
SLOTS = {"Build_PowerPoleMk1_C": 4}
DEFAULT_SLOTS = 1
CLEARANCE_M = 4.0
MINER_NODE_RADIUS_M = 3.0


@dataclass
class Kind:
    cls: str
    product: str  # build recipe display name
    cost: dict[str, int]
    power_mw: float = 0.0
    inputs: int = 0
    outputs: int = 0
    socket: bool = False
    generator_mw: float = 0.0
    storage: bool = False


KINDS: list[Kind] = [
    Kind("Build_MinerMk1_C", "Miner Mk.1", {"Portable Miner": 1, "Iron Plate": 10, "Concrete": 10}, 5, 0, 1, True),
    Kind("Build_SmelterMk1_C", "Smelter", {"Iron Rod": 5, "Wire": 8}, 4, 1, 1, True),
    Kind("Build_ConstructorMk1_C", "Constructor", {"Reinforced Iron Plate": 2, "Cable": 8}, 4, 1, 1, True),
    Kind("Build_StorageContainerMk1_C", "Storage Container", {"Iron Plate": 10, "Iron Rod": 10}, 0, 1, 1, storage=True),
    Kind("Build_PowerPoleMk1_C", "Power Pole Mk.1", {"Wire": 3, "Iron Rod": 1, "Concrete": 1}, socket=True),
    Kind("Build_GeneratorCoal_C", "Coal Generator", {"Reinforced Iron Plate": 20, "Rotor": 10, "Cable": 30}, socket=True, generator_mw=75),
    Kind("Build_ConveyorAttachmentSplitter_C", "Conveyor Splitter", {"Iron Plate": 2, "Cable": 2}, 0, 1, 3),
    Kind("Build_ConveyorAttachmentMerger_C", "Conveyor Merger", {"Iron Plate": 2, "Iron Rod": 2}, 0, 3, 1),
]
PASS_THROUGH = {"Build_ConveyorAttachmentSplitter_C", "Build_ConveyorAttachmentMerger_C"}
BELT_KIND = Kind("Build_ConveyorBeltMk1_C", "Conveyor Belt Mk.1", {"Iron Plate": 1})


def _match_kind(query: str) -> Kind | None:
    q = query.strip().lower().replace("mk1", "mk.1")
    for k in KINDS + [BELT_KIND]:
        if q in (k.product.lower(), k.cls.lower()) or q in k.product.lower() or q in k.cls.lower():
            return k
    return None


def _dist(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.dist(a, b)


@dataclass
class Bot:
    name: str
    pos: tuple[float, float, float]
    target: tuple[float, float, float] | None = None
    task: str = "idle"
    inventory: dict[str, int] = field(default_factory=dict)


@dataclass
class Claim:
    id: int
    bot: str
    x: float
    y: float
    radius: float
    purpose: str = ""


def _load_tools() -> list[dict[str, Any]]:
    tools = json.loads(TOOLS_FILE.read_text(encoding="utf-8"))
    comp = json.loads(COMPANION_FILE.read_text(encoding="utf-8"))
    for t in tools:
        if t["name"] in comp["tools_taking_bot"]:
            schema = json.loads(json.dumps(t["inputSchema"]))
            schema.setdefault("properties", {})["bot"] = comp["bot_param"]
            t["inputSchema"] = schema
    have = {t["name"] for t in tools}  # proposals the real mod now has (chat) come from mod_tools.json
    return tools + [t for t in comp["tools"] if t["name"] not in have]


@dataclass
class Connector:
    owner: "Thing"
    direction: str  # "in" | "out"
    pos: tuple[float, float, float]
    belt: "Thing | None" = None


@dataclass
class Thing:
    id: int
    kind: Kind
    pos: tuple[float, float, float]
    yaw: float = 0.0
    recipe: str | None = None
    node: dict[str, Any] | None = None
    conns: list[Connector] = field(default_factory=list)
    socket: tuple[float, float, float] | None = None
    # belt only
    src: Connector | None = None
    dst: Connector | None = None
    stored: dict[str, float] = field(default_factory=dict)


class FakeWorld:
    """State plus one method per mod tool. `call(name, args)` returns (is_error, json_text)."""

    def __init__(self, clock: Callable[[], float] | None = None, speed: float = 1.0) -> None:
        self._t0 = time.monotonic()
        self._clock = clock or (lambda: (time.monotonic() - self._t0) * speed)
        self._last_sim = 0.0
        self.extra_seconds = 0.0
        self.tools = _load_tools()
        self.bots: dict[str, Bot] = {}
        self.claims: list[Claim] = []
        self._next_claim = 1
        self.chat: list[dict[str, Any]] = []
        self.foundations: list[dict[str, Any]] = []  # lightweight buildables, like the real game
        self.events: list[dict[str, Any]] = []  # every build, belt, wire, recipe and dismantle, for recordings
        self.recordings: dict[int, dict[str, Any]] = {}
        self.player = (0.0, 0.0, 10.0)
        # Fair play mirrors the mod: locked items, costs from the inventory, no cheat tools.
        # Off by default here so older scenarios keep their generous setup.
        self.fair_play = False
        self.locked: dict[str, str] = {}  # product -> what unlocks it
        self.notices: list[dict[str, Any]] = []  # pop-ups shown by notify_player
        self.todo: dict[str, int] = {}  # the in-game To Do list: building -> amount
        self.inventory: dict[str, int] = {
            "Portable Miner": 4, "Iron Plate": 200, "Iron Rod": 100, "Wire": 200, "Concrete": 100,
            "Reinforced Iron Plate": 20, "Cable": 100, "Rotor": 10,
        }
        self.nodes: list[dict[str, Any]] = [
            {"resource": "Iron Ore", "purity": "Normal", "x": 120.0, "y": 40.0, "z": 10.0, "occupied": False},
            {"resource": "Iron Ore", "purity": "Pure", "x": 300.0, "y": -150.0, "z": 12.0, "occupied": False},
            {"resource": "Copper Ore", "purity": "Normal", "x": -90.0, "y": 160.0, "z": 9.0, "occupied": False},
            {"resource": "Limestone", "purity": "Impure", "x": -200.0, "y": -60.0, "z": 11.0, "occupied": False},
        ]
        self.things: list[Thing] = []
        self._next_id = 1
        # A fueled coal generator already stands near spawn, so power is available.
        gen = self._place(KINDS[5], (20.0, -20.0, 10.0))
        self.generator_fueled = {gen.id}
        self.circuits: dict[int, int] = {}  # socket-owner id -> circuit root id
        self.links: dict[int, int] = {}  # socket-owner id -> wires attached
        self.rates: dict[int, dict[str, float]] = {}
        # Advanced Game Settings "No Power": machines run without a power network.
        self.no_power = False
        # Early game help: hand jobs (one at a time) and portable miners; mining within 300 m of the player, benches within 100 m.
        self.has_bench = True
        self.hand: dict[str, Any] | None = None
        self.portables: list[dict[str, Any]] = []

    # ---------- plumbing ----------

    def now(self) -> float:
        return self._clock() + self.extra_seconds

    def advance(self, seconds: float) -> None:
        """Move game time forward (tests and the agent's wait tool in pretend mode)."""
        self.extra_seconds += seconds
        self._simulate()

    def tools_list(self) -> list[dict[str, Any]]:
        return self.tools

    def call(self, name: str, args: dict[str, Any] | None) -> tuple[bool, str]:
        args = args or {}
        self._simulate()
        if name not in {t["name"] for t in self.tools}:
            return True, json.dumps({"error": f"unknown tool: {name}"})
        if self.fair_play and name in CHEAT_TOOLS:
            return True, json.dumps({"error": f"{name} is off in fair play (mcp.ini fair_play=false turns fair play off)"})
        if name not in IMPLEMENTED:
            return True, json.dumps({"error": f"pretend game does not implement {name}"})
        try:
            result = getattr(self, "t_" + name)(args)
        except (KeyError, TypeError, ValueError) as e:
            return True, json.dumps({"error": f"bad arguments: {e}"})
        self._simulate()
        is_error = isinstance(result, dict) and "error" in result and name not in ("build_many",)
        return is_error, json.dumps(result)

    def _place(self, kind: Kind, pos: tuple[float, float, float], yaw: float = 0.0) -> Thing:
        t = Thing(self._next_id, kind, pos, yaw)
        self._next_id += 1
        x, y, z = pos
        # Like the real game at yaw 0: inputs on the -y side, outputs on the +y side (items flow north);
        # a yaw turns them the way the game does (local +y points to (-sin, cos)).
        # Splitters and mergers face 90 degrees off machines, as in the real game (their items flow +x at yaw 0).
        native = -90.0 if "ConveyorAttachment" in kind.cls else 0.0
        c, s_ = math.cos(math.radians(yaw + native)), math.sin(math.radians(yaw + native))
        turn = lambda dx, dy: (x + dx * c - dy * s_, y + dx * s_ + dy * c, z + 1.0)
        for i in range(kind.inputs):
            t.conns.append(Connector(t, "in", turn(2.0 * i, -4.0)))
        for i in range(kind.outputs):
            t.conns.append(Connector(t, "out", turn(2.0 * i, 4.0)))
        if kind.socket:
            t.socket = (x + 2.0, y, z + 2.0)
        self.things.append(t)
        return t

    def _machines(self) -> list[Thing]:
        return [t for t in self.things if t.kind is not BELT_KIND]

    def _pos(self, a: dict[str, Any], px: str = "x", py: str = "y", pz: str = "z") -> tuple[float, float, float]:
        return float(a[px]), float(a[py]), float(a.get(pz, self.player[2]))

    # ---------- bots ----------

    def _bot(self, a: dict[str, Any]) -> Bot | None:
        name = a.get("bot")
        if not name:
            return None
        if name not in self.bots:
            raise ValueError(f"no bot named {name!r}; spawn_bot first")
        return self.bots[name]

    def _inv(self, bot: Bot | None) -> dict[str, int]:
        # Fair play: bots build from the player's inventory, like the real mod (no bot inventories there yet).
        return bot.inventory if bot and not self.fair_play else self.inventory

    def _rules(self, bot: Bot | None, pos) -> list[str]:
        """Reach and claim rules for a bot acting at pos. The human player is never blocked by claims."""
        if bot is None:
            return []
        reasons = []
        if math.dist(bot.pos[:2], pos[:2]) > BOT_REACH_M:
            reasons.append(f"{bot.name} is {math.dist(bot.pos[:2], pos[:2]):.0f} m away; walk within {BOT_REACH_M:.0f} m first")
        for c in self.claims:
            if c.bot != bot.name and math.dist((c.x, c.y), pos[:2]) <= c.radius:
                reasons.append(f"inside {c.bot}'s claimed area (claim {c.id}: {c.purpose or 'no purpose given'})")
        return reasons

    def _fair_block(self, what: str, cost: dict[str, int], bot: Bot | None, mult: int = 1) -> dict[str, Any] | None:
        """Like the mod's fair play check: locked, or not enough materials. None when allowed."""
        if not self.fair_play:
            return None
        if what in self.locked:
            return {"what": what, "error": "locked", "unlockedBy": self.locked[what]}
        inv = self._inv(bot)
        missing = [{"item": i, "need": n * max(1, mult), "have": inv.get(i, 0)}
                   for i, n in cost.items() if inv.get(i, 0) < n * max(1, mult)]
        if missing:
            return {"what": what, "error": "not enough materials", "missing": missing}
        return None

    def _event(self, a: dict[str, Any], kind: str, **data) -> None:
        self.events.append({"seq": len(self.events) + 1, "t": round(self.now(), 1),
                            "by": a.get("bot") or "player", "type": kind, **data})

    @staticmethod
    def _conn_index(c: Connector) -> int:
        return [x for x in c.owner.conns if x.direction == c.direction].index(c)

    def say(self, sender: str, text: str, type: str = "player") -> dict[str, Any]:
        """A chat line; type is player, or custom for bots and pop-up echoes (like the real mod)."""
        msg = {"id": len(self.chat) + 1, "sender": sender, "text": text, "type": type,
               "worldTimeSeconds": round(self.now(), 1)}
        self.chat.append(msg)
        return msg

    # ---------- simulation ----------

    def _root(self, i: int) -> int:
        while self.circuits.get(i, i) != i:
            i = self.circuits[i]
        return i

    def _powered(self, t: Thing) -> bool:
        if not t.kind.power_mw or self.no_power:
            return True
        if t.id not in self.circuits:
            return False
        root = self._root(t.id)
        members = [m for m in self._machines() if m.id in self.circuits and self._root(m.id) == root]
        supply = sum(m.kind.generator_mw for m in members if m.id in self.generator_fueled)
        demand = sum(m.kind.power_mw for m in members)
        return supply >= demand > 0

    def _simulate(self) -> None:
        now = self.now()
        dt = max(0.0, now - self._last_sim)
        self._last_sim = now
        for b in self.bots.values():
            if b.target:
                d = math.dist(b.pos, b.target)
                step = BOT_SPEED_MPS * dt
                if step >= d:
                    b.pos, b.target = b.target, None
                else:
                    b.pos = tuple(p + (q - p) * step / d for p, q in zip(b.pos, b.target))
        rates: dict[int, dict[str, float]] = {}  # thing id -> output items/min
        inflow: dict[int, dict[str, float]] = {}

        def feed(conn: Connector) -> dict[str, float]:
            belt = conn.belt
            if not belt or not belt.src:
                return {}
            owner = belt.src.owner
            # a splitter shares what it gets evenly between its connected outputs
            n_out = sum(1 for c in owner.conns if c.direction == "out" and c.belt is not None) or 1
            up = {k: v / n_out for k, v in rates.get(owner.id, {}).items()}
            cap = BELT_RATE[belt.kind.cls]
            total = sum(up.values()) or 1.0
            return {k: min(v, cap * v / total) for k, v in up.items()}

        # Machines form a DAG through belts; a few passes settle it.
        for _ in range(len(self.things) + 1):
            for t in self._machines():
                out: dict[str, float] = {}
                ins: dict[str, float] = {}
                for c in t.conns:
                    if c.direction == "in":
                        for k, v in feed(c).items():
                            ins[k] = ins.get(k, 0.0) + v
                inflow[t.id] = ins
                outs = [c for c in t.conns if c.direction == "out"]
                blocked = bool(outs) and all(c.belt is None for c in outs) and not t.kind.storage
                if t.kind.cls == "Build_MinerMk1_C" and t.node and self._powered(t) and not blocked:
                    out = {t.node["resource"]: PURITY_RATE[t.node["purity"]]}
                elif t.recipe and self._powered(t) and not blocked:
                    _, rin, rout = RECIPES[t.recipe]
                    frac = min([ins.get(k, 0.0) / v for k, v in rin.items()] + [1.0])
                    out = {k: v * frac for k, v in rout.items()} if frac > 0 else {}
                elif t.kind.cls in PASS_THROUGH and not blocked:
                    out = dict(ins)
                elif t.kind.storage:
                    out = {}  # storage keeps what it gets in this pretend game
                rates[t.id] = out
        for t in self._machines():
            if t.kind.storage:
                for k, v in inflow.get(t.id, {}).items():
                    t.stored[k] = t.stored.get(k, 0.0) + v * dt / 60.0
        self.rates = rates
        self._inflow = inflow

    # ---------- tools ----------

    def t_get_game_info(self, a):
        return {"mapName": "PretendWorld", "worldTimeSeconds": round(self.now(), 1)}

    def t_get_player_state(self, a):
        x, y, z = self.player
        return {"positionMeters": {"x": x, "y": y, "z": z}, "yawDegrees": 0.0, "health": 100.0,
                "velocityCmPerSec": {"x": 0.0, "y": 0.0, "z": 0.0}}

    def t_get_player_inventory(self, a):
        items = [{"item": k, "count": v} for k, v in sorted(self.inventory.items()) if v > 0]
        # Like the game: one slot per stack (the pretend game stacks everything by 100).
        return {"usedSlots": sum(-(-i["count"] // self.STACK) for i in items), "items": items}

    STORAGE_SLOTS = 24  # Storage Container; the pretend game stacks every item by 100
    STACK = 100

    def t_list_storages(self, a):
        c = (float(a["near_x"]), float(a["near_y"]), float(a["near_z"])) if "near_x" in a else None
        r = float(a.get("radius_m", 200))
        out = []
        for t in self.things:
            if not t.kind.storage or (c and math.dist(t.pos, c) > r):
                continue
            items = [{"item": k, "count": int(v)} for k, v in t.stored.items() if int(v) > 0]
            if items or a.get("include_empty"):
                out.append({"class": t.kind.cls, "x": t.pos[0], "y": t.pos[1], "z": t.pos[2], "items": items})
        return {"totalStorages": len(out), "storages": out[: int(a.get("limit", 25))]}

    def t_stash(self, a):
        """Like the mod: the player's inventory into containers near a spot, those holding the item first."""
        c = (float(a["near_x"]), float(a["near_y"]), float(a["near_z"])) if "near_x" in a else self.player
        r = min(300.0, max(1.0, float(a.get("radius_m", 30))))
        keep = {str(k).lower() for k in a.get("keep", [])}
        boxes = sorted((t for t in self.things if t.kind.storage and math.dist(t.pos, c) <= r),
                       key=lambda t: math.dist(t.pos, c))
        if not boxes:
            return {"error": f"no storage container within {r:.0f} m"}
        if a.get("take"):  # the other way: containers -> player
            taken, short = {}, {}
            for t in a["take"]:
                item, want = str(t["item"]), int(t["count"])
                for bx in boxes:
                    k = min(want, int(bx.stored.get(item, 0)))
                    if k > 0:
                        bx.stored[item] -= k
                        self.inventory[item] = self.inventory.get(item, 0) + k
                        taken[item] = taken.get(item, 0) + k
                        want -= k
                if want > 0:
                    short[item] = want
            return {"taken": taken, "short": short, "storagesNear": len(boxes)}
        moved, left, used = {}, {}, set()
        for item, n in sorted(self.inventory.items()):
            if n <= 0 or item.lower() in keep:
                continue
            for first in (True, False):
                for b in boxes:
                    if n <= 0 or (first and not b.stored.get(item)):
                        continue
                    slots = sum(math.ceil(v / self.STACK) for v in b.stored.values() if v > 0)
                    room = (self.STORAGE_SLOTS - slots) * self.STACK + (-int(b.stored.get(item, 0)) % self.STACK)
                    k = min(n, room)
                    if k > 0:
                        b.stored[item] = b.stored.get(item, 0) + k
                        n -= k
                        moved[item] = moved.get(item, 0) + k
                        used.add(b.id)
            self.inventory[item] = n
            if n:
                left[item] = n
        out = {"moved": moved, "left": left, "storagesUsed": len(used), "storagesNear": len(boxes)}
        if left:
            out["note"] = "the containers are full; the rest stayed with the player"
        return out

    def t_teleport_player(self, a):
        self.player = self._pos(a)
        return {"teleported": True, "at": dict(zip("xyz", self.player))}

    def t_give_item(self, a):
        item, count = str(a["item"]), max(1, min(10000, int(a.get("count", 1))))
        bot = self._bot(a)
        inv = self._inv(bot)
        inv[item] = inv.get(item, 0) + count
        return {"item": item, "added": count, "requested": count, "target": bot.name if bot else "player", "bStorage": False}

    def t_get_ground_z(self, a):
        x, y = float(a["x"]), float(a["y"])
        tops = [f["z"] for f in self.foundations if abs(f["x"] - x) <= 4 and abs(f["y"] - y) <= 4]
        return {"groundZ_m": max(tops + [terrain_z(x, y)])}

    def _build_foundation(self, a):
        grid = float(a.get("grid") or 0)
        x, y = float(a["x"]), float(a["y"])
        if grid:
            x, y = math.floor(x / grid) * grid + grid / 2, math.floor(y / grid) * grid + grid / 2
        z = float(a["flat_z"]) if a.get("flat_z") is not None else terrain_z(x, y)
        bot = self._bot(a)
        reasons = self._rules(bot, (x, y, z))
        if any(abs(f["x"] - x) < 7.9 and abs(f["y"] - y) < 7.9 and abs(f["z"] - z) < FOUNDATION_HEIGHT_M for f in self.foundations):
            reasons.append("Encroaching another foundation")
        inv = self._inv(bot)
        missing = [f"{i} ({inv.get(i, 0)}/{c})" for i, c in FOUNDATION_COST.items() if inv.get(i, 0) < c]
        if missing:
            reasons.append("Not enough materials: " + ", ".join(missing))
        at = {"x": x, "y": y, "z": z}
        if a.get("dry_run"):
            return {"dryRun": True, "valid": not reasons, "reasons": "; ".join(reasons), "at": at}
        if reasons:
            return {"error": "placement rejected by game rules", "holoClass": "Holo_Foundation", "reasons": "; ".join(reasons)}
        for i, c in FOUNDATION_COST.items():
            inv[i] -= c
        f = {"cls": FOUNDATION_CLS, "idx": len(self.foundations), "x": x, "y": y, "z": z, "yaw": float(a.get("yaw", 0))}
        self.foundations.append(f)
        self._event(a, "build", id=-1 - f["idx"], cls=FOUNDATION_CLS, query=FOUNDATION_PRODUCT, x=x, y=y, z=z, yaw=f["yaw"], node=None)
        return {"built": FOUNDATION_CLS, "at": at, "yaw": f["yaw"], "children": 0, "extraCostDeducted": 0}

    def t_ground_grid(self, a):
        x0, x1 = sorted((float(a["x0"]), float(a["x1"])))
        y0, y1 = sorted((float(a["y0"]), float(a["y1"])))
        step = max(1.0, float(a.get("step_m", 4)))
        nx, ny = int((x1 - x0) // step) + 1, int((y1 - y0) // step) + 1
        if nx * ny > 40000:
            return {"error": "too many samples"}
        floor = [self.t_get_ground_z({"x": x0 + i * step, "y": y0 + j * step})["groundZ_m"]
                 for j in range(ny) for i in range(nx)]
        return {"x0": x0, "y0": y0, "step": step, "nx": nx, "ny": ny, "floor": floor, "top": list(floor)}

    def t_lightweight_list(self, a):
        x, y = float(a["x"]), float(a["y"])
        r = float(a.get("radius_m", 50))
        items = [{"cls": f["cls"], "idx": f["idx"], "x": f["x"], "y": f["y"], "z": f["z"], "yaw": f["yaw"]}
                 for f in self.foundations if math.dist((f["x"], f["y"]), (x, y)) <= r]
        return {"total": len(items), "items": items}

    def t_lightweight_remove(self, a):
        x, y = float(a["x"]), float(a["y"])
        r = float(a.get("radius_m", 5))
        gone = [f for f in self.foundations if math.dist((f["x"], f["y"]), (x, y)) <= r]
        for f in gone:
            self.foundations.remove(f)
            for i, c in FOUNDATION_COST.items():
                self.inventory[i] = self.inventory.get(i, 0) + c
        return {"removed": len(gone)}

    def t_get_resource_nodes(self, a):
        lim = int(a.get("limit", 60))
        nodes = [{k: n[k] for k in ("resource", "purity", "x", "y", "z")} for n in self.nodes[:lim]]
        return {"totalNodes": len(self.nodes), "nodes": nodes}

    def t_list_recipes(self, a):
        flt = str(a.get("item", "")).lower()
        items = []
        for name, (cls, rin, rout) in RECIPES.items():
            items.append({"recipe": f"Recipe_{name.replace(' ', '')}_C",
                          "products": [{"item": k, "count": v} for k, v in rout.items()],
                          "ingredients": [{"item": k, "count": v} for k, v in rin.items()],
                          "producedIn": cls, "ratesArePerMinute": True})
        for k in KINDS + [BELT_KIND]:
            items.append({"recipe": f"Recipe_{k.cls[6:-2]}_C", "products": [{"item": k.product, "count": 1}],
                          "buildable": True, "hologram": k.cls.replace("Build_", "Holo_"),
                          "ingredients": [{"item": i, "count": c} for i, c in k.cost.items()]})
        items = [i for i in items if not flt or any(flt in p["item"].lower() for p in i["products"])]
        lim = int(a.get("limit", 40))
        return {"totalRecipes": len(items), "items": items[:lim]}

    def _summary_item(self, t: Thing) -> dict[str, Any]:
        x, y, z = t.pos
        return {"class": t.kind.cls, "x": x, "y": y, "z": z}

    def t_list_buildables(self, a):
        lim = int(a.get("max", 100))
        items = [{**self._summary_item(t), "hidden": False} for t in self.things[:lim]]
        return {"totalBuildables": len(self.things), "items": items}

    def t_get_buildables_summary(self, a):
        counts: dict[str, int] = {}
        for t in self.things:
            counts[t.kind.cls] = counts.get(t.kind.cls, 0) + 1
        by = [{"class": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
        return {"totalBuildables": len(self.things), "byClass": by}

    def t_find_buildables(self, a):
        name = str(a.get("name", "")).lower()
        near = (a.get("near_x"), a.get("near_y"), a.get("near_z"))
        radius = float(a.get("radius_m", 100))
        out = []
        for t in self.things:
            if name and name not in t.kind.cls.lower():
                continue
            if near[0] is not None and near[1] is not None:
                c = (float(near[0]), float(near[1]), float(near[2] if near[2] is not None else t.pos[2]))
                if _dist(c, t.pos) > radius:
                    continue
            out.append(self._summary_item(t))
        return {"totalMatches": len(out), "items": out[: int(a.get("limit", 50))]}

    def _check_place(self, kind: Kind, pos, bot: Bot | None = None) -> tuple[list[str], dict[str, Any] | None]:
        reasons: list[str] = self._rules(bot, pos)
        inv = self._inv(bot)
        node = None
        for t in self._machines():
            if _dist(t.pos, pos) < CLEARANCE_M:
                reasons.append(f"Encroaching another object ({t.kind.cls})")
                break
        if kind.cls == "Build_MinerMk1_C":
            free = [n for n in self.nodes if not n["occupied"] and _dist((n["x"], n["y"], n["z"]), pos) <= MINER_NODE_RADIUS_M]
            if not free:
                reasons.append("Must be placed on a free resource node")
            else:
                node = free[0]
        missing = [f"{i} ({inv.get(i, 0)}/{c})" for i, c in kind.cost.items() if inv.get(i, 0) < c]
        if missing:
            reasons.append("Not enough materials: " + ", ".join(missing))
        return reasons, node

    def t_build(self, a):
        if "foundation" in str(a["query"]).lower():
            return self._build_foundation(a)
        kind = _match_kind(str(a["query"]))
        if kind is BELT_KIND:
            # Like the mod: a belt recipe is found, so fair play can say it's locked.
            return self._fair_block(kind.product, kind.cost, self._bot(a)) or {"error": "use build_belt for belts"}
        if not kind:
            return {"error": "no buildable recipe matched", "nearMatches": [k.product for k in KINDS]}
        pos = self._pos(a)
        if kind.cls == "Build_MinerMk1_C":
            # The real hologram snaps a miner onto the node under it.
            near = [n for n in self.nodes if _dist((n["x"], n["y"], n["z"]), pos) <= MINER_NODE_RADIUS_M]
            if near:
                pos = (near[0]["x"], near[0]["y"], near[0]["z"])
        bot = self._bot(a)
        block = self._fair_block(kind.product, kind.cost, bot)
        if block:
            return block
        reasons, node = self._check_place(kind, pos, bot)
        at = {"x": round(pos[0], 2), "y": round(pos[1], 2), "z": round(pos[2], 2)}
        if a.get("dry_run"):
            return {"dryRun": True, "valid": not reasons, "reasons": "; ".join(reasons), "at": at}
        if reasons:
            return {"error": "placement rejected by game rules", "holoClass": kind.cls.replace("Build_", "Holo_"),
                    "reasons": "; ".join(reasons)}
        inv = self._inv(bot)
        for i, c in kind.cost.items():
            inv[i] -= c
        t = self._place(kind, pos, float(a.get("yaw", 0)))
        if node:
            node["occupied"] = True
            t.node = node
        self._event(a, "build", id=t.id, cls=kind.cls, query=kind.product, x=t.pos[0], y=t.pos[1], z=t.pos[2],
                    yaw=t.yaw, node=None if not node else {"resource": node["resource"], "purity": node["purity"]})
        return {"built": kind.cls, "at": at, "yaw": t.yaw, "children": 0, "extraCostDeducted": 0}

    def t_build_many(self, a):
        results = []
        built = failed = 0
        for item in a["items"]:
            if a.get("bot") and "bot" not in item:
                item = {**item, "bot": a["bot"]}
            _, text = self.call("build", item)
            r = json.loads(text)
            results.append(r)
            if "built" in r or r.get("valid") is True:
                built += 1
            else:
                failed += 1
        return {"requested": len(a["items"]), "processed": len(results), "built": built, "failed": failed,
                "results": results}

    def _nearest_conn(self, pos, radius, direction) -> Connector | None:
        best, bd = None, radius
        for t in self._machines():
            for c in t.conns:
                if c.direction == direction and c.belt is None:
                    d = _dist(c.pos, pos)
                    if d <= bd:
                        best, bd = c, d
        return best

    def _conn_info(self, c: Connector | None, pos) -> dict[str, Any] | None:
        if not c:
            return None
        return {"class": c.owner.kind.cls, "distance_m": round(_dist(c.pos, pos), 1), "connected": c.belt is not None}

    def t_build_belt(self, a):
        # Match the belt name the way the mod does (exact or substring of the display or class
        # name), so a name the real game doesn't know fails here too.
        q = str(a.get("query") or BELT_KIND.product).lower()
        if q not in BELT_KIND.product.lower() and q not in BELT_KIND.cls.lower():
            return {"error": "no belt recipe matched", "nearMatches": [""]}
        block = self._fair_block(BELT_KIND.product, BELT_KIND.cost, self._bot(a))
        if block:
            return block
        frm = self._pos(a, "from_x", "from_y", "from_z")
        to = self._pos(a, "to_x", "to_y", "to_z")
        radius = float(a.get("radius_m", 6))
        out_c = self._nearest_conn(frm, radius, "out")
        in_c = self._nearest_conn(to, radius, "in")
        if not out_c or not in_c:
            return {"error": "connector not found", "fromOutput": self._conn_info(out_c, frm),
                    "toInput": self._conn_info(in_c, to)}
        bot = self._bot(a)
        inv = self._inv(bot)
        rules = self._rules(bot, out_c.pos) + [r for r in self._rules(bot, in_c.pos) if "claimed" in r]
        if rules:
            return {"error": "belt placement did not complete", "reasons": "; ".join(dict.fromkeys(rules))}
        length = _dist(out_c.pos, in_c.pos)
        cost = max(1, math.ceil(length / 4.0))
        if inv.get("Iron Plate", 0) < cost:
            return {"error": "belt placement did not complete", "reasons": f"Not enough materials: Iron Plate ({inv.get('Iron Plate', 0)}/{cost})"}
        mid = tuple((p + q) / 2 for p, q in zip(out_c.pos, in_c.pos))
        at = {"x": round(mid[0], 1), "y": round(mid[1], 1), "z": round(mid[2], 1)}
        if a.get("dry_run"):
            return {"dryRun": True, "valid": True, "reasons": "", "at": at}
        a_info, b_info = self._conn_info(out_c, frm), self._conn_info(in_c, to)
        inv["Iron Plate"] -= cost
        belt = self._place(BELT_KIND, mid)
        belt.src, belt.dst = out_c, in_c
        out_c.belt = in_c.belt = belt
        self._event(a, "belt", id=belt.id, frm=out_c.owner.id, out=self._conn_index(out_c), to=in_c.owner.id,
                    inp=self._conn_index(in_c), tier=BELT_KIND.product)
        return {"built": BELT_KIND.cls, "at": at, "yaw": 0, "children": 0, "extraCostDeducted": 0,
                "product": BELT_KIND.product, "from": a_info, "to": b_info,
                "mode": str(a.get("mode", "straight"))}

    def _nearest_socket(self, pos, radius) -> Thing | None:
        best, bd = None, radius
        for t in self._machines():
            if t.socket and _dist(t.socket, pos) <= bd:
                best, bd = t, _dist(t.socket, pos)
        return best

    def _free(self, t: Thing) -> int:
        return SLOTS.get(t.kind.cls, DEFAULT_SLOTS) - self.links.get(t.id, 0)

    def _link(self, t: Thing, n: int = 1) -> None:
        self.links[t.id] = self.links.get(t.id, 0) + n

    def _full(self, t1: Thing, t2: Thing) -> dict[str, Any] | None:
        if self.fair_play and (self._free(t1) <= 0 or self._free(t2) <= 0):
            return {"error": "connector full", "a": {"class": t1.kind.cls}, "aFree": self._free(t1),
                    "b": {"class": t2.kind.cls}, "bFree": self._free(t2),
                    "hint": "wire from a power pole with a free slot, or place one"}
        return None

    def t_wire(self, a):
        p1 = self._pos(a, "x1", "y1", "z1")
        p2 = self._pos(a, "x2", "y2", "z2")
        t1 = self._nearest_socket(p1, float(a.get("r1", 6)))
        t2 = self._nearest_socket(p2, float(a.get("r2", 6)))
        info = lambda t, p: None if t is None else {"class": t.kind.cls, "distance_m": round(_dist(t.socket, p), 1)}
        if not t1 or not t2 or t1 is t2:
            return {"error": "power connector not found", "a": info(t1, p1), "b": info(t2, p2)}
        if _dist(t1.socket, t2.socket) > WIRE_MAX_M:
            if self.fair_play:
                return {"error": "too long", "lengthM": round(_dist(t1.socket, t2.socket), 1), "maxM": WIRE_MAX_M,
                        "hint": "use wire_chain, which places power poles"}
            return {"error": "wire connect failed", "connect": False, "sameCircuit": False,
                    "a": info(t1, p1), "b": info(t2, p2), "reason": f"longer than {WIRE_MAX_M:.0f} m"}
        for t in (t1, t2):
            self.circuits.setdefault(t.id, t.id)
        r1, r2 = self._root(t1.id), self._root(t2.id)
        if r1 == r2:
            return {"alreadyConnected": True, "a": info(t1, p1), "b": info(t2, p2)}
        if full := self._full(t1, t2):
            return full
        inv = self._inv(self._bot(a))
        if self.fair_play:
            units = max(1, math.ceil(_dist(t1.socket, t2.socket) / LINE_UNIT_M))
            block = self._fair_block("Power Line", LINE_COST, self._bot(a), units)
            if block:
                return block
            for i, n in LINE_COST.items():
                inv[i] -= n * units
        else:
            if inv.get("Wire", 0) < 1:
                return {"error": "wire connect failed", "reasons": "Not enough materials: Wire"}
            inv["Wire"] -= 1
        self.circuits[r2] = r1
        self._link(t1)
        self._link(t2)
        self._event(a, "wire", a_id=t1.id, b_id=t2.id)
        mid = tuple((p + q) / 2 for p, q in zip(t1.socket, t2.socket))
        return {"built": "Build_PowerLine", "at": {"x": round(mid[0], 1), "y": round(mid[1], 1), "z": round(mid[2], 1)},
                "sameCircuit": True, "a": info(t1, p1), "b": info(t2, p2)}

    def t_wire_chain(self, a):
        p1 = self._pos(a, "x1", "y1", "z1")
        p2 = self._pos(a, "x2", "y2", "z2")
        t1 = self._nearest_socket(p1, float(a.get("r1", 6)))
        t2 = self._nearest_socket(p2, float(a.get("r2", 6)))
        if not t1 or not t2 or t1 is t2:
            return {"error": "power connector not found", "a": None if t1 is None else {"class": t1.kind.cls},
                    "b": None if t2 is None else {"class": t2.kind.cls}}
        spacing = max(5.0, min(float(a.get("spacing_m", 25)), WIRE_MAX_M * (0.9 if self.fair_play else 1.0)))
        if full := self._full(t1, t2):
            return full
        length = _dist(t1.socket, t2.socket)
        steps = max(1, math.ceil(length / spacing))
        prev, poles, wires = t1, 0, 0
        pole_kind = KINDS[4]
        if self.fair_play:
            bot = self._bot(a)
            units = max(1, math.ceil(length / LINE_UNIT_M))
            costs = ((pole_kind.product, pole_kind.cost, steps - 1), ("Power Line", LINE_COST, units))
            for what, cost, mult in costs:
                block = self._fair_block(what, cost, bot, mult) if mult > 0 else None
                if block:
                    return block
            inv = self._inv(bot)
            for _, cost, mult in costs:
                for i, n in cost.items():
                    inv[i] -= n * mult
        for i in range(1, steps + 1):
            if i < steps:
                f = i / steps
                pos = tuple(p + (q - p) * f for p, q in zip(t1.socket, t2.socket))
                cur = self._place(pole_kind, (pos[0], pos[1] + 2.0, pos[2] - 2.0))  # socket lands on the line
                poles += 1
            else:
                cur = t2
            for t in (prev, cur):
                self.circuits.setdefault(t.id, t.id)
            ra, rb = self._root(prev.id), self._root(cur.id)
            if ra != rb:
                self.circuits[rb] = ra
                self._link(prev)
                self._link(cur)
                wires += 1
            prev = cur
        self._event(a, "power_link", a_id=t1.id, b_id=t2.id, poles=poles)
        return {"poles": poles, "wires": wires, "sameCircuit": self._root(t1.id) == self._root(t2.id),
                "poleClass": pole_kind.cls, "a": {"class": t1.kind.cls}, "b": {"class": t2.kind.cls}}

    def t_set_recipe(self, a):
        pos = self._pos(a)
        radius = float(a.get("radius_m", 10))
        cands = [t for t in self._machines() if _dist(t.pos, pos) <= radius]
        if not cands:
            return {"error": f"no factory within {radius:.0f} m"}
        t = min(cands, key=lambda m: _dist(m.pos, pos))
        rules = self._rules(self._bot(a), t.pos)
        if rules:
            return {"error": "; ".join(rules)}
        options = [n for n, (cls, _, _) in RECIPES.items() if cls == t.kind.cls]
        if not options:
            return {"error": "nearest is not a manufacturer", "class": t.kind.cls}
        want = str(a["product"]).lower()
        chosen = next((n for n in options if want in n.lower()), None)
        if not chosen:
            return {"error": "product not in machine recipes", "available": options}
        t.recipe = chosen
        self._event(a, "recipe", id=t.id, product=chosen)
        return {"recipeSet": True, "machine": t.kind.cls, "product": chosen}

    def t_get_machine_status(self, a):
        center = self._pos(a, "near_x", "near_y", "near_z")
        radius = float(a.get("radius_m", 50))
        flt = str(a.get("class", "")).lower()
        found = [t for t in self._machines() if _dist(t.pos, center) <= radius and (not flt or flt in t.kind.cls.lower())]
        found.sort(key=lambda t: _dist(t.pos, center))
        machines = []
        for t in found[: int(a.get("limit", 15))]:
            x, y, z = t.pos
            j: dict[str, Any] = {"class": t.kind.cls, "x": x, "y": y, "z": z}
            producing = bool(self.rates.get(t.id))
            j.update(producing=producing, productivity=1.0 if producing else 0.0,
                     hasPower=bool(t.kind.power_mw) and self._powered(t))
            if t.recipe:
                j["recipeProducts"] = [{"item": k, "perCycle": v} for k, v in RECIPES[t.recipe][2].items()]
            elif t.kind.cls == "Build_MinerMk1_C" and t.node:
                j["recipeProducts"] = [{"item": t.node["resource"], "perCycle": 1}]
            else:
                j["recipeProducts"] = "none"
            conns = []
            for c in t.conns:
                cj = {"dir": c.direction, "cx": c.pos[0], "cy": c.pos[1], "cz": c.pos[2], "connected": c.belt is not None}
                if c.direction == "out" and self.rates.get(t.id):
                    cj["carries"] = next(iter(self.rates[t.id]))
                if c.direction == "in" and self._inflow.get(t.id):
                    cj["carries"] = next(iter(self._inflow[t.id]))
                conns.append(cj)
            j["connections"] = conns
            j["powerSockets"] = [{"px": t.socket[0], "py": t.socket[1], "pz": t.socket[2]}] if t.socket else []
            if t.kind.storage:
                j["storedItems"] = {k: int(v) for k, v in t.stored.items() if int(v) > 0}
            machines.append(j)
        return {"totalMachines": len(found), "noPower": self.no_power, "machines": machines}

    def t_get_progress(self, a):
        flt = str(a.get("filter", "")).lower()
        names = [k.product for k in KINDS + [BELT_KIND]] + [FOUNDATION_PRODUCT, "Power Line"]
        unlocked = sorted(n for n in names if n not in self.locked and flt in n.lower())
        gens = [t for t in self._machines() if t.kind.generator_mw]
        running = [t for t in gens if t.id in self.generator_fueled]
        used = sum(t.kind.power_mw for t in self._machines() if t.kind.power_mw and self._powered(t)
                   and t.id in self.circuits) if not self.no_power else 0.0
        return {"fairPlay": self.fair_play, "gameSettings": {"noBuildCost": False, "noPower": self.no_power},
                "activeMilestone": None, "unlockedBuildings": unlocked,
                "unlockedItemRecipes": sorted(r for r in RECIPES if flt in r.lower()),
                "inventory": {k: v for k, v in self.inventory.items() if v > 0},
                "power": {"generators": len(gens), "running": len(running),
                          "availableMW": float(sum(t.kind.generator_mw for t in running)), "usedMW": float(used)}}

    # ---------- early game: hands and portable miners ----------
    HAND_RECIPES = {  # item: (ingredients, made per craft, manual seconds), roughly the game's
        "Iron Plate": ({"Iron Ingot": 3}, 2, 6.0), "Iron Rod": ({"Iron Ingot": 1}, 1, 4.0),
        "Wire": ({"Copper Ingot": 1}, 2, 4.0), "Cable": ({"Wire": 2}, 1, 4.0),
        "Concrete": ({"Limestone": 3}, 1, 4.0), "Screws": ({"Iron Rod": 1}, 4, 4.0),
    }
    HAND_MINE_S, COLLECT_M, PORTABLE_PER_MIN = 1.0, 300.0, 20.0

    def _near_player(self, x, y):
        return math.dist((x, y), self.player[:2]) <= self.COLLECT_M

    def _settle_hands(self):
        h = self.hand
        if not h or not h["running"]:
            return
        due = min(h["total"], int((self.now() - h["start"]) // h["each"]))
        while h["done"] < due:
            if h["job"] == "mine":
                if not self._near_player(h["x"], h["y"]):
                    h.update(running=False, stopped="player moved more than 300 m away"); return
                self.inventory[h["what"]] = self.inventory.get(h["what"], 0) + h["yield"]
                h["gained"] += h["yield"]
            else:
                ins, made, _ = self.HAND_RECIPES[h["what"]]
                if any(self.inventory.get(i, 0) < n for i, n in ins.items()):
                    h.update(running=False, stopped="ran out of ingredients"); return
                for i, n in ins.items():
                    self.inventory[i] -= n
                self.inventory[h["what"]] = self.inventory.get(h["what"], 0) + made
                h["gained"] += made
            h["done"] += 1
        if h["done"] >= h["total"]:
            h["running"] = False

    def _hand_status(self):
        h = self.hand
        if not h:
            return {"running": False}
        out = {k: h[k] for k in ("running", "job", "what", "done", "total", "gained")}
        if h["running"]:
            out["secondsLeft"] = round((h["total"] - h["done"]) * h["each"])
        if h.get("stopped"):
            out["stopped"] = h["stopped"]
        return out

    def t_hands(self, a):
        self._settle_hands()
        action = str(a.get("action", "status")).lower()
        if action == "status":
            return {"hands": self._hand_status()}
        if action == "stop":
            if self.hand and self.hand["running"]:
                self.hand.update(running=False, stopped="stopped on request")
            return {"hands": self._hand_status()}
        if action not in ("mine", "craft"):
            return {"error": "action must be mine, craft, status or stop"}
        if self.hand and self.hand["running"]:
            return {"error": "busy: one hand job at a time (status shows it; stop ends it)", "hands": self._hand_status()}
        count = max(1, min(200, int(a.get("count") or (20 if action == "mine" else 1))))
        if action == "mine":
            res = str(a.get("resource", "")).lower()
            ref = (float(a["near_x"]), float(a["near_y"])) if "near_x" in a and "near_y" in a else self.player[:2]
            cands = [n for n in self.nodes if not n["occupied"] and self._near_player(n["x"], n["y"])
                     and res in n["resource"].lower()]
            if not cands:
                return {"error": f"no free {res or 'solid'} node within 300 m of the player"}
            n = min(cands, key=lambda n: math.dist((n["x"], n["y"]), ref))
            self.hand = {"job": "mine", "what": n["resource"], "x": n["x"], "y": n["y"], "running": True,
                         "done": 0, "total": count, "gained": 0, "each": self.HAND_MINE_S, "start": self.now(),
                         "yield": {"Impure": 1, "Normal": 2, "Pure": 3}.get(n["purity"], 1)}
            return {"started": f"hand mining {n['resource']}", "nodeX": n["x"], "nodeY": n["y"], "hands": self._hand_status()}
        item = str(a.get("item", "")).strip().title()
        if item not in self.HAND_RECIPES:
            return {"error": f"no hand-craft recipe makes '{item}'"}
        if not self.has_bench:
            return {"error": "needs a Crafting Bench built within 100 m of the player"}
        ins, _, each = self.HAND_RECIPES[item]
        miss = [{"item": i, "need": n, "have": self.inventory.get(i, 0)} for i, n in ins.items() if self.inventory.get(i, 0) < n]
        if miss:
            return {"error": "not enough materials for even one craft", "missing": miss}
        self.hand = {"job": "craft", "what": item, "running": True, "done": 0, "total": count, "gained": 0,
                     "each": each, "start": self.now()}
        return {"started": f"hand crafting {count} x {item}", "hands": self._hand_status()}

    def t_portable_miner(self, a):
        mode = str(a.get("mode", "list")).lower()
        now = self.now()
        for pm in self.portables:  # each mines at a steady rate into its own storage
            pm["holds"] = min(100, pm["holds"] + int((now - pm["since"]) * self.PORTABLE_PER_MIN / 60))
            pm["since"] = now if pm["holds"] < 100 else pm["since"]
        out: dict[str, Any] = {}
        if mode == "place":
            if self.inventory.get("Portable Miner", 0) < 1:
                return {"error": "no Portable Miner in the player's inventory",
                        "missing": [{"item": "Portable Miner", "need": 1, "have": 0}]}
            res = str(a.get("resource", "")).lower()
            ref = (float(a["near_x"]), float(a["near_y"])) if "near_x" in a and "near_y" in a else self.player[:2]
            taken = {(p["x"], p["y"]) for p in self.portables}
            cands = [n for n in self.nodes if not n["occupied"] and (n["x"], n["y"]) not in taken
                     and self._near_player(n["x"], n["y"]) and res in n["resource"].lower()]
            if not cands:
                return {"error": f"no free {res or 'solid'} node within 300 m of the player without a portable miner"}
            n = min(cands, key=lambda n: math.dist((n["x"], n["y"]), ref))
            self.inventory["Portable Miner"] -= 1
            self.portables.append({"resource": n["resource"], "x": n["x"], "y": n["y"], "holds": 0, "since": now})
            out.update(placed=n["resource"], x=n["x"], y=n["y"])
        elif mode == "collect":
            got: dict[str, int] = {}
            for pm in self.portables:
                if self._near_player(pm["x"], pm["y"]) and pm["holds"]:
                    got[pm["resource"]] = got.get(pm["resource"], 0) + pm["holds"]
                    self.inventory[pm["resource"]] = self.inventory.get(pm["resource"], 0) + pm["holds"]
                    pm["holds"], pm["since"] = 0, now
            out["collected"] = got
        elif mode == "pickup":  # like the mod: what they hold and the miners themselves go to the player
            spot = (float(a["near_x"]), float(a["near_y"]))
            got, picked = {}, 0
            for pm in [p for p in self.portables if self._near_player(p["x"], p["y"]) and math.dist((p["x"], p["y"]), spot) <= 6]:
                if pm["holds"]:
                    got[pm["resource"]] = got.get(pm["resource"], 0) + pm["holds"]
                    self.inventory[pm["resource"]] = self.inventory.get(pm["resource"], 0) + pm["holds"]
                self.inventory["Portable Miner"] = self.inventory.get("Portable Miner", 0) + 1
                self.portables.remove(pm)
                picked += 1
            out.update(pickedUp=picked, collected=got)
        elif mode != "list":
            return {"error": "mode must be place, collect, pickup or list"}
        out["portableMiners"] = [{k: pm[k] for k in ("resource", "x", "y", "holds")} | {"producing": pm["holds"] < 100}
                                 for pm in self.portables if self._near_player(pm["x"], pm["y"])]
        return out

    def t_load_game(self, a):
        name = "".join(c for c in str(a.get("name", ""))[:64] if c.isalnum() or c in " _-").strip()
        return {"loading": name} if name else {"error": "name required (the save file name without .sav)"}

    def t_save_game(self, a):
        if a.get("status"):
            return {"pending": False}
        name = "".join(c for c in str(a.get("name", ""))[:64] if c.isalnum() or c in " _-").strip()
        if not name:
            return {"error": "name required (letters, digits, space, _ or -)"}
        self.saves = getattr(self, "saves", []) + [name]
        return {"saving": name, "pending": True}

    def t_todo(self, a):
        mode = str(a.get("mode", "add")).lower()
        if mode not in ("add", "ensure", "remove", "list"):
            return {"error": "mode must be add, ensure, remove or list"}
        items = [i for i in a.get("items") or [] if i.get("query")]
        if mode != "list" and not items:
            return {"error": "items [{query, amount}] required"}
        changed = []
        for it in items:
            k = _match_kind(str(it["query"]))
            part = None if k else next((p for p in self.HAND_RECIPES if p.lower() == str(it["query"]).lower()), None)
            if not k and not part:
                changed.append({"query": it["query"], "error": "no building or part recipe matched"})
                continue
            if k and mode != "remove" and k.product in self.locked:
                changed.append({"query": it["query"], "error": "locked"})
                continue
            name = k.product if k else part
            n, cur = max(0, int(it.get("amount", 1))), self.todo.get(name, 0)
            if part:  # the list counts recipe runs, like the game
                n = -(-n // self.HAND_RECIPES[part][1])
            new = {"add": cur + n, "ensure": max(cur, n), "remove": max(0, cur - n)}[mode]
            if new:
                self.todo[name] = new
            else:
                self.todo.pop(name, None)
            changed.append({"query": it["query"], "item": name, "was": cur, "now": new, **({"part": True} if part else {})})
        cost: dict[str, int] = {}
        for name, n in self.todo.items():
            kind = next((k for k in KINDS + [BELT_KIND] if k.product == name), None)
            for i, c in (kind.cost if kind else self.HAND_RECIPES[name][0]).items():
                cost[i] = cost.get(i, 0) + c * n
        out = {"list": [{"name": k, "amount": v} for k, v in self.todo.items()],
               "totalCost": [{"item": i, "count": c} for i, c in cost.items()]}
        if changed:
            out["changed"] = changed
        return out

    def t_notify_player(self, a):
        msg = str(a["message"])[:2000]
        popup, chat = bool(a.get("popup", True)), bool(a.get("chat", True))
        if popup:
            self.notices.append({"title": str(a.get("title", "Bot")), "message": msg})
        if chat:
            self.say(str(a.get("sender", "Bot"))[:40], " ".join(msg.splitlines()), "custom")
        return {"popup": popup, "chat": chat}

    def t_power_check(self, a):
        center = (float(a["near_x"]), float(a["near_y"]))
        radius = float(a.get("radius_m", 50))
        near = [t for t in self._machines() if math.dist(center, t.pos[:2]) <= radius]
        gens, comps, poles = [], [], []
        for t in near:
            sock = [{"px": t.socket[0], "py": t.socket[1], "pz": t.socket[2], "free": self._free(t)}] if t.socket else []
            if t.kind.cls == "Build_PowerPoleMk1_C":
                root = self._root(t.id) if t.id in self.circuits else None
                live = root is not None and any(self._root(g) == root for g in self.generator_fueled if g in self.circuits)
                poles.append((math.dist(center, t.pos[:2]), {"class": t.kind.cls, "x": t.pos[0], "y": t.pos[1],
                                                               "z": t.pos[2], "powered": live, "sockets": sock}))
            elif t.kind.generator_mw:
                fuel = t.id in self.generator_fueled
                gens.append({"class": t.kind.cls, "x": t.pos[0], "y": t.pos[1], "canStart": fuel,
                             "capacity": t.kind.generator_mw, "hasFuel": fuel, "fuelAmount": 50.0 if fuel else 0.0,
                             "sockets": sock})
            elif t.kind.power_mw:
                working = bool(self.rates.get(t.id))
                comps.append({"owner": t.kind.cls, "x": t.pos[0], "y": t.pos[1],
                              "actual": t.kind.power_mw if working else 0.0, "target": t.kind.power_mw,
                              "net": self._powered(t), "sockets": sock})
        return {"generators": gens, "powerConsumers": comps,
                "powerPoles": [p for _, p in sorted(poles, key=lambda q: q[0])[:20]], "wireMaxM": WIRE_MAX_M}

    def t_dismantle(self, a):
        pos = self._pos(a)
        radius = float(a.get("radius_m", 5))
        name = str(a.get("name", "")).lower()
        cands = [t for t in self.things if _dist(t.pos, pos) <= radius and (not name or name in t.kind.cls.lower())]
        if not cands:
            return {"error": f"nothing to dismantle within {radius:.0f} m"}
        t = min(cands, key=lambda m: _dist(m.pos, pos))
        bot = self._bot(a)
        rules = self._rules(bot, t.pos)
        if rules:
            return {"error": "; ".join(rules)}
        if a.get("apply") is False:
            return {"target": t.kind.cls, "distance_m": round(_dist(t.pos, pos), 1), "apply": False}
        for c in t.conns:
            if c.belt:
                self._remove_belt(c.belt)
        if t.kind is BELT_KIND:
            self._remove_belt(t)
        if t.node:
            t.node["occupied"] = False
        if t in self.things:
            self.things.remove(t)
        inv = self._inv(bot)
        for i, c in t.kind.cost.items():
            inv[i] = inv.get(i, 0) + c
        self._event(a, "dismantle", id=t.id, cls=t.kind.cls)
        return {"dismantled": t.kind.cls, "gone": True, "refunded": dict(t.kind.cost)}

    def _remove_belt(self, belt: Thing) -> None:
        for c in (belt.src, belt.dst):
            if c:
                c.belt = None
        if belt in self.things:
            self.things.remove(belt)

    # ---------- companion API ----------

    def t_spawn_bot(self, a):
        name = str(a["name"]).strip()
        if not name or name in self.bots:
            return {"error": f"bot name {name!r} is empty or taken"}
        pos = self._pos(a)
        # A starter kit so a bot can build an early line; give_item with bot adds more.
        kit = {"Portable Miner": 2, "Iron Plate": 60, "Iron Rod": 30, "Wire": 60, "Concrete": 30,
               "Reinforced Iron Plate": 6, "Cable": 30}
        self.bots[name] = Bot(name, pos, inventory=dict(kit))
        self.say(name, f"{name} here, ready to help.")
        return {"spawned": name, "at": dict(zip("xyz", pos))}

    def _bot_json(self, b: Bot) -> dict[str, Any]:
        return {"name": b.name, "positionMeters": {k: round(v, 1) for k, v in zip("xyz", b.pos)},
                "moving": b.target is not None, "task": b.task}

    def t_list_bots(self, a):
        return {"bots": [self._bot_json(b) for b in self.bots.values()]}

    def t_bot_state(self, a):
        b = self._bot(a)
        if b is None:
            return {"error": "bot is required"}
        j = self._bot_json(b)
        j["destination"] = None if not b.target else {k: round(v, 1) for k, v in zip("xyz", b.target)}
        j["inventory"] = [{"item": k, "count": v} for k, v in sorted(b.inventory.items()) if v > 0]
        j["claims"] = [c.__dict__ for c in self.claims if c.bot == b.name]
        j["reach_m"] = BOT_REACH_M
        return j

    def t_bot_move(self, a):
        b = self._bot(a)
        if b is None:
            return {"error": "bot is required"}
        target = self._pos(a)
        b.target = target
        d = math.dist(b.pos, target)
        return {"moving": b.name, "distance_m": round(d, 1), "etaSeconds": round(d / BOT_SPEED_MPS, 1)}

    def t_bot_set_task(self, a):
        b = self._bot(a)
        if b is None:
            return {"error": "bot is required"}
        b.task = str(a["task"])[:120]
        return {"bot": b.name, "task": b.task}

    def t_claim_area(self, a):
        b = self._bot(a)
        if b is None:
            return {"error": "bot is required"}
        x, y = float(a["x"]), float(a["y"])
        r = max(5.0, min(float(a.get("radius_m", 25)), MAX_CLAIM_M))
        for c in self.claims:
            if c.bot != b.name and math.dist((c.x, c.y), (x, y)) < c.radius + r:
                return {"error": f"overlaps {c.bot}'s claim {c.id} ({c.purpose or 'no purpose given'})",
                        "claim": c.__dict__}
        c = Claim(self._next_claim, b.name, x, y, r, str(a.get("purpose", ""))[:120])
        self._next_claim += 1
        self.claims.append(c)
        return {"claimed": c.__dict__}

    def t_release_area(self, a):
        b = self._bot(a)
        cid = int(a["claim_id"])
        for c in self.claims:
            if c.id == cid:
                if b is None or c.bot != b.name:
                    return {"error": f"claim {cid} belongs to {c.bot}"}
                self.claims.remove(c)
                return {"released": cid}
        return {"error": f"no claim {cid}"}

    def t_list_claims(self, a):
        return {"claims": [c.__dict__ for c in self.claims]}

    def t_start_recording(self, a):
        rid = len(self.recordings) + 1
        who = str(a.get("who") or "player")
        self.recordings[rid] = {"id": rid, "name": str(a.get("name", ""))[:80], "who": who,
                                "start": len(self.events), "end": None, "startedAt": round(self.now(), 1)}
        return {"recording": rid, "watching": who}

    def t_stop_recording(self, a):
        r = self.recordings.get(int(a["recording"]))
        if not r:
            return {"error": f"no recording {a['recording']}"}
        if r["end"] is None:
            r["end"] = len(self.events)
        return self.t_get_recording(a)

    def t_get_recording(self, a):
        r = self.recordings.get(int(a["recording"]))
        if not r:
            return {"error": f"no recording {a['recording']}"}
        end = r["end"] if r["end"] is not None else len(self.events)
        evs = [e for e in self.events[r["start"]:end] if r["who"] in ("any", e["by"])]
        return {"recording": r["id"], "name": r["name"], "who": r["who"], "finished": r["end"] is not None,
                "events": evs}

    def t_get_chat_messages(self, a):
        since = int(a.get("since_id", 0))
        msgs = [m for m in self.chat if m["id"] > since][: int(a.get("limit", 50))]
        return {"messages": msgs, "lastId": self.chat[-1]["id"] if self.chat else 0}

    def t_send_chat_message(self, a):
        text = str(a["text"]).strip()[:500]
        if not text:
            return {"error": "empty message"}
        return {"sent": self.say(str(a.get("sender") or "bot")[:40], text, "custom")}
