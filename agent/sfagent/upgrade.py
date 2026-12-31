"""Better belts, lifts and Miners in place (Steve, Dec 31: "rusty needs the tools to upgrade belts").

The mod's `upgrade` does what the build gun does when you aim a better piece at an old one: same shape, items and
connections kept, old piece refunded. Nothing is taken down first, so a refusal leaves the line as it was.
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable

Call = Callable[..., dict[str, Any]]

KINDS = {"ConveyorBelt": "Conveyor Belt Mk.{}", "ConveyorLift": "Conveyor Lift Mk.{}"}
NEAR_M = 100.0
SPEED = {1: 60, 2: 120, 3: 270, 4: 480, 5: 780, 6: 1200}  # items a minute
COAL_A_MIN = 15.0  # a Coal-Powered Generator at 100%
FIT_RE = re.compile(r"efficien|\bneed|demand|right speed|fast enough|keep up|bottleneck", re.I)
ORDER_RE = re.compile(r"\bupgrad\w*\b.*\b(belts?|conveyors?|lifts?|miners?)\b", re.I)
ALL_RE = re.compile(r"\b(?:all(?: of)?(?: (?:the|my|our))?|every|whole|everywhere)\b", re.I)
TIER_RE = re.compile(r"\bm(?:ar)?k\.?\s*(\d)\b|\btier (\d)\b", re.I)
AT_RE = re.compile(r"at\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)")


OLD_MOD = "lifts need the newest mod: restart the game once it is installed"


def parse(text: str) -> dict[str, Any] | None:
    """'upgrade the belts here to mk 3' -> what, tier (None: the best unlocked), all, at."""
    m = ORDER_RE.search(text)
    if not m:
        return None
    t, at = TIER_RE.search(text), AT_RE.search(text)
    return {"what": "miners" if m.group(1).lower().startswith("miner") else "belts",
            "tier": int(t.group(1) or t.group(2)) if t else None, "all": bool(ALL_RE.search(text)),
            "fit": not m.group(1).lower().startswith("miner") and not t and bool(FIT_RE.search(text)),
            "at": [float(at.group(1)), float(at.group(2))] if at else None}


def _mk(cls: str) -> int:
    m = re.search(r"Mk(\d)", cls)
    return int(m.group(1)) if m else 1


def best(call: Call, name: str) -> int:
    """The highest unlocked mark of 'Conveyor Belt Mk.{}'."""
    have = call("get_progress").get("unlockedBuildings") or []
    return max((k for k in range(1, 7) if name.format(k) in have), default=1)


def find(call: Call, kind: str, at: tuple[float, float], r: float) -> list[dict[str, Any]]:
    """Pieces of a kind within r of at (level ground distance). The mod lists 500 at a time, so look in smaller rings."""
    out: dict[tuple, dict[str, Any]] = {}
    def scan(x: float, y: float, r: float) -> None:
        got = call("find_buildables", name=kind, near_x=x, near_y=y, near_z=100.0, radius_m=math.hypot(r, 250.0), limit=500)
        if int(got.get("totalMatches", 0)) > 500 and r > 25:
            for dx in (-r / 2, r / 2):
                for dy in (-r / 2, r / 2):
                    scan(x + dx, y + dy, r * 0.71)
            return
        for i in got.get("items", []):
            out[(round(i["x"], 1), round(i["y"], 1), round(i["z"], 1), i["class"])] = i
    scan(at[0], at[1], r)
    return [i for i in out.values() if math.dist((i["x"], i["y"]), at) <= r]


def _share(total: float, wants: list[float]) -> list[float]:
    """What a splitter gives each way out: even shares, and what one can't take goes to the others."""
    out, left = [0.0] * len(wants), set(range(len(wants)))
    while left and total > 1e-6:
        each = total / len(left)
        full = [i for i in left if wants[i] - out[i] <= each]
        if not full:
            for i in left:
                out[i] += each
            break
        for i in full:
            total -= wants[i] - out[i]
            out[i] = wants[i]
            left.discard(i)
    return out


def flows(nodes: list[dict[str, Any]], links: list[dict[str, Any]], top: float) -> list[float]:
    """Items a minute each belt run has to carry: no more than what comes in, nor than what the far end can take.

    A container gives as much as is asked of it and takes all it gets. Paused machines count as off. inf: container
    to container, where any speed is right.
    """
    inf = math.inf
    ins: dict[int, list[int]] = {}
    outs: dict[int, list[int]] = {}
    for k, ln in enumerate(links):
        outs.setdefault(ln["from"], []).append(k)
        ins.setdefault(ln["to"], []).append(k)
    split = [("ConveyorAttachment" in n["class"]) for n in nodes]
    # Which items run on each belt.
    items: list[set] = [set() for _ in links]
    for _ in range(len(links) + 1):
        changed = False
        for k, ln in enumerate(links):
            n = ln["from"]
            now = set(nodes[n].get("makes") or {})
            if split[n] or nodes[n].get("storage"):
                now |= {i for j in ins.get(n, []) for i in items[j]}
            if not now <= items[k]:
                items[k] |= now
                changed = True
        if not changed:
            break
    # What the far end can take.
    want = [0.0] * len(links)
    for _ in range(len(links) + 1):
        new = []
        for k, ln in enumerate(links):
            n = ln["to"]
            if n < 0 or nodes[n].get("paused"):
                new.append(0.0)
            elif split[n]:
                new.append(min(sum(want[j] for j in outs.get(n, [])), inf))
            elif nodes[n].get("takes"):
                t = nodes[n]["takes"]
                new.append(sum(v for i, v in t.items() if i in items[k]) if items[k] & set(t) else 0.0)
            elif "GeneratorCoal" in nodes[n]["class"]:
                new.append(COAL_A_MIN * nodes[n].get("clock", 1.0))
            elif "Mk1" in nodes[n]["class"] and not nodes[n].get("storage") and "clock" in nodes[n]:
                new.append(0.0)  # a machine with no recipe
            else:
                new.append(inf)  # containers, the Space Elevator, a sink
        if new == want:
            break
        want = new
    # What really runs, from the Miners on.
    flow = [0.0] * len(links)
    for _ in range(len(links) + 2):
        new = [0.0] * len(links)
        for n, ks in outs.items():
            node = nodes[n]
            got = sum(flow[j] for j in ins.get(n, []))
            if split[n]:
                given = _share(got, [want[k] for k in ks]) if got < inf else [want[k] for k in ks]
            elif node.get("storage"):
                given = [want[k] for k in ks]
            elif node.get("paused"):
                given = [0.0] * len(ks)
            else:
                part = 1.0  # as busy as its scarcest ingredient allows
                for i, v in (node.get("takes") or {}).items():
                    feeds = [flow[j] for j in ins.get(n, []) if i in items[j]]
                    if feeds and v:
                        part = min(part, sum(feeds) / v)
                given = _share(part * sum((node.get("makes") or {}).values()), [want[k] for k in ks])
            for k, g in zip(ks, given):
                new[k] = g if g == inf else min(g, want[k], top)
        if all(a == b or abs(a - b) < 1e-3 for a, b in zip(new, flow)):
            break
        flow = new
    return flow


def fit(call: Call, at: list[float], radius: float) -> tuple[list[tuple], list[str], str]:
    """The pieces too slow for what they have to carry, each with the slowest belt or lift that keeps up."""
    net = call("conveyor_network")
    if "links" not in net:
        return [], [str(net.get("error", "I can't read the belts"))], ""
    tops = {k: best(call, name) for k, name in KINDS.items()}
    top = max(SPEED[t] for t in tops.values())
    todo, short, runs, over = [], 0, 0, 0
    for ln, f in zip(net["links"], flows(net["nodes"], net["links"], math.inf)):
        near = [p for p in ln["pieces"] if math.dist((p["x"], p["y"]), at) <= radius]
        if not near:
            continue
        runs += 1
        if f == math.inf:
            continue
        need = next((t for t, s in SPEED.items() if s >= f - 0.5), 6)
        bad = False
        for p in near:
            kind = next((k for k in KINDS if k in p["class"]), None)
            if kind and _mk(p["class"]) < min(need, tops[kind]):
                todo.append((0.0, KINDS[kind].format(min(need, tops[kind])), kind, p))
                bad = True
        short += bad
        over += f > top + 0.5
    notes = [f"{over} need more than your fastest belt carries ({top} a minute)"] if over else []
    return todo, notes, f"I checked {runs} belt runs: {short} too slow for what they carry, the rest are fine"


def run(call: Call, what: str = "belts", tier: int | None = None, everywhere: bool = False, at: list[float] | None = None,
        radius: float = NEAR_M, fitted: bool = False, dry: bool = False) -> dict[str, Any]:
    """Every belt and lift (or Miner) near the player, or everywhere, up to tier,
    or (fitted) only the belts too slow for what they carry, no faster than needed. Stops at the first piece that goes wrong."""
    if at is None:
        p = call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
        at = [p["x"], p["y"]]
    kinds = {"Miner": "Miner Mk.{}"} if what == "miners" else KINDS
    todo, notes, head = [], [], ""
    if fitted:
        todo, notes, head = fit(call, at, math.inf if everywhere else radius)
        if not todo:
            return {"report": "; ".join([head or "I couldn't check the belts", *notes]) + ".", "done": 0}
        kinds = {}
    for kind, name in kinds.items():
        top = best(call, name)
        want = min(tier or top, top)
        if tier and tier > top:
            notes.append(f"{name.format(tier)} isn't unlocked, so I used {name.format(top)}")
        for i in find(call, kind, (at[0], at[1]), 5000.0 if everywhere else radius):
            if "Portable" not in i["class"] and _mk(i["class"]) < want:
                todo.append((math.dist((i["x"], i["y"]), at), name.format(want), kind, i))
    if not todo:
        return {"report": "; ".join([f"The {what} {'everywhere' if everywhere else 'here'} are already as good as you've unlocked"
                                     if not notes else "Nothing here needs it", *notes]) + ".", "done": 0}
    todo.sort(key=lambda t: t[0])  # a fitted list keeps its order: one whole run after the other
    if dry:
        return {"report": head, "todo": todo, "notes": notes, "done": 0}
    call("save_game", name="MCP before upgrade")
    done, skipped, bad, new = 0, {}, None, []
    for _, query, kind, i in todo:
        piece = dict(query=query, x=i["x"], y=i["y"], z=i["z"], name=i["class"], radius_m=0.3)
        if kind == "ConveyorLift" and "endsReady" not in (d := call("upgrade", dry_run=True, **piece)) and d.get("valid"):
            # The mod before Dec 31's last fix dropped the belt on top of a lift.
            skipped[OLD_MOD] = skipped.get(OLD_MOD, 0) + 1
            continue
        r = call("upgrade", **piece)
        if "built" not in r:
            why = str(r.get("error", r))
            if r.get("missing"):  # the supply step already tried the containers
                bad = "ran out of " + ", ".join(m["item"] for m in r["missing"])
                break
            skipped[why] = skipped.get(why, 0) + 1
            if len(skipped) == 1 and why != OLD_MOD and skipped[why] >= 5 and not done:
                bad = why
                break
            continue
        done += 1
        new.append(i)
        if int(r.get("connectionsAfter", 0)) < int(r.get("connectionsBefore", 0)):  # never go on breaking lines
            bad = f"a connection was lost at ({i['x']:.0f}, {i['y']:.0f}, {i['z']:.0f}); the save \"MCP before upgrade\" is from just before"
            break
    if what == "miners" and done:  # a replaced Miner may have lost its power line
        from . import power
        for i in new:
            ms = [m for m in power.machines(call, i["x"], i["y"], 6) if "Miner" in m["class"] and m["free"] != 0]
            if ms:
                power.wire_area(call, ms)
    names = sorted({q for _, q, _, _ in todo})
    text = f"Upgraded {done} of {len(todo)} to {' and '.join(names)}."
    if head:
        text = f"{head}. {text}"
    if bad:
        text += f" I stopped: {bad}."
    if skipped and not bad:
        text += " Left as they were: " + "; ".join(f"{n} ({w})" for w, n in skipped.items()) + "."
    if notes:
        text += " " + "; ".join(notes) + "."
    return {"report": text, "done": done, "problems": [bad] if bad else []}
