"""Plain requests about things (Steve's chat, Dec 31): "give me all that automated wiring", "I need 500 concrete",
"how's the encased industrial beam line going?", "how many rotors do we have?". Every container on the map counts. No model."""
from __future__ import annotations

import re
from typing import Any, Callable

from . import supply
from .gamedata import RECIPES
from .storage import TAKE_RE, match_item

Call = Callable[..., dict[str, Any]]

NEED_RE = re.compile(r"^(?:please |can you |could you )?(?:i need|i want|we need)\b", re.I)
LINE_RE = re.compile(r"^(?:how(?:'?s| is| are)|status of|check(?: on)?) (?:the |my |our |that |those )?(.+?) (?:lines?|towers?|factory|factories|production|machines?)"
                     r"(?: (?:going|doing|running|working|coming along))?[?.! ]*$", re.I)
COUNT_RE = re.compile(r"^(?:how (?:many|much) (.+?) (?:do (?:we|i|you) have|have we got|are (?:there|left|in \w+)|is (?:there|left|in \w+))|stock of (.+?))"
                      r"(?: (?:left|now|in (?:the )?(?:storage|containers?|boxes|stock)))?[?.! ]*$", re.I)
DELIVER_RE = re.compile(r"^(?:please |can you |could you |now |go )*(?:transfer|put|give|send|take|bring|deliver|move|load|add|drop|pay|get|carry|insert)\b"
                        r"(?: me)? ?(.*?) ?(?:\b(?:in ?to|in|to|at|on|off|for)\b )?(?:the |my |our )?(?:space )?elevator\b(?: (.*?))?[?.! ]*$", re.I)
REST_RE = re.compile(r"^(?:with )?(?:the |its |all )*(?:parts?|items?|stuff|things|everything|what it needs|it|them|those|now|please|for me)?$", re.I)
STACKS = 24  # slots in a Storage Container


def _net(call: Call) -> dict[str, Any]:
    n = call("conveyor_network")
    return n if "nodes" in n else {"nodes": [], "links": []}


def feeding(net: dict[str, Any]) -> set[tuple[int, int, int]]:
    """Where the boxes stand that feed something: what they hold is spoken for."""
    out = {ln["from"] for ln in net["links"] if ln["from"] >= 0 and ln["to"] >= 0}
    return {_at(n) for k, n in enumerate(net["nodes"]) if n.get("storage") and k in out}


def _at(b: dict[str, Any]) -> tuple[int, int, int]:
    # Two lists of the game give one box as z 0.5 and 0.4999: plain rounding made them two places, so a full box looked empty
    # and one that feeds a machine looked like stock. Floors sit on .0 and .5, so the key changes at .23 instead.
    return round(b["x"] + 0.27), round(b["y"] + 0.27), round(b["z"] + 0.27)


def stock(call: Call, net: dict[str, Any] | None = None) -> dict[str, int]:
    """What every container holds that isn't feeding a machine."""
    skip = feeding(net or _net(call))
    out: dict[str, int] = {}
    for b in supply.boxes(call):
        if _at(b) not in skip:
            for i, n in b["items"].items():
                out[i] = out.get(i, 0) + n
    return out


def want(call: Call, text: str) -> dict[str, int] | None:
    """{item: count} for a request to be handed something that is there. "I need 500 concrete" counts only when that many
    are there: otherwise it may mean building something. None: not such a request."""
    m = TAKE_RE.match(text.strip())
    need = bool(NEED_RE.match(text.strip()))
    if not m or (need and not m.group(1)):
        return None
    have = stock(call)
    item = match_item(m.group(2), have)
    if not item or (need and have[item] < int(m.group(1))):
        return None
    return {item: int(m.group(1)) if m.group(1) else have[item]}


def bring(call: Call, items: dict[str, int]) -> dict[str, Any]:
    me = call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
    got = supply.fetch(call, items, (me["x"], me["y"]), reserve=False)  # the player asked for it by name
    short = {i: n - got.get(i, 0) for i, n in items.items() if got.get(i, 0) < n}
    left = stock(call) if short else {}
    full = [i for i in short if left.get(i)]
    text = ("Put " + ", ".join(f"{n} {i}" for i, n in got.items()) + " in your inventory.") if got else ""
    if full:
        text += (f" No room for {'the other ' if got else 'the '}" + ", ".join(f"{short[i]} {i}" for i in full)
                 + ": your inventory is full. Empty a few slots, or say \"put everything in storage\", and ask me again.")
    if gone := [i for i in short if i not in full]:
        text += " The containers don't hold any more " + " or ".join(gone) + "."
    return {"report": text.strip()} if got else {"error": text.strip()}


def deliver(call: Call, text: str) -> dict[str, Any] | None:
    """{"item": a project part, or "" for all it needs} for "transfer the automated wiring to the space elevator" (Dec 31).
    None: not that. An item the Elevator doesn't take comes back as {"error": text}."""
    m = DELIVER_RE.match(text.strip())
    if not m:
        return None
    said = next((s for s in (m.group(1), m.group(2)) if s and not REST_RE.match(s.strip())), "")
    if not said:
        return {"item": ""}
    count = re.match(r"(?:with )?(\d+) ", said)
    said = re.sub(r"^(?:with )?(?:\d+ |all |of |the |that |those |my |our |some )*", "", said, flags=re.I)
    cost = (call("get_progress").get("elevator") or {}).get("cost") or []
    item = match_item(said, {c["item"] for c in cost})
    if item:
        return {"item": item, **({"count": int(count.group(1))} if count else {})}
    return {"error": f"The Space Elevator doesn't take {said} in this phase. It takes " + ", ".join(
        f"{c['item']} ({c['paid']}/{c['need']})" for c in cost) + "."} if cost else {"error": "The Space Elevator isn't asking for parts right now."}


def pay(call: Call, item: str = "", count: int | None = None) -> dict[str, Any]:
    """Project parts into the Space Elevator: what the player carries first, the rest from the containers."""
    cost = [c for c in (call("get_progress").get("elevator") or {}).get("cost") or [] if not item or c["item"] == item]
    need = {c["item"]: c["need"] - c["paid"] for c in cost if c["paid"] < c["need"]}
    if not need:
        what = f"has all the {item} it needs" if item else "has everything it needs"
        return {"report": f"The Space Elevator {what} for this phase, so I put nothing in."}
    inv = {i["item"]: i["count"] for i in call("get_player_inventory").get("items", [])}
    if count:
        if inv.get(item, 0) > count < need[item]:  # the Elevator takes all of an item the player carries
            return {"error": f"you carry {inv[item]} {item} and the Space Elevator takes everything you carry of it: put {inv[item] - count} "
                             "in a container first, or drop them in by hand"}
        need = {item: min(count, need[item])}
    short = {i: n - inv.get(i, 0) for i, n in need.items() if inv.get(i, 0) < n}
    if short:
        me = call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
        for i, n in supply.fetch(call, short, (me["x"], me["y"]), reserve=False).items():
            inv[i] = inv.get(i, 0) + n
    if not any(inv.get(i) for i in need):
        return {"error": "there's no " + " or ".join(need) + " in your inventory or the containers"}
    r = call("elevator_pay", **({"item": item} if item else {}))
    if "error" in r:
        ready = ", ".join(f"{min(n, inv[i])} {i}" for i, n in need.items() if inv.get(i))
        return {"error": f"I can't put it in myself ({r['error']}). You're carrying {ready}: open the Space Elevator and drop it in"}
    paid = r.get("paid") or {}
    if not paid:
        return {"error": "the Space Elevator didn't take anything"}
    left = {i: n - paid.get(i, 0) for i, n in need.items() if n > paid.get(i, 0)}
    return {"report": "Put " + ", ".join(f"{n} {i}" for i, n in paid.items()) + " in the Space Elevator."
            + (" It still needs " + ", ".join(f"{n} {i}" for i, n in left.items()) + "." if left else "")
            + (" The phase is full: send it at the Elevator." if r.get("ready") else "")}


def _reach(net: dict[str, Any], start: int, back: bool) -> list[int]:
    """The storage boxes a machine draws from (back) or sends to, through splitters and mergers only."""
    a, b = ("to", "from") if back else ("from", "to")
    seen, todo, out = {start}, [start], []
    while todo:
        k = todo.pop()
        for ln in net["links"]:
            j = ln[b]
            if ln[a] != k or j < 0 or j in seen:
                continue
            seen.add(j)
            n = net["nodes"][j]
            if n.get("storage"):
                out.append(j)
            elif "Attachment" in n["class"]:
                todo.append(j)
    return out


def line_text(call: Call, item: str, net: dict[str, Any]) -> str:
    makers = [k for k, n in enumerate(net["nodes"]) if n["makes"].get(item) and not n.get("storage")]
    held = {_at(b): b["items"] for b in supply.boxes(call)}
    slots = {_at(b): len(b.get("items", [])) for b in call("list_storages", near_x=0.0, near_y=0.0, near_z=0.0, radius_m=20000,
                                                          limit=200).get("storages", []) if b.get("x") is not None}
    working, why, rate = 0, [], 0.0
    for k in makers:
        n = net["nodes"][k]
        ms = call("get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=1.5, limit=3).get("machines", [])
        rate += float(n["makes"][item])
        if any(m.get("producing") for m in ms):
            working += 1
            continue
        dry = [net["nodes"][j] for j in _reach(net, k, True) if not held.get(_at(net["nodes"][j]))]
        full = [net["nodes"][j] for j in _reach(net, k, False) if slots.get(_at(net["nodes"][j]), 0) >= STACKS]
        w = ("it's paused" if n.get("paused") else "no power" if any(m.get("noPower") for m in ms)
             else f"the box feeding it at ({dry[0]['x']:.0f}, {dry[0]['y']:.0f}) is empty" if dry
             else f"its output box at ({full[0]['x']:.0f}, {full[0]['y']:.0f}) is full" if full else "it's waiting for parts")
        if w not in why:
            why.append(w)
    return (f"{item}: {working} of {len(makers)} machine{'s' * (len(makers) != 1)} working (up to {rate:g} a minute)"
            + (f"; stopped because {', and '.join(why[:2])}" if why else "") + f". {stock(call, net).get(item, 0)} in the containers.")


def answer(call: Call, text: str) -> str | None:
    """'how's the wire line going?' / 'how many rotors do we have?'; None when it's another question."""
    t = text.strip()
    m = LINE_RE.match(t)
    if m:
        net = _net(call)
        item = match_item(m.group(1), {i for n in net["nodes"] if not n.get("storage") for i in n["makes"]})
        if item:
            return line_text(call, item, net)
        made = match_item(m.group(1), RECIPES)
        return f"I see no machines making {made} right now." if made else None
    m = COUNT_RE.match(t)
    if m:
        said = m.group(1) or m.group(2)
        have = stock(call)
        item = match_item(said, have)
        if not item:
            return f"I see no {said} in the containers."
        return f"{have[item]} {item} in the containers. Say \"give me 50 {item}\" and I'll bring them."
    return None
