"""Stop at a count (Steve, Dec 30: "i only need 1000 plates in the space elevator shutdown the factories once 1000
smart plating has been achieved").

A quota is an item and a count delivered to the Space Elevator, across phases. check() runs with Rusty's progress
tick; once the count is reached, every machine making the item, and every machine feeding those (followed upstream
along the belts), is paused with its standby switch.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

Call = Callable[..., dict[str, Any]]
PATH = Path.home() / ".sfagent" / "quota.json"

QUOTA_RE = re.compile(r"\b(?:shut\s*(?:it\s*)?down|stop|turn off|pause)\b.*?\b(?:once|when|after|at)\b\D*?"
                      r"(\d[\d,]*)\s+(smart plat\w*|versatile framework\w*|automated wiring|modular engines?|"
                      r"adaptive control units?)", re.I)
ITEMS = {"smart": "Smart Plating", "versatile": "Versatile Framework", "automated": "Automated Wiring",
         "modular": "Modular Engine", "adaptive": "Adaptive Control Unit"}


def parse(text: str) -> tuple[str, int] | None:
    m = QUOTA_RE.search(text)
    if not m:
        return None
    return ITEMS[m.group(2).split()[0].lower()], int(m.group(1).replace(",", ""))


def load() -> dict[str, Any] | None:
    try:
        return json.loads(PATH.read_text())
    except (OSError, ValueError):
        return None


def save(q: dict[str, Any] | None) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    if q is None:
        PATH.unlink(missing_ok=True)
    else:
        PATH.write_text(json.dumps(q))


def _paid(call: Call, item: str) -> tuple[int, int, int]:
    """(phase, paid, need) of item at the Space Elevator now."""
    el = call("get_progress").get("elevator") or {}
    for c in el.get("cost", []):
        if c["item"] == item:
            return el.get("phase", 0), int(c["paid"]), int(c["need"])
    return el.get("phase", 0), 0, 0


def start(call: Call, item: str, n: int) -> str:
    phase, paid, need = _paid(call, item)
    save({"item": item, "n": n, "phase": phase, "before": 0, "need": need, "told_full": False})
    return (f"OK: I'll pause the {item} factories once the Space Elevator has {n}. "
            + (f"It has {paid}/{need} for this phase now." if need else f"This phase doesn't take any {item}, though."))


def _at(call: Call, x: float, y: float, z: float) -> dict[str, Any] | None:
    got = call("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=1.5, limit=3).get("machines", [])
    return min(got, key=lambda m: abs(m["x"] - x) + abs(m["y"] - y) + abs(m["z"] - z), default=None)


def makers(call: Call, item: str) -> list[dict[str, Any]]:
    """Every machine making item, plus every machine upstream of those (machine status lists at most 100 per call,
    so: Assemblers/Manufacturers from list_buildables, then one machine at a time up the belts)."""
    todo = []
    for b in call("list_buildables", max=5000).get("items", []):
        if "Assembler" in b["class"] or "Manufacturer" in b["class"]:
            m = _at(call, b["x"], b["y"], b["z"])
            if m and any(p["item"] == item for p in m.get("recipeProducts") or []):
                todo.append(m)
    key = lambda m: (round(m["x"]), round(m["y"]), round(m["z"]))
    seen: dict[tuple, dict[str, Any]] = {}
    while todo:
        m = todo.pop()
        if key(m) in seen:
            continue
        seen[key(m)] = m
        for c in m.get("connections", []):
            p = c.get("peer")
            if c["dir"] == "in" and p and (round(p["x"]), round(p["y"]), round(p["z"])) not in seen:
                up = _at(call, p["x"], p["y"], p["z"])
                if up:
                    todo.append(up)
    return [m for m in seen.values() if "recipeProducts" in m]


def pause(call: Call, item: str, paused: bool = True) -> int:
    n = 0
    for m in makers(call, item):
        n += call("set_paused", x=m["x"], y=m["y"], z=m["z"], radius_m=0.5, paused=paused).get("count", 0)
    return n


def check(call: Call) -> str | None:
    """Called every progress tick: a message for chat when something changed."""
    q = load()
    if not q:
        return None
    phase, paid, need = _paid(call, q["item"])
    if phase != q["phase"]:  # the last phase was sent: what it took counts
        q["before"] += q["need"]
        q.update(phase=phase, need=need, told_full=False)
    total = q["before"] + paid
    if total >= q["n"]:
        k = pause(call, q["item"])
        save(None)
        if not k:  # nothing left to pause (the machines were taken down): nothing to say
            return None
        return (f"The Space Elevator has {total} {q['item']} (you asked for {q['n']}): "
                f"paused {k} machines making it and feeding it. Say \"resume {q['item']}\" to start them again.")
    if need and paid >= need and not q["told_full"]:
        q["told_full"] = True
        save(q)
        return (f"This Space Elevator phase is full ({paid}/{need} {q['item']}). Send it at the Elevator and I'll "
                f"keep counting toward {q['n']} ({total} so far).")
    save(q)
    return None


RESUME_RE = re.compile(r"\b(?:resume|restart|turn on|start)\b.*\b(smart plat\w*|versatile framework\w*|"
                       r"automated wiring|modular engines?|adaptive control units?)", re.I)
