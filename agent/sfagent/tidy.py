"""Taking things down without losing any of it, and "clean up any machines that are not essential" (Steve, Dec 31): machines
joined to nothing and empty boxes joined to nothing. Anything with a belt on it stays: that one is Steve's to name. No model."""
from __future__ import annotations

import math
import re
from typing import Any, Callable

from . import ask

Call = Callable[..., dict[str, Any]]

CLEAN_RE = re.compile(r"\b(?:clean ?up|tidy(?: up)?|clear out|remove|get rid of|take down|dismantle)\b.*\b(?:not (?:\w+ )?(?:essential|needed|used|useful|necessary)|"
                      r"non-?essential|unused|useless|unnecessary|idle|doing nothing|leftovers?|empty (?:containers?|boxes))\b", re.I)
MAKERS = re.compile(r"Build_(?:Smelter|Constructor|Assembler|Foundry|Manufacturer|OilRefinery|Packager|Blender)")
BOXES = re.compile(r"Build_StorageContainer")


class PutBack:
    """What a dismantle hands the player goes into containers that feed nothing; the player keeps what they carried."""

    def __init__(self, call: Call, near: tuple[float, float], own: set[tuple[int, int, int]]) -> None:
        self.call, self.near = call, near
        self.skip = ask.feeding(ask._net(call)) | own
        self.before, self.stored = self.carried(), {}

    def carried(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for i in self.call("get_player_inventory").get("items", []):
            out[i["item"]] = out.get(i["item"], 0) + int(i["count"])
        return out

    def left(self) -> dict[str, int]:
        return {i: n - self.before.get(i, 0) for i, n in self.carried().items() if n > self.before.get(i, 0)}

    def store(self) -> None:
        for item, extra in self.left().items():
            free = [b for b in self.call("list_storages", near_x=0.0, near_y=0.0, near_z=0.0, radius_m=20000, limit=200).get("storages", [])
                    if b.get("x") is not None and ask._at(b) not in self.skip and len(b.get("items", [])) < ask.STACKS - 1]
            free.sort(key=lambda b: (all(i["item"] != item for i in b["items"]), math.dist((b["x"], b["y"]), self.near)))
            for b in free[:4]:
                at = {"near_x": b["x"], "near_y": b["y"], "near_z": b["z"], "radius_m": 1.5}
                moved = int((self.call("stash", keep=[i for i in self.carried() if i != item], **at).get("moved") or {}).get(item, 0))
                back = max(0, moved - extra)  # stash takes all of an item: hand the player's own back
                if back:
                    self.call("stash", take=[{"item": item, "count": back}], **at)
                if moved > back:
                    self.stored[item] = self.stored.get(item, 0) + moved - back
                    extra -= moved - back
                if extra <= 0:
                    break

    def text(self) -> str:
        left = self.left()
        return ("Into the containers: " + (", ".join(f"{n} {i}" for i, n in self.stored.items()) or "nothing") + "."
                + (" Still in your inventory: " + ", ".join(f"{n} {i}" for i, n in left.items()) + "." if left else ""))


def idle(call: Call) -> list[dict[str, Any]]:
    """[{class, x, y, z}] of the machines and the empty boxes that no belt touches."""
    net = ask._net(call)
    joined = {k for ln in net["links"] for k in (ln["from"], ln["to"]) if k >= 0}
    full = {ask._at(b) for b in call("list_storages", near_x=0.0, near_y=0.0, near_z=0.0, radius_m=20000, limit=200).get("storages", [])
            if b.get("items") and b.get("x") is not None}
    return [{"class": n["class"], "x": n["x"], "y": n["y"], "z": n["z"]} for k, n in enumerate(net["nodes"]) if k not in joined
            and (MAKERS.match(n["class"]) or BOXES.match(n["class"]) and ask._at(n) not in full)]


def summary(found: list[dict[str, Any]]) -> str:
    ms = [f for f in found if not BOXES.match(f["class"])]
    boxes = len(found) - len(ms)
    return " and ".join(x for x in (
        ", ".join(f"the {re.sub(r'Build_|Mk1|_C', '', m['class'])} at ({m['x']:.0f}, {m['y']:.0f})" for m in ms),
        f"{boxes} empty box{'es' * (boxes != 1)}" if boxes else "") if x)


def groups(found: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """[(what and where, its spots)]: each machine by itself, boxes by the stack they stand in."""
    out = [(summary([f])[4:] + ": no belt on it", [f]) for f in found if not BOXES.match(f["class"])]
    stacks: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for f in found:
        if BOXES.match(f["class"]):
            stacks.setdefault((round(f["x"]), round(f["y"])), []).append(f)
    return out + [(f"{len(s)} empty box{'es' * (len(s) != 1)} at ({x}, {y})", s) for (x, y), s in stacks.items()]


def clean(call: Call, spots: list[dict[str, Any]]) -> dict[str, Any]:
    """Take exactly these down, each checked again first: whatever got a belt or contents since stays."""
    now = {ask._at(f) for f in idle(call)}
    todo = [s for s in spots if ask._at(s) in now]
    if not todo:
        return {"report": "Nothing to take down: they're gone or in use now."}
    call("save_game", name="MCP before cleanup")
    bag = PutBack(call, (todo[0]["x"], todo[0]["y"]), {ask._at(s) for s in todo})
    for k, s in enumerate(todo):
        if BOXES.match(s["class"]) and any(b.get("items") for b in call(
                "list_storages", near_x=s["x"], near_y=s["y"], near_z=s["z"], radius_m=1, limit=3).get("storages", []) if ask._at(b) == ask._at(s)):
            return {"error": f"took down {k} of {len(todo)}, then stopped: the box at ({s['x']:.0f}, {s['y']:.0f}, {s['z']:.0f}) isn't empty"}
        r = call("dismantle", x=s["x"], y=s["y"], z=s["z"], radius_m=0.5, name=re.sub(r"Build_|_C$", "", s["class"]))
        bag.store()
        if "error" in r:
            return {"error": f"took down {k} of {len(todo)}, then {s['class']} at ({s['x']:.0f}, {s['y']:.0f}) wouldn't go: {r['error']}"}
    call("save_game", name="MCP cleaned up")
    return {"report": f"Took down {summary(todo)}. " + bag.text()}
