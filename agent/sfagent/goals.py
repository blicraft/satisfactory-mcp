"""What Steve asked Rusty for on Dec 31 and Rusty couldn't do: a milestone's parts in his inventory, and Automated Wiring
from the tower that was built for it (Rusty planned a second tower and stopped at the power limit)."""
from __future__ import annotations

import re
from typing import Any, Callable

from . import supply

Call = Callable[..., dict[str, Any]]

PARTS_RE = re.compile(r"\b(?:need|get|give|bring|fetch|grab|collect|put|want)\b.*\b(?:resources|materials|parts|items|everything|stuff)\b"
                      r"(?=.*\b(?:milestone|{names})\b)", re.I)
WIRING_RE = re.compile(r"\b(?:build|make|produce|start|need|want|get ready|supply)\b.*\bautomated wiring\b", re.I)
POWER_RE = re.compile(r"\b(?:expand|extend|add|build|more|grow)\b.*\b(?:coal (?:power|plants?|generators?)|power plants?|generators?)\b", re.I)
WIRING = "Automated Wiring"
UNLOCK = "Advanced Steel Production"  # unlocks Stator and Automated Wiring (the game's own docs)
# tower 2's two top floors: wire, cable and pipes are already in their boxes
TOWER2 = ((-1096.0, -484.0, 235.5, "Stator"), (-1096.0, -484.0, 247.5, WIRING))


def named(text: str, call: Call) -> str | None:
    """The milestone a request for parts is about: one it names, '' for the current one, None when it isn't such a request."""
    names = [m["name"] for m in call("milestones").get("milestones", []) if not m.get("done")] if re.search(r"\bfor\b|\bmilestone", text, re.I) else []
    rx = re.compile(PARTS_RE.pattern.replace("{names}", "|".join(map(re.escape, names)) or "milestone"), re.I)
    if not rx.search(text):
        return None
    return next((n for n in names if n.lower() in text.lower()), "")


def fetch_parts(call: Call, name: str = "") -> dict[str, Any]:
    """The parts a milestone still needs, out of the containers and into the player's inventory."""
    prog = call("get_progress")
    if not name or name == prog.get("activeMilestone"):
        name, cost = prog.get("activeMilestone"), prog.get("milestoneCost") or []
    else:
        cost = next((m["cost"] for m in call("milestones").get("milestones", []) if m["name"] == name), [])
    if not name:
        return {"error": "no milestone is selected at the HUB"}
    inv = prog.get("inventory") or {}
    lack = {c["item"]: n for c in cost if (n := int(c["need"]) - int(c.get("paid", 0)) - int(inv.get(c["item"], 0))) > 0}
    if not lack:
        return {"report": f"You already carry everything {name} still needs."}
    me = call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
    got = supply.fetch(call, lack, (me["x"], me["y"]), reserve=False)  # milestones are what the reserve is for
    short = {i: n - got.get(i, 0) for i, n in lack.items() if got.get(i, 0) < n}
    text = f"For {name}: " + (", ".join(f"{n} {i}" for i, n in got.items()) or "nothing") + " put in your inventory."
    if short:
        text += " Still short: " + ", ".join(f"{n} {i}" for i, n in short.items()) + " (not in the containers, or no room in your inventory)."
    return {"report": text, "short": short}


def wiring(call: Call) -> dict[str, Any]:
    """Automated Wiring from tower 2: set its two waiting Assemblers going. No new tower, no more power."""
    for x, y, z, product in TOWER2:
        r = call("set_recipe", x=x, y=y, z=z, product=product, radius_m=3)
        if "not in machine recipes" in str(r.get("error", "")):
            return {"report": f"Tower 2 is already built for {WIRING}, with its boxes full, and needs no more power. {product} is "
                              f"still locked: finish {UNLOCK} at the HUB and I'll start it. Say \"get me the parts for {UNLOCK}\"."}
        if "error" in r:
            return {"error": f"{product} Assembler in tower 2: {r['error']}"}
    return {"report": f"Tower 2 is making {WIRING} now, up to 2.5 a minute, into the box at (-1088, -447)."}


def power_text(call: Call) -> str:
    cap = float((call("get_progress").get("power") or {}).get("availableMW", 0))
    load = supply.full_load(call)
    sheets = sum(b["items"].get("Copper Sheet", 0) for b in supply.boxes(call))
    return (f"With every line running you'd use {load:.0f} of {cap:.0f} MW. {WIRING} doesn't need more: tower 2 makes it. I can't build "
            f"a coal plant by myself yet. Claude Code can, and it takes Copper Sheet for the pipes and Water Extractors ({sheets} in stock).")
