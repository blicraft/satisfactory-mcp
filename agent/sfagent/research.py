"""Watch the player's milestones and research and speak up when something changes (Steve, Dec 29: "watch field
research and adjust building and make recommendations after research is complete"). No model calls: it reads
get_progress, compares with what it saw last, and suggests; building changes wait for the player's "do it".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from . import advisor

Call = Callable[..., dict[str, Any]]

STATUS_RE = re.compile(r"\b(?:milestones?|research|hub|tier|unlock\w*)\b", re.I)

# What a new unlock means for the factory, in a line (Satisfactory 1.0).
TIPS = {
    "Conveyor Splitter": "lines can split now (1 smelter -> 2 -> 3). Stand by an old line and say \"{bot}, make this line more efficient\"",
    "Conveyor Merger": "",  # said with the Splitter
    "Conveyor Lift Mk.1": "lifts carry belts up cliffs; I use them when a line has to climb",
    "Conveyor Belt Mk.2": "Mk.2 belts carry 120/min, twice Mk.1: worth it from Pure nodes and after Miner Mk.2",
    "Conveyor Lift Mk.2": "",
    "Miner Mk.2": "Miner Mk.2 mines twice as fast; put it on your busiest nodes (Mk.1 belts then cap it at 60/min)",
    "Assembler": "Assemblers take two inputs (Reinforced Iron Plate, Rotor, Modular Frame); I can't build two-input lines "
                 "yet, but I can build the lines that feed one",
    "Foundry": "Foundries make Steel from Iron Ore and Coal",
    "Coal Generator": "Coal Generators give 75 MW each: time to move off biomass",
    "M.A.M.": "build the MAM near the HUB to start research (Caterium, Quartz, Sulfur, Mycelia)",
    "Storage Container": "",
    "Industrial Storage Container": "Industrial Storage Containers hold 48 stacks, twice a normal one",
    "Space Elevator": "the Space Elevator takes the project parts that unlock the next tiers",
    "Truck Station": "",
    "Pipeline Mk.1": "pipes open up water and oil",
    "Water Extractor": "",
    "Smart Splitter": "Smart Splitters can sort items, handy for overflow into a sink",
    "AWESOME Sink": "the AWESOME Sink turns spare items (like full screw boxes) into coupons",
}


@dataclass
class Seen:
    milestone: str | None = None
    paid_off: bool = False
    buildings: set[str] = field(default_factory=set)
    recipes: set[str] = field(default_factory=set)


def _cost_left(prog: dict[str, Any]) -> list[tuple[str, int, int]]:
    return [(c["item"], int(c["need"]), int(c.get("paid", 0))) for c in prog.get("milestoneCost") or []]


def status_text(call: Call) -> str:
    """'Rusty, how's the milestone going?'"""
    prog = call("get_progress")
    name = prog.get("activeMilestone")
    if not name:
        return "No milestone is selected at the HUB right now."
    cost = _cost_left(prog)
    inv = prog.get("inventory") or {}
    if cost and all(paid >= need for _, need, paid in cost):
        return f"{name} is paid off: finish it at the HUB, and I'll tell you what it unlocks."
    parts = [f"{need - paid} {item}" + (f" (you carry {inv[item]})" if inv.get(item) else "")
             for item, need, paid in cost if paid < need]
    return f"{name} still needs " + ", ".join(parts) + "." if parts else f"Working on {name}."


def milestone_plan(call: Call, prog: dict[str, Any], lines: list[dict[str, Any]] | None) -> advisor.Plan | None:
    """The new milestone's parts that a line of mine could make and none does yet: offer those lines."""
    from .macros import chain_for
    have = {(ln.get("product") or "").lower() for ln in lines or []}
    name = prog.get("activeMilestone") or "the next milestone"
    plan = advisor.Plan(f"{name}")
    for item, need, paid in _cost_left(prog):
        if paid >= need:
            continue
        product = advisor.GAME_NAMES.get(item, item)
        if product.lower() in have or not chain_for(product):
            continue
        plan.steps.append(advisor.Step(f"Build a {product} line (it needs {need - paid} {item})", "build_line",
                                       {"product": product}))
    return plan if plan.steps else None


class ProgressWatch:
    def __init__(self) -> None:
        self.seen: Seen | None = None

    def check(self, call: Call, bot: str, lines: list[dict[str, Any]] | None = None
              ) -> tuple[list[str], advisor.Plan | None]:
        """Chat lines to send now, and a plan to offer (or None). The first look only takes note."""
        prog = call("get_progress")
        if "error" in prog:
            return [], None
        cost = _cost_left(prog)
        now = Seen(prog.get("activeMilestone"), bool(cost) and all(p >= n for _, n, p in cost),
                   set(prog.get("unlockedBuildings") or []), set(prog.get("unlockedItemRecipes") or []))
        before, self.seen = self.seen, now
        if before is None:
            return [], None
        out: list[str] = []
        plan = None
        if now.milestone == before.milestone and now.paid_off and not before.paid_off:
            out.append(f"{now.milestone} is paid off. Finish it at the HUB and I'll look at what it unlocks.")
        new_b = sorted(now.buildings - before.buildings)
        new_r = sorted(now.recipes - before.recipes)
        if new_b or new_r:
            done = before.milestone if before.milestone and before.milestone != now.milestone else "Research"
            out.append(f"{done} done! Unlocked: " + ", ".join(new_b + new_r) + ".")
            tips = [TIPS[b].format(bot=bot) for b in new_b if TIPS.get(b)]
            from .macros import chain_for
            lines_now = [advisor.GAME_NAMES.get(r, r) for r in new_r if chain_for(advisor.GAME_NAMES.get(r, r))]
            if lines_now:
                tips.append("I can build these lines now: " + ", ".join(lines_now)
                            + f" (\"{bot}, build a {lines_now[0].lower()} line\")")
            out += [t[0].upper() + t[1:] + "." for t in tips]
        if now.milestone and now.milestone != before.milestone:
            out.append(status_text(call).replace(f"{now.milestone} still needs", f"Next up: {now.milestone}, needs"))
            plan = milestone_plan(call, prog, lines)
        return out, plan
