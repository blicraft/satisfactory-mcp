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
PHASE_RE = re.compile(r"\b(?:help|build|plan|start|work on|get ready|prepare|what|how|need)\b.*\b(?:next |current |elevator |this )+phase\b", re.I)
REVIEW_RE = re.compile(r"\b(?:reconfigure|re-?organi[sz]e|optimi[sz]e|improve|sort out|fix|check)\b.*\b(?:all|every|everything|whole)\b.*?(?:\b(?:factor(?:y|ies)|lines?|towers?|machines?|production)\b|$)", re.I)
UNLOCK = "Advanced Steel Production"  # unlocks Stator and Automated Wiring (the game's own docs)
# tower 2's two top floors: wire, cable and pipes are already in their boxes
TOWER2 = ((-1096.0, -484.0, 235.5, "Stator"), (-1096.0, -484.0, 247.5, WIRING))


# What each elevator part is made of (the game's own recipes) and the milestone that unlocks it: phase 3 on.
PHASE_PARTS = {"Modular Engine": ({"Motor": 2, "Rubber": 15, "Smart Plating": 2}, "Industrial Manufacturing"),
               "Adaptive Control Unit": ({WIRING: 5, "Circuit Board": 5, "Heavy Modular Frame": 1, "Computer": 2}, "Industrial Manufacturing")}
OIL = "Oil Processing"  # Plastic and Rubber, which Industrial Manufacturing and every later part need


def review(call: Call) -> tuple[list[str], Any]:
    """"reconfigure all factories": look first, then offer what there is a job for, with places (Dec 31)."""
    from . import advisor, ask, tidy, upgrade
    net = ask._net(call)
    steps = [advisor.Step(f"take down {what}", "clean_up", {"spots": spots}) for what, spots in tidy.groups(tidy.idle(call))]
    slow = upgrade.run(call, "belts", everywhere=True, fitted=True, dry=True)
    if slow.get("todo"):
        steps.append(advisor.Step(f"faster belts where one holds a line back ({len(slow['todo'])} pieces)", "upgrade_pieces",
                                  {"what": "belts", "tier": None, "all": True, "at": None, "fit": True}))
    have = ask.stock(call, net)
    keep = supply.RESERVE["Modular Frame"]
    if (spare := have.get("Modular Frame", 0) - keep) > 0 and any(n["makes"].get("Versatile Framework") for n in net["nodes"]):
        steps.append(advisor.Step(f"{spare} spare Modular Frames into the Versatile Framework towers, {keep} kept", "refill_towers", {"keep": keep}))
    lines = []
    for item in sorted({i for n in net["nodes"] if not n.get("storage") for i in n["makes"] if i != "ore"}):
        text = ask.line_text(call, item, net)
        if " 0 of " in text:
            lines.append(text)
    if not lines and not steps:
        return ["I checked every line: nothing is stopped, too slow or unused."], None
    if len(lines) > 4:
        lines = [*lines[:4], f"{len(lines) - 4} more are stopped too: ask me \"how's the ... line going?\"."]
    return lines, advisor.Plan("the factory check", steps=steps) if steps else None


def phase(call: Call) -> tuple[list[str], Any]:
    """What the Space Elevator's phase still needs, how far what's here goes, and the next towers as a plan (Dec 31: "help
    build the next phase of the factories")."""
    from . import advisor, ask, boxfed
    cost = [c for c in (call("get_progress").get("elevator") or {}).get("cost") or [] if c["paid"] < c["need"]]
    if not cost:
        return ["This Space Elevator phase is paid in full: send it at the Elevator."], None
    net = ask._net(call)
    have = ask.stock(call, net)
    rate: dict[str, float] = {}
    for n in net["nodes"]:
        if not n.get("storage") and not n.get("paused"):
            for i, v in n["makes"].items():
                rate[i] = rate.get(i, 0.0) + float(v)
    ms = {m["name"]: m for m in call("milestones").get("milestones", [])}
    todo = lambda name: name in ms and not ms[name].get("done")
    lines, steps = [], []
    for c in cost:
        item, lack = c["item"], c["need"] - c["paid"]
        text = f"{item}: {min(have.get(item, 0), lack)} of {lack} in the containers"
        makes, by = PHASE_PARTS.get(item, ({}, ""))
        if by and todo(by):
            text += f"; needs the {by} milestone first, then " + ", ".join(f"{lack * k} {i}" for i, k in makes.items())
        elif rate.get(item):
            text += f"; up to {rate[item]:g}/min with enough parts"
        lines.append(text + ".")
    vf = next((c["need"] - c["paid"] - have.get(c["item"], 0) for c in cost if c["item"] == "Versatile Framework"), 0)
    frames = have.get("Modular Frame", 0)
    spare = frames - supply.RESERVE["Modular Frame"]
    if vf > 0 and spare < vf / 2:  # a frame makes two
        lines.append(f"The framework towers need {vf // 2} more Modular Frames; there are {frames}, and {supply.RESERVE['Modular Frame']} are kept for milestones.")
        steps.append(advisor.Step("A Modular Frame tower using the Reinforced Iron Plates in storage", "build_factory",
                                  {"product": boxfed.MF_RIP, "from_storage": True}))
    if not rate.get("Motor") and any(todo(n) for n in (OIL, "Industrial Manufacturing")):
        steps.append(advisor.Step("A Motor tower fed from storage (nothing makes Motors yet)", "build_factory", {"product": "Motor", "from_storage": True}))
    if todo(OIL):
        lines.append(f"Pick {OIL} at the HUB next (" + ", ".join(f"{x['need'] - x.get('paid', 0)} {x['item']}" for x in ms[OIL]["cost"])
                     + "): it unlocks Plastic and Rubber, which Industrial Manufacturing needs.")
    return lines, advisor.Plan("the next elevator phase", steps=steps) if steps else None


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


# The boxes that feed them: (item, where, how much makes 100 Automated Wiring: 100 Stators at 8 Wire, 20 Cable each)
FEEDS = (("Wire", (-1110.0, -476.0, 235.5), 800), ("Cable", (-1110.0, -476.0, 247.5), 2000))


def fill_wiring(call: Call) -> str:
    """Wire and Cable from the containers into tower 2's boxes when they ran dry (Dec 31: it said "making it now" with both
    empty). Goes through the player's inventory; what the player carried stays theirs."""
    from . import ask, boxfed
    skip, said, bad = ask.feeding(ask._net(call)), [], []
    held = supply.boxes(call)
    mine = {i["item"]: 0 for i in call("get_player_inventory").get("items", [])}
    for i in call("get_player_inventory").get("items", []):
        mine[i["item"]] += int(i["count"])
    for item, at, n in FEEDS:
        there = sum(b["items"].get(item, 0) for b in held if ask._at(b) == ask._at(dict(zip("xyz", at))))
        if there >= n // 10:
            continue
        box, done = {"x": at[0], "y": at[1], "z": at[2]}, 0
        srcs = sorted((b for b in held if b["items"].get(item) and ask._at(b) not in skip), key=lambda b: -b["items"][item])
        for b in srcs:
            if done >= n:
                break
            k = min(n - done, b["items"][item])
            c = boxfed.carry(call, item, k, (b["x"], b["y"], b["z"]), 1.5, box)
            done += c
            if c < k:
                break
        if done and mine.get(item):  # the player's own went in with the first load
            call("stash", near_x=at[0], near_y=at[1], near_z=at[2], radius_m=2.5, take=[{"item": item, "count": mine[item]}])
            done -= mine[item]
        if done:
            said.append(f"{done} {item}")
        else:
            bad.append(item)
    text = f" I put {' and '.join(said)} in its boxes from the containers." if said else ""
    if bad:
        text += (f" But its {' and '.join(bad)} box{'es are' if len(bad) > 1 else ' is'} empty, and I couldn't fill "
                 f"{'them' if len(bad) > 1 else 'it'}: your inventory is full, or the containers have none. It can't make any until then.")
    return text


def wiring(call: Call) -> dict[str, Any]:
    """Automated Wiring from tower 2: set its two waiting Assemblers going. No new tower, no more power."""
    for x, y, z, product in TOWER2:
        r = call("set_recipe", x=x, y=y, z=z, product=product, radius_m=3)
        if "not in machine recipes" in str(r.get("error", "")):
            return {"report": f"Tower 2 is already built for {WIRING}, with its boxes full, and needs no more power. {product} is "
                              f"still locked: finish {UNLOCK} at the HUB and I'll start it. Say \"get me the parts for {UNLOCK}\"."}
        if "error" in r:
            return {"error": f"{product} Assembler in tower 2: {r['error']}"}
    fed = fill_wiring(call)
    if "can't make any" in fed:
        return {"error": f"tower 2 is set to {WIRING}.{fed}"}
    return {"report": f"Tower 2 is set to {WIRING}, up to 2.5 a minute, into the box at (-1088, -447).{fed}"}


def power_text(call: Call) -> str:
    cap = float((call("get_progress").get("power") or {}).get("availableMW", 0))
    load = supply.full_load(call)
    sheets = sum(b["items"].get("Copper Sheet", 0) for b in supply.boxes(call))
    return (f"With every line running you'd use {load:.0f} of {cap:.0f} MW. {WIRING} doesn't need more: tower 2 makes it. I can't build "
            f"a coal plant by myself yet. Claude Code can, and it takes Copper Sheet for the pipes and Water Extractors ({sheets} in stock).")
