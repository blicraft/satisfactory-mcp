"""The last look before a job starts (Steve, Dec 31, after "transfer the automated wiring to the space elevator" built a Smart
Plating Assembler). Every job passes Crew._assign, which asks here:

  mismatch()  the job doesn't do what the words say (another part, or a build for "put X in Y"): it doesn't run
  echo()      one line of what was understood, where and roughly what it uses; the job waits for a yes
  choices()   the options of an A-or-B question, so a bare "yes" gets the question again instead of a guess

No model call. "stop asking" / "ask me first" turns the echo off and on (kept in ~/.sfagent/confirm.json)."""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from .gamedata import RECIPES

Call = Callable[..., dict[str, Any]]

SETTING = Path.home() / ".sfagent" / "confirm.json"
OFF_RE = re.compile(r"^(?:please |you can |ok,? )?(?:stop asking(?: me)?(?: first| before \w+| every time)?|don'?t ask(?: me)?(?: first| every time| before \w+)?|"
                    r"just do (?:it|things|what i say) (?:without asking|from now on)|no need to ask(?: me)?(?: first)?)[.! ]*$", re.I)
ON_RE = re.compile(r"^(?:please |always |from now on,? )?(?:ask(?: me)?(?: first| before (?:you )?\w+(?: anything)?)|check with me(?: first)?|start asking(?: me)?(?: first| again)?)[.! ]*$", re.I)

BUILDS = {"build_factory", "elevator_cell", "assembler_cell", "tower", "efficient", "extend_line"}  # make a product
CHANGES = BUILDS | {"belt_item", "walls", "upgrade_pieces", "put_away", "refill_towers", "start_wiring", "elevator_pay",
                    "remove_cell", "clean_up", "clear_map", "teardown_line", "rebuild_line"}
MOVE_RE = re.compile(r"^(?:please |can you |could you |now |go )*(?:transfer|put(?! up)|give|send|move|bring|deliver|carry|drop|load|hand)\b(.*?)\b(?:to|into|in|onto)\b", re.I)
THING_RE = re.compile(r"\b(?:lines?|towers?|factory|factories|assemblers?|machines?|constructors?|cells?|setup)\b", re.I)

# Words for parts as Steve writes them. Longest first when read, so "reinforced iron plate" isn't also "iron plate".
PROJECT = ("Reinforced Iron Plate", "Rotor", "Modular Frame", "Modular Engine", "Adaptive Control Unit", "Heavy Modular Frame", "Motor", "Stator", "Steel Pipe", "Computer", "Circuit Board")
SAID = {"reinforced plate": "Reinforced Iron Plate", "rip": "Reinforced Iron Plate", "plate": "Iron Plate", "rod": "Iron Rod",
        "screw": "Screws", "frame": "Modular Frame", "framework": "Versatile Framework", "framwork": "Versatile Framework", "wiring": "Automated Wiring", "vf": "Versatile Framework",
        "encased beam": "Encased Industrial Beam", "smart plate": "Smart Plating", "copper sheet": "Copper Sheet"}


def load() -> bool:
    try:
        return bool(json.loads(SETTING.read_text())["ask"])
    except (OSError, ValueError, KeyError):
        return True  # Steve, Dec 31: on unless he turns it off


def save(on: bool) -> None:
    SETTING.parent.mkdir(exist_ok=True)
    SETTING.write_text(json.dumps({"ask": on}))


def _item(name: str) -> str:
    return "Screws" if name == "Screw" else name


def named(text: str) -> set[str]:
    """The parts a text names."""
    words = {re.sub(r"s$", "", n.lower()): _item(n) for n in (*RECIPES, *PROJECT, "Smart Plating", "Versatile Framework",
                                                             "Automated Wiring", "Encased Industrial Beam")} | SAID
    out, low = set(), text.lower()
    for w in sorted(words, key=len, reverse=True):
        low, n = re.subn(rf"\b{re.escape(w)}s?\b", " | ", low)
        if n:
            out.add(words[w])
    return out


def makes(order: Any) -> set[str]:
    """The parts a job is about; empty when it isn't about one."""
    said = [(order.line or {}).get("product")]
    for s in order.steps or []:
        if s.tool in BUILDS | {"belt_item"}:
            said += [s.args.get("product"), s.args.get("item")]
        elif s.tool == "elevator_pay":
            said.append(s.args.get("item"))
    return set().union(*[named(re.sub(r" From Plates$", "", p)) | {_item(p)} for p in said if p])


def mismatch(text: str, order: Any) -> str | None:
    """Why this job isn't what the words ask for, with what would do it; None when they fit."""
    builds = bool(order.line) or any(s.tool in BUILDS for s in order.steps or [])
    want, does = named(text), makes(order)
    m = MOVE_RE.match(text.strip())
    if builds and m and not THING_RE.search(m.group(1)):
        part = next(iter(sorted(want)), "it")
        return (f"You asked me to move {part}, and the closest job I have would {order.text}, so I did nothing. I can bring it to you "
                f"(\"give me the {part}\"), put it in the Space Elevator, or belt it to an Assembler.")
    if want and does and not want & does:
        return (f"You said {' and '.join(sorted(want))}, but the closest job I have is about {' and '.join(sorted(does))}, so I did nothing. "
                f"Try \"build a {sorted(want)[0]} line\", or tell me which one you meant.")
    return None


def needs_yes(order: Any) -> bool:
    """Builds, takes down or moves parts. Fetching into the player's own inventory and looking don't."""
    return bool(order.line) or any(s.tool in CHANGES for s in order.steps or [])


def _phase(call: Call) -> list[dict[str, Any]]:
    return (call("get_progress").get("elevator") or {}).get("cost") or []


def _parts(c: dict[str, float], top: int = 3) -> str:
    big = sorted(((i, n) for i, n in c.items() if n >= 1), key=lambda x: -x[1])
    near = lambda n: int(n) if n < 100 else int(round(n, 1 - int(math.log10(n))))
    return " + ".join(f"{near(n):,} {i}" for i, n in big[:top]) + (" and some smaller parts" if len(big) > top else "")


class Pointless(Exception):
    """The job would change nothing: say so instead of asking."""


def cost(call: Call, order: Any) -> str:
    """Roughly what it uses, or '' when that isn't known beforehand."""
    from . import ask, assembly, boxfed, supply, tools, upgrade
    free = supply.free_builds(call)
    for s in order.steps or []:
        a = s.args
        if s.tool == "build_factory" and a.get("from_storage"):
            spec, have = boxfed.SPECS[a["product"]], ask.stock(call)
            for i, (at, stay) in spec.get("also", {}).items():
                have[i] = max(have.get(i, 0), sum(b["items"].get(i, 0) for b in supply.boxes(call) if math.dist((b["x"], b["y"], b["z"]), at) < 2.5) - stay)
            f = boxfed.floors_for(a["product"], have)
            each, fill = boxfed.amounts(a["product"], have, f)
            return f"turns about {_parts({i: n * f for i, n in fill.items()})} from storage into {each * f:,}"
        if s.tool == "elevator_cell" and _phase(call) and not any(c["item"] == a["product"] and c["paid"] < c["need"] for c in _phase(call)):
            raise Pointless(f"the Space Elevator doesn't take any more {a['product']} in this phase")
        if s.tool in ("elevator_cell", "assembler_cell") and a["product"] in assembly.ASSEMBLER:
            inv = {i["item"]: i["count"] for i in call("get_player_inventory").get("items", [])}
            return f"fills its boxes with about {_parts({i: max(n * 20, inv.get(i, 0)) for i, n in assembly.ASSEMBLER[a['product']][0].items()})}"
        if s.tool == "upgrade_pieces":
            todo = upgrade.run(call, a["what"], a["tier"], a["all"], a["at"], fitted=a["fit"], dry=True).get("todo") or []
            if not todo:
                raise Pointless("nothing there needs it")
            return f"{len(todo)} pieces to change"
        if s.tool == "elevator_pay":
            left = {c["item"]: min(c["need"] - c["paid"], a.get("count") or 10**9) for c in _phase(call) if not a["item"] or c["item"] == a["item"]}
            if not any(left.values()):
                raise Pointless("it has all it needs")
            return "up to " + _parts(left)
        if s.tool in ("build_factory", "efficient") and not free:
            spec = tools._spec(a.get("product", ""))
            if spec:
                pieces, mw = supply.tower_pieces(spec, 35 * len(spec))
                c: Counter = Counter()
                for name, n in pieces.items():
                    for i, k in supply.cost(call, name).items():
                        c[i] += n * k
                return f"uses about {_parts(c)} and {mw:.0f} MW"
    return ""


def echo(call: Call, bot: str, order: Any) -> tuple[str, bool]:
    """(what was understood, whether there is anything to say yes to)."""
    what = order.text
    if order.line:
        ln = order.line
        what = (f"build {'an' if ln['product'][0] in 'AEIOU' else 'a'} {_item(ln['product'])} line"
                + (f" with {ln['machines']} machines" if ln.get("machines") else "") + (" by you" if ln.get("here") else " on the nearest free node"))
    elif order.steps and len(order.steps) == 1 and order.steps[0].tool == "build_factory" and order.steps[0].args.get("from_storage"):
        what += ", next to those containers"
    a = order.steps[0].args if order.steps else {}
    if order.steps and len(order.steps) == 1 and order.steps[0].tool in ("tower", "extend_line") and a.get("near"):
        what += f", near ({a['near'][0]:.0f}, {a['near'][1]:.0f})"
    try:
        c = cost(call, order)
    except Pointless as e:
        return f"I understood: {what}. But {e}, so I left it.", False
    except Exception:  # a rough figure is never worth losing the order over
        c = ""
    return f"{what[0].upper()}{what[1:]}{f' ({c})' if c else ''}. Go? Say yes or no.", True


def choices(question: str) -> list[str]:
    """['rods', 'plates'] for "1) rods 2) plates. Say 1 or 2." and for "Rods or plates?"; [] when yes or no answers it."""
    got = [x.strip(" .,;?") for x in re.findall(r"\b\d\)\s*(.+?)(?=[,;.?]?\s*(?:\bor\s+)?\d\)|[.?;]?\s*\bSay\b|[.?]\s*$|$)", question)]
    if len(got) > 1:
        return got
    last = re.split(r"(?<=[.!?])\s+", question.strip())
    asked = next((s for s in reversed(last) if s.endswith("?")), "")
    asked = re.sub(r"^(?:do you (?:want|mean)|did you mean|should i|shall i|is it|would you like)\s+(?:me to\s+)?(?:(?:build|make|do)\s+)?", "", asked, flags=re.I)
    m = re.search(r"(?:^|[:,]\s*)([^:,?]+?),? or (.+?)\?$", asked, re.I)
    return [m.group(1).strip(), m.group(2).strip()] if m and not re.match(r"(?:not|no|leave it)\b", m.group(2), re.I) else []


def option(text: str, options: list[str]) -> str | None:
    """The option a reply picks: by number, or by its words when they fit only one."""
    t = text.lower().strip(" .!?")
    m = re.fullmatch(r"(?:option |number |do |the )?(\d)(?:st|nd|rd|th)?(?: one| please)?|(?:the )?(first|second|third)(?: one)?", t)
    if m:
        k = int(m.group(1)) if m.group(1) else ("first", "second", "third").index(m.group(2)) + 1
        return options[k - 1] if 1 <= k <= len(options) else None
    has = lambda a, b: len(b) > 2 and re.search(rf"\b{re.escape(b)}\b", a)
    fit = [o for o in options if has(o.lower(), t) or has(t, o.lower())]
    return fit[0] if len(fit) == 1 else None
