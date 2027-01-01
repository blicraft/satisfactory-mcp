"""The bot as an experienced teammate: it listens, suggests a plan, and helps carry out what you agree to.

  you:    Rusty, what should I do next?
  Rusty:  For your To Do list (1 Miner Mk.1, 1 Smelter) you're short 20 Iron Plate, 11 Concrete.
          1) Hand-craft 20 Iron Plate (10 crafts, about 1 min). 2) Hand-mine 33 Limestone (about 33 s).
          3) Hand-craft 11 Concrete (about 44 s). Say "Rusty, do it", "do 1 and 3" or "no".
  you:    Rusty, do it

The plan comes from the save itself (inventory, To Do list, nodes and portable miners near the player)
with fixed rules for the early game, so advice costs no tokens. Mining and portable miners stay within 300 m of the
player and at the player's own pace (the mod's hands and portable_miner tools).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .macros import _build_cost

Call = Callable[..., dict[str, Any]]

NEAR_M = 300.0  # Steve: collect within 300 m (crafting still needs a bench within 100 m)
HAND_MINE_S = 1.0
# What the player can make by hand early on: ingredients per craft, items made, about how long (s).
# The game has the final say (the hands tool uses its real recipes); these are for planning.
HAND = {
    "Iron Plate": ({"Iron Ingot": 3}, 2, 6.0),
    "Iron Rod": ({"Iron Ingot": 1}, 1, 4.0),
    "Screws": ({"Iron Rod": 1}, 4, 4.0),  # the game's name for the item
    "Wire": ({"Copper Ingot": 1}, 2, 4.0),
    "Cable": ({"Wire": 2}, 1, 4.0),
    "Concrete": ({"Limestone": 3}, 1, 4.0),
    "Portable Miner": ({"Iron Plate": 2, "Iron Rod": 4}, 1, 8.0),  # at the Equipment Workshop
}
ORES = {"Iron Ore", "Copper Ore", "Limestone", "Coal", "Caterium Ore", "Raw Quartz", "Sulfur"}
SMELTED = {"Iron Ingot": "Iron Ore", "Copper Ingot": "Copper Ore", "Caterium Ingot": "Caterium Ore"}

YES = {"do it", "yes", "yes please", "go", "go ahead", "ok", "okay", "sounds good", "do that", "please do",
       "yep", "yeah", "yup", "y", "yes do it", "yes, do it", "yes go", "go for it", "all", "all of them", "do all", "sure", "let's do it", "lets do it"}
NO = {"no", "no thanks", "skip", "never mind", "nevermind", "cancel that", "not now", "none", "none of them", "nope", "don't"}
ADVISE_RE = re.compile(r"^(?:what (?:should|do|can) (?:i|we) do( next)?|what next|what now|advise|advice|any advice|"
                       r"help|help me|help out|what do you think|ideas?)\??[.!]?$", re.I)
FOR_RE = re.compile(r"^(?:help (?:me )?(?:with|build|make|get)|what do i need for|plan|how do i (?:build|make|get))\s+"
                    r"(?:a |an |the |some )?(?:(\d+)\s+)?(.+?)\??[.!]?$", re.I)
PICK_RE = re.compile(r"^(?:just |only )?(?:do |steps? )?((?:\d+)(?:(?:\s*(?:,|and|&)+\s*|\s+)\d+)*)(?: only| please)?[.!]?$", re.I)

# Direct orders, done right away (no plan to agree to, no model):
#   "collect resources from the miners" -> empty the portable miners;
#   "collect all the nearby resources" / "help me collect these resources" -> miners + hand-mine what the To Do list needs.
MINERS_RE = re.compile(r"\b(?:collect|grab|get|empty|pick up|take)\b.*\bminers?\b", re.I)
GATHER_RE = re.compile(r"^(?:can you |please |could you )?(?:help (?:me )?)?(?:(?:collect|gather|harvest)\b"
                       r"|(?:mine|grab|get)\b.*\b(?:res\w*|ores?|stuff|materials?|these|those|them|everything|it all)\b)", re.I)


@dataclass
class Step:
    text: str
    tool: str
    args: dict[str, Any]
    seconds: float = 0.0


@dataclass
class Plan:
    goal: str
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    short: dict[str, int] = field(default_factory=dict)

    def message(self, bot: str) -> str:
        head = f"For {self.goal}"
        if self.short:
            head += " you're short " + ", ".join(f"{n} {i}" for i, n in self.short.items())
        elif self.notes and self.steps:  # advice about an existing line: what is wrong comes first
            head += ": " + "; ".join(self.notes)
            self.notes = []
        head += "."
        if not self.short and not self.steps:
            return f"{self.goal[0].upper()}{self.goal[1:]}: " + "; ".join(self.notes) + "." if self.notes                 else head + " You have everything already."
        body = " ".join(f"{k}) {s.text}." for k, s in enumerate(self.steps, 1))
        tail = (" Still needed: " + "; ".join(self.notes) + ".") if self.notes else ""
        ask = f' Say "{bot}, do it", "{bot}, do 1" or "{bot}, no".' if self.steps else ""
        return f"{head} {body}{tail}{ask}".replace("  ", " ").strip()


def _about(seconds: float) -> str:
    return f"about {round(seconds)} s" if seconds < 90 else f"about {round(seconds / 60)} min"


STORE_M = 500.0  # how far the player's containers count (the same reach as collecting from portable miners)


def look(call: Call) -> dict[str, Any]:
    """What the player has to work with near them."""
    prog = call("get_progress")
    me = call("get_player_state").get("positionMeters", {"x": 0, "y": 0, "z": 0})
    nodes = [n for n in call("get_resource_nodes", limit=1000).get("nodes", [])
             if n.get("resource") in ORES and math.dist((n["x"], n["y"]), (me["x"], me["y"])) <= NEAR_M]
    pms = call("portable_miner", mode="list").get("portableMiners", [])
    taken = {(round(p["x"]), round(p["y"])) for p in pms}
    # What the player's storage containers near them hold (the stash tool can fetch it, within 300 m).
    stored: dict[str, int] = {}
    boxes = call("list_storages", near_x=me["x"], near_y=me["y"], near_z=me["z"], radius_m=STORE_M, limit=200)
    for b in boxes.get("storages", []):
        if "StorageContainer" not in b.get("class", ""):
            continue  # the HUB's own storage and the like stay put
        for it in b.get("items", []):
            stored[it["item"]] = stored.get(it["item"], 0) + int(it["count"])
    return {"inventory": dict(prog.get("inventory") or {}), "me": me, "nodes": nodes, "portables": pms, "stored": stored,
            "freeNodes": [n for n in nodes if (round(n["x"]), round(n["y"])) not in taken],
            "todo": call("todo", mode="list"), "fairPlay": prog.get("fairPlay")}


def advise(call: Call, want: dict[str, int] | None = None, goal: str | None = None) -> Plan:
    """A plan for `want` (item: count), or for whatever the To Do list still needs."""
    s = look(call)
    inv = s["inventory"]
    if want is None:
        todo = s["todo"]
        # The list counts recipe runs: "24 Iron Plate" is 24 crafts, 48 plates. Say what the player gets.
        listed = ", ".join(f"{int(e['amount']) * (HAND[e['name']][1] if e['name'] in HAND else 1)} {e['name']}"
                           for e in todo.get("list", []))
        want = {c["item"]: int(c["count"]) for c in todo.get("totalCost", [])}
        # A part on the list (Cable, Iron Plate for belts) shows up in totalCost as its ingredients; what is
        # wanted is the part itself.
        for e in todo.get("list", []):
            if e["name"] in HAND:
                ins, made, _ = HAND[e["name"]]
                want[e["name"]] = want.get(e["name"], 0) + int(e["amount"]) * made
                for i, k in ins.items():
                    want[i] = want.get(i, 0) - int(e["amount"]) * k
        want = {i: n for i, n in want.items() if n > 0}
        goal = goal or (f"your To Do list ({listed})" if listed else "your To Do list")
        if not want:
            p = Plan(goal)
            p.notes.append("it's empty, so tell me what you want to build (\"help me build a Miner Mk.1\")")
            return p
    plan = Plan(goal or ", ".join(f"{n} {i}" for i, n in want.items()))
    plan.short = {i: n - inv.get(i, 0) for i, n in want.items() if inv.get(i, 0) < n}
    if not plan.short:
        return plan
    avail = dict(inv)
    ore_near = {n["resource"] for n in s["nodes"]}
    # 1. Ore already waiting in portable miners comes first.
    held: dict[str, int] = {}
    for pm in s["portables"]:
        held[pm["resource"]] = held.get(pm["resource"], 0) + int(pm.get("holds", 0))
    if any(held.values()):
        got = ", ".join(f"{n} {r}" for r, n in held.items() if n)
        plan.steps.append(Step(f"Collect {got} from your portable miners", "portable_miner", {"mode": "collect"}))
        for r, n in held.items():
            avail[r] = avail.get(r, 0) + n
    in_store = dict(s.get("stored") or {})
    fetch: dict[str, int] = {}
    crafts: list[Step] = []
    mines: dict[str, int] = {}
    smelt: dict[str, int] = {}
    nonode: dict[str, int] = {}
    cant: dict[str, int] = {}

    def make(item: str, qty: int) -> int:
        """Plan to have qty of item; returns how many the plan can really provide."""
        take = min(avail.get(item, 0), qty)
        avail[item] = avail.get(item, 0) - take
        rem = qty - take
        if rem <= 0:
            return qty
        got = min(in_store.get(item, 0), rem)  # already made and sitting in a container nearby
        if got > 0:
            in_store[item] -= got
            fetch[item] = fetch.get(item, 0) + got
            take += got
            rem -= got
            if rem <= 0:
                return qty
        if item in HAND:
            ins, made, secs = HAND[item]
            n = math.ceil(rem / made)
            ok = min((make(i, n * k) // k for i, k in ins.items()), default=n)
            if ok > 0:
                where = " at the Equipment Workshop" if item == "Portable Miner" else ""
                crafts.append(Step(f"Hand-craft {ok * made} {item}{where} ({ok} crafts, {_about(ok * secs)})",
                                   "hands", {"action": "craft", "item": item, "count": ok}, ok * secs))
                avail[item] = avail.get(item, 0) + ok * made - min(rem, ok * made)
            return take + min(rem, ok * made)
        if item in ORES:
            if item in ore_near:
                mines[item] = mines.get(item, 0) + rem
                return qty
            nonode[item] = nonode.get(item, 0) + rem
            return take
        if item in SMELTED:
            smelt[item] = smelt.get(item, 0) + rem
            return take
        cant[item] = cant.get(item, 0) + rem
        return take

    for item, n in want.items():
        make(item, n)
    if fetch:  # first of all: what's already made, from the containers
        plan.steps.append(Step("Take " + ", ".join(f"{n} {i}" for i, n in fetch.items()) + " from your storage containers",
                               "stash", {"take": [{"item": i, "count": n} for i, n in fetch.items()], "radius_m": STORE_M}))
    if smelt:
        plan.notes.append(", ".join(f"{n} {i}" for i, n in smelt.items()) + " from a Smelter (can't be made by hand)")
    if nonode:
        plan.notes.append(", ".join(f"{n} {i}" for i, n in nonode.items()) + ": no node within 300 m of you")
    if cant:
        plan.notes.append(", ".join(f"{n} {i}" for i, n in cant.items()) + ": I can't make that by hand")
    for ore, n in mines.items():  # mining has to happen before the crafts that use it
        n = min(n, 200)
        plan.steps.append(Step(f"Hand-mine {n} {ore} ({_about(n * HAND_MINE_S)})", "hands",
                               {"action": "mine", "resource": ore, "count": n}, n * HAND_MINE_S))
    plan.steps += crafts
    # 2. A spare portable miner keeps ore coming while you do other things.
    if inv.get("Portable Miner", 0) > 0 and s["freeNodes"]:
        need_ore = next((o for o in mines), None) or next((SMELTED[i] for i in plan.short if i in SMELTED), None)
        node = next((n for n in s["freeNodes"] if n["resource"] == need_ore), None)
    else:
        node = None
    if node:
        plan.steps.append(Step(f"Place your Portable Miner on the {node['resource']} node {_dist_text(s['me'], node)}",
                               "portable_miner", {"mode": "place", "resource": node["resource"],
                                                  "near_x": node["x"], "near_y": node["y"]}))
    return plan


def collect_step(call: Call) -> Step | None:
    """Empty the portable miners near the player, if they hold anything."""
    held: dict[str, int] = {}
    for pm in look(call)["portables"]:
        held[pm["resource"]] = held.get(pm["resource"], 0) + int(pm.get("holds", 0))
    got = ", ".join(f"{n} {r}" for r, n in held.items() if n)
    return Step(f"Collect {got} from your portable miners", "portable_miner", {"mode": "collect"}) if got else None


def gather(call: Call) -> Plan:
    """'collect the nearby resources': empty the portable miners, then hand-mine the ore the To Do list needs
    (or, with nothing on it, a stack of each ore near the player)."""
    plan = advise(call)
    steps = [st for st in plan.steps if st.tool == "portable_miner" and st.args.get("mode") == "collect"
             or st.tool == "hands" and st.args.get("action") == "mine"]
    if not any(st.tool == "portable_miner" for st in steps):
        st = collect_step(call)
        if st:
            steps.insert(0, st)
    if not any(st.tool == "hands" for st in steps):
        for ore in sorted({n["resource"] for n in look(call)["nodes"]}):
            steps.append(Step(f"Hand-mine 50 {ore} ({_about(50 * HAND_MINE_S)})", "hands",
                              {"action": "mine", "resource": ore, "count": 50}, 50 * HAND_MINE_S))
            break  # one ore at a time keeps it at the player's pace
    out = Plan(plan.goal, steps=steps)
    if not steps:
        out.notes.append("nothing to collect: your portable miners are empty and there's no ore node within 300 m of you")
    return out


def _dist_text(me: dict[str, float], n: dict[str, Any]) -> str:
    return f"{round(math.dist((me['x'], me['y']), (n['x'], n['y'])))} m away"


def want_from_text(call: Call, text: str) -> tuple[dict[str, int], str] | None:
    """'help me build a Miner Mk.1' -> its build cost; 'help me make 20 iron plate' -> {Iron Plate: 20}."""
    m = FOR_RE.match(text.strip())
    if not m:
        return None
    count, name = int(m.group(1) or 1), m.group(2).strip()
    cost = _build_cost(call, name, {})
    if cost:
        return {i: n * count for i, n in cost.items()}, f"{count} {name}"
    item = name.title()
    if item.endswith("s") and item[:-1] in HAND:
        item = item[:-1]
    return {item: count}, f"{count} {item}"


def pick(text: str, plan: Plan) -> list[Step] | None:
    """The steps a reply agrees to: all ('do it'), some ('do 1 and 3'), none ('no' -> [])."""
    t = text.strip().lower().rstrip(".!")
    if t in YES:
        return list(plan.steps)
    if t in NO:
        return []
    m = PICK_RE.match(t)
    if m:
        nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
        return [plan.steps[k - 1] for k in dict.fromkeys(nums) if 1 <= k <= len(plan.steps)] or None
    return None


def carry_out(call: Call, wait: Callable[[float], None], steps: list[Step], report: Callable[[str], None],
              should_stop: Callable[[], bool] = lambda: False,
              jobs: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] | None = None) -> dict[str, Any]:
    """Do the agreed steps in order, waiting for each hand job; stop at the first that fails.
    jobs: whole-job steps run here instead of as mod tools (e.g. rebuild_line); each returns {"report": text}."""
    done = []
    for k, st in enumerate(steps, 1):
        if should_stop():
            return {"done": done, "stopped": "asked to stop"}
        if jobs and st.tool in jobs:
            r = jobs[st.tool](st.args)
            if "error" in r:
                report(f"Step {k} ({st.text}) didn't work: {r['error']}")
                return {"done": done, "failed": st.text, "error": r["error"]}
            report(r.get("report") or "Done.")
            done.append(st.text)
            continue
        r = call(st.tool, **st.args)
        if "error" in r:
            report(f"Step {k} ({st.text}) didn't work: {r['error']}")
            return {"done": done, "failed": st.text, "error": r["error"]}
        if st.tool == "hands":
            h = r.get("hands", {})
            while h.get("running") and not should_stop():
                wait(min(30.0, max(1.0, float(h.get("secondsLeft", 5)))))
                h = call("hands").get("hands", {})
            if should_stop():
                call("hands", action="stop")
            if h.get("stopped"):
                report(f"Step {k} stopped early: {h['stopped']} ({h.get('gained', 0)} {h.get('what', '')} so far)")
                return {"done": done, "failed": st.text, "error": h["stopped"]}
            report(f"Done: {h.get('gained', 0)} {h.get('what', '')}.")
        elif st.tool == "stash" and st.args.get("take"):
            got = ", ".join(f"{n} {i}" for i, n in (r.get("taken") or {}).items()) or "nothing"
            report(f"Took {got} from your storage." + (" Your inventory is full." if r.get("note") else ""))
        elif st.tool == "portable_miner":
            report("Placed the portable miner." if r.get("placed") else
                   "Collected: " + (", ".join(f"{n} {i}" for i, n in (r.get("collected") or {}).items()) or "nothing yet") + "."
                   + (" Your inventory is full, so the rest is still in the miners." if r.get("note") else ""))
        done.append(st.text)
    return {"done": done}


# ----- "make this line more efficient": look at the player's own line, compare it with the best layout -----

IMPROVE_RE = re.compile(r"\b(?:improve|upgrade|optimi[sz]e|more efficient|efficient|better|faster|more output|"
                        r"rebuild|redo)\b", re.I)
GAME_NAMES = {"Screws": "Screw"}  # the game's item names -> the line builder's


def line_rate(chain: list[str], counts: list[int], supply: float) -> float:
    """What a chain of stages makes per minute (each stage limited by its machines and by what reaches it)."""
    from .gamedata import RECIPES
    flow = supply
    for prod, k in zip(chain, counts):
        (_, need), = RECIPES[prod][1].items()
        made = RECIPES[prod][2][prod]
        used = min(flow, k * need)
        flow = used * made / need
    return flow


def improve_plan(call: Call, bot: str) -> Plan | None:
    """The production line near the player: what it makes now, and what the best layout the unlocks allow
    would make (a new line on a free node; the player's own keeps running). None if no line is near."""
    from .gamedata import BELT_RATE, PURITY_RATE, RECIPES
    from .macros import SPLIT_MERGE, _free_node, chain_for, stage_counts
    me = call("get_player_state").get("positionMeters")
    if not me:
        return None
    st = call("get_machine_status", near_x=me["x"], near_y=me["y"], near_z=me["z"], radius_m=60, limit=60)
    # Only the line nearest the player: machines linked to each other within 20 m (overnight the advice once
    # counted Steve's screw line and Rusty's next to it as one line).
    ms = [m for m in st.get("machines", []) if any(k in m["class"] for k in
                                                     ("Miner", "Smelter", "Constructor", "StorageContainer", "Attachment"))]
    if ms:
        seed = min(ms, key=lambda m: math.dist((m["x"], m["y"]), (me["x"], me["y"])))
        group, todo = [seed], [seed]
        while todo:
            cur = todo.pop()
            for m in ms:
                if m not in group and math.dist((m["x"], m["y"]), (cur["x"], cur["y"])) <= 20:
                    group.append(m)
                    todo.append(m)
        ms = group
    made: dict[str, int] = {}
    for m in ms:
        prods = m.get("recipeProducts") or []
        if prods and ("Smelter" in m["class"] or "Constructor" in m["class"]):
            p = GAME_NAMES.get(prods[0]["item"], prods[0]["item"])
            made[p] = made.get(p, 0) + 1
    chains = [chain_for(p) for p in made if p in RECIPES and chain_for(p)]
    if not chains:
        return None
    chain = max(chains, key=len)  # the deepest product is what the line is for
    product = chain[-1]
    counts = [made.get(p, 0) for p in chain]
    if 0 in counts:
        return None
    (resource, _), = RECIPES[chain[0]][1].items()
    prog = call("get_progress")
    unlocked = set(prog.get("unlockedBuildings") or [])
    split_ok = not unlocked or all(q in unlocked for q in SPLIT_MERGE)
    supply = BELT_RATE["Build_ConveyorBeltMk1_C"]
    now = line_rate(chain, counts, supply)
    best_counts = stage_counts(chain, supply, split_ok)
    best = line_rate(chain, best_counts, supply)
    shape = lambda cs: " -> ".join(f"{k} {p}" for p, k in zip(chain, cs))
    plan = Plan(f"your {product} line")
    # Stopped, not slow: nothing runs and the box at the end is holding the product (Dec 29: both screw lines at
    # Steve's base sat at 12000 Screws while the advice blamed the rod and screw stages).
    game_name = next((g for g, n in GAME_NAMES.items() if n == product), product)
    ends = [m for m in ms if "StorageContainer" in m["class"] and (m.get("storedItems") or {}).get(game_name)]
    working = [m for m in ms if ("Smelter" in m["class"] or "Constructor" in m["class"]) and m.get("producing")]
    if ends and not working:
        held = max((m.get("storedItems") or {}).get(game_name, 0) for m in ends)
        plan.notes.append(f"it's stopped, not slow: the container at the end is full ({held} {game_name}), so everything "
                          "backs up. Empty it or put another container after it and it runs again")
        return plan
    if best <= now * 1.05:
        why = "" if split_ok else " (Splitter and Merger would let it do more)"
        plan.notes.append(f"it's already as good as I can make it with what you've unlocked{why}: "
                          f"{shape(counts)}, about {now:.0f}/min")
        return plan
    node = _free_node(call, resource, (me["x"], me["y"]))
    where = (f"on the free {node.get('purity') or ''} {resource} node at ({round(node['x'])}, {round(node['y'])}), "
             f"{round(math.dist((node['x'], node['y']), (me['x'], me['y'])))} m away") if node else "on the nearest free node"
    idle = [p for p, k, b in zip(chain, counts, best_counts) if k < b]
    held = (f"the {idle[0]} stage holds it back" if len(idle) == 1 else
            f"the {', '.join(idle[:-1])} and {idle[-1]} stages hold it back")
    plan.notes.append(f"yours is {shape(counts)}, about {now:.0f}/min; {held}")
    plan.steps.append(Step(f"Build a {shape(best_counts)} line {where}, about {best:.0f} {product}/min "
                           f"(yours keeps running)", "build_line", {"product": product}))
    return plan
