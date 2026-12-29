"""The lines a bot built, so it can take one down and build it again (Steve: "rebuilding setups is a very
integral part of the game").

Each build_production_line result lists the pieces it placed (what is new near the site afterwards: machines,
belts, poles, power lines). The LineBook keeps those per save in lines.json. "Rusty, rebuild that line" takes
down exactly those pieces, never the player's own, with the game's refund going to the player, and builds the
line again with the current layout (and more machines once Splitter and Merger are unlocked).
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Callable

from .macros import build_production_line, new_pieces, snapshot

Call = Callable[..., dict[str, Any]]
Wait = Callable[[float], Any]

# Taken down in this order: wires first (so nothing dangles), then poles, belts, and the rest.
ORDER = ("PowerLine", "PowerPole", "ConveyorBelt", "ConveyorAttachment")


def _rank(p: dict[str, Any]) -> int:
    return next((k for k, key in enumerate(ORDER) if key in p["cls"]), len(ORDER))


class LineBook:
    """lines.json: [{id, save, product, node, machines, pieces, builtBy, at}]."""

    def __init__(self, folder: str | Path = "patterns") -> None:
        self.path = Path(folder) / "lines.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def all(self) -> list[dict[str, Any]]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []

    def _write(self, lines: list[dict[str, Any]]) -> None:
        self.path.write_text(json.dumps(lines, indent=1), encoding="utf-8")

    def add(self, result: dict[str, Any], save: str = "", bot: str | None = None) -> dict[str, Any] | None:
        if not result.get("pieces"):
            return None
        lines = self.all()
        # Ids are never reused (a rebuilt line gets a new one): milliseconds, bumped past any clash.
        line = {"id": max([int(time.time() * 1000)] + [ln["id"] + 1 for ln in lines]), "save": save, "product": result["product"],
                "node": result["node"], "machines": result["machines"], "stages": result.get("stages"),
                "pieces": result["pieces"],
                "builtBy": bot, "at": time.strftime("%Y-%m-%d %H:%M")}
        self._write(lines + [line])
        return line

    def remove(self, line_id: int) -> None:
        self._write([ln for ln in self.all() if ln["id"] != line_id])

    def latest(self, x: float, y: float, product: str | None = None, within_m: float = 1000.0) -> dict[str, Any] | None:
        """"That line": the one built most recently (within 1 km of the player), not merely the nearest
        (the nearest was once a line the player had built onto)."""
        cands = [ln for ln in self.all() if (not product or ln["product"].lower() == product.lower())
                 and math.dist((ln["node"]["x"], ln["node"]["y"]), (x, y)) <= within_m]
        return max(cands, key=lambda ln: ln["id"], default=None)

    def nearest(self, x: float, y: float, save: str = "", product: str | None = None,
                within_m: float = 1000.0) -> dict[str, Any] | None:
        cands = [ln for ln in self.all() if (not save or not ln.get("save") or ln["save"] == save)
                 and (not product or ln["product"].lower() == product.lower())]
        # Nearest node; on the same node the newest record wins (older ones may predate a reload or rebuild).
        best = min(cands, key=lambda ln: (round(math.dist((ln["node"]["x"], ln["node"]["y"]), (x, y))), -ln["id"]), default=None)
        if best and math.dist((best["node"]["x"], best["node"]["y"]), (x, y)) <= within_m:
            return best
        return None


LOCAL_M = 50.0  # the line itself: a rebuild leaves the power run out to the grid standing, and reuses it


def own_pieces(line: dict[str, Any]) -> list[dict[str, Any]]:
    """The line itself: every machine, belt and box, plus the poles and wires right beside them. The power run
    out to the grid (poles and wires farther off) stays standing in a rebuild and feeds the new line."""
    solid = [p for p in line["pieces"] if "PowerPole" not in p["cls"] and "PowerLine" not in p["cls"]]
    near = lambda p: any(math.dist((p["x"], p["y"]), (q["x"], q["y"])) <= 25 for q in solid)
    return solid + [p for p in line["pieces"] if p not in solid and near(p)]


def still_there(call: Call, line: dict[str, Any]) -> list[dict[str, Any]]:
    """The line's own pieces that are still standing (the player may have taken some down)."""
    own = own_pieces(line)
    if not own:
        return []
    cx = sum(p["x"] for p in own) / len(own)
    cy = sum(p["y"] for p in own) / len(own)
    reach = max(math.dist((p["x"], p["y"]), (cx, cy)) for p in own) + 5
    here = snapshot(call, cx, cy, line["node"]["z"], reach)
    have = {(b["cls"], round(b["x"]), round(b["y"])) for b in here}
    return [p for p in own if (p["cls"], round(p["x"]), round(p["y"])) in have]


def built_onto(call: Call, line: dict[str, Any]) -> bool:
    """True when the player has built onto the line: its storage's output feeds something (Steve ran his screw
    line off an iron line's container). Such a line is no longer the bot's alone to take apart."""
    boxes = [p for p in line["pieces"] if "StorageContainer" in p["cls"]]
    for b in boxes:
        st = call("get_machine_status", near_x=b["x"], near_y=b["y"], near_z=b["z"], radius_m=2, limit=3,
                  **{"class": "StorageContainer"})
        for m in st.get("machines", []):
            if any(c.get("dir") == "out" and c.get("connected") for c in m.get("connections", [])):
                return True
    return False


def take_down(call: Call, pieces: list[dict[str, Any]], wait: Wait | None = None, bot: str | None = None) -> dict[str, Any]:
    """Dismantle the given pieces (refunds go to the player). Stops at the first piece that won't come down.
    A bot with a body walks to each piece first (the real mod has no bodies yet, so there it just works)."""
    refunded: dict[str, int] = {}
    lost: list[str] = []
    done = 0
    for p in sorted(pieces, key=_rank):
        if bot and wait:
            mv = call("bot_move", x=p["x"], y=p["y"], z=p["z"])
            if "error" not in mv:
                wait(float(mv.get("etaSeconds", 0)) + 0.5)
        name = p["cls"].removeprefix("Build_").removesuffix("_C")
        r = call("dismantle", x=p["x"], y=p["y"], z=p["z"], radius_m=1.5, name=name)
        if "no room for the refund" in str(r.get("error", "")) and free_builds(call):
            # No Build Cost: the refund is only what the machine holds (the line's own output). With the player's
            # inventory full, take it down anyway; what doesn't fit is lost, and the report says so.
            r = call("dismantle", x=p["x"], y=p["y"], z=p["z"], radius_m=1.5, name=name, force=True)
            lost.append(name)
        if "error" in r or not r.get("gone"):
            return {"tookDown": done, "refunded": refunded, "error": f"{name}: {r.get('error', 'still standing')}"}
        for item, n in (r.get("refunded") or {}).items():
            refunded[item] = refunded.get(item, 0) + int(n)
        done += 1
    out: dict[str, Any] = {"tookDown": done, "refunded": refunded}
    if lost:
        out["contentsLost"] = f"your inventory was full, so some of what the {', '.join(lost)} held didn't fit"
    return out


def free_builds(call: Call) -> bool:
    return bool((call("get_progress").get("gameSettings") or {}).get("noBuildCost"))


def rebuild_line(call: Call, wait: Wait, line: dict[str, Any], bot: str | None = None, machines: int | None = None,
                 book: LineBook | None = None, save: str = "") -> dict[str, Any]:
    """Take down a line the bot built and build it again on the same node."""
    standing = still_there(call, line)
    if not standing:
        if book:
            book.remove(line["id"])
        return {"error": "that line isn't there any more"}
    down = take_down(call, standing, wait, bot)
    if "error" in down:
        return {"error": f"stopped taking it down at {down['error']}", **down}
    if book:
        book.remove(line["id"])
    n = line["node"]
    args = {"product": line["product"], "node_x": n["x"], "node_y": n["y"], "node_z": n["z"]}
    if machines:
        args["machines"] = machines
    built = build_production_line(call, wait, args, bot=bot)
    if book and "error" not in built:
        book.add(built, save=save, bot=bot)
    return {**down, "built": built}


def refund_text(refunded: dict[str, int]) -> str:
    return ", ".join(f"{n} {i}" for i, n in sorted(refunded.items(), key=lambda kv: -kv[1])) or "nothing"
